/* XB Performance Hub: the one sum of the Marketplace report (#292 row 254): profit before fees, less platform fees, less marketing, is
 * the profit after fees and marketing.
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js. Pairs with hub_report_out.js (email, PDF, Excel)
 * and hub_report_view.js (screen): all four show what stands here. Pure: no DOM, no network, no clock.
 *
 * of(view) -> the sum of one month from the report's display strings (HM.reportTables() or a kept version), or null when the two tables
 *   it needs are not there. A line is { cells: [a string for each platform, then the whole month], pct: [its share of sales, the same way] }:
 *   { month, names, sales, cost, before, fees, after, spend, end, marketing (its table), done (the end figure is there), main: what stands on top }
 *   A cost is a plain figure here and money back a minus, because the sum takes costs off. A figure that is not there stays its word
 *   ("not in yet"), and so does every figure that needs it: never 0.
 * hundred(sum) -> where S$100 of sales goes: [{ key: cost | fees | spend | left, name, v, text }], v null when there are no sales or no figure.
 *   text = v with one decimal, so rounded that the parts shown add up to 100.0.
 * state(sum) -> how far the marketing costs are, for the top of every output: { final: true, false or null, name: "Final", "Not final yet" or "Not in yet", text }.
 * money(text) -> a figure with its S$, a loss as -S$5.00. line(sum) -> the same answer in one sentence, for other pages.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_metrics.js") : root.XBHubMetrics);
  if (node) module.exports = api;
  else root.XBReportSum = api;
})(typeof self !== "undefined" ? self : this, function (HM) {
  "use strict";
  var NOT_IN = "not in yet", END = "Profit after fees and marketing", AFTER = "Profit after fees, before marketing";

  function cents(s) { return /^-?[\d,]+\.\d\d$/.test(s) ? Math.round(parseFloat(s.replace(/,/g, "")) * 100) : null; }
  function turn(s) { var c = cents(s); return c === null ? s : HM.formatCents(-c || 0); }
  function table(view, key) { return view.tables.filter(function (t) { return t.key === key; })[0] || null; }
  function cellsOf(t, id) { var r = t && t.rows.filter(function (x) { return x.id === id; })[0]; return r ? r.cells : null; }
  // Made here only for the two lines the report has no row of: the cost of the goods, and the share of marketing.
  function each(a, b, fn, none) { return a.map(function (v, i) { var x = cents(v), y = cents(b[i]); return x === null || y === null ? none(v, i) : fn(x, y); }); }
  function share(cells, sales) { return each(cells, sales, function (x, y) { return y ? HM.formatPct(x / y) : "n/a"; }, function (v) { return v; }); }

  function of(view) {
    var s = table(view, "summary"), fees = cellsOf(table(view, "expenses"), "total"), mk = table(view, "marketing"), row = function (id) { return cellsOf(s, id); };
    if (!s || !fees || ["sales", "profit_before_fees", "margin_before_fees", "expenses_pct", "profit_after_fees", "margin_after_fees"].some(function (id) { return !row(id); })) return null;
    var names = s.columns.slice(1), sales = row("sales"), none = names.map(function () { return NOT_IN; }), spent = cellsOf(mk, "spend"), end = cellsOf(mk, "profit_after_marketing");
    var o = { month: view.month, names: names, sales: sales, marketing: mk,
      cost: each(row("profit_before_fees"), sales, function (x, y) { return HM.formatCents(x - y); }, function () { return "n/a"; }),
      before: { cells: row("profit_before_fees"), pct: row("margin_before_fees") },
      fees: { cells: fees.map(turn), pct: row("expenses_pct") },
      after: { cells: row("profit_after_fees"), pct: row("margin_after_fees") },
      spend: { cells: spent ? spent.map(turn) : none, pct: none },
      end: { cells: end || none, pct: cellsOf(mk, "margin_after_marketing") || none } };
    if (spent) o.spend.pct = share(o.spend.cells, sales);
    o.done = cents(o.end.cells[names.length - 1]) !== null;
    o.main = o.done ? { name: END, line: o.end } : { name: AFTER, line: o.after };
    return o;
  }
  function money(s) { return s.charAt(0) === "-" ? "-S$" + s.slice(1) : "S$" + s; }
  function whole(cells) { return cells[cells.length - 1]; }
  function hundred(o) {
    var all = cents(whole(o.sales)), part = function (key, name, cells, sign) { var c = cents(whole(cells)); return { key: key, name: name, v: all > 0 && c !== null ? sign * c / all * 100 : null }; };
    var parts = [part("cost", "Cost of the goods", o.cost, -1), part("fees", "Platform fees", o.fees.cells, 1)]
      .concat(o.done ? [part("spend", "Marketing", o.spend.cells, 1)] : [], [part("left", o.done ? "Left" : "Left before marketing", o.main.line.cells, 1)]);
    if (parts.some(function (p) { return p.v === null; })) return parts;
    // Rounded down to a tenth, then the tenths that are left go to the parts that lost the most.
    var tenths = parts.map(function (p) { return Math.floor(+(p.v * 10).toFixed(6)); }), left = 1000 - tenths.reduce(function (n, t) { return n + t; }, 0);
    parts.map(function (p, i) { return { i: i, lost: p.v * 10 - tenths[i] }; }).sort(function (a, b) { return b.lost - a.lost || a.i - b.i; }).slice(0, left).forEach(function (x) { tenths[x.i]++; });
    return parts.map(function (p, i) { return Object.assign(p, { text: (tenths[i] / 10).toFixed(1) }); });
  }
  function line(o) {
    var why = /^The marketing costs (are still loading|could not be) [^.]*\./.exec(status(o).text);
    return HM.monthLabel(o.month) + ", Shopee and Lazada: " + money(whole(o.main.line.cells)) + " " + (o.done ? "profit after fees and marketing" : "profit after fees, before marketing") + ", " + whole(o.main.line.pct) + " of sales." +
      (o.done ? "" : " " + (why ? why[0] : "The marketing costs are not in yet."));
  }
  // The status words of the marketing costs without what the table says about its signs: { final: true, false or null, text }.
  function status(o) {
    var t = o.marketing, said = String(t && (t.rows.length ? t.note : t.text) || "").replace(/^S\$ without GST\. A minus is a cost\. ?/, "").replace(/ Every margin in this report is before them\.$/, "");
    return { final: /^Final,/.test(said) ? true : /^Not final yet\./.test(said) ? false : null, text: said.replace(/^Final, c/, "C").replace(/^Not final yet\. ?/, "") };
  }
  function state(o) {
    var s = status(o);
    return { final: s.final, name: s.final ? "Final" : s.final === null ? "Not in yet" : "Not final yet", text: "Marketing: " + (s.text || "not in yet.") + (o.done ? "" : " The end figure stays open until then.") };
  }
  return { NOT_IN: NOT_IN, END: END, AFTER: AFTER, of: of, hundred: hundred, line: line, status: status, state: state, turn: turn, cents: cents, money: money };
});
