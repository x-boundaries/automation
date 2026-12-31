/* XB Performance Hub: two Buying views, Sizes and colours and Clear speed, and their periods (#292 rows 85 and 87).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js, top_sellers.js, buying_tools.js,
 * hub_shopify.js, hub_figures.js and xb_columns.js. tests/test_hub_buying.py runs it with Node on made-up data. Pure: no DOM, no network, no clock.
 * Every figure comes from buying_tools.js; this file picks the days, puts the figures in words and draws them.
 *
 *   var BV = XBHubBuying.make(ui);
 *   ui = the page's helpers { esc, cls, pct, tbar, segHtml, moreBtn, moreCls, allBtn, howBox, notesList, flagWords,
 *        head(title, sub), adjustText(), rowName(row) }
 *   d  = the page's loaded data { btModel, btIndex, stockState, purchasing, purchasingNote, ac1 }
 *   s  = what is picked { period, size, colour, hist, brand, gender, category, style, styleName, channels (null = all),
 *        channelLabel, level, sort (one of SORTS), col and dir (the column pressed, "" for none), showAll {}, show ("soldOut": Clear speed has the products of Home's sold-out alert only) }
 *
 * models(figures, days) makes d.btModel, the demand of every Buying figure, from the Hub's corrected sales (INT-AUT292-063), and
 * the model of AutoCount's own units, which only BT.applyAdjustRule may read.
 *
 * Sizes and colours reads days since the go-live of the new AutoCount or one whole season of the old one, never both. Clear speed
 * needs sales and stock, so it reads the days since go-live only: the days that both files hold. Own dates may start before
 * them; the view then says from which day the figures run.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_metrics.js") : root.XBHubMetrics,
    node ? require("../sales_margin_desk/top_sellers.js") : root.XBTopSellers, node ? require("../sales_margin_desk/buying_tools.js") : root.XBBuyingTools,
    node ? require("../shared/xb_columns.js") : root.XBColumns, node ? require("./hub_shopify.js") : root.XBHubShopify, node ? require("./hub_figures.js") : root.XBHubFigures);
  if (node) module.exports = api;
  else root.XBHubBuying = api;
})(typeof self !== "undefined" ? self : this, function (HM, TS, BT, XC, HS, HF) {
  "use strict";
  var LEVELS = [["product", "Whole product"], ["style", "Style"], ["colour", "Colour"], ["size", "Size"], ["item", "Item"]], MAX_ROWS = 100;
  // Made-up items that stand for sales without a known item: nobody can buy them.
  var NO_ITEM = [[TS.NOT_YET, "Shopee or Lazada order that is not in AutoCount yet", "Shopee and Lazada orders that are not in AutoCount yet"], [HS.NO_CODE, "Shopify unit without an item code", "Shopify units without an item code"]];
  /* models(figures, days) -> { demand, stock }. figures = XBHubFigures.of(), days = AutoCount's own item file on the same finished days.
   * demand: what buyers paid for and kept, for every Buying figure. stock: AutoCount's own units, for BT.applyAdjustRule, which weighs
   * AutoCount's own stock corrections against AutoCount's own sales. */
  function models(figures, days) { var u = HF.units(figures); return { demand: Object.assign(BT.parseItemDays(figures.sg.days, Object.assign({ leaveOut: NO_ITEM }, u)), { faults: u.faults, faultsRest: u.rest }), stock: BT.parseItemDays(days) }; }

  // The orders of Clear speed: [key, button, what the line under the title says].
  var SORTS = [["speed", "Fastest first", "Fastest first."], ["slowest", "Slowest first", "Slowest first: what is in stock now, then what is gone."], ["units", "Most units first", "Most units first."],
    ["missed", "Missed sales only", "Only what sold out fast and is still out, the most units first."]];
  // Its columns that sort: a press sorts every row, before the list is cut. What has no figure stays last.
  var SPEED_COLS = {
    name: function (x) { var l = x.label; return String(l.styleName || l.style || l.item || x.key).toUpperCase(); }, units: function (x) { return x.units; }, speed: function (x) { return x.speed; }, qtyNow: function (x) { return x.qtyNow; }, onOrder: function (x) { return x.onOrder; },
    inStockDays: function (x) { return x.inStockDays; }, outDays: function (x) { return x.outDays; }, soldOutOn: function (x) { return x.soldOutOn; }, lostUnits: function (x) { return x.lostDemand ? x.lostUnits : null; }, sellThrough: function (x) { return x.sellThrough.pct; }
  };
  function byColumn(rows, col, dir) {
    var val = SPEED_COLS[col];
    if (!val) return rows;
    return rows.map(function (r, i) { return { r: r, i: i, v: val(r) }; }).sort(function (a, b) {
      return (a.v == null) - (b.v == null) || (a.v === b.v ? a.i - b.i : (a.v < b.v ? -1 : 1) * (dir < 0 ? -1 : 1));
    }).map(function (x) { return x.r; });
  }
  function fail(code, detail) { var e = new Error(code + (detail ? ": " + detail : "")); e.code = code; return e; }
  // A real day as YYYY-MM-DD: 2026-02-31 is not one.
  function isDay(v) { return /^\d{4}-\d\d-\d\d$/.test(v) && !isNaN(Date.parse(v + "T00:00:00Z")) && TS.dayIso(TS.dayNum(v)) === v; }
  function same(a, b) { return String(a || "").toUpperCase() === String(b || "").toUpperCase(); }
  function units(v) { return v == null ? "n/a" : nf(v); }
  function nf(v) { return Math.round(v).toLocaleString("en-SG"); }
  function pc1(v, t) { return t > 0 ? (v / t * 100).toFixed(1) + "%" : "n/a"; }
  function dayWords(iso) { return +iso.slice(8) + " " + HM.monthLabel(iso.slice(0, 7)); }
  function nice(s) { return s && s === s.toUpperCase() && /[A-Z]{3}/.test(s) ? s.toLowerCase().replace(/(^|[\s\/(-])([a-z])/g, function (m, a, b) { return a + b.toUpperCase(); }) : s; }
  // Item words that are missing in AutoCount say so.
  function attrWord(kind, k) { return k === "(blank)" ? (kind === "size" ? "No size" : "No colour") : k === "(not in item list)" ? "Not in item list" : same(k, "DEFAULT") ? "Default" : kind === "colour" ? nice(k) : k; }
  // DEFAULT is AutoCount's own filler, not a size or a colour: it is counted, and named under the bars.
  function attrReal(k) { return k !== "(blank)" && k !== "(not in item list)" && !same(k, "DEFAULT"); }
  function genderWord(g) { return TS.GENDERS[g] || nice(g); }
  function byUnits(a, b) { return b.units - a.units; }
  function sumUnits(rows) { return rows.reduce(function (n, r) { return n + r.units; }, 0); }
  function bySize(order) { return function (a, b) { var x = order[a], y = order[b]; return x === y ? (a < b ? -1 : 1) : x == null ? 1 : y == null ? -1 : x - y; }; }

  // ---- Periods. { value, label, note, group, a, b (ISO days) } or { ..., season, gap } for a season of the old book.
  function seasonsOf(d) {
    if (!d.szS) d.szS = BT.seasonHistory(d.btModel, d.ac1, d.btIndex, { by: "gender" }).seasons.filter(function (s) { return s.months.length; }).reverse();
    return d.szS;
  }
  function nextMonth(ym) { var y = +ym.slice(0, 4), m = +ym.slice(5); return m === 12 ? y + 1 + "-01" : y + "-" + ("0" + (m + 1)).slice(-2); }
  function prevMonth(ym) { var y = +ym.slice(0, 4), m = +ym.slice(5); return m === 1 ? y - 1 + "-12" : y + "-" + ("0" + (m - 1)).slice(-2); }
  function monthEnd(ym) { return TS.dayIso(TS.dayNum(nextMonth(ym) + "-01") - 1); }
  function monthsWords(a, b) { return a.slice(0, 4) === b.slice(0, 4) ? HM.monthLabel(a).slice(0, 3) + " to " + HM.monthLabel(b) : HM.monthLabel(a) + " to " + HM.monthLabel(b); }
  function daysWords(a, b) { return a === b ? dayWords(a) : XC.dates(a + " to " + b); }
  // Seasons of the new book, the last 30 and 90 days, then each month, newest first; cut to the days held.
  function dayPeriods(d, lo, hi, group) {
    var out = [];
    function add(label, a, b) {
      a = a < lo ? lo : a; b = b > hi ? hi : b;
      if (a <= b && !out.some(function (x) { return x.a === a && x.b === b; })) out.push({ value: "d|" + a + "|" + b, label: label, note: daysWords(a, b), group: group, a: a, b: b });
    }
    seasonsOf(d).filter(function (s) { return s.source === "AC2"; }).forEach(function (s) { add(s.season + (s.complete ? "" : " so far"), s.months[0].month + "-01", monthEnd(s.months[s.months.length - 1].month)); });
    var end = TS.dayNum(hi);
    add("Last 30 days", TS.dayIso(end - 29), hi);
    add("Last 90 days", TS.dayIso(end - 89), hi);
    for (var ym = hi.slice(0, 7), n = 0; ym >= lo.slice(0, 7) && n < 24; ym = prevMonth(ym), n++) add(HM.monthLabel(ym), ym + "-01", monthEnd(ym));
    return out;
  }
  function sizePeriods(d) {
    var m = d.btModel, lo = TS.dayIso(m.dataFrom), hi = TS.dayIso(m.dataTo), old = seasonsOf(d).filter(function (s) { return s.source === "AC1"; });
    var group = old.length ? "Old AutoCount, whole seasons (" + monthsWords(old[old.length - 1].months[0].month, old[0].months[old[0].months.length - 1].month) + ")" : "";
    return dayPeriods(d, lo, hi, "Any day since " + dayWords(lo)).concat(old.map(function (s) {
      var gap = s.months.filter(function (x) { return x.gap; }).map(function (x) { return HM.monthLabel(x.month); });
      return { value: "s|" + s.season, label: s.season, note: monthsWords(s.months[0].month, s.months[s.months.length - 1].month) + (gap.length ? ", " + gap.join(" and ") + " missing" : ""), group: group, season: s.season, gap: gap };
    }));
  }
  // The days Clear speed can count: held by both the sales and the stock file.
  function speedDays(d) { return { from: TS.dayIso(Math.max(d.btModel.dataFrom, d.stockState.day0)), to: TS.dayIso(Math.min(d.btModel.dataTo, d.stockState.closeDay)) }; }
  function speedPeriods(d) {
    var held = speedDays(d), all = "d|" + held.from + "|" + held.to;
    return [{ value: "all", label: "All days", note: daysWords(held.from, held.to), group: "", a: held.from, b: held.to }]
      .concat(dayPeriods(d, held.from, held.to, "Since " + dayWords(held.from)).filter(function (p) { return p.value !== all; }));
  }
  /* period(list, value) -> the picked one, own dates ("d|from|to") included; the first when the value is not known. */
  function period(list, value) {
    var hit = list.filter(function (x) { return x.value === value; })[0], own = /^d\|(\d{4}-\d\d-\d\d)\|(\d{4}-\d\d-\d\d)$/.exec(value || "");
    return hit || (own && isDay(own[1]) && isDay(own[2]) && own[1] <= own[2] ? { value: value, label: "Own dates", a: own[1], b: own[2], note: daysWords(own[1], own[2]) } : list[0]);
  }
  /* speedDates(d, from, to) -> { from, to: the days counted, held: is any of them in the data, note: the plain line when
   * the picked dates start before the data or end after it, else "" }. Empty dates mean no limit; a date that is no day, or an end before the start, is refused. */
  function speedDates(d, from, to) {
    [from, to].forEach(function (v) { if (v && !isDay(String(v))) throw fail("date", "from and to must be real days written YYYY-MM-DD"); });
    if (from && to && from > to) throw fail("period", "the end is before the start; ask for the dates again");
    var held = speedDays(d), a = from || held.from, b = to || held.to, early = a < held.from, late = b > held.to, lo = early ? held.from : a, hi = late ? held.to : b, any = lo <= hi;
    var file = early && late ? "Sales and stock data run from " + daysWords(held.from, held.to) : early ? "Sales and stock data start on " + dayWords(held.from) : "Sales and stock data end on " + dayWords(held.to);
    return { from: lo, to: hi, held: any, note: !any ? "You picked " + daysWords(a, b) + ". Sales and stock data run from " + daysWords(held.from, held.to) + ", so there is nothing to show for these dates."
      : early || late ? "You picked " + daysWords(a, b) + ". " + file + ", so the figures are for " + daysWords(lo, hi) + "." : "" };
  }

  // ---- Long lists of sizes. All brands together hold far more sizes than one brand (#292 row 115: the page opens on
  // all of them), so a list of more than FIRST_ROWS sizes starts short; the page's Show all button shows the rest.
  var FIRST_ROWS = 20, FIRST_BARS = 10, FIRST_STYLES = 30;
  function isLong(rows) { return rows.length > FIRST_ROWS; }
  // The n rows of a list with the largest value, in the list's own order.
  function largest(rows, value, n) {
    var keep = rows.map(function (r, i) { return i; }).sort(function (a, b) { return value(rows[b]) - value(rows[a]) || a - b; }).slice(0, n);
    return rows.filter(function (r, i) { return keep.indexOf(i) >= 0; });
  }
  /* firstBars(rows, value(row), all) -> { shown, more, units }: the sizes to draw as bars, in their own order. Of a long
   * list these are the FIRST_BARS largest; more and units say how many sizes are not drawn and what they add up to. */
  function firstBars(rows, value, all) {
    if (all || !isLong(rows)) return { shown: rows, more: 0, units: 0 };
    var shown = largest(rows, value, FIRST_BARS), left = rows.filter(function (r) { return shown.indexOf(r) < 0; });
    return { shown: shown, more: left.length, units: left.reduce(function (n, r) { return n + value(r); }, 0) };
  }
  // What to order first: the most units to order, then what sold most in the base season.
  function orderFirst(x) { return (x.need || 0) + x.base / 1e9; }
  /* orderStyles(styles) -> { shown, more, units }: the styles of an order suggestion to list, what to order first on top;
   * more and units say how many are not listed and what they add up to (units null when no order is worked out). */
  function orderStyles(styles) {
    var list = styles.slice().sort(function (a, b) { return orderFirst(b) - orderFirst(a); }), rest = list.slice(FIRST_STYLES);
    return { shown: list.slice(0, FIRST_STYLES), more: rest.length, units: styles.some(function (s) { return s.need === null; }) ? null : rest.reduce(function (n, s) { return n + s.need; }, 0) };
  }
  /* orderWords(r) -> what an order suggestion says first: lead (the big figure) and notes (the lines right under it), and
   * the same words for its Excel files, over their rows: sizesFile and stylesFile, { title, lines } or null for none.
   * The file by style holds the styles on the screen, so it also says how many are not in it (row 145). */
  function orderWords(r) {
    var n = function (v) { return Math.round(v).toLocaleString("en-SG"); }, need = r.totals.need;
    var lead = r.mix ? r.mix.lead : (need !== null ? "Order " + n(need) : "Target demand " + n(r.demand)) + " units for " + r.target;
    var notes = [r.baseNote, r.standIn, r.mix && r.mix.note].filter(Boolean), st = orderStyles(r.styles);
    var left = !st.more ? null : st.units === null ? "This file holds the " + st.shown.length + " largest of " + n(r.styles.length) + " styles."
      : "This file holds the " + st.shown.length + " styles with the most to order. The other " + n(st.more) + (st.more === 1 ? " style comes to " : " styles come to ") + n(st.units) + " units to order.";
    var styleLines = [r.baseNote, r.standIn, left].filter(Boolean);
    return { lead: lead, notes: notes, sizesFile: notes.length ? { title: lead, lines: notes } : null,
      stylesFile: styleLines.length ? { title: "Order for " + r.target + ", by style", lines: styleLines } : null };
  }
  // The class of row i of a table of sizes: a row after the first ones of a long list hides until Show all.
  function rowCls(rows, i) { return isLong(rows) && i >= FIRST_ROWS ? ' class="older"' : ""; }

  // ---- What Ask Claude reads. One reading holds at most 31,000 bytes (xb_ask.js), and all brands hold over a hundred
  // sizes and thousands of styles. So a long list keeps its largest rows, says how many it leaves out and what they add
  // up to, and the totals stay those of every row. ASK_ROWS: [sizes, styles] kept, tried until the reading fits.
  var ASK_BYTES = 28000, ASK_ROWS = [[60, 60], [60, 30], [40, 15], [25, 10], [15, 5], [8, 3]], ASK_FROM = [0, 1, 2, 4];
  function askBytes(x) { return new TextEncoder().encode(JSON.stringify(x)).length; }
  // build(sizes, styles) -> a reading; level 0 to 3 is the detail xb_ask.js asks for.
  function askFit(build, level) {
    for (var i = ASK_FROM[level || 0] || 0; ; i++) {
      var out = build(ASK_ROWS[i][0], ASK_ROWS[i][1]);
      if (i === ASK_ROWS.length - 1 || askBytes(out) <= ASK_BYTES) return out;
    }
  }
  // leftOut(all, kept, what, fields) -> null when nothing is left out, else how many rows and their sums.
  function leftOut(all, kept, what, fields) {
    if (kept.length === all.length) return null;
    var out = { rows: all.length - kept.length, of: all.length, note: "The " + kept.length + " " + what + " are listed; the totals cover all " + all.length + "." };
    var sum = function (rows, f) { return rows.reduce(function (n, r) { return n + (r[f] || 0); }, 0); };
    fields.forEach(function (f) { out[f] = all.every(function (r) { return r[f] == null; }) ? null : Math.round((sum(all, f) - sum(kept, f)) * 100) / 100; });
    return out;
  }
  // An order suggestion for Claude: the sizes and styles to order first, then those that sell most.
  function askOrder(r, level) {
    return askFit(function (sizes, styles) {
      var rows = largest(r.rows, function (x) { return (x.need || 0) + x.demand / 1e9; }, sizes), st = largest(r.styles, orderFirst, styles);
      return Object.assign({}, r, { rows: rows, sizes_left_out: leftOut(r.rows, rows, "largest sizes", ["base", "demand", "stock", "open", "need"]), styles: st, styles_left_out: leftOut(r.styles, st, "largest styles", ["sold", "base", "need"]) });
    }, level);
  }
  // Seasons and the size split for Claude: the same sizes in every season, those that sold most over all of them.
  function askSeasons(hist, split, level) {
    var sum = {};
    hist.seasons.forEach(function (s) { s.rows.forEach(function (x) { sum[x.key] = (sum[x.key] || 0) + x.units; }); });
    var keys = Object.keys(sum).map(function (k) { return { key: k, units: sum[k] }; });
    return askFit(function (sizes) {
      var on = {}, cut = function (rows, f) { var kept = rows.filter(function (x) { return on[x.key]; }); return { rows: kept, sizes_left_out: leftOut(rows, kept, "sizes that sold most over all seasons", [f]) }; };
      largest(keys, function (x) { return x.units; }, sizes).forEach(function (x) { on[x.key] = 1; });
      return { season_history: Object.assign({}, hist, { seasons: hist.seasons.map(function (s) { return Object.assign({}, s, cut(s.rows, "units")); }) }), size_split: Object.assign({}, split, cut(split.rows, "pct")) };
    }, level);
  }
  function askStock(r, level) {
    return askFit(function (sizes) {
      var rows = largest(r.rows, function (x) { return (x.stock || 0) + (x.open || 0); }, sizes);
      return Object.assign({}, r, { rows: rows, sizes_left_out: leftOut(r.rows, rows, "largest sizes", ["stock", "negative", "ordered", "received", "open"]) });
    }, level);
  }
  function askSpeed(r, level) {
    return askFit(function (sizes, n) { return Object.assign({}, r, { rows: r.rows.slice(0, n), listed: Math.min(n, r.rows.length) }); }, level);
  }

  function make(ui) {
    var esc = ui.esc, cls = ui.cls, pct = ui.pct, tbar = ui.tbar, segHtml = ui.segHtml, moreBtn = ui.moreBtn, moreCls = ui.moreCls, allBtn = ui.allBtn, howBox = ui.howBox, notesList = ui.notesList;
    // What stands in for a missing file, in plain sight; the notes on the page then do not say it again.
    function standInHtml(d) { var m = d.btModel; return !m.standIn ? "" : '<div data-standin>' + HF.kept(m.faults, esc) + (m.faultsRest ? '<p class="facts">' + esc(m.faultsRest) + "</p>" : "") + "</div>"; }
    function notesBut(notes, said) { return notesList(notes.filter(function (x) { return said.indexOf(x) < 0; })); }
    function filterOf(s) { var f = {}; ["brand", "gender", "category", "style"].forEach(function (k) { if (s[k]) f[k] = s[k]; }); return f; }
    function sizeFilter(s, skip) {
      var f = filterOf(s);
      if (s.size && skip !== "size") f.size = s.size;
      if (s.colour && skip !== "colour") f.colour = s.colour;
      return f;
    }
    /* sizeRows(d, s, by, filter, p) -> { rows, total }: units by size, colour, style or item for the picked period. */
    function sizeRows(d, s, by, filter, p) {
      var sold = function (x) { return x.units !== 0; };
      if (!p.season) { var r = BT.salesByAttribute(d.btModel, d.btIndex, { by: by, channels: s.channels, from: p.a, to: p.b, filter: filter }); return { rows: r.rows.filter(sold), total: r.totals.units, notes: r.notes }; }
      var h = BT.seasonHistory(null, d.ac1, d.btIndex, { by: by, filter: filter }).seasons.filter(function (x) { return x.season === p.season && x.source === "AC1"; })[0];
      return { rows: h ? h.rows.filter(sold) : [], total: h ? h.total : 0, notes: [] };
    }
    function topOf(rows, n) { var keep = rows.slice().sort(byUnits).slice(0, n).map(function (r) { return r.key; }); return rows.filter(function (r) { return keep.indexOf(r.key) >= 0; }); }
    /* sizesHtml(d, s) -> the Sizes and colours view. */
    function sizesHtml(d, s0) {
      var p = period(sizePeriods(d), s0.period), S = sizeRows(d, s0, "size", sizeFilter(s0, "size"), p), C = sizeRows(d, s0, "colour", sizeFilter(s0, "colour"), p), all = sizeRows(d, s0, "item", sizeFilter(s0), p);
      var topS = S.rows.filter(function (r) { return attrReal(r.key); }).sort(byUnits)[0], topC = C.rows.filter(function (r) { return attrReal(r.key); }).sort(byUnits)[0];
      var who = s0.style ? s0.styleName || s0.style : s0.brand ? nice(s0.brand) : "All brands", what = who + (s0.category ? ", " + nice(s0.category).toLowerCase() : "") + (s0.gender ? ", " + genderWord(s0.gender).toLowerCase() : "");
      var chanLine = p.season ? "the shops only (the old AutoCount holds no online or wholesale sales)" : chanWords(s0);
      var head = s0.size && s0.colour ? what + ": " + nf(all.total) + " units in " + attrWord("size", s0.size) + ", " + attrWord("colour", s0.colour).toLowerCase() + "."
        : s0.size && topC ? what + " in size " + s0.size + ": " + attrWord("colour", topC.key).toLowerCase() + " sold most."
        : s0.colour && topS ? what + " in " + attrWord("colour", s0.colour).toLowerCase() + ": size " + topS.key + " sold most."
        : topS && topC ? what + ": size " + topS.key + " and " + attrWord("colour", topC.key).toLowerCase() + " sold most."
        : what + ": " + nf(all.total) + " units sold.";
      if (!all.rows.length) head = what + ": nothing sold in this period.";
      var line = nf(all.total) + (p.season ? " units sold, " : " units without free gifts, ") + p.note + ", " + chanLine + ".";
      var sAll = S.rows.filter(function (r) { return attrReal(r.key); }), cAll = C.rows.filter(function (r) { return attrReal(r.key); });
      var sR = topOf(sAll, s0.showAll.szS ? sAll.length : 10), cR = cAll.slice().sort(byUnits).slice(0, s0.showAll.szC ? cAll.length : 10);
      var mS = Math.max.apply(null, sR.map(function (r) { return r.units; }).concat([1])), mC = Math.max.apply(null, cR.map(function (r) { return r.units; }).concat([1]));
      var run = sR.map(function (r) {
        var w = attrWord("size", r.key);
        return '<button type="button" class="sz-c" data-size="' + esc(r.key) + '" aria-pressed="' + same(s0.size, r.key) + '"' + (attrReal(r.key) ? "" : " disabled") + ' aria-label="Size ' + esc(w) + ", " + nf(r.units) + " units, " + pc1(r.units, S.total) + '"><span class="plot"><em>' + nf(r.units) + '</em><i style="--h:' + (Math.max(0, r.units) / mS).toFixed(4) + '"></i></span><b>' + esc(w) + "</b><small>" + pc1(r.units, S.total) + "</small></button>";
      }).join("");
      var cols = cR.map(function (r) {
        var w = attrWord("colour", r.key);
        return '<button type="button" class="cl" data-colour="' + esc(r.key) + '" aria-pressed="' + same(s0.colour, r.key) + '"' + (attrReal(r.key) ? "" : " disabled") + ' aria-label="' + esc(w) + ", " + nf(r.units) + " units, " + pc1(r.units, C.total) + '"><b title="' + esc(w) + '">' + esc(w) + '</b><span class="bar"><i style="width:' + (Math.max(0, r.units) / mC * 100).toFixed(1) + '%"></i></span><em>' + nf(r.units) + "</em><small>" + pc1(r.units, C.total) + "</small></button>";
      }).join("");
      function rest(all1, rows, shown, id, what1) {
        var n = rows.length - shown.length, none = all1.filter(function (r) { return !attrReal(r.key); });
        return (none.length ? '<p class="small muted">Not in the bars: ' + none.map(function (r) { return esc(attrWord(id === "szS" ? "size" : "colour", r.key).toLowerCase()) + " " + nf(r.units); }).join(", ") + ".</p>" : "") + (n > 0 || s0.showAll[id] ? '<p class="small">' + (n > 0 ? n + " more " + (n === 1 ? what1.slice(0, -1) : what1) + ", " + nf(sumUnits(rows) - sumUnits(shown)) + " units. " : "") + allBtn(id, rows.length, what1) + "</p>" : "");
      }
      return '<div class="calm-head"><h2 class="calm-headline sum-lead">' + esc(head) + '</h2><p class="calm-line">' + esc(line) + "</p></div>" + (p.season ? "" : standInHtml(d)) +
        (S.rows.length || C.rows.length ? '<div class="sz-two"><div' + (s0.size ? ' class="picked"' : "") + "><h3 class=\"xb-title\">Sizes" + (s0.colour ? " in " + esc(attrWord("colour", s0.colour).toLowerCase()) : "") + '</h3><p class="small muted">Smallest to largest. Press a size to see its colours.</p><div class="sz-run">' + run + "</div>" + rest(S.rows, sAll, sR, "szS", "sizes") + "</div>" +
          "<div" + (s0.colour ? ' class="picked"' : "") + "><h3 class=\"xb-title\">Colours" + (s0.size ? " in size " + esc(s0.size) : "") + '</h3><p class="small muted">Most sold first. Press a colour to see its sizes.</p><div class="cls">' + cols + "</div>" + rest(C.rows, cAll, cR, "szC", "colours") + "</div></div>" : '<p class="empty">Pick another period, or clear a filter.</p>') +
        howBox((p.season ? "Units = pieces as sold in the old AutoCount (AC1), for the shops only." : "Units without free gifts = pieces sold, less what came back, without the free ones. Top sellers counts the free ones too, so its units can be higher. " + all.notes.slice(1).filter(function (x) { return x !== d.btModel.standIn; }).join(" ")) + " Sales before and after the go-live of the new AutoCount are never added together. Sizes and colours are as filled in on the item in AutoCount, so one colour spelt two ways shows as two colours.") +
        gridHtml(all, s0) + (s0.style ? "" : stylesHtml(all, s0, p)) + seasonsHtml(d, s0) + splitHtml(d, s0);
    }
    // Size by colour from the item rows of the same rule; its total must be the total above, or no table shows.
    function gridHtml(all, s0) {
      var su = {}, cu1 = {}, cell = {}, lab = {}, t = 0;
      all.rows.forEach(function (r) { var s = r.label.size, c = r.label.colour; su[s] = (su[s] || 0) + r.units; cu1[c] = (cu1[c] || 0) + r.units; cell[c + "\u0001" + s] = (cell[c + "\u0001" + s] || 0) + r.units; lab[s] = r.label.sizeOrder; t += r.units; });
      if (t !== all.total) throw fail("size_colour_total");
      var sizes = Object.keys(su).filter(function (k) { return su[k] !== 0; }), cols = Object.keys(cu1).filter(function (k) { return cu1[k] !== 0; }).sort(function (a, b) { return cu1[b] - cu1[a]; });
      if (sizes.length < 1 || cols.length < 1 || (sizes.length < 2 && cols.length < 2)) return "";
      var top10 = sizes.slice().sort(function (a, b) { return su[b] - su[a]; }).slice(0, 10), restS = sizes.length - top10.length;
      top10.sort(bySize(lab));
      var shown = s0.showAll.szGrid ? cols : cols.slice(0, 10), restC = cols.length - shown.length, max = 1;
      shown.forEach(function (c) { top10.forEach(function (s) { max = Math.max(max, cell[c + "\u0001" + s] || 0); }); });
      function td(v, heat) { return '<td class="n' + (v ? heat ? " h" : "" : " z") + '"' + (v > 0 && heat ? ' style="--a:' + (6 + 30 * v / max).toFixed(0) + '"' : "") + ">" + nf(v) + "</td>"; }
      function line(name, get, tot, cls1) {
        var got = 0, h = top10.map(function (s) { var v = get(s); got += v; return td(v, !cls1); }).join("");
        return "<tr" + (cls1 ? ' class="' + cls1 + '"' : "") + "><td>" + esc(name) + "</td>" + h + (restS ? td(tot - got) : "") + '<td class="n"><strong>' + nf(tot) + "</strong></td></tr>";
      }
      var body = shown.map(function (c) { return line(attrWord("colour", c), function (s) { return cell[c + "\u0001" + s] || 0; }, cu1[c]); }).join("");
      if (restC) {
        var rc = cols.slice(10), rt = rc.reduce(function (n, c) { return n + cu1[c]; }, 0);
        body += line(restC + (restC === 1 ? " other colour" : " other colours"), function (s) { return rc.reduce(function (n, c) { return n + (cell[c + "\u0001" + s] || 0); }, 0); }, rt, "rest");
      }
      return '<div class="split">' + tbar("Sizes and colours together", cols.length > 10 ? allBtn("szGrid", cols.length, "colours") : "") + '<div class="scroll"><table id="szGrid" class="pin1" data-tkey="szGrid"><thead><tr><th data-nosort>Colour</th>' + top10.map(function (s) { return '<th class="n" data-nosort>' + esc(attrWord("size", s)) + "</th>"; }).join("") + (restS ? '<th class="n" data-nosort>' + restS + (restS === 1 ? " other size</th>" : " other sizes</th>") : "") + '<th class="n" data-nosort>Total</th></tr></thead><tbody>' + body +
        line("Total", function (s) { return su[s]; }, all.total, "total") + "</tbody></table></div></div>";
    }
    function stylesHtml(all, s0, p) {
      var by = {};
      all.rows.forEach(function (r) {
        var l = r.label, k = l.style ? (l.brand + "|" + l.style).toUpperCase() : "";
        if (!k) return;
        var s = by[k] = by[k] || { l: l, units: 0, s: {}, c: {} };
        s.units += r.units; s.s[l.size] = (s.s[l.size] || 0) + r.units; s.c[l.colour] = (s.c[l.colour] || 0) + r.units;
      });
      var list = Object.keys(by).map(function (k) { return by[k]; }).filter(function (s) { return s.units > 0; }).sort(byUnits), rows = list.slice(0, s0.showAll.szStyles ? 100 : 10);
      if (!rows.length) return "";
      function best(o, kind, u) { var k = Object.keys(o).filter(attrReal).sort(function (a, b) { return o[b] - o[a]; })[0]; return k ? esc(attrWord(kind, k)) + ' <span class="muted small">' + pc1(o[k], u) + "</span>" : '<span class="muted">' + (kind === "size" ? "No size" : "No colour") + "</span>"; }
      return '<div class="split">' + tbar("Styles that sold", list.length > 10 ? allBtn("szStyles", Math.min(100, list.length), "styles") : "") + '<div class="scroll"><table id="szStyles" class="pin1"><thead><tr><th>Style</th><th class="n">' + (p.season ? "Units, old AutoCount" : "Units without free gifts") + '</th><th class="n">Share</th><th>Best size</th><th>Best colour</th></tr></thead><tbody>' + rows.map(function (s) {
        return '<tr><td data-raw><button type="button" class="nmb" data-pickstyle="' + esc(s.l.style) + '" data-brand="' + esc(s.l.brand) + '">' + esc(s.l.styleName ? nice(s.l.styleName) : s.l.style) + '</button><span class="under" data-xsub="Style code">' + esc((s0.brand ? "" : nice(s.l.brand) + " \u00b7 ") + s.l.style) + '</span></td><td class="n">' + nf(s.units) + '</td><td class="n">' + pc1(s.units, all.total) + "</td><td>" + best(s.s, "size", s.units) + "</td><td>" + best(s.c, "colour", s.units) + "</td></tr>";
      }).join("") + "</tbody></table></div></div>";
    }
    function seasonsHtml(d, s0) {
      var by = s0.hist, h = BT.seasonHistory(d.btModel, d.ac1, d.btIndex, { by: by, channels: s0.channels, filter: sizeFilter(s0, by) });
      var ss = h.seasons.filter(function (s) { return s.months.length; }).reverse(), best = {}, lab = {};
      ss.forEach(function (s) { s.rows.forEach(function (r) { best[r.key] = Math.max(best[r.key] || 0, r.units); lab[r.key] = r.label.sizeOrder; }); });
      var keys = Object.keys(best).filter(function (k) { return best[k] > 0; }).sort(function (a, b) { return best[b] - best[a]; }), more = keys.length - 8;
      keys = keys.slice(0, more === 1 ? 9 : 8); if (more === 1) more = 0;
      if (by === "size") keys.sort(bySize(lab));
      var n = keys.length + (more > 0 ? 3 : 2);
      function line(s) {
        var u = {}, got = 0, gap = s.months.filter(function (m) { return m.gap; }).map(function (m) { return HM.monthLabel(m.month); }), part = s.months.filter(function (m) { return m.partial; }).map(function (m) { return HM.monthLabel(m.month); });
        s.rows.forEach(function (r) { u[r.key] = r.units; });
        var note = s.source === "AC2" && !s.complete ? "so far, to " + dayWords(TS.dayIso(d.btModel.dataTo)) : gap.length ? gap.join(", ") + " missing" + (part.length ? ", " + part.join(", ") + " in part" : "") : part.length ? part.join(", ") + " in part" : s.complete ? "" : "not complete";
        var c = keys.map(function (k) { var v = u[k] || 0; got += v; return '<td class="n' + (v ? "" : " z") + '">' + nf(v) + "</td>"; }).join("");
        return "<tr><td>" + esc(s.season) + (note ? '<span class="under w" data-xsub="Note">' + esc(note) + "</span>" : "") + "</td>" + c + (more > 0 ? '<td class="n' + (s.total - got ? "" : " z") + '">' + nf(s.total - got) + "</td>" : "") + '<td class="n"><strong>' + nf(s.total) + "</strong></td></tr>";
      }
      function book(src, words) { var l = ss.filter(function (s) { return s.source === src; }); return l.length ? '<tr class="book"><td colspan="' + n + '">' + words + "</td></tr>" + l.map(line).join("") : ""; }
      var old = ss.filter(function (s) { return s.source === "AC1"; }), first = old.length ? old[old.length - 1].months[0].month : "";
      return '<div class="split">' + tbar("Season by season", segHtml("data-hist", [["size", "Sizes"], ["colour", "Colours"]], by, "Columns")) + '<div class="scroll"><table id="szSeasons" class="pin1"><thead><tr><th data-nosort>Season</th>' + keys.map(function (k) { return '<th class="n" data-nosort>' + esc(attrWord(by, k)) + "</th>"; }).join("") + (more > 0 ? '<th class="n" data-nosort>' + more + " others</th>" : "") + '<th class="n" data-nosort>Total</th></tr></thead><tbody>' +
        book("AC2", "Since go-live <span>from " + dayWords(TS.dayIso(d.btModel.dataFrom)) + ", " + esc(s0.channelLabel) + "</span>") + book("AC1", "Old AutoCount <span>before that, the shops only. The history starts in " + esc(first ? HM.monthLabel(first) : "") + ".</span>") + "</tbody></table></div>" +
        howBox("Sales before and after go-live are shown apart and never added together. Free gifts are left out only since go-live. A month that is missing has no figure; it is not 0.") + notesBut(h.notes.slice(2), [d.btModel.whose, d.btModel.standIn]) + "</div>";
    }
    function splitHtml(d, s0) {
      var sp = BT.sizeSplit(d.btModel, d.ac1, d.btIndex, d.stockState, { by: "size", channels: s0.channels, filter: filterOf(s0) });
      if (!sp.rows.length) return "";
      return '<details class="more"><summary>Suggested size split for a new order</summary><div class="more-body stack"><div class="scroll"><table id="bSplit"><thead><tr><th>Size</th><th class="n">Suggestion: share</th></tr></thead><tbody>' + sp.rows.map(function (r) { return "<tr><td>" + esc(attrWord("size", r.label.size || r.key)) + '</td><td class="n">' + r.pct.toFixed(1) + "%</td></tr>"; }).join("") +
        '<tr class="total"><td>Total</td><td class="n">' + sp.rows.reduce(function (n, r) { return n + r.pct; }, 0).toFixed(1) + "%</td></tr></tbody></table></div>" + howBox(sp.method) + notesList(sp.notes) + "</div></details>";
    }
    function chanWords(s) { var w = s.channelLabel; return /^(Esales|Shopify|MG|JBM)/.test(w) ? w : w.toLowerCase(); }

    // ---- Clear speed: the columns a buyer reads first, the rest under More columns.
    function speedPicked(d, s) { var p = period(speedPeriods(d), s.period); return speedDates(d, p.a, p.b); }
    function speedResult(d, s) {
      var days = speedPicked(d, s);
      if (!days.held) throw fail("period");
      var r = BT.salesClearSpeed(d.btModel, d.btIndex, d.stockState, d.purchasing, { level: s.level, sort: s.sort, channels: s.channels, filter: filterOf(s), from: days.from, to: days.to, keep: s.show === "soldOut" ? HM.soldOut : null });
      return Object.assign(r, { rows: byColumn(r.rows, s.col, s.dir) });
    }
    // Under a sell-through: goods that came back and that AutoCount's stock does not have.
    function notBackHtml(n) { return n > 0 ? '<span class="under w" data-xsub="Came back, not in AutoCount&#39;s stock">' + units(n) + " came back, not in AutoCount&#39;s stock</span>" : ""; }
    /* speedHtml(d, s) -> the Clear speed view. */
    function speedHtml(d, s) {
      var days = speedPicked(d, s), head = ui.head("Clear speed" + (days.held ? ", " + daysWords(days.from, days.to) : ""), (s.show === "soldOut" ? "Only products that sold " + HM.DEFAULTS.soldOutMin + " or more, ran out fast and are still out, with a sound stock record. " : "What sells fastest while it is in stock. ") + (s.col ? "" : SORTS.filter(function (o) { return o[0] === s.sort; })[0][2]));
      if (days.note) head += '<p class="facts" data-dates data-keep>' + esc(days.note) + "</p>";
      head += standInHtml(d);
      if (!days.held) return head + '<p class="empty">Pick dates with sales and stock data.</p>';
      var r = speedResult(d, s), shown = r.rows.slice(0, MAX_ROWS), lv = LEVELS.filter(function (l) { return l[0] === s.level; })[0][1], t = r.totals;
      var th = function (key, text, c) {
        var on = s.col === key;
        return '<th class="sort' + (c ? " " + c : "") + '" data-key="' + key + '" tabindex="0" aria-sort="' + (on ? (s.dir < 0 ? "descending" : "ascending") : "none") + '">' + text + (on ? (s.dir < 0 ? " \u2193" : " \u2191") : "") + "</th>";
      };
      var body = shown.map(function (x) {
        var look = (x.lostDemand ? '<span class="pill warn">Missed sales</span> ' : "") + (x.soldOutOn && x.qtyNow <= 0 ? '<span class="small">Sold out ' + esc(dayWords(x.soldOutOn)) + "</span>" : x.qtyNow < 0 ? '<span class="small">Below zero in AutoCount</span>' : "");
        return '<tr><td class="n muted">' + (x.rank || "") + '</td><td data-raw>' + ((s.level === "style" || s.level === "product") && x.label && x.label.styleName ? '<span class="nm">' + esc(nice(x.label.styleName)) + '</span><span class="under" data-xsub="' + (s.level === "product" ? "Brand and sizes" : "Brand and code") + '">' + esc([s.brand ? "" : nice(x.label.brand), s.level === "product" ? nf(x.items) + (x.items === 1 ? " size or colour" : " sizes and colours") : x.label.style].filter(Boolean).join(" \u00b7 ")) + "</span>" : '<span class="nm">' + esc(ui.rowName(x)) + "</span>") + "</td>" +
          '<td class="n' + cls(x.units) + '">' + units(x.units) + '</td><td class="n"><strong>' + (x.speed == null ? "n/a" : x.speed.toFixed(1)) + '</strong></td><td class="n' + cls(x.qtyNow) + '">' + units(x.qtyNow) + '</td><td class="n">' + (x.onOrder == null ? "n/a" : units(x.onOrder)) + "</td><td>" + look + "</td>" +
          '<td class="n x">' + units(x.inStockDays) + '</td><td class="n x">' + units(x.outDays) + '</td><td class="x">' + esc(x.soldOutOn || "") + '</td><td class="x small">' + (x.lostDemand ? esc(x.signal) : "") + '</td><td class="n x">' + (x.sellThrough.pct == null ? "n/a" : pct(x.sellThrough.pct, 0)) + notBackHtml(x.sellThrough.notBack) + '</td><td class="x small">' + esc(ui.flagWords(x.flags).join(", ")) + "</td></tr>";
      }).join("");
      var how = "Speed = units without free gifts, sold " + r.period.from + " to " + r.period.to + " (" + r.period.days + " days, " + s.channelLabel + ") / days in stock in the same days, in the pools " + r.pools.join(", ") +
        ". " + r.counts.ranked + " of " + r.counts.rows + " rows ranked, " + r.counts.lostDemand + " with lost demand, " + r.counts.fewDays + " with too few days in stock. Totals: " + units(t.units) + " units, stock now " + units(t.qtyNow) + (r.places.length ? " at " + r.places.join(", ") + " (each place counted once)" : "") + (t.onOrder == null ? "" : ", on order " + units(t.onOrder)) + ".";
      return head +
        '<div class="picks">' + segHtml("data-blevel", LEVELS, s.level, "One row per") + segHtml("data-bsort", SORTS, s.col ? "" : s.sort, "Order") + "</div>" + tbar("", moreBtn("bSpeed")) +
        (r.rows.length ? '<div class="scroll cx' + moreCls("bSpeed") + '"><table id="bSpeed" class="pin2"><thead><tr><th class="n" data-nosort>#</th>' + th("name", esc(lv), "") + th("units", "Units without free gifts", "n") + th("speed", "Sold per day", "n") + th("qtyNow", "Stock now", "n") + th("onOrder", "On order", "n") + '<th data-nosort>Look at</th>' + th("inStockDays", "Days in stock", "n x") + th("outDays", "Days without stock", "n x") + th("soldOutOn", "Sold out on", "x") + th("lostUnits", "Sales missed", "x") + th("sellThrough", "Sell-through", "n x") + '<th class="x" data-nosort>Checks</th></tr></thead><tbody>' +
          body + '<tr class="total"><td></td><td>Total (' + r.rows.length + (r.rows.length === 1 ? " row" : " rows") + ")</td><td class=\"n" + cls(t.units) + "\">" + units(t.units) + '</td><td></td><td class="n' + cls(t.qtyNow) + '">' + units(t.qtyNow) + '</td><td class="n">' + (t.onOrder == null ? "n/a" : units(t.onOrder)) + '</td><td></td><td class="x"></td><td class="x"></td><td class="x"></td><td class="x"></td><td class="n x">' + (t.base > 0 ? pct(t.sold / t.base, 0) : "n/a") + notBackHtml(t.notBack) + '</td><td class="x"></td></tr></tbody></table></div>' +
          (r.rows.length > MAX_ROWS ? '<p class="note" data-keep>The first ' + MAX_ROWS + " of " + nf(r.rows.length) + " rows are listed. The order and the totals cover all of them. Use the filters to see the rest.</p>" : "")
          : (s.show === "soldOut" ? '<p class="empty">No product is sold out by this rule.</p>' : s.sort === "missed" ? '<p class="empty">Nothing sold out fast and is still out.</p>' : '<p class="empty">No sales or stock for these items in the period.</p>')) +
        howBox([how, "Stock now and On order are of the last night in the file, whichever dates you pick.", ui.adjustText()]) + notesBut(r.notes.concat(d.purchasing ? [] : [d.purchasingNote]), [d.btModel.standIn]);
    }
    /* askView(d, s, view, order, level) -> what Ask Claude reads of one Buying view ("seasons", "speed", "stock" or
     * "forecast"): the page's own figures for the picks, cut to what one reading holds. order = { target, growthPct }. */
    function askView(d, s, view, order, level) {
      var o = { by: "size", channels: s.channels, filter: filterOf(s) };
      if (view === "seasons") return askSeasons(BT.seasonHistory(d.btModel, d.ac1, d.btIndex, o), BT.sizeSplit(d.btModel, d.ac1, d.btIndex, d.stockState, o), level);
      if (view === "stock") return { stock_and_pos: askStock(BT.stockBySize(d.btModel, d.btIndex, d.stockState, d.purchasing, o), level) };
      if (view === "forecast") return { order_suggestion: askOrder(BT.orderSuggestion(d.btModel, d.ac1, d.btIndex, d.stockState, d.purchasing, Object.assign({}, o, order)), level) };
      var days = speedPicked(d, s), out = days.note ? { dates_note: days.note } : {};
      if (days.held) out.clear_speed = askSpeed(speedResult(d, s), level);
      return out;
    }
    return { sizeRows: sizeRows, sizeFilter: sizeFilter, askView: askView, filterOf: filterOf, sizesHtml: sizesHtml, speedResult: speedResult, speedHtml: speedHtml };
  }
  return { LEVELS: LEVELS, SORTS: SORTS, make: make, models: models, sizePeriods: sizePeriods, speedPeriods: speedPeriods, speedDays: speedDays, speedDates: speedDates, period: period, isLong: isLong, firstBars: firstBars, orderStyles: orderStyles, orderWords: orderWords, rowCls: rowCls, askOrder: askOrder,
    attrWord: attrWord, attrReal: attrReal, genderWord: genderWord, nice: nice, dayWords: dayWords };
});
