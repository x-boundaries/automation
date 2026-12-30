/* XB Performance Hub: what Home names, and the pages its buttons open (#292 rows 133 and 177).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js. tests/test_hub_home.py and
 * tests/test_hub_picks.py run it with Node on made-up data. Pure: no DOM, no network, no clock. The alerts themselves and every
 * limit behind them are in hub_metrics.js (homeAlerts, DEFAULTS).
 *
 *   files(at)               -> the files HM.homeAlerts looks at, each with its key and the age at which it is late. at = { feed, itemDays,
 *                              orders, index, state, purchasing, consignment: the time in each file or its night's list, with or
 *                              without an offset (Singapore's then); null: it should be there and could not be read; undefined:
 *                              nobody waits for it, for example a file that is not switched on; weekly: hub_figures.weeklyFile() }
 *   consignmentAt(c)        -> that time for the consignment files. c = { list: XBHubConsignment.months(), read: { month key: { model } or
 *                              { code } }, asOf: the time of the night's list }, or empty while they load. A night that failed, a final
 *                              month without its file and a month file that could not be read all count as not read.
 *   channelRows(table, name, ui) -> "Where sales came from", one short row per channel, the most sales first, from HM.channelGroupTable
 *   topSellers(view, index, purchasing) -> the best sellers of a Top sellers view with their stock, as Home counts them
 *   topSellersHtml(list, sel, ui) -> the Top 20 way to look at Top sellers: those that need a look first
 *   FEES                    -> which fees "Margin after fees" has, for its card and for its explanation
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_metrics.js") : root.XBHubMetrics);
  if (node) module.exports = api;
  else root.XBHubHome = api;
})(typeof self !== "undefined" ? self : this, function (HM) {
  "use strict";
  var FEES = { card: "after Shopee and Lazada fees", how: "The fees in it are Shopee's and Lazada's only. Card fees, rent, staff and ads are not taken off." };
  var NIGHT = [["feed", "Sales and margin figures"], ["itemDays", "Sales by item and day"], ["orders", "Orders of Shopify, stores and wholesale"], ["shopify", "Check against Shopify"], ["index", "Item list and stock now", "hourly"],
    ["state", "Stock history"], ["purchasing", "Purchase orders"], ["consignment", "Consignment month"]];
  function files(at) {
    return NIGHT.filter(function (f) { return at[f[0]] !== undefined; }).map(function (f) {
      var t = at[f[0]];
      return { key: f[0], name: f[1], asOf: !t ? null : /([+-]\d\d:\d\d|Z)$/.test(t) ? t : t + "+08:00", staleAfterMinutes: HM.DEFAULTS.late[f[2] || "nightly"] };
    }).concat(at.weekly || []);
  }
  function consignmentAt(c) {
    var l = c && c.list;
    if (!l) return undefined;
    if (l.failed || l.missing.length || Object.keys(c.read).some(function (k) { return c.read[k].code; })) return null;
    return l.state === "not_ready" ? undefined : c.asOf;
  }

  // Where sales came from: a line for each channel with its bar, and the sum of them all. ui: { esc, arrow, parts(key, cents): what a channel's bar is made of, [{ v, c }] }
  function channelRows(table, name, ui) {
    var esc = ui.esc, rows = table.rows.filter(function (r) { return r.share !== null && r.totals.sales !== 0; }).sort(function (a, b) { return b.totals.sales - a.totals.sales; }), most = Math.max.apply(null, rows.map(function (r) { return r.totals.sales; }));
    if (!rows.length) return "";
    var cells = function (r) { return '<td class="n">' + esc(HM.wholeDollars(r.totals.sales)) + '</td><td class="n">' + esc(r.share === null ? "n/a" : HM.formatPct(r.share, 1)) + '</td><td class="n">' + (r.change === null ? "" : ui.arrow(r.change)) + "</td></tr>"; };
    var bar = function (r) { return '<span class="from-bar" aria-hidden="true">' + ui.parts(r.key, r.totals.sales).filter(function (p) { return p.v > 0; }).map(function (p) { return '<i class="xbc-bar" style="width:' + (p.v / most * 100).toFixed(2) + "%;--c:var(--xbc-" + p.c + ')"></i>'; }).join("") + "</span>"; };
    return '<div class="scroll"><table class="from" data-dressed data-noexport><thead><tr><th scope="col" data-nosort><h2 class="xb-head">Where sales came from</h2></th>' + ["Net sales", "Share", "Change"].map(function (t) { return '<th scope="col" class="n" data-nosort>' + t + "</th>"; }).join("") + "</tr></thead><tbody>" +
      rows.map(function (r) { return '<tr><th scope="row">' + esc(name(r.key)) + bar(r) + "</th>" + cells(r); }).join("") + '<tr class="total"><th scope="row">All channels</th>' + cells(table.total) + "</tbody></table></div>";
  }

  function topSellers(view, index, purchasing) {
    var units = {};
    view.groups.forEach(function (g) { g.products.forEach(function (p) { p.skus.forEach(function (s) { units[s.code] = (units[s.code] || 0) + s.units; }); }); });
    return HM.sellerStock(units, index, view.from, view.to, { onOrder: purchasing ? purchasing.openByItem : null });
  }
  var LOOK = { low: ["warn", "Low"], zero: ["crit", "Out of stock"], below_zero: ["crit", "Below zero in AutoCount"], not_in_item_list: ["warn", "Not in the item list"] };
  /* sel: { period, channels: words, seg: the buttons of the ways to look, guide }. ui: { esc, how(texts) } */
  function topSellersHtml(list, sel, ui) {
    var esc = ui.esc, n = HM.formatUnits, count = 0;
    var rows = list.rows.map(function (r, i) { return Object.assign({ place: i + 1 }, r); });
    var marked = rows.filter(function (r) { return LOOK[r.state]; }); count = marked.length;
    var body = marked.concat(rows.filter(function (r) { return !LOOK[r.state]; })).map(function (r) {
      var look = LOOK[r.state];
      return '<tr><td class="n muted">' + r.place + '</td><td data-raw><span class="nm">' + esc(r.name) + '</span><span class="under" data-xsub="Brand and code">' + esc([r.brand, r.item].filter(Boolean).join(" \u00b7 ")) + "</span>" + (look ? '<span class="pill ' + look[0] + '" data-xsub="Look at">' + look[1] + "</span>" : "") + '</td><td class="n">' + n(r.units) +
        '</td><td class="n' + (r.stockNow < 0 ? " neg" : "") + '">' + (r.stockNow === null ? "n/a" : n(r.stockNow)) + '</td><td class="n">' + (r.onOrder === null ? "n/a" : n(r.onOrder)) + '</td><td class="n">' + (r.stockNow === null ? "n/a" : r.coverWeeks.toFixed(1)) + "</td></tr>";
    }).join("");
    return "<div><h2>Top " + rows.length + ' sellers</h2><p class="note">' + esc(sel.period) + " \u00b7 " + esc(sel.channels) + "</p></div>" + '<div class="picks">' + sel.seg + "</div>" +
      (rows.length ? '<p class="facts">' + (count ? count + " of them need" + (count === 1 ? "s" : "") + " a look and " + (count === 1 ? "is" : "are") + " listed first." : "All of them have stock for " + list.lowCoverWeeks + " weeks or more.") + "</p>" +
        '<div class="scroll"><table id="topList" class="pin2"><thead><tr><th class="n">#</th><th>Item</th><th class="n">Units sold</th><th class="n">Stock now</th><th class="n">On order</th><th class="n">Weeks left</th></tr></thead><tbody>' + body + "</tbody></table></div>" +
        ui.how("the " + rows.length + " item codes that sold most units in the period. Weeks left = stock now / units sold a week in the period; low is under " + list.lowCoverWeeks + " weeks.")
        : '<p class="empty">No sales in this period for these channels.</p>');
  }
  return { FEES: FEES, files: files, consignmentAt: consignmentAt, channelRows: channelRows, topSellers: topSellers, topSellersHtml: topSellersHtml };
});
