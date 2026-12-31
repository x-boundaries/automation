/* XB Performance Hub: SiteGiant's payment reports, from its payout to our net sales and margin (#520 row 96).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this file unchanged.
 * tests/test_hub_payments.py runs it with Node on files written by the monthly tool and on made-up ones.
 *
 * It reads the key `payment_reports` of marketplace_net_sales.json (docs/marketplace_returns.md, "The payment reports line by
 * line"): every money column of SiteGiant's two reports per order, and the steps to our net sales. Money is in cents with GST.
 * SiteGiant's lines are never corrected here. The steps after net sales are the Hub's own (XBHubMarketplace.shared and
 * XBHubFigures), and the margin shows only when it is Home's to the cent.
 *
 * read(raw, net) -> { data, why, detail }: raw = the file, net = XBHubMarketplace.parse(raw). why: "" read, "absent" (a file from
 *   before the key), "refused" (it does not add up: refused as a whole, detail says where, without an order number).
 * line(read, ref) -> the one line a page without the data shows, "" with it.
 * view(data, { month, platform, sg, market }) -> what the page shows of a month: { parts, missing, lines, margin, ... }.
 *   sg = the answer of shared(), market = the feed with the page's figures; without them there is no margin.
 *   A line: { key, title, means, total, unit, cells, orders, behind, lines }; cells, orders and behind have one place per platform.
 * html(view, { tab, open, query }, ui), ui = the page's own small helpers { esc, tbar, isAll, allBtn, search, guide }; press(open, key), file(view) -> sheets for XBHubTables.sheet, snapshot(view) for Ask Claude.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_fees.js") : root.XBHubFees);
  if (node) module.exports = api;
  else root.XBHubPayments = api;
})(typeof self !== "undefined" ? self : this, function (FE) {
  "use strict";
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var ORDER = ["number", "day", "status", "payout", "fees", "affiliate", "shipping", "other", "unpaid_shipping", "sale", "difference", "net_sale", "why", "note", "amounts"];
  var CHARGES = ["fees", "affiliate", "shipping", "other", "unpaid_shipping"], SITE = "SiteGiant", LATEST = 10;
  var ROUNDING = 5;      // cents that a month's GST may be off, because a month is rounded from its exact amounts
  // What a column of SiteGiant's report counts as.
  var FEE = FE.KINDS, KINDS = { fees: "Fees", affiliate: FEE.affiliate.name, shipping: FEE.shipping.name, other: "Adjustments and claims", sale: "Sale", refund: "Refund, part of the sale", rebate: "Rebate, part of the sale", payout: "The payout", information: "For information, in no sum" };
  // Every line's name and, where the name is not enough, what it means.
  var WORDS = {
    payout: ["Payout in SiteGiant's report"], charges: ["Fees and shipping, taken off before the payout"],
    fees: ["Fees", FEE.commission.name + ", " + FEE.payment.name.toLowerCase() + ", " + FEE.programme.name.toLowerCase() + ", and Lazada's small fees."], affiliate: [FEE.affiliate.name, FEE.affiliate.says],
    shipping: [FEE.shipping.name, FEE.shipping.says],
    other: ["Adjustments and claims", "Corrections, claims and handling fees. Affiliate commission that Shopee took later is in here too."],
    unpaid_shipping: ["Buyer's shipping that nobody paid out", "The report shows it on orders without a sale, or without their amounts yet. It is in the shipping above, so it goes back out here."],
    twice: ["Orders that the report has twice", "SiteGiant's totals count both rows. We count one."],
    sale: ["Sale in SiteGiant's report"], counted: ["What we count in another way"], net_sale: ["Net sales with GST"], gst: ["GST"], net_sales: ["Net sales"],
    later: ["Orders of a day that is not over yet", "The Hub counts finished days only."],
    wait: ["Orders that SiteGiant has no payout for yet", "SiteGiant has the order, but not its payout and fees. Until then AutoCount's sale and fees count."],
    "new": ["New orders that only AutoCount has yet", "SiteGiant's report does not have them yet. Until it does, AutoCount's sale and fees count."],
    hub_fees: ["Fees and shipping, without GST"], report_fees: ["Fees and shipping in SiteGiant's report", "The same amount as above, with GST."], fee_gst: ["GST on them"],
    new_fees: [FEE.fresh.name, "Of orders without a payout. From AutoCount, until SiteGiant has them."], cost: ["Cost of the goods"], profit: ["Profit after fees"], margin: ["Margin after fees"]
  };
  // Why we count an order in another way: how the file's reason starts, our title, what it means for the sale, and what for the fees.
  var FEES_TOO = "The percentage fees on the refunded part come off too.";
  var REASONS = [
    ["refund only on the return list", "Refunds after the payout", "The refund came after the payout. SiteGiant's report still has the whole sale.", FEES_TOO],
    ["taken back by Shopee, not shown in SiteGiant", "Taken back by Shopee only", "Only Shopee's own files show it. SiteGiant's report does not.", FEES_TOO],
    ["refund that SiteGiant has as an adjustment", "Refunds booked as an adjustment", "SiteGiant took the refund off the payout as an adjustment, so its sale is still too high.", "The refund is not a fee, so its adjustment comes out here. " + FEES_TOO],
    ["the order came back whole", "Orders that came back whole", "Lazada takes a return back in steps, and its report still holds a part of it.", FEES_TOO],
    ["no amounts in SiteGiant's report", "Orders without amounts in SiteGiant", "SiteGiant never got their amounts, so AutoCount's net sale is used.", "SiteGiant never got their fees, so AutoCount's are used."]
  ];
  var NO_GOODS = ["Paid for orders without goods", "For example a lost parcel. The money belongs to no item, so it is not in the margin."], NO_REASON = ["No reason found", "Tell the owner of the Hub: these orders have other fees here than in SiteGiant's report."];
  var MARGIN_OFF = { off: "SiteGiant's figures per item are not in use", month: "SiteGiant's figures per item do not have this month", differs: "it does not agree with Home to the cent" };

  // Shopee shows what it charges as a plus, and a refund with its minus. Only the first kind needs a word.
  var AS_A_PLUS = "shown as a plus, comes off", NO_MINUS = "Columns marked \"" + AS_A_PLUS + "\" have no minus in Shopee's report. All others have their own sign.";
  function counts(c) { return KINDS[c.step] + (c.sign < 0 ? ", " + AS_A_PLUS : ""); }
  var NOTE_GST = "amounts without GST, unless it says so", NO_PAYOUT = "SiteGiant has no payout for it yet";

  function bad(msg) { var e = new Error(msg); e.code = "payments_unreadable"; return e; }
  function need(ok, msg) { if (!ok) throw bad(msg); }
  function whole(v, what) { need(typeof v === "number" && isFinite(v) && Math.round(v) === v, what + " is not whole"); return v; }
  function text(v, what) { need(typeof v === "string", what + " is not text"); return v; }
  function list(v, what) { need(Array.isArray(v), what + " missing"); return v; }
  function sum(rows, of) { return rows.reduce(function (n, r) { return n + of(r); }, 0); }
  function flat(lists) { return Array.prototype.concat.apply([], lists); }
  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  function monthLabel(ym) { return MONTHS[+ym.slice(5, 7) - 1] + " " + ym.slice(0, 4); }
  function dayText(iso) { return +iso.slice(8) + " " + monthLabel(iso.slice(0, 7)); }
  function isDay(s) { return typeof s === "string" && /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/.test(s); }
  function minus(n) { return -n || 0; }

  // Lazada's report has no column for the payout: it is all its lines together. Shopee's is a column, which is not there while it is 0 for every order.
  function payoutOf(platform, columns, amounts) { return sum(columns.map(function (c, i) { return platform === "Lazada" || c.step === "payout" ? amounts[i] : 0; }), function (n) { return n; }); }
  // SiteGiant has an order before its payout. Until then there is nothing but vouchers for information and the buyer's shipping.
  function waits(columns, o) {
    return o.status !== "Cancelled" && !["payout", "fees", "affiliate", "other", "sale", "net_sale"].some(function (k) { return o[k]; }) &&
      columns.every(function (c, i) { return !o.amounts[i] || c.step === "information" || c.step === "shipping"; });
  }

  // ---- The file, checked.
  function readMonth(m, above) {
    var what = m.month + " " + m.platform;
    need(isDay(m.read_on), what + " read on");
    var totals = list(m.totals, what + " totals"), columns = list(m.columns, what + " columns").map(function (c, i) {
      need(has(KINDS, c[1]) && [1, 0, -1].indexOf(c[2]) >= 0, what + " column of an unknown step");
      return { name: text(c[0], what + " column"), step: c[1], sign: c[2], total: whole(totals[i], what + " total") };
    });
    need(totals.length === columns.length, what + " totals");
    function order(second) {
      return function (r) {
        var o = { second: second };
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
        o.waits = !second && waits(columns, o);
        return o;
      };
    }
    var orders = list(m.orders, what + " orders").map(order(false)), twice = list(m.twice, what + " twice").map(order(true)), seen = {};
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
      return { step: s.step, says: s.says, cents: s.cents };
    });
    var one = function (k) { return steps.filter(function (s) { return s.step === k; })[0]; };
    ["payout", "sale", "net_sale", "gst", "net_sales"].forEach(function (k) { need(one(k), what + " without " + k); });
    need(steps[steps.length - 1].step === "net_sales" && at === above.figure.cents + above.figure.changed, what + " is not the month's net sales");
    return { month: m.month, platform: m.platform, status: above.figure.status, changed: above.figure.changed, open: above.open, readOn: m.read_on, columns: columns, zero: list(m.without_amounts, what + " columns without amounts").map(function (c) { return text(c, what + " column"); }), steps: steps, orders: orders, twice: twice };
  }
  function readAll(b, net) {
    need(b.version === 1, "version " + b.version);
    need(typeof b.gst_percent === "number" && b.gst_percent >= 0 && b.gst_percent < 100, "GST missing");
    need(JSON.stringify(b.order_columns) === JSON.stringify(ORDER), "order columns");
    var left = list(b.not_included, "what is not included").map(function (t) { return text(t, "what is not included"); }), seen = {};
    need(left.length, "what is not included");
    function above(m) {
      var key = m.month + " " + m.platform, a = net.months.filter(function (x) { return x.month === m.month && x.platform === m.platform; })[0];
      need(a, key + " has no net sales"); need(!has(seen, key), key + " twice"); seen[key] = 1;
      return a;
    }
    var months = list(b.months, "months").map(function (m) { return readMonth(m, above(m)); });
    var missing = list(b.months_missing, "missing months").map(function (m) { above(m); return { month: m.month, platform: m.platform, source: m.source || "", why: m.source ? text(m.why, "missing month") : "" }; });
    need(net.months.every(function (m) { return has(seen, m.month + " " + m.platform); }), "a month is not named");
    return { gst: b.gst_percent, notIncluded: left, months: months, missing: missing };
  }
  function read(raw, net) {
    if (raw.payment_reports === undefined || raw.payment_reports === null) return { data: null, why: "absent", detail: "" };
    try { return { data: readAll(raw.payment_reports, net), why: "", detail: "" }; }
    catch (e) { return { data: null, why: "refused", detail: e.code ? e.message : "not in the agreed shape" }; }
  }
  function line(got, ref) {
    return got.why === "absent" ? "SiteGiant's fee lines are not in the weekly file yet." :
      got.why ? "SiteGiant's fee lines could not be used, because they do not add up. The figures here are not affected. Reference: " + ref + "." : "";
  }

  // ---- A month, as the page shows it.
  function capital(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
  function reasonWords(says, fees) {
    var r = REASONS.filter(function (x) { return says.indexOf(x[0]) === 0; })[0];
    return r ? [r[1], r[fees ? 3 : 2]] : [capital(says), ""];
  }
  function goneOf(missing, sel) { return missing.filter(function (m) { return !sel.platform || sel.platform === "all" || m.platform === sel.platform; }); }
  /* view(): the lines are built from each platform's own steps. A line that a platform does not have has null in its place. */
  function view(data, sel) {
    var mine = function (m) { return m.month === sel.month && (!sel.platform || sel.platform === "all" || m.platform === sel.platform); };
    var rank = function (a, b) { return a.platform < b.platform ? 1 : -1; };      // Shopee before Lazada, as on every page
    var parts = data.months.filter(mine).sort(rank), n = parts.length, v = { month: sel.month, label: monthLabel(sel.month), gst: data.gst, notIncluded: data.notIncluded, parts: parts, readOn: n ? dayText(parts.map(function (p) { return p.readOn; }).sort()[0]) : "", missing: data.missing.filter(mine).sort(rank).map(function (m) { return m.platform; }), whys: data.missing.filter(mine).sort(rank).filter(function (m) { return m.source; }).map(function (m) { return m.platform + ": " + m.why + "."; }), gone: goneOf(data.missing, sel).sort(function (a, b) { return a.month < b.month ? -1 : a.month > b.month ? 1 : rank(a, b); }), lines: [], noCost: 0, margin: { on: false, why: "off" } };
    function make(key, words, more) { return Object.assign({ key: key, title: words[0], means: words[1] || "", total: false, unit: "money", cells: parts.map(function () { return null; }), orders: parts.map(function () { return 0; }), behind: null, lines: null }, more); }
    function add(l) { v.lines.push(l); return l; }
    // rows: [{ order, cents }] per platform. A line of nothing on every platform is left out by kept().
    function ofOrders(key, words, rowsOf, more) {
      var behind = parts.map(rowsOf);
      return make(key, words, Object.assign({ behind: behind, orders: behind.map(function (b) { return b.length; }), cells: behind.map(function (b) { return b.length ? sum(b, function (x) { return x.cents; }) : null; }) }, more));
    }
    function by(field, sign, from) { return function (p) { return (from ? from(p) : p.orders).filter(function (o) { return o[field]; }).map(function (o) { return { order: o, cents: o[field] * sign }; }); }; }
    function kept(lines) { return lines.filter(function (l) { return l.cells.some(function (c) { return c !== null; }); }); }
    // One line for each reason, in the order in which the platforms' steps have them. rowsOf(part) -> [{ says, order, cents }].
    function perReason(prefix, all, words) {
      var says = flat(all).map(function (x) { return x.says; }).filter(function (s, i, a) { return a.indexOf(s) === i; });
      return says.map(function (s) { return ofOrders(prefix + "|" + s, words(s), function (p) { return all[parts.indexOf(p)].filter(function (x) { return x.says === s; }); }); });
    }
    function group(key, lines, more) {
      return make(key, WORDS[key], Object.assign({ lines: lines, cells: parts.map(function (p, i) { return sum(lines, function (l) { return l.cells[i] || 0; }); }), orders: parts.map(function () { return null; }) }, more));
    }
    function stepOf(p, k) { return p.steps.filter(function (s) { return s.step === k; })[0].cents; }
    function total(key, field) { add(ofOrders(key, WORDS[key], by(field, 1), { total: true })).cells = parts.map(function (p) { return stepOf(p, field); }); }
    if (!n) return v;

    add(ofOrders("payout", WORDS.payout, by("payout", 1, function (p) { return p.orders.concat(p.twice); }))).cells = parts.map(function (p) { return stepOf(p, "payout"); });
    add(group("charges", kept(CHARGES.map(function (k) {
      return ofOrders("charges|" + k, WORDS[k], by(k, 1), { made: parts.map(function (p) { return p.columns.filter(function (c) { return c.step === k; }); }) });
    }))));
    kept([ofOrders("twice", WORDS.twice, by("payout", -1, function (p) { return p.twice; }))]).forEach(add);
    total("sale", "sale");
    var counted = perReason("counted", parts.map(function (p) { return p.orders.filter(function (o) { return o.difference; }).map(function (o) { return { says: o.why, order: o, cents: o.difference }; }); }), reasonWords);
    if (counted.length) add(group("counted", counted));
    total("net_sale", "net_sale");
    add(make("gst", WORDS.gst, { orders: parts.map(function () { return null; }), cells: parts.map(function (p) { return stepOf(p, "gst"); }) }));
    add(make("net_sales", WORDS.net_sales, { total: true, orders: parts.map(function () { return null; }), cells: parts.map(function (p) { return stepOf(p, "net_sales"); }) }));
    toMargin(v, sel, data.months, { make: make, add: add, group: group, kept: kept, ofOrders: ofOrders, perReason: perReason });
    return v;
  }

  // ---- From net sales to the margin of the Hub's other pages, without GST.
  // reports = every month of the file: an invoice can be of the month after its order.
  function toMargin(v, sel, reports, k) {
    var sg = sel.sg, parts = v.parts, month = sel.market && sel.market.months.filter(function (m) { return m.month === sel.month; })[0], start = v.lines.length;
    if (!sg || !sg.on || !month) return;
    if (!parts.every(function (p) { return sg.months.some(function (m) { return m.month === sel.month && m.platform === p.platform; }); })) { v.margin.why = "month"; return; }
    var c = function (n) { return Math.round((n || 0) * 100); }, feesOf = function (l) { return sum(["commission", "payment", "programme", "shipping", "affiliate", "other"], function (f) { return l[f]; }); };
    var figures = parts.map(function (p) {
      var f = { net: 0, cost: 0, fees: 0, newNet: 0, newFees: 0, wait: [], fresh: [], freshFees: [], gaps: [], late: 0, noCost: 0 }, known = {}, listed = {};
      reports.forEach(function (r) { if (r.platform === p.platform) r.orders.forEach(function (o) { listed[o.number] = { month: r.month, order: o }; }); });
      sg.orders.forEach(function (o) {
        if (o.platform !== p.platform || o.day.slice(0, 7) !== sel.month) return;
        if (o.source === SITE) {
          known[o.number] = o;
          o.lines.forEach(function (l) { f.net += l.net; f.cost += l.cost || 0; f.fees += feesOf(l); if (l.cost === null) f.noCost += l.net; });
          return;
        }
        // SiteGiant has no amounts for it yet, or does not have it at all: AutoCount's documents, up to the last finished day.
        var net = 0, fees = 0;
        flat(o.feed.map(function (x) { return x.documents; })).forEach(function (d) {
          if (d.date > sg.days.data_to) return;
          net += sum(d.products, function (x) { return c(x[3]); }) + sum(d.discounts, function (x) { return c(x[1]); });
          fees += sum(d.fees, function (x) { return c(x[1]); });
          f.cost += sum(d.products, function (x) { return c(x[4]); });
          f.noCost += sum(d.products, function (x) { var one = c(x[3]) + c(x[5]); return c(x[4]) === 0 && one > 0 ? one : 0; });
        });
        var there = has(listed, o.number) ? listed[o.number] : null, short = there && there.month === sel.month ? there.order :
          { number: o.number, day: o.day, status: there ? there.order.status + ", in SiteGiant's report of " + monthLabel(there.month) : "Only in AutoCount", plain: true };
        f.newNet += net; f.newFees += fees;
        if (net) f[there ? "wait" : "fresh"].push({ order: short, cents: net });
        if (fees) f.freshFees.push({ order: short, cents: fees });
      });
      // Where our fees of an order are not the report's, the order says why.
      p.orders.forEach(function (o) {
        var our = known[o.number], late = o.day > sg.days.data_to, gap = sum(CHARGES, function (x) { return o[x]; }) - (our ? sum(our.lines, function (l) { return feesOf(l.gst); }) : 0);
        if (late) f.late++;
        if (gap) f.gaps.push({ says: late ? "later" : o.why || (our && !our.lines.length ? "goods" : "none"), order: o, cents: gap });
      });
      f.charges = minus(sum(p.orders, function (o) { return sum(CHARGES, function (x) { return o[x]; }); }));
      f.gst = minus(f.fees) - f.charges - sum(f.gaps, function (g) { return g.cents; });
      return f;
    });
    var each = function (of) { return parts.map(function (p, i) { return of(figures[i], i); }); }, none = each(function () { return null; }), or = function (n) { return n || null; };
    var net = v.lines[start - 1].cells, later = each(function (f, i) { return or(f.net - net[i]); });
    k.kept([k.make("later", WORDS.later, { cells: later, orders: none }), k.ofOrders("wait", WORDS.wait, function (p) { return figures[parts.indexOf(p)].wait; }), k.ofOrders("new", WORDS["new"], function (p) { return figures[parts.indexOf(p)].fresh; })]).forEach(k.add);
    k.add(k.group("hub_fees", k.kept([k.make("hub_fees|report", WORDS.report_fees, { cells: each(function (f) { return f.charges; }), orders: none })].concat(
      k.perReason("hub_fees", each(function (f) { return f.gaps; }), function (s) { return s === "later" ? WORDS.later : s === "goods" ? NO_GOODS : s === "none" ? NO_REASON : reasonWords(s, true); }),
      k.make("hub_fees|gst", WORDS.fee_gst, { cells: each(function (f) { return f.gst; }), orders: none }),
      k.ofOrders("hub_fees|new", WORDS.new_fees, function (p) { return figures[parts.indexOf(p)].freshFees; })))));
    k.add(k.make("cost", WORDS.cost, { cells: each(function (f) { return minus(f.cost); }), orders: none }));
    var sales = each(function (f) { return f.net + f.newNet; }), profit = each(function (f, i) { return sales[i] - f.cost - f.fees + f.newFees; });
    k.add(k.make("profit", WORDS.profit, { total: true, cells: profit, orders: none }));
    k.add(k.make("margin", WORDS.margin, { unit: "pct", cells: each(function (f, i) { return sales[i] > 0 ? profit[i] / sales[i] : null; }), orders: none }));
    var same = parts.every(function (p, i) {
      var home = month.platforms[p.platform], f = figures[i], den = 100 + v.gst;
      return c(home.sales) === sales[i] && c(home.cost) === f.cost && c(home.fees) === f.newFees - f.fees && c(home.profit_after_fees) === profit[i] && (f.late || !later[i]) &&
        // The GST line is what is left, so it has to be the GST.
        Math.abs(f.gst - (f.charges + sum(f.gaps, function (g) { return g.cents; })) * (100 / den - 1)) <= ROUNDING + f.late;
    });
    if (same) { v.margin = { on: true, why: "" }; v.noCost = sum(figures, function (f) { return f.noCost; }); }
    else { v.lines.length = start; v.margin.why = "differs"; }
  }

  // ---- On screen
  function money(c) { var s = Math.abs(c / 100).toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, ","); return (c < 0 ? "-" : "") + s; }
  // A line that is added or taken off has its sign; the first line, a total and a column of the report do not get a plus.
  function shown(l, cents, first) { return cents === null ? "-" : l.unit === "pct" ? (cents * 100).toFixed(1) + "%" : (cents > 0 && !l.total && !first ? "+" : "") + money(cents); }
  function many(n, word) { return n.toLocaleString("en-SG") + " " + word + (n === 1 ? "" : "s"); }
  function both(names) { return names.join(" and "); }
  function mark(on) { return '<span class="tw" data-xskip>' + (on ? "\u25be" : "\u25b8") + "</span> "; }
  function wide(n, html) { return '<tr class="opened"><td colspan="' + n + '" class="empty"><div class="inrow">' + html + "</div></td></tr>"; }
  function inner(key, name, ui) { return '<div class="scroll"><table class="in" data-dressed data-noexport data-tkey="' + key + '" aria-label="' + ui.esc(name) + '">'; }
  function press(open, key) { var out = Object.assign({}, open); if (out[key]) delete out[key]; else out[key] = true; return out; }
  // A row that opens: the whole row is the button, as on Items and brands.
  function row(key, on, cls, cells, ui) { return '<tr class="ord' + cls + '" data-pay="' + ui.esc(key) + '" tabindex="0" aria-expanded="' + on + '">' + cells + "</tr>"; }
  // Red is for a loss only: most lines here are taken off, and that is as it should be.
  function figure(s, loss) { return '<td class="n' + (loss ? " neg" : "") + '">' + s + "</td>"; }

  // One order with every amount of its own, then its way to our net sale.
  function card(p, o, ui) {
    var line_ = function (name, c, how, key) { return "<tr" + (key ? ' class="key"' : "") + '><th scope="row">' + ui.esc(name) + "</th>" + figure(money(c)) + '<td class="how">' + ui.esc(how || "") + "</td></tr>"; };
    var own = p.columns.map(function (c, i) { return { c: c, cents: o.amounts[i] }; }).filter(function (x) { return x.cents; });
    return (own.length ? inner("payOrder", "Columns of the order", ui) + "<tbody>" + own.map(function (x) { return line_(x.c.name, x.cents, counts(x.c)); }).join("") + "</tbody></table></div>" : o.waits ? "" : "<p>SiteGiant's report has no amount for this order.</p>") +
      (o.waits ? "<p>" + ui.esc(WORDS.wait[1]) + "</p>" : o.second ? "<p>The report has this order twice. This second row is not counted again.</p>" :
        inner("paySteps", "From its payout to our net sale", ui) + "<tbody>" + line_(WORDS.payout[0], o.payout) + CHARGES.filter(function (k) { return o[k]; }).map(function (k) { return line_(WORDS[k][0], o[k]); }).join("") + line_(WORDS.sale[0], o.sale, "", true) +
          (o.difference ? line_(reasonWords(o.why)[0], o.difference) : "") + line_("Net sale with GST", o.net_sale, "", true) + "</tbody></table></div>") +
      (o.note ? '<p class="muted small" data-raw>' + ui.esc(capital(o.note) + (/\d\.\d\d/.test(o.note) ? " (" + NOTE_GST + ")" : "")) + "</p>" : "");
  }
  // The orders behind a line, the largest first. at = the line's key; open = what a pressed order shows, card() when it is not given.
  function orderList(p, rows, at, head, sel, ui, open) {
    var id = "pay|" + at + "|" + p.platform, all = ui.isAll(id), sorted = rows.slice().sort(function (a, b) { return Math.abs(b.cents) - Math.abs(a.cents) || (a.order.day < b.order.day ? -1 : a.order.day > b.order.day ? 1 : 0); });
    return '<div><div class="tbar xb-title"><h4>' + ui.esc(p.platform + ": " + many(rows.length, "order")) + '</h4><div class="tbar-r">' + (rows.length > LATEST ? ui.allBtn(id, rows.length, "orders") : "") + "</div></div>" + inner("payOrders", p.platform + " orders", ui) +
      '<thead><tr><th data-nosort>Order</th><th class="n" data-nosort>' + ui.esc(head) + "</th></tr></thead><tbody>" + sorted.slice(0, all ? sorted.length : LATEST).map(function (x) {
        var o = x.order, key = "o|" + at + "|" + p.platform + "|" + o.number + (o.second ? "|2" : ""), on = !o.plain && !!sel.open[key];
        var cells = "<td data-raw>" + (o.plain ? "" : mark(on)) + ui.esc(o.number) + '<div class="muted small">' + ui.esc(dayText(o.day) + " \u00b7 " + o.status + (o.second ? " \u00b7 second row" : o.waits ? " \u00b7 no payout yet" : "")) + "</div></td>" + figure(money(x.cents));
        return o.plain ? "<tr>" + cells + "</tr>" : row(key, on, "", cells, ui) + (on ? wide(2, (open || card)(p, o, ui)) : "");
      }).join("") + "</tbody></table></div></div>";
  }
  function behindHtml(v, l, sel, ui) {
    return '<div class="xb-stack">' + v.parts.map(function (p, i) {
      if (!l.behind[i].length) return "";
      var made = l.made ? '<p class="small muted">' + ui.esc("Columns: " + l.made[i].map(function (c) { return c.name; }).join(", ") + ".") + "</p>" : "";
      return "<div>" + made + orderList(p, l.behind[i], l.key, "S$", sel, ui) + "</div>";
    }).join("") + "</div>";
  }
  function wayHtml(v, sel, ui) {
    var n = v.parts.length + 1, first = v.lines.map(function (l) { return l.key; });
    function draw(l, sub) {
      var can = !!l.lines || !!(l.behind && l.behind.some(function (b) { return b.length; })), on = can && !!sel.open[l.key];
      var cells = "<td>" + (can ? mark(on) : '<span class="tw"></span> ') + ui.esc(l.title) + (sub && l.means || !sub && on && l.means ? '<span class="under">' + ui.esc(l.means) + "</span>" : "") + "</td>" +
        l.cells.map(function (c) { return figure(shown(l, c, l.key === "payout"), (l.total || l.unit === "pct") && c < 0); }).join("");
      var cls = (l.total || l.unit === "pct" ? " sum" : "") + (sub ? " pstep" : "");
      return (can ? row(l.key, on, cls, cells, ui) : "<tr" + (cls ? ' class="' + cls.trim() + '"' : "") + ">" + cells + "</tr>") +
        (on ? l.lines ? l.lines.map(function (x) { return draw(x, true); }).join("") : wide(n, behindHtml(v, l, sel, ui)) : "");
    }
    var cut = first.indexOf("net_sales"), band = function (a, b) { return '<tr class="book"><td colspan="' + n + '">' + a + " <span>" + b + "</span></td></tr>"; };
    return ui.tbar("From payout to margin, " + v.label) + '<div class="scroll"><table id="netWay" class="pay" data-box="payGuide"><thead><tr><th data-nosort>Step</th>' + v.parts.map(function (p) { return '<th class="n" data-nosort>' + ui.esc(p.platform) + "</th>"; }).join("") + "</tr></thead><tbody>" +
      band("With GST", "as in SiteGiant's report, S$") + v.lines.slice(0, cut).map(function (l) { return draw(l); }).join("") + band("Without GST", "as on Home, S$") + v.lines.slice(cut).map(function (l) { return draw(l); }).join("") + "</tbody></table></div>" +
      (v.margin.on && !v.noCost ? "" : '<p class="facts" data-keep>' + ui.esc(v.margin.on ? noCost(v) : "The margin is not here: " + MARGIN_OFF[v.margin.why] + ".") + "</p>");
  }
  // SiteGiant changes the order of Lazada's columns from month to month, so those stand A to Z; Shopee's stand as in the report.
  function columnsOf(p) {
    var out = p.columns.map(function (c, i) { return Object.assign({ at: i }, c); });
    return p.platform === "Lazada" ? out.sort(function (a, b) { return a.name < b.name ? -1 : a.name > b.name ? 1 : 0; }) : out;
  }
  function allLines(p) { return p.platform !== "Lazada" ? null : sum(p.columns, function (c) { return c.total; }); }
  var ALL_LINES = "Payout, all lines together";
  function columnsHtml(v, sel, ui) {
    var q = String(sel.query || "").replace(/^[\s#]+/, "").trim().toLowerCase();      // SiteGiant writes a # before Lazada's order numbers
    var tables = v.parts.map(function (p) {
      var all = allLines(p), every = p.orders.concat(p.twice);
      return "<div>" + ui.tbar(p.platform + ", " + v.label) + '<div class="scroll"><table id="pay' + ui.esc(p.platform) + '" class="pay" data-tkey="payColumns" data-box="payGuide"><thead><tr><th data-nosort>Column in the report</th><th class="n" data-nosort>Total</th></tr></thead><tbody>' + columnsOf(p).map(function (c) {
        var key = "column|" + p.platform + "|" + c.name, on = !!sel.open[key];
        return row(key, on, "", "<td>" + mark(on) + ui.esc(c.name) + '<span class="under">' + ui.esc(counts(c)) + "</span></td>" + figure(money(c.total)), ui) +
          (on ? wide(2, orderList(p, every.filter(function (o) { return o.amounts[c.at]; }).map(function (o) { return { order: o, cents: o.amounts[c.at] }; }), key, "S$", sel, ui)) : "");
      }).join("") + (all === null ? "" : '<tr class="sum"><td><span class="tw"></span> ' + ALL_LINES + "</td>" + figure(money(all)) + "</tr>") + "</tbody></table></div>" +
        '<p class="note">' + ui.esc((p.platform === "Shopee" ? NO_MINUS : "A to Z, because the report puts them in another order every month.") + (p.zero.length ? " No amount this month: " + p.zero.join(", ") + "." : "")) + "</p></div>";
    }).join("");
    var found = v.parts.map(function (p) { return { part: p, rows: q ? p.orders.concat(p.twice).filter(function (o) { return o.number.toLowerCase().indexOf(q) >= 0; }).map(function (o) { return { order: o, cents: o.payout }; }) : [] }; }).filter(function (x) { return x.rows.length; });
    return '<div class="xb-stack">' + tables + "</div>" + '<h3 class="xb-title">One order</h3>' + ui.search(sel.query || "") +
      (!q ? "" : found.length ? '<div class="xb-stack">' + found.map(function (x) { return orderList(x.part, x.rows, "find", "Payout, S$", sel, ui); }).join("") + "</div>" : '<p class="empty">No order of ' + ui.esc(v.label) + " matches.</p>");
  }
  // The other months without lines, one after the other.
  function elsewhere(v) {
    var by = {};
    v.gone.forEach(function (m) { if (m.month !== v.month && !m.source) (by[m.month] = by[m.month] || []).push(m.platform); });
    var months = Object.keys(by).map(function (m) { return monthLabel(m) + " (" + both(by[m]) + ")"; });
    return months.length ? "Months without these lines yet: " + months.join(", ") + "." : "";
  }
  function noCost(v) { return v.noCost > 0 ? "No cost in AutoCount for S$" + money(v.noCost) + " of these sales, so the margin reads too high." : ""; }
  function monthSays(v) {
    return v.parts.map(function (p) {
      return p.platform + " is " + p.status + (p.changed ? ", and S$" + money(p.changed) + " of net sales changed after that. It is in these figures." : p.open ? ": " + many(p.open, "order") + " can still change." : ".");
    }).join(" ");
  }
  function gone(v) { return v.whys.length ? v.whys.join(" ") : "SiteGiant's lines of " + v.label + " are not here yet, for " + both(v.missing) + "."; }
  function notIn(v) { return ["The margin is before ads.", "SiteGiant does not have these costs, so they are in no line here: " + v.notIncluded.join(", ") + "."]; }
  function html(v, sel, ui) {
    var none = !v.parts.length, says = notIn(v);
    if (none && !v.missing.length) return '<p class="empty">No marketplace net sales for ' + ui.esc(v.label) + " in this file. Pick another month.</p>";
    return (v.missing.length ? '<p class="facts"><strong>' + ui.esc(gone(v)) + "</strong></p>" : "") + (none ? "" : '<p class="facts" data-keep>' + ui.esc(monthSays(v)) + "</p>" + (sel.tab === "columns" ? columnsHtml : wayHtml)(v, sel, ui) + '<p class="facts"><strong>' + says[0] + "</strong> " + ui.esc(says[1]) + "</p>") + (elsewhere(v) ? '<p class="note" data-keep>' + ui.esc(elsewhere(v)) + "</p>" : "") + (none ? "" : ui.guide());
  }

  // ---- The Excel file: every step open, every column, and every order with all its columns.
  function file(v) {
    var ps = v.parts, cell = function (l, c) { return c === null ? "" : l.unit === "pct" ? (c * 100).toFixed(1) + "%" : money(c); };
    var notes = [monthSays(v), notIn(v).join(" ")].concat(v.noCost ? [noCost(v)] : [], v.missing.length ? [gone(v)] : [], elsewhere(v) ? [elsewhere(v)] : [], ps.map(function (p) { return p.platform + ": SiteGiant's report as read on " + dayText(p.readOn) + "."; }));
    var way = { name: "Payout to margin", title: "From payout to margin, " + v.label, sub: ["S$. With GST down to Net sales with GST, without GST from Net sales on."], notes: notes,
      columns: [{ label: "Step" }].concat(ps.map(function (p) { return { label: p.platform, num: true }; }), ps.map(function (p) { return { label: p.platform + " orders", num: true }; }), [{ label: "What it is" }]),
      rows: flat(v.lines.map(function (l) { return [l].concat(l.lines || []); })).map(function (l) {
        return [(l.key.indexOf("|") >= 0 ? "of which: " : "") + l.title].concat(l.cells.map(function (c) { return cell(l, c); }), l.orders.map(function (n) { return n === null ? "" : String(n); }), [l.means]);
      }) };
    return ps.length ? [way].concat(ps.map(function (p) {
      var all = allLines(p);
      return { name: p.platform + " columns", title: p.platform + ", " + v.label, sub: ["S$ with GST, as in SiteGiant's payment report."], notes: p.platform === "Shopee" ? [NO_MINUS] : [], columns: [{ label: "Column in the report" }, { label: "Total", num: true }, { label: "Counts as" }],
        rows: columnsOf(p).map(function (c) { return [c.name, money(c.total), counts(c)]; }).concat(all === null ? [] : [[ALL_LINES, money(all), KINDS.payout]], p.zero.map(function (c) { return [c, money(0), "No amount this month"]; })) };
    }), ps.map(function (p) {
      var steps = ORDER.slice(3, 12), names = { payout: "Payout", sale: "Sale in SiteGiant's report", difference: "What we count in another way", net_sale: "Net sale with GST" };
      return { name: p.platform + " orders", title: p.platform + " orders, " + v.label, sub: ["S$ with GST. The report's own columns first, then the steps to our net sale."], notes: [],
        columns: [{ label: "Order" }, { label: "Day" }, { label: "Status" }].concat(p.columns.map(function (c) { return { label: c.name, num: true }; }), steps.map(function (k) { return { label: "Step: " + (names[k] || WORDS[k][0]), num: true }; }), [{ label: "Why" }, { label: "Note (" + NOTE_GST + ")" }]),
        rows: p.orders.concat(p.twice).map(function (o) { return [o.number, o.day, o.status].concat(o.amounts.map(money), steps.map(function (k) { return o.second ? "" : money(o[k]); }), [o.second ? WORDS.twice[0] : o.waits ? NO_PAYOUT : o.why, o.note]); }) };
    })) : [];
  }

  /* snapshot(view): the same month for Ask Claude, in dollars, without order numbers. */
  function snapshot(v) {
    var clean = function (l, i) { return l.unit === "pct" ? { line: l.title, ratio: l.cells[i] } : Object.assign({ line: l.title, sgd: l.cells[i] / 100 }, l.orders[i] ? { orders: l.orders[i] } : {}); };
    return { month: v.label, what: "SiteGiant's payment reports, with GST down to Net sales with GST, then without GST to the margin of the other pages.", margin_is_before: "ads", not_in_it: v.notIncluded, months_missing: v.gone.map(function (m) { return monthLabel(m.month) + " " + m.platform + (m.why ? ": " + m.why : ""); }),
      margin_note: !v.parts.length || v.margin.on ? noCost(v) : "The margin is not here: " + MARGIN_OFF[v.margin.why] + ".",
      platforms: v.parts.map(function (p, i) {
        return { platform: p.platform, status: p.status, orders_still_open: p.open, read_on: p.readOn, lines: v.lines.filter(function (l) { return l.cells[i] !== null; }).map(function (l) {
          return Object.assign(clean(l, i), l.lines ? { of_which: l.lines.filter(function (x) { return x.cells[i] !== null; }).map(function (x) { return clean(x, i); }) } : {});
        }), columns: p.columns.map(function (c) { return { column: c.name, total_sgd: c.total / 100, counts_as: counts(c) }; }), columns_without_amounts: p.zero };
      }) };
  }

  var TABS = [["way", "From payout to margin"], ["columns", "SiteGiant's columns"], ["sales", "By month, day and order"]];
  // For the page's other view of the same months (hub_exports.js): one look and one set of rules for both.
  var kit = { need: need, whole: whole, text: text, list: list, sum: sum, flat: flat, has: has, isDay: isDay, monthLabel: monthLabel, capital: capital, both: both, money: money, shown: shown, many: many, mark: mark, wide: wide, inner: inner, row: row, figure: figure, orderList: orderList, monthSays: monthSays, goneOf: goneOf };
  return { read: read, line: line, view: view, html: html, press: press, file: file, snapshot: snapshot, TABS: TABS, MARGIN_OFF: MARGIN_OFF, kit: kit };
});
