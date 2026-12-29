/* XB Performance Hub, Sales & margin page: "Top sellers" view logic and the Ask Claude views (#246).
 *
 * Pure functions only (html() gives text): no DOM, no network, no clock, no module state. The private dashboard page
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
  // AutoCount's placeholder item, left out of every view (owner, 8 Nov 2026; same list as the stock dashboard).
  var EXCLUDE_CODES = ["DEFAULT ITEM", "NOT IN AUTOCOUNT YET"];
  var PACKAGING = ["PKG", "BOX", "PEG"];   // how an item is packed, typed into AutoCount's size field (#292 row 143)
  // Stock now leaves out stock that is not available to sell: in-transit and defective locations.
  var NOT_SELLABLE_RE = /transit|defect/i;
  var MARKETPLACE = "marketplace";
  var SPARK_MONTHS = 6;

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
    var byCode = {}, list = [], excluded = 0;
    (raw.items || []).forEach(function (r) {
      var code = get(r, "code");
      if (EXCLUDE_CODES.indexOf(codeKey(code)) >= 0 || (IF.excluded !== undefined && r[IF.excluded] === true)) { excluded++; list.push(null); return; }
      var it = {
        code: code, description: get(r, "description"), group: get(r, "group"), brand: get(r, "brand"),
        category: get(r, "category"), styleCode: get(r, "style_code"), styleName: get(r, "style_name"),
        colour: get(r, "colour"), size: sizeOf(get(r, "size"), get(r, "size_raw")),
        sizeOrder: IF.size_order !== undefined && typeof r[IF.size_order] === "number" ? r[IF.size_order] : null,
        stockNow: 0
      };
      byCode[codeKey(code)] = it;
      list.push(it);
    });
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

  // ---- Item attributes: the stock index first, the item days dictionary as fallback.
  function attrsFor(code, model, index) {
    var own = model.itemByCode[codeKey(code)] || { code: code, description: "", category: "", brand: "", group: "" };
    var ix = index ? index.byCode[codeKey(code)] : null;
    var category = (ix && ix.category) || own.category || NO_CATEGORY;
    var brand = (ix && ix.brand) || own.brand || NO_BRAND;
    var styleCode = ix ? ix.styleCode : "", styleName = ix ? ix.styleName : "";
    var key = styleCode ? "S|" + codeKey(brand) + "|" + codeKey(styleCode)
      : styleName ? "N|" + codeKey(brand) + "|" + codeKey(styleName) : "I|" + codeKey(code);
    return {
      code: code, matched: !!ix, category: category, brand: brand, styleCode: styleCode,
      styleName: styleName || (ix ? ix.description : own.description) || code,
      description: (ix && ix.description) || own.description, colour: ix ? ix.colour : "", size: ix ? ix.size : "",
      sizeOrder: ix ? ix.sizeOrder : null, group: (ix && ix.group) || own.group, productKey: key,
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
    var hay = [a.code, a.description, a.styleName, a.styleCode, a.brand, a.category].join("|").toLowerCase();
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

  // Sums per group key -> product key -> SKU over a set of rows.
  function aggregate(rows, model, index, groupBy, query) {
    var groups = {}, cache = {};
    rows.forEach(function (r) {
      var a = cache[r.item] || (cache[r.item] = attrsFor(r.item, model, index));
      if (!matchesQuery(a, query)) return;
      var gk = groupBy === "brand" ? a.brand : a.category;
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
      var gk = groupBy === "brand" ? a.brand : a.category;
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
   * opts: { from, to (day numbers, inclusive), channels: [names] (empty = all), groupBy: "category"|"brand", query }
   * index may be null (stock index missing or not shared): stock columns then show "not available". */
  function buildView(model, index, opts) {
    prepare(model);
    var groupBy = opts.groupBy === "brand" ? "brand" : "category";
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
      var products = Object.keys(g.products).map(function (pk) {
        var p = g.products[pk];
        (catsByProduct[pk] = catsByProduct[pk] || {})[gk] = p.a.styleName;
        var pStock = stock && p.a.matched ? (stock.byProduct[gk + "\u0000" + pk] || 0) : null;
        var skus = Object.keys(p.skus).map(function (code) {
          var s = p.skus[code], a = s.a;
          allUnits += Math.abs(s.t.units);
          if (a.matched) matchedUnits += Math.abs(s.t.units); else unmatched[code] = 1;
          return Object.assign(finish(s.t, days, a.matched ? a.stockNow : null), {
            code: code, description: a.description, colour: a.colour, size: a.size, sizeOrder: a.sizeOrder,
            consignment: a.group === CSGN_GROUP, inIndex: a.matched
          });
        }).sort(function (x, y) { return y.units - x.units || (x.sizeOrder === null ? 1e9 : x.sizeOrder) - (y.sizeOrder === null ? 1e9 : y.sizeOrder) || x.code.localeCompare(y.code); });
        return Object.assign(finish(p.t, days, pStock), {
          key: pk, name: p.a.styleName, styleCode: p.a.styleCode, brand: p.a.brand, inIndex: p.a.matched,
          consignment: skus.some(function (s) { return s.consignment; }), skus: skus
        });
      }).sort(function (x, y) { return y.units - x.units || y.sales - x.sales || x.name.localeCompare(y.name); });
      add(total, g.t);
      if (stock) totalStock += gStock || 0;
      var pg = prevGroups && prevGroups[gk] ? prevGroups[gk].t : (prevGroups ? zero() : null);
      return Object.assign(finish(g.t, days, gStock), {
        key: gk, label: gk, products: products, spark: spark.byGroup[gk] || null,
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
      coverage: { matchedUnits: matchedUnits, units: allUnits, unmatchedItems: Object.keys(unmatched).sort() },
      stockAvailable: !!index, stockAsOf: index ? index.asOf : "", stockLabelsRead: index ? index.labelsRead : false,
      issues: { splitStyles: splitStyles, notInIndex: Object.keys(unmatched).sort() }
    };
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
  var TAB_LABELS = { overview: "Trend and fees", top: "Top sellers", items: "Items and brands", orders: "Order drill-down", stores: "Stores", issues: "Data issues" };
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
    var products = [];
    view.groups.forEach(function (g) { g.products.forEach(function (p) { products.push({ g: g.label, p: p }); }); });
    products.sort(function (x, y) { return y.p.units - x.p.units || y.p.sales - x.p.sales; });
    return {
      view: {
        period: view.fromIso + " to " + view.toIso + " (" + view.days + " days)", channels: view.channels, grouped_by: view.groupBy,
        search: view.query || "none", previous_period: view.prevPeriod ? view.prevPeriod.fromIso + " to " + view.prevPeriod.toIso : "not available (before the data starts)",
        provisional_months: view.provisional.map(function (m) { return m.month + ": " + m.provisional.map(function (p) { return p.reason; }).join("; "); }),
        stock_now_as_of: view.stockAvailable ? view.stockAsOf : "not available",
        coverage: view.coverage.matchedUnits + " of " + view.coverage.units + " units matched to the item index"
      },
      total: measures(Object.assign({ prev: view.prevTotal }, view.total), true, view.showAfterFees),
      rows: view.groups.map(function (g) { return Object.assign({ name: g.label }, measures(g, true, view.showAfterFees)); }),
      top_products: products.slice(0, top).map(function (x) {
        return Object.assign({ product: x.p.name, style_code: x.p.styleCode || "", brand: x.p.brand, group: x.g, consignment: x.p.consignment, skus: x.p.skus.length }, measures(x.p, false, view.showAfterFees));
      }),
      products_listed: Math.min(top, products.length) + " of " + products.length,
      vouchers_and_fees_on_no_item_sgd: { discounts: cents(view.unallocated.discounts), fees: cents(view.unallocated.fees), months: view.unallocated.months },
      // Shipping and other charges on channels other than the marketplace: not sales, not marketplace fees.
      other_charges_not_sales_sgd: { amount: cents(view.unallocated.otherCharges), months: view.unallocated.months },
      months_by_channel: monthlyByChannel(model).map(function (t) { return { month: t.month, channel: t.channel, qty: t.units, sales_sgd: cents(t.sales), cost_sgd: cents(t.cost), margin_pct: pct1(t.marginPct), marketplace_fees_sgd: cents(t.fees) }; }),
      data_from: dayIso(model.dataFrom), data_to: dayIso(model.dataTo), basis: model.basis
    };
  }

  // ---- The other tabs, from the margin feed (sales_margin_feed.json, money in SGD). The page draws these tabs
  // with the same helpers (itemsView, trendRows), so the chat gets exactly the rows on screen. Never orders,
  // documents, marketplace order numbers or customers: the Order drill-down tab sends only the month summary,
  // and Data issues sends each list's count and total.
  function sgd(v) { return typeof v === "number" && isFinite(v) ? Math.round(v * 100) / 100 : "n/a"; }
  function pctOf(v) { return typeof v === "number" && isFinite(v) ? Math.round(v * 1000) / 10 : "n/a"; }
  function feedPlatforms(feed, platform) {
    var all = feed.platforms || [];
    return platform === "all" ? all : all.filter(function (p) { return p === platform; });
  }
  function platformKeep(platform) { return function (r) { return platform === "all" || r.platform === platform; }; }
  // Sales and margin by month for the picked platform; the whole marketplace for "all" (the Trend chart's rows).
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
        var per = function (views, pickFn) { var o = {}; s.views.forEach(function (vw) { o[str(vw.label)] = views && views[vw.name] ? pickFn(views[vw.name]) : "not in the data"; }); return o; };
        snap.store_weeks = (s.weeks || []).map(function (w) {
          return { week: str(w.week_start) + " to " + str(w.week_end), by_store: per(w.views, function (f) { return { sales_sgd: sgd(f.sales), sales_count: f.documents, average_basket_sgd: sgd(f.average_basket) }; }) };
        });
        snap.store_months = (s.months || []).slice().reverse().map(function (mm) {
          return { month: str(mm.month), by_store: per(mm.views, function (f) { return { sales_sgd: sgd(f.sales), units: f.units }; }) };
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
   * ui = the page's own small helpers: { esc, tbar, moreBtn, moreCls, cls, seg, time }, guide() and under(), the words this
   * view shares with Items and brands, and panel(product) -> { steps, orders, wide } (hub_brands.js), the same as there. */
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
  function html(view, sel, ui) {
    var esc = ui.esc, name = view.groupBy === "brand" ? "Brand" : "Category", cols = HEADS.filter(function (c) { return view.showAfterFees || c[0] !== "marginAfterFeesPct"; }), n = cols.length + 2, chips = [], says = [], un = view.unallocated, iss = view.issues;
    var prev = "Change against " + (view.prevPeriod ? view.prevPeriod.fromIso + " to " + view.prevPeriod.toIso : "the previous period, which starts before the data");
    if (sel.reloadFailed) chips.push('<span class="pill crit">Last reload failed: showing the earlier files</span>');
    if (view.provisional.length) chips.push('<span class="pill warn" title="' + esc(view.provisional.map(function (m) { return m.month + ": " + m.provisional.map(function (p) { return p.reason; }).join("; "); }).join("\n")) + '">Marketplace provisional: ' + esc(view.provisional.map(function (m) { return m.month; }).join(", ")) + "</span>");
    if (view.clamped) chips.push('<span class="pill">Period trimmed to the days in the data</span>');
    if (sel.note) says.push(sel.note);
    if (un.discounts || un.fees) says.push("Vouchers and fees on no item, " + un.months.join(", ") + ": S$" + money(un.discounts) + " and S$" + money(un.fees) + ". They are in the month's sales and fees but in no row here.");
    if (un.otherCharges) says.push("Other charges, such as Shopify shipping: S$" + money(un.otherCharges) + ". Not sales and not fees.");
    var head = [["label", name]].concat(cols).map(function (c) {
      var on = sel.sort === c[0];
      return '<th class="sort' + (c[0] === "label" ? "" : " n") + (c[2] ? " x" : "") + '" data-key="' + c[0] + '" tabindex="0" aria-sort="' + (on ? (sel.dir < 0 ? "descending" : "ascending") : "none") + '"' + (c[0].charAt(0) === "d" ? ' title="' + esc(prev) + '"' : "") + ">" + c[1] + (on ? (sel.dir < 0 ? " \u2193" : " \u2191") : "") + "</th>";
    }).join("") + '<th class="x">Last 6 months</th>';
    function opener(on) { return '<span class="tw" data-xskip>' + (on ? "\u25be" : "\u25b8") + "</span> "; }
    function sku(s) {
      return '<tr class="sku"><td data-raw>' + esc(s.description || s.code) + '<div class="muted small">' + esc([s.colour, s.size, s.code].filter(Boolean).join(" \u00b7 ")) + (s.consignment ? " \u00b7 consignment" : "") + "</div>" + partCost(s) + "</td>" + cellsOf(s, cols, ui, 1) + "</tr>";
    }
    function product(p, id) {
      var on = !!sel.openP[id], more = on ? ui.panel(p) : null;
      return '<tr class="prod" data-openp="' + esc(id) + '" tabindex="0" aria-expanded="' + on + '"><td data-raw>' + opener(on) + esc(p.name) + '<div class="muted small">' + esc(p.brand) + (p.styleCode ? " \u00b7 " + esc(p.styleCode) : "") + " \u00b7 " + p.skus.length + " SKU" + (p.skus.length === 1 ? "" : "s") +
        (p.consignment ? ' \u00b7 <span class="pill warn">consignment</span>' : "") + (p.inIndex ? "" : " \u00b7 not in the item list") + "</div>" + partCost(p) + "</td>" + cellsOf(p, cols, ui, 1) + "</tr>" +
        (on ? more.wide(n, "<h4>From price to margin, S$ without GST</h4>" + more.steps) + p.skus.map(sku).join("") + (more.orders ? more.wide(n, more.orders) : "") : "");
    }
    var body = sorted(view.groups, sel).map(function (g) {
      var id = "g|" + g.key, on = !!sel.open[id];
      return '<tr class="grp" data-open="' + esc(id) + '" tabindex="0" aria-expanded="' + on + '"><td>' + opener(on) + esc(g.label) + '<span class="muted small" data-xskip> \u00b7 ' + g.products.length + " product" + (g.products.length === 1 ? "" : "s") + "</span></td>" + cellsOf(g, cols, ui) + "</tr>" +
        (on ? sorted(g.products, sel).map(function (p) { return product(p, id + "|" + p.key); }).join("") : "");
    }).join("");
    var issues = iss.splitStyles.length + iss.notInIndex.length;
    return '<div><h2>Top sellers</h2><p class="note">' + esc(view.fromIso) + " to " + esc(view.toIso) + " \u00b7 " + esc(sel.channels) + "</p></div>" + ui.guide() + (chips.length ? '<div class="chips">' + chips.join("") + "</div>" : "") + says.map(function (t) { return '<p class="facts">' + esc(t) + "</p>"; }).join("") +
      ui.tbar("", ui.seg("data-tgroup", ui.groups || [["category", "Category"], ["brand", "Brand"]], view.groupBy, "Group by") + ui.moreBtn("top")) +
      '<div class="scroll cx' + ui.moreCls("top") + '"><table class="top" data-box="itemGuide"><thead><tr>' + head + "</tr></thead><tbody>" + (body || '<tr><td colspan="' + n + '" class="empty">No sales in this period for these channels' + (view.query ? " and this search" : "") + ".</td></tr>") +
      '<tr class="total"><td>Total</td>' + cellsOf(Object.assign({ prev: view.prevTotal }, view.total), cols, ui) + "</tr></tbody></table></div>" + ui.under() +
      '<p class="facts">' + esc([view.coverage.matchedUnits.toLocaleString("en-SG") + " of " + view.coverage.units.toLocaleString("en-SG") + " units matched to the item list", view.stockAvailable ? "Stock as of " + ui.time(view.stockAsOf) : "Stock now: not available"].join(" \u00b7 ")) + "</p>" +
      (issues ? '<details class="issues"><summary>Data issues in this view (' + issues + ")</summary>" +
        (iss.splitStyles.length ? '<p class="note">Styles whose SKUs sit in more than one ' + name.toLowerCase() + " (shown under each):</p><ul>" + iss.splitStyles.map(function (s) { return "<li>" + esc(s.product) + ": " + esc(s.groups.join(", ")) + "</li>"; }).join("") + "</ul>" : "") +
        (iss.notInIndex.length ? '<p class="note" data-raw>Items sold but not in the item list, so each is its own product with no stock figure (' + iss.notInIndex.length + "): " + esc(iss.notInIndex.slice(0, 40).join(", ")) + (iss.notInIndex.length > 40 ? " \u2026" : "") + "</p>" : "") + "</details>" : "");
  }

  return {
    html: html,
    ITEM_DAYS_SCHEMA: ITEM_DAYS_SCHEMA, INDEX_SCHEMA: INDEX_SCHEMA, NO_CATEGORY: NO_CATEGORY, CSGN_GROUP: CSGN_GROUP,
    dayNum: dayNum, dayIso: dayIso, parseItemDays: parseItemDays, parseStockIndex: parseStockIndex, sizeOf: sizeOf,
    presets: presets, previousPeriod: previousPeriod, marginPct: marginPct, marginAfterFeesPct: marginAfterFeesPct,
    weeksOfCover: weeksOfCover, buildView: buildView, monthlyByChannel: monthlyByChannel,
    chatSnapshot: chatSnapshot,
    TAB_LABELS: TAB_LABELS, FEED_TABS: FEED_TABS, trendRows: trendRows, itemsView: itemsView, feedTabSnapshot: feedTabSnapshot
  };
});
