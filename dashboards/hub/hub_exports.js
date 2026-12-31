/* XB Performance Hub: from the two SiteGiant exports to our net sales (#520 row 96).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this file unchanged, after
 * hub_payments.js, whose tables, order list and checks it uses. tests/test_hub_exports.py runs it with Node on files written by
 * the monthly tool and on made-up ones.
 *
 * It reads the key `finance_exports` of marketplace_net_sales.json (docs/marketplace_returns.md, "From finance's two exports to
 * our net sales"): the total of SiteGiant's order export per month and platform, and every step from there to our net sales.
 * Money is in cents with GST. Nothing is worked out again here: the steps, their words and their orders are the file's own.
 * What the files do not know is "not known" with its reason, never 0.
 *
 * read(raw, net) -> { data, why, detail }: raw = the file, net = XBHubMarketplace.parse(raw). why: "" read, "absent" (a file from
 *   before the key), "refused" (it does not add up: refused as a whole, detail says where, without an order number).
 * line(read, ref) -> the line a page shows when the key was refused. A file without the key says nothing: the page looks as before.
 * tabs(pay, own) -> the tabs of the page: pay = XBHubPayments.TABS or null, own = this view has data. [] = no tabs to show.
 * tabOf(tabs, picked) -> the tab that is open.
 * view(data, { month, platform }) -> what the page shows of a month: { parts, missing, gone, lines, list }.
 *   A line: { key, title, says, reason, total, cells, orders, behind, lines }; cells, orders and behind have one place per platform.
 * html(view, { open, query }, ui), file(view) -> sheets for XBHubTables.sheet, snapshot(view) for Ask Claude. ui and press(): as in hub_payments.js.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory((node ? require("./hub_payments.js") : root.XBHubPayments).kit);
  if (node) module.exports = api;
  else root.XBHubExports = api;
})(typeof self !== "undefined" ? self : this, function (K) {
  "use strict";
  var need = K.need, whole = K.whole, text = K.text, list = K.list, sum = K.sum, flat = K.flat, has = K.has, money = K.money;
  var COLUMNS = ["number", "day", "status", "total", "net_sale", "parts"], ENDS = ["orders", "net_sale", "gst", "net_sales"], KINDS = ["given_back", "in_part", "not_given_back"];
  // A short name for each step. What it means is the file's own sentence, because it can differ from month to month.
  var STEPS = {
    returns: "Given back on the return list", only_on_list: "Returns of orders that no other file has", more_taken: "Taken back beyond the return list", less_taken: "Not taken back from us yet",
    in_part: "Returns given back in part", report_refund: "Refunds that only the payment report has", shopee_took: "Taken back by Shopee only",
    cancelled: "Cancelled orders", cancelled_items: "Cancelled items in other orders", lost: "Lost or damaged parcels", shipping: "Shipping that the buyer paid",
    platform_voucher: "Shopee's vouchers", rebate: "Rebates", co_fund: "Lazada's part of a discount",
    never_loaded: "Orders without amounts in SiteGiant", no_amounts: "Orders whose amounts are still to come", not_in_report: "Orders only in the order export", not_in_export: "Orders only in the payment report",
    not_explained: "No reason found", net_sale: "Net sales with GST", gst: "GST", net_sales: "Net sales"
  };
  // What the page shows first. A group with one step only is that step.
  var GROUPS = [
    ["returns", "Returns", ["returns", "only_on_list", "more_taken", "less_taken", "in_part", "report_refund", "shopee_took"]], ["cancelled", "Cancelled or lost", ["cancelled", "cancelled_items", "lost"]], ["shipping", "", ["shipping"]],
    ["discounts", "Discounts that the platforms pay us", ["platform_voucher", "rebate", "co_fund"]], ["other", "Orders that one file lacks", ["never_loaded", "no_amounts", "not_in_report", "not_in_export"]], ["not_explained", "", ["not_explained"]]
  ];
  var LIST = [["Refund column, added up", "Every row of the list, also returns that were not given back."], ["The same return on several rows", "The list repeats the refund of the whole return on every item."],
    ["Returns not given back", "Cancelled, refused, closed or not decided yet."], ["Returns given back in part", "The list does not say how much that is. See Returns above."], ["Given back, each return once", ""]];
  var NOT_KNOWN = "not known", NOT_READ = "Not known: a refund or a day on the list cannot be read.";
  var ONCE = "SiteGiant repeats the order total on every item row, so adding up that column gives more. An order of S$50.00 with three items adds up to S$150.00. Here each order counts once.";
  var EXAMPLE = "The export has every order, also those that were cancelled or sent back. Net sales count what stayed sold. Example with made-up numbers: orders of S$300.00, less S$60.00 cancelled and S$43.60 given back, plus S$5.00 that Lazada pays towards a discount, are net sales of S$201.40 with GST.";

  // ---- The file, checked.
  function known(v, what) { return v === null ? null : whole(v, what); }
  function readList(l, what) {
    var out = {};
    KINDS.forEach(function (k) {
      var x = l && l[k];
      need(x, what + " return list");
      out[k] = { returns: whole(x.returns, what + " returns"), rows: whole(x.rows, what + " return rows"), once: known(x.each_once, what + " returns"), column: known(x.column, what + " return column") };
      need((out[k].once === null) === (out[k].column === null), what + " return list");
    });
    return out;
  }
  function readMonth(m, above) {
    var what = m.month + " " + m.platform, seen = {}, ex = m.order_export || {};
    var orders = list(m.orders, what + " orders").map(function (r) {
      var o = {};
      need(list(r, what + " order").length === COLUMNS.length, what + " order");
      COLUMNS.forEach(function (k, i) { o[k] = r[i]; });
      ["number", "status"].forEach(function (k) { text(o[k], what + " " + k); });
      need(o.number && K.isDay(o.day) && o.day.slice(0, 7) === m.month, what + " order of another month");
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
    return { month: m.month, platform: m.platform, status: above.figure.status, changed: above.figure.changed, open: above.open, why: ex.read ? "" : ex.why, list: back, steps: steps, orders: orders };
  }
  function readAll(b, net) {
    need(b.version === 1, "version " + b.version);
    need(typeof b.gst_percent === "number" && b.gst_percent >= 0 && b.gst_percent < 100, "GST missing");
    need(JSON.stringify(b.order_columns) === JSON.stringify(COLUMNS), "order columns");
    var seen = {};
    function above(m) {
      var key = m.month + " " + m.platform, a = net.months.filter(function (x) { return x.month === m.month && x.platform === m.platform; })[0];
      need(a, key + " has no net sales"); need(!has(seen, key), key + " twice"); seen[key] = 1;
      return a;
    }
    var months = list(b.months, "months").map(function (m) { return readMonth(m, above(m)); });
    var missing = list(b.months_missing, "missing months").map(function (m) { above(m); need(text(m.why, "missing month"), "a missing month without its reason"); return { month: m.month, platform: m.platform, source: m.source || "", why: m.why }; });
    need(net.months.every(function (m) { return has(seen, m.month + " " + m.platform); }), "a month is not named");
    return { months: months, missing: missing };
  }
  function read(raw, net) {
    if (raw.finance_exports === undefined || raw.finance_exports === null) return { data: null, why: "absent", detail: "" };
    try { return { data: readAll(raw.finance_exports, net), why: "", detail: "" }; }
    catch (e) { return { data: null, why: "refused", detail: e.code ? e.message : "not in the agreed shape" }; }
  }
  function line(got, ref) { return got.why === "refused" ? "The steps from SiteGiant's order export could not be used, because they do not add up. The figures here are not affected. Reference: " + ref + "." : ""; }

  var TAB = ["exports", "From order export to net sales"], LAST = ["sales", "By month, day and order"];
  function tabs(pay, own) { return pay ? own ? [pay[0], TAB].concat(pay.slice(1)) : pay : own ? [TAB, LAST] : []; }
  function tabOf(all, picked) { return all.some(function (t) { return t[0] === picked; }) ? picked : all.length ? all[0][0] : LAST[0]; }

  // ---- A month, as the page shows it.
  function dot(s) { return /[.!?]$/.test(s) ? s : s + "."; }
  // What the platforms' sentences say: those that both start with once, then the rest of each with its platform.
  function each(parts, says) {
    var got = parts.map(function (p, i) { return [p.platform, says[i]]; }).filter(function (x) { return x[1]; });
    var bits = got.map(function (x) { return dot(x[1]).replace(/([.!?]) /g, "$1\n").split("\n"); }), n = 0;
    while (got.length === parts.length && bits.every(function (b) { return n < b.length && b[n] === bits[0][n]; })) n++;
    return (n ? [K.capital(bits[0].slice(0, n).join(" "))] : []).concat(got.map(function (x, i) {
      return n < bits[i].length ? x[0] + ": " + bits[i].slice(n).join(" ") : "";
    })).filter(Boolean).join(" ");
  }
  function view(data, sel) {
    var mine = function (m) { return m.month === sel.month && (!sel.platform || sel.platform === "all" || m.platform === sel.platform); };
    var rank = function (a, b) { return a.platform < b.platform ? 1 : -1; };      // Shopee before Lazada, as on every page
    var parts = data.months.filter(mine).sort(rank), v = { month: sel.month, label: K.monthLabel(sel.month), parts: parts, missing: data.missing.filter(mine).sort(rank), gone: K.goneOf(data.missing, sel).sort(function (a, b) { return a.month < b.month ? -1 : a.month > b.month ? 1 : rank(a, b); }), lines: [], list: [] };
    if (!parts.length) return v;
    var stepOf = function (p, k) { return p.steps.filter(function (s) { return s.step === k; })[0]; };
    // Why an amount is not known, or can be more, for each platform that has a reason.
    function withReason(l) {
      l.reason = parts.map(function (p, i) { return l.whys[i] && K.capital((parts.length > 1 ? p.platform + (l.cells[i] === null ? " is " : " ") : "") + (l.cells[i] === null ? "not known: " : "can be more: ") + l.whys[i]); }).filter(Boolean).join(" ");
      return l;
    }
    function step(k) {
      var own = parts.map(function (p) { return stepOf(p, k); });
      if (!own.some(Boolean)) return null;
      var all = k === "orders", end = ENDS.indexOf(k) >= 0, says = own.map(function (s) { return s ? s.says : ""; });
      return withReason({ key: "x|" + k, title: all ? "Total of the orders" : STEPS[k] || K.capital(says.filter(Boolean)[0]), says: each(parts, says), total: end && k !== "gst", lines: null,
        whys: own.map(function (s) { return s && s.unknown ? dot(s.unknown) : ""; }),
        cells: own.map(function (s) { return s ? s.cents : 0; }), there: own.map(Boolean), orders: own.map(function (s) { return s ? s.orders : 0; }),
        behind: k === "gst" || k === "net_sales" ? null : parts.map(function (p) {
          // An order that the total does not have is not in its list either, also when nothing else tells it from an order of 0.
          return p.orders.filter(function (o) { return all ? o.total || !(o.parts.not_in_export || o.parts.only_on_list) : k === "net_sale" ? o.net_sale : has(o.parts, k); }).map(function (o) { return { order: o, cents: all ? o.total : k === "net_sale" ? o.net_sale : o.parts[k] }; });
        }) });
    }
    function group(g) {
      var lines = g[2].map(step).filter(Boolean);
      if (lines.length < 2) return lines[0] || null;
      return withReason({ key: "x|group|" + g[0], title: g[1], says: "", total: false, lines: lines, behind: null, orders: parts.map(function () { return null; }),
        whys: parts.map(function (p, i) { return lines.map(function (l) { return l.whys[i]; }).filter(Boolean).join(" "); }), there: parts.map(function (p, i) { return lines.some(function (l) { return l.there[i]; }); }),
        cells: parts.map(function (p, i) { var own = lines.filter(function (l) { return l.there[i]; }); return own.length && own.every(function (l) { return l.cells[i] === null; }) ? null : sum(own, function (l) { return l.cells[i] || 0; }); }) });
    }
    var named = flat(GROUPS.map(function (g) { return g[2]; })).concat(ENDS);
    var more = flat(parts.map(function (p) { return p.steps.map(function (s) { return s.step; }); })).filter(function (k, i, a) { return named.indexOf(k) < 0 && a.indexOf(k) === i; });
    v.lines = [step("orders")].concat(GROUPS.map(group), more.map(step), [step("net_sale"), step("gst"), step("net_sales")]).filter(Boolean);
    v.list = LIST.map(function (w, i) {
      return { title: w[0], says: w[1], total: i === 4, cells: parts.map(function (p) {
        var l = p.list, all = KINDS.map(function (k) { return l[k]; }), clear = all.every(function (x) { return x.once !== null; });
        return i === 0 ? clear ? sum(all, function (x) { return x.column; }) : null : i === 1 ? clear ? sum(all, function (x) { return x.once - x.column; }) : null : i === 4 ? l.given_back.once :
          (function (x) { return x.once === null ? null : -x.once || 0; })(i === 2 ? l.not_given_back : l.in_part);
      }) };
    });
    v.list = v.list.filter(function (l, i) { return i === 0 || i === 4 || l.cells.some(function (c) { return c !== 0; }); });
    return v;
  }

  // ---- On screen
  function shown(l, i, first) { return l.there && !l.there[i] ? "-" : l.cells[i] === null ? NOT_KNOWN : K.shown(l, l.cells[i], first); }
  function under(s, warn) { return s ? '<span class="under' + (warn ? " w" : "") + '">' + s + "</span>" : ""; }
  function card(p, o, ui) {
    var tr = function (name, c, key) { return "<tr" + (key ? ' class="key"' : "") + '><th scope="row">' + ui.esc(name) + "</th>" + K.figure(money(c)) + "</tr>"; };
    return K.inner("exportOrder", "From the order total to our net sale", ui) + "<tbody>" + tr("Order total", o.total) + p.steps.filter(function (s) { return has(o.parts, s.step); }).map(function (s) { return tr(STEPS[s.step] || K.capital(s.says), o.parts[s.step]); }).join("") + tr("Net sale with GST", o.net_sale, true) + "</tbody></table></div>";
  }
  function heads(first, v, ui) { return '<thead><tr><th data-nosort>' + first + "</th>" + v.parts.map(function (p) { return '<th class="n" data-nosort>' + ui.esc(p.platform) + "</th>"; }).join("") + "</tr></thead><tbody>"; }
  function stepsHtml(v, sel, ui) {
    var n = v.parts.length + 1, band = function (a, b) { return '<tr class="book"><td colspan="' + n + '">' + a + " <span>" + b + "</span></td></tr>"; };
    function draw(l, sub) {
      var can = !!l.lines || !!(l.behind && l.behind.some(function (b) { return b.length; })), on = can && !!sel.open[l.key];
      var cells = "<td>" + (can ? K.mark(on) : '<span class="tw"></span> ') + ui.esc(l.title) + under(ui.esc(l.key === "x|orders" || sub || on ? l.says : "")) + under(ui.esc(on && l.lines ? "" : l.reason), true) + "</td>" + v.parts.map(function (p, i) { return K.figure(shown(l, i, l.key === "x|orders"), l.total && l.cells[i] < 0); }).join("");
      var cls = (l.total ? " sum" : "") + (sub ? " pstep" : "");
      return (can ? K.row(l.key, on, cls, cells, ui) : "<tr" + (cls ? ' class="' + cls.trim() + '"' : "") + ">" + cells + "</tr>") +
        (!on ? "" : l.lines ? l.lines.map(function (x) { return draw(x, true); }).join("") : K.wide(n, '<div class="xb-stack">' + v.parts.map(function (p, i) { return l.behind[i].length ? "<div>" + K.orderList(p, l.behind[i], l.key, "S$", sel, ui, card) + "</div>" : ""; }).join("") + "</div>"));
    }
    var last = v.lines.length - 1;
    return ui.tbar("From order export to net sales, " + v.label) + '<div class="scroll"><table id="netExport" class="pay" data-box="exportGuide">' + heads("Step", v, ui) + band("With GST", "S$") + v.lines.slice(0, last).map(function (l) { return draw(l); }).join("") + band("Without GST", "as on the other tabs, S$") + draw(v.lines[last]) + "</tbody></table></div>" +
      '<p class="note">' + ui.esc(ONCE) + "</p>";
  }
  function listHtml(v, ui) {
    return ui.tbar("SiteGiant's return list, " + v.label) + '<div class="scroll"><table id="netReturns" class="pay" data-box="exportGuide">' + heads("Refunds", v, ui) + v.list.map(function (l, i) {
      var gap = l.cells.indexOf(null) >= 0;
      return "<tr" + (l.total ? ' class="sum"' : "") + "><td>" + ui.esc(l.title) + under(ui.esc(l.says)) + under(gap ? NOT_READ : "", true) + "</td>" + l.cells.map(function (c) { return K.figure(c === null ? NOT_KNOWN : money(c)); }).join("") + "</tr>";
    }).join("") + "</tbody></table></div>";
  }
  function findHtml(v, sel, ui) {
    var q = String(sel.query || "").replace(/^[\s#]+/, "").trim().toLowerCase();      // SiteGiant writes a # before Lazada's order numbers
    var found = v.parts.map(function (p) { return { part: p, rows: q ? p.orders.filter(function (o) { return o.number.toLowerCase().indexOf(q) >= 0; }).map(function (o) { return { order: o, cents: o.net_sale }; }) : [] }; }).filter(function (x) { return x.rows.length; });
    return '<h3 class="xb-title">One order</h3>' + ui.search(sel.query || "") + (!q ? "" : found.length ? '<div class="xb-stack">' + found.map(function (x) { return K.orderList(x.part, x.rows, "x|find", "Net sale, S$", sel, ui, card); }).join("") + "</div>" : '<p class="empty">No order of ' + ui.esc(v.label) + " matches.</p>");
  }
  // Why a month has no steps, or no order export: the file's own reasons.
  function goneSays(v) { return v.missing.map(function (m) { return "The steps of " + v.label + " are not here for " + m.platform + ": " + dot(m.why); }).join(" "); }
  function elsewhere(v) {
    var by = {};
    v.gone.forEach(function (m) { if (m.month !== v.month && !m.source) (by[m.why] = by[m.why] || []).push(K.monthLabel(m.month) + " " + m.platform); });
    return Object.keys(by).map(function (why) { return "Not here yet: " + by[why].join(", ") + ". Reason: " + dot(why); }).join(" ");
  }
  function noExport(v) {
    var by = {};
    v.parts.forEach(function (p) { if (p.why) (by[p.why] = by[p.why] || []).push(p.platform); });
    return Object.keys(by).map(function (why) { return K.both(by[why]) + ": the total is from SiteGiant's payment report, because " + dot(why); }).join(" ");
  }
  function html(v, sel, ui) {
    var none = !v.parts.length, note = function (s, keep) { return s ? '<p class="note"' + (keep ? " data-keep" : "") + ">" + ui.esc(s) + "</p>" : ""; };
    if (none && !v.missing.length) return '<p class="empty">No marketplace net sales for ' + ui.esc(v.label) + " in this file. Pick another month.</p>";
    return (v.missing.length ? '<p class="facts"><strong>' + ui.esc(goneSays(v)) + "</strong></p>" : "") + (none ? "" : '<p class="facts" data-keep>' + ui.esc(K.monthSays(v)) + "</p>" + note(EXAMPLE) + (noExport(v) ? '<p class="facts" data-keep>' + ui.esc(noExport(v)) + "</p>" : "") + stepsHtml(v, sel, ui) + listHtml(v, ui) + findHtml(v, sel, ui)) + note(elsewhere(v), true) + (none ? "" : ui.guide());
  }

  // ---- The Excel file: every step open, the return list, and every order with all its steps.
  function file(v) {
    var ps = v.parts, money_ = function (l, i) { return l.there && !l.there[i] ? "" : l.cells[i] === null ? NOT_KNOWN : money(l.cells[i]); }, notes = [K.monthSays(v), noExport(v), goneSays(v), elsewhere(v)].filter(Boolean);
    if (!ps.length) return [];
    var cols = [{ label: "Step" }].concat(ps.map(function (p) { return { label: p.platform, num: true }; }));
    return [
      { name: "Export to net sales", title: "From order export to net sales, " + v.label, sub: ["S$ with GST. Only the last line is without GST."], notes: notes.concat(ONCE), columns: cols.concat(ps.map(function (p) { return { label: p.platform + " orders", num: true }; }), [{ label: "What it is" }]),
        rows: flat(v.lines.map(function (l) { return [l].concat((l.lines || []).map(function (x) { return Object.assign({ sub: true }, x); })); })).map(function (l) { return [(l.sub ? "of which: " : "") + l.title].concat(ps.map(function (p, i) { return money_(l, i); }), l.orders.map(function (n) { return n === null ? "" : String(n); }), [[l.says, l.reason].filter(Boolean).join(" ")]); }) },
      { name: "Return list", title: "SiteGiant's return list, " + v.label, sub: ["S$ with GST. Returns of the month's orders."], notes: [], columns: cols.map(function (c, i) { return i ? c : { label: "Refunds" }; }).concat({ label: "What it is" }), rows: v.list.map(function (l) { return [l.title].concat(ps.map(function (p, i) { return money_(l, i); }), [[l.says, l.cells.indexOf(null) >= 0 ? NOT_READ : ""].filter(Boolean).join(" ")]); }) }
    ].concat(ps.map(function (p) {
      var used = p.steps.filter(function (s) { return ENDS.indexOf(s.step) < 0 && s.cents !== null; });
      return { name: p.platform + " export orders", title: p.platform + " orders, " + v.label, sub: ["S$ with GST. The order total, then the steps to our net sale."], notes: [], columns: [{ label: "Order" }, { label: "Day" }, { label: "Status" }, { label: "Order total", num: true }].concat(used.map(function (s) { return { label: STEPS[s.step] || K.capital(s.says), num: true }; }), [{ label: "Net sale with GST", num: true }]),
        rows: p.orders.map(function (o) { return [o.number, o.day, o.status, money(o.total)].concat(used.map(function (s) { return money(o.parts[s.step] || 0); }), [money(o.net_sale)]); }) };
    }));
  }

  /* snapshot(view): the same month for Ask Claude, in dollars, without order numbers. null is "not known", with its reason. */
  function snapshot(v) {
    var clean = function (l, i) { return Object.assign({ line: l.title, sgd: l.cells[i] === null ? null : l.cells[i] / 100 }, l.orders && l.orders[i] ? { orders: l.orders[i] } : {}, l.says ? { means: l.says } : {}, l.reason ? { reason: l.reason } : {}); };
    var there = function (i) { return function (l) { return l.there[i]; }; };
    return { month: v.label, what: "From the total of SiteGiant's order export to our net sales. With GST, only the last line is without. null is not known, never 0.", note: ONCE, months_missing: v.gone.map(function (m) { return K.monthLabel(m.month) + " " + m.platform + ": " + m.why; }),
      platforms: v.parts.map(function (p, i) {
        return { platform: p.platform, status: p.status, orders_still_open: p.open, order_export: p.why ? "not used: " + p.why : "used", lines: v.lines.filter(there(i)).map(function (l) { return Object.assign(clean(l, i), l.lines ? { of_which: l.lines.filter(there(i)).map(function (x) { return clean(x, i); }) } : {}); }), return_list: v.list.map(function (l) { return clean(l, i); }) };
      }) };
  }
  return { read: read, line: line, tabs: tabs, tabOf: tabOf, view: view, html: html, file: file, snapshot: snapshot };
});
