/* XB Performance Hub: find an order in any month (#292 row 131), and read the orders of every channel but the marketplace (#520 slice 2).
 *
 * find(feed, query) looks for the words in the order ID, the marketplace order number and the document numbers
 * of every month the margin feed holds (Shopee and Lazada): the number typed in full first, then the numbers that hold it,
 * each newest month first. feed is the file as read, so an order of
 * last night is found too. An order with documents in several months gives one result per month, each with its month.
 *
 * listed(manifest) -> the sha256 that latest_manifest.json has for sales_order_lines.json.gz, "" when it does not list it: a file
 * that is only left over in the folder does not count.
 * read(file, days, model) -> the documents of Shopify, the stores, wholesale and Metro, checked against the item file of the same
 * night: every day, channel, item and customer group must add up to it, or the file is refused as a whole. days = the item file as
 * read, its unfinished day too; model = HM.parseItemDays(days). The layout is in docs/autocount2-automation/AC2_DATA_GUIDE.md.
 *   -> { on: true, orders: [{ number, title, part, label, docs: [{ no, day, credit }] }], lines: [{ order: its place in orders, doc: its document's
 *        number, day, channel, part, code, name, units, gross, discount, net, cost }] }, money in cents without GST.
 *   A Shopify order is its invoice and its credit notes together; every other document stands alone. No message names a document.
 * Pure functions: no DOM, no network, no clock. Tests: tests/test_hub_orders.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubOrders = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  // -> [{ month, label, order }]; nothing typed finds nothing.
  function find(feed, query) {
    var q = String(query || "").trim().toLowerCase(), exact = [], part = [];
    if (!q) return exact;
    feed.months.slice().sort(function (a, b) { return a.month < b.month ? 1 : -1; }).forEach(function (m) {
      (m.orders || []).forEach(function (o) {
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

  var FILE = "sales_order_lines.json.gz", SCHEMA = "xb.ac2.sales_order_lines", VERSION = 1, MARKET = "marketplace";
  var TITLES = { IV: "Invoice", CN: "Credit note", POS: "Receipt", CS: "Cash sale", DN: "Debit note" };
  var DOCUMENT = ["day", "channel", "doc_type", "doc_no", "shopify_order", "customer_group", "lines"], LINE = ["item", "units", "gross", "discount", "net_sale", "cost"];
  function fail(code, detail) { var e = new Error(code + ": " + detail); e.code = code; e.detail = detail; return e; }
  function bad(detail) { return fail("order_lines_unreadable", detail); }
  function listed(manifest) {
    var fin = manifest && manifest.outputs && manifest.outputs.finance, sha = fin && fin[FILE];
    if (!sha) return "";
    if (typeof sha !== "string" || !/^[0-9a-f]{64}$/i.test(sha)) throw bad("the manifest lists it without a sha256");
    return sha.toLowerCase();
  }
  // Each field's place, by its name.
  function places(have, need) {
    var at = {};
    (Array.isArray(have) ? have : []).forEach(function (f, i) { at[f] = i; });
    need.forEach(function (f) { if (at[f] === undefined) throw bad("no field " + f); });
    return at;
  }
  function read(raw, days, model) {
    if (!raw || raw.schema !== SCHEMA) throw bad("another file");
    if (raw.version !== VERSION) throw fail("order_lines_version", "version " + Number(raw.version));
    if (raw.as_of_local !== days.as_of_local || raw.data_from !== days.data_from) throw bad("not of the same night as the item file");
    if (!Array.isArray(raw.documents) || !Array.isArray(raw.items) || !Array.isArray(raw.channels)) throw bad("a list is missing");
    var channels = days.channels.map(function (c) { return String(c.name); });
    if (raw.channels.map(function (c) { return String(c.name); }).join("|") !== channels.join("|")) throw bad("other channels than the item file");
    var D = places(raw.document_fields, DOCUMENT), L = places(raw.line_fields, LINE), F = places(days.row_fields, ["day", "channel"].concat(LINE)), I = places(days.item_fields, ["code"]);
    var names = {}, sums = {}, seen = {}, at = {}, orders = [], lines = [], KEYS = LINE.slice(1);
    days.items.forEach(function (i) { names[i[I.code]] = String((I.description === undefined ? "" : i[I.description]) || ""); });
    function whole(v) { if (typeof v !== "number" || Math.round(v) !== v) throw bad("an amount or a day that is not whole"); return v; }
    function groupOf(channel, cg) {
      var name = cg === null ? null : String((days.customer_groups[cg] || {}).name);
      var g = model.groups.filter(function (x) { return x.channels.indexOf(channels[channel]) >= 0 && x.customerGroup === name; })[0];
      if (!g || channels[channel] === MARKET) throw bad("a document of a channel or customer group it cannot have");
      return g;
    }
    function count(day, channel, code, cg, values, sign) {
      var k = JSON.stringify([day, channel, code, cg]), t = sums[k] = sums[k] || [0, 0, 0, 0, 0];
      values.forEach(function (v, i) { t[i] += sign * v; });
    }
    raw.documents.forEach(function (d) {
      var day = whole(d[D.day]), type = String(d[D.doc_type]), no = String(d[D.doc_no] || ""), shop = d[D.shopify_order], cg = d[D.customer_group] === undefined ? null : d[D.customer_group], g = groupOf(d[D.channel], cg);
      if (day < 0 || model.dataFrom + day > model.dataTo) throw bad("a document outside the days of the item file");
      if (!no || seen[type + "|" + no]) throw bad("a document without a number, or twice");
      seen[type + "|" + no] = 1;
      if (shop !== "" && !/^#\d+$/.test(shop)) throw bad("a Shopify order number that is not one");
      var k = shop || type + "|" + no, n = at[k];
      if (n === undefined) { n = at[k] = orders.length; orders.push({ number: shop || no, title: (shop ? "Order" : TITLES[type] || "Document") + " " + (shop || no), part: g.key, label: g.label, docs: [] }); }
      orders[n].docs.push({ no: no, day: model.dataFrom + day, credit: type === "CN" });
      d[D.lines].forEach(function (l) {
        var code = raw.items[l[L.item]], v = KEYS.map(function (f) { return f === "units" ? Number(l[L[f]]) : whole(l[L[f]]); });
        if (typeof code !== "string" || !isFinite(v[0])) throw bad("a line without an item or without units");
        if (v[1] + v[2] !== v[3]) throw bad("a line whose net sale is not its price less its discount");
        count(day, d[D.channel], code, cg, v, 1);
        lines.push({ order: n, doc: no, day: model.dataFrom + day, channel: channels[d[D.channel]], part: g.key, code: code, name: names[code] || "", units: v[0], gross: v[1], discount: v[2], net: v[3], cost: v[4] });
      });
    });
    days.rows.forEach(function (r) {
      if (channels[r[F.channel]] === MARKET) return;
      var cg = F.customer_group === undefined || r[F.customer_group] === undefined ? null : r[F.customer_group];
      count(r[F.day], r[F.channel], days.items[r[F.item]][I.code], cg, KEYS.map(function (f) { return r[F[f]]; }), -1);
    });
    var off = Object.keys(sums).filter(function (k) { return sums[k].some(function (v) { return Math.abs(v) > 1e-6; }); }).length;
    if (off) throw bad(off + " of its sums per day, channel and item are not those of the item file");
    orders.forEach(function (o) { o.docs.sort(function (a, b) { return a.day - b.day || a.credit - b.credit; }); });
    lines.sort(function (a, b) { return a.day - b.day; });
    return { on: true, orders: orders, lines: lines };
  }
  return { find: find, span: span, listed: listed, read: read };
});
