/* XB Performance Hub: buying tools (#246 lane L3).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds
 * this file unchanged (lane L6/H4 wires it in), and tests/test_sales_margin_desk_buying_tools.py runs
 * it with Node over fake data. Fields are always read by name, never by position.
 *
 * Inputs (read by the page through the viewer's own Google Drive connector):
 *   - finance/sales_item_days.json.gz   xb.ac2.sales_item_days v1: AC2 sales lines per day x channel
 *     x item. The ONLY source of demand (owner ruling R1, 8 Dec 2026): units are net of returns, and
 *     giveaway units (lines with a zero subtotal) are left out.
 *   - stock_item_index.json.gz          xb.ac2.stock_item_index v1: brand, gender, category, size,
 *     colour and style per item.
 *   - analysis_stock_state.json.gz      xb.ac2.analysis_stock_state v1: per item and pool, the first
 *     stocked day and the days whose pool close was zero or negative. Used for days in stock only,
 *     never for demand. Closes include manual adjustments and stock takes (plan section 4), so doubtful
 *     rows are flagged, not hidden. An optional zero_intervals_ex_adjust field (VM lane L8, not written
 *     yet) is used instead of zero_intervals when present.
 *   - analysis_purchasing.json.gz       xb.ac2.analysis_purchasing v1: open PO units per item.
 *   - ac1_sales_monthly.json.gz         xb.ac1.sales_monthly v1: sales before go-live, units per item
 *     and month. Never added to AC2 figures.
 *
 * Tools (each returns plain data the page shows and Ask Claude reads):
 *   salesClearSpeed  units sold per day in stock, sell-out time, days out, lost demand, sell-through,
 *                    ranked; style level by default, with colour, size and item drill-downs
 *   salesByAttribute units by brand, gender, category, style, colour, size or item
 *   seasonHistory    units by season (FW = Aug-Jan, SS = Feb-Jul) and attribute, AC1 and AC2 apart
 *   openPoBySize     ordered, received and open PO units by attribute
 *   sizeSplit        suggested size split: weighted share of the last complete seasons, labelled
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBBuyingTools = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var EXCLUDE_CODES = ["DEFAULT ITEM"];
  var NOT_IN_INDEX = "(not in item list)";
  var BLANK = "(blank)";
  var NO_BRAND = "(No brand)";
  // Defaults from the G0 plan (r2 sections 2 and 11); the page may pass other values.
  var DEFAULTS = {
    minDays: 3,          // fewer days in stock than this: shown, not ranked
    fewSales: 5,         // fewer units than this: marked "few sales"
    lostWithinDays: 14,  // sold out within this many days of stocking and still out: lost demand
    splitSeasons: 3,
    splitWeights: [3, 2, 1]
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
  var NOTE_ADJUST = "Days in stock come from stock balances, which include manual adjustments and stock takes.";
  var NOTE_ADJUST_EX = "Days in stock leave out manual adjustments and stock takes.";
  var NOTE_SELL_OUT_DAY = "Days in stock include the day it sold out: that day opened with stock.";
  var NOTE_DEMAND ="Demand is AC2 sales lines only: units net of returns, giveaways left out.";
  var NOTE_STORE_POOLS = "Store tills count days in stock across both store pools (retail network and outlets).";

  function fail(code, detail) {
    var e = new Error(code + (detail ? ": " + detail : ""));
    e.code = code;
    return e;
  }
  function str(v) { return v === null || v === undefined ? "" : String(v); }
  function codeKey(c) { return str(c).trim().toUpperCase(); }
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
  function monthOf(n) { return dayIso(n).slice(0, 7); }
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
  function parseItemDays(raw) {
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
      var units = num(r[RF.units]), give = num(r[RF.giveaway_units]);
      rows.push({ day: start + r[RF.day], channel: ch, item: code, demand: units - give, giveaway: give, returned: num(r[RF.returned_units]) });
    });
    return { dataFrom: start, dataTo: dayNum(raw.data_to), channels: channels, rows: rows };
  }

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
        size: get(r, "size") || get(r, "size_raw"), colour: get(r, "colour"),
        styleCode: get(r, "style_code"), styleName: get(r, "style_name"),
        sizeOrder: IF.size_order !== undefined && typeof r[IF.size_order] === "number" ? r[IF.size_order] : null
      };
    });
    return { byCode: byCode };
  }

  function parseStockState(raw) {
    checkSchema(raw, "xb.ac2.analysis_stock_state", "schema_version", 1, "stock_state");
    var F = fieldMap(raw.fields, ["item", "pool", "first_stock_day", "zero_intervals", "qty_now", "opening_at_golive", "received"], "stock state");
    // L8 (optional, later): closes recomputed without manual adjustments and stock takes.
    var trusted = F.zero_intervals_ex_adjust !== undefined;
    var day0 = dayNum(raw.day0), closeDay = dayNum(raw.built_from_close_day);
    if (closeDay < day0) throw fail("shape", "close day before day0");
    var pools = (raw.pools || []).map(function (p) { return str(p.id); });
    var items = (raw.items || []).map(str);
    var byItem = {}, fallbackRows = 0;
    (raw.rows || []).forEach(function (r) {
      var code = items[r[F.item]], pool = pools[r[F.pool]];
      if (code === undefined || pool === undefined) throw fail("shape", "stock state row points outside items or pools");
      var first = r[F.first_stock_day];
      // A row without adjusted intervals falls back to its raw intervals (never to "always in stock").
      var ex = trusted ? r[F.zero_intervals_ex_adjust] : null;
      if (trusted && !Array.isArray(ex)) fallbackRows++;
      var iv = Array.isArray(ex) ? ex : r[F.zero_intervals] || [];
      var rec = r[F.received] || {}, recTotal = 0;
      Object.keys(rec).forEach(function (m) { recTotal += num(rec[m]); });
      (byItem[codeKey(code)] = byItem[codeKey(code)] || []).push({
        pool: pool,
        first: typeof first === "number" ? day0 + first : null,
        intervals: iv.map(function (p) { return [day0 + p[0], day0 + p[1]]; }),
        qtyNow: num(r[F.qty_now]), opening: num(r[F.opening_at_golive]), received: recTotal
      });
    });
    return { day0: day0, closeDay: closeDay, pools: pools, trusted: trusted, fallbackRows: fallbackRows, byItem: byItem };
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
    return { lines: lines, openByItem: openByItem };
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
    var rows = (state.byItem[codeKey(code)] || []).filter(function (r) { return pools.indexOf(r.pool) >= 0; });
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

  // ---- Tool: sales clear speed
  // opts: {from, to (ISO days), channels, pools, level: style|colour|size|item, filter, sort: speed|units,
  //        minDays, fewSales, lostWithinDays}
  function salesClearSpeed(model, index, state, purchasing, opts) {
    opts = opts || {};
    if (!state) throw fail("stock_state_missing");
    var level = opts.level || "style";
    if (["style", "colour", "size", "item"].indexOf(level) < 0) throw fail("level", level);
    var minDays = opts.minDays === undefined ? DEFAULTS.minDays : opts.minDays;
    var fewSales = opts.fewSales === undefined ? DEFAULTS.fewSales : opts.fewSales;
    var lostWithin = opts.lostWithinDays === undefined ? DEFAULTS.lostWithinDays : opts.lostWithinDays;
    var channels = channelSet(model, opts.channels);
    var pools = poolsFor(channels, state, opts.pools);
    // The period is clipped to days both the sales file and the stock file hold.
    var lo = Math.max(model.dataFrom, state.day0), hi = Math.min(model.dataTo, state.closeDay);
    var from = Math.max(opts.from ? dayNum(opts.from) : lo, lo), to = Math.min(opts.to ? dayNum(opts.to) : hi, hi);
    if (from > to) throw fail("period", "no day held by both the sales and the stock files");

    // Demand per item and day (all days held, for sell-out spells). Sell-through counts every channel:
    // stock moves between pools by transfer (the e-sales pool receives no goods directly), so only the
    // whole company's sales over the whole company's stock is a fair ratio.
    var demand = {}, codes = {}, life = {};
    model.rows.forEach(function (r) {
      var k = codeKey(r.item);
      if (!passes(opts.filter, attrsOf(index, r.item))) return;
      if (r.day >= lo && r.day <= hi) life[k] = (life[k] || 0) + r.demand;
      if (channels.indexOf(r.channel) < 0) return;
      codes[k] = r.item;
      var e = demand[k] = demand[k] || { byDay: {}, units: 0, returned: 0, giveaway: 0 };
      e.byDay[r.day] = (e.byDay[r.day] || 0) + r.demand;
      if (r.day >= from && r.day <= to) { e.units += r.demand; e.returned += r.returned; e.giveaway += r.giveaway; }
    });
    // Items stocked in the pools count too: in stock with no sales is a speed of 0.
    Object.keys(state.byItem).forEach(function (k) {
      var rows = state.byItem[k].filter(function (r) { return pools.indexOf(r.pool) >= 0; });
      if (!rows.length || codes[k]) return;
      var code = k, a = attrsOf(index, k);
      if (a) code = a.code;
      if (!passes(opts.filter, a)) return;
      codes[k] = code;
    });

    var groups = {};
    Object.keys(codes).sort().forEach(function (k) {
      var code = codes[k], a = attrsOf(index, code), g = groupOf(level, code, a);
      var G = groups[g.key] = groups[g.key] || {
        key: g.key, label: g.label, items: 0, units: 0, returned: 0, giveaway: 0, life: 0, opening: 0, received: 0,
        qtyNow: 0, onOrder: purchasing ? 0 : null, days: null, byDay: {}, flags: {}
      };
      var e = demand[k] || { byDay: {}, units: 0, returned: 0, giveaway: 0 };
      var sd = itemDays(state, code, pools);
      G.items++;
      G.units += e.units; G.returned += e.returned; G.giveaway += e.giveaway; G.life += life[k] || 0;
      Object.keys(e.byDay).forEach(function (d) { G.byDay[d] = (G.byDay[d] || 0) + e.byDay[d]; });
      // Stock now and the negative check follow the selected pools; the stock base for sell-through and
      // the source check take every pool, so transfers between pools cancel out.
      sd.rows.forEach(function (r) {
        G.qtyNow += r.qtyNow;
        if (r.qtyNow < 0) G.flags.check_stock = true;
      });
      var all = state.byItem[k] || [], base = 0;
      all.forEach(function (r) { G.opening += r.opening; G.received += r.received; base += r.opening + r.received; });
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
        inStockDays: null, outDays: null, soldWhileOut: null, speed: null, sellOutDays: null, soldOutOn: null, lostDemand: false, signal: "",
        sellThrough: { sold: G.life, base: G.opening + G.received, pct: G.opening + G.received > 0 ? G.life / (G.opening + G.received) : null },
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
      ["check_stock", "stock_source_unclear", "not_in_index"].forEach(function (f) { if (G.flags[f]) row.flags.push(f); });
      return row;
    });

    var sort = opts.sort || "speed";
    if (sort !== "speed" && sort !== "units") throw fail("sort", sort);
    var cmp = function (a, b) {
      if (sort === "speed" && a.speed !== b.speed) return b.speed - a.speed;
      if (a.units !== b.units) return b.units - a.units;
      if (sort === "units" && a.speed !== b.speed) return (b.speed || 0) - (a.speed || 0);
      return a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
    };
    var ranked = rows.filter(function (r) { return r.ranked; }).sort(cmp);
    ranked.forEach(function (r, i) { r.rank = i + 1; });
    var unranked = rows.filter(function (r) { return !r.ranked; }).sort(function (a, b) {
      return a.units !== b.units ? b.units - a.units : a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
    });
    var all = ranked.concat(unranked), tot = { items: 0, units: 0, returned: 0, giveaway: 0, sold: 0, base: 0, qtyNow: 0, onOrder: purchasing ? 0 : null };
    all.forEach(function (r) {
      tot.items += r.items; tot.units += r.units; tot.returned += r.returned; tot.giveaway += r.giveaway;
      tot.sold += r.sellThrough.sold; tot.base += r.sellThrough.base; tot.qtyNow += r.qtyNow;
      if (purchasing) tot.onOrder += r.onOrder;
    });
    var notes = [NOTE_DEMAND, state.trusted ? NOTE_ADJUST_EX : NOTE_ADJUST, NOTE_SELL_OUT_DAY,
      "Speed = units sold in the period / days in stock in the period. Ranked with at least " + minDays + " days in stock, or with fewer when it sold out and is still out (lost demand); fewer than " + fewSales + " units is marked few sales.",
      "Lost demand = sold out within " + lostWithin + " days of stocking and still out on " + dayIso(state.closeDay) + "; open PO units are shown beside it.",
      "Sell-through = units sold in all channels from " + dayIso(lo) + " to " + dayIso(hi) + " / (stock at go-live + goods received) in all pools; transfers between pools cancel out.",
      "Stock source unclear = stocked, but no go-live stock and no goods receipt in any pool (a manual adjustment, or a transfer from a location outside the pools)."];
    notes.push("Stock at go-live is the close on the go-live day; any sales between go-live and " + dayIso(lo) + " are not counted, so sell-through may read low.");
    if (state.fallbackRows) notes.push(state.fallbackRows + " stock rows had no adjusted intervals, so their raw intervals were used.");
    if (channels.some(function (c) { return c === "mg_pos" || c === "jbm_pos"; }) && !(opts.pools && opts.pools.length)) notes.push(NOTE_STORE_POOLS);
    if (!purchasing) notes.push("Open PO units not loaded.");
    return {
      period: { from: dayIso(from), to: dayIso(to), days: to - from + 1 }, closeDay: dayIso(state.closeDay),
      level: level, sort: sort, channels: channels, pools: pools,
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
    return { by: by, period: { from: dayIso(from), to: dayIso(to) }, channels: channels, rows: rows, totals: tot, notes: [NOTE_DEMAND] };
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
        season: E.season, source: E.source, complete: complete, months: months, rows: rows, total: E.total,
        note: E.source === "AC1" ? "Before go-live; channel mix unknown; no stock-out correction possible." : "AC2 sales lines (" + channels.join(", ") + ")."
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
    return { by: by, rows: rows, totals: tot, notes: ["Open = ordered - received on each PO line, never below 0. AutoCount keeps no supplier delivery date."] };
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
    // Largest remainder in tenths of a percent, so the column sums to exactly 100.0.
    var keys = Object.keys(share), tenths = {}, given = 0;
    keys.forEach(function (k) { var x = share[k] / wsum * 1000; tenths[k] = Math.floor(x); given += tenths[k]; });
    keys.slice().sort(function (a, b) {
      var ra = share[a] / wsum * 1000 - tenths[a], rb = share[b] / wsum * 1000 - tenths[b];
      return rb - ra || (a < b ? -1 : 1);
    }).slice(0, keys.length ? 1000 - given : 0).forEach(function (k) { tenths[k]++; });
    var rows = keys.map(function (k) { return { key: k, label: labels[k], pct: tenths[k] / 10 }; });
    if (by === "size") rows.sort(bySizeThenKey); else rows.sort(function (a, b) { return b.pct - a.pct || (a.key < b.key ? -1 : 1); });
    var method = "Suggestion. Size split = weighted share of the last " + inputs.length + " complete season" + (inputs.length === 1 ? "" : "s") +
      (inputs.length ? " (" + inputs.map(function (x) { return x.season + " " + x.source + " x" + x.weight; }).join(", ") + ")" : "") +
      ". AC2 seasons are corrected for stock-outs (units per day in stock x season days) where stock data allows; AC1 seasons cannot be (no stock data before go-live; channel mix unknown). Rounded to 0.1%; the decision stays with the buyer.";
    hist.seasons.forEach(function (s) {
      var gaps = s.months.filter(function (m) { return m.gap; }).map(function (m) { return m.month; });
      if (gaps.length) notes.push(s.season + " " + s.source + " has a gap (" + gaps.join(", ") + ") and is left out.");
    });
    return { label: "Suggestion", by: by, rows: rows, method: method, inputs: inputs, notes: notes };
  }

  return {
    DEFAULTS: DEFAULTS, CHANNEL_POOLS: CHANNEL_POOLS,
    dayNum: dayNum, dayIso: dayIso, seasonOf: seasonOf, seasonMonths: seasonMonths,
    parseItemDays: parseItemDays, parseItemIndex: parseItemIndex, parseStockState: parseStockState,
    parsePurchasing: parsePurchasing, parseAc1: parseAc1,
    salesClearSpeed: salesClearSpeed, salesByAttribute: salesByAttribute, seasonHistory: seasonHistory,
    openPoBySize: openPoBySize, sizeSplit: sizeSplit
  };
});
