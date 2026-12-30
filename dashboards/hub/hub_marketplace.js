/* XB Performance Hub: marketplace net sales with the word Provisional or Confirmed (#520 row 41).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this file
 * unchanged. It reads marketplace_net_sales.json, which scripts/marketplace_match.py --month writes from the
 * platforms' own reports (docs/marketplace_returns.md), and gives the page its month, day and order rows.
 * tests/test_hub_marketplace.py runs it with Node on a file written by that script.
 *
 * A figure that was Confirmed never moves. What changed later is a row of its own under it, "Changed after
 * Confirmed", so today's figure is the two rows added. Money is in cents without GST.
 *
 * The optional key "sitegiant" holds SiteGiant's figures per order and item, with GST (#520 rows 1 and 96). items()
 * reads and checks it on its own: when it is wrong it is refused as a whole and the figures above still show. shared()
 * gives the nightly item file back in the same shape with Shopee and Lazada replaced by those figures, so Top sellers
 * and Items and brands read one set of rows. GST comes off there, once per month and platform, to whole cents that add
 * up to the month above; every view only adds after that. The weekly file adds the free pieces of an item to the sold ones,
 * so giveaway_units is counted on AutoCount's documents (keptGifts).
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubMarketplace = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var SCHEMA = "xb.marketplace.net_sales", VERSION = 1;
  var SITE = "SiteGiant", BOOKS = "AutoCount";      // where an order's figures come from; a month can also name the platform's own file
  var PROVISIONAL = "Provisional", CONFIRMED = "Confirmed", NET_SALES = "Net sales", CHANGED = "Changed after Confirmed";
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function fail(code, msg) { var e = new Error(msg || code); e.code = code; return e; }
  function bad(msg) { return fail("marketplace_unreadable", msg); }
  function whole(v, what) { if (typeof v !== "number" || Math.round(v) !== v) throw bad(what + " is not whole"); return v; }
  function isDay(s) { return typeof s === "string" && /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/.test(s); }
  function list(v, what) { if (!Array.isArray(v)) throw bad(what + " missing"); return v; }
  function monthLabel(ym) { return MONTHS[+ym.slice(5, 7) - 1] + " " + ym.slice(0, 4); }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }

  // [shown, status, changed]. Only a Confirmed figure can have changed since.
  function figure(v, what) {
    var f = { cents: whole(v[0], what), status: v[1], changed: whole(v[2], what + " change") };
    if (f.status !== PROVISIONAL && f.status !== CONFIRMED) throw bad(what + " says neither Provisional nor Confirmed");
    if (f.status === PROVISIONAL && f.changed) throw bad(what + " changed before it was Confirmed");
    return f;
  }

  /* parse(raw): the file, checked. A file that does not add up is refused, never partly shown. shopeeTo = the last day checked
   * against Shopee's own files, null when it never was. */
  function parse(raw) {
    if (!raw || raw.schema !== SCHEMA) throw bad("another file");
    if (raw.version !== VERSION) throw fail("marketplace_version", "version " + raw.version);
    if (!isDay(raw.autocount_read_on) || (raw.returns_to !== null && !isDay(raw.returns_to))) throw bad("dates missing");
    var seen = {};
    var months = list(raw.months, "months").map(function (m) {
      var what = m.month + " " + m.platform;
      if (!isDay(m.month + "-01") || typeof m.platform !== "string" || !m.platform || seen[what]) throw bad("month " + what);
      if (m.source !== undefined && (typeof m.source !== "string" || !m.source || m.source === BOOKS)) throw bad(what + " source");
      seen[what] = 1;
      var out = { month: m.month, label: monthLabel(m.month), platform: m.platform, source: m.source || "", figure: figure(list(m.figure, what), what), noReason: whole(m.no_reason, what),
        days: list(m.days, what + " days").map(function (d) {
          if (!isDay(d[0]) || d[0].slice(0, 7) !== m.month) throw bad(what + " day " + d[0]);
          return { day: d[0], figure: figure(d.slice(1), what + " " + d[0]) };
        }),
        orders: list(m.orders, what + " orders").map(function (o) {
          if (typeof o[0] !== "string" || !o[0] || !isDay(o[1]) || typeof o[5] !== "string") throw bad(what + " order");
          var f = figure(o.slice(2, 5), what + " order");
          if (f.status === PROVISIONAL && !o[5]) throw bad(what + " order without what it waits for");
          return { number: o[0], day: o[1], figure: f, why: o[5] };
        }) };
      // Open is every order that can still change. One that was Confirmed can be open again, for a new return.
      out.open = out.orders.filter(function (o) { return o.why; }).length;
      if (out.orders.length !== m.orders_count || out.open !== m.open) throw bad(what + " orders do not match their count");
      // A month is rounded to the cent once and each day too, so they may differ by half a cent for each figure.
      var today = function (f) { return f.cents + f.changed; };
      var days = out.days.reduce(function (n, d) { return n + today(d.figure); }, 0);
      if (Math.abs(days - today(out.figure)) > (out.days.length + 1) / 2) throw bad(what + " days do not add up to the month");
      return out;
    });
    months.sort(function (a, b) { return a.month < b.month ? -1 : a.month > b.month ? 1 : 0; });
    return { readOn: raw.autocount_read_on, returnsTo: raw.returns_to, returnDays: whole(raw.return_days, "return days"), shopeeTo: isDay(raw.shopee_checked_to) ? raw.shopee_checked_to : null, months: months };
  }

  function pick(data, sel) {
    return data.months.filter(function (m) {
      return (!sel.month || m.month === sel.month) && (!sel.platform || sel.platform === "all" || m.platform === sel.platform);
    });
  }
  // One row for the figure, and one more for what changed after it was Confirmed.
  function rows(f, about) {
    var out = [Object.assign({ line: NET_SALES, cents: f.cents, status: f.status, changed: false }, about)];
    if (f.changed) out.push(Object.assign({ line: CHANGED, cents: f.changed, status: f.status, changed: true }, about));
    return out;
  }
  function flat(lists) { return Array.prototype.concat.apply([], lists); }

  /* monthRows, dayRows, orderRows (data, { month, platform, query }) -> [{ line, cents, status, changed, ... }].
   * Orders: those still open or changed first, by day; query looks in the order number. */
  function monthRows(data, sel) {
    return flat(pick(data, sel || {}).map(function (m) {
      return rows(m.figure, { month: m.month, label: m.label, platform: m.platform, orders: m.orders.length, open: m.open, noReason: m.noReason });
    }));
  }
  function dayRows(data, sel) {
    var out = flat(pick(data, sel).map(function (m) { return m.days.map(function (d) { return { platform: m.platform, day: d.day, figure: d.figure }; }); }));
    out.sort(function (a, b) { return a.day < b.day ? -1 : a.day > b.day ? 1 : 0; });
    return flat(out.map(function (d) { return rows(d.figure, { day: d.day, platform: d.platform }); }));
  }
  function orderRows(data, sel) {
    var q = String(sel.query || "").replace(/^[\s#]+/, "").trim().toLowerCase();      // SiteGiant writes a # before Lazada's order numbers
    var out = flat(pick(data, sel).map(function (m) { return m.orders.map(function (o) { return Object.assign({ platform: m.platform }, o); }); }))
      .filter(function (o) { return !q || o.number.toLowerCase().indexOf(q) >= 0; });
    var settled = function (o) { return !o.why && !o.figure.changed ? 1 : 0; };
    out.sort(function (a, b) { return settled(a) - settled(b) || (a.day < b.day ? -1 : a.day > b.day ? 1 : 0); });
    return flat(out.map(function (o) { return rows(o.figure, { number: o.number, day: o.day, platform: o.platform, why: o.why }); }));
  }

  /* reasons(data, sel) -> [{ why, orders }]: what the open orders wait for, most orders first. An order can
   * wait for several things. The return time is one reason, whatever its date. */
  function reasons(data, sel) {
    var n = {};
    pick(data, sel).forEach(function (m) {
      m.orders.forEach(function (o) {
        if (!o.why) return;
        o.why.split("; ").forEach(function (w) { w = w.replace(/ until \d{4}-\d\d-\d\d$/, ""); n[w] = (n[w] || 0) + 1; });
      });
    });
    return Object.keys(n).map(function (w) { return { why: w, orders: n[w] }; }).sort(function (a, b) { return b.orders - a.orders || (a.why < b.why ? -1 : 1); });
  }

  // ---- The figures per order and item: SiteGiant's, or the platform's own file for a month that names it as its source.
  var FEES = ["commission", "payment", "programme", "shipping", "affiliate", "other"], SALE = ["price", "discounts", "returns"];
  var ORDER_COLUMNS = ["number", "day", "payout", "net_sale", "not_in_payout", "note", "split", "items"];
  var ITEM_COLUMNS = ["code", "units", "back", "back_in_stock"].concat(SALE, FEES, ["cost"]);
  var MONTH_CENTS = 5;      // how far a month may be from its net sales figure above; the cents are then fitted to that figure
  var EXTRA = ["platform", "order"].concat(SALE, FEES, ["no_cost", "back", "not_back"]);     // what a shared row has more than the nightly file's

  function columns(have, need, what) {
    var at = {};
    list(have, what).forEach(function (c, i) { at[c] = i; });
    need.forEach(function (c) { if (at[c] === undefined) throw bad(what + " without " + c); });
    return at;
  }
  function sum(rows, of) { return rows.reduce(function (n, r) { return n + of(r); }, 0); }
  function feesOf(l) { return sum(FEES, function (k) { return l[k]; }); }
  function netOf(l) { return sum(SALE, function (k) { return l[k]; }); }
  // Whole cents of each amount divided by den / 100 that add up to total: down, then the largest parts left over get a cent.
  function fit(amounts, den, total) {
    var out = amounts.map(function (a) { return Math.floor(a * 100 / den); }), left = total - sum(out, function (n) { return n; }), step = left < 0 ? -1 : 1;
    var order = amounts.map(function (a, i) { return { i: i, part: a * 100 / den - out[i] }; }).filter(function (x) { return amounts[x.i]; }).sort(function (a, b) { return step * (b.part - a.part) || a.i - b.i; });
    if (left && !order.length) throw bad("cents without an order");
    for (var n = 0; n < Math.abs(left); n++) out[order[n % order.length].i] += step;
    return out;
  }
  // An amount's parts without GST. What rounding leaves goes to its largest part, so a part of nothing stays nothing.
  function parts(line, keys, den, total) {
    var out = {}, big = keys.reduce(function (a, k) { return Math.abs(line[k]) > Math.abs(line[a]) ? k : a; });
    keys.forEach(function (k) { out[k] = Math.round(line[k] * 100 / den) || 0; });
    out[big] += total - sum(keys, function (k) { return out[k]; });
    return out;
  }
  function readBlock(b, data) {
    if (b.version !== 1) throw bad("sitegiant version " + b.version);
    if (!isDay(b.reports_read_on) || typeof b.gst_percent !== "number" || !(b.gst_percent >= 0 && b.gst_percent < 100)) throw bad("sitegiant date or GST missing");
    if (b.stock_receives_read_on && !isDay(b.stock_receives_read_on)) throw bad("sitegiant day of the goods received back");
    if (b.stock_receives_warning && typeof b.stock_receives_warning !== "string") throw bad("sitegiant warning on the goods received back");
    var O = columns(b.order_columns, ORDER_COLUMNS, "order columns"), I = columns(b.item_columns, ITEM_COLUMNS, "item columns"), den = 100 + b.gst_percent, months = {}, numbers = {};
    var orders = flat(list(b.months, "sitegiant months").map(function (m) {
      var what = "sitegiant " + m.month + " " + m.platform, above = data.months.filter(function (x) { return x.month === m.month && x.platform === m.platform; })[0];
      if (!above || months[what]) throw bad(what + (above ? " twice" : " has no net sales"));
      months[what] = { month: m.month, platform: m.platform, source: above.source, confirmed: above.figure.status === CONFIRMED, open: above.open, orders: above.orders.length };
      var mine = list(m.orders, what + " orders").map(function (r) {
        var o = { platform: m.platform, source: above.source || SITE, number: r[O.number], day: r[O.day], payout: whole(r[O.payout], what + " payout"), notInPayout: whole(r[O.not_in_payout], what + " not in payout"), note: String(r[O.note] || ""), split: String(r[O.split] || "") };
        var key = o.platform + "|" + o.number, net = whole(r[O.net_sale], what + " net sale");
        if (typeof o.number !== "string" || !o.number || numbers[key] || !isDay(o.day) || o.day.slice(0, 7) !== m.month) throw bad(what + " order twice or of another month");
        numbers[key] = 1;
        o.lines = list(r[O.items], what + " items").map(function (x) {
          var l = { code: x[I.code], units: x[I.units], back: x[I.back], inStock: x[I.back_in_stock], cost: x[I.cost], gst: {} };
          if (typeof l.code !== "string" || !l.code.trim() || !(l.units >= l.back && l.back >= l.inStock && l.inStock >= 0)) throw bad(what + " item without a code or with more back than sold");
          SALE.concat(FEES).forEach(function (k) { l.gst[k] = whole(x[I[k]], what + " " + k); });
          if (l.cost !== null) whole(l.cost, what + " cost");
          return l;
        });
        if (sum(o.lines, function (l) { return netOf(l.gst); }) !== net) throw bad(what + " items do not add up to an order's net sale");
        if (o.lines.length && net - sum(o.lines, function (l) { return feesOf(l.gst); }) !== o.payout + o.notInPayout) throw bad(what + " items do not add up to an order's payout");
        o.net = net;
        return o;
      });
      // Orders that came back whole and that AutoCount never had: [number, units or null when the platform does not say them, cents with GST of the sale and of the return].
      list(m.without_item || [], what + " without an item").forEach(function (r) {
        var o = mine.filter(function (x) { return x.number === r[0] && !x.lines.length && x.payout <= 0 && !x.cameBack; })[0];
        if (!o || whole(r[2], what + " came back") <= 0 || r[1] !== null && whole(r[1], what + " units back") <= 0) throw bad(what + " came back without an order");
        o.cameBack = { units: r[1], cents: r[2] };
      });
      var t = m.totals || {}, lost = mine.filter(function (o) { return !o.lines.length; });
      [["payout", mine, "payout"], ["net_sale", mine, "net"], ["not_in_payout", mine, "notInPayout"], ["no_goods", lost, "payout"]].forEach(function (x) {
        if (sum(x[1], function (o) { return o[x[2]]; }) !== whole(t[x[0]], what + " " + x[0])) throw bad(what + " orders do not add up to " + x[0]);
      });
      var lines = flat(mine.map(function (o) { return o.lines; })), figure = above.figure.cents + above.figure.changed;
      if (Math.abs(sum(mine, function (o) { return o.net; }) * 100 / den - figure) > MONTH_CENTS) throw bad(what + " is not the month's net sales");
      var net = fit(lines.map(function (l) { return netOf(l.gst); }), den, figure);
      var fees = lines.map(function (l) { return feesOf(l.gst); }), fee = fit(fees, den, Math.round(sum(fees, function (n) { return n; }) * 100 / den));
      lines.forEach(function (l, i) {
        // The price keeps its own division when a discount or a return can take the cent that rounding leaves.
        var cut = l.gst.discounts || l.gst.returns, price = cut ? Math.round(l.gst.price * 100 / den) : net[i];
        Object.assign(l, { price: price, discounts: 0, returns: 0 }, cut ? parts(l.gst, ["discounts", "returns"], den, net[i] - price) : {});
        l.net = net[i];
        Object.assign(l, parts(l.gst, FEES, den, fee[i]));
      });
      return mine;
    }));
    var site = Object.keys(months).filter(function (k) { return !months[k].source; }).map(function (k) { return months[k].month; });
    return { readOn: b.reports_read_on, received: b.stock_receives_read_on, warning: b.stock_receives_warning || "", gst: b.gst_percent, first: (site.length ? site : Object.keys(months).map(function (k) { return months[k].month; })).sort()[0], of: function (ym, platform) { return months["sitegiant " + ym + " " + platform]; }, months: Object.keys(months).map(function (k) { return months[k]; }), orders: orders };
  }
  /* items(raw, data): raw = the file, data = parse(raw) -> { block, why, detail }. why: "" read, "absent" (a file from
   * before it; the page says "missing" when there is no file at all), "refused" (it does not add up; detail says where, without an order number). */
  function items(raw, data) {
    if (raw.sitegiant === undefined || raw.sitegiant === null) return { block: null, why: "absent", detail: "" };
    try { return { block: readBlock(raw.sitegiant, data), why: "", detail: "" }; }
    catch (e) { return { block: null, why: "refused", detail: e.code ? e.message : "not in the agreed shape" }; }
  }

  /* shared(days, feed, read) -> { on, why, detail, days, orders, first, readOn, received, warning, gst, months }: days = sales_item_days as read, feed = the margin
   * feed as read, read = items(). months = [{ month, platform, source, confirmed, open, orders }]: the platform's own file it comes from, "" for SiteGiant's, the word and the open orders of each month above. Without SiteGiant's part the nightly file comes back untouched (on: false), so the views
   * show AutoCount's figures and say why; that way can go once every file has the key. With it, its orders give the marketplace rows, on the day of the order. An order of the feed that is not in it counts
   * with AutoCount's sale, fees and cost on the day of its first document, so a credit note stays with its order; its gap says why SiteGiant's part
   * has no figures for it: "before" those start, a past "month" that is not in the file, "new", or a month from the platform's own "file", which
   * lacks it (lacks = that file). An order's source is SITE, BOOKS or the name of such a file: the weekly file alone says which months have one. received = the day of the list
   * of goods received back, null without a list, undefined in a file that does not say; warning = the tool's sentence when that list is
   * too old, else "". */
  function shared(days, feed, read) {
    var off = function (why, detail) { return { on: false, why: why, detail: detail, days: days, orders: [], first: "" }; };
    if (!read.block) return off(read.why, read.detail);
    try { return replaced(days, feed, read.block); }
    catch (e) { return off("refused", e.code ? e.message : "not in the agreed shape"); }
  }
  // What AutoCount's documents of an order have of each item: { ITEM: { pieces: invoiced, gifts: those at price nothing, credited: gifts on a credit note } }.
  function giftsOf(feedOrders) {
    var by = {};
    feedOrders.forEach(function (o) { o.documents.forEach(function (d) { d.products.forEach(function (p) {
      var k = String(p[0]).trim().toUpperCase(), t = by[k] = by[k] || { pieces: 0, gifts: 0, credited: 0 }, free = Math.round(p[3] * 100) === 0;
      if (p[2] > 0) { t.pieces += p[2]; if (free) t.gifts += p[2]; } else if (free) t.credited -= p[2];
    }); }); });
    return by;
  }
  /* The free pieces of an item that the buyer still has. Of an item both sold and given, what came back is the gift when its credit note says so,
   * else the sold piece first, so the units without gifts are never below nothing. Without an invoice here, an item whose whole price is nothing is a gift. */
  function keptGifts(l, had) {
    var kept = l.units - l.back;
    if (!had || !had.pieces) return l.price ? 0 : kept;
    return Math.max(0, Math.min(kept, had.gifts - Math.min(had.credited, Math.max(0, had.pieces - kept))));
  }
  function replaced(days, feed, block) {
    var DAY = 864e5, start = Date.parse(days.data_from), last = (Date.parse(days.data_to) - start) / DAY, F = {}, IF = {}, U = {}, at = {}, orders = [], rows, off, known = {};
    days.row_fields.forEach(function (f, i) { F[f] = i; });
    days.item_fields.forEach(function (f, i) { IF[f] = i; });
    days.unallocated_fields.forEach(function (f, i) { U[f] = i; });
    var market = days.channels.map(function (c) { return c.name; }).indexOf("marketplace"), codes = days.items.slice(), none = EXTRA.map(function () { return null; });
    if (market < 0) throw bad("no marketplace in the item file");
    codes.forEach(function (r, i) { at[String(r[IF.code]).trim().toUpperCase()] = i; });
    rows = days.rows.filter(function (r) { return r[F.channel] !== market; }).map(function (r) { return r.concat(none); });
    off = days.unallocated.filter(function (u) { return u[U.channel] !== market; }).map(function (u) { return u.concat([null]); });
    function itemAt(code, description) {
      var k = code.trim().toUpperCase();
      if (at[k] === undefined) { at[k] = codes.length; codes.push(days.item_fields.map(function (f) { return f === "code" ? code : f === "description" ? description || "" : ""; })); }
      return at[k];
    }
    // The nightly file ends on its last day. An order or a document of a later day waits for that file.
    function add(o) {
      var day = (Date.parse(o.day) - start) / DAY;
      if (day < 0) throw bad("an order before the item file starts");
      if (day > last) return;
      o.lines.forEach(function (l) {
        var row = days.row_fields.map(function () { return 0; }).concat(none), put = function (f, v) { if (F[f] !== undefined) row[F[f]] = v; }, extra = { platform: o.platform, order: orders.length, no_cost: l.cost === null ? 1 : 0, back: l.back, not_back: l.back - l.inStock };
        put("day", day); put("channel", market); put("item", itemAt(l.code, l.description)); put("customer_group", null);
        put("units", l.units - l.back); put("gross", l.price); put("discount", l.discounts + l.returns); put("net_sale", l.net); put("cost", l.cost || 0); put("fees", -feesOf(l) || 0);
        put("returned_units", l.back); put("returned_sales", -l.returns || 0); put("giveaway_units", l.gift || 0);
        EXTRA.forEach(function (k, i) { row[days.row_fields.length + i] = k in extra ? extra[k] : FEES.indexOf(k) < 0 || l[k] === null ? l[k] : -l[k] || 0; });
        rows.push(row);
      });
      orders.push(o);
    }
    var found = {}, docs = [];
    feed.months.forEach(function (m) {
      m.orders.forEach(function (o) {
        var k = o.platform + "|" + (o.mp_order_id || "-" + o.order_id);
        if (!found[k]) docs.push(found[k] = { platform: o.platform, number: String(o.mp_order_id || o.order_id), feed: [], docs: [] });
        found[k].feed.push(o);
        o.documents.forEach(function (d) { found[k].docs.push({ number: d.doc_no, day: d.date, credit: d.doc_type === "CN" }); });
      });
    });
    block.orders.forEach(function (o) {
      var k = o.platform + "|" + o.number;
      known[k] = 1;
      var had = found[k] ? giftsOf(found[k].feed) : {};
      o.lines.forEach(function (l) { l.gift = keptGifts(l, had[l.code.trim().toUpperCase()]); });
      add(Object.assign({}, o, { docs: found[k] ? found[k].docs : [], feed: [] }));
    });
    docs.forEach(function (o) {
      if (known[o.platform + "|" + o.number]) return;
      var c = function (v) { return Math.round((v || 0) * 100); }, loose = { discounts: 0, fees: 0 };
      o.source = BOOKS; o.lines = []; o.note = ""; o.split = ""; o.payout = null; o.notInPayout = 0;
      o.day = o.docs.map(function (d) { return d.day; }).sort()[0];
      var ym = o.day.slice(0, 7), held = block.of(ym, o.platform);
      o.gap = held && held.source ? "file" : ym < block.first ? "before" : ym < block.readOn.slice(0, 7) && !held ? "month" : "new";
      if (o.gap === "file") o.lacks = held.source;
      o.feed.forEach(function (f) {
        f.documents.forEach(function (d) {
          if (d.date > days.data_to) return;
          d.discounts.forEach(function (x) { loose.discounts += c(x[1]); });
          d.fees.forEach(function (x) { loose.fees += c(x[1]); });
          d.products.forEach(function (p) {     // [code, description, qty, gross, cost, voucher share, fees, late fees]
            var gross = c(p[3]), share = c(p[5]), credit = p[2] < 0, l = { code: String(p[0]), description: String(p[1] || ""), units: credit ? 0 : p[2], back: credit ? -p[2] : 0, inStock: credit ? -p[2] : 0, price: credit ? 0 : gross, discounts: credit ? 0 : share, returns: credit ? gross + share : 0, net: gross + share, gift: gross ? 0 : p[2] };
            FEES.forEach(function (k) { l[k] = null; });            // AutoCount has one fee figure: which kind it is, is not known
            l.other = -c(p[6]) || 0;
            l.cost = c(p[4]) === 0 && l.net > 0 ? null : c(p[4]);
            loose.discounts -= share; loose.fees -= c(p[6]);
            o.lines.push(l);
          });
        });
      });
      o.net = null; o.loose = loose.discounts;       // its vouchers on no item
      add(o);
      if (loose.discounts || loose.fees) off.push(days.unallocated_fields.map(function (f) { return f === "month" ? o.day.slice(0, 7) : f === "channel" ? market : f === "discounts" ? loose.discounts : f === "fees" ? loose.fees : f === "customer_group" ? null : 0; }).concat([o.platform]));
    });
    return { on: true, why: "", detail: "", first: block.first, readOn: block.readOn, received: block.received, warning: block.warning, gst: block.gst, months: block.months, orders: orders, days: Object.assign({}, days, { items: codes, rows: rows, row_fields: days.row_fields.concat(EXTRA), unallocated: off, unallocated_fields: days.unallocated_fields.concat(["platform"]) }) };
  }

  /* rule(data): the rule in words, for "How this is worked out". */
  function rule(data) {
    return "Net sales per order from the platform's own report, without GST, matched with AutoCount order by order. When Shopee finished an order and the report never got its amounts, AutoCount's net sale is used once the return time is over. An order is Confirmed when it is paid out, no return of it is open or half shown, more than " +
      plural(data.returnDays, "day has", "days have") + " passed since it was placed, and AutoCount agrees or the difference has a reason. A day or month becomes Confirmed when none of its orders is open, and a month only once it is over. " +
      "A Confirmed figure stays; a later change is a row of its own, so today's figure is the two rows added. A day is rounded to the cent on its own, so the days can differ from their month by a few cents.";
  }

  /* snapshot(data, sel): the month rows for Ask Claude, in dollars, without order numbers. */
  function snapshot(data, sel) {
    return { autocount_read_on: data.readOn, returns_known_to: data.returnsTo, rule: rule(data),
      months: monthRows(data, sel).map(function (r) {
        return { month: r.label, platform: r.platform, line: r.line, net_sales_sgd: r.cents / 100, status: r.status, orders: r.orders, orders_still_open: r.open, orders_without_a_reason: r.noReason };
      }), waiting_for: reasons(data, sel || {}) };
  }

  return { parse: parse, monthRows: monthRows, dayRows: dayRows, orderRows: orderRows, reasons: reasons, rule: rule, snapshot: snapshot, items: items, shared: shared, FEES: FEES,
    PROVISIONAL: PROVISIONAL, CONFIRMED: CONFIRMED, SITE: SITE, BOOKS: BOOKS };
});
