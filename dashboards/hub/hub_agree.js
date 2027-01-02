/* XB Performance Hub: do SiteGiant's payout, its order export and our net sales agree, for each month of Shopee and Lazada (#520 row 96, #292 row 312)?
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this file unchanged.
 * tests/test_hub_agree.py runs it with Node on files written by the monthly tool and on made-up ones.
 *
 * It reads two keys of marketplace_net_sales.json (docs/marketplace_returns.md): `payment_reports`, every money column of SiteGiant's
 * two payment reports per order and the steps from the payout to our net sales, and `finance_exports`, the steps from the total of
 * SiteGiant's order export to our net sales. Money is in cents with GST. Nothing is corrected here.
 *
 * payments, exports: { read(raw, net) -> { data, why, detail }, line(read, ref) }. raw = the file, net = XBHubMarketplace.parse(raw).
 *   why: "" read, "absent" (a file from before the key), "refused" (it does not add up: refused as a whole, detail says where, without
 *   an order number). line: why the data is not here, for a reader.
 * margin(data, { month, platform, sg, market }) -> one entry per platform: { platform, why, odd }. data = that of payments, sg = the
 *   answer of shared(), market = the feed with the page's figures. why: "" when the payout, the fees and the cost lead to the figures of
 *   Home to the cent, else a name of MARGIN_OFF. odd: [{ number, day, cents }], orders with other fees here than in the report and no reason.
 * checks({ payments, exports, sg, market, net }, { month, platform }) -> what the Checks page says of a month, one entry for each kind of
 *   trouble: { key, title, level, noun: [one, more], help, cols, rows }. No rows: "All clear", so a kind is there without rows only when
 *   each picked platform was compared, and for changes after Confirmed when something is Confirmed. What was not compared is told by the rows of
 *   notCompared, and by notYet when the weekly file does not have the month or the part: { key, title, level, word, says }, one calm line
 *   and never trouble. payments, exports: { data, line }, or null without the file; net = the parsed file. A col is as on that page:
 *   [key, title, 1 for money in S$].
 * mark(check, list) -> the answer of XBHubMetrics.dataChecks with these kinds of trouble counted too, for the mark "To check".
 * told(list) -> the same for Ask Claude: orders are counted, never named.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubAgree = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], SITE = "SiteGiant";
  var ORDER = ["number", "day", "status", "payout", "fees", "affiliate", "shipping", "other", "unpaid_shipping", "sale", "difference", "net_sale", "why", "note", "amounts"];
  var CHARGES = ["fees", "affiliate", "shipping", "other", "unpaid_shipping"], KINDS = ["fees", "affiliate", "shipping", "other", "sale", "refund", "rebate", "payout", "information"];
  var COLUMNS = ["number", "day", "status", "total", "net_sale", "parts"], ENDS = ["orders", "net_sale", "gst", "net_sales"], RETURNS = ["given_back", "in_part", "not_given_back"];
  var ROUNDING = 5;      // cents that a month's GST may be off, because a month is rounded from its exact amounts
  var CENT = 1, MARKET = ["Shopee", "Lazada"];      // one cent is rounding
  var MARGIN_OFF = { off: "SiteGiant's figures per item are not in use", sales: "the sales files do not have this month", month: "SiteGiant's figures per item do not have this month", differs: "it does not agree with Home to the cent" };

  function bad(msg) { var e = new Error(msg); e.code = "agree_unreadable"; return e; }
  function need(ok, msg) { if (!ok) throw bad(msg); }
  function whole(v, what) { need(typeof v === "number" && isFinite(v) && Math.round(v) === v, what + " is not whole"); return v; }
  function text(v, what) { need(typeof v === "string", what + " is not text"); return v; }
  function list(v, what) { need(Array.isArray(v), what + " missing"); return v; }
  function sum(rows, of) { return rows.reduce(function (n, r) { return n + of(r); }, 0); }
  function flat(lists) { return Array.prototype.concat.apply([], lists); }
  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  function monthLabel(ym) { return MONTHS[+ym.slice(5, 7) - 1] + " " + ym.slice(0, 4); }
  function isDay(s) { return typeof s === "string" && /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/.test(s); }
  function minus(n) { return -n || 0; }

  // Lazada's report has no column for the payout: it is all its lines together. Shopee's is a column, which is not there while it is 0 for every order.
  function payoutOf(platform, columns, amounts) { return sum(columns.map(function (c, i) { return platform === "Lazada" || c.step === "payout" ? amounts[i] : 0; }), function (n) { return n; }); }
  function mine(sel) { return function (m) { return m.month === sel.month && (!sel.platform || sel.platform === "all" || m.platform === sel.platform); }; }
  function capital(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
  function dot(s) { return /[.!?]$/.test(s) ? s : s + "."; }
  // The two keys name their months in the same way: each once, and all that have net sales.
  function namer(net) {
    var seen = {};
    return { above: function (m) {
      var key = m.month + " " + m.platform, a = net.months.filter(function (x) { return x.month === m.month && x.platform === m.platform; })[0];
      need(a, key + " has no net sales"); need(!has(seen, key), key + " twice"); seen[key] = 1;
      return a;
    }, all: function () { need(net.months.every(function (m) { return has(seen, m.month + " " + m.platform); }), "a month is not named"); } };
  }
  function head(b, columns) {
    need(b.version === 1, "version " + b.version);
    need(typeof b.gst_percent === "number" && b.gst_percent >= 0 && b.gst_percent < 100, "GST missing");
    need(JSON.stringify(b.order_columns) === JSON.stringify(columns), "order columns");
  }
  function reader(key, readAll) {
    return function (raw, net) {
      if (raw[key] === undefined || raw[key] === null) return { data: null, why: "absent", detail: "" };
      try { return { data: readAll(raw[key], net), why: "", detail: "" }; }
      catch (e) { return { data: null, why: "refused", detail: e.code ? e.message : "not in the agreed shape" }; }
    };
  }

  // ---- The payment reports, checked.
  function readPayments(m, above) {
    var what = m.month + " " + m.platform;
    var totals = list(m.totals, what + " totals"), columns = list(m.columns, what + " columns").map(function (c, i) {
      need(KINDS.indexOf(c[1]) >= 0 && [1, 0, -1].indexOf(c[2]) >= 0, what + " column of an unknown step");
      return { name: text(c[0], what + " column"), step: c[1], sign: c[2], total: whole(totals[i], what + " total") };
    });
    need(totals.length === columns.length, what + " totals");
    function order(r) {
      var o = {};
      need(list(r, what + " order").length === ORDER.length, what + " order");
      ORDER.forEach(function (k, i) { o[k] = r[i]; });
      ["number", "status", "why", "note"].forEach(function (k) { text(o[k], what + " " + k); });
      ORDER.slice(3, 12).forEach(function (k) { whole(o[k], what + " " + k); });
      need(o.number && isDay(o.day) && o.day.slice(0, 7) === m.month, what + " order of another month");
      need(list(o.amounts, what + " amounts").length === columns.length, what + " amounts");
      o.amounts.forEach(function (n) { whole(n, what + " amount"); });
      ["fees", "affiliate", "shipping", "other"].forEach(function (k) {
        need(columns.reduce(function (n, c, i) { return c.step === k ? n - o.amounts[i] * c.sign : n; }, 0) === o[k], what + " columns do not add up to an order's " + k);
      });
      need(o.payout + sum(CHARGES, function (k) { return o[k]; }) === o.sale && o.sale + o.difference === o.net_sale, what + " steps of an order do not add up");
      need(!o.why === !o.difference, what + " difference without its reason");
      need(o.payout === payoutOf(m.platform, columns, o.amounts), what + " payout is not the one in the columns");
      return o;
    }
    var orders = list(m.orders, what + " orders").map(order), twice = list(m.twice, what + " twice").map(order), seen = {};
    orders.forEach(function (o) { need(!has(seen, o.number), what + " order twice"); seen[o.number] = 1; });
    twice.forEach(function (o) { need(has(seen, o.number), what + " second row without its first"); });
    columns.forEach(function (c, i) { need(sum(orders.concat(twice), function (o) { return o.amounts[i]; }) === c.total, what + " orders do not add up to a column"); });
    // The steps lead from one total to the next, and each is the sum of its orders.
    var at = 0, steps = list(m.steps, what + " steps").map(function (s) {
      whole(s.cents, what + " step"); text(s.step, what + " step"); text(s.says, what + " step");
      if (s.total) need(at === s.cents, what + " steps do not add up");
      at = s.total ? s.cents : at + s.cents;
      var rows = s.step === "payout" ? orders.concat(twice) : s.step === "twice" ? twice : ORDER.indexOf(s.step) >= 3 ? orders : null;
      if (rows) {
        var key = s.step === "twice" ? "payout" : s.step, mine = rows.filter(function (o) { return o[key] && (key !== "difference" || o.why === s.says); });
        need(mine.length === s.orders && sum(mine, function (o) { return o[key]; }) * (s.step === "twice" ? -1 : 1) === s.cents, what + " orders do not add up to a step");
      } else need(s.step === "gst" || s.step === "net_sales", what + " unknown step");
      return { step: s.step, cents: s.cents };
    });
    var one = function (k) { return steps.filter(function (s) { return s.step === k; })[0]; };
    ["payout", "sale", "net_sale", "gst", "net_sales"].forEach(function (k) { need(one(k), what + " without " + k); });
    need(steps[steps.length - 1].step === "net_sales" && at === above.figure.cents + above.figure.changed, what + " is not the month's net sales");
    return { month: m.month, platform: m.platform, steps: steps, orders: orders };
  }
  var payments = { read: reader("payment_reports", function (b, net) {
    head(b, ORDER);
    var names = namer(net), months = list(b.months, "months").map(function (m) { return readPayments(m, names.above(m)); });
    var missing = list(b.months_missing, "missing months").map(function (m) { names.above(m); return { month: m.month, platform: m.platform, source: m.source || "", why: m.source ? text(m.why, "missing month") : "" }; });
    names.all();
    return { gst: b.gst_percent, months: months, missing: missing };
  }), line: function (got, ref) {
    return got.why === "absent" ? "SiteGiant's fee lines are not in the weekly file yet." : got.why ? "SiteGiant's fee lines could not be used, because they do not add up. The figures of the Hub are not affected. Reference: " + ref + "." : "";
  } };

  // ---- The steps from the order export, checked.
  function known(v, what) { return v === null ? null : whole(v, what); }
  function readList(l, what) {
    var out = {};
    RETURNS.forEach(function (k) {
      var x = l && l[k];
      need(x, what + " return list");
      out[k] = { returns: whole(x.returns, what + " returns"), rows: whole(x.rows, what + " return rows"), once: known(x.each_once, what + " returns"), column: known(x.column, what + " return column") };
      need((out[k].once === null) === (out[k].column === null), what + " return list");
    });
    return out;
  }
  function readExport(m, above) {
    var what = m.month + " " + m.platform, seen = {}, ex = m.order_export || {};
    var orders = list(m.orders, what + " orders").map(function (r) {
      var o = {};
      need(list(r, what + " order").length === COLUMNS.length, what + " order");
      COLUMNS.forEach(function (k, i) { o[k] = r[i]; });
      ["number", "status"].forEach(function (k) { text(o[k], what + " " + k); });
      need(o.number && isDay(o.day) && o.day.slice(0, 7) === m.month, what + " order of another month");
      need(!has(seen, o.number), what + " order twice"); seen[o.number] = 1;
      need(o.parts && typeof o.parts === "object", what + " parts");
      need(whole(o.total, what + " total") + sum(Object.keys(o.parts), function (k) { return whole(o.parts[k], what + " part"); }) === whole(o.net_sale, what + " net sale"), what + " steps of an order do not add up");
      return o;
    });
    // The steps lead from one total to the next, and each is the sum of its orders.
    var at = 0, names = {}, steps = list(m.steps, what + " steps").map(function (s, i) {
      text(s.step, what + " step"); text(s.says, what + " step"); text(s.unknown, what + " step");
      need(!has(names, s.step), what + " step twice"); names[s.step] = 1;
      need(s.cents === null ? s.unknown : whole(s.cents, what + " step") === s.cents, what + " step without its amount or a reason");
      need((ENDS.indexOf(s.step) >= 0) === (!!s.total || s.step === "gst"), what + " total");
      if (s.total && i) need(at === s.cents, what + " steps do not add up");
      at = s.total ? s.cents : at + (s.cents || 0);
      if (s.step === "orders" || s.step === "net_sale") need(sum(orders, function (o) { return s.step === "orders" ? o.total : o.net_sale; }) === s.cents, what + " orders do not add up to a step");
      else if (!s.total && s.step !== "gst") {
        var mine = orders.filter(function (o) { return has(o.parts, s.step); });
        need(s.cents === null ? !mine.length : mine.length === s.orders && sum(mine, function (o) { return o.parts[s.step]; }) === s.cents, what + " orders do not add up to a step");
      }
      return { step: s.step, says: s.says, cents: s.cents, orders: s.orders, unknown: s.unknown };
    });
    need(steps.length > 3 && steps[0].step === "orders" && steps.slice(-3).map(function (s) { return s.step; }).join() === "net_sale,gst,net_sales", what + " steps");
    need(orders.every(function (o) { return Object.keys(o.parts).every(function (k) { return has(names, k) && ENDS.indexOf(k) < 0; }); }), what + " order with an unknown step");
    need(at === above.figure.cents + above.figure.changed, what + " is not the month's net sales");
    var back = readList(m.return_list, what), given = steps.filter(function (s) { return s.step === "returns"; })[0];
    need(back.given_back.once !== null && back.given_back.once === -(given ? given.cents : 0), what + " is not the return list");
    need(ex.read === true || text(ex.why, what + " order export"), what + " order export without a reason");
    return { month: m.month, platform: m.platform, why: ex.read ? "" : ex.why, list: back, steps: steps, orders: orders };
  }
  var exports_ = { read: reader("finance_exports", function (b, net) {
    head(b, COLUMNS);
    var names = namer(net), months = list(b.months, "months").map(function (m) { return readExport(m, names.above(m)); });
    var missing = list(b.months_missing, "missing months").map(function (m) { names.above(m); need(text(m.why, "missing month"), "a missing month without its reason"); return { month: m.month, platform: m.platform, source: m.source || "", why: m.why }; });
    names.all();
    return { months: months, missing: missing };
  }), line: function (got, ref) { return got.why === "refused" ? "The steps from SiteGiant's order export could not be used, because they do not add up. The figures of the Hub are not affected. Reference: " + ref + "." : ""; } };

  // ---- From the payout to the margin of the Hub's other pages, without GST.
  function margin(data, sel) {
    var sg = sel.sg, home = sel.market && sel.market.months.filter(function (m) { return m.month === sel.month; })[0];
    var cents = function (n) { return Math.round((n || 0) * 100); }, feesOf = function (l) { return sum(["commission", "payment", "programme", "shipping", "affiliate", "other"], function (f) { return l[f]; }); };
    return data.months.filter(mine(sel)).map(function (p) {
      var f = { net: 0, cost: 0, fees: 0, newNet: 0, newFees: 0, late: 0, gap: 0 }, known = {}, odd = [];
      if (!sg || !sg.on || !home) return { platform: p.platform, why: sg && sg.on ? "sales" : "off", odd: odd };
      if (!sg.months.some(function (m) { return m.month === sel.month && m.platform === p.platform; })) return { platform: p.platform, why: "month", odd: odd };
      sg.orders.forEach(function (o) {
        if (o.platform !== p.platform || o.day.slice(0, 7) !== sel.month) return;
        if (o.source === SITE) {
          known[o.number] = o;
          o.lines.forEach(function (l) { f.net += l.net; f.cost += l.cost || 0; f.fees += feesOf(l); });
          return;
        }
        // SiteGiant has no amounts for it yet, or does not have it at all: AutoCount's documents, up to the last finished day.
        flat(o.feed.map(function (x) { return x.documents; })).forEach(function (d) {
          if (d.date > sg.days.data_to) return;
          f.newNet += sum(d.products, function (x) { return cents(x[3]); }) + sum(d.discounts, function (x) { return cents(x[1]); });
          f.newFees += sum(d.fees, function (x) { return cents(x[1]); });
          f.cost += sum(d.products, function (x) { return cents(x[4]); });
        });
      });
      // Where our fees of an order are not the report's, the order says why. One of a day that is not over yet does not count here.
      p.orders.forEach(function (o) {
        var our = known[o.number], late = o.day > sg.days.data_to, gap = sum(CHARGES, function (x) { return o[x]; }) - (our ? sum(our.lines, function (l) { return feesOf(l.gst); }) : 0);
        if (late) f.late++;
        f.gap += gap;
        if (gap && !late && !o.why && !(our && !our.lines.length)) odd.push({ number: o.number, day: o.day, cents: gap });
      });
      var it = home.platforms[p.platform], sales = f.net + f.newNet, net = p.steps[p.steps.length - 1].cents, charges = minus(sum(p.orders, function (o) { return sum(CHARGES, function (x) { return o[x]; }); }));
      var gst = minus(f.fees) - charges - f.gap;      // what is left, so it has to be the GST
      var same = !!it && cents(it.sales) === sales && cents(it.cost) === f.cost && cents(it.fees) === f.newFees - f.fees && cents(it.profit_after_fees) === sales - f.cost - f.fees + f.newFees &&
        (f.late || f.net === net) && Math.abs(gst - (charges + f.gap) * (100 / (100 + data.gst) - 1)) <= ROUNDING + f.late;
      return { platform: p.platform, why: same ? "" : "differs", odd: odd };
    });
  }

  // ---- What the Checks page says.
  /* What changed after it was Confirmed, each change once: every order, each day whose change its orders do not explain, and the month when its
   * orders and days do not explain it. An order that turned up late is named itself: it was Confirmed at 0. A day, or the month, is named when
   * an order went back to the amount that it was Confirmed at: that order has no change left, and the day does. A month can be Provisional and
   * hold such orders and days. */
  function changesOf(m) {
    var row = function (what, number, day, f) { return { platform: m.platform, what: what, order_id: number, date: day, was: f.cents / 100, change: f.changed / 100 }; };
    var real = function (x) { return Math.abs(x.figure.changed) > CENT; }, orders = m.orders.filter(real);
    var left = function (x, parts) { return real(x) && Math.abs(x.figure.changed - sum(parts, function (p) { return p.figure.changed; })) > Math.max(CENT, (parts.length + 1) / 2); };      // each is rounded by itself
    var days = m.days.filter(function (d) { return left(d, orders.filter(function (o) { return o.day === d.day; })); });
    // A day that is named has the change of its orders in it, so they do not count beside it.
    var parts = days.concat(orders.filter(function (o) { return !days.some(function (d) { return d.day === o.day; }); }));
    return (left(m, parts) ? [row("Month", "", "", m.figure)] : []).concat(orders.map(function (o) { return row("Order", o.number, o.day, o.figure); }), days.map(function (d) { return row("Day", "", d.day, d.figure); }));
  }
  function anyConfirmed(m) { return [m].concat(m.days, m.orders).some(function (x) { return x.figure.status === "Confirmed"; }); }
  // What the weekly file does not have, in one calm line: a new month waits for the next weekly run, and that is no trouble.
  function notYet(p, sel, picked) {
    if (!p.net) return "Not compared: SiteGiant's weekly file could not be loaded.";
    var without = picked.filter(function (x) { return !p.net.months.some(function (m) { return m.month === sel.month && m.platform === x; }); }), said = [];
    if (without.length) {
      var first = p.net.months.filter(function (m) { return without.indexOf(m.platform) >= 0; }).map(function (m) { return m.month; }).sort()[0], one = without.length < MARKET.length ? without[0] : "";
      said.push(first && sel.month < first ? "Not compared: SiteGiant's weekly file starts with " + monthLabel(first) + (one ? " for " + one : "") + "." : "Not compared yet: SiteGiant's weekly file does not have " + (one ? one + " for " : "") + "this month.");
    }
    if (without.length < picked.length) {
      if (absent(p.payments)) said.push("The payout is not compared yet: SiteGiant's weekly file does not have the fee lines.");
      if (absent(p.exports)) said.push("The order export is not compared yet: SiteGiant's weekly file does not have it.");
    }
    return said.join(" ");
  }
  function refused(part) { return !!part && !part.data && /Reference/.test(part.line); }
  function absent(part) { return !part || !part.data && !refused(part); }
  function checks(p, sel) {
    var pay = p.payments || {}, ex = p.exports || {}, label = monthLabel(sel.month), here = mine(sel), dollars = function (n) { return n / 100; };
    var picked = MARKET.filter(function (x) { return !sel.platform || sel.platform === "all" || sel.platform === x; }), held = (p.net ? p.net.months : []).filter(here), yet = notYet(p, sel, picked);
    var no = [], orders = [], steps = [], gone = [], ways = pay.data ? margin(pay.data, Object.assign({ sg: p.sg, market: p.market }, sel)) : [];
    var of = function (list, platform, what) { list.push({ platform: platform, what: what }); };
    if (held.length) [[pay, no], [ex, steps]].forEach(function (x) { if (refused(x[0])) of(x[1], "Shopee and Lazada", x[0].line); });
    ways.forEach(function (w) {
      if (w.why === "differs") of(no, w.platform, "The payout, less fees and cost, does not lead to the margin of " + label + " on Home.");
      else if (w.why) of(gone, w.platform, "The payout is not compared with the other pages: " + MARGIN_OFF[w.why] + ".");
      w.odd.forEach(function (o) { orders.push({ platform: w.platform, order_id: o.number, date: o.day, amount: dollars(o.cents) }); });
    });
    if (pay.data) pay.data.missing.filter(here).forEach(function (m) { of(gone, m.platform, m.why ? dot(m.why) : "SiteGiant's payment report of " + label + " is not here yet."); });
    if (ex.data) {
      ex.data.missing.filter(here).forEach(function (m) { if (!m.source || !pay.data) of(gone, m.platform, "The order export is not compared: " + dot(m.why)); });
      ex.data.months.filter(here).forEach(function (m) {
        m.orders.forEach(function (o) { if (has(o.parts, "not_explained")) steps.push({ platform: m.platform, order_id: o.number, date: o.day, amount: dollars(o.parts.not_explained), what: "No reason found" }); });
        if (!m.why) unknownSteps(m).forEach(function (s) { of(gone, m.platform, capital(s.says).replace(/[.:]+$/, "") + ": not fully known. " + capital(dot(s.unknown))); });
        if (RETURNS.some(function (k) { return m.list[k].once === null; })) of(gone, m.platform, "A refund or a day on SiteGiant's return list cannot be read.");
        if (m.why) of(gone, m.platform, "The order export is not used: " + dot(m.why) + " The steps start from the payment report.");
      });
    }
    var who = ["platform", "Platform"], what = ["what", "What"], order = [who, ["order_id", "Order"], ["date", "Date"]];
    // Clear is only what was compared for each platform that is picked. What was not has its words in notCompared or in notYet.
    var each = function (test) { return picked.length > 0 && picked.every(test); }, on = function (list, x) { return list.filter(function (m) { return m.platform === x; })[0]; };
    var paid = each(function (x) { var w = on(ways, x); return !!w && (!w.why || w.why === "differs"); });
    var done = { payout: paid, oddFees: paid, export: !!ex.data && each(function (x) { var m = on(ex.data.months.filter(here), x); return !!m && !m.why && !unknownSteps(m).length; }),
      moved: each(function (x) { return !!on(held, x); }) && held.some(anyConfirmed) };
    return [
      { key: "payout", title: "Payout that does not lead to our net sales and margin", level: "warn", noun: ["platform", "platforms"], help: "SiteGiant's payout, with its fees, must lead to the sales and the margin on Home, to the cent.", cols: [who, what], rows: no },
      { key: "oddFees", title: "Fees that differ from SiteGiant's payment report", level: "warn", noun: ["order", "orders"], help: "The Hub has other fees for these orders than the report, and no reason is given. S$ with GST.", cols: order.concat([["amount", "Difference", 1]]), rows: orders },
      { key: "export", title: "Order export that does not lead to our net sales", level: "warn", noun: ["order", "orders"], help: "The orders of SiteGiant's export, less what was cancelled or given back, must lead to our net sales. These have no reason. S$ with GST.", cols: order.concat([["amount", "Difference", 1], what]), rows: steps },
      { key: "moved", title: "Net sales that changed after they were Confirmed", level: "crit", noun: ["change", "changes"], help: "An order, a day or the month that was Confirmed is now another amount, so a figure that was used before may differ. Each change is said once: a day or the month is listed only when its orders do not explain it. The figures of the Hub have the change. S$ without GST.", cols: [who, what, order[1], order[2], ["was", "When Confirmed", 1], ["change", "Changed since", 1]], rows: Array.prototype.concat.apply([], held.map(changesOf)) },
      { key: "notCompared", title: "Payout or order export not compared", level: "idle", noun: ["line", "lines"], help: "A report that is not here yet, or a part of it that cannot be read. The figures of the Hub are not affected.", cols: [who, what], rows: gone },
      { key: "notYet", title: "Payout, order export and Confirmed net sales", level: "idle", word: "Not compared", says: yet, cols: [], rows: [] }
    ].filter(function (c) { return c.rows.length || c.says || done[c.key]; });
  }
  // Steps of the order export whose amount is not known, or only in part.
  function unknownSteps(m) { return m.steps.filter(function (s) { return s.unknown; }); }

  function trouble(list) { return list.filter(function (c) { return c.level !== "idle" && c.rows.length; }); }
  function mark(check, list) {
    var bad = trouble(list), at = {};
    if (!check || !bad.length) return check;
    bad.forEach(function (c) { c.rows.forEach(function (r) { at[r.platform] = 1; }); });
    if (check.toCheck) at[check.openOn] = 1;
    at = Object.keys(at);
    return Object.assign({}, check, { toCheck: check.toCheck + bad.length, openOn: at.length === 1 && at[0] !== "Shopee and Lazada" ? at[0] : "all" });
  }
  function told(list) {
    return list.map(function (c) {
      var by = {}, words = c.rows.filter(function (r) { return !r.order_id; });
      c.rows.forEach(function (r) { if (r.order_id) by[r.platform] = (by[r.platform] || 0) + 1; });
      if (c.says) return { check: c.title, state: "noted", lines: [{ what: c.says }], orders: [] };
      return { check: c.title, state: !c.rows.length ? "nothing found" : c.level === "idle" ? "noted" : "to check", lines: words, orders: Object.keys(by).map(function (p) { return { platform: p, orders: by[p] }; }) };
    });
  }

  return { payments: payments, exports: exports_, margin: margin, checks: checks, mark: mark, told: told, MARGIN_OFF: MARGIN_OFF };
});
