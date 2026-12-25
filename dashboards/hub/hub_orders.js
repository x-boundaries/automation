/* XB Performance Hub: find an order in any month (#292 row 131).
 *
 * find(feed, query, platform) looks for the words in the order ID, the marketplace order number and the document numbers
 * of every month the margin feed holds (Shopee and Lazada): the number typed in full first, then the numbers that hold it,
 * each newest month first. feed is the file as read, so an order of
 * last night is found too. An order with documents in several months gives one result per month, each with its month.
 * Pure functions: no DOM, no network, no clock. Tests: tests/test_hub_orders.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubOrders = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  // -> [{ month, label, order }]; nothing typed finds nothing. platform: "all" or one platform.
  function find(feed, query, platform) {
    var q = String(query || "").trim().toLowerCase(), exact = [], part = [];
    if (!q) return exact;
    feed.months.slice().sort(function (a, b) { return a.month < b.month ? 1 : -1; }).forEach(function (m) {
      (m.orders || []).forEach(function (o) {
        if (platform !== "all" && o.platform !== platform) return;
        var numbers = [o.order_id, o.mp_order_id].concat(o.documents.map(function (d) { return d.doc_no; })).map(function (n) { return String(n == null ? "" : n).toLowerCase(); });
        if (!numbers.some(function (n) { return n.indexOf(q) >= 0; })) return;
        (numbers.indexOf(q) >= 0 ? exact : part).push({ month: m.month, label: m.label, order: o });
      });
    });
    return exact.concat(part);
  }
  // "Aug 2026 to Dec 2026": the months searched.
  function span(feed) {
    var l = feed.months.slice().sort(function (a, b) { return a.month < b.month ? -1 : 1; }).map(function (m) { return m.label; });
    return l.length < 2 ? l.join("") : l[0] + " to " + l[l.length - 1];
  }
  return { find: find, span: span };
});
