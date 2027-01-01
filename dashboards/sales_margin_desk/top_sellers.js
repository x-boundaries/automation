/* XB Performance Hub, Sales & margin page: "Top sellers" view logic and the Ask Claude views (#246).
 *
 * Pure functions only (html() gives text): no DOM, no network, no clock. products() keeps its answer for each item list. The private dashboard page
 * (claude.ai artifact, source kept in the private mailbox) embeds this file unchanged between its
 * BEGIN/END markers, and tests/test_sales_margin_desk_top_sellers.py runs it with Node over fake
 * data. Edit it here, then copy it into the page; the page's build report records the sha256.
 *
 * Inputs (both read by the page through the viewer's own Google Drive connector):
 *   - finance/sales_item_days.json.gz  schema xb.ac2.sales_item_days v1 (one row per day x channel
 *     x item, money in integer cents). Finance folder only: it holds cost.
 *   - stock_item_index.json.gz         schema xb.ac2.stock_item_index v1 (item attributes and the
 *     latest qty per location; no cost), plus the stock feed's location labels when readable.
 * Fields are always read by name (row_fields, item_fields, ...), never by position.
 *
 * The snapshot helpers at the end build the views the page's Ask Claude engine (dashboards/shared/
 * xb_ask.js) reads with get_view: chatSnapshot for Top sellers, feedTabSnapshot (from the page's margin
 * feed, sales_margin_feed.json) for the other Sales & margin views. The rules Claude follows and the
 * answer checks live in the engine and the private rules file, not here.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBTopSellers = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var ITEM_DAYS_SCHEMA = "xb.ac2.sales_item_days";
  var ITEM_DAYS_VERSION = 1;
  var INDEX_SCHEMA = "xb.ac2.stock_item_index";
  var INDEX_MAJOR = 1;
  var NO_CATEGORY = "(No category)";
  var NO_BRAND = "(No brand)";
  var CSGN_GROUP = "CSGN";
  // AutoCount's placeholder item, left out of every view (owner, 8 Nov 2026; same list as the stock dashboard), and the weekly file's for a sale without an invoice yet.
  var NOT_YET = "NOT IN AUTOCOUNT YET", EXCLUDE_CODES = ["DEFAULT ITEM", NOT_YET];
  var PACKAGING = ["PKG", "BOX", "PEG"];   // how an item is packed, typed into AutoCount's size field (#292 row 143)
  // Stock now leaves out stock that is not available to sell: in-transit and defective locations.
  var NOT_SELLABLE_RE = /transit|defect/i;
  var MARKETPLACE = "marketplace";
  var SPARK_MONTHS = 6;
  var GROUPS = [["product", "Products"], ["category", "Category"], ["brand", "Brand"]];     // the first one is on the page as it opens

  function fail(code, detail) {
    var e = new Error(code + (detail ? ": " + detail : ""));
    e.code = code;
    return e;
  }
  function str(v) { return v === null || v === undefined ? "" : String(v); }
  function codeKey(c) { return str(c).trim().toUpperCase(); }
  function fieldMap(fields, need, what) {
    if (!Array.isArray(fields)) throw fail("shape", what + " fields missing");
    var m = {};
    fields.forEach(function (f, i) { m[f] = i; });
    need.forEach(function (k) { if (m[k] === undefined) throw fail("shape", what + " field " + k + " missing"); });
    return m;
  }

  // ---- Dates: plain calendar days (SGT dates as written in the files), counted as days since 1970-01-01.
  var DAY_MS = 24 * 60 * 60 * 1000;
  function dayNum(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(str(iso));
    if (!m) throw fail("date", str(iso));
    return Math.round(Date.UTC(+m[1], +m[2] - 1, +m[3]) / DAY_MS);
  }
  function dayIso(n) { return new Date(n * DAY_MS).toISOString().slice(0, 10); }
  function monthOf(n) { return dayIso(n).slice(0, 7); }
  function monthStart(ym) { return dayNum(ym + "-01"); }
  function addMonths(ym, k) {
    var y = +ym.slice(0, 4), m = +ym.slice(5, 7) - 1 + k;
    y += Math.floor(m / 12); m = ((m % 12) + 12) % 12;
    return y + "-" + (m < 9 ? "0" : "") + (m + 1);
  }
  function monthEnd(ym) { return monthStart(addMonths(ym, 1)) - 1; }
  function monthsBetween(from, to) {
    var out = [], ym = monthOf(from), last = monthOf(to);
    while (ym <= last) { out.push(ym); ym = addMonths(ym, 1); }
    return out;
  }

  // ---- Readers
  function parseItemDays(raw) {
    if (!raw || raw.schema !== ITEM_DAYS_SCHEMA) throw fail("item_days_schema");
    if (raw.version !== ITEM_DAYS_VERSION) throw fail("item_days_version");
    var RF = fieldMap(raw.row_fields, ["day", "channel", "item", "units", "net_sale", "cost", "fees", "returned_units", "returned_sales"], "row");
    var IF = fieldMap(raw.item_fields, ["code", "description", "category", "brand", "group"], "item");
    var UF = fieldMap(raw.unallocated_fields, ["month", "channel", "discounts", "fees"], "unallocated");
    var start = dayNum(raw.data_from);
    var channels = (raw.channels || []).map(function (c) { return { name: str(c.name), label: str(c.label || c.name) }; });
    var items = (raw.items || []).map(function (r) {
      return { code: str(r[IF.code]), description: str(r[IF.description]), category: str(r[IF.category]), brand: str(r[IF.brand]), group: str(r[IF.group]) };
    });
    var num = function (r, k) { var v = r[RF[k]]; return typeof v === "number" && isFinite(v) ? v : 0; };
    var rows = (raw.rows || []).map(function (r) {
      var ch = channels[r[RF.channel]], it = items[r[RF.item]];
      if (!ch || !it) throw fail("shape", "row points outside channels or items");
      return {
        day: start + r[RF.day], channel: ch.name, item: it.code,
        units: num(r, "units"), sales: num(r, "net_sale"), cost: num(r, "cost"), fees: num(r, "fees"),
        returnedUnits: num(r, "returned_units"), returnedSales: num(r, "returned_sales"),
        noCost: num(r, "no_cost") || num(r, "shopify_no_cost") ? num(r, "net_sale") : 0      // only rows from SiteGiant (hub_marketplace.js) and from the check against Shopify (hub_shopify.js) say so
      };
    });
    // other_charges (#520 S3b): fee-coded lines off the marketplace, such as Shopify shipping; not sales, not fees.
    // Files from before it have no such column: read as 0.
    var unallocated = (raw.unallocated || []).map(function (u) {
      var ch = channels[u[UF.channel]];
      return { month: str(u[UF.month]), channel: ch ? ch.name : "", discounts: u[UF.discounts] || 0, fees: u[UF.fees] || 0,
        otherCharges: UF.other_charges === undefined ? 0 : u[UF.other_charges] || 0 };
    });
    var months = (raw.months || []).map(function (m) {
      var st = m.status || {}, prov = Object.keys(st).filter(function (p) { return st[p] && st[p].state !== "final"; });
      return { month: str(m.month), provisional: prov.map(function (p) { return { platform: p, reason: str(st[p].reason) }; }) };
    });
    return {
      dataFrom: start, dataTo: dayNum(raw.data_to), asOf: str(raw.as_of_local), basis: str(raw.basis),
      channels: channels, items: items, rows: rows, unallocated: unallocated, months: months
    };
  }

  // feedLocations: [{code, label}] from the stock feed, or null when the feed could not be read
  // (then only location codes are checked for transit/defective words, and the result says so).
  // The size as the item list read it, else as typed in AutoCount; a packaging word is no size.
  function sizeOf(size, raw) { return size || (PACKAGING.indexOf(raw.trim().toUpperCase()) >= 0 ? "" : raw); }

  /* ---- One item under several codes (#292 row 310). Vendors change the code of an item now and then, and staff pick either one.
   * Codes are one item only when the whole item name is the same, letter by letter: the description of the item list, which is the
   * name on the stock master sheet, and each part of that name as well, so a description that was cut off joins nothing. A part
   * that is blank, or only AutoCount's filler, proves nothing: that code stands by itself. Nobody keeps a list of codes.
   * itemName(get) -> the name to compare, or "". get(field) = a field of the item list as text.
   * joinCodes(byCode, names) writes `codes` on every item of byCode that has more than one: all its codes, in the order of the
   * alphabet. Such an item has one category too, the one of its first code that has any. -> is there such an item. */
  var NAME_PARTS = ["description", "brand", "style_code", "style_name", "gender", "size", "size_raw", "colour"];
  function itemName(get) {
    var parts = NAME_PARTS.map(function (k) { return get(k).trim(); });
    if (parts.some(function (p) { return !/[^\s\-_.,\/]/.test(p) || p.toUpperCase() === "DEFAULT"; })) return "";
    return parts.concat(get("length").trim()).join("\u0001");
  }
  function joinCodes(byCode, names) {
    var by = {}, any = false;
    Object.keys(names).sort().forEach(function (k) { if (names[k] && byCode[k]) (by[names[k]] = by[names[k]] || []).push(byCode[k]); });
    Object.keys(by).forEach(function (name) {
      var list = by[name], codes = list.map(function (it) { return it.code; }), category = list.map(function (it) { return it.category; }).filter(Boolean)[0] || "";
      if (codes.length < 2) return;
      any = true;
      list.forEach(function (it) { it.codes = codes; it.category = category; });
    });
    return any;
  }
  // The codes of an item as text, for the reader.
  function codeWords(codes) { return codes.join(" / "); }

  function parseStockIndex(raw, feedLocations) {
    if (!raw || raw.schema !== INDEX_SCHEMA) throw fail("index_schema");
    if (parseInt(raw.schema_version, 10) !== INDEX_MAJOR) throw fail("index_version");
    var IF = fieldMap(raw.item_fields, ["code", "description", "group", "brand"], "index item");
    var SF = fieldMap(raw.stock_fields, ["item", "location", "qty"], "index stock");
    var labels = {};
    (feedLocations || []).forEach(function (l) { if (l && l.code !== undefined) labels[str(l.code)] = str(l.label); });
    var locs = (raw.locations || []).map(function (code) {
      code = str(code);
      var label = labels[code] || "";
      return { code: code, label: label, sellable: !NOT_SELLABLE_RE.test(code) && !NOT_SELLABLE_RE.test(label) };
    });
    var hasAttrs = IF.category !== undefined && IF.style_code !== undefined;
    var get = function (r, k) { return IF[k] === undefined ? "" : str(r[IF[k]]); };
    var byCode = {}, names = {}, list = [], excluded = 0;
    (raw.items || []).forEach(function (r) {
      var code = get(r, "code");
      if (EXCLUDE_CODES.indexOf(codeKey(code)) >= 0 || (IF.excluded !== undefined && r[IF.excluded] === true)) { excluded++; list.push(null); return; }
      var it = {
        code: code, description: get(r, "description"), group: get(r, "group"), brand: get(r, "brand"),
        category: get(r, "category"), styleCode: get(r, "style_code"), styleName: get(r, "style_name"), gender: get(r, "gender"),
        colour: get(r, "colour"), size: sizeOf(get(r, "size"), get(r, "size_raw")),
        sizeOrder: IF.size_order !== undefined && typeof r[IF.size_order] === "number" ? r[IF.size_order] : null,
        stockNow: 0
      };
      byCode[codeKey(code)] = it;
      names[codeKey(code)] = itemName(function (k) { return get(r, k); });
      list.push(it);
    });
    joinCodes(byCode, names);
    (raw.stock || []).forEach(function (r) {
      var it = list[r[SF.item]], loc = locs[r[SF.location]];
      if (!it || !loc || !loc.sellable) return;
      var q = r[SF.qty];
      if (typeof q === "number" && isFinite(q)) it.stockNow += q;
    });
    return {
      asOf: str(raw.as_of_local), hasAttrs: hasAttrs, labelsRead: !!feedLocations, excluded: excluded,
      notSellable: locs.filter(function (l) { return !l.sellable; }).map(function (l) { return l.label || l.code; }),
      byCode: byCode, items: list.filter(Boolean), placeholders: EXCLUDE_CODES
    };
  }

  // ---- Period helpers. Presets are relative to the file's last day (data_to), clamped to data_from.
  function clampPeriod(p, model) {
    var from = Math.max(p.from, model.dataFrom), to = Math.min(p.to, model.dataTo);
    return { from: from, to: to, clamped: from !== p.from || to !== p.to };
  }
  function presets(model) {
    var cur = monthOf(model.dataTo), out = {};
    out.this_month = { label: "This month", from: monthStart(cur), to: model.dataTo };
    out.last_month = { label: "Last month", from: monthStart(addMonths(cur, -1)), to: monthEnd(addMonths(cur, -1)) };
    out.last_3_months = { label: "Last 3 months", from: monthStart(addMonths(cur, -3)), to: monthEnd(addMonths(cur, -1)) };
    out.year_to_date = { label: "Year to date", from: dayNum(cur.slice(0, 4) + "-01-01"), to: model.dataTo };
    Object.keys(out).forEach(function (k) { var c = clampPeriod(out[k], model); out[k].from = c.from; out[k].to = c.to; });
    return out;
  }
  // The same number of days immediately before; null when any of it falls before data_from.
  function previousPeriod(from, to, model) {
    var len = to - from + 1, p = { from: from - len, to: from - 1 };
    return p.from < model.dataFrom ? null : p;
  }

  // ---- Measures
  function zero() { return { units: 0, sales: 0, cost: 0, fees: 0, returnedUnits: 0, returnedSales: 0, noCost: 0 }; }
  function add(t, r) { t.units += r.units; t.sales += r.sales; t.cost += r.cost; t.fees += r.fees; t.returnedUnits += r.returnedUnits; t.returnedSales += r.returnedSales; t.noCost += r.noCost; }
  // Margin % before fees = (sales - cost) / sales; null ("n/a") when sales <= 0.
  function marginPct(t) { return t.sales > 0 ? (t.sales - t.cost) / t.sales : null; }
  // After fees: fees are negative (a cost) in the file, so they are added.
  function marginAfterFeesPct(t) { return t.sales > 0 ? (t.sales - t.cost + t.fees) / t.sales : null; }
  // Weeks of cover = stock now / average weekly units in the period. Stock of 0 or less is "no_stock"
  // (never a negative number of weeks).
  function weeksOfCover(stockNow, units, days) {
    if (stockNow === null || stockNow === undefined) return { state: "no_stock_data", weeks: null };
    if (stockNow <= 0) return { state: "no_stock", weeks: null };
    if (!(units > 0)) return { state: "no_sales", weeks: null };
    return { state: "ok", weeks: stockNow / (units / (days / 7)) };
  }
  // Sales without a cost in AutoCount have no margin: 100% would be wrong.
  function finish(t, days, stockNow) {
    t.without = t.noCost > 0 && t.noCost >= t.sales;
    t.marginPct = t.without ? null : marginPct(t);
    t.marginAfterFeesPct = t.without ? null : marginAfterFeesPct(t);
    t.stockNow = stockNow === undefined ? null : stockNow;
    t.cover = weeksOfCover(t.stockNow, t.units, days);
    return t;
  }

  /* ---- What is one product: the one rule, for every page of the Hub (#292 row 132).
   * Items of one brand with the same style number are one product. So are its style numbers with the same name: AutoCount gives the
   * men's and the women's of a style a number each. A number is known by the name that most of its items have, so one item with
   * another spelling joins nothing else. An item without a number goes by its own name.
   * nameKey: how names are compared. Capitals, spaces, signs and the words for men's and women's do not count, but for the signs that
   * make another model: a plus (Stove 2 and Stove 2+), a point between two digits, and any other sign between two digits (1/2 is not 12).
   * Nor does the s at the end of a word (Tech Top and Tech Tops), but it does after another s (Cross) and in up to three letters (Gas,
   * and Lamp 25GT and Lamp 25GTS, which are two models). */
  var FOR_WHOM = /\b(?:WO)?MEN'?S?\b|\b[MW]'S\b/g, SPELLINGS = { CREWE: "CREW" };
  function plainName(name) { return str(name).toUpperCase().replace(/[\u2018\u2019]/g, "'"); }
  function signs(name) {
    return name.replace(/[^A-Z0-9+]+/g, function (sign, at, all) { return /\d/.test(all.charAt(at - 1)) && /\d/.test(all.charAt(at + sign.length)) ? (sign === "." ? "." : "-") : ""; });
  }
  function oneOf(word) {
    var w = word.length > 3 ? word.replace(/([^S])S$/, "$1") : word;
    return Object.prototype.hasOwnProperty.call(SPELLINGS, w) ? SPELLINGS[w] : w;
  }
  function nameKey(name) { return signs(plainName(name).replace(FOR_WHOM, " ").replace(/'S\b/g, "S").replace(/[A-Z]+/g, oneOf)); }
  // The key with the highest count; of equal ones the first by name, so the answer never depends on the order of the list.
  function most(counts) { return Object.keys(counts).sort(function (a, b) { return counts[b] - counts[a] || (a < b ? -1 : 1); })[0] || ""; }
  function count(counts, k) { counts[k] = (counts[k] || 0) + 1; }

  /* products(index) -> { of(code) -> { key, name, alone: it has no style name or number (or is not in the list), so it stands by itself,
   *   style: which style number of the product it is, styleCode, title: that style in words, colour, size, sizeOrder, category,
   *   stock and productStock: in stock now, of the item and of all items of the product, null without a figure,
   *   codes: every code of the item, the first one is its name in a list; its stock is that of all of them } }.
   * index = parseStockIndex() or the buying tools' parseItemIndex(), or null: then every item stands by itself. */
  var GENDERS = { M: "Men", W: "Women", U: "Unisex", K: "Kids" };
  var productsKept = typeof WeakMap === "function" ? new WeakMap() : null;
  function products(index) {
    var kept = index && productsKept && productsKept.get(index);
    if (kept) return kept;
    var items = index ? Object.keys(index.byCode).map(function (k) { return index.byCode[k]; }) : [], general = {}, names = {}, by = {}, groups = {};
    // A name that is only the word for a category, letter by letter (BOTTLES), says nothing about the product.
    var word = function (name) { return signs(plainName(name).replace(FOR_WHOM, " ")); };
    items.forEach(function (it) { general[word(it.category)] = 1; });
    var nameOf = function (it) { return general[word(it.styleName)] ? "" : nameKey(it.styleName); }, number = function (it) { return codeKey(it.brand) + "|" + codeKey(it.styleCode); };
    items.forEach(function (it) { if (codeKey(it.styleCode) && nameOf(it)) count(names[number(it)] = names[number(it)] || {}, nameOf(it)); });
    items.forEach(function (it) {
      var has = !!codeKey(it.brand), no = has && !!codeKey(it.styleCode), name = no ? most(names[number(it)] || {}) : has ? nameOf(it) : "";
      var key = name ? "P|" + codeKey(it.brand) + "|" + name : no ? "S|" + number(it) : "I|" + codeKey(it.code), g = groups[key] = groups[key] || { key: key, alone: !name && !no, names: {}, whom: {}, cats: {}, stock: null };
      if (typeof it.stockNow === "number") g.stock = (g.stock || 0) + it.stockNow;
      if (it.styleName) { count(g.names, it.styleName); g.whom[(plainName(it.styleName).match(FOR_WHOM) || []).join(" ")] = 1; }
      if (it.category) count(g.cats, it.category);
      by[codeKey(it.code)] = { it: it, g: g, style: no ? codeKey(it.styleCode) : "" };
    });
    Object.keys(groups).forEach(function (k) {
      var g = groups[k], name = most(g.names);
      // Men's and women's together: the name of both is the one without that word.
      if (Object.keys(g.whom).length > 1) name = name.replace(/[\u2018\u2019]/g, "'").replace(new RegExp(FOR_WHOM.source, "gi"), " ").replace(/\s+/g, " ").trim();
      g.name = name; g.category = most(g.cats);
    });
    kept = { of: function (code) {
      var x = by[codeKey(code)], it = x && x.it;
      if (!x) return { key: "I|" + codeKey(code), name: "", alone: true, style: "", styleCode: "", title: "", brief: "", colour: "", size: "", sizeOrder: null, category: "", stock: null, productStock: null, codes: [code] };
      var codes = it.codes || [it.code], stocks = codes.map(function (c) { return by[codeKey(c)].it.stockNow; }).filter(function (n) { return typeof n === "number"; });
      return { key: x.g.key, name: (x.g.alone ? it.description : "") || x.g.name || it.description || it.code, alone: x.g.alone, style: x.style, styleCode: str(it.styleCode), title: [it.styleName || "No style name", GENDERS[it.gender] || it.gender, it.styleCode].filter(Boolean).join(" \u00b7 "), brief: [str(it.styleName) && codeKey(it.styleName) !== codeKey(x.g.name) ? it.styleName : "", GENDERS[it.gender] || it.gender, it.styleCode].filter(Boolean).join(" \u00b7 "), colour: str(it.colour), size: str(it.size), sizeOrder: it.sizeOrder === undefined ? null : it.sizeOrder, category: x.g.category, stock: stocks.length ? stocks.reduce(function (n, v) { return n + v; }, 0) : null, productStock: x.g.stock, codes: codes };
    } };
    if (index && productsKept) productsKept.set(index, kept);
    return kept;
  }
  /* styles(list): the sizes of one product by style number, the most units first. list = what of() gives with units on it
   * -> [{ key, styleCode, title, units, list }]. */
  function styles(list) {
    var by = {};
    list.forEach(function (x) { var s = by[x.of.style] = by[x.of.style] || { key: x.of.style, styleCode: x.of.styleCode, title: x.of.title, brief: x.of.brief, units: 0, list: [] }; s.units += x.units; s.list.push(x); });
    return Object.keys(by).map(function (k) { return by[k]; }).sort(function (a, b) { return b.units - a.units || (a.key < b.key ? -1 : 1); });
  }

  /* grids(styles, XBCharts): what styles() gives as HTML, for every page: a grid of colours by sizes for each style, sold and in stock now. */
  function noGrid(list) { return list.every(function (st) { return st.list.every(function (x) { return !x.of.colour && !x.of.size; }); }); }
  function grids(list, XC) {
    var place = function (x) { return x.of.sizeOrder === null ? 1e9 : x.of.sizeOrder; }, sizeOfItem = function (x) { return x.of.size || "One size"; };
    if (noGrid(list)) return '<p class="small muted">The item list has no sizes or colours for it.</p>';
    return list.map(function (st) {
      var cols = [], rows = {};
      st.list.slice().sort(function (a, b) { return place(a) - place(b); }).forEach(function (x) { if (cols.indexOf(sizeOfItem(x)) < 0) cols.push(sizeOfItem(x)); });
      st.list.forEach(function (x) {
        var k = x.of.colour || "No colour", r = rows[k] = rows[k] || { name: k, units: 0, by: {} }, c = r.by[sizeOfItem(x)] = r.by[sizeOfItem(x)] || { v: 0, left: null };
        r.units += x.units; c.v += x.units;
        if (x.of.stock !== null) c.left = (c.left || 0) + x.of.stock;
      });
      return XC.sizes({ caption: st.brief || st.title, cols: cols, rows: Object.keys(rows).map(function (k) { return rows[k]; }).sort(function (a, b) { return b.units - a.units || (a.name < b.name ? -1 : 1); }).map(function (r) {
        return { name: r.name, cells: cols.map(function (c) { return r.by[c] || null; }) };
      }) });
    }).join("");
  }

  // ---- Item attributes: the stock index first, the item days dictionary as fallback.
  function attrsFor(code, model, index) {
    var own = model.itemByCode[codeKey(code)] || { code: code, description: "", category: "", brand: "", group: "" };
    var ix = index ? index.byCode[codeKey(code)] : null;
    var category = (ix && ix.category) || own.category || NO_CATEGORY;
    var brand = (ix && ix.brand) || own.brand || NO_BRAND;
    var styleCode = ix ? ix.styleCode : "", styleName = ix ? ix.styleName : "";
    var of = products(index).of(code);
    return {
      code: code, matched: !!ix, category: category, brand: brand, styleCode: styleCode,
      styleName: styleName || (ix ? ix.description : own.description) || code,
      description: (ix && ix.description) || own.description, colour: ix ? ix.colour : "", size: ix ? ix.size : "",
      sizeOrder: ix ? ix.sizeOrder : null, group: (ix && ix.group) || own.group,
      productKey: of.key, productName: of.name || own.description || code, of: of,
      stockNow: ix ? ix.stockNow : null
    };
  }
  function prepare(model) {
    if (!model.itemByCode) {
      model.itemByCode = {};
      model.items.forEach(function (it) { model.itemByCode[codeKey(it.code)] = it; });
    }
    return model;
  }

  function matchesQuery(a, q) {
    if (!q) return true;
    var hay = [a.code, codeWords(a.of.codes), a.description, a.styleName, a.productName, a.styleCode, a.brand, a.category].join("|").toLowerCase();
    return q.toLowerCase().split(/\s+/).filter(Boolean).every(function (w) { return hay.indexOf(w) >= 0; });
  }
  function selectedChannels(model, names) {
    var all = model.channels.map(function (c) { return c.name; });
    if (!names || !names.length) return all;
    return names.filter(function (n) { return all.indexOf(n) >= 0; });
  }
  function rowsIn(model, from, to, chans) {
    return model.rows.filter(function (r) { return r.day >= from && r.day <= to && chans.indexOf(r.channel) >= 0 && EXCLUDE_CODES.indexOf(codeKey(r.item)) < 0; });
  }

  /* skus (one for each code that sold) -> items: the codes of one item added up in one line, with the stock of all its codes. */
  function bestFirst(x, y) { return y.units - x.units || (x.sizeOrder === null ? 1e9 : x.sizeOrder) - (y.sizeOrder === null ? 1e9 : y.sizeOrder) || x.code.localeCompare(y.code); }
  function oneEach(skus, days) {
    var by = {}, out = [];
    skus.forEach(function (s) {
      if (s.of.codes.length < 2) { out.push(s); return; }
      var k = codeKey(s.of.codes[0]), t = by[k];
      if (!t) out.push(t = by[k] = Object.assign({}, s, zero(), { code: codeWords(s.of.codes) }));
      add(t, s); t.consignment = t.consignment || s.consignment;
    });
    Object.keys(by).forEach(function (k) { finish(by[k], days, by[k].of.stock); });
    return out.sort(bestFirst);
  }
  // Which line of the table an item is in. By product, a line is the product itself.
  function groupKey(a, groupBy) { return groupBy === "product" ? a.productKey : groupBy === "brand" ? a.brand : a.category; }
  // Sums per group key -> product key -> SKU over a set of rows.
  function aggregate(rows, model, index, groupBy, query) {
    var groups = {}, cache = {};
    rows.forEach(function (r) {
      var a = cache[r.item] || (cache[r.item] = attrsFor(r.item, model, index));
      if (!matchesQuery(a, query)) return;
      var gk = groupKey(a, groupBy);
      var g = groups[gk] || (groups[gk] = { key: gk, t: zero(), products: {} });
      var p = g.products[a.productKey] || (g.products[a.productKey] = { key: a.productKey, a: a, t: zero(), skus: {} });
      var s = p.skus[r.item] || (p.skus[r.item] = { a: a, t: zero() });
      add(g.t, r); add(p.t, r); add(s.t, r);
    });
    return groups;
  }

  // Stock now per group and per product: every index item of the group (and of the style), sold or not.
  // Same attribute rule as the sold rows (index first, item days dictionary as fallback), so a group's
  // stock and its sales always land under the same name. A search filters stock by the same words.
  function stockMaps(model, index, groupBy, query) {
    var byGroup = {}, byProduct = {};
    if (!index) return null;
    index.items.forEach(function (ix) {
      var a = attrsFor(ix.code, model, index);
      if (!matchesQuery(a, query)) return;
      var gk = groupKey(a, groupBy);
      byGroup[gk] = (byGroup[gk] || 0) + ix.stockNow;
      var pk = gk + "\u0000" + a.productKey;
      byProduct[pk] = (byProduct[pk] || 0) + ix.stockNow;
    });
    return { byGroup: byGroup, byProduct: byProduct };
  }

  function sparkline(model, index, groupBy, chans, to, query) {
    var last = monthOf(to), months = [], out = {};
    for (var k = SPARK_MONTHS - 1; k >= 0; k--) months.push(addMonths(last, -k));
    months.forEach(function (ym, i) {
      var from = Math.max(monthStart(ym), model.dataFrom), end = Math.min(monthEnd(ym), model.dataTo);
      if (end < from) return;
      var g = aggregate(rowsIn(model, from, end, chans), model, index, groupBy, query);
      Object.keys(g).forEach(function (gk) {
        var s = out[gk] || (out[gk] = months.map(function (m) { return { month: m, sales: null, marginPct: null }; }));
        s[i].sales = g[gk].t.sales; s[i].marginPct = marginPct(g[gk].t);
      });
    });
    return { months: months, byGroup: out };
  }

  /* buildView(model, index, opts) -> everything the tab shows.
   * opts: { from, to (day numbers, inclusive), channels: [names] (empty = all), groupBy: "product"|"category"|"brand", query }
   * index may be null (stock index missing or not shared): stock columns then show "not available". */
  function buildView(model, index, opts) {
    prepare(model);
    var groupBy = GROUPS.some(function (g) { return g[0] === opts.groupBy; }) ? opts.groupBy : GROUPS[0][0];
    var per = clampPeriod({ from: opts.from, to: opts.to }, model);
    var from = per.from, to = per.to, days = to - from + 1;
    if (days < 1) throw fail("period", "end before start");
    var chans = selectedChannels(model, opts.channels);
    var query = str(opts.query).trim();
    var rows = rowsIn(model, from, to, chans);
    var groups = aggregate(rows, model, index, groupBy, query);
    var stock = stockMaps(model, index, groupBy, query);
    var prev = previousPeriod(from, to, model);
    var prevGroups = prev ? aggregate(rowsIn(model, prev.from, prev.to, chans), model, index, groupBy, query) : null;
    var spark = sparkline(model, index, groupBy, chans, to, query);
    var total = zero(), totalStock = stock ? 0 : null, matchedUnits = 0, allUnits = 0, unmatched = {};
    var catsByProduct = {};

    var list = Object.keys(groups).map(function (gk) {
      var g = groups[gk];
      // A group with no item in the stock index has unknown stock (null), not 0.
      var gStock = stock && Object.prototype.hasOwnProperty.call(stock.byGroup, gk) ? stock.byGroup[gk] : null;
      var its = Object.keys(g.products).map(function (pk) {
        var p = g.products[pk];
        (catsByProduct[pk] = catsByProduct[pk] || {})[gk] = p.a.productName;
        var pStock = stock && p.a.matched ? (stock.byProduct[gk + "\u0000" + pk] || 0) : null;
        var skus = Object.keys(p.skus).map(function (code) {
          var s = p.skus[code], a = s.a;
          allUnits += Math.abs(s.t.units);
          if (a.matched) matchedUnits += Math.abs(s.t.units); else unmatched[code] = 1;
          return Object.assign(finish(s.t, days, a.matched ? a.stockNow : null), {
            code: code, description: a.description, colour: a.colour, size: a.size, sizeOrder: a.sizeOrder,
            consignment: a.group === CSGN_GROUP, inIndex: a.matched, of: a.of
          });
        }).sort(bestFirst), items = oneEach(skus, days);
        return Object.assign(finish(p.t, days, pStock), {
          key: pk, name: p.a.productName, styles: styles(items), brand: p.a.brand, category: p.a.of.category || p.a.category, inIndex: p.a.matched, alone: p.a.of.alone,
          consignment: skus.some(function (s) { return s.consignment; }), skus: skus, items: items     // skus: one for each code, for its orders; items: what a reader sees
        });
      }).sort(function (x, y) { return y.units - x.units || y.sales - x.sales || x.name.localeCompare(y.name); });
      add(total, g.t);
      if (stock) totalStock += gStock || 0;
      var pg = prevGroups && prevGroups[gk] ? prevGroups[gk].t : (prevGroups ? zero() : null);
      return Object.assign(finish(g.t, days, gStock), {
        key: gk, label: groupBy === "product" ? its[0].name : gk, products: its, spark: spark.byGroup[gk] || null,
        prev: pg ? finish(pg, days, null) : null
      });
    }).sort(function (x, y) { return y.units - x.units || y.sales - x.sales || x.label.localeCompare(y.label); });

    var prevTotal = null;
    if (prevGroups) { prevTotal = zero(); Object.keys(prevGroups).forEach(function (k) { add(prevTotal, prevGroups[k].t); }); finish(prevTotal, days, null); }
    var touched = monthsBetween(from, to);
    var unalloc = { discounts: 0, fees: 0, otherCharges: 0, months: touched };
    model.unallocated.forEach(function (u) {
      if (touched.indexOf(u.month) >= 0 && chans.indexOf(u.channel) >= 0) {
        unalloc.discounts += u.discounts; unalloc.fees += u.fees; unalloc.otherCharges += u.otherCharges;
      }
    });
    // Final or Provisional is the Shopee and Lazada settlement status: it only applies when the marketplace
    // is in the view. Store, Shopify and other sales are complete once the month ends.
    var provisional = chans.indexOf(MARKETPLACE) < 0 ? [] : model.months.filter(function (m) { return touched.indexOf(m.month) >= 0 && m.provisional.length; });
    var splitStyles = Object.keys(catsByProduct).filter(function (pk) { return Object.keys(catsByProduct[pk]).length > 1 && pk.charAt(0) !== "I"; })
      .map(function (pk) { var c = catsByProduct[pk], ks = Object.keys(c).sort(); return { product: c[ks[0]], groups: ks }; });
    return {
      from: from, to: to, fromIso: dayIso(from), toIso: dayIso(to), days: days, clamped: per.clamped,
      channels: chans, groupBy: groupBy, query: query,
      // Fees are marketplace fees, held only on marketplace rows (#520 S3b): any view with the marketplace has a
      // margin after marketplace fees; without it the column would equal Margin %.
      showAfterFees: chans.indexOf(MARKETPLACE) >= 0,
      groups: list, total: finish(total, days, totalStock), prevPeriod: prev ? { fromIso: dayIso(prev.from), toIso: dayIso(prev.to) } : null,
      prevTotal: prevTotal, sparkMonths: spark.months, unallocated: unalloc, provisional: provisional,
      // Items of the list without a style name and number: each has a line of its own, counted once.
      alone: alone(list),
      coverage: { matchedUnits: matchedUnits, units: allUnits, unmatchedItems: Object.keys(unmatched).sort() },
      stockAvailable: !!index, stockAsOf: index ? index.asOf : "", stockLabelsRead: index ? index.labelsRead : false,
      issues: { splitStyles: splitStyles, notInIndex: Object.keys(unmatched).sort() }
    };
  }

  function alone(groups) {
    var seen = {};
    groups.forEach(function (g) { g.products.forEach(function (p) { if (p.alone && p.inIndex) seen[p.key] = 1; }); });
    return Object.keys(seen).length;
  }

  // Monthly totals per channel over the whole file, for the chat (sales, cost, fees and units in cents/units).
  function monthlyByChannel(model) {
    var out = {};
    model.rows.forEach(function (r) {
      var m = monthOf(r.day), k = m + "|" + r.channel, t = out[k] || (out[k] = Object.assign(zero(), { month: m, channel: r.channel }));
      add(t, r);
    });
    return Object.keys(out).sort().map(function (k) { var t = out[k]; t.marginPct = marginPct(t); return t; });
  }

  // The Sales & margin views the snapshots describe. Top sellers reads the per-item file; the others the margin feed.
  var TAB_LABELS = { overview: "Summary", top: "Top sellers", items: "Items and brands", orders: "Order lookup", stores: "Stores", issues: "Data issues" };
  var FEED_TABS = ["overview", "items", "orders", "stores", "issues"];

  function cents(v) { return Math.round(v) / 100; }
  function pct1(v) { return v === null ? "n/a" : Math.round(v * 1000) / 10; }
  function measures(t, withPrev, afterFees) {
    var o = { qty: t.units, sales_sgd: cents(t.sales), cost_sgd: t.without ? "no cost in AutoCount" : cents(t.cost), margin_pct: pct1(t.marginPct) };
    if (t.noCost > 0 && !t.without) o.sales_without_cost_sgd = cents(t.noCost);
    if (t.fees) o.marketplace_fees_sgd = cents(t.fees);
    if (afterFees) o.margin_after_marketplace_fees_pct = pct1(t.marginAfterFeesPct);
    if (t.stockNow !== null && t.stockNow !== undefined) o.stock_now = t.stockNow;
    if (t.cover) o.weeks_of_cover = t.cover.state === "ok" ? Math.round(t.cover.weeks * 10) / 10 : t.cover.state;
    if (withPrev && t.prev) o.previous_period = { qty: t.prev.units, sales_sgd: cents(t.prev.sales), margin_pct: pct1(t.prev.marginPct) };
    return o;
  }
  /* The snapshot the page sends with each question: the view on screen plus month totals per channel.
   * topProducts caps the product list (the page lowers it when the prompt would be too large). */
  function chatSnapshot(view, model, opts) {
    var top = (opts && opts.topProducts) || 40;
    var list = [], byProduct = view.groupBy === "product";
    view.groups.forEach(function (g) { g.products.forEach(function (p) { list.push({ g: byProduct ? p.category : g.label, p: p }); }); });
    list.sort(function (x, y) { return y.p.units - x.p.units || y.p.sales - x.p.sales; });
    return {
      view: {
        period: view.fromIso + " to " + view.toIso + " (" + view.days + " days)", channels: view.channels, grouped_by: view.groupBy,
        search: view.query || "none", previous_period: view.prevPeriod ? view.prevPeriod.fromIso + " to " + view.prevPeriod.toIso : "not available (before the data starts)",
        provisional_months: view.provisional.map(function (m) { return m.month + ": " + m.provisional.map(function (p) { return p.reason; }).join("; "); }),
        stock_now_as_of: view.stockAvailable ? view.stockAsOf : "not available",
        coverage: view.coverage.matchedUnits + " of " + view.coverage.units + " units matched to the item index"
      },
      total: measures(Object.assign({ prev: view.prevTotal }, view.total), true, view.showAfterFees),
      rows: byProduct ? "One line for each product: see top_products." : view.groups.map(function (g) { return Object.assign({ name: g.label }, measures(g, true, view.showAfterFees)); }),
      top_products: list.slice(0, top).map(function (x) {
        return Object.assign({ product: x.p.name, style_code: x.p.styles.map(function (s) { return s.styleCode; }).filter(Boolean).join(", "), brand: x.p.brand, group: x.g, consignment: x.p.consignment, skus: x.p.items.length }, measures(x.p, false, view.showAfterFees));
      }),
      products_listed: Math.min(top, list.length) + " of " + list.length,
      vouchers_and_fees_on_no_item_sgd: { discounts: cents(view.unallocated.discounts), fees: cents(view.unallocated.fees), months: view.unallocated.months },
      // Shipping and other charges on channels other than the marketplace: not sales, not marketplace fees.
      other_charges_not_sales_sgd: { amount: cents(view.unallocated.otherCharges), months: view.unallocated.months },
      months_by_channel: monthlyByChannel(model).map(function (t) { return { month: t.month, channel: t.channel, qty: t.units, sales_sgd: cents(t.sales), cost_sgd: cents(t.cost), margin_pct: pct1(t.marginPct), marketplace_fees_sgd: cents(t.fees) }; }),
      data_from: dayIso(model.dataFrom), data_to: dayIso(model.dataTo), basis: model.basis
    };
  }

  // ---- The other tabs, from the margin feed (sales_margin_feed.json, money in SGD). The page draws these tabs
  // with the same helpers (itemsView, trendRows), so the chat gets exactly the rows on screen. Never orders,
  // documents, marketplace order numbers or customers: Order lookup sends only the month summary,
  // and Data issues sends each list's count and total.
  function sgd(v) { return typeof v === "number" && isFinite(v) ? Math.round(v * 100) / 100 : "n/a"; }
  function pctOf(v) { return typeof v === "number" && isFinite(v) ? Math.round(v * 1000) / 10 : "n/a"; }
  function feedPlatforms(feed, platform) {
    var all = feed.platforms || [];
    return platform === "all" ? all : all.filter(function (p) { return p === platform; });
  }
  function platformKeep(platform) { return function (r) { return platform === "all" || r.platform === platform; }; }
  // Sales and margin by month for the picked platform; the whole marketplace for "all" (the rows of the chart on Summary).
  function trendRows(feed, platform) {
    return (feed.months || []).map(function (m) {
      var f = platform === "all" ? m.whole : m.platforms[platform];
      return { label: m.label, sales: f ? f.sales : 0, before: f ? f.margin_before_fees : null, after: f ? f.margin_after_fees : null, missing: !f };
    });
  }
  // The Items and brands tab: rows for the platform, then the search and brand filter, in the picked sort order.
  // sel: { platform, itemQuery, itemBrand, itemSort, itemDir }
  function itemsView(m, sel) {
    var keep = platformKeep(sel.platform);
    var items = (m.items || []).filter(keep), brands = (m.brands || []).filter(keep);
    var q = str(sel.itemQuery).toLowerCase(), key = sel.itemSort, dir = sel.itemDir;
    var shown = items.filter(function (i) {
      return (!sel.itemBrand || i.brand === sel.itemBrand) && (!q || (i.item_code + " " + i.description).toLowerCase().indexOf(q) >= 0);
    });
    shown.sort(function (a, b) {
      var x = a[key], y = b[key];
      if (typeof x === "string") return dir * x.localeCompare(y);
      return dir * ((x == null ? -Infinity : x) - (y == null ? -Infinity : y));
    });
    return { items: items, brands: brands, shown: shown };
  }
  function kpi(f) {
    if (!f) return { figures: "not in the data" };
    return { sales_sgd: sgd(f.sales), orders: typeof f.orders === "number" ? f.orders : "n/a", margin_before_fees_pct: pctOf(f.margin_before_fees),
      fees_pct_of_sales: pctOf(f.fees_pct_of_sales), profit_after_fees_sgd: sgd(f.profit_after_fees), margin_after_fees_pct: pctOf(f.margin_after_fees) };
  }
  // The summary strip above the tabs: one card per platform, plus the whole month for "All platforms".
  function monthSummary(feed, m, platform) {
    var out = feedPlatforms(feed, platform).map(function (p) {
      var st = m.status[p], held = (m.held_orders || {})[p];
      var o = { card: p };
      if (st) {
        o.status = st.state === "final" ? "final" : "provisional";
        o.status_reasons = st.state === "final" ? [st.final_since ? "Final since " + str(st.final_since) : str(st.reason)] : (st.reasons && st.reasons.length ? st.reasons : [st.reason]).map(str);
        if (st.restated && st.restated.length) o.restated_after_final = st.restated.length;
      }
      if (held && (m.sitegiant || []).indexOf(p) < 0) o.held_orders_note = str(held.text);
      return Object.assign(o, kpi(m.platforms[p]));
    });
    if (platform === "all") out.push(Object.assign({ card: "Whole month" }, kpi(m.whole)));
    return out;
  }
  function byPlatform(rows, ps) {
    var tot = {};
    var list = rows.map(function (r) {
      var o = { name: str(r.name) };
      ps.forEach(function (p) { var v = r.by_platform[p] || 0; tot[p] = (tot[p] || 0) + v; o[p + "_sgd"] = sgd(v); });
      return o;
    });
    if (!list.length) return "none this month";
    var t = { name: "Total" };
    ps.forEach(function (p) { t[p + "_sgd"] = sgd(tot[p] || 0); });
    return list.concat([t]);
  }
  function sumOf(rows, k) { return sgd(rows.reduce(function (n, r) { return n + (typeof r[k] === "number" ? r[k] : 0); }, 0)); }

  /* feedTabSnapshot(feed, tab, sel, opts) -> what the page sends to Claude for a tab other than Top sellers.
   * sel: { month, platform ("all" or a platform), itemQuery, itemBrand, itemSort, itemDir }; opts.topItems caps the item list. */
  function feedTabSnapshot(feed, tab, sel, opts) {
    if (FEED_TABS.indexOf(tab) < 0) throw fail("tab", str(tab));
    var m = (feed.months || []).filter(function (x) { return x.month === sel.month; })[0];
    if (!m) throw fail("month", str(sel.month));
    var platform = sel.platform || "all", ps = feedPlatforms(feed, platform), keep = platformKeep(platform);
    var snap = {
      view: { tab: TAB_LABELS[tab], month: str(m.label), platform: platform === "all" ? "All platforms" : platform, data_as_of: str(feed.as_of_local) },
      month_summary: monthSummary(feed, m, platform)
    };
    if (tab === "overview") {
      snap.trend_by_month = trendRows(feed, platform).map(function (r) {
        return r.missing ? { month: str(r.label), figures: "not in the data" } : { month: str(r.label), sales_sgd: sgd(r.sales), margin_before_fees_pct: pctOf(r.before), margin_after_fees_pct: pctOf(r.after) };
      });
      snap.marketplace_fees = byPlatform(m.fee_items || [], ps);
      snap.vouchers_and_discounts = byPlatform(m.discount_items || [], ps);
    } else if (tab === "items") {
      var iv = itemsView(m, { platform: platform, itemQuery: sel.itemQuery, itemBrand: sel.itemBrand, itemSort: sel.itemSort || "net_sale", itemDir: sel.itemDir || -1 });
      var top = (opts && opts.topItems) || 60;
      snap.view.item_search = str(sel.itemQuery) || "none";
      snap.view.item_brand = str(sel.itemBrand) || "all brands";
      snap.brands = iv.brands.map(function (b) {
        return { brand: str(b.brand), platform: str(b.platform), units: b.units, net_sale_sgd: sgd(b.net_sale), net_margin_pct: pctOf(b.net_margin), fee_share_sgd: sgd(b.fees), margin_after_fees_pct: pctOf(b.margin_after_fees) };
      });
      snap.items = iv.shown.slice(0, top).map(function (i) {
        return { item_code: str(i.item_code), description: str(i.description), platform: str(i.platform), units: i.units, gross_sale_sgd: sgd(i.gross), voucher_share_sgd: sgd(i.discount),
          net_sale_sgd: sgd(i.net_sale), cost_sgd: sgd(i.cost), net_margin_pct: pctOf(i.net_margin), fee_share_sgd: sgd(i.fees), profit_after_fees_sgd: sgd(i.profit_after_fees),
          margin_after_fees_pct: pctOf(i.margin_after_fees), free_gift: !!i.giveaway_lines };
      });
      snap.items_listed = Math.min(top, iv.shown.length) + " of " + iv.shown.length + " shown (" + iv.items.length + " items for this month and platform)";
    } else if (tab === "orders") {
      snap.orders_tab = "The orders and documents on this tab are not sent to Claude.";
    } else if (tab === "stores") {
      var s = feed.stores;
      if (!s || !s.views || !s.views.length) snap.stores = "not in the data";
      else {
        var whose = function (f, out) { return f.own ? Object.assign(out, { whose_figure: str(f.own) }) : out; };      // hub_figures.js: a figure that is AutoCount's says so
        var per = function (views, pickFn) { var o = {}; s.views.forEach(function (vw) { o[str(vw.label)] = views && views[vw.name] ? pickFn(views[vw.name]) : "not in the data"; }); return o; };
        snap.store_weeks = (s.weeks || []).map(function (w) {
          return { week: str(w.week_start) + " to " + str(w.week_end), by_store: per(w.views, function (f) { return whose(f, { sales_sgd: sgd(f.sales), sales_count: f.documents, average_basket_sgd: sgd(f.average_basket) }); }) };
        });
        snap.store_months = (s.months || []).slice().reverse().map(function (mm) {
          return { month: str(mm.month), by_store: per(mm.views, function (f) { return whose(f, { sales_sgd: sgd(f.sales), units: f.units }); }) };
        });
        var latest = (s.weeks || [])[0];
        if (latest) {
          snap.top_items_latest_week = { week_to: str(latest.week_end), by_store: per(latest.views, function (f) {
            return (f.top_items || []).slice(0, 5).map(function (i) { return { item: str(i.description), units: i.units, sales_sgd: sgd(i.sales) }; });
          }) };
        }
      }
    } else if (tab === "issues") {
      var iss = m.issues || {}, list = function (k) { return (iss[k] || []).filter(keep); };
      var nf = list("no_fee_orders"), un = list("unallocated"), gv = list("giveaways");
      snap.issue_counts = {
        invoices_with_products_but_no_fees: { count: nf.length, value_sgd: sumOf(nf, "value") },
        unallocated_vouchers_and_fees: { count: un.length, vouchers_sgd: sumOf(un, "discounts"), fees_sgd: sumOf(un, "fees") },
        fees_posted_on_a_later_document: { count: list("late_deductions").length },
        free_gifts_zero_price: { count: gv.length, cost_sgd: sumOf(gv, "cost") },
        documents_with_returns_and_sales_mixed: { count: list("mixed_sign").length }
      };
      snap.orders_awaiting_reconciliation = Object.keys(m.held_orders || {}).filter(function (p) { return platform === "all" || p === platform; }).map(function (p) {
        var h = m.held_orders[p], os = h.orders || [];
        return { platform: p, count: os.length, amount_sgd: sumOf(os, "amount"), note: str(h.text) };
      });
    }
    return snap;
  }

  /* ---- The view as HTML. sel: { groupBy, sort, dir, open, openP, channels: the channels in words, note, reloadFailed }.
   * ui = the page's own small helpers: { esc, tbar, moreBtn, moreCls, allBtn, shortCls, cls, seg, time, charts: XBCharts }, guide() and
   * under(), the words this view shares with Items and brands, and panel(product) -> { goes, steps, orders, wide } (hub_brands.js), the same as
   * there. CHART: the first TEN lines of the table behind its switch, or as many as the reader asked for, side by side with the picked one (XBCharts.beside); sel.side is what is open there. */
  var CHART = "topLines", TEN = 10, LONG = 200;      // LONG: lines on screen before "Show all"
  var LINES = { product: ["Product", "product", "products"], category: ["Category", "category", "categories"], brand: ["Brand", "brand", "brands"] };
  function many(n, one, more) { return n.toLocaleString("en-SG") + " " + (n === 1 ? one : more); }
  // What one product is, in words: Items and brands (hub_brands.js) says it the same way.
  var WORDS = {
    whole: "Every size and colour of a style is in one line, men's and women's together.",
    sizes: "In a grid of sizes the large figure is what sold in these days and the small one what is in stock now. Red: none left. An empty box: not sold.",
    alone: function (n) { return many(n, "item has", "items have") + " no style name or number in AutoCount, so " + (n === 1 ? "it has" : "each has") + " a line of its own."; }
  };
  function lineId(g) { return "g|" + g.key; }
  function productId(g, p) { return lineId(g) + "|" + p.key; }
  var HEADS = [["units", "Qty"], ["sales", "Sales"], ["marginAfterFeesPct", "Margin after fees"], ["marginPct", "Margin before fees"], ["stockNow", "Stock now"],
    ["cover", "Weeks of cover", 1], ["dUnits", "Qty vs prev", 1], ["dSales", "Sales vs prev", 1], ["dMargin", "Margin before fees vs prev", 1]];
  function money(c) { return cents(c).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function pct(v) { return v === null ? "n/a" : (v * 100).toFixed(1) + "%"; }
  function signed(v, text) { return (v > 0 ? "+" : "") + text; }
  function coverText(cv) { return !cv || cv.state === "no_stock_data" ? "n/a" : cv.state === "no_sales" ? "no sales" : cv.state === "no_stock" ? "0" : cv.weeks >= 100 ? "99+" : cv.weeks.toFixed(1); }
  function change(t, k) {
    var p = t.prev;
    if (!p) return null;
    return k === "dUnits" ? t.units - p.units : k === "dSales" ? t.sales - p.sales : t.marginPct === null || p.marginPct === null ? null : (t.marginPct - p.marginPct) * 100;
  }
  function sparkSvg(s, ui) {
    var vals = (s || []).map(function (x) { return x.sales; }), real = vals.filter(function (v) { return v !== null; });
    if (!real.length) return "";
    var W = 96, H = 26, max = Math.max.apply(null, real.concat([0])), min = Math.min.apply(null, real.concat([0])), span = max - min || 1, step = W / (vals.length - 1 || 1), last = 0, runs = [[]];
    var y = function (v) { return (2 + (H - 4) * (1 - (v - min) / span)).toFixed(1); };
    vals.forEach(function (v, i) { if (v === null) runs.push([]); else { runs[runs.length - 1].push((i * step).toFixed(1) + "," + y(v)); last = i; } });
    return '<svg class="spark" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Sales by month, last 6 months">' + (min < 0 ? '<line x1="0" x2="' + W + '" y1="' + y(0) + '" y2="' + y(0) + '" stroke="var(--line)" stroke-width="1"/>' : "") +
      runs.filter(function (r) { return r.length > 1; }).map(function (r) { return '<polyline fill="none" stroke="var(--accent)" stroke-width="1.5" points="' + r.join(" ") + '"/>'; }).join("") +
      '<circle cx="' + (last * step).toFixed(1) + '" cy="' + y(vals[last]) + '" r="2.5" fill="var(--accent)"/><title>' + ui.esc(s.map(function (x) { return x.month + ": " + (x.sales === null ? "no data" : money(x.sales) + (x.marginPct === null ? "" : ", " + pct(x.marginPct) + " before fees")); }).join("\n")) + "</title></svg>";
  }
  // The same mark as in Items and brands (hub_brands.js partCost).
  function partCost(t) { return t.noCost > 0 && !t.without ? '<div class="small">no cost for S$' + money(t.noCost) + " of its sales, so its margin reads too high</div>" : ""; }
  function cellsOf(t, cols, ui, level) {
    return cols.map(function (c) {
      var k = c[0], v = t[k], text, extra = "";
      if (c[2] && k !== "cover") {
        if (level) return '<td class="n x"></td>';       // products and sizes have no period before
        v = change(t, k);
        text = v === null ? '<span class="muted">n/a</span>' : signed(v, k === "dSales" ? money(v) : k === "dMargin" ? v.toFixed(1) + " pts" : String(v));
      } else if (k === "cover") {
        text = coverText(v); v = null;
        if (t.stockNow === null || t.stockNow > 0) extra = t.cover && t.cover.state === "ok" && t.cover.weeks < 4 ? ' <span class="pill warn">under 4 wks</span>' : "";
      } else if (k === "stockNow") { text = v === null ? '<span class="muted">n/a</span>' : String(v); if (v !== null && v <= 0) extra = ' <span class="pill crit">0 stock</span>'; v = null; }
      else text = k === "units" ? String(v) : k === "sales" ? money(v) : t.without ? '<span class="muted">No cost</span>' : pct(v);
      return '<td class="n' + (c[2] ? " x" : "") + ui.cls(v) + '">' + text + extra + "</td>";
    }).join("") + '<td class="x">' + (level ? "" : sparkSvg(t.spark, ui)) + "</td>";
  }
  function sorted(list, sel) {
    var k = sel.sort, val = function (r) {
      if (k === "label") return r.label || r.name;
      if (k === "cover") return r.cover && r.cover.state === "ok" ? r.cover.weeks : r.cover && r.cover.state === "no_stock" ? 0 : null;
      return k === "dUnits" || k === "dSales" || k === "dMargin" ? change(r, k) : r[k];
    };
    return list.slice().sort(function (a, b) {
      var x = val(a), y = val(b);
      if (typeof x === "string" || typeof y === "string") return sel.dir * String(x).localeCompare(String(y));
      return x === y ? 0 : x === null || x === undefined ? 1 : y === null || y === undefined ? -1 : sel.dir * (x - y);
    });
  }
  // The chart: by sales when the table is sorted by sales, else by units. -> { by, items, says }. When so much came back that these
  // lines sold more than the whole, it says no share.
  function chartOf(view, sel, XC) {
    var k = sel.sort === "sales" ? "sales" : "units", w = LINES[view.groupBy], flat = view.groupBy === "product", side = sel.side || {};
    var lines = biggest(view.groups, k).filter(function (g) { return g[k] > 0; }), top = lines.slice(0, Math.max(TEN, side.shown || 0));
    var got = top.reduce(function (n, g) { return n + g[k]; }, 0), all = view.total[k];
    return { by: k, more: XC.more(CHART, lines.length, side, TEN, w[2]), items: XC.part(lines, side, TEN).map(function (g) { return { key: g.key, name: g.label, note: flat ? "" : many(g.products.length, "product", "products"), v: g[k], value: figure(g, k) }; }),
      says: top.length ? (top.length < lines.length ? "first " + top.length + " of " + many(lines.length, w[1], w[2]) + " by " + k : many(top.length, w[1], w[2]) + " by " + k) + (got <= all ? ", " + Math.round(got / all * 100) + "% of all " + k + " here" : "") : "" };
  }
  function biggest(list, k) { return list.slice().sort(function (a, b) { return b[k] - a[k] || b.sales - a.sales || (a.label || a.name).localeCompare(b.label || b.name); }); }
  function figure(t, k) { return k === "sales" ? "S$" + money(t.sales) : many(t.units, "unit", "units"); }
  function about(t) { return [figure(t, "sales"), t.without ? "no cost in AutoCount" : pct(t.marginPct) + " margin before fees"].join(", "); }
  function big(t) { return { value: figure(t, "units"), sub: t.stockNow === null ? "" : t.stockNow.toLocaleString("en-SG") + " in stock", bad: t.stockNow !== null && t.stockNow <= 0 }; }
  function html(view, sel, ui) {
    var esc = ui.esc, flat = view.groupBy === "product", word = LINES[view.groupBy], cols = HEADS.filter(function (c) { return view.showAfterFees || c[0] !== "marginAfterFeesPct"; }), n = cols.length + 2, chips = [], says = [], open = [], un = view.unallocated, iss = view.issues;
    var prev = "Change against " + (view.prevPeriod ? view.prevPeriod.fromIso + " to " + view.prevPeriod.toIso : "the previous period, which starts before the data");
    if (sel.reloadFailed) chips.push('<span class="pill crit">Last reload failed: showing the earlier files</span>');
    if (view.provisional.length) says.push("Marketplace provisional. " + view.provisional.map(function (m) { return m.month + ": " + m.provisional.map(function (p) { return p.reason; }).join("; "); }).join(". ") + ".");
    if (view.clamped) chips.push('<span class="pill">Period trimmed to the days in the data</span>');
    if (sel.note) open.push(sel.note);     // the item list could not be read
    if (flat && view.stockAvailable) says.push(WORDS.whole);
    if (un.discounts || un.fees) open.push("Vouchers and fees on no item, " + un.months.join(", ") + ": S$" + money(un.discounts) + " and S$" + money(un.fees) + ". They are in the month's sales and fees but in no row here.");
    if (un.otherCharges) says.push("Other charges, such as Shopify shipping: S$" + money(un.otherCharges) + ". Not sales and not fees.");
    function head(sorts, first) {
      return "<thead><tr>" + [["label", first || word[0]]].concat(cols).map(function (c) {
        var on = sorts && sel.sort === c[0];
        return "<th" + (sorts ? "" : " data-nosort") + ' class="' + (sorts ? "sort" : "") + (c[0] === "label" ? "" : " n") + (c[2] ? " x" : "") + '"' + (sorts ? ' data-key="' + c[0] + '" tabindex="0" aria-sort="' + (on ? (sel.dir < 0 ? "descending" : "ascending") : "none") + '"' : "") + (c[0].charAt(0) === "d" ? ' title="' + esc(prev) + '"' : "") + ">" + c[1] + (on ? (sel.dir < 0 ? " \u2193" : " \u2191") : "") + "</th>";
      }).join("") + '<th class="x"' + (sorts ? "" : " data-nosort") + ">Last 6 months</th></tr></thead>";
    }
    function opener(on) { return '<span class="tw" data-xskip>' + (on ? "\u25be" : "\u25b8") + "</span> "; }
    function sku(s, one) {
      var under = one ? [s.code] : [s.colour, s.size, s.code], name = one ? [s.colour, s.size].filter(Boolean).join(" \u00b7 ") : "";
      return '<tr class="sku"><td data-raw>' + esc(name || s.description || s.code) + '<div class="muted small">' + esc(under.filter(Boolean).join(" \u00b7 ")) + (s.consignment ? " \u00b7 consignment" : "") + "</div>" + partCost(s) + "</td>" + cellsOf(s, cols, ui, 1) + "</tr>";
    }
    // The sizes of a product, under the name of their style when there is more than one.
    function sizes(p) {
      return p.styles.map(function (st) {
        return (p.styles.length > 1 ? '<tr class="sku"><td colspan="' + n + '" class="empty" data-raw><strong>' + esc(st.title) + '</strong> <span class="muted small">' + many(st.units, "unit", "units") + "</span></td></tr>" : "") + st.list.map(function (x) { return sku(x, !p.alone); }).join("");
      }).join("");
    }
    // t = the figures of the line: the product's own, or with its change and six months where every line is a product.
    function product(p, id, t, cls, shut) {
      var on = !shut && !!sel.openP[id], more = on ? ui.panel(p) : null, nums = p.styles.map(function (x) { return x.styleCode; }).filter(Boolean);
      return '<tr class="prod' + cls + '" data-openp="' + esc(id) + '" tabindex="0" aria-expanded="' + on + '"><td data-raw>' + opener(on) + esc(p.name) + '<div class="muted small">' + esc(p.brand) + (nums.length ? " \u00b7 " + esc(nums.slice(0, 3).join(", ")) + (nums.length > 3 ? " and " + (nums.length - 3) + " more" : "") : "") + " \u00b7 " + many(p.items.length, "size or colour", "sizes and colours") +
        (p.consignment ? ' \u00b7 <span class="pill warn">consignment</span>' : "") + (p.inIndex ? "" : " \u00b7 not in the item list") + "</div>" + partCost(p) + "</td>" + cellsOf(t, cols, ui, flat ? 0 : 1) + "</tr>" +
        (on ? more.wide(n, figures(p.name, t, flat ? 0 : 1, sizes(p), LINES.product[0]) + more.steps + (more.orders || ""), cls) : "");
    }
    function line(g, cls, shut) {
      var id = lineId(g), on = !shut && !!sel.open[id];
      if (flat) return product(g.products[0], productId(g, g.products[0]), g, cls, shut);
      return '<tr class="grp' + cls + '" data-open="' + esc(id) + '" tabindex="0" aria-expanded="' + on + '"><td>' + opener(on) + esc(g.label) + '<span class="muted small" data-xskip> \u00b7 ' + many(g.products.length, "product", "products") + "</span></td>" + cellsOf(g, cols, ui) + "</tr>" +
        (on ? sorted(g.products, sel).map(function (p) { return product(p, productId(g, p), p, ""); }).join("") : "");
    }
    // Beside the chart: the picked line, with the same figures as the table. The table behind the chart has none open.
    var XC = ui.charts, chart = chartOf(view, sel, XC), drawn = chart.items.length > 0 && XC.view(CHART) === "chart", side = sel.side || {};
    function figures(name, t, level, rows, first) {
      return '<div class="scroll"><table class="top" data-dressed data-noexport>' + head(false, first) + "<tbody><tr><td data-raw>" + esc(name) + "</td>" + cellsOf(t, cols, ui, level) + "</tr>" + rows + "</tbody></table></div>";
    }
    // What a product is, in words. Its style numbers stand over its sizes; without sizes, here.
    function what(p) {
      return (noGrid(p.styles) ? p.styles.map(function (x) { return x.styleCode; }).filter(Boolean) : []).concat(many(p.items.length, "size or colour", "sizes and colours"), p.consignment ? "consignment" : [], p.inIndex ? [] : "not in the item list, so no stock figure");
    }
    function detail(p, t) {
      var more = ui.panel(p);
      return (flat ? "" : '<p class="small muted">' + esc(what(p).join(" \u00b7 ")) + "</p>") + more.goes + grids(p.styles, XC) +
        '<div class="xbc-folds">' + XC.fold(CHART, side, "figures", "Every figure, by size and colour", function () { return figures(p.name, t, flat ? 0 : 1, sizes(p), LINES.product[0]); }) + XC.fold(CHART, side, "steps", "Each step from price to margin", function () { return more.steps; }) +
        (more.orders ? XC.fold(CHART, side, "orders", "Its orders", function () { return more.orders; }) : "") + "</div>";
    }
    function picked(key) {
      var g = view.groups.filter(function (x) { return x.key === key; })[0], p = g.products[0], k = chart.by, other = k === "sales" ? "units" : "sales", after = view.showAfterFees && !g.without ? pct(g.marginAfterFeesPct) + " after Shopee and Lazada fees" : "";
      if (flat) return { title: g.label, big: big(g), about: [[p.brand, p.category].concat(what(p)).filter(Boolean).join(" \u00b7 "), [about(g), after].filter(Boolean).join(", ")], html: detail(p, g) };
      return { title: g.label, big: big(g), about: [[about(g), after].filter(Boolean).join(", ")], best: { label: "Best products of " + g.label, word: "products", items: biggest(g.products, k).map(function (x) {
        return { key: x.key, name: x.name, note: view.groupBy === "brand" ? x.category : x.brand, v: x[k], value: figure(x, k), sub: figure(x, other) + ", " + (x.without ? "no cost" : pct(x.marginPct)), extra: x.stockNow === null ? { value: "n/a", sub: "in stock" } : { value: x.stockNow.toLocaleString("en-SG"), sub: "in stock", bad: x.stockNow <= 0 } };
      }), detail: function (id) { var x = g.products.filter(function (y) { return y.key === id; })[0]; return detail(x, x); } },
        foot: XC.fold(CHART, side, "whole", "Every figure of this " + word[1], function () { return figures(g.label, g, 0, ""); }) };
    }
    var body = sorted(view.groups, sel).map(function (g, i) { return line(g, i >= LONG ? " older" : "", drawn); }).join("");
    if (iss.notInIndex.length && !view.stockAvailable) open.push("The item list is not here, so every size has a line of its own.");
    else if (view.alone) says.push(WORDS.alone(view.alone));
    if (drawn) says.push(WORDS.sizes);
    var issues = iss.splitStyles.length + iss.notInIndex.length, groups = ui.groups || GROUPS;
    return '<div class="panel-head"><div><h2>Top sellers</h2><p class="note">' + esc(view.fromIso) + " to " + esc(view.toIso) + " \u00b7 " + esc(sel.channels) + (drawn ? " \u00b7 " + esc(chart.says) : "") + (view.provisional.length ? " \u00b7 Marketplace provisional" : "") + '</p></div><div class="picks">' + ui.seg("data-tgroup", groups, view.groupBy, "Group by") + "</div></div>" + (chips.length ? '<div class="chips">' + chips.join("") + "</div>" : "") + open.map(function (t) { return '<p class="facts" data-keep>' + esc(t) + "</p>"; }).join("") + says.map(function (t) { return '<p class="facts">' + esc(t) + "</p>"; }).join("") +
      ui.tbar(groups.filter(function (g) { return g[0] === view.groupBy; })[0][1], (drawn ? chart.more : (view.groups.length > LONG ? ui.allBtn("top", view.groups.length, word[2]) : "") + ui.moreBtn("top")) + (chart.items.length ? XC.viewSwitch(CHART) : "")) +
      (drawn ? '<div class="xbc-view">' + XC.beside({ id: CHART, label: "Best sellers", items: chart.items, side: side, stack: flat, more: chart.more, panel: picked }) + "</div>" : "") +
      '<div class="scroll cx' + ui.moreCls("top") + ui.shortCls("top") + (drawn ? XC.away(CHART) : "") + '"><table class="top" data-ttitle="Top sellers" data-box="itemGuide">' + head(true) + "<tbody>" + (body || '<tr><td colspan="' + n + '" class="empty">No sales in this period for these channels' + (view.query ? " and this search" : "") + ".</td></tr>") +
      '<tr class="total"><td>Total</td>' + cellsOf(Object.assign({ prev: view.prevTotal }, view.total), cols, ui) + "</tr></tbody></table></div>" + ui.under() +
      '<p class="facts"' + (view.stockAvailable ? "" : " data-keep") + ">" + esc([view.coverage.matchedUnits.toLocaleString("en-SG") + " of " + view.coverage.units.toLocaleString("en-SG") + " units matched to the item list", view.stockAvailable ? "Stock as of " + ui.time(view.stockAsOf) : "Stock now: not available"].join(" \u00b7 ")) + "</p>" +
      (issues ? '<details class="issues"><summary>Data issues in this view (' + issues + ")</summary>" +
        (iss.splitStyles.length ? '<p class="note">Products whose sizes sit in more than one ' + word[1] + " (shown under each):</p><ul>" + iss.splitStyles.map(function (s) { return "<li>" + esc(s.product) + ": " + esc(s.groups.join(", ")) + "</li>"; }).join("") + "</ul>" : "") +
        (iss.notInIndex.length ? '<p class="note" data-raw>Items sold but not in the item list, so each is its own product with no stock figure (' + iss.notInIndex.length + "): " + esc(iss.notInIndex.slice(0, 40).join(", ")) + (iss.notInIndex.length > 40 ? " \u2026" : "") + "</p>" : "") + "</details>" : "") + ui.guide();
  }

  return {
    html: html, GROUPS: GROUPS, products: products, styles: styles, GENDERS: GENDERS, grids: grids, WORDS: WORDS, CHART: CHART,
    ITEM_DAYS_SCHEMA: ITEM_DAYS_SCHEMA, INDEX_SCHEMA: INDEX_SCHEMA, NOT_YET: NOT_YET, NO_CATEGORY: NO_CATEGORY, CSGN_GROUP: CSGN_GROUP,
    dayNum: dayNum, dayIso: dayIso, parseItemDays: parseItemDays, parseStockIndex: parseStockIndex, sizeOf: sizeOf, itemName: itemName, joinCodes: joinCodes, codeWords: codeWords,
    presets: presets, previousPeriod: previousPeriod, marginPct: marginPct, marginAfterFeesPct: marginAfterFeesPct,
    weeksOfCover: weeksOfCover, buildView: buildView, monthlyByChannel: monthlyByChannel,
    chatSnapshot: chatSnapshot,
    TAB_LABELS: TAB_LABELS, FEED_TABS: FEED_TABS, trendRows: trendRows, itemsView: itemsView, feedTabSnapshot: feedTabSnapshot
  };
});
