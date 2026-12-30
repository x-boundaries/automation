/* XB Performance Hub: buying tools (#246 lane L3).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds
 * this file unchanged (lane L6/H4 wires it in), and tests/test_sales_margin_desk_buying_tools.py runs
 * it with Node over fake data. Fields are always read by name, never by position.
 *
 * Inputs (read by the page through the viewer's own Google Drive connector):
 *   - finance/sales_item_days.json.gz   xb.ac2.sales_item_days v1: sales per day x channel x item. The ONLY source of
 *     demand is sales, never stock movements (owner ruling R1, 8 Dec 2026): units are net of returns, and giveaway units
 *     (pieces at price nothing) are left out. Since 30 Dec 2026 (INT-AUT292-063) the page gives demand the Hub's own
 *     version of this file: Shopee and Lazada with SiteGiant's returns off, Shopify as Shopify has it, every other
 *     channel as AutoCount has it. So there are two models (hub_buying.js, models): that one for every tool here, and
 *     AutoCount's own units for applyAdjustRule only, because it weighs AutoCount's own stock corrections.
 *   - stock_item_index.json.gz          xb.ac2.stock_item_index v1: brand, gender, category, size,
 *     colour and style per item.
 *   - analysis_stock_state.json.gz      xb.ac2.analysis_stock_state v1: per item and pool, the first
 *     stocked day and the days whose pool close was zero or negative. Used for days in stock only,
 *     never for demand. Closes include manual adjustments and stock takes (plan section 4), so doubtful
 *     rows are flagged, not hidden. With the L8 adjustment check on, the file also holds
 *     zero_intervals_ex_adjust, adjust_days and adjust_units per row; applyAdjustRule (H4) then picks,
 *     per row, the closes without manual adjustments, or the real closes when adjustments moved 10% or
 *     more of the row's units sold plus received (a write-off added back would hide later sell-outs).
 *     Pools may overlap (one place can sit in several), so units are only ever added over the pools
 *     oncePerPlace picks, never over every pool in use.
 *   - analysis_purchasing.json.gz       xb.ac2.analysis_purchasing v1: open PO units per item.
 *   - ac1_sales_monthly.json.gz         xb.ac1.sales_monthly v1: sales before go-live, units per item
 *     and month. It holds the two shops together and nothing else (OLD_BOOK_CHANNELS). Never added to AC2 figures.
 *
 * Tools (each returns plain data the page shows and Ask Claude reads):
 *   salesClearSpeed  units sold per day in stock, sell-out time, days out, lost demand, sell-through,
 *                    ranked; style level by default, with colour, size and item drill-downs
 *   salesByAttribute units by brand, gender, category, style, colour, size or item
 *   seasonHistory    units by season (FW = Aug-Jan, SS = Feb-Jul) and attribute, AC1 and AC2 apart
 *   openPoBySize     ordered, received and open PO units by attribute
 *   sizeSplit        suggested size split: weighted share of the last complete seasons, labelled
 *   stockBySize      stock now and open PO units by size (or another attribute), at the places in use
 *   orderSuggestion  suggested order for a target season (labelled "Suggestion"), with every input
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./top_sellers.js") : root.XBTopSellers);
  if (node) module.exports = api;
  else root.XBBuyingTools = api;
})(typeof self !== "undefined" ? self : this, function (TS) {
  "use strict";

  var EXCLUDE_CODES = ["DEFAULT ITEM"];
  var NOT_IN_INDEX = "(not in item list)";
  var BLANK = "(blank)";
  var GROWTH_MAX = 1000;       // order suggestion: the most growth % a viewer may type
  var NO_SIZE = "(no size)";   // order suggestion: the one row when no size split can be worked out
  var NO_BRAND = "Brand missing in AutoCount";   // the Hub's words for a blank Item Brand (#292 row 59)
  // Defaults from the G0 plan (r2 sections 2 and 11); the page may pass other values.
  var DEFAULTS = {
    minDays: 3,          // fewer days in stock than this: shown, not ranked
    fewSales: 5,         // fewer units than this: marked "few sales"
    lostWithinDays: 14,  // sold out within this many days of stocking and still out: lost demand
    splitSeasons: 3,
    splitWeights: [3, 2, 1],
    adjustShare: 0.1,    // L8 rule: adjustments moving this share of sold + received: use the real closes
    baseMixDays: 60,     // order suggestion: days at the usual speed of its brand and category, mixed into an item's own speed
    baseFewDays: 30,     // order suggestion: in stock for 1 to this many days in the base season: named under the figure
    baseMinShare: 0.5,   // order suggestion: a running season held for less than this share of its days is no base
    seasonsAhead: 4      // order suggestion: target seasons offered after the current one (orders go ~18 months ahead)
  };
  // Sales channel -> stock pools whose days in stock count for it. The store tills map to both store
  // pools because the files do not say which till sells from which pool (an assumption the page shows).
  var CHANNEL_POOLS = {
    marketplace: ["esales"],
    shopify: ["shopify"],
    mg_pos: ["retail_network", "outlets"],
    jbm_pos: ["retail_network", "outlets"],
    other: []
  };
  /* What the old book (AC1) holds: the two shops, added together. Never online or wholesale, and never one shop apart
   * (#292 row 136: Lazada's own statement of a whole season does not fit in it, and July 2026 is the shops' stock movements).
   * So it is the base of an order only when exactly these channels are picked. */
  var OLD_BOOK_CHANNELS = ["mg_pos", "jbm_pos"];
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  var NOTE_ADJUST = "Days in stock come from stock balances, which include manual adjustments and stock takes.";
  var NOTE_ADJUST_EX = "Days in stock leave out manual adjustments and stock takes.";
  var NOTE_SELL_OUT_DAY = "Days in stock include the day it sold out: that day opened with stock.";
  var NOTE_DEMAND = "Demand is sales only, never stock movements: units after returns, without free gifts.";
  var NOTE_STORE_POOLS = "Store tills count days in stock across both store pools (retail network and outlets).";

  function fail(code, detail) {
    var e = new Error(code + (detail ? ": " + detail : ""));
    e.code = code;
    return e;
  }
  function str(v) { return v === null || v === undefined ? "" : String(v); }
  function codeKey(c) { return str(c).trim().toUpperCase(); }
  function uniqueList(list) { return list.filter(function (x, i) { return list.indexOf(x) === i; }); }
  function num(v) { return typeof v === "number" && isFinite(v) ? v : 0; }
  function fieldMap(fields, need, what) {
    if (!Array.isArray(fields)) throw fail("shape", what + " fields missing");
    var m = {};
    fields.forEach(function (f, i) { m[f] = i; });
    need.forEach(function (k) { if (m[k] === undefined) throw fail("shape", what + " field " + k + " missing"); });
    return m;
  }
  function checkSchema(raw, schema, verKey, major, what) {
    if (!raw || raw.schema !== schema) throw fail(what + "_schema");
    if (parseInt(raw[verKey], 10) !== major) throw fail(what + "_version");
  }

  // ---- Dates: plain calendar days counted since 1970-01-01.
  var DAY_MS = 24 * 60 * 60 * 1000;
  function dayNum(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(str(iso));
    if (!m) throw fail("date", str(iso));
    return Math.round(Date.UTC(+m[1], +m[2] - 1, +m[3]) / DAY_MS);
  }
  function dayIso(n) { return new Date(n * DAY_MS).toISOString().slice(0, 10); }
  // Asked for every sales line, so each day's month is worked out once (#292 row 144).
  var monthOfDay = {};
  function monthOf(n) { return monthOfDay[n] || (monthOfDay[n] = dayIso(n).slice(0, 7)); }
  function addMonths(ym, k) {
    var y = +ym.slice(0, 4), m = +ym.slice(5, 7) - 1 + k;
    y += Math.floor(m / 12); m = ((m % 12) + 12) % 12;
    return y + "-" + (m < 9 ? "0" : "") + (m + 1);
  }
  function monthStart(ym) { return dayNum(ym + "-01"); }
  function monthEnd(ym) { return monthStart(addMonths(ym, 1)) - 1; }

  // ---- Seasons: FW = Aug to Jan (named by the August year), SS = Feb to Jul.
  function seasonOf(ym) {
    var y = +ym.slice(0, 4), m = +ym.slice(5, 7);
    if (m === 1) y -= 1;
    var yy = String(y % 100);
    if (yy.length < 2) yy = "0" + yy;
    return yy + (m >= 2 && m <= 7 ? "SS" : "FW");
  }
  function seasonMonths(season) {
    var y = 2000 + +season.slice(0, 2), first = season.slice(2) === "SS" ? y + "-02" : y + "-08", out = [];
    for (var k = 0; k < 6; k++) out.push(addMonths(first, k));
    return out;
  }

  // ---- Readers
  /* parseItemDays(raw, opts): opts.leaveOut = [[code, words for one, words for more]]: made-up items that stand for sales without a known item. They are
   * in no row and no total; leftOutNote() counts them. opts.whose and opts.standIn = whose units these are and what stands in for a missing file, in words. notBack = units that came
   * back and are not in AutoCount's stock (not_back: SiteGiant's return list; shopify_not_back: Shopify's own orders). */
  function parseItemDays(raw, opts) {
    var out = (opts && opts.leaveOut) || [], leftOut = [];
    checkSchema(raw, "xb.ac2.sales_item_days", "version", 1, "item_days");
    var RF = fieldMap(raw.row_fields, ["day", "channel", "item", "units", "giveaway_units", "returned_units"], "item days row");
    var IF = fieldMap(raw.item_fields, ["code"], "item days item");
    var start = dayNum(raw.data_from);
    var channels = (raw.channels || []).map(function (c) { return str(c.name); });
    var items = (raw.items || []).map(function (r) { return str(r[IF.code]); });
    var rows = [];
    (raw.rows || []).forEach(function (r) {
      var ch = channels[r[RF.channel]], code = items[r[RF.item]];
      if (ch === undefined || code === undefined) throw fail("shape", "item days row points outside channels or items");
      if (EXCLUDE_CODES.indexOf(codeKey(code)) >= 0) return;
      var units = num(r[RF.units]), give = num(r[RF.giveaway_units]), made = out.filter(function (x) { return codeKey(x[0]) === codeKey(code); })[0];
      if (made) { leftOut.push({ day: start + r[RF.day], channel: ch, kind: made, units: units }); return; }
      rows.push({ day: start + r[RF.day], channel: ch, item: code, demand: units - give, giveaway: give, returned: num(r[RF.returned_units]),
        notBack: (RF.not_back === undefined ? 0 : num(r[RF.not_back])) + (RF.shopify_not_back === undefined ? 0 : num(r[RF.shopify_not_back])) });
    });
    return { dataFrom: start, dataTo: dayNum(raw.data_to), channels: channels, rows: rows, leaveOut: out, leftOut: leftOut, whose: (opts && opts.whose) || "", standIn: (opts && opts.standIn) || "" };
  }
  // One line on the sales without a known item, for the days and channels shown; [] when there are none.
  function leftOutNote(model, from, to, channels) {
    var words = model.leaveOut.map(function (k) {
      var n = model.leftOut.reduce(function (t, r) { return r.kind === k && r.day >= from && r.day <= to && channels.indexOf(r.channel) >= 0 ? t + r.units : t; }, 0);
      return n ? n.toLocaleString("en-SG") + " " + (n === 1 ? k[1] : k[2]) : "";
    }).filter(Boolean);
    return words.length ? ["In no row and no total here, because nobody can tell which item it was: " + words.join(", and ") + "."] : [];
  }
  function whoseNote(model) { return [model.whose, model.standIn].filter(Boolean); }

  function parseItemIndex(raw) {
    checkSchema(raw, "xb.ac2.stock_item_index", "schema_version", 1, "index");
    var IF = fieldMap(raw.item_fields, ["code", "brand"], "index item");
    var get = function (r, k) { return IF[k] === undefined ? "" : str(r[IF[k]]).trim(); };
    var byCode = {};
    (raw.items || []).forEach(function (r) {
      var code = get(r, "code");
      if (EXCLUDE_CODES.indexOf(codeKey(code)) >= 0 || (IF.excluded !== undefined && r[IF.excluded] === true)) return;
      byCode[codeKey(code)] = {
        code: code, brand: get(r, "brand"), gender: get(r, "gender"), category: get(r, "category"),
        size: TS.sizeOf(get(r, "size"), get(r, "size_raw")), colour: get(r, "colour"),
        styleCode: get(r, "style_code"), styleName: get(r, "style_name"),
        sizeOrder: IF.size_order !== undefined && typeof r[IF.size_order] === "number" ? r[IF.size_order] : null
      };
    });
    return { byCode: byCode };
  }

  function parseStockState(raw) {
    checkSchema(raw, "xb.ac2.analysis_stock_state", "schema_version", 1, "stock_state");
    var F = fieldMap(raw.fields, ["item", "pool", "first_stock_day", "zero_intervals", "qty_now", "opening_at_golive", "received"], "stock state");
    // L8 (optional): closes recomputed without manual adjustments and stock takes, and how many units the
    // removed adjustments moved. With these fields in the file, no tool runs until applyAdjustRule has
    // chosen each row's intervals (it fails loudly; never the ex intervals for every row: #441 G2 LATER 1).
    // The writer appends zero_intervals_ex_adjust, adjust_days and adjust_units together: ex intervals
    // without adjust_units cannot be checked by the 10% rule, so the file is refused (fail closed).
    var trusted = F.zero_intervals_ex_adjust !== undefined;
    if (trusted && F.adjust_units === undefined) throw fail("shape", "zero_intervals_ex_adjust without adjust_units");
    var hasAdjust = trusted;
    var day0 = dayNum(raw.day0), closeDay = dayNum(raw.built_from_close_day);
    if (closeDay < day0) throw fail("shape", "close day before day0");
    var places = {}, pools = (raw.pools || []).map(function (p) {
      if (!Array.isArray(p.locations)) throw fail("shape", "stock state pool " + str(p.id) + " does not say its places");
      places[str(p.id)] = uniqueList(p.locations.map(str));
      return str(p.id);
    });
    var items = (raw.items || []).map(str);
    var byItem = {}, fallbackRows = 0;
    (raw.rows || []).forEach(function (r) {
      var code = items[r[F.item]], pool = pools[r[F.pool]];
      if (code === undefined || pool === undefined) throw fail("shape", "stock state row points outside items or pools");
      var first = r[F.first_stock_day];
      // A row without adjusted intervals falls back to its raw intervals (never to "always in stock").
      var ex = trusted ? r[F.zero_intervals_ex_adjust] : null;
      if (trusted && !Array.isArray(ex)) fallbackRows++;
      var shift = function (list) { return (list || []).map(function (p) { return [day0 + p[0], day0 + p[1]]; }); };
      var rawIv = shift(r[F.zero_intervals]), exIv = Array.isArray(ex) ? shift(ex) : null;
      var rec = r[F.received] || {}, recTotal = 0;
      Object.keys(rec).forEach(function (m) { recTotal += num(rec[m]); });
      (byItem[codeKey(code)] = byItem[codeKey(code)] || []).push({
        pool: pool,
        first: typeof first === "number" ? day0 + first : null,
        intervals: exIv || rawIv, rawIntervals: rawIv, exIntervals: exIv,
        adjustUnits: hasAdjust ? num(r[F.adjust_units]) : null,
        adjustDays: hasAdjust && F.adjust_days !== undefined ? num(r[F.adjust_days]) : null,
        adjustHeavy: false,
        qtyNow: num(r[F.qty_now]), opening: num(r[F.opening_at_golive]), received: recTotal
      });
    });
    return { day0: day0, closeDay: closeDay, pools: pools, places: places, trusted: trusted, fallbackRows: fallbackRows, byItem: byItem,
      adjustFields: hasAdjust, adjustRuleApplied: !hasAdjust, heavyRows: 0, adjustShare: null };
  }

  // ---- L8 rule (G0 R1, #441 G2 LATER 1): per item and pool, the closes without manual adjustments are
  // used unless the removed adjustments moved adjustShare (10%) or more of the row's units sold plus
  // received; then the real closes are used and the row is flagged. Units sold per pool come from AutoCount's own
  // sales lines, never the corrected units, of the channels that sell from that pool (CHANNEL_POOLS) over the whole sales file; a pool
  // no channel sells from (wholesale) counts received units only. Returns a new state; the input is kept.
  function applyAdjustRule(state, model, opts) {
    opts = opts || {};
    if (!state) throw fail("stock_state_missing");
    if (!state.adjustFields) return state;
    if (!model) throw fail("item_days_missing", "the adjustment rule needs the sales lines");
    var share = opts.adjustShare === undefined ? DEFAULTS.adjustShare : opts.adjustShare;
    var sold = {};
    model.rows.forEach(function (r) {
      (CHANNEL_POOLS[r.channel] || []).forEach(function (p) {
        var k = codeKey(r.item) + "|" + p;
        sold[k] = (sold[k] || 0) + r.demand;
      });
    });
    var byItem = {}, heavy = 0;
    Object.keys(state.byItem).forEach(function (k) {
      byItem[k] = state.byItem[k].map(function (r) {
        var out = Object.assign({}, r), base = Math.max(sold[k + "|" + r.pool] || 0, 0) + Math.max(r.received, 0);
        out.adjustHeavy = !!(r.exIntervals && r.adjustUnits > 0 && r.adjustUnits >= share * base);
        out.intervals = out.adjustHeavy || !r.exIntervals ? r.rawIntervals : r.exIntervals;
        if (out.adjustHeavy) heavy++;
        return out;
      });
    });
    return Object.assign({}, state, { byItem: byItem, adjustRuleApplied: true, heavyRows: heavy, adjustShare: share });
  }
  function ruleReady(state) {
    if (state && !state.adjustRuleApplied) throw fail("adjust_rule_not_applied");
    return state;
  }

  function parsePurchasing(raw) {
    checkSchema(raw, "xb.ac2.analysis_purchasing", "schema_version", 1, "purchasing");
    var F = fieldMap(raw.po_fields, ["item", "po_day", "ordered", "transferred", "open"], "purchasing po");
    var items = (raw.items || []).map(str);
    var lines = (raw.po_rows || []).map(function (r) {
      var code = items[r[F.item]];
      if (code === undefined) throw fail("shape", "po row points outside items");
      return { item: code, poDay: str(r[F.po_day]), ordered: num(r[F.ordered]), received: num(r[F.transferred]), open: num(r[F.open]) };
    });
    var openByItem = {};
    lines.forEach(function (l) { openByItem[codeKey(l.item)] = (openByItem[codeKey(l.item)] || 0) + l.open; });
    // How the file has worked `open` out, for the notes. A file from before the field counts such goods as still open.
    var rule = "ordered - received on each PO line, never below 0" + (F.arrived_unlinked === undefined ? "" : ", less units that arrived without an order link. They come off the oldest open order of the same item and vendor") + ".";
    return { lines: lines, openByItem: openByItem, openRule: rule };
  }

  function parseAc1(raw) {
    checkSchema(raw, "xb.ac1.sales_monthly", "schema_version", 1, "ac1");
    fieldMap(raw.fields, ["item", "month", "sold"], "ac1");
    var c = raw.columns || {}, items = (raw.items || []).map(str), months = (raw.months || []).map(str);
    var ci = c.item || [], cm = c.month || [], cs = c.sold || [];
    if (ci.length !== cm.length || ci.length !== cs.length) throw fail("shape", "ac1 columns differ in length");
    var rows = ci.map(function (it, k) {
      if (items[it] === undefined || months[cm[k]] === undefined) throw fail("shape", "ac1 row points outside items or months");
      return { item: items[it], month: months[cm[k]], sold: num(cs[k]) };
    });
    return {
      months: months, gaps: (raw.gaps || []).map(str), partial: (raw.partial_months || []).map(str),
      firstMonth: str(raw.first_month), lastMonth: str(raw.last_month), rows: rows
    };
  }

  // ---- Attributes and filters
  function attrsOf(index, code) { return index ? index.byCode[codeKey(code)] || null : null; }
  var FILTER_KEYS = { brand: "brand", gender: "gender", category: "category", style: "styleCode", colour: "colour", size: "size" };
  // filter: {brand, gender, category, style, colour, size}; exact match ignoring case. An item missing
  // from the index passes only an empty filter.
  function activeFilterKeys(filter) {
    return Object.keys(filter || {}).filter(function (k) { return filter[k] !== undefined && filter[k] !== null && filter[k] !== ""; });
  }
  function passes(filter, a) {
    var keys = activeFilterKeys(filter);
    if (!keys.length) return true;
    if (!a) return false;
    return keys.every(function (k) {
      if (!FILTER_KEYS[k]) throw fail("filter", k);
      return codeKey(a[FILTER_KEYS[k]]) === codeKey(filter[k]);
    });
  }
  function styleKey(code, a) { return a && a.styleCode ? (a.brand || NO_BRAND) + " | " + a.styleCode : "item " + code; }
  // Group key and label for a level (style, colour, size, item) or an attribute (brand, gender, category).
  function groupOf(by, code, a) {
    var v = function (x) { return a ? x || BLANK : NOT_IN_INDEX; };
    var sk = styleKey(code, a);
    var base = {
      brand: a ? a.brand || NO_BRAND : NOT_IN_INDEX, style: a && a.styleCode ? a.styleCode : "",
      styleName: a ? a.styleName : ""
    };
    switch (by) {
      case "style": return { key: sk, label: base };
      case "colour": base.colour = v(a && a.colour); return { key: sk + " | " + base.colour, label: base };
      case "size":
        base.size = v(a && a.size); base.sizeOrder = a ? a.sizeOrder : null;
        return { key: sk + " | " + base.size, label: base };
      case "item":
        base.item = code; base.colour = v(a && a.colour); base.size = v(a && a.size); base.sizeOrder = a ? a.sizeOrder : null;
        return { key: codeKey(code), label: base };
      case "brand": return { key: base.brand, label: { brand: base.brand } };
      case "gender": return { key: v(a && a.gender), label: { gender: v(a && a.gender) } };
      case "category": return { key: v(a && a.category), label: { category: v(a && a.category) } };
      default: throw fail("level", str(by));
    }
  }
  // Attribute-only grouping (no style prefix) for size mixes across styles.
  function attrGroup(by, code, a) {
    if (by === "size") { var s = a ? a.size || BLANK : NOT_IN_INDEX; return { key: s, label: { size: s, sizeOrder: a ? a.sizeOrder : null } }; }
    if (by === "colour") { var c = a ? a.colour || BLANK : NOT_IN_INDEX; return { key: c, label: { colour: c } }; }
    return groupOf(by, code, a);
  }
  function bySizeThenKey(a, b) {
    var ao = a.label.sizeOrder, bo = b.label.sizeOrder;
    if (ao !== bo) {
      if (ao === null || ao === undefined) return 1;
      if (bo === null || bo === undefined) return -1;
      return ao - bo;
    }
    return a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
  }

  function channelSet(model, channels) {
    var list = channels && channels.length ? channels : model.channels;
    list.forEach(function (c) { if (model.channels.indexOf(c) < 0) throw fail("channel", c); });
    return list;
  }
  function poolsFor(channels, state, given) {
    var list = given && given.length ? given : [];
    if (!list.length) channels.forEach(function (c) { (CHANNEL_POOLS[c] || []).forEach(function (p) { if (list.indexOf(p) < 0) list.push(p); }); });
    list.forEach(function (p) { if (state.pools.indexOf(p) < 0) throw fail("pool", p); });
    return list;
  }
  // ---- Adding units up over pools. The pools of the stock file overlap: a shop can sit in its own pool, in
  // the retail network and in the online pool. So units are added over a set of the file's pools that holds
  // each place of the given pools exactly once. Of the sets that do, the one with the fewest pools is used:
  // the file has no row for an item in a pool where it never held stock, so an item sold below 0 at such a
  // place is only counted in a wider pool. With no such set the sum would be wrong, so there is none.
  function oncePerPlace(state, pools) {
    var need = uniqueList([].concat.apply([], pools.map(function (p) { return state.places[p]; }))).sort(), best = null;
    var fits = state.pools.filter(function (p) { return state.places[p].length && state.places[p].every(function (x) { return need.indexOf(x) >= 0; }); });
    (function add(left, used) {
      if (best && used.length >= best.length) return;
      if (!left.length) { best = used; return; }
      fits.forEach(function (p) {
        var own = state.places[p];
        if (own.indexOf(left[0]) < 0 || !own.every(function (x) { return left.indexOf(x) >= 0; })) return;
        add(left.filter(function (x) { return own.indexOf(x) < 0; }), used.concat(p));
      });
    })(need, []);
    if (!best) throw fail("places_overlap", "the stock file's groups of places overlap, so " + need.join(", ") + " cannot each be counted once");
    return { pools: best, places: need };
  }
  function rowsIn(state, k, pools) { return (state.byItem[k] || []).filter(function (r) { return pools.indexOf(r.pool) >= 0; }); }

  // ---- Days in stock. One state per day from day0 to the close day:
  //   0 = not yet stocked; 1 = in stock (close above 0);
  //   3 = sold out that day: the first day of a zero interval. The writer starts an interval on the day
  //       the close reaches 0, so that day opened with stock and holds the last sales: it is a day in stock;
  //   2 = out all day (the later days of a zero interval).
  // Pools and items are joined with the priority 1 > 3 > 2 > 0: a day is in stock when any is.
  var IN_STOCK = 1, OUT = 2, SOLD_OUT = 3;
  var RANK = [0, 3, 1, 2];  // RANK[state]
  function inStock(s) { return s === IN_STOCK || s === SOLD_OUT; }
  function mergeInto(into, own) {
    for (var k = 0; k < own.length; k++) if (RANK[own[k]] > RANK[into[k]]) into[k] = own[k];
    return into;
  }
  function itemDays(state, code, pools) {
    var rows = rowsIn(state, codeKey(code), pools);
    var len = state.closeDay - state.day0 + 1, days = null;
    rows.forEach(function (r) {
      if (r.first === null || r.first > state.closeDay) return;
      var own = new Int8Array(len);
      for (var d = Math.max(r.first, state.day0); d <= state.closeDay; d++) own[d - state.day0] = IN_STOCK;
      r.intervals.forEach(function (iv) {
        for (var d2 = Math.max(iv[0], state.day0); d2 <= Math.min(iv[1], state.closeDay); d2++) own[d2 - state.day0] = d2 === iv[0] ? SOLD_OUT : OUT;
      });
      days = days ? mergeInto(days, own) : own;
    });
    return { rows: rows, days: days };
  }
  function adjustNote(state) {
    return state.heavyRows + " stock row" + (state.heavyRows === 1 ? "" : "s") + ": manual adjustments moved " + Math.round(state.adjustShare * 100) +
      "% or more of the units sold plus received, so " + (state.heavyRows === 1 ? "its" : "their") +
      " days in stock use the real closes (adjustments included), flagged check adjustments.";
  }
  function joinDays(into, days) {
    if (!days) return into;
    return into ? mergeInto(into, days) : Int8Array.from(days);
  }
  // Stock spells over the whole history: each run of days in stock, cut after a sold-out day, and
  // whether it ended in a sell-out (the close of its last day was 0 or below).
  function spells(days, day0) {
    var out = [], start = null;
    for (var k = 0; k <= days.length; k++) {
      var s = k < days.length ? days[k] : -1;
      if (inStock(s)) {
        if (start === null) start = k;
        if (s === SOLD_OUT) { out.push({ from: day0 + start, to: day0 + k, soldOut: true }); start = null; }
      } else if (start !== null) {
        out.push({ from: day0 + start, to: day0 + k - 1, soldOut: s === OUT });
        start = null;
      }
    }
    return out;
  }

  function stockNowNote(state, now, whole) {
    var rest = whole.places.filter(function (x) { return now.places.indexOf(x) < 0; });
    return (now.places.length ? "Stock now = the close on " + dayIso(state.closeDay) + " at " + now.places.join(", ") + ", each place counted once." : "Stock now is 0 here: no picked channel sells from a place in the stock file.") +
      (now.places.length && rest.length ? " Not in it, because no picked channel sells from there: " + rest.join(", ") + "." : "");
  }

  // ---- Tool: sales clear speed
  // opts: {from, to (ISO days), channels, pools, level: style|colour|size|item, filter, sort: speed|units,
  //        minDays, fewSales, lostWithinDays, keep(row): only the rows for which it is true}
  // The answer is worked out once per load and set of options (#292 row 144): Home and Clear speed ask for the same one at
  // every draw. It is kept with the stock state it came from, so a new load never meets an old answer.
  /* The orders of the list, over all rows. slowest: what is in stock now, the slowest first and of equal ones the one with the most
   * stock; what is gone comes after it. missed: only what sold out fast and is still out, the most units first. */
  function bySpeed(a, b) { return a.speed !== b.speed ? b.speed - a.speed : byUnits(a, b); }
  function byUnits(a, b) { return b.units - a.units || (b.speed || 0) - (a.speed || 0) || byKey(a, b); }
  function byKey(a, b) { return a.key < b.key ? -1 : a.key > b.key ? 1 : 0; }
  var SPEED_SORTS = {
    speed: bySpeed, units: byUnits,
    slowest: function (a, b) { return (b.qtyNow > 0) - (a.qtyNow > 0) || a.speed - b.speed || b.qtyNow - a.qtyNow || byKey(a, b); },
    missed: function (a, b) { return b.lostUnits - a.lostUnits || bySpeed(a, b); }
  };
  // One product is what Top sellers says it is (XBTopSellers.products).
  function productGroup(index, code, a) {
    var of = TS.products(index).of(code);
    return { key: of.key, label: { brand: a ? a.brand || NO_BRAND : NOT_IN_INDEX, style: "", styleName: of.alone ? "" : of.name, item: of.alone ? code : "" } };
  }
  var speedKept = typeof WeakMap === "function" ? new WeakMap() : null;
  function salesClearSpeed(model, index, state, purchasing, opts) {
    opts = opts || {};
    if (!state) throw fail("stock_state_missing");
    if (opts.keep) return clearSpeed(model, index, state, purchasing, opts);   // a rule has no key to keep its answer by
    var kept = speedKept && speedKept.get(state), key = JSON.stringify(opts);
    if (!kept || kept.model !== model || kept.index !== index || kept.purchasing !== purchasing) {
      kept = { model: model, index: index, purchasing: purchasing, by: {} };
      if (speedKept) speedKept.set(state, kept);
    }
    // A copy for each caller: Ask Claude shortens the list it was given.
    return Object.assign({}, kept.by[key] || (kept.by[key] = clearSpeed(model, index, state, purchasing, opts)));
  }
  function clearSpeed(model, index, state, purchasing, opts) {
    ruleReady(state);
    var level = opts.level || "style";
    if (["product", "style", "colour", "size", "item"].indexOf(level) < 0) throw fail("level", level);
    var sort = opts.sort || "speed";
    if (Object.keys(SPEED_SORTS).indexOf(sort) < 0) throw fail("sort", sort);
    var minDays = opts.minDays === undefined ? DEFAULTS.minDays : opts.minDays;
    var fewSales = opts.fewSales === undefined ? DEFAULTS.fewSales : opts.fewSales;
    var lostWithin = opts.lostWithinDays === undefined ? DEFAULTS.lostWithinDays : opts.lostWithinDays;
    var channels = channelSet(model, opts.channels);
    var pools = poolsFor(channels, state, opts.pools);
    // Days in stock join the pools of the picked channels day by day; units are added once per place.
    var now = oncePerPlace(state, pools), whole = oncePerPlace(state, state.pools);
    // The period is clipped to days both the sales file and the stock file hold.
    var lo = Math.max(model.dataFrom, state.day0), hi = Math.min(model.dataTo, state.closeDay);
    var from = Math.max(opts.from ? dayNum(opts.from) : lo, lo), to = Math.min(opts.to ? dayNum(opts.to) : hi, hi);
    if (from > to) throw fail("period", "no day held by both the sales and the stock files");

    // Demand per item and day (all days held, for sell-out spells). Sell-through counts every channel:
    // stock moves between places by transfer (the e-sales place receives no goods directly), so only the
    // whole company's sales over the whole company's stock is a fair ratio.
    var demand = {}, codes = {}, life = {}, gone = {};
    model.rows.forEach(function (r) {
      var k = codeKey(r.item);
      if (!passes(opts.filter, attrsOf(index, r.item))) return;
      if (r.day >= lo && r.day <= hi) { life[k] = (life[k] || 0) + r.demand; gone[k] = (gone[k] || 0) + r.notBack; }
      if (channels.indexOf(r.channel) < 0) return;
      codes[k] = r.item;
      var e = demand[k] = demand[k] || { byDay: {}, units: 0, returned: 0, giveaway: 0 };
      e.byDay[r.day] = (e.byDay[r.day] || 0) + r.demand;
      if (r.day >= from && r.day <= to) { e.units += r.demand; e.returned += r.returned; e.giveaway += r.giveaway; }
    });
    // Items stocked in the pools count too: in stock with no sales is a speed of 0.
    Object.keys(state.byItem).forEach(function (k) {
      if (codes[k] || !rowsIn(state, k, pools).length) return;
      var code = k, a = attrsOf(index, k);
      if (a) code = a.code;
      if (!passes(opts.filter, a)) return;
      codes[k] = code;
    });

    var groups = {};
    Object.keys(codes).sort().forEach(function (k) {
      var code = codes[k], a = attrsOf(index, code), g = level === "product" ? productGroup(index, code, a) : groupOf(level, code, a);
      var G = groups[g.key] = groups[g.key] || {
        key: g.key, label: g.label, items: 0, units: 0, returned: 0, giveaway: 0, life: 0, notBack: 0, opening: 0, received: 0,
        qtyNow: 0, onOrder: purchasing ? 0 : null, days: null, byDay: {}, flags: {}
      };
      var e = demand[k] || { byDay: {}, units: 0, returned: 0, giveaway: 0 };
      var sd = itemDays(state, code, pools);
      G.items++;
      G.units += e.units; G.returned += e.returned; G.giveaway += e.giveaway; G.life += life[k] || 0; G.notBack += gone[k] || 0;
      Object.keys(e.byDay).forEach(function (d) { G.byDay[d] = (G.byDay[d] || 0) + e.byDay[d]; });
      // Stock now and the negative check follow the picked channels' places; the stock base for
      // sell-through and the source check take every place. Each place is counted once.
      rowsIn(state, k, now.pools).forEach(function (r) { G.qtyNow += r.qtyNow; });
      sd.rows.forEach(function (r) {
        if (r.qtyNow < 0) G.flags.check_stock = true;
        if (r.adjustHeavy) G.flags.check_adjustments = true;
      });
      var all = state.byItem[k] || [], base = 0;
      rowsIn(state, k, whole.pools).forEach(function (r) { G.opening += r.opening; G.received += r.received; base += r.opening + r.received; });
      // Stocked somewhere, yet no go-live stock and no goods receipt in any pool: a manual adjustment
      // (or a transfer from a location outside the pools), so its days in stock are doubtful.
      if (base <= 0 && all.some(function (r) { return r.first !== null; })) G.flags.stock_source_unclear = true;
      if (!sd.days) G.flags.no_stock_history_part = true;
      if (!a) G.flags.not_in_index = true;
      G.days = joinDays(G.days, sd.days);
      if (purchasing) G.onOrder += purchasing.openByItem[k] || 0;
    });

    var rows = Object.keys(groups).map(function (gk) {
      var G = groups[gk], row = {
        key: G.key, label: G.label, items: G.items, units: G.units, returned: G.returned, giveaway: G.giveaway,
        inStockDays: null, outDays: null, soldWhileOut: null, speed: null, sellOutDays: null, soldOutOn: null, lostDemand: false, lostUnits: 0, signal: "",
        // notBack: units that came back and are not in AutoCount's stock, so they are neither sold nor in stock now.
        sellThrough: { sold: G.life, notBack: G.notBack, base: G.opening + G.received, pct: G.opening + G.received > 0 ? G.life / (G.opening + G.received) : null },
        qtyNow: G.qtyNow, onOrder: G.onOrder, flags: [], ranked: false, rank: null
      };
      if (G.days) {
        var inD = 0, outD = 0, whileOut = 0;
        for (var d = from; d <= to; d++) {
          var s = G.days[d - state.day0];
          if (inStock(s)) inD++;
          else if (s === OUT) { outD++; whileOut += G.byDay[d] || 0; }
        }
        row.inStockDays = inD; row.outDays = outD; row.soldWhileOut = whileOut;
        if (inD > 0) row.speed = Math.max(G.units, 0) / inD;
        var sp = spells(G.days, state.day0), ended = sp.filter(function (x) { return x.soldOut; });
        if (ended.length) {
          var lastOut = ended[ended.length - 1];
          row.sellOutDays = lastOut.to - lastOut.from + 1;
          row.soldOutOn = dayIso(lastOut.to);
        }
        // Lost demand: the close on the close day is 0 or below, and the spell that ended in this
        // sell-out lasted at most lostWithin days with real sales in it.
        var last = sp[sp.length - 1], closing = G.days[G.days.length - 1];
        if ((closing === OUT || closing === SOLD_OUT) && last && last.soldOut) {
          var sold = 0;
          for (var d3 = last.from; d3 <= last.to; d3++) sold += G.byDay[d3] || 0;
          var len = last.to - last.from + 1, outFor = state.closeDay - last.to;
          if (len <= lostWithin && sold > 0) {
            row.lostDemand = true;
            row.lostUnits = sold;
            row.signal = "sold " + sold + " in " + len + " day" + (len === 1 ? "" : "s") + ", " +
              (outFor > 0 ? "out for " + outFor + " day" + (outFor === 1 ? "" : "s") : "sold out on the close day");
            if (last.from < model.dataFrom) row.flags.push("spell_before_sales_file");
          }
        }
        // Units sold on a day the pools were out all day: negative stock, or a sale from another pool.
        if (whileOut > 0) row.flags.push("sold_while_out");
        // A sell-out is a demand signal, not noise: lost demand ranks even under minDays (the owner's
        // "5 sold in 2 days, then out" must rank above a slow seller).
        if (inD >= minDays || (row.lostDemand && inD > 0)) row.ranked = true;
        else row.flags.push("few_days");
      } else {
        row.flags.push("no_stock_history");
      }
      if (G.flags.no_stock_history_part && G.days) row.flags.push("some_items_no_stock_history");
      if (G.units < 0) row.flags.push("returns_exceed_sales");
      if (G.units < fewSales) row.flags.push("few_sales");
      ["check_stock", "check_adjustments", "stock_source_unclear", "not_in_index"].forEach(function (f) { if (G.flags[f]) row.flags.push(f); });
      return row;
    });

    if (opts.keep) rows = rows.filter(opts.keep);   // ranks, counts and totals are then of these rows only
    if (sort === "missed") rows = rows.filter(function (r) { return r.lostDemand; });
    var ranked = rows.filter(function (r) { return r.ranked; }).sort(SPEED_SORTS[sort]);
    ranked.forEach(function (r, i) { r.rank = i + 1; });
    var unranked = rows.filter(function (r) { return !r.ranked; }).sort(function (a, b) {
      return a.units !== b.units ? b.units - a.units : a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
    });
    var all = ranked.concat(unranked);
    if (sort === "missed") all.sort(SPEED_SORTS.missed);   // also those with no day in stock in the picked dates, which have no rank
    var tot = { items: 0, units: 0, returned: 0, giveaway: 0, sold: 0, notBack: 0, base: 0, qtyNow: 0, onOrder: purchasing ? 0 : null };
    all.forEach(function (r) {
      tot.items += r.items; tot.units += r.units; tot.returned += r.returned; tot.giveaway += r.giveaway;
      tot.sold += r.sellThrough.sold; tot.notBack += r.sellThrough.notBack; tot.base += r.sellThrough.base; tot.qtyNow += r.qtyNow;
      if (purchasing) tot.onOrder += r.onOrder;
    });
    var notes = [NOTE_DEMAND].concat(whoseNote(model), leftOutNote(model, from, to, channels), [state.trusted ? NOTE_ADJUST_EX : NOTE_ADJUST, NOTE_SELL_OUT_DAY,
      "Speed = units sold in the period / days in stock in the period. Ranked with at least " + minDays + " days in stock, or with fewer when it sold out and is still out (lost demand); fewer than " + fewSales + " units is marked few sales.",
      "Lost demand = sold out within " + lostWithin + " days of stocking and still out on " + dayIso(state.closeDay) + "; open PO units are shown beside it.",
      stockNowNote(state, now, whole),
      "Sell-through counts all channels and every place for the items listed; the channel you pick only decides which items are listed. It is units sold from " + dayIso(lo) + " to " + dayIso(hi) + " / (stock at go-live + goods received), each place counted once (" + whole.places.join(", ") + ").",
      "Stock source unclear = stocked, but no go-live stock and no goods receipt in any pool (a manual adjustment, or a transfer from a location outside the pools)."]);
    if (tot.notBack) notes.push(tot.notBack.toLocaleString("en-SG") + (tot.notBack === 1 ? " unit" : " units") + " came back and " + (tot.notBack === 1 ? "is" : "are") + " not in AutoCount's stock. They count as neither sold nor in stock, so sell-through can be below 100% with nothing left. Check whether the goods are on the shelf.");
    notes.push("Stock at go-live is the close on the go-live day; any sales between go-live and " + dayIso(lo) + " are not counted, so sell-through may read low.");
    if (state.fallbackRows) notes.push(state.fallbackRows + " stock rows had no adjusted intervals, so their raw intervals were used.");
    if (state.heavyRows) notes.push(adjustNote(state));
    if (channels.some(function (c) { return c === "mg_pos" || c === "jbm_pos"; }) && !(opts.pools && opts.pools.length)) notes.push(NOTE_STORE_POOLS);
    if (!purchasing) notes.push("Open PO units not loaded.");
    return {
      period: { from: dayIso(from), to: dayIso(to), days: to - from + 1 }, closeDay: dayIso(state.closeDay),
      level: level, sort: sort, channels: channels, pools: pools, places: now.places,
      rows: all, totals: tot,
      counts: {
        rows: all.length, ranked: ranked.length,
        fewDays: all.filter(function (r) { return r.flags.indexOf("few_days") >= 0; }).length,
        noStockHistory: all.filter(function (r) { return r.flags.indexOf("no_stock_history") >= 0; }).length,
        lostDemand: all.filter(function (r) { return r.lostDemand; }).length
      },
      notes: notes
    };
  }

  // ---- Tool: sales by attribute (units only). by: brand|gender|category|style|colour|size|item.
  function salesByAttribute(model, index, opts) {
    opts = opts || {};
    var by = opts.by || "size";
    var channels = channelSet(model, opts.channels);
    var from = opts.from ? Math.max(dayNum(opts.from), model.dataFrom) : model.dataFrom;
    var to = opts.to ? Math.min(dayNum(opts.to), model.dataTo) : model.dataTo;
    var groups = {}, tot = { units: 0, returned: 0, giveaway: 0 };
    model.rows.forEach(function (r) {
      if (r.day < from || r.day > to || channels.indexOf(r.channel) < 0) return;
      var a = attrsOf(index, r.item);
      if (!passes(opts.filter, a)) return;
      var g = attrGroup(by, r.item, a);
      var G = groups[g.key] = groups[g.key] || { key: g.key, label: g.label, units: 0, returned: 0, giveaway: 0, itemSet: {} };
      G.units += r.demand; G.returned += r.returned; G.giveaway += r.giveaway; G.itemSet[codeKey(r.item)] = 1;
      tot.units += r.demand; tot.returned += r.returned; tot.giveaway += r.giveaway;
    });
    var rows = Object.keys(groups).map(function (k) {
      var G = groups[k];
      return { key: G.key, label: G.label, units: G.units, returned: G.returned, giveaway: G.giveaway, items: Object.keys(G.itemSet).length };
    });
    if (by === "size") rows.sort(bySizeThenKey);
    else rows.sort(function (a, b) { return a.units !== b.units ? b.units - a.units : a.key < b.key ? -1 : 1; });
    return { by: by, period: { from: dayIso(from), to: dayIso(to) }, channels: channels, rows: rows, totals: tot, notes: [NOTE_DEMAND].concat(whoseNote(model), leftOutNote(model, from, to, channels)) };
  }

  // ---- Tool: season history. AC1 (before go-live) and AC2 rows are kept apart, even for the same
  // season, and never added together. A gap month has no figure (null), never 0.
  function seasonHistory(model, ac1, index, opts) {
    opts = opts || {};
    var by = opts.by || "size";
    var entries = {}, unmapped = 0;
    function entry(season, source) {
      var k = season + " " + source;
      return entries[k] = entries[k] || { season: season, source: source, monthUnits: {}, units: {}, labels: {}, total: 0 };
    }
    function add(E, month, g, q) {
      E.monthUnits[month] = (E.monthUnits[month] || 0) + q;
      E.units[g.key] = (E.units[g.key] || 0) + q;
      E.labels[g.key] = g.label;
      E.total += q;
    }
    if (ac1) {
      ac1.rows.forEach(function (r) {
        var a = attrsOf(index, r.item);
        if (!a) unmapped += r.sold;
        if (!passes(opts.filter, a)) return;
        add(entry(seasonOf(r.month), "AC1"), r.month, attrGroup(by, r.item, a), r.sold);
      });
      // Seasons with held months but no matching rows still appear (all zero months are real zeros).
      ac1.months.concat(ac1.gaps).forEach(function (m) { entry(seasonOf(m), "AC1"); });
    }
    var channels = model ? channelSet(model, opts.channels) : [];
    if (model) {
      model.rows.forEach(function (r) {
        if (channels.indexOf(r.channel) < 0) return;
        var a = attrsOf(index, r.item);
        if (!passes(opts.filter, a)) return;
        add(entry(seasonOf(monthOf(r.day)), "AC2"), monthOf(r.day), attrGroup(by, r.item, a), r.demand);
      });
      for (var ym = monthOf(model.dataFrom); ym <= monthOf(model.dataTo); ym = addMonths(ym, 1)) entry(seasonOf(ym), "AC2");
    }
    var seasons = Object.keys(entries).map(function (k) {
      var E = entries[k], months = [], complete = true;
      seasonMonths(E.season).forEach(function (m) {
        var held, gap = false, partial = false;
        if (E.source === "AC1") {
          gap = ac1.gaps.indexOf(m) >= 0;
          held = gap || ac1.months.indexOf(m) >= 0;
          partial = ac1.partial.indexOf(m) >= 0;
        } else {
          held = monthEnd(m) >= model.dataFrom && monthStart(m) <= model.dataTo;
          partial = held && (monthStart(m) < model.dataFrom || monthEnd(m) > model.dataTo);
        }
        if (!held || gap || partial) complete = false;
        if (!held) return;
        months.push({ month: m, units: gap ? null : E.monthUnits[m] || 0, gap: gap, partial: partial });
      });
      var rows = Object.keys(E.units).map(function (key) { return { key: key, label: E.labels[key], units: E.units[key] }; });
      if (by === "size") rows.sort(bySizeThenKey); else rows.sort(function (a, b) { return b.units - a.units || (a.key < b.key ? -1 : 1); });
      return {
        // firstMonth: what a table sorts the season by (#292 row 11), since "25FW" before "25SS" as text is wrong.
        season: E.season, firstMonth: seasonMonths(E.season)[0], source: E.source, complete: complete, months: months, rows: rows, total: E.total,
        note: E.source === "AC1" ? "Before go-live; the shops only; no stock-out correction possible." : "Sales since go-live (" + channels.join(", ") + ")."
      };
    });
    var order = function (s) { return +s.season.slice(0, 2) * 2 + (s.season.slice(2) === "FW" ? 1 : 0); };
    seasons.sort(function (a, b) { return order(a) - order(b) || (a.source < b.source ? -1 : 1); });
    var notes = ["FW = Aug to Jan, SS = Feb to Jul. AC1 and AC2 figures are shown apart and never added together.", "A gap month has no figure, never 0."];
    if (unmapped) {
      notes.push(activeFilterKeys(opts.filter).length
        ? unmapped + " AC1 units could not be matched to today's item list, so filtered views leave them out."
        : unmapped + " AC1 units are on items not in today's item list.");
    }
    if (model) notes = notes.concat(whoseNote(model), leftOutNote(model, model.dataFrom, model.dataTo, channels));
    return { by: by, seasons: seasons, notes: notes };
  }

  // ---- Tool: open PO units by attribute (default size). No money, no PO number.
  function openPoBySize(purchasing, index, opts) {
    opts = opts || {};
    var by = opts.by || "size", groups = {}, tot = { ordered: 0, received: 0, open: 0 };
    purchasing.lines.forEach(function (l) {
      var a = attrsOf(index, l.item);
      if (!passes(opts.filter, a)) return;
      var g = attrGroup(by, l.item, a);
      var G = groups[g.key] = groups[g.key] || { key: g.key, label: g.label, ordered: 0, received: 0, open: 0, itemSet: {} };
      G.ordered += l.ordered; G.received += l.received; G.open += l.open; G.itemSet[codeKey(l.item)] = 1;
      tot.ordered += l.ordered; tot.received += l.received; tot.open += l.open;
    });
    var rows = Object.keys(groups).map(function (k) {
      var G = groups[k];
      return { key: G.key, label: G.label, ordered: G.ordered, received: G.received, open: G.open, items: Object.keys(G.itemSet).length };
    });
    if (by === "size") rows.sort(bySizeThenKey); else rows.sort(function (a, b) { return b.open - a.open || (a.key < b.key ? -1 : 1); });
    return { by: by, rows: rows, totals: tot, notes: ["Open = " + purchasing.openRule + " AutoCount keeps no supplier delivery date."] };
  }

  // Largest remainder in tenths of a percent, so the shares always sum to exactly 100.0.
  function pctTenths(share, wsum) {
    var keys = Object.keys(share), tenths = {}, given = 0;
    keys.forEach(function (k) { var x = share[k] / wsum * 1000; tenths[k] = Math.floor(x); given += tenths[k]; });
    keys.slice().sort(function (a, b) {
      var ra = share[a] / wsum * 1000 - tenths[a], rb = share[b] / wsum * 1000 - tenths[b];
      return rb - ra || (a < b ? -1 : 1);
    }).slice(0, keys.length ? 1000 - given : 0).forEach(function (k) { tenths[k]++; });
    return tenths;
  }

  // ---- Tool: suggested size split (labelled "Suggestion"; the decision stays with the viewer).
  // Weighted share of the last N complete seasons. AC2 seasons are corrected for stock-outs per item
  // (units / days in stock x season days) when stock data is given; AC1 seasons cannot be.
  // Percentages are rounded to 0.1 and always sum to exactly 100.
  function sizeSplit(model, ac1, index, state, opts) {
    opts = opts || {};
    var by = opts.by || "size";
    var n = opts.seasons || DEFAULTS.splitSeasons, weights = opts.weights || DEFAULTS.splitWeights;
    var minDays = opts.minDays === undefined ? DEFAULTS.minDays : opts.minDays;
    ruleReady(state);
    var hist = seasonHistory(model, ac1, index, opts);
    var picked = [], seen = {};
    hist.seasons.filter(function (s) { return s.complete && s.total > 0; }).reverse().forEach(function (s) {
      if (picked.length < n && !seen[s.season]) { seen[s.season] = 1; picked.push(s); }
    });
    var notes = [], inputs = [];
    if (picked.length < n) notes.push("Only " + picked.length + " complete season" + (picked.length === 1 ? "" : "s") + " with sales; " + n + " were asked for.");
    var channels = model ? channelSet(model, opts.channels) : [];
    var pools = state ? poolsFor(channels, state, opts.pools) : [];
    var labels = {}, share = {}, wsum = 0;
    picked.forEach(function (s, i) {
      var w = weights[i] === undefined ? 1 : weights[i], units = {}, used = {}, corrected = false;
      s.rows.forEach(function (r) { units[r.key] = r.units; labels[r.key] = r.label; used[r.key] = r.units; });
      if (s.source === "AC2" && state) {
        // Per item: units / days in stock x season days, when the item was out part of the season.
        var months = seasonMonths(s.season), from = monthStart(months[0]), to = monthEnd(months[5]);
        var perItem = {};
        model.rows.forEach(function (r) {
          if (r.day < from || r.day > to || channels.indexOf(r.channel) < 0) return;
          var a = attrsOf(index, r.item);
          if (!passes(opts.filter, a)) return;
          var k = codeKey(r.item);
          (perItem[k] = perItem[k] || { code: r.item, a: a, units: 0 }).units += r.demand;
        });
        Object.keys(perItem).forEach(function (k) {
          var p = perItem[k], sd = itemDays(state, p.code, pools);
          if (!sd.days || p.units <= 0) return;
          var inD = 0;
          for (var d = Math.max(from, state.day0); d <= Math.min(to, state.closeDay); d++) if (inStock(sd.days[d - state.day0])) inD++;
          var span = to - from + 1;
          if (inD >= minDays && inD < span) {
            var g = attrGroup(by, p.code, p.a);
            used[g.key] += p.units * span / inD - p.units;
            corrected = true;
          }
        });
      }
      // Units with no size (or not in today's item list) are not a size: left out of the share, named in a note.
      var left = [];
      [BLANK, NOT_IN_INDEX].forEach(function (k) {
        if (used[k] === undefined) return;
        if (units[k]) left.push(units[k] + " units " + (k === BLANK ? "with no " + by : "not in today's item list"));
        delete used[k];
      });
      if (left.length) notes.push(s.season + " " + s.source + ": " + left.join(" and ") + " left out of the split.");
      var total = 0;
      Object.keys(used).forEach(function (k) { if (used[k] > 0) total += used[k]; });
      if (total <= 0) return;
      Object.keys(used).forEach(function (k) { if (used[k] > 0) share[k] = (share[k] || 0) + w * used[k] / total; });
      wsum += w;
      inputs.push({ season: s.season, source: s.source, weight: w, units: units, used: used, total: total, corrected: corrected, note: s.note });
    });
    var tenths = pctTenths(share, wsum), keys = Object.keys(tenths);
    var rows = keys.map(function (k) { return { key: k, label: labels[k], pct: tenths[k] / 10 }; });
    if (by === "size") rows.sort(bySizeThenKey); else rows.sort(function (a, b) { return b.pct - a.pct || (a.key < b.key ? -1 : 1); });
    var method = "Suggestion. Size split = weighted share of the last " + inputs.length + " complete season" + (inputs.length === 1 ? "" : "s") +
      (inputs.length ? " (" + inputs.map(function (x) { return x.season + " " + x.source + " x" + x.weight; }).join(", ") + ")" : "") +
      ". AC2 seasons are corrected for stock-outs (units per day in stock x season days) where stock data allows; AC1 seasons cannot be (no stock data before go-live; the shops only). Rounded to 0.1%; the decision stays with the buyer.";
    hist.seasons.forEach(function (s) {
      var gaps = s.months.filter(function (m) { return m.gap; }).map(function (m) { return m.month; });
      if (gaps.length) notes.push(s.season + " " + s.source + " has a gap (" + gaps.join(", ") + ") and is left out.");
    });
    return { label: "Suggestion", by: by, rows: rows, method: method, inputs: inputs, notes: notes };
  }

  // ---- Seasons as numbers (two per year), for the target-season picker and the base-season search.
  function seasonIdx(season) {
    if (!/^\d\d(SS|FW)$/.test(str(season))) throw fail("season", str(season));
    return +season.slice(0, 2) * 2 + (season.slice(2) === "FW" ? 1 : 0);
  }
  function seasonAt(i) { var y = Math.floor(i / 2); return (y < 10 ? "0" : "") + y + (i % 2 ? "FW" : "SS"); }
  function seasonSpan(season) {
    var m = seasonMonths(season);
    return { from: monthStart(m[0]), to: monthEnd(m[5]), first: m[0], last: m[5] };
  }
  function monthsBetween(a, b) { return (+b.slice(0, 4) * 12 + +b.slice(5, 7)) - (+a.slice(0, 4) * 12 + +a.slice(5, 7)); }
  // The current season (holding the sales file's last day) and the next seasonsAhead after it. The default
  // target is the next season (the files do not say which seasons are already ordered).
  function targetSeasons(model, opts) {
    opts = opts || {};
    var cur = seasonIdx(seasonOf(monthOf(model.dataTo))), n = opts.seasonsAhead === undefined ? DEFAULTS.seasonsAhead : opts.seasonsAhead, list = [];
    for (var i = cur; i <= cur + n; i++) list.push(seasonAt(i));
    return { current: list[0], list: list, defaultTarget: list[1] };
  }
  // Pools for stock now: every pool when every channel is picked, else the pools those channels sell from.
  // once: the pools to add units up over, so each of those places is counted once.
  // noPool: picked channels that sell from no stock pool (other: wholesale and the rest). When no picked
  // channel has a pool, stock now is not counted (n/a), never 0 by omission.
  function stockPools(model, state, channels) {
    var list = channelSet(model, channels);
    var all = !channels || !channels.length || model.channels.every(function (c) { return list.indexOf(c) >= 0; });
    var noPool = all ? [] : list.filter(function (c) { return !(CHANNEL_POOLS[c] || []).length; });
    var pools = all ? state.pools.slice() : poolsFor(list, state, null);
    return { channels: list, all: all, pools: pools, once: oncePerPlace(state, pools), noPool: noPool, counted: pools.length > 0 };
  }
  function noPoolWords(sp) {
    return sp.noPool.join(", ") + (sp.noPool.length === 1 ? " sells" : " sell") + " from no stock pool in the stock file";
  }

  // ---- Tool: stock now and open PO units by size (or another attribute). Stock is the close of the
  // nightly stock build at the places in use, each counted once; open PO units are company-wide (POs have no location).
  // opts: {by, filter, channels}
  function stockBySize(model, index, state, purchasing, opts) {
    opts = opts || {};
    if (!state) throw fail("stock_state_missing");
    ruleReady(state);
    var by = opts.by || "size", sp = stockPools(model, state, opts.channels), groups = {};
    var tot = { stock: 0, open: purchasing ? 0 : null, ordered: purchasing ? 0 : null, received: purchasing ? 0 : null, negative: 0 };
    function G(code, a) {
      var g = attrGroup(by, code, a);
      return groups[g.key] = groups[g.key] || { key: g.key, label: g.label, stock: 0, negative: 0, open: purchasing ? 0 : null, ordered: purchasing ? 0 : null, received: purchasing ? 0 : null, itemSet: {} };
    }
    Object.keys(state.byItem).forEach(function (k) {
      var a = attrsOf(index, k), code = a ? a.code : k;
      if (!passes(opts.filter, a)) return;
      var rows = rowsIn(state, k, sp.once.pools);
      if (!rows.length) return;
      var g = G(code, a);
      rows.forEach(function (r) {
        g.stock += r.qtyNow; tot.stock += r.qtyNow;
        if (r.qtyNow < 0) { g.negative += r.qtyNow; tot.negative += r.qtyNow; }
      });
      g.itemSet[k] = 1;
    });
    if (purchasing) {
      purchasing.lines.forEach(function (l) {
        var a = attrsOf(index, l.item);
        if (!passes(opts.filter, a)) return;
        var g = G(l.item, a);
        g.open += l.open; g.ordered += l.ordered; g.received += l.received; g.itemSet[codeKey(l.item)] = 1;
        tot.open += l.open; tot.ordered += l.ordered; tot.received += l.received;
      });
    }
    var rows = Object.keys(groups).map(function (k) {
      var x = groups[k];
      return { key: x.key, label: x.label, stock: x.stock, negative: x.negative, open: x.open, ordered: x.ordered, received: x.received, items: Object.keys(x.itemSet).length };
    });
    if (!sp.counted) {
      rows.forEach(function (x) { x.stock = null; x.negative = null; });
      tot.stock = null; tot.negative = null;
    }
    if (by === "size") rows.sort(bySizeThenKey); else rows.sort(function (a, b) { return (b.stock || 0) - (a.stock || 0) || (a.key < b.key ? -1 : 1); });
    var notes = sp.counted
      ? ["Stock now = the close on " + dayIso(state.closeDay) + " at " + (sp.all ? "every place in the stock file" : "the places " + sp.channels.join(", ") + (sp.channels.length === 1 ? " sells" : " sell") + " from") + " (" + sp.once.places.join(", ") + "), each counted once; negative balances are counted as they stand and shown apart."]
      : ["Stock now is not counted (n/a): " + noPoolWords(sp) + ", so its stock is not known. Pick All channels to count every place."];
    if (sp.counted && sp.noPool.length) notes.push(noPoolWords(sp) + ", so stock now counts only the pools of the other picked channels.");
    notes.push(purchasing ? "Open PO units are company-wide (a PO has no location): " + purchasing.openRule : "Open PO units not loaded.");
    return { by: by, closeDay: dayIso(state.closeDay), channels: sp.channels, pools: sp.once.pools, places: sp.once.places, allPools: sp.all, stockCounted: sp.counted, noPoolChannels: sp.noPool,
      rows: rows, totals: tot, notes: notes };
  }

  // ---- Tool: suggested order for a target season (labelled "Suggestion", owner ruling R1, 8 Dec 2026;
  // G0 r2 section 11). The decision stays with the buyer; every input and assumption is returned.
  //   Base:  the same half-season one year before the target (or the latest older one with data):
  //          an AC2 season = per item, units as sold plus the days without stock or still to come at a mixed speed (wholeSeason; an item
  //          with no day in stock on record is scaled by the days held only);
  //          an AC1 season = units as sold (no stock data before go-live: no correction), and only when the picked
  //          channels are the ones it holds, the two shops together. For any other pick the search passes over it.
  //          With no base left there is no figure, and result.reason says why.
  //          A running AC2 season is a base only when held for baseMinShare of its days.
  //   Growth: a % the viewer types (no inputs sheet; default 0).
  //   Target demand = base x (1 + growth), shared over the sizes of each style: sizeSplit of that style (weights 3:2:1,
  //          its last complete seasons with sales), else the base season's own size shares.
  //   Need: worked out for each colour of each style by itself, size by size (orderUnits), then added up. So stock of
  //          one brand, category, style, colour or size never covers the demand of another, and the figure of any pick
  //          is the sum of the figures inside it. Without the purchasing file no need is worked out (never a guess at the POs).
  // opts: {target ("27SS"), filter, channels, growthPct, baseMixDays, baseMinShare, seasons, weights}
  // Are these items of more than one brand? An item with no brand, or missing from the item list, counts as one of its own.
  function severalBrands(list) {
    var of = function (a) { return a ? codeKey(a.brand) : ""; };
    return list.some(function (a) { return of(a) !== of(list[0]); });
  }
  // Several brands: the figure is a true sum, but no order goes out for all of them at once. noBrand: how many of the
  // units no pick of a brand shows, so the brands and these always add up to the figure.
  function brandsLead(need, noBrand) {
    return { of: "brands", lead: "All brands together: " + need.toLocaleString("en-SG") + " unit" + (need === 1 ? "" : "s"),
      note: "This is the order of every brand added up. Pick a brand to see its own order." +
        (noBrand ? " " + noBrand.toLocaleString("en-SG") + (noBrand === 1 ? " unit is" : " units are") + " for items with no brand in the item list, so no brand shows them." : "") };
  }
  /* What one order line is worked out for: one colour of one style. Brand, gender and category are part of the key, so
   * every pick on the page takes whole units. An item with no style code is a unit of its own. The items of a colour that
   * have no size are a unit apart from those that have one: no one can tell which size their stock would cover. */
  function unitKeys(code, a) {
    var style = [a ? a.brand : "", a ? a.gender : "", a ? a.category : "", a && a.styleCode ? a.styleCode : "item " + code].map(codeKey).join("\u0001");
    return { style: style, unit: style + "\u0001" + codeKey(a ? a.colour : "") + (a && a.size ? "" : "\u0001" + NO_SIZE) };
  }
  // The size row of an order: an item with no size, or not in the item list, goes on the one "(no size)" row.
  function orderSize(a) { return a && a.size ? { key: a.size, label: { size: a.size, sizeOrder: a.sizeOrder } } : { key: NO_SIZE, label: { size: NO_SIZE } }; }
  function sumOf(o) { return Object.keys(o).reduce(function (n, k) { return n + o[k]; }, 0); }
  // Whole units that add up: the total rounds once, and the sizes with the largest part left over get the odd units.
  // 1e-9: a half made of parts (0.333 + 0.167) can be stored a hair under a half, and still rounds up.
  function wholeUnits(raw) {
    var out = {}, given = 0, keys = Object.keys(raw);
    keys.forEach(function (k) { out[k] = Math.floor(raw[k]); given += out[k]; });
    keys.sort(function (a, b) { return (raw[b] - Math.floor(raw[b])) - (raw[a] - Math.floor(raw[a])) || (a < b ? -1 : 1); })
      .slice(0, Math.round(sumOf(raw) + 1e-9) - given).forEach(function (k) { out[k]++; });
    return out;
  }
  /* orderUnits(items, shareOf) -> the units of an order, one per colour of a style (two where some of its items have no size).
   * items: [{ code, a, base, stock, open }]; shareOf(style key, item codes) -> { size: weight } from the past seasons of the style.
   * Each unit: { style, item (one of its items), share { size: part of its demand }, base, stock { size }, open { size } }. Its demand is shared
   * over the sizes this colour is made in as its style sold them, else as it sold in the base season; items with no size
   * are one "(no size)" row. from: which of the three. */
  function orderUnits(index, items, shareOf) {
    var units = {}, sells = {}, made = {};
    function unitOf(code, a) {
      var k = unitKeys(code, a);
      return units[k.unit] = units[k.unit] || { style: k.style, base: 0, own: {}, stock: {}, open: {}, share: {}, from: null, item: { code: code, a: a } };
    }
    items.forEach(function (x) {
      var u = unitOf(x.code, x.a), z = orderSize(x.a).key;
      u.base += x.base;
      if (z !== NO_SIZE && x.base > 0) u.own[z] = (u.own[z] || 0) + x.base;
      u.stock[z] = (u.stock[z] || 0) + x.stock; u.open[z] = (u.open[z] || 0) + x.open;
    });
    Object.keys(units).forEach(function (k) { if (units[k].base > 0) sells[units[k].style] = []; });
    // Every item of those styles, whatever is picked, so a style is shared over its sizes the same way in every pick.
    Object.keys(index ? index.byCode : {}).forEach(function (c) {
      var a = index.byCode[c], k = unitKeys(a.code, a);
      if (!sells[k.style]) return;
      sells[k.style].push(c);
      if (a.size) (made[k.unit] = made[k.unit] || {})[a.size] = 1;
    });
    return Object.keys(units).map(function (k) {
      var u = units[k], past = {}, w = {};
      if (!(u.base > 0)) return u;
      past = shareOf(u.style, sells[u.style]);
      Object.keys(past).forEach(function (z) { if (made[k] && made[k][z]) w[z] = past[z]; });
      u.from = "seasons";
      if (!sumOf(w)) { w = u.own; u.from = "base"; }
      if (!sumOf(w)) { w = {}; w[NO_SIZE] = 1; u.from = "none"; }
      var all = sumOf(w);
      Object.keys(w).forEach(function (z) { u.share[z] = w[z] / all; });
      return u;
    });
  }
  /* unitLeft(unit, factor) -> { size: units still needed }: demand less stock now and open PO units of the same size,
   * never below 0. unitNeed: the same as whole units to order. A size cannot hold fewer than no units, so a balance below
   * zero (a sale booked before its goods) comes off the open PO units and never adds to the order. */
  function unitLeft(u, factor) {
    var raw = {};
    Object.keys(u.share).forEach(function (z) { raw[z] = Math.max(0, u.base * factor * u.share[z] - Math.max(0, (u.stock[z] || 0) + (u.open[z] || 0))); });
    return raw;
  }
  function unitNeed(u, factor) { return wholeUnits(unitLeft(u, factor)); }
  // "Feb to Jul 2026", "Aug 2025 to Jan 2026".
  function seasonWords(season) {
    var m = seasonMonths(season), a = m[0], b = m[5], name = function (ym) { return MONTHS[+ym.slice(5, 7) - 1].slice(0, 3); };
    return name(a) + (a.slice(0, 4) === b.slice(0, 4) ? "" : " " + a.slice(0, 4)) + " to " + name(b) + " " + b.slice(0, 4);
  }
  function dayWords(day) { var d = dayIso(day); return +d.slice(8) + " " + MONTHS[+d.slice(5, 7) - 1] + " " + d.slice(0, 4); }
  /* Why there is no figure when only the old book holds a base season and the pick is not what it holds. oneShop: only
   * shops are picked, not all of them. readyOn: the first day the new book holds enough of a newer season, or null. */
  function oldBookReason(model, target, season, oneShop, readyOn) {
    var of = season + " (" + seasonWords(season) + ")", from = dayIso(model.dataFrom);
    return (oneShop
      ? "No order figure for one shop. The sales of " + of + " are held for the two shops together. Pick Both stores."
      : "No order figure for " + target + " with this channel pick. It would start from the sales of " + of + ", and for those months we hold the shops only. " +
        "Shopee, Lazada, Shopify and wholesale are held from " + MONTHS[+from.slice(5, 7) - 1] + " " + from.slice(0, 4) + ". Pick Both stores to see what the shops need.") +
      (readyOn === null ? "" : " From about " + dayWords(readyOn) + " this page gives " + target + " for every channel by itself.");
  }
  /* The line right under the figure, about the sales it starts from. The card shows it; it is also in the copied draft,
   * both Excel files and what Ask Claude reads. The new book: not to order from it yet, because the check on weeks that played
   * no part in choosing the rule did not prove it (#292 row 175); that part goes when a later check does. Then how much of
   * the base comes from items with few days in stock, the group the tests put furthest above its later sales. An item
   * with no day in stock on record is not one of them: a few days did not stretch it.
   * few: { items, units } of them; units: the whole base. */
  function baseLine(base, few, units) {
    if (base.source === "AC1") return "This is the shops' order only, from their sales in " + base.season + ". The online shops sell from the same stock and open orders, so all channels together may need more.";
    var open = "This figure is worked out in a new way that still has to be checked against the sales of later weeks. Do not order from it yet.";
    if (!few.items) return open;
    var one = few.items === 1, n = function (v) { return Math.round(v).toLocaleString("en-SG"); };
    return open + " " + n(few.items) + (one ? " item here was" : " items here were") + " in stock for 1 to " + DEFAULTS.baseFewDays + " days in " + base.season + ". " + (one ? "It is " : "They are ") + n(few.units) + " of the " + n(units) +
      " units this order starts from, and that part can still be too high. Check " + (one ? "it" : "them") + " first, in Base by style.";
  }
  /* What an item would sell in a season of `span` days with stock on every day. What it sold stays as sold. The days without
   * stock, or still to come, are added at its own speed mixed with mixDays days at the usual speed of its brand and category:
   * a few days in stock say little about a whole season. On later weeks its errors were smaller on average than
   * those of the plain speed. Other rules had smaller ones: this one was chosen because it keeps what was really sold (#292 row 175). */
  function wholeSeason(sold, days, span, usual, mixDays) {
    return sold + (span - days) * (sold + mixDays * usual) / (days + mixDays);
  }
  function speedGroup(a) { return [a ? a.brand : "", a ? a.category : ""].map(codeKey).join("\u0001"); }
  /* seasonSpeeds(model, index, state, base, channels, pools) -> { days: { item: days in stock }, usual: { speedGroup: units
   * per day in stock } }, over every item in the stock file whatever is picked, so that a brand, a category and a style start from
   * the same base in every pick. An item that was in stock and did not sell counts with its days. */
  function seasonSpeeds(model, index, state, base, channels, pools) {
    var sold = {}, days = {}, sums = {}, usual = {};
    model.rows.forEach(function (r) {
      if (r.day < base.from || r.day > base.to || channels.indexOf(r.channel) < 0) return;
      var k = codeKey(r.item);
      sold[k] = (sold[k] || 0) + r.demand;
    });
    Object.keys(state.byItem).forEach(function (k) {
      var held = itemDays(state, k, pools).days, n = 0;
      if (held) for (var d = base.from; d <= base.to; d++) if (inStock(held[d - state.day0])) n++;
      if (!n) return;
      var g = speedGroup(attrsOf(index, k)), s = sums[g] = sums[g] || { sold: 0, days: 0 };
      days[k] = n; s.sold += Math.max(sold[k] || 0, 0); s.days += n;
    });
    Object.keys(sums).forEach(function (g) { usual[g] = sums[g].sold / sums[g].days; });
    return { days: days, usual: usual };
  }
  function orderSuggestion(model, ac1, index, state, purchasing, opts) {
    opts = opts || {};
    if (!model) throw fail("item_days_missing");
    if (!state) throw fail("stock_state_missing");
    ruleReady(state);
    var target = str(opts.target || targetSeasons(model).defaultTarget), ti = seasonIdx(target);
    var cur = targetSeasons(model);
    if (ti < seasonIdx(cur.current)) throw fail("target_past", target);
    var growth = opts.growthPct === undefined || opts.growthPct === null || opts.growthPct === "" ? 0 : Number(opts.growthPct);
    if (!isFinite(growth) || growth < -100 || growth > GROWTH_MAX) throw fail("growth", str(opts.growthPct));
    var mixDays = opts.baseMixDays === undefined ? DEFAULTS.baseMixDays : opts.baseMixDays;
    var minShare = opts.baseMinShare === undefined ? DEFAULTS.baseMinShare : opts.baseMinShare;
    var sp = stockPools(model, state, opts.channels), channels = sp.channels;
    var tSpan = seasonSpan(target);
    var result = {
      label: "Suggestion", target: target, targetFrom: dayIso(tSpan.from), targetTo: dayIso(tSpan.to),
      filter: opts.filter || {}, channels: channels, allChannels: sp.all, pools: sp.pools, growthPct: growth,
      salesTo: dayIso(model.dataTo), closeDay: dayIso(state.closeDay), available: false, rows: [], styles: [], inputs: [], assumptions: [], notes: []
    };

    // Base season: the same half one, two, three, four years back; the first with usable data.
    var base = null, skipped = [], oldOnly = null, readyOn = null;
    var shops = OLD_BOOK_CHANNELS.filter(function (c) { return model.channels.indexOf(c) >= 0; });
    var onlyShops = channels.every(function (c) { return shops.indexOf(c) >= 0; });
    var oldHolds = onlyShops && shops.every(function (c) { return channels.indexOf(c) >= 0; });
    function ac1Usable(season) {
      if (!ac1) return null;
      var ms = seasonMonths(season), partial = [];
      for (var k = 0; k < ms.length; k++) {
        if (ac1.gaps.indexOf(ms[k]) >= 0 || ac1.months.indexOf(ms[k]) < 0) return null;
        if (ac1.partial.indexOf(ms[k]) >= 0) partial.push(ms[k]);
      }
      return partial;
    }
    for (var bi = ti - 2; bi >= ti - 8 && !base; bi -= 2) {
      var bs = seasonAt(bi), sp2 = seasonSpan(bs), span = sp2.to - sp2.from + 1;
      var lo = Math.max(sp2.from, model.dataFrom, state.day0), hi = Math.min(sp2.to, model.dataTo, state.closeDay), held = hi >= lo ? hi - lo + 1 : 0;
      var a1 = ac1Usable(bs), half = Math.max(sp2.from, model.dataFrom, state.day0) + Math.ceil(minShare * span) - 1;
      if (held === span) base = { season: bs, source: "AC2", from: lo, to: hi, span: span, held: held, running: false };
      else if (a1 && oldHolds) base = { season: bs, source: "AC1", from: sp2.from, to: sp2.to, span: span, held: span, partialMonths: a1 };
      else if (held > 0 && held >= minShare * span) base = { season: bs, source: "AC2", from: lo, to: hi, span: span, held: held, running: true };
      else if (a1) oldOnly = oldOnly || bs;
      else skipped.push(bs + (held ? " (AC2 holds " + held + " of " + span + " days)" : " (no AC2 days" + (ac1 ? ", AC1 incomplete or missing" : ", AC1 not loaded") + ")"));
      // Not a base yet, but the new book will hold enough of it. The seasons go back in time, so the last day found is the first to come.
      if (!base && half > Math.min(model.dataTo, state.closeDay) && half <= sp2.to) readyOn = half;
    }
    if (!base && oldOnly) {
      // A pick without a stock place (wholesale, #292 row 138) gets no order on that day either, so no day is named.
      result.reason = oldBookReason(model, target, oldOnly, onlyShops, sp.counted ? readyOn : null);
      return result;
    }
    if (skipped.length) result.notes.push("Base seasons passed over: " + skipped.join("; ") + ".");
    if (!base) {
      result.reason = "No base season with data for " + target + ": the same half-season in the four years before it is not in the files.";
      return result;
    }

    // Base demand per item.
    // A picked size is a row of the order of each style, not an order by itself: whole styles are worked out, that row is kept.
    var size = (opts.filter || {}).size, whole = Object.assign({}, opts.filter, { size: "" });
    function picked(a) { return passes(opts.filter, a); }
    function shown(z) { return !size || codeKey(z) === codeKey(size); }
    var perItem = {}, corrected = 0, scaled = 0, few = { items: 0, units: 0 };
    function itemEntry(code) {
      var k = codeKey(code);
      return perItem[k] = perItem[k] || { code: code, a: attrsOf(index, code), sold: 0, base: 0, fewDays: false };
    }
    if (base.source === "AC2") {
      model.rows.forEach(function (r) {
        if (r.day < base.from || r.day > base.to || channels.indexOf(r.channel) < 0) return;
        if (!passes(whole, attrsOf(index, r.item))) return;
        itemEntry(r.item).sold += r.demand;
      });
      var speeds = seasonSpeeds(model, index, state, base, channels, sp.pools);
      Object.keys(perItem).forEach(function (k) {
        var e = perItem[k], days = speeds.days[k];
        if (e.sold <= 0) return;
        e.base = days ? wholeSeason(e.sold, days, base.span, speeds.usual[speedGroup(e.a)], mixDays) : e.sold / base.held * base.span;
        e.fewDays = days <= DEFAULTS.baseFewDays;
        if (!picked(e.a)) return;
        if (days) corrected++; else scaled++;
        if (e.fewDays) { few.items++; few.units += e.base; }
      });
    } else {
      var bm = seasonMonths(base.season);
      ac1.rows.forEach(function (r) {
        if (bm.indexOf(r.month) < 0 || !passes(whole, attrsOf(index, r.item))) return;
        itemEntry(r.item).sold += r.sold;
      });
      Object.keys(perItem).forEach(function (k) { perItem[k].base = Math.max(perItem[k].sold, 0); });
    }

    // Stock now and open POs per item. Without stock now (no pool for the picked channels) or without the purchasing
    // file, no need is worked out (n/a, never 0).
    var stock = stockBySize(model, index, state, purchasing, { by: "item", filter: whole, channels: opts.channels });
    var counted = stock.stockCounted, needOk = !!purchasing && counted;
    var baseSold = 0, styles = {}, sizes = {};
    function sizeRow(z) { return sizes[z.key] = sizes[z.key] || { key: z.key, label: z.label, share: 0, base: 0, stock: 0, open: 0, need: 0 }; }
    function styleRow(st) { return styles[st.key] = styles[st.key] || { key: st.key, label: st.label, sold: 0, base: 0, items: 0, fewDays: 0, need: needOk ? 0 : null }; }
    Object.keys(perItem).forEach(function (k) {
      var e = perItem[k], S;
      if (!picked(e.a)) return;
      baseSold += e.sold; sizeRow(orderSize(e.a)).base += e.base;
      S = styleRow(groupOf("style", e.code, e.a));
      S.sold += e.sold; S.base += e.base; S.items++; if (e.fewDays) S.fewDays++;
    });

    var items = {};
    function item(k, code, a) { return items[k] = items[k] || { code: code, a: a, base: 0, stock: 0, open: 0 }; }
    Object.keys(perItem).forEach(function (k) { item(k, perItem[k].code, perItem[k].a).base = perItem[k].base; });
    stock.rows.forEach(function (r) { var x = item(r.key, r.label.item, attrsOf(index, r.key)); x.stock = r.stock || 0; x.open = r.open || 0; });

    // The past seasons of one style, all its colours together: its own rows only, put aside once for all styles.
    var past = { ac1: {}, ac2: {} };
    function byItem(into, rows) { rows.forEach(function (r) { var k = codeKey(r.item); (into[k] = into[k] || []).push(r); }); }
    if (ac1) byItem(past.ac1, ac1.rows);
    byItem(past.ac2, model.rows);
    function rowsOf(from, codes) { return codes.reduce(function (l, c) { return from[c] ? l.concat(from[c]) : l; }, []); }
    var units = orderUnits(index, Object.keys(items).map(function (k) { return items[k]; }), function (style, codes) {
      var split = sizeSplit(Object.assign({}, model, { rows: rowsOf(past.ac2, codes) }), ac1 ? Object.assign({}, ac1, { rows: rowsOf(past.ac1, codes) }) : null, index, state,
        { by: "size", channels: opts.channels, seasons: opts.seasons, weights: opts.weights }), out = {};
      split.rows.forEach(function (r) { out[r.key] = r.pct; });
      return out;
    });
    function order(g) {
      return units.map(function (u) {
        var all = unitNeed(u, 1 + g / 100), out = {};
        Object.keys(all).filter(shown).forEach(function (z) { out[z] = all[z]; });
        return out;
      });
    }

    // The rows: every unit added up by size. pct is the size's part of the target demand.
    var needs = order(growth), from = { seasons: 0, base: 0, none: 0 }, spare = 0, noBrand = 0, labels = {};
    Object.keys(items).forEach(function (k) { var z = orderSize(items[k].a); labels[z.key] = z.label; });
    Object.keys(index ? index.byCode : {}).forEach(function (c) { var z = orderSize(index.byCode[c]); labels[z.key] = labels[z.key] || z.label; });
    units.forEach(function (u, i) {
      if (u.from) from[u.from]++;
      [["share", u.share], ["stock", u.stock], ["open", u.open], ["need", needs[i]]].forEach(function (p) {
        Object.keys(p[1]).filter(shown).forEach(function (z) {
          sizeRow({ key: z, label: labels[z] || { size: z } })[p[0]] += p[0] === "share" ? u.base * p[1][z] : p[1][z];
        });
      });
      Object.keys(needs[i]).forEach(function (z) {
        if (!needOk || !needs[i][z]) return;
        styleRow(groupOf("style", u.item.code, u.item.a)).need += needs[i][z];
        if (!u.item.a || !u.item.a.brand) noBrand += needs[i][z];
      });
      Object.keys(u.stock).filter(shown).forEach(function (z) {
        spare += Math.max(0, (u.stock[z] || 0) + (u.open[z] || 0) - u.base * (1 + growth / 100) * (u.share[z] || 0));
      });
    });
    var rows = Object.keys(sizes).map(function (k) { return sizes[k]; }).sort(bySizeThenKey);
    var baseTotal = rows.reduce(function (n, r) { return n + r.share; }, 0), demand = baseTotal * (1 + growth / 100), shares = {};
    rows.forEach(function (r) { if (r.share > 0) shares[r.key] = r.share; });
    if (base.source === "AC1" && baseTotal <= 0) {
      result.reason = "No order figure: none of these items sold in the shops in " + base.season + ", so there is nothing to start from.";
      return result;
    }
    var pct = baseTotal > 0 ? pctTenths(shares, baseTotal) : {};
    var tot = { pct: baseTotal > 0 ? 100 : 0, baseSold: baseSold, base: baseTotal, demand: demand, stock: counted ? 0 : null, open: purchasing ? 0 : null, need: needOk ? 0 : null };
    rows = rows.map(function (r) {
      if (counted) tot.stock += r.stock;
      if (purchasing) tot.open += r.open;
      if (needOk) tot.need += r.need;
      return { key: r.key, label: r.label, pct: (pct[r.key] || 0) / 10, base: r.base, demand: r.share * (1 + growth / 100),
        stock: counted ? r.stock : null, open: purchasing ? r.open : null, need: needOk ? r.need : null };
    });
    var why = [];
    if (!counted) why.push("Stock now is not counted: " + noPoolWords(sp));
    if (!purchasing) why.push("Open PO units are not available (no purchasing file)");
    var needReason = why.length ? why.join("; ") : null;

    var ageMonths = monthsBetween(seasonSpan(base.season).last, tSpan.first) - 1;
    var leadMonths = monthsBetween(monthOf(model.dataTo), tSpan.first);
    var sel = activeFilterKeys(opts.filter).map(function (k) { return k + " " + opts.filter[k]; }).join(", ") || "every item";
    var baseWords = base.source === "AC2"
      ? (base.running ? "sales since go-live, " + base.season + " so far (" + dayIso(base.from) + " to " + dayIso(base.to) + ", " + base.held + " of " + base.span + " days)" : "sales since go-live, " + base.season + " (" + dayIso(base.from) + " to " + dayIso(base.to) + ")")
      : "AC1 history, " + base.season + " (" + seasonMonths(base.season)[0] + " to " + seasonMonths(base.season)[5] + ")";
    var methodWords = base.source === "AC2"
      ? "units as sold; for the days of the season without stock or still to come, sales are added at the item's own speed, mixed with " + mixDays + " days at the usual speed of its brand and category (" + corrected + " item" + (corrected === 1 ? "" : "s") + "; " +
        scaled + " with no day in stock on record " + (scaled === 1 ? "is" : "are") + " scaled by the days held only)"
      : "units as sold; no stock-out correction is possible before go-live";
    result.available = true;
    result.base = { season: base.season, source: base.source, from: dayIso(base.from), to: dayIso(base.to), seasonDays: base.span, heldDays: base.held, running: !!base.running,
      partialMonths: base.partialMonths || [], soldUnits: baseSold, units: baseTotal, corrected: corrected, scaled: scaled };
    result.demand = demand;
    result.split = { from: from, method: splitWords(from, base) };
    result.spare = needOk ? Math.round(spare) : null;
    result.stockCounted = counted;
    result.needReason = needReason;
    result.rows = rows;
    result.totals = tot;
    // mix: only with an order worked out, over the items that sold in the base season, are in stock or are on order.
    result.mix = needOk && severalBrands(Object.keys(items).filter(function (k) { return picked(items[k].a) && (perItem[k] || items[k].stock || items[k].open); })
      .map(function (k) { return items[k].a; })) ? brandsLead(tot.need, noBrand) : null;
    result.baseNote = baseTotal > 0 ? baseLine(base, few, baseTotal) : null;
    result.ageMonths = ageMonths;
    result.leadMonths = leadMonths;
    result.styles = Object.keys(styles).map(function (k) {
      var S = styles[k];
      return { key: S.key, label: S.label, sold: S.sold, base: S.base, items: S.items, fewDays: S.fewDays, need: S.need };
    }).sort(function (a, b) { return b.base - a.base || (a.key < b.key ? -1 : 1); });
    var r1 = Math.round;
    result.inputs = [
      { name: "Target season", value: target + " (" + tSpan.first + " to " + tSpan.last + ")" },
      { name: "Items", value: sel },
      { name: "Channels", value: base.source === "AC1" ? "both stores together (the old AutoCount holds the shops only)" : sp.all ? "all channels" : channels.join(", ") },
      { name: "Base season", value: baseWords },
      { name: "Sold in the base season (actual)", value: baseSold + " units" },
      { name: "Base for a full season", value: r1(baseTotal) + " units: " + methodWords },
      { name: "Growth", value: (growth > 0 ? "+" : "") + growth + "% (typed on this page; there is no inputs sheet)" },
      { name: "Target demand", value: r1(demand) + " units = base x " + (1 + growth / 100).toFixed(2) },
      { name: "Size split", value: result.split.method },
      { name: "Stock now", value: counted
        ? tot.stock + " units at the close on " + dayIso(state.closeDay) + " (" + sp.once.places.join(", ") + ", each counted once)" + (sp.noPool.length ? "; " + noPoolWords(sp) : "")
        : "not counted (n/a): " + noPoolWords(sp) + ", so no need is worked out" },
      { name: "Open PO units", value: purchasing ? tot.open + " units (company-wide)" : "not available, so no need is worked out" },
      { name: "Suggested order", value: needOk ? tot.need + " units = for each colour of each style, size by size: target demand - stock now - open PO units, never below 0; then all added up" : "not worked out: " + needReason },
      { name: "Base data age", value: ageMonths + " months between the end of " + base.season + " and the start of " + target },
      { name: "Data as of", value: "sales to " + dayIso(model.dataTo) + "; stock close " + dayIso(state.closeDay) }
    ];
    result.assumptions = [
      base.source === "AC1" ? "Demand is the old AutoCount's units (the shops only), as sold before go-live; never stock movements." : [NOTE_DEMAND].concat(model.whose || []).join(" "),
      "The target season sells like the base season, times the growth you type.",
      "A colour that sold in the base season is counted as needed again, even if it is no longer made.",
      "Stock now and open PO units are all still on hand for the target season; nothing sells or arrives before it starts.",
      "Case packs and minimum order quantities are not in the data, so units are not rounded to packs.",
      "Orders go to suppliers about 18 months ahead; the target starts " + leadMonths + " month" + (leadMonths === 1 ? "" : "s") + " after the last sales day."
    ];
    if (result.baseNote) result.notes.push(result.baseNote);
    if (base.source === "AC1") {
      result.notes.push("The base is AC1 history: no stock-out correction is possible.");
      if (base.partialMonths.length) result.notes.push("AC1 marks " + base.partialMonths.join(", ") + " as a partial month, so the base may read low.");
    }
    if (base.running) result.notes.push(base.season + " is still running: sales are added for its days still to come.");
    if (leadMonths < 18) result.notes.push("The target starts in " + leadMonths + " months, inside the usual 18-month order lead time: an in-season or late order.");
    if (needOk && spare >= 0.5) result.notes.push(Math.round(spare).toLocaleString("en-SG") + " units in stock or on open POs are more than their own style, colour and size is expected to sell, so they are taken off nothing else.");
    if (from.none) result.notes.push("Items that sold without a size are one " + NO_SIZE + " row: their whole target demand, less all their stock and open PO units.");
    if (!counted) result.notes.push("Stock now is not counted (n/a): " + noPoolWords(sp) + ", so the need is not worked out. Pick All channels to count every place.");
    if (!purchasing) result.notes.push("Open PO units are not available, so the need per size is not worked out.");
    if (purchasing && !sp.all) result.notes.push("Open PO units are company-wide (a PO has no channel), so with " + channels.join(", ") + " picked they may cover other channels too and the need may read low.");
    var negative = stock.rows.reduce(function (n, r) { return picked(attrsOf(index, r.key)) ? n + r.negative : n; }, 0);
    if (counted && negative < 0) result.notes.push("Stock now includes negative balances (" + negative + " units). They never add to the order: check stock before ordering.");
    if (state.heavyRows) result.notes.push(adjustNote(state));
    result.standIn = base.source === "AC2" ? model.standIn : "";
    if (base.source === "AC2") result.notes = result.notes.concat(result.standIn || [], leftOutNote(model, base.from, base.to, channels));
    if (baseTotal <= 0) result.notes.push("Nothing sold in the base season for these items, so the suggestion is 0.");
    if (needOk && tot.need === 0 && demand > 0) {
      var left = units.reduce(function (n, u) { var l = unitLeft(u, 1 + growth / 100); return n + Object.keys(l).filter(shown).reduce(function (m, z) { return m + l[z]; }, 0); }, 0);
      result.notes.push(whyZeroNote(order, tot, left));
    }
    return result;
  }

  // How the demand of each style was shared over its sizes, in words. from: how many colours of a style by each way.
  function splitWords(from, base) {
    var season = base.season + " " + base.source;
    return "Suggestion. Each style is shared over its sizes as it sold in its own last complete seasons (the newest counts most: see Suggested size split), " +
      "over the sizes the colour is made in. " + from.seasons + " colour" + (from.seasons === 1 ? "" : "s") + " of a style that way; " + from.base + " by the sizes sold in " + season + "; " + from.none + " with items that have no size.";
  }

  // Owner UAT 11 Dec 2026: a 0 order says why and, when the page's growth range can reach one, the smallest whole growth %
  // at which anything is ordered. order(growth) is the sum of the page itself. left: the part units still needed after
  // stock and open POs. With none left they cover everything; else what is left rounds to 0, and that is the reason.
  function whyZeroNote(order, tot, left) {
    function orders(g) { return order(g).some(function (need) { return sumOf(need) > 0; }); }
    var lo = -100, hi = GROWTH_MAX;
    if (orders(hi)) while (hi - lo > 1) { var mid = Math.floor((lo + hi) / 2); if (orders(mid)) hi = mid; else lo = mid; }
    else hi = null;
    var held = "Stock now (" + tot.stock + " units) and open PO units (" + tot.open + ")", demand = "the target demand (" + Math.round(tot.demand) + " units)";
    var part = "only part of a unit in each style and colour, which rounds to 0, so the suggestion is 0.";
    var why = left < 1e-6 ? held + " already cover " + demand + " in every size of every style and colour, so the suggestion is 0."
      : tot.demand - left < 1e-6 ? "The target demand is " + part : held + " cover part of " + demand + ". The rest is " + part;
    return why +
      (hi === null ? "" : " Growth raises the target demand; an order first appears at a growth of " + hi + "% or more.");
  }

  // Plain-text order draft from an orderSuggestion result (the page's "Copy as order draft").
  function orderDraftText(res, title) {
    if (!res || !res.available) return "";
    var lines = ["SUGGESTION (not an order): " + (title || "order draft") + ", target " + res.target].concat(res.mix ? [res.mix.lead + ". " + res.mix.note] : [], res.baseNote ? [res.baseNote] : [], "", "Size\tSplit %\tTarget demand\tStock now\tOpen PO\tSuggested units");
    res.rows.forEach(function (r) {
      lines.push((r.label.size || r.key) + "\t" + r.pct.toFixed(1) + "\t" + Math.round(r.demand) + "\t" + (r.stock === null ? "n/a" : r.stock) + "\t" + (r.open === null ? "n/a" : r.open) + "\t" + (r.need === null ? "n/a" : r.need));
    });
    var t = res.totals;
    lines.push("Total\t" + t.pct.toFixed(1) + "\t" + Math.round(t.demand) + "\t" + (t.stock === null ? "n/a" : t.stock) + "\t" + (t.open === null ? "n/a" : t.open) + "\t" + (t.need === null ? "n/a" : t.need));
    lines.push("", "Inputs:");
    res.inputs.forEach(function (x) { lines.push("- " + x.name + ": " + x.value); });
    lines.push("", "Assumptions:");
    res.assumptions.forEach(function (x) { lines.push("- " + x); });
    var notes = res.notes.filter(function (x) { return x !== res.baseNote; });   // said at the top already
    if (notes.length) { lines.push("", "Notes:"); notes.forEach(function (x) { lines.push("- " + x); }); }
    lines.push("", "The decision stays with the buyer.");
    return lines.join("\n");
  }

  return {
    DEFAULTS: DEFAULTS, CHANNEL_POOLS: CHANNEL_POOLS,
    dayNum: dayNum, dayIso: dayIso, seasonOf: seasonOf, seasonMonths: seasonMonths,
    parseItemDays: parseItemDays, parseItemIndex: parseItemIndex, parseStockState: parseStockState,
    parsePurchasing: parsePurchasing, parseAc1: parseAc1, applyAdjustRule: applyAdjustRule,
    salesClearSpeed: salesClearSpeed, salesByAttribute: salesByAttribute, seasonHistory: seasonHistory,
    openPoBySize: openPoBySize, sizeSplit: sizeSplit,
    targetSeasons: targetSeasons, stockBySize: stockBySize, orderSuggestion: orderSuggestion, orderDraftText: orderDraftText
  };
});
