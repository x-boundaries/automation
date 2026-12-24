/* XB Performance Hub: marketplace net sales with the word Provisional or Confirmed (#520 row 41).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this file
 * unchanged. It reads marketplace_net_sales.json, which scripts/marketplace_match.py --month writes from the
 * platforms' own reports (docs/marketplace_returns.md), and gives the page its month, day and order rows.
 * tests/test_hub_marketplace.py runs it with Node on a file written by that script.
 *
 * A figure that was Confirmed never moves. What changed later is a row of its own under it, "Changed after
 * Confirmed", so today's figure is the two rows added. Money is in cents without GST.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubMarketplace = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var SCHEMA = "xb.marketplace.net_sales", VERSION = 1;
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

  /* parse(raw): the file, checked. A file that does not add up is refused, never partly shown. */
  function parse(raw) {
    if (!raw || raw.schema !== SCHEMA) throw bad("another file");
    if (raw.version !== VERSION) throw fail("marketplace_version", "version " + raw.version);
    if (!isDay(raw.autocount_read_on) || (raw.returns_to !== null && !isDay(raw.returns_to))) throw bad("dates missing");
    var seen = {};
    var months = list(raw.months, "months").map(function (m) {
      var what = m.month + " " + m.platform;
      if (!isDay(m.month + "-01") || typeof m.platform !== "string" || !m.platform || seen[what]) throw bad("month " + what);
      seen[what] = 1;
      var out = { month: m.month, label: monthLabel(m.month), platform: m.platform, figure: figure(list(m.figure, what), what), noReason: whole(m.no_reason, what),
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
    return { readOn: raw.autocount_read_on, returnsTo: raw.returns_to, returnDays: whole(raw.return_days, "return days"), months: months };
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
    var q = String(sel.query || "").trim().toLowerCase();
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

  return { parse: parse, monthRows: monthRows, dayRows: dayRows, orderRows: orderRows, reasons: reasons, rule: rule, snapshot: snapshot,
    PROVISIONAL: PROVISIONAL, CONFIRMED: CONFIRMED };
});
