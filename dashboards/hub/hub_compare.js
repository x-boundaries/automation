/* XB Performance Hub: the Hub's sales beside AutoCount's, platform by platform, for one month (Checks, #292 row 134).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py. Pure: no network, no DOM, no clock. Tests: tests/test_hub_compare.py.
 *
 * Every figure is one that a page has already: the Hub's own is the one of Home and the Marketplace report, AutoCount's comes from its
 * own files as they were read. Nothing is corrected here. Money in cents, without GST.
 *   view({ month, market, raw, model, books, shared, rows, checked }) -> { month, label, rows, total, filled }
 *     market / raw: the marketplace months as the Hub shows them and as AutoCount wrote them (hub_figures.js raw; the sales feed);
 *     model / books: the sales model with Shopify put right and as AutoCount has it; shared, rows: every order of Shopee and Lazada with
 *     where its figures come from, and its lines (hub_marketplace.js, hub_brands.js); checked: the check against Shopify is in use.
 *     row: { key, label, from, hub, books, diff, part, orders, cents }: from = where the Hub's figure comes from; orders and cents = the part of
 *     it that is AutoCount's. part: "some" = the orders the platform's own figures do not have yet, "all" = the whole figure, "none".
 *     orders is null where the number is not known (Shopify's); the total then has neither, and html() says so.
 *   html(view, ui) -> the table and its words. ui: { esc, money, cls, how(notes), title(text), more }. more: lines for the box.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = node ? factory(require("./hub_metrics.js"), require("./hub_marketplace.js"), require("./hub_shopify.js")) : factory(root.XBHubMetrics, root.XBHubMarketplace, root.XBHubShopify);
  if (node) module.exports = api;
  else root.XBHubCompare = api;
})(typeof self !== "undefined" ? self : this, function (HM, HN, HS) {
  "use strict";
  var MARKET = "marketplace", SHOPIFY = "Shopify's own orders", HEADS = ["On the Hub", "Difference", "In AutoCount", "AutoCount's part of the Hub's figure"];

  function month(feed, ym) { return feed.months.filter(function (m) { return m.month === ym; })[0] || null; }
  function cents(m, p) { var f = m && m.platforms[p]; return f ? Math.round(f.sales * 100) : 0; }
  function many(n) { return n.toLocaleString("en-SG") + (n === 1 ? " order" : " orders"); }

  // The whole figure is AutoCount's. orders: how many, or nothing where that is not known.
  function whole(r, orders) { r.cents = r.hub; r.orders = typeof orders === "number" ? orders : null; return r; }

  function view(o) {
    var now = month(o.market, o.month), old = month(o.raw, o.month), site = now && now.sitegiant || [], names = {};
    ((o.shared && o.shared.months) || []).forEach(function (m) { if (m.month === o.month) names[m.platform] = m.source; });
    var rows = o.raw.platforms.map(function (p) {
      var own = site.indexOf(p) >= 0, r = { key: p, label: p, from: own ? names[p] || HN.SITE : HN.BOOKS, hub: cents(now, p), books: cents(old, p), part: own ? "some" : "all", orders: 0, cents: 0 };
      if (!own) return whole(r, now && now.platforms[p] && now.platforms[p].orders);
      var seen = {};
      o.rows.list.forEach(function (x) {
        var order = x.channel === MARKET && x.part === p && HM.dayIso(x.day).slice(0, 7) === o.month ? o.shared.orders[x.order] : null;
        if (!order || order.source !== HN.BOOKS) return;
        r.cents += x.net;
        if (!seen[x.order]) { seen[x.order] = 1; r.orders++; }
      });
      o.rows.off.forEach(function (u) { if (u.month === o.month && u.part === p) r.cents += u.cents; });   // its vouchers on no item
      return r;
    });
    function shopify(model) { var p = HM.monthPeriod(model, o.month); return HM.totals(model, p.from, p.to, [HS.CHANNEL]).sales; }
    if (o.model.groups.some(function (g) { return g.key === HS.CHANNEL; })) {
      var shop = { key: HS.CHANNEL, label: "Shopify", from: o.checked ? SHOPIFY : HN.BOOKS, hub: shopify(o.model), books: shopify(o.books), part: o.checked ? "none" : "all", orders: 0, cents: 0 };
      rows.push(o.checked ? shop : whole(shop, null));
    }
    rows.forEach(function (r) { r.diff = r.hub - r.books; });
    var sum = function (k) { return rows.reduce(function (n, r) { return n + r[k]; }, 0); }, known = rows.every(function (r) { return r.orders !== null; });
    return { month: o.month, label: HM.monthLabel(o.month), rows: rows, total: { hub: sum("hub"), books: sum("books"), diff: sum("diff"), orders: known ? sum("orders") : null, cents: known ? sum("cents") : null } };
  }

  function html(v, ui) {
    var esc = ui.esc, td = function (t, c) { return '<td class="n' + (c || "") + '">' + t + "</td>"; };
    var count = function (r) { return r.orders === null ? "" : '<span class="under" data-xsub="Orders">' + many(r.orders) + "</span>"; }, grey = function (t) { return '<span class="muted">' + t + "</span>"; };
    var part = function (r) { return r.part === "none" ? grey("None") : (r.part === "all" ? grey("All of it") : ui.money(r.cents)) + count(r); };
    var unknown = v.rows.filter(function (r) { return r.orders === null; }).map(function (r) { return r.label; });
    var line = function (r) { return "<tr><td>" + esc(r.label) + '<span class="under" data-xsub="The Hub\'s figure comes from">' + esc("From " + r.from) + "</span></td>" + td(ui.money(r.hub)) + td(ui.money(r.diff), ui.cls(r.diff)) + td(ui.money(r.books)) + td(part(r)) + "</tr>"; };
    var t = v.total;
    return ui.title("Sales on the Hub against AutoCount, " + v.label) + '<div class="scroll"><table id="compare"><thead><tr><th>Platform</th>' + HEADS.map(function (h) { return '<th class="n">' + esc(h) + "</th>"; }).join("") + "</tr></thead><tbody>" +
      v.rows.map(line).join("") + '<tr class="total"><td>Total</td>' + td(ui.money(t.hub)) + td(ui.money(t.diff), ui.cls(t.diff)) + td(ui.money(t.books)) + td(unknown.length ? grey("Not added up: the number of orders of " + esc(unknown.join(" and ")) + " is not known here") : ui.money(t.cents) + count(t)) + "</tr></tbody></table></div>" +
      ui.how(["Net sales in S$ without GST, after vouchers and returns. Difference = on the Hub - in AutoCount. A plus: AutoCount has less.",
        "The two do not have to be the same. The Hub counts an order on the day it was placed, from the platform's own figures. AutoCount counts a document on its own day, so an order can stand in another month there.",
        "AutoCount's part of the Hub's figure: orders that SiteGiant's weekly file, or the platform's own file, does not have yet. They keep AutoCount's figures until it does. A platform with \"All of it\" has AutoCount's figure for the whole month, and the total counts it as a whole.",
        "Stores, wholesale and the rest have one source, AutoCount, so there is nothing to compare."].concat(ui.more || []));
  }
  return { view: view, html: html };
});
