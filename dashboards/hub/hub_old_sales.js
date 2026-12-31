/* XB Performance Hub: Summary, Before August 2026: the sales of the old AutoCount (#292 row 265).
 *
 * html(book, opts, ui) -> the view. book: HM.parseAc1Money(...), null while there is none. opts: { year ("" for all), note (why there is
 *   no book) }. ui: { HM, XC, esc, money(cents), arrow(change), how(notes), allBtn, shortCls, isAll }.
 * It has the sales and units of every month as a chart, with the exact table behind the Chart / Table switch, then those of each
 *   year and the sales of each brand. One line says why no shop and no margin is here. This is the only place that shows these
 *   figures (INT-AUT292-072): no other view, chart, table or file of the Hub may take them in.
 * Tests: tests/test_hub_old_sales.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubOldSales = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var KEY = "old-sales", TITLE = "Before August 2026", BRANDS = "old-brands", FEW = 10, NO_REPORT = "The old AutoCount has no report for this month.", NOT_ZERO = "This is not zero.";
  var PARTLY = "only partly in the old reports", NA = '<span class="muted">n/a</span>';

  function html(book, opts, ui) {
    var HM = ui.HM, XC = ui.XC, esc = ui.esc, money = ui.money;
    if (!book) return '<section class="panel"><h2>' + TITLE + '</h2><p class="note" data-keep>' + esc(opts.note) + "</p></section>";
    var h = HM.ac1History(book, opts.year), chart = XC.view(KEY) === "chart", span = h.year || HM.monthLabel(book.firstMonth) + " to " + HM.monthLabel(book.lastMonth);
    function th(t, cls) { return '<th class="n' + (cls || "") + '">' + t + "</th>"; }
    function td(t) { return '<td class="n">' + t + "</td>"; }
    function cash(c) { return esc(HM.formatCents(c)); }          // a cell: the heading says S$
    function units(n) { return Math.round(n) === n ? n.toLocaleString("en-SG") : esc(HM.formatUnits(n)); }
    function pill(word, cls) { return ' <span class="pill' + (cls || "") + '">' + word + "</span>"; }
    function file(title) { return ' data-own-period data-ttitle="' + esc(title + ", " + span) + '" data-xtitle="' + esc(title + ", " + span) + '" data-xline="' + esc([h.label + ", S$ without GST.", h.why].concat(h.notes).join("\n")) + '"'; }
    var pick = '<label class="ctl" for="hYear">Year<select id="hYear"><option value="">All years</option>' + book.years.slice().reverse().map(function (y) { return '<option value="' + esc(y.year) + '"' + (y.year === h.year ? " selected" : "") + ">" + esc(y.year) + "</option>"; }).join("") + "</select></label>";

    var bars = XC.columns({ id: KEY, label: "Sales by month, " + span, axis: XC.money, items: h.months.map(function (m) {
      var item = { key: m.key, name: m.label.slice(0, 3), under: m.key.slice(0, 4), part: m.partial };
      return m.gap ? Object.assign(item, { none: "No figure", tip: ["No figure", m.label, NO_REPORT, NOT_ZERO] })
        : Object.assign(item, { figure: XC.money(m.sales), segs: [{ v: m.sales, c: "old" }], tip: [money(m.sales), m.label + (m.partial ? ", " + PARTLY : ""), units(m.units) + (m.units === 1 ? " unit" : " units")].concat(m.yearBefore === null ? [] : money(m.yearBefore) + " in the same month a year before") });
    }) });
    var keys = (h.months.some(function (m) { return m.partial; }) ? [{ look: "part", c: "old", text: "Only partly in the old reports" }] : []).concat(h.months.some(function (m) { return m.gap; }) ? [{ look: "none", text: "No figure" }] : []);
    var months = '<div class="scroll' + XC.away(KEY) + '"><table data-tkey="' + KEY + '"' + file("Sales by month") + '><thead><tr><th scope="col">Month</th>' + th("Sales") + th("Units") + th("Same month a year before") + th("Change") + "</tr></thead><tbody>" +
      h.months.slice().reverse().map(function (m) {
        return '<tr data-month="' + m.key + '"' + (m.gap ? ' class="gap"' : "") + '><td data-v="' + m.key + '">' + esc(m.label) + (m.gap ? pill("Gap") : m.partial ? pill("Partial", " warn") : "") + "</td>" +
          (m.gap ? td('<span class="muted">No figure</span>') + td(NA) + td(NA) + td(NA) : td(cash(m.sales)) + td(units(m.units)) + td(m.yearBefore === null ? NA : cash(m.yearBefore)) + td(m.change === null ? NA : ui.arrow(m.change))) + "</tr>";
      }).join("") + '<tr class="total"><td>' + esc(h.total.label) + "</td>" + td(cash(h.total.sales)) + td(units(h.total.units)) + "<td></td><td></td></tr></tbody></table></div>";

    var years = '<div class="scroll"><table data-tkey="old-years"' + file("Sales by year") + '><thead><tr><th scope="col">Year</th>' + th("Sales") + th("Units") + "</tr></thead><tbody>" + h.years.slice().reverse().map(function (y) {
      return "<tr><td>" + esc(y.label) + (y.gaps.length || y.partial.length ? pill("Partial", " warn") : "") + "</td>" + td(cash(y.sales)) + td(units(y.units)) + "</tr>";
    }).join("") + '<tr class="total"><td>' + esc(h.total.label) + "</td>" + td(cash(h.total.sales)) + td(units(h.total.units)) + "</tr></tbody></table></div>";
    var brands = '<div class="scroll' + ui.shortCls(BRANDS) + '"><table data-tkey="' + BRANDS + '"' + file("Sales by brand") + '><thead><tr><th scope="col">Brand</th>' + th("Sales") + th("Share") + "</tr></thead><tbody>" + h.brands.map(function (b, i) {
      return "<tr" + (i < FEW ? "" : ' class="older"') + "><td>" + esc(b.label) + "</td>" + td(cash(b.sales)) + td(b.share === null ? "n/a" : HM.formatPct(b.share)) + "</tr>";
    }).join("") + '<tr class="total"><td>' + esc(h.total.label) + "</td>" + td(cash(h.total.sales)) + td(h.total.sales > 0 ? "100.00%" : "n/a") + "</tr></tbody></table></div>";
    var also = h.brands.filter(function (b) { return b.also.length; }).map(function (b) { return b.label + " is also spelt " + b.also.join(", "); });

    return '<section class="panel"><div class="panel-head"><div><h2>' + TITLE + '</h2><span class="small muted">' + esc(h.label + ", S$ without GST") + "</span></div>" + pick + "</div>" +
      '<p class="note" data-keep>' + esc(h.why) + "</p>" +
      '<div class="sc"><div class="tbar xb-title"><h3>Sales by month, ' + esc(span) + '</h3><div class="tbar-r">' + XC.viewSwitch(KEY) + "</div></div>" + months + (chart ? '<div class="sc-charts">' + bars + (keys.length ? XC.legend(keys) : "") + "</div>" : "") +
      ui.how(["Sales are the Subtotal of the old AutoCount's reports, to the cent; units are the pieces sold, returns as minus. Change is against the same month a year before, when both months are whole."].concat(h.notes)) + "</div></section>" +
      '<div class="xb-stack"><section class="panel"><h3>By year</h3>' + years + '</section><section class="panel"><div class="tbar"><h3>By brand</h3><div class="tbar-r">' + (h.brands.length > FEW ? ui.allBtn(BRANDS, h.brands.length, "brands") : "") + "</div></div>" + brands +
      ui.how(["Share is the brand's part of the sales of the years picked."].concat(also.length ? "In the old AutoCount " + also.join("; ") + "." : [])) + "</section></div>";
  }
  return { KEY: KEY, html: html };
});
