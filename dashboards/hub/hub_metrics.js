/* XB Performance Hub: metrics for Home, target pace, the monthly report and the order
 * planner (#246 lane H1).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this
 * file unchanged (lanes H2-H4 wire it in), and tests/test_hub_metrics.py runs it with Node over fake data.
 * Fields are always read by name, never by position.
 *
 * Inputs (read by the page through the viewer's own Google Drive connector):
 *   - finance/sales_item_days.json.gz    xb.ac2.sales_item_days v1: sales, cost and fees per day x channel
 *     x item (x customer group on a split channel), money in integer cents. Every channel group's figures
 *     come from here, so all groups share one definition of sales.
 *   - finance/sales_margin_feed.json(.gz) xb.ac2.sales_margin_feed v1: the marketplace month figures per
 *     platform (Shopee, Lazada), month status, fee lines, brands and items, data issues. Money in SGD.
 *     feedSource(latest_manifest) picks the .gz when the manifest lists it (with its sha256), else the .json.
 *   - finance/<YYYY-MM>/Mkp Margin|Mkp Expenses ... .xlsx: two workbooks per month.
 *     financeWorkbooks(latest_manifest, feed, parsed feed, month) offers them only by the names the feed
 *     gives for that month and only when the manifest lists each path with its sha256 (#292 row 18).
 *   - finance/ac1_sales_monthly_money.json.gz  xb.ac1.sales_monthly_money v1 (#246 Hub H5): the one-off AC1
 *     sales and cost history per item and month (Feb 2023 to Jul 2026). parseAc1Money ties it to the cent;
 *     ac1History and ac1BesideAc2 show it as its own series, never added to AC2 figures.
 *   - Sales targets: typed on the page's Sales targets tab and kept in one Google Sheet (#292 row 183).
 *     hub_targets.js reads the Sheet and gives them as `supplied`, with their source label. With none, the
 *     pace says "No target typed yet"; with some months missing it names them. Never invented.
 *   - Marketing costs: one private Google Sheet (#292 row 218). hub_marketing.js reads the rows and
 *     gives them as `supplied.marketing`, each with its source. A month or a channel without figures is "not in yet", never 0.
 *   AR and AP are not part of the Hub (owner, 9 Dec 2026): they stay on their own dashboard.
 *
 * Correctness rules (owner, 8 Dec 2026: data must be 100% correct):
 *   - money is summed in integer cents; every total is the sum of the parts shown beside it;
 *   - parseMarginFeed checks the feed adds up (platforms to the whole month, fee lines to the fees,
 *     profit = sales - cost + fees) and reconcile() ties the marketplace channel of the item days file to
 *     the feed to the cent. Any mismatch, missing field or unknown channel throws: no figure is shown
 *     rather than a wrong one, and nothing missing ever becomes a silent zero.
 *   - The page calls reconcile(model, feed) once after loading both files, before it draws any figure:
 *     homeTiles and monthlyReport mix the two files and do not re-check them.
 *
 * "How this is worked out" (owner, 9 Dec 2026): every metric carries `how`, a short plain text the page
 * shows in bold under the figure. It is the rule in words, then "Here: " and the sum with the real
 * figures, each part as "<words> <sum> = <result>", parts split by "; ". The tests evaluate every sum and
 * check it against the figure shown, so the text cannot drift from the maths.
 *
 * Filters (owner, 9 Dec 2026): list filters are multi-select with "All" first and as the default.
 * selection(picked, options) turns a list of picks into the values to use; "All" means no filter.
 *
 * Seasons (owner, 18 Dec 2026, #292): FW = Aug-Jan and SS = Feb-Jul, each named by the year it starts
 * (26FW = Aug 2026 to Jan 2027, so January stays in the previous year's FW). seasonList(model) lists the
 * seasons with sales in the item days file, newest first, clamped to the file's days ("to date" while running).
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_fees.js") : root.XBHubFees);
  if (node) module.exports = api;
  else root.XBHubMetrics = api;
})(typeof self !== "undefined" ? self : this, function (FE) {
  "use strict";

  var ITEM_DAYS_SCHEMA = "xb.ac2.sales_item_days";
  var FEED_SCHEMA = "xb.ac2.sales_margin_feed";
  var ALL = "All";
  var NO_TARGET = "No target typed yet";
  var NO_TARGET_HOW = "No target has been typed, so nothing is compared.";
  // Said in any of the words used so far (kept reports hold the older ones): there is no target, so there is nothing to compare.
  function noTarget(text) { return /^No (budget|target)/i.test(text); }
  var MARKETPLACE = "marketplace";
  var REST_CHANNEL = "other";
  // Channel groups for Home and the channel filter: every channel the file has, each on its own (#292 row 86).
  // The rest channel ("other") is split by the file's customer groups when the sales extract writes them
  // (#246 L8-B), else it is one row.
  var FIXED_GROUPS = [
    { key: "esales", label: "Esales (XB05 Marketplace: Shopee + Lazada)", channels: [MARKETPLACE] },
    { key: "shopify", label: "Shopify", channels: ["shopify"] },
    { key: "mg", label: "MG store", channels: ["mg_pos"] },
    { key: "jbm", label: "JBM store", channels: ["jbm_pos"] }
  ];
  // One target can stand for the MG store and Shopify together.
  var BUDGET_JOINS = { shopify_mg: ["mg", "shopify"] };
  var REST_UNSPLIT = { key: "rest", label: "Wholesale and other (not split by customer yet)" };
  var SOURCE_LABELS = { manual: "Manual figure", ai_analysis: "AI analysis" };
  // Every limit behind Home's alerts, in this one place: the alerts, their words and the pages their buttons open all read it.
  var DEFAULTS = {
    top: 5,
    topSellers: 20,                 // how many best sellers Home looks at
    lowCoverWeeks: 2,               // low = stock for fewer weeks than this at the period's pace
    soldOutMin: 5,                  // a sell-out is named when at least this many sold before it ran out
    named: 3,                       // products an alert names; its button shows all of them
    // A file is late when it is older than this, in minutes: sales, stock history and purchase orders are written nightly, the
    // item list hourly, and SiteGiant's figures are read on Mondays (late from the ninth day after).
    late: { nightly: 26 * 60 + 30, hourly: 3 * 60, weekly: 9 * 24 * 60 }
  };
  // Marks of a stock record that cannot be trusted, so a sell-out on it is not an alert (buying_tools.js explains each).
  var UNSOUND = ["check_stock", "sold_while_out", "check_adjustments", "stock_source_unclear"];
  var NOTE_FEES = "Fees are marketplace fees only: other channels' fees are not in AutoCount.";
  var NOTE_SALES = "Sales are ex-GST, after vouchers and discounts; returns are taken off.";
  // With SiteGiant's figures on the page: every month counts a return this way, also a month whose figures are AutoCount's.
  var NOTE_RETURNS = "A Shopee or Lazada return is taken off on the day of its order, so more of them can still come, most of all for the newest month.";
  var NOTE_MARKETING = "Marketing spend outside AutoCount is not included.";
  var NO_ROW = " has no row in the Marketing costs Sheet.";
  var NOTE_REPAID = "The marketing costs do not have vouchers that we repay to the platforms. The Hub has no figure for those.";
  var NOT_IN = "not in yet", NOT_ITS = "-";     // a figure that is still missing, and a cost that the other channel does not have
  // A cell that stands with the figures of its column: a number, or the words for why there is none.
  function isFigure(text) { return /^(-?[\d,]+(\.\d+)?%?|n\/a|-|not in yet)$/.test(text); }

  function fail(code, detail) {
    var e = new Error(code + (detail ? ": " + detail : ""));
    e.code = code;
    return e;
  }
  function str(v) { return v === null || v === undefined ? "" : String(v); }
  function codeKey(c) { return str(c).trim().toUpperCase(); }
  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  function fieldMap(fields, need, what) {
    if (!Array.isArray(fields)) throw fail("shape", what + " fields missing");
    var m = {};
    fields.forEach(function (f, i) { m[f] = i; });
    need.forEach(function (k) { if (m[k] === undefined) throw fail("shape", what + " field " + k + " missing"); });
    return m;
  }
  // Whole cents from the item days file or a supplied figure: must already be an integer.
  function intCents(v, what) {
    if (typeof v !== "number" || !isFinite(v) || Math.round(v) !== v) throw fail("money", what + " is not whole cents");
    return v;
  }
  // Cents from an SGD amount in the feed: a finite number with at most 2 decimals.
  function toCents(v, what) {
    if (typeof v !== "number" || !isFinite(v)) throw fail("money", what + " missing");
    var c = Math.round(v * 100);
    if (Math.abs(v * 100 - c) > 1e-4) throw fail("money", what + " has more than 2 decimals");
    return c;
  }
  function number(v, what) {
    if (typeof v !== "number" || !isFinite(v)) throw fail("shape", what + " is not a number");
    return v;
  }
  function ratio(a, b) { return b > 0 ? a / b : null; }

  // ---- Formatting for tables, copy and the "how" texts: "1,234.56" (cents in), "12.34%" (ratio in).
  function formatCents(c) {
    if (typeof c !== "number" || !isFinite(c)) return "n/a";
    var neg = c < 0, a = Math.abs(Math.round(c)), whole = String(Math.floor(a / 100)), frac = String(a % 100);
    return (neg && a ? "-" : "") + whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + "." + (frac.length < 2 ? "0" : "") + frac;
  }
  function formatPct(r, dp) {
    if (typeof r !== "number" || !isFinite(r)) return "n/a";
    return (r * 100).toFixed(dp === undefined ? 2 : dp) + "%";
  }
  function formatUnits(n) { return Math.round(n) === n ? String(n) : (Math.round(n * 100) / 100).toFixed(2); }
  // A term inside a sum: negatives in brackets, so "600.00 + (-90.00)" reads and evaluates plainly.
  // Whole dollars, rounded, for cards and chart labels.
  function wholeDollars(c) { return (c < 0 ? "-" : "") + "S$" + Math.round(Math.abs(c) / 100).toLocaleString("en-SG"); }
  function tc(c) { return c < 0 ? "(" + formatCents(c) + ")" : formatCents(c); }
  function tu(n) { return n < 0 ? "(" + formatUnits(n) + ")" : formatUnits(n); }
  function sumSeg(label, list, total) { return label + " " + list.map(tc).join(" + ") + " = " + formatCents(total); }
  function pctSeg(label, a, b, r) {
    return r === null ? label + " n/a (no sales)" : label + " " + tc(a) + " / " + tc(b) + " = " + formatPct(r);
  }
  function changeSeg(now, then, r) {
    return r === null ? "no change shown (nothing to compare with)" : "change (" + tc(now) + " - " + tc(then) + ") / " + tc(then) + " = " + formatPct(r);
  }
  function how(rule, segs) {
    segs = (segs || []).filter(Boolean);
    return rule + (segs.length ? " Here: " + segs.join("; ") + "." : "");
  }

  // ---- Dates: plain calendar days counted since 1970-01-01 (SGT dates as written in the files).
  var DAY_MS = 24 * 60 * 60 * 1000;
  var MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function dayNum(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(str(iso));
    if (!m) throw fail("date", str(iso));
    return Math.round(Date.UTC(+m[1], +m[2] - 1, +m[3]) / DAY_MS);
  }
  function dayIso(n) { return new Date(n * DAY_MS).toISOString().slice(0, 10); }
  function monthOf(n) { return dayIso(n).slice(0, 7); }
  function checkMonth(ym) { if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(str(ym))) throw fail("month", str(ym)); return ym; }
  function addMonths(ym, k) {
    var y = +ym.slice(0, 4), m = +ym.slice(5, 7) - 1 + k;
    y += Math.floor(m / 12); m = ((m % 12) + 12) % 12;
    return y + "-" + (m < 9 ? "0" : "") + (m + 1);
  }
  function monthStart(ym) { return dayNum(ym + "-01"); }
  function monthEnd(ym) { return monthStart(addMonths(ym, 1)) - 1; }
  function monthLabel(ym) { return MONTH_NAMES[+ym.slice(5, 7) - 1] + " " + ym.slice(0, 4); }
  function dayLabel(n) { var d = dayIso(n); return +d.slice(8, 10) + " " + MONTH_NAMES[+d.slice(5, 7) - 1] + " " + d.slice(0, 4); }

  // ---- Filters: multi-select, "All" first and the default; "All" means no filter.
  function filterOptions(values) {
    var seen = {}, out = [ALL];
    (values || []).forEach(function (v) { v = str(v); if (v && v !== ALL && !seen[v]) { seen[v] = 1; out.push(v); } });
    return out;
  }
  // picked: the ticked values. Nothing ticked, or "All" ticked, is no filter. An unknown value throws.
  function selection(picked, options) {
    if (!Array.isArray(picked)) throw fail("selection", "not a list");
    if (!picked.length || picked.indexOf(ALL) >= 0) return { all: true, values: options.slice() };
    picked.forEach(function (p) { if (options.indexOf(p) < 0) throw fail("selection_unknown", str(p)); });
    return { all: false, values: options.filter(function (o) { return picked.indexOf(o) >= 0; }) };
  }
  function selectionLabel(sel, labelOf, allLabel) {
    if (sel.all) return allLabel;
    return sel.values.map(function (v) { return labelOf(v); }).join(", ");
  }

  // ---- Item days: sales per channel group, in cents.
  function parseItemDays(raw) {
    if (!raw || raw.schema !== ITEM_DAYS_SCHEMA) throw fail("item_days_schema");
    if (raw.version !== 1) throw fail("item_days_version");
    var RF = fieldMap(raw.row_fields, ["day", "channel", "item", "units", "net_sale", "cost", "fees"], "item days row");
    var IF = fieldMap(raw.item_fields, ["code"], "item days item");
    var UF = fieldMap(raw.unallocated_fields, ["month", "channel", "discounts", "fees"], "item days unallocated");
    ["channels", "items", "rows", "unallocated"].forEach(function (k) { if (!Array.isArray(raw[k])) throw fail("shape", "item days " + k + " missing"); });
    var start = dayNum(raw.data_from), end = dayNum(raw.data_to);
    if (end < start) throw fail("shape", "data_to before data_from");
    var channels = raw.channels.map(function (c) { return { name: str(c.name), label: str(c.label || c.name) }; });
    var cgList = Array.isArray(raw.customer_groups) ? raw.customer_groups : [];
    var cgChannels = Array.isArray(raw.customer_group_channels) ? raw.customer_group_channels.map(str) : [];
    cgChannels.forEach(function (c) { if (c !== REST_CHANNEL) throw fail("split_channel_unsupported", c); });
    var restSplit = cgChannels.indexOf(REST_CHANNEL) >= 0 && cgList.length > 0;
    var groups = FIXED_GROUPS.map(function (g) { return { key: g.key, label: g.label, channels: g.channels.slice(), customerGroup: null }; });
    var fixedKeys = groups.map(function (g) { return g.key; }).concat([REST_UNSPLIT.key]);
    if (restSplit) {
      cgList.forEach(function (g) {
        var name = str(g && g.name);
        if (!name || fixedKeys.indexOf(name) >= 0) throw fail("customer_group_name", name);
        groups.push({ key: name, label: str(g.label || name), channels: [REST_CHANNEL], customerGroup: name });
      });
    } else {
      groups.push({ key: REST_UNSPLIT.key, label: REST_UNSPLIT.label, channels: [REST_CHANNEL], customerGroup: null });
    }
    var fixedOf = {};
    FIXED_GROUPS.forEach(function (g) { g.channels.forEach(function (c) { fixedOf[c] = g.key; }); });
    // A row's group: fixed by channel; on the rest channel, by customer group when the file splits it.
    function groupOf(chIdx, cg, what) {
      var ch = channels[chIdx];
      if (!ch) throw fail("shape", what + " points outside channels");
      if (fixedOf[ch.name]) {
        if (cg !== null && cg !== undefined) throw fail("shape", what + " has a customer group on " + ch.name);
        return { channel: ch.name, group: fixedOf[ch.name] };
      }
      if (ch.name !== REST_CHANNEL) throw fail("channel_unmapped", ch.name);
      if (!restSplit) {
        if (cg !== null && cg !== undefined) throw fail("shape", what + " has a customer group the file does not list");
        return { channel: ch.name, group: REST_UNSPLIT.key };
      }
      if (typeof cg !== "number" || !cgList[cg]) throw fail("customer_group_missing", what + " on " + ch.name);
      return { channel: ch.name, group: str(cgList[cg].name) };
    }
    var codes = raw.items.map(function (r) { return str(r[IF.code]); });
    var rows = raw.rows.map(function (r, i) {
      var what = "item days row " + i, day = r[RF.day];
      if (typeof day !== "number" || Math.round(day) !== day || day < 0 || start + day > end) throw fail("shape", what + " day outside the file's dates");
      var code = codes[r[RF.item]];
      if (code === undefined) throw fail("shape", what + " points outside items");
      var g = groupOf(r[RF.channel], RF.customer_group === undefined ? null : r[RF.customer_group], what);
      return {
        day: start + day, channel: g.channel, group: g.group, item: code, units: number(r[RF.units], what + " units"),
        sales: intCents(r[RF.net_sale], what + " net_sale"), cost: intCents(r[RF.cost], what + " cost"), fees: intCents(r[RF.fees], what + " fees")
      };
    });
    var unallocated = raw.unallocated.map(function (u, i) {
      var what = "item days unallocated " + i;
      var g = groupOf(u[UF.channel], UF.customer_group === undefined ? null : u[UF.customer_group], what);
      var ym = checkMonth(str(u[UF.month]));
      if (ym < monthOf(start) || ym > monthOf(end)) throw fail("shape", what + " month outside the file's dates");
      return { month: ym, channel: g.channel, group: g.group, discounts: intCents(u[UF.discounts], what + " discounts"), fees: intCents(u[UF.fees], what + " fees") };
    });
    var months = [];
    for (var ym = monthOf(start); ym <= monthOf(end); ym = addMonths(ym, 1)) months.push(ym);
    return { dataFrom: start, dataTo: end, asOf: str(raw.as_of_local), channels: channels, groups: groups, rows: rows, unallocated: unallocated, months: months };
  }

  function groupOptions(model) { return model.groups.map(function (g) { return g.key; }); }
  function groupLabel(model, key) {
    var g = model.groups.filter(function (x) { return x.key === key; })[0];
    if (!g) throw fail("selection_unknown", key);
    return g.label;
  }

  // The days of a month the file holds: from the later of the 1st and data_from, to the earlier of the
  // month end and data_to.
  function monthPeriod(model, ym) {
    checkMonth(ym);
    var from = Math.max(monthStart(ym), model.dataFrom), to = Math.min(monthEnd(ym), model.dataTo);
    if (to < from) throw fail("month_not_in_data", ym);
    return { month: ym, from: from, to: to, startsLate: from > monthStart(ym), partial: to < monthEnd(ym) };
  }
  // ---- Seasons (#292, owner 18 Dec 2026): FW = Aug to Jan, SS = Feb to Jul, each named by the year it starts
  // (26FW = Aug 2026 to Jan 2027). January belongs to the FW that started the August before.
  function seasonOf(ym) {
    checkMonth(ym);
    var y = +ym.slice(0, 4), m = +ym.slice(5, 7);
    var half = m >= 2 && m <= 7 ? "SS" : "FW", start = half === "SS" ? y : m === 1 ? y - 1 : y;
    var first = start + (half === "SS" ? "-02" : "-08");
    return { key: String(start).slice(2) + half, half: half, startYear: start, firstMonth: first, lastMonth: addMonths(first, 5) };
  }
  /* seasonList(model) -> the seasons the item days file holds sales in, newest first. A season is listed once
   * any of its days in the file has an item line or a voucher / fee on no item, so a new season appears with its
   * first sales. Each: { key, short, label, from, to (ISO days, clamped to the file), firstMonth, lastMonth,
   * toDate (the file ends before the season does), startsLate (the file starts after it began), emptyMonths
   * (months of the season in the file with nothing in them) }. A season's figures are the from-to period's. */
  function seasonList(model) {
    var busy = {};
    model.rows.forEach(function (r) { busy[monthOf(r.day)] = true; });
    model.unallocated.forEach(function (u) { busy[u.month] = true; });
    var out = [], seen = {};
    model.months.slice().reverse().forEach(function (ym) {
      var s = seasonOf(ym);
      if (seen[s.key]) return;
      seen[s.key] = true;
      var covered = model.months.filter(function (m) { return m >= s.firstMonth && m <= s.lastMonth; });
      if (!covered.some(function (m) { return busy[m]; })) return;
      var from = Math.max(monthStart(s.firstMonth), model.dataFrom), to = Math.min(monthEnd(s.lastMonth), model.dataTo);
      var toDate = to < monthEnd(s.lastMonth), late = from > monthStart(s.firstMonth);
      var short = s.key + (toDate ? " to date" : "");
      out.push({ key: s.key, short: short,
        label: short + " (" + (late ? dayLabel(from) : monthLabel(s.firstMonth)) + " to " + (toDate ? dayLabel(to) : monthLabel(s.lastMonth)) + ")",
        from: dayIso(from), to: dayIso(to), firstMonth: s.firstMonth, lastMonth: s.lastMonth, toDate: toDate, startsLate: late,
        emptyMonths: covered.filter(function (m) { return !busy[m]; }) });
    });
    return out;
  }
  // Vouchers and fees on no item are dated by month only, so they belong to a period only when it holds
  // the whole of each of its months that the file has (the current month counts up to data_to).
  function holdsWholeMonths(model, from, to) {
    for (var ym = monthOf(from); ym <= monthOf(to); ym = addMonths(ym, 1)) {
      if (from > Math.max(monthStart(ym), model.dataFrom) || to < Math.min(monthEnd(ym), model.dataTo)) return false;
    }
    return true;
  }
  /* totals(model, from, to, keys, opts) -> sums in cents over the days and channel groups.
   * opts.itemLinesOnly leaves out vouchers and fees on no item; otherwise they are included when the
   * period holds whole months, and listed as left out when it does not. */
  function totals(model, from, to, keys, opts) {
    opts = opts || {};
    var t = { sales: 0, cost: 0, fees: 0, units: 0, lineSales: 0, lineFees: 0, unallocatedDiscounts: 0, unallocatedFees: 0, leftOut: null };
    model.rows.forEach(function (r) {
      if (r.day < from || r.day > to || keys.indexOf(r.group) < 0) return;
      t.lineSales += r.sales; t.cost += r.cost; t.lineFees += r.fees; t.units += r.units;
    });
    var ud = 0, uf = 0, m0 = monthOf(from), m1 = monthOf(to);
    model.unallocated.forEach(function (u) {
      if (u.month < m0 || u.month > m1 || keys.indexOf(u.group) < 0) return;
      ud += u.discounts; uf += u.fees;
    });
    if (!opts.itemLinesOnly && holdsWholeMonths(model, from, to)) {
      t.unallocatedDiscounts = ud; t.unallocatedFees = uf;
    } else if (ud || uf) {
      t.leftOut = { discounts: ud, fees: uf };
    }
    t.sales = t.lineSales + t.unallocatedDiscounts;
    t.fees = t.lineFees + t.unallocatedFees;
    return finishTotals(t);
  }
  function finishTotals(t) {
    t.profitBeforeFees = t.sales - t.cost;
    t.marginBeforeFees = ratio(t.profitBeforeFees, t.sales);
    t.feesPctOfSales = ratio(-t.fees, t.sales);
    t.profitAfterFees = t.profitBeforeFees + t.fees;
    t.marginAfterFees = ratio(t.profitAfterFees, t.sales);
    return t;
  }

  // ---- Margin feed: marketplace months per platform, checked to add up.
  var PLATFORM_KEYS = ["sales", "discounts", "cost", "profit_before_fees", "fees", "profit_after_fees"];
  /* costMoved(entry, what): how far AutoCount's cost of a kept (Final) month has moved since it was read (#520
   * row 43), or null when it has not or the month is still read every night. The whole month, every channel, in
   * cents. The month's own figures stay as they were read. */
  function costMoved(entry, what) {
    var c = entry && entry.cost;
    if (!c || number(c.documents, what + " cost documents") === 0) return null;
    var out = { documents: c.documents, then: toCents(c.then, what + " cost then"), now: toCents(c.now, what + " cost now") };
    if (toCents(c.change, what + " cost change") !== out.now - out.then) throw fail("feed_inconsistent", what + " cost change is not cost now - cost then");
    out.change = out.now - out.then;
    return out;
  }
  /* kept(entry, what): null for a month that was read last night; for a final month, which stays as it was last read,
   * { documents: how many invoices and credit notes AutoCount has changed in it since, every channel (null: not counted), cost: was its cost
   * compared with AutoCount's cost now }. */
  function kept(entry, what) {
    if (!entry) return null;
    return { documents: entry.documents === null || entry.documents === undefined ? null : number(entry.documents, what + " documents changed"), cost: !!entry.cost };
  }
  function costMovedText(m) {
    var c = m.costMoved;
    var weekly = (m.site || []).length > 0;
    return "AutoCount now has another cost for " + plural(c.documents, "document", "documents") + " of " + m.label + ": " +
      (c.change ? moneyText(Math.abs(c.change)) + (c.change > 0 ? " more" : " less") : "the same") + " in all, every channel together. " +
      (weekly ? "Shopee and Lazada take the new cost with the next weekly file; the other channels stay as they were read." : "Figures shown here stay as they were read.");
  }

  function parseMarginFeed(raw) {
    if (!raw || raw.schema !== FEED_SCHEMA) throw fail("feed_schema");
    if (raw.version !== 1) throw fail("feed_version");
    var platforms = Array.isArray(raw.platforms) ? raw.platforms.map(str) : [];
    if (!platforms.length) throw fail("shape", "feed lists no platforms");
    var months = (raw.months || []).map(function (m) {
      var ym = checkMonth(str(m.month)), what = "feed " + ym;
      if (!m.platforms || !m.whole || !m.status) throw fail("shape", what + " figures missing");
      // The writer always lists both (empty when the month sold nothing): a missing list is a broken file,
      // never an empty Top table (H1 G2 L5).
      if (!Array.isArray(m.brands) || !Array.isArray(m.items)) throw fail("shape", what + " brands or items missing");
      var fig = {}, whole = { orders: 0 };
      PLATFORM_KEYS.forEach(function (k) { whole[k] = 0; });
      platforms.forEach(function (p) {
        var f = m.platforms[p];
        if (!f) throw fail("shape", what + " " + p + " figures missing");
        var o = { orders: number(f.orders, what + " " + p + " orders") };
        PLATFORM_KEYS.forEach(function (k) { o[k] = toCents(f[k], what + " " + p + " " + k); whole[k] += o[k]; });
        whole.orders += o.orders;
        // Profit before fees = sales - cost; after = before + fees. The writer rounds sales and fees exactly,
        // so these hold to the cent.
        if (o.profit_before_fees !== o.sales - o.cost) throw fail("feed_inconsistent", what + " " + p + " profit before fees is not sales - cost");
        if (o.profit_after_fees !== o.profit_before_fees + o.fees) throw fail("feed_inconsistent", what + " " + p + " profit after fees is not profit before fees + fees");
        fig[p] = o;
      });
      // The whole month: sales, discounts and fees to the cent; cost (and the profits) may differ by the
      // rounding of each platform's cost, at most 1 cent per platform. The report shows the sum of the
      // platforms, so its columns always add up.
      ["sales", "discounts", "fees"].forEach(function (k) {
        if (toCents(m.whole[k], what + " whole " + k) !== whole[k]) throw fail("feed_inconsistent", what + " whole " + k + " is not the sum of the platforms");
      });
      ["cost", "profit_before_fees", "profit_after_fees"].forEach(function (k) {
        if (Math.abs(toCents(m.whole[k], what + " whole " + k) - whole[k]) > platforms.length) throw fail("feed_inconsistent", what + " whole " + k + " is not the sum of the platforms");
      });
      if (number(m.whole.orders, what + " whole orders") !== whole.orders) throw fail("feed_inconsistent", what + " whole orders is not the sum of the platforms");
      var lines = function (list, key, kind) {
        var sums = {};
        platforms.forEach(function (p) { sums[p] = 0; });
        var rows = (list || []).map(function (r, i) {
          // hub_figures.js gives a fee its id beside its name; AutoCount's own lines have their name only.
          var row = { id: str(r.id || r.name), name: str(r.name), byPlatform: {}, total: 0 };
          Object.keys(r.by_platform || {}).forEach(function (p) {
            if (platforms.indexOf(p) < 0) throw fail("feed_inconsistent", what + " " + kind + " line " + i + " names an unknown platform " + p);
          });
          platforms.forEach(function (p) {
            var c = r.by_platform && has(r.by_platform, p) ? toCents(r.by_platform[p], what + " " + kind + " " + row.name) : 0;
            row.byPlatform[p] = c; row.total += c; sums[p] += c;
          });
          if (toCents(r.total, what + " " + kind + " " + row.name + " total") !== row.total) throw fail("feed_inconsistent", what + " " + kind + " line " + row.name + " total is not the sum of its platforms");
          return row;
        });
        platforms.forEach(function (p) {
          if (sums[p] !== fig[p][key]) throw fail("feed_inconsistent", what + " " + kind + " lines do not add up to " + p + " " + key);
        });
        return rows;
      };
      var status = {};
      platforms.forEach(function (p) {
        var st = m.status[p];
        if (!st || (st.state !== "final" && st.state !== "provisional")) throw fail("shape", what + " " + p + " status missing");
        var reasons = st.state === "final" ? [] : (Array.isArray(st.reasons) && st.reasons.length ? st.reasons : [st.reason])
          // The sales builder writes each reason as "Provisional: <reason>"; the state is kept apart, so drop the word.
          .map(function (x) { return str(x).replace(/^Provisional: /, ""); });
        status[p] = { state: st.state, finalSince: str(st.final_since), reasons: reasons, restated: Array.isArray(st.restated) ? st.restated.length : 0 };
      });
      var rowsOf = function (list, key) {
        return list.map(function (r) {
          var w = what + " " + key + " " + str(r[key]);
          if (platforms.indexOf(str(r.platform)) < 0) throw fail("feed_inconsistent", w + " names an unknown platform");
          return { key: str(r[key]), description: str(r.description), brand: str(r.brand), platform: str(r.platform), units: number(r.units, w + " units"),
            netSale: toCents(r.net_sale, w + " net_sale"), profitAfterFees: toCents(r.profit_after_fees, w + " profit_after_fees") };
        });
      };
      var issues = m.issues || {}, count = function (k) { return Array.isArray(issues[k]) ? issues[k] : []; };
      return {
        month: ym, label: str(m.label) || monthLabel(ym), site: (m.sitegiant || []).map(str), status: status, platforms: fig, whole: whole,
        feeLines: lines(m.fee_items, "fees", "fee"), discountLines: lines(m.discount_items, "discounts", "voucher"),
        brands: rowsOf(m.brands, "brand"), items: rowsOf(m.items, "item_code"),
        issues: { noFee: count("no_fee_orders"), unallocated: count("unallocated") },
        costMoved: costMoved(m.changed_since_final, what), kept: kept(m.changed_since_final, what),
        held: Object.keys(m.held_orders || {}).map(function (p) { var h = m.held_orders[p] || {}; return { platform: p, stored: h.stored !== false, orders: Array.isArray(h.orders) ? h.orders.length : 0, text: str(h.text) }; })
      };
    });
    // The writer sorts months; the latest month (target pace's as-of day) relies on that, so check it.
    months.forEach(function (m, i) { if (i && m.month <= months[i - 1].month) throw fail("feed_inconsistent", "feed months are not in order at " + m.month); });
    // What a reader of a margin must know about the cost behind it (private wording from the builder's settings).
    if (raw.cost_note !== undefined && typeof raw.cost_note !== "string") throw fail("shape", "feed cost note");
    return { costNote: str(raw.cost_note), asOf: str(raw.as_of_local), dataFrom: raw.data_from ? dayNum(raw.data_from) : null, dataTo: raw.data_to ? dayNum(raw.data_to) : null, platforms: platforms, months: months };
  }
  /* dataChecks(feedMonth, platform): the one rule for the Hub's marketplace data checks (#292), so the Sales &
   * margin summary's "To check" and the Data issues view agree. feedMonth is one month of parseMarginFeed;
   * platform is "all" (or empty) or one platform. Needs a check: a platform month restated after it was final, a cost that moved after the month was final (every channel),
   * held orders, invoices with products but no fees, vouchers or fees on no item (the last three are Home's data
   * check). A held-orders check the feed could not store (no pending-orders file) is never clear: it is listed
   * in `unconfirmed` with the feed's own text and is not counted. toCheck = restated platforms + 1 for a moved cost + platforms with
   * held orders + 1 for any no-fee invoice + 1 for any unallocated line (one per item the Data issues view lists).
   * openOn = the one platform with an open check, else "all" (both or none): where the summary's "To check" link
   * opens Data issues, so the check it points at is on screen. */
  function dataChecks(m, platform) {
    if (!m || !m.issues || !m.status || !Array.isArray(m.held)) throw fail("feed_month", "no feed month to check");
    var on = function (p) { return !platform || platform === "all" || p === platform; };
    var restated = Object.keys(m.status).filter(function (p) { return on(p) && m.status[p].restated > 0; });
    var held = m.held.filter(function (h) { return on(h.platform); });
    var heldWith = held.filter(function (h) { return h.stored && h.orders > 0; });
    var noFeeRows = m.issues.noFee.filter(function (r) { return on(str(r.platform)); });
    var unallocatedRows = m.issues.unallocated.filter(function (r) { return on(str(r.platform)); });
    var noFee = noFeeRows.length, unallocated = unallocatedRows.length, open = {};
    restated.concat(heldWith.map(function (h) { return h.platform; }), noFeeRows.concat(unallocatedRows).map(function (r) { return str(r.platform); }))
      .forEach(function (p) { open[p] = 1; });
    var openList = Object.keys(open);
    return {
      restated: restated, heldOrders: heldWith.reduce(function (n, h) { return n + h.orders; }, 0), noFee: noFee, unallocated: unallocated,
      unconfirmed: held.filter(function (h) { return !h.stored; }).map(function (h) { return { platform: h.platform, text: h.text }; }),
      costMoved: m.costMoved || null,
      toCheck: restated.length + (m.costMoved ? 1 : 0) + heldWith.length + (noFee ? 1 : 0) + (unallocated ? 1 : 0),
      openOn: openList.length === 1 ? openList[0] : "all"
    };
  }
  function feedMonth(feed, ym) {
    var m = feed.months.filter(function (x) { return x.month === ym; })[0];
    if (!m) throw fail("month_not_in_feed", ym);
    return m;
  }

  /* reconcile(model, feed): the marketplace channel of the item days file must equal the feed's month
   * figures to the cent (sales, cost and fees), and both must hold the same months. Throws otherwise. */
  function reconcile(model, feed) {
    var have = {};
    model.rows.concat(model.unallocated).forEach(function (r) { if (r.channel === MARKETPLACE) have[r.month || monthOf(r.day)] = 1; });
    Object.keys(have).forEach(function (ym) { if (!feed.months.some(function (m) { return m.month === ym; })) throw fail("feed_mismatch", ym + " is in the item days file but not in the feed"); });
    feed.months.forEach(function (m) {
      if (m.month < monthOf(model.dataFrom) || m.month > monthOf(model.dataTo)) throw fail("feed_mismatch", m.month + " is in the feed but outside the item days file");
      var p = monthPeriod(model, m.month), t = { sales: 0, cost: 0, fees: 0 };
      model.rows.forEach(function (r) { if (r.channel === MARKETPLACE && r.day >= p.from && r.day <= p.to) { t.sales += r.sales; t.cost += r.cost; t.fees += r.fees; } });
      model.unallocated.forEach(function (u) { if (u.channel === MARKETPLACE && u.month === m.month) { t.sales += u.discounts; t.fees += u.fees; } });
      ["sales", "cost", "fees"].forEach(function (k) {
        if (t[k] !== m.whole[k]) throw fail("feed_mismatch", m.month + " marketplace " + k + ": item days " + t[k] + " cents, feed " + m.whole[k] + " cents");
      });
    });
    return true;
  }

  // ---- Home: this month's tiles, and the channel group table.
  // When a platform's month turns Final, in plain words (the sales builder's rules; see the sales margin runbook).
  var FINAL_RULE = "Shopee is final from the 10th of the next month; Lazada after its re-save window (the 5th of the month after next).";
  var SITE_RULE = "A month of Shopee or Lazada is final once it is over and no order of it can change any more: each one is paid out, its return time is over, and AutoCount agrees or the difference has a reason.";
  function statusText(st) {
    if (st.state === "final") return "Final" + (st.finalSince ? " since " + dayLabel(dayNum(st.finalSince)) : "");
    return "Provisional" + (st.reasons.length ? ": " + st.reasons.join("; ") : "");
  }
  // The period compared with: the same days of the month before for a month still running, else the
  // whole month before. null when the file does not hold it.
  function comparePeriod(model, p) {
    var prev = addMonths(p.month, -1);
    var from = monthStart(prev) + (p.from - monthStart(p.month));
    var to = p.partial ? Math.min(monthStart(prev) + (p.to - monthStart(p.month)), monthEnd(prev)) : monthEnd(prev);
    if (from < model.dataFrom) return null;
    return { month: prev, from: from, to: to, sameDays: p.partial || p.startsLate };
  }
  // A money difference as the tiles show it: "+S$1,234.00", "-S$80.00", "S$0.00".
  function moneyDeltaText(d) { return (d > 0 ? "+" : d < 0 ? "-" : "") + "S$" + formatCents(Math.abs(d)); }
  // A difference in fees, which are costs (minus): -90.00 now against -170.00 then is a change of +80.00 in
  // the figure, and the cost is S$80.00 less.
  function costDeltaText(d) { return d === 0 ? "same cost" : "costs S$" + formatCents(Math.abs(d)) + (d > 0 ? " less" : " more"); }
  function change(cur, prev) { return prev && prev > 0 ? (cur - prev) / prev : null; }
  // Fees are costs (minus): the change is in the size of the cost, so -90.00 against -200.00 is -55%.
  function costChange(cur, prev) { return prev && prev < 0 ? (cur - prev) / prev : null; }

  /* homeTiles(model, feed, sel) -> the Home tiles for a month and the picked channel groups.
   * sel: { month: "YYYY-MM", channels: [picked group keys or "All"] }. feed may be null only when Esales
   * is not picked (orders and month status come from it). Each tile has `how`, and `prior` (null with
   * nothing to compare): { label, thenCents, nowCents, deltaCents } for money tiles, where nowCents is this
   * period on the compared basis (item lines only for a running month, so it can differ from `cents`);
   * { label, count, units, countNote } for orders. */
  function homeTiles(model, feed, sel) {
    var pick = selection(sel.channels || [], groupOptions(model)), keys = pick.values;
    var p = monthPeriod(model, sel.month);
    var cur = totals(model, p.from, p.to, keys);
    var cp = comparePeriod(model, p), prev = null, basis = "whole";
    if (cp) {
      // Like for like: when the compared days are not whole months, both sides use item lines only.
      var linesOnly = !holdsWholeMonths(model, cp.from, cp.to);
      basis = linesOnly ? "item_lines" : "whole";
      prev = { period: cp, label: cp.sameDays ? dayLabel(cp.from) + " to " + dayLabel(cp.to) : monthLabel(cp.month),
        now: linesOnly ? totals(model, p.from, p.to, keys, { itemLinesOnly: true }) : cur,
        then: totals(model, cp.from, cp.to, keys, { itemLinesOnly: linesOnly }) };
    }
    var esalesOnly = keys.length === 1 && keys[0] === "esales", fm = null;
    if (keys.indexOf("esales") >= 0) {
      if (!feed) throw fail("feed_missing", "Esales is picked");
      fm = feed.months.filter(function (x) { return x.month === sel.month; })[0] || null;
      // The feed writes a month once the marketplace has sold in it. A month it lacks is a real nothing only when
      // the item days file has no marketplace line in that period either (reconcile ties the two); else it throws.
      if (!fm) {
        var mk = totals(model, p.from, p.to, ["esales"]);
        if (mk.lineSales || mk.cost || mk.lineFees || mk.units || mk.leftOut || mk.unallocatedDiscounts || mk.unallocatedFees) throw fail("month_not_in_feed", sel.month);
      }
    }
    var noMarketplaceYet = keys.indexOf("esales") >= 0 && !fm;
    var orders = esalesOnly ? (fm ? fm.whole.orders : 0) : null;
    // Orders are counted per whole month in the feed, so a compared count exists only for a whole month
    // before (not for the same days of a running month). Units come from the item days, so they always do.
    var priorOrders = null;
    if (prev) {
      var pm = esalesOnly && !cp.sameDays ? feed.months.filter(function (x) { return x.month === cp.month; })[0] : null;
      priorOrders = { label: prev.label, count: pm ? pm.whole.orders : null, units: prev.then.units,
        countNote: !esalesOnly ? "Orders are counted for Esales only." : cp.sameDays ? "Orders are counted per whole month, so there is no count for the same days." : pm ? "" : "The feed does not hold " + monthLabel(cp.month) + "." };
    }
    var avg = orders ? Math.round(cur.sales / orders) : null;
    var cmpWords = prev ? " The change compares with " + prev.label + (basis === "item_lines" ? ", on item lines only (vouchers and fees on no item are dated by month, not by day)." : ".") : "";
    var ch = function (k) { return prev ? (k === "fees" ? costChange : change)(prev.now[k], prev.then[k]) : null; };
    var chSeg = function (k) { return prev ? changeSeg(prev.now[k], prev.then[k], ch(k)) : ""; };
    // Every tile shows the compared period's figure and the S$ difference beside the % change (mock-up r3).
    // Fees are costs, so their difference is told as a cost change ("costs S$80.00 less"), in step with the
    // % change, which is also measured on the size of the cost (#451 review LATER 1).
    var prior = function (k) {
      if (!prev) return null;
      var d = prev.now[k] - prev.then[k];
      return { label: prev.label, thenCents: prev.then[k], nowCents: prev.now[k], deltaCents: d, deltaText: k === "fees" ? costDeltaText(d) : moneyDeltaText(d) };
    };
    var dSeg = function (k) {
      if (!prev) return "";
      if (k === "fees") return "cost now - cost then " + tc(-prev.now[k]) + " - " + tc(-prev.then[k]) + " = " + formatCents(prev.then[k] - prev.now[k]);
      return "difference " + tc(prev.now[k]) + " - " + tc(prev.then[k]) + " = " + formatCents(prev.now[k] - prev.then[k]);
    };
    var pts = prev && prev.now.marginAfterFees !== null && prev.then.marginAfterFees !== null ? (prev.now.marginAfterFees - prev.then.marginAfterFees) * 100 : null;
    var tiles = [
      { key: "net_sales", label: "Net sales (ex-GST)", cents: cur.sales, change: ch("sales"), prior: prior("sales"),
        how: how("Net sales = the item lines' sales ex-GST after vouchers and discounts (returns count as minus), plus vouchers on no item." + cmpWords,
          [sumSeg("net sales", [cur.lineSales, cur.unallocatedDiscounts], cur.sales), dSeg("sales"), chSeg("sales")]) },
      { key: "margin_before_fees", label: "Margin before fees", cents: cur.profitBeforeFees, pctOfSales: cur.marginBeforeFees, change: ch("profitBeforeFees"), prior: prior("profitBeforeFees"),
        how: how("Margin before fees = net sales - AutoCount stock cost of the items sold; % = margin / net sales." + cmpWords,
          ["margin " + tc(cur.sales) + " - " + tc(cur.cost) + " = " + formatCents(cur.profitBeforeFees), pctSeg("% of net sales", cur.profitBeforeFees, cur.sales, cur.marginBeforeFees), dSeg("profitBeforeFees"), chSeg("profitBeforeFees")]) },
      { key: "fees", label: "Platform fees", cents: cur.fees, pctOfSales: cur.feesPctOfSales, change: ch("fees"), prior: prior("fees"),
        how: how("Platform fees = the marketplace fee lines shared over the items, plus fees on no item; a cost is a minus, money back is a plus. Other channels' fees are not in AutoCount." +
          (prev ? " The change is in the size of the cost (fees as a positive cost): a plus change means fees cost more." + cmpWords : ""),
          [sumSeg("fees", [cur.lineFees, cur.unallocatedFees], cur.fees), pctSeg("% of net sales", -cur.fees, cur.sales, cur.feesPctOfSales), dSeg("fees"), chSeg("fees")]) },
      { key: "margin_after_fees", label: "Margin after fees", cents: cur.profitAfterFees, pctOfSales: cur.marginAfterFees, change: ch("profitAfterFees"), prior: prior("profitAfterFees"), pointsChange: pts,
        how: how("Margin after fees = margin before fees + platform fees; % = margin after fees / net sales." + cmpWords,
          ["margin after fees " + tc(cur.profitBeforeFees) + " + " + tc(cur.fees) + " = " + formatCents(cur.profitAfterFees), pctSeg("% of net sales", cur.profitAfterFees, cur.sales, cur.marginAfterFees),
            dSeg("profitAfterFees"), chSeg("profitAfterFees"),
            pts === null ? "" : "change " + formatPct(prev.now.marginAfterFees) + " - " + formatPct(prev.then.marginAfterFees) + " = " + pts.toFixed(2) + " points"]) },
      { key: "orders", label: "Orders", count: orders, units: cur.units, averageCents: avg, prior: priorOrders,
        how: orders === null
          ? how("Orders are counted for Esales only; units = item units sold, net of returns.", ["units " + tu(cur.units)])
          : !fm ? how("Orders = Esales orders with at least one item line. There are none in this month yet.")
          : how("Orders = Esales orders with at least one item line; average order = net sales / orders; units = item units sold, net of returns.",
            [avg === null ? "no orders, so no average" : "average order " + tc(cur.sales) + " / " + orders + " = " + formatCents(avg)]) }
    ];
    var notes = [NOTE_SALES, NOTE_FEES];
    if (p.startsLate) notes.push("The file starts on " + dayLabel(model.dataFrom) + ", so " + monthLabel(p.month) + " starts there.");
    if (!cp) notes.push("No earlier period in the file to compare with.");
    if (noMarketplaceYet) notes.push("No XB05 Marketplace sales in " + monthLabel(p.month) + " yet, so the sales feed has no " + monthLabel(p.month) + " figures and no month status.");
    return {
      month: p.month, label: p.partial ? dayLabel(p.from) + " to " + dayLabel(p.to) : monthLabel(p.month),
      period: { from: dayIso(p.from), to: dayIso(p.to), partial: p.partial },
      channels: { all: pick.all, keys: keys, label: selectionLabel(pick, function (k) { return groupLabel(model, k); }, "All channels") },
      compare: prev ? { label: prev.label, from: dayIso(prev.period.from), to: dayIso(prev.period.to), basis: basis } : null,
      totals: cur, tiles: tiles,
      status: fm ? feed.platforms.map(function (pl) { return { platform: pl, state: fm.status[pl].state, text: statusText(fm.status[pl]) }; }) : [],
      notes: notes
    };
  }

  /* storeCompare(model, views, month) -> the Stores page's month against the same days of the month before (#292 row 128),
   * or null when the file has no earlier days. The figures are channelGroupTable's, so Stores, Home and Summary agree.
   * views = [{ name: a channel of the item days file, label }]; a view that is not one channel by itself has nulls.
   * -> { label, before, sameDays, rows: [{ name, label, sales, then, change, units, thenUnits }] }. */
  function storeCompare(model, views, ym) {
    var p = monthPeriod(model, ym), cp = comparePeriod(model, p);
    if (!cp) return null;
    var table = channelGroupTable(model, ym), byName = {};
    model.groups.forEach(function (g, i) { if (g.channels.length === 1 && g.channels[0] !== REST_CHANNEL) byName[g.channels[0]] = table.rows[i]; });
    return {
      label: p.partial ? dayLabel(p.from) + " to " + dayLabel(p.to) : monthLabel(p.month),
      before: cp.sameDays ? dayLabel(cp.from) + " to " + dayLabel(cp.to) : monthLabel(cp.month), sameDays: cp.sameDays,
      rows: views.map(function (v) {
        var r = byName[v.name];
        return { name: v.name, label: v.label, sales: r ? r.now : null, then: r ? r.then : null, change: r ? r.change : null, units: r ? r.totals.units : null, thenUnits: r ? r.thenUnits : null };
      })
    };
  }

  /* storeColumn(tables, days, channel, make) -> the store tables of the sales feed with one channel's column changed. make(from, to, had) gives
   * what to put in the column for these days (day numbers), or null for as it is. New sales bring the top items of the same days with them, from the
   * rows of days, the item days file those sales are in; the parts that no page reads go. Only the changed rows are new objects. */
  function storeColumn(tables, days, name, make) {
    if (!tables) return tables;
    var start = dayNum(days.data_from), F = {}, I = {}, channel = days.channels.map(function (c) { return c.name; }).indexOf(name);
    days.row_fields.forEach(function (f, i) { F[f] = i; });
    days.item_fields.forEach(function (f, i) { I[f] = i; });
    function top(from, to, n) {
      var by = {};
      days.rows.forEach(function (r) {
        var day = start + r[F.day];
        if (r[F.channel] !== channel || day < from || day > to) return;
        var t = by[r[F.item]] = by[r[F.item]] || { sales: 0, units: 0 };
        t.sales += r[F.net_sale]; t.units += r[F.units];
      });
      return Object.keys(by).map(function (i) { return { item_code: days.items[i][I.code], description: days.items[i][I.description] || days.items[i][I.code], sales: by[i].sales / 100, units: by[i].units }; })
        .sort(function (a, b) { return b.sales - a.sales || (a.item_code < b.item_code ? -1 : 1); }).slice(0, n);
    }
    function span(row, from, to) {
      var had = row.views[name], more = had ? make(from, to, had) : null, views, v;
      if (!more) return row;
      views = Object.assign({}, row.views); v = views[name] = Object.assign({}, had, more);
      if ("sales" in more) {
        if (had.top_items) v.top_items = top(from, to, Math.max(had.top_items.length, 5));
        delete v.top_brands; delete v.returns_documents;
      }
      return Object.assign({}, row, { views: views });
    }
    return Object.assign({}, tables, {
      weeks: (tables.weeks || []).map(function (w) { return span(w, dayNum(w.week_start), dayNum(w.week_end)); }),
      months: (tables.months || []).map(function (m) { return span(m, monthStart(m.month), monthEnd(m.month)); }) });
  }

  /* channelGroupTable(model, month) -> one row per channel group for the month, plus the all-channels row,
   * which is the sum of the rows above it. */
  function channelGroupTable(model, ym) {
    var p = monthPeriod(model, ym), cp = comparePeriod(model, p);
    var linesOnly = cp ? !holdsWholeMonths(model, cp.from, cp.to) : false;
    var all = { sales: 0, cost: 0, fees: 0, units: 0, lineSales: 0, lineFees: 0, unallocatedDiscounts: 0, unallocatedFees: 0, leftOut: null }, nowAll = 0, thenAll = 0;
    var rows = model.groups.map(function (g) {
      var t = totals(model, p.from, p.to, [g.key]);
      ["sales", "cost", "fees", "units", "lineSales", "lineFees", "unallocatedDiscounts", "unallocatedFees"].forEach(function (k) { all[k] += t[k]; });
      var row = { key: g.key, label: g.label, totals: t, change: null, now: null, then: null, thenUnits: null };
      if (cp) {
        row.now = linesOnly ? totals(model, p.from, p.to, [g.key], { itemLinesOnly: true }).sales : t.sales;
        var before = totals(model, cp.from, cp.to, [g.key], { itemLinesOnly: linesOnly });
        row.then = before.sales; row.thenUnits = before.units;
        nowAll += row.now; thenAll += row.then;
        row.change = change(row.now, row.then);
      }
      return row;
    });
    finishTotals(all);
    var cmpWords = cp ? " The change compares net sales with " + (linesOnly ? dayLabel(cp.from) + " to " + dayLabel(cp.to) + ", on item lines only." : monthLabel(cp.month) + ".") : "";
    rows.forEach(function (r) {
      r.share = ratio(r.totals.sales, all.sales);
      r.how = how("Share = this group's net sales / all channels' net sales." + cmpWords,
        [pctSeg("share", r.totals.sales, all.sales, r.share), cp ? changeSeg(r.now, r.then, r.change) : ""]);
    });
    var totalChange = cp ? change(nowAll, thenAll) : null;
    return { month: ym, rows: rows,
      total: { key: "all", label: "All channels", totals: all, share: all.sales > 0 ? 1 : null, change: totalChange,
        how: how("All channels = the sum of the rows above." + cmpWords,
          [sumSeg("net sales", rows.map(function (r) { return r.totals.sales; }), all.sales), cp ? changeSeg(nowAll, thenAll, totalChange) : ""]) },
      compare: cp ? { from: dayIso(cp.from), to: dayIso(cp.to), basis: linesOnly ? "item_lines" : "whole" } : null };
  }

  // ---- Target pace, for channel groups (budgetPace, its name in the code) and for one platform (targetPace).
  // The name of a group beside its target is the one of the Sales targets tab.
  function planName(model, key) { return key === "esales" ? "Shopee + Lazada" : groupLabel(model, key); }
  // ["2027-03", "2027-07", "2027-08"] of one year -> "Mar 2027, Jul to Aug 2027".
  function monthsWords(yms) {
    var runs = [];
    yms.forEach(function (ym) { var last = runs[runs.length - 1]; if (last && addMonths(last[1], 1) === ym) last[1] = ym; else runs.push([ym, ym]); });
    return runs.map(function (x) { return (x[0] === x[1] ? "" : monthLabel(x[0]).slice(0, 3) + " to ") + monthLabel(x[1]); }).join(", ");
  }
  // lacks: [{ name, months }], the targets that do not have every month of their year.
  function lackingMonths(lacks) {
    return { state: "none", missingTargets: lacks.reduce(function (all, x) { return all.concat(x.months); }, []),
      text: "Not shown: no target typed for " + lacks.map(function (x) { return x.name + " in " + monthsWords(x.months); }).join(" and for ") + ".",
      how: "Compared only when all 12 months of the year have a target. A month without one is not counted as 0; type 0 where none is planned." };
  }
  function suppliedLabel(s, what) {
    if (!s || !has(SOURCE_LABELS, s.source)) throw fail("supplied_source", what + " needs source manual or ai_analysis");
    return SOURCE_LABELS[s.source] + (s.note ? ": " + str(s.note) : "");
  }
  /* paceCore: the plan (per month, or an annual figure spread by days) against actual sales to a day.
   * actualByMonth: {ym: cents}; covered(ym): the data holds that whole month (up to asOf in its month). */
  function paceCore(year, planMonths, annual, actualByMonth, covered, asOf, rule) {
    if (asOf < dayNum(year + "-01-01")) return { year: year, state: "not_started", text: "The " + year + " figures start on 1 Jan " + year + ".", assumptions: [], how: how(rule) };
    asOf = Math.min(asOf, dayNum(year + "-12-31"));
    var ymAsOf = monthOf(asOf);
    var months = [], missing = [];
    for (var k = 0; k < 12; k++) months.push(addMonths(year + "-01", k));
    var elapsed = months.filter(function (ym) { return ym <= ymAsOf; });
    elapsed.forEach(function (ym) { if (!covered(ym)) missing.push(ym); });
    var yearDays = dayNum((year + 1) + "-01-01") - dayNum(year + "-01-01"), dayOfYear = asOf - dayNum(year + "-01-01") + 1;
    var dayOfMonth = asOf - monthStart(ymAsOf) + 1, monthDays = monthEnd(ymAsOf) - monthStart(ymAsOf) + 1;
    var plan, expected = 0, expTerms = [], assumptions = [];
    if (planMonths) {
      // planOf has made sure every month is there.
      plan = months.reduce(function (n, ym) { return n + planMonths[ym]; }, 0);
      elapsed.forEach(function (ym) {
        var v = planMonths[ym];
        if (ym < ymAsOf) { expected += v; expTerms.push(tc(v)); }
        else { expected += Math.round(v * dayOfMonth / monthDays); expTerms.push(tc(v) + " x " + dayOfMonth + " / " + monthDays); }
      });
      assumptions.push(monthLabel(ymAsOf) + " counts pro rata by day: " + dayOfMonth + " of " + monthDays + " days.");
    } else {
      plan = annual;
      expected = Math.round(annual * dayOfYear / yearDays);
      expTerms.push(tc(annual) + " x " + dayOfYear + " / " + yearDays);
      assumptions.push("The annual figure is spread evenly by day: " + dayOfYear + " of " + yearDays + " days.");
    }
    var out = { year: year, asOf: dayIso(asOf), plan: plan, expectedToDate: expected, assumptions: assumptions };
    var expSeg = "expected to date " + expTerms.join(" + ") + " = " + formatCents(expected);
    if (missing.length) {
      out.state = "missing_actuals";
      out.missingMonths = missing;
      out.text = "Actual sales for " + missing.map(monthLabel).join(", ") + " are not in the data, so the pace is not shown.";
      out.how = how(rule + " " + out.text);
      return out;
    }
    var actualTerms = elapsed.map(function (ym) { return actualByMonth[ym] || 0; });
    var actual = actualTerms.reduce(function (n, v) { return n + v; }, 0);
    var daysLeft = dayNum((year + 1) + "-01-01") - asOf - 1, monthsLeft = daysLeft / yearDays * 12;
    out.actualToDate = actual;
    out.gap = actual - expected;
    out.state = out.gap >= 0 ? "ahead" : "behind";
    out.remaining = plan - actual;
    out.monthsLeft = Math.round(monthsLeft * 100) / 100;
    out.neededPerMonth = daysLeft > 0 ? Math.round(out.remaining / monthsLeft) : null;
    out.how = how(rule + " Gap = actual to date - expected to date. Needed per month = (the year's figure - actual to date) / months left (days left / days in the year x 12).", [
      expSeg, sumSeg("actual to date", actualTerms, actual), "gap " + tc(actual) + " - " + tc(expected) + " = " + formatCents(out.gap),
      out.neededPerMonth === null ? "" : "needed per month (" + tc(plan) + " - " + tc(actual) + ") / (" + daysLeft + " / " + yearDays + " x 12) = " + formatCents(out.neededPerMonth)
    ]);
    return out;
  }
  function planOf(s, what) {
    var year = s.year;
    if (typeof year !== "number" || Math.round(year) !== year) throw fail("supplied_shape", what + " year");
    if (s.months) {
      var pm = {};
      Object.keys(s.months).forEach(function (ym) {
        checkMonth(ym);
        if (+ym.slice(0, 4) !== year) throw fail("supplied_shape", what + " month " + ym + " is not in " + year);
        pm[ym] = intCents(s.months[ym], what + " " + ym);
      });
      // Every month of the year must be given (an explicit 0 is fine): a missing month is named, never counted as 0.
      var lacks = [];
      for (var k = 0; k < 12; k++) if (!has(pm, addMonths(year + "-01", k))) lacks.push(addMonths(year + "-01", k));
      return { year: year, months: pm, annual: null, lacks: lacks };
    }
    if (has(s, "annual_cents")) return { year: year, months: null, annual: intCents(s.annual_cents, what + " annual"), lacks: [] };
    throw fail("supplied_shape", what + " needs months or annual_cents");
  }

  /* budgetPace(model, supplied, sel) -> sales against the target for the picked channel groups.
   * supplied: null, or { budget: { source, note, year, groups: { <group key, or a BUDGET_JOINS key>: { months: {ym: cents} }
   * or { annual_cents } } } }. A joint figure counts only when all of its groups are picked. sel: { asOfMonth, channels }. The as-of day is the file's last day in its
   * last month, else the month end. */
  function budgetPace(model, supplied, sel) {
    var b = supplied && supplied.budget;
    var pick = selection(sel.channels || [], groupOptions(model)), keys = pick.values;
    var nameOf = function (k) { return planName(model, k); }, channelsLabel = selectionLabel(pick, nameOf, "All channels");
    if (!b) return { state: "none", text: NO_TARGET, channels: channelsLabel, how: NO_TARGET_HOW };
    var label = suppliedLabel(b, "budget");
    var plansFor = {};    // budget key -> the picked groups it covers
    Object.keys(b.groups || {}).forEach(function (k) {
      var parts = has(BUDGET_JOINS, k) ? BUDGET_JOINS[k] : [k];
      if (parts.some(function (x) { return groupOptions(model).indexOf(x) < 0; })) throw fail("supplied_shape", "budget group " + k + " is not a channel group");
      if (parts.length > 1 && parts.some(function (x) { return has(b.groups, x); })) throw fail("supplied_shape", "budget group " + k + " is also given in parts");
      if (parts.every(function (x) { return keys.indexOf(x) >= 0; })) plansFor[k] = parts;
    });
    var budgeted = [].concat.apply([], Object.keys(plansFor).map(function (k) { return plansFor[k]; }));
    var lacking = keys.filter(function (k) { return budgeted.indexOf(k) < 0; });
    if (lacking.length) {
      return { state: "none", label: label, channels: channelsLabel, text: NO_TARGET + " for " + lacking.map(nameOf).join(", ") + ".",
        how: "Compared only when every picked channel group has a target." };
    }
    var lacks = [], plans = Object.keys(plansFor).map(function (k) {
      var pl = planOf(Object.assign({ year: b.year }, b.groups[k]), "budget " + k);
      if (pl.lacks.length) lacks.push({ name: plansFor[k].map(nameOf).join(" + "), months: pl.lacks });
      return pl;
    });
    if (lacks.length) return Object.assign(lackingMonths(lacks), { label: label, channels: channelsLabel });
    var byMonth = plans.every(function (pl) { return pl.months; }), annualOnly = plans.every(function (pl) { return !pl.months; });
    if (!byMonth && !annualOnly) throw fail("supplied_shape", "budget groups mix monthly and annual figures");
    var planMonths = null, annual = 0;
    plans.forEach(function (pl) {
      if (pl.months) { planMonths = planMonths || {}; Object.keys(pl.months).forEach(function (ym) { planMonths[ym] = (planMonths[ym] || 0) + pl.months[ym]; }); }
      else annual += pl.annual;
    });
    var ymAsOf = checkMonth(sel.asOfMonth), asOf = Math.min(monthEnd(ymAsOf), model.dataTo);
    if (asOf < monthStart(ymAsOf)) throw fail("month_not_in_data", ymAsOf);
    var actual = {};
    model.months.forEach(function (ym) { if (ym <= ymAsOf) { var mp = monthPeriod(model, ym); actual[ym] = totals(model, mp.from, mp.to, keys).sales; } });
    var covered = function (ym) { return model.dataFrom <= monthStart(ym) && model.months.indexOf(ym) >= 0; };
    var out = paceCore(b.year, planMonths, annual, actual, covered, asOf,
      "Expected to date = the target for the months so far" + (planMonths ? ", the current month pro rata by day." : ", spread evenly by day.") +
      " Actual = AC2 net sales for " + channelsLabel + ". The target is a " + label + ".");
    out.label = label;
    out.channels = channelsLabel;
    out.assumptions.unshift("Actual = AC2 sales ex-GST after vouchers, for " + out.channels + ".");
    return out;
  }

  /* targetPace(feed, supplied, sel) -> a platform's net sales against its target (Shopee first).
   * supplied: null, or { targets: { source, note, year, platforms: { Shopee: { months } or { annual_cents } } } }.
   * sel: { platform, asOfMonth }. Actual = the feed's sales for the platform. */
  function targetPace(feed, supplied, sel) {
    var t = supplied && supplied.targets;
    var platform = str(sel.platform);
    if (feed.platforms.indexOf(platform) < 0) throw fail("selection_unknown", platform);
    if (!t || !t.platforms || !t.platforms[platform]) {
      return { state: "none", platform: platform, text: NO_TARGET + (t ? " for " + platform + "." : ""), how: NO_TARGET_HOW };
    }
    var label = suppliedLabel(t, "target");
    var pl = planOf(Object.assign({ year: t.year }, t.platforms[platform]), "target " + platform);
    if (pl.lacks.length) return Object.assign(lackingMonths([{ name: platform, months: pl.lacks }]), { platform: platform, label: label });
    var ymAsOf = checkMonth(sel.asOfMonth), last = feed.months.length ? feed.months[feed.months.length - 1].month : null;
    // The last finished day the figures count (hub_finished.js writes it), else the day the feed was read.
    var asOf = ymAsOf === last && (feed.dataTo !== null || feed.asOf) ? (feed.dataTo !== null ? feed.dataTo : dayNum(feed.asOf)) : monthEnd(ymAsOf);
    if (monthOf(asOf) !== ymAsOf) asOf = monthEnd(ymAsOf);
    var actual = {};
    feed.months.forEach(function (m) { actual[m.month] = m.platforms[platform].sales; });
    var covered = function (ym) {
      return feed.months.some(function (m) { return m.month === ym; }) && (feed.dataFrom === null || feed.dataFrom <= monthStart(ym));
    };
    var out = paceCore(pl.year, pl.months, pl.annual, actual, covered, asOf,
      "Expected to date = the target for the months so far" + (pl.months ? ", the current month pro rata by day." : ", spread evenly by day.") +
      " Actual = " + platform + " sales, ex-GST after vouchers and returns (the platform's own \"net sales\" may be defined differently). The target is a " + label + ".");
    out.label = label;
    out.platform = platform;
    out.assumptions.unshift("Actual = " + platform + " sales, ex-GST after vouchers and returns. The platform's own \"net sales\" may be defined differently.");
    if (out.state === "behind") out.text = platform + " behind target pace by S$" + formatCents(-out.gap) + ".";
    else if (out.state === "ahead") out.text = platform + " on or ahead of target pace by S$" + formatCents(out.gap) + ".";
    return out;
  }

  // ---- Marketplace report (its old name, Monthly report, stays in the ids and saved copies): laid out like the monthly Esales email.
  // The result is plain data, so H3 can keep it as a version and build the email, PDF and Excel file from it.
  var UNMATCHED_ITEM = "Product not matched in AutoCount";
  var UNMATCHED_NOTE = UNMATCHED_ITEM + " = AutoCount's Default Item: the order's product code is not in AutoCount. Its cost is missing, so its margin reads too high.";
  function topBy(rows, key, n) {
    var by = {};
    rows.forEach(function (r) {
      var k = r[key];
      var o = by[k] || (by[k] = { key: k, description: r.description, brand: r.brand, units: 0, netSale: 0, profitAfterFees: 0, parts: [] });
      o.units += r.units; o.netSale += r.netSale; o.profitAfterFees += r.profitAfterFees; o.parts.push(r);
    });
    return Object.keys(by).map(function (k) {
      var o = by[k];
      o.marginAfterFees = ratio(o.profitAfterFees, o.netSale);
      o.how = how("Each platform's figures added together; margin = profit after fees / net sales.", [
        sumSeg("net sales", o.parts.map(function (x) { return x.netSale; }), o.netSale),
        sumSeg("profit after fees", o.parts.map(function (x) { return x.profitAfterFees; }), o.profitAfterFees),
        pctSeg("margin", o.profitAfterFees, o.netSale, o.marginAfterFees)]);
      delete o.parts;
      return o;
    }).sort(function (a, b) { return b.profitAfterFees - a.profitAfterFees || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0); })
      .slice(0, n);
  }
  /* marketingOf(mk, ym, ps, names, after, sales) -> the marketing costs of one month beside the profit after fees. mk =
   * XBHubMarketing.toSupplied(): { months: { ym: { platform: [{ id, name, says, from, cents (null: not in yet), final, completeTo, note }] } },
   * waiting: why there are none, while they load or when they cannot be used }. What is not in stays null through every sum. */
  function marketingOf(mk, ym, ps, names, after, sales) {
    var m = (mk.months || {})[ym], label = monthLabel(ym), before = " Every margin in this report is before them.";
    if (mk.waiting) return { state: "waiting", text: str(mk.waiting) + before, how: "" };
    if (!m) return { state: "missing", text: "The marketing costs of " + label + " are not in yet: the month" + NO_ROW + before, how: "" };
    var parts = [], sources = [], sum = function (list) { return list.length && list.every(function (v) { return v !== null; }) ? list.reduce(function (n, v) { return n + v; }, 0) : null; };
    ps.forEach(function (p) {
      (m[p] || []).forEach(function (x) {
        var c = x.cents === null ? null : intCents(x.cents, "marketing " + ym + " " + x.name);
        if (c !== null && c < 0) throw fail("supplied_shape", "marketing " + ym + " " + x.name + " is a cost: give it as a positive amount");
        var from = str(x.from);
        if (c !== null && !from) throw fail("supplied_source", "marketing " + ym + " " + x.name + " needs its source");
        if (from && sources.indexOf(from) < 0) sources.push(from);
        parts.push({ id: str(x.id), platform: p, name: str(x.name), says: str(x.says) + (from ? " From " + from + "." : ""), cents: c, final: x.final === true, completeTo: str(x.completeTo), note: str(x.note) });
      });
    });
    var spend = ps.map(function (p) { return sum(parts.filter(function (x) { return x.platform === p; }).map(function (x) { return x.cents; })); });
    spend.push(sum(spend));
    var net = after.map(function (v, i) { return spend[i] === null ? null : v - spend[i]; }), margin = net.map(function (v, i) { return v === null ? null : ratio(v, sales[i]); });
    var known = names.map(function (n, i) { return i; }).filter(function (i) { return spend[i] !== null; });
    // What is not final, with its day and its reason; costs with the same words are named together.
    var open = [], days = parts.map(function (x) { return x.completeTo; }).sort();
    parts.filter(function (x) { return x.cents !== null && !x.final; }).forEach(function (x) {
      var says = (x.completeTo ? "complete up to " + dayLabel(dayNum(x.completeTo)) + ". " : "") + x.note.replace(/([^.!?])$/, "$1."), same = open.filter(function (o) { return o.says === says; })[0];
      if (same) same.names.push(x.name); else open.push({ names: [x.name], says: says });
    });
    var status = (open.length ? ["Not final yet."] : parts.every(function (x) { return x.final; }) ? ["Final, complete up to " + dayLabel(dayNum(days[0])) + "."] : [])
      .concat(open.map(function (o) { return o.names.join(" and ") + ": " + o.says; }), parts.filter(function (x) { return x.cents === null; }).map(function (x) { return x.name + " is not in yet: it" + NO_ROW; }));
    return { state: "supplied", from: sources.join(" and "), parts: parts, spend: spend, profitAfterFees: after, marginAfterFees: after.map(function (v, i) { return ratio(v, sales[i]); }), profitAfterMarketing: net, marginAfterMarketing: margin,
      text: "S$ without GST. A minus is a cost. " + status.join(" "),
      how: how("Profit after fees and marketing = profit after fees - the marketing costs; margin = that / sales. The costs come from " + sources.join(" and ") + ": SiteGiant and AutoCount do not have them.",
        known.map(function (i) { return names[i] + " " + tc(after[i]) + " - " + tc(spend[i]) + " = " + formatCents(net[i]); })
          .concat(known.map(function (i) { return pctSeg(names[i] + " margin", net[i], sales[i], margin[i]); }))) };
  }

  /* monthlyReport(feed, ym, opts) -> the report's tables for one month. opts: { supplied, model,
   * budgetChannels, targetPlatform, top, basis }. basis = XBHubFigures.basis() of the month: its line goes beside the margins, the
   * rest into the notes. The Total / Whole month columns are the sums of the platform
   * columns, so every table adds up. */
  function monthlyReport(feed, ym, opts) {
    opts = opts || {};
    var m = feedMonth(feed, checkMonth(ym)), ps = feed.platforms, top = opts.top || DEFAULTS.top;
    var names = ps.concat(["whole month"]);
    var sum = function (k) { return ps.reduce(function (n, p) { return n + m.platforms[p][k]; }, 0); };
    var expenseRows = m.feeLines.map(function (r) {
      return { id: r.id, name: r.name, says: FE.line(r.id).says, values: ps.map(function (p) { return r.byPlatform[p]; }), total: r.total,
        how: how("Total = the platforms added together.", [sumSeg("total", ps.map(function (p) { return r.byPlatform[p]; }), r.total)]) };
    });
    var expenseTotal = { name: "Total expenses (net)", values: ps.map(function (p) { return m.platforms[p].fees; }), total: sum("fees") };
    expenseTotal.how = how("Total expenses = the fee lines above added together; the Total column = the platforms added together.",
      ps.map(function (p, i) { return sumSeg(p, m.feeLines.map(function (r) { return r.byPlatform[p]; }), expenseTotal.values[i]); })
        .concat([sumSeg("total", expenseTotal.values, expenseTotal.total)]));
    var col = function (k) { return ps.map(function (p) { return m.platforms[p][k]; }).concat([sum(k)]); };
    var sales = col("sales"), cost = col("cost"), before = col("profit_before_fees"), fees = col("fees"), after = col("profit_after_fees");
    var pcts = function (a) { return a.map(function (v, i) { return ratio(v, sales[i]); }); };
    var check = before.map(function (v, i) { return v + fees[i] - after[i]; });
    if (check.some(function (c) { return c !== 0; })) throw fail("report_inconsistent", ym + " profit before fees + expenses - profit after fees is not 0");
    var mb = pcts(before), ep = pcts(fees.map(function (v) { return -v; })), ma = pcts(after);
    var lastSum = function (label, arr) { return sumSeg(label, arr.slice(0, ps.length), arr[ps.length]); };
    var each = function (fn) { return names.map(function (n, i) { return fn(n, i); }); };
    var summary = [
      { key: "sales", label: "Sales", cents: sales,
        how: how("Sales = the month's sales ex-GST, after vouchers and returns, before platform fees. Whole month = the platforms added together.", [lastSum("whole month", sales)]) },
      { key: "profit_before_fees", label: "Profit before fees", cents: before,
        how: how("Profit before fees = sales - AutoCount stock cost.", each(function (n, i) { return n + " " + tc(sales[i]) + " - " + tc(cost[i]) + " = " + formatCents(before[i]); })) },
      { key: "margin_before_fees", label: "Margin before fees", ratio: mb,
        how: how("Margin before fees = profit before fees / sales.", each(function (n, i) { return pctSeg(n, before[i], sales[i], mb[i]); })) },
      { key: "expenses", label: "Total expenses (net)", cents: fees,
        how: how("Total expenses = the fee lines in the expense table; a cost is a minus, money back is a plus.", [lastSum("whole month", fees)]) },
      { key: "expenses_pct", label: "Expenses as % of sales", ratio: ep,
        how: how("Expenses as % of sales = total expenses (as a positive cost) / sales.", each(function (n, i) { return pctSeg(n, -fees[i], sales[i], ep[i]); })) },
      { key: "profit_after_fees", label: "Profit after fees", cents: after,
        how: how("Profit after fees = profit before fees + total expenses.", each(function (n, i) { return n + " " + tc(before[i]) + " + " + tc(fees[i]) + " = " + formatCents(after[i]); })) },
      { key: "margin_after_fees", label: "Margin after fees", ratio: ma,
        how: how("Margin after fees = profit after fees / sales.", each(function (n, i) { return pctSeg(n, after[i], sales[i], ma[i]); })) }
    ];
    var marketing = { state: "none", text: NOTE_MARKETING, how: "No marketing figure has been supplied; AutoCount does not hold the ads bought on the platforms." };
    var mk = opts.supplied && opts.supplied.marketing;
    if (mk) marketing = marketingOf(mk, ym, ps, names, after, sales);
    var allFinal = ps.every(function (p) { return m.status[p].state === "final"; });
    // Targets need the item days model for their actuals: never report "No target typed yet" when there are some.
    if (opts.supplied && opts.supplied.budget && !opts.model) throw fail("model_missing", "targets were supplied but the item days model was not passed");
    var pace = {
      budget: opts.model ? budgetPace(opts.model, opts.supplied || null, { asOfMonth: ym, channels: opts.budgetChannels || ["esales"] })
        : { state: "none", text: NO_TARGET, how: NO_TARGET_HOW },
      target: targetPace(feed, opts.supplied || null, { platform: opts.targetPlatform || ps[0], asOfMonth: ym })
    };
    return {
      month: ym, label: m.label, title: "Esales report: " + monthLabel(ym), platforms: ps,
      status: ps.map(function (p) { return { platform: p, state: m.status[p].state, text: statusText(m.status[p]), restatedAfterFinal: m.status[p].restated }; }),
      allFinal: allFinal,
      expenses: { columns: ps.concat(["Total"]), note: "S$ without GST. A minus is a cost. A plus is money back.", rows: expenseRows, total: expenseTotal },
      summary: { columns: ps.concat(["Whole month"]), rows: summary, check: check },
      marketing: marketing, pace: pace,
      topBrands: topBy(m.brands, "key", top), topItems: topBy(m.items, "key", top), basis: opts.basis ? opts.basis.line : "",
      notes: [NOTE_SALES].concat(marketing.state === "supplied" ? [NOTE_REPAID] : [], ["Margin = profit / sales (sales before fees).", feed.months.some(function (x) { return x.site.length > 0; }) ? NOTE_RETURNS : "Figures include credit notes dated in the month, so reversed fees on returns appear as positive amounts."])
        .concat(opts.basis ? opts.basis.more.filter(function (n) { return n !== NOTE_RETURNS; }) : [], feed.costNote ? [feed.costNote] : [], m.costMoved && !m.site.length ? [costMovedText(m)] : [])
    };
  }

  // ---- Report mode (#246 H3): the report as display tables, the frozen "sent" copy, what changed since,
  // and the copy for email. The screen, the email copy, the PDF and the frozen copy are all drawn from the
  // one reportTables() result, so they always show the same figures, formatted once, here.
  var REPORT_TABLES_SCHEMA = "xb.hub.report_tables", SENT_SCHEMA = "xb.hub.sent_report";
  // Several metrics that share one rule: "<rule> Here: <label>: <sum>; <label>: <sum>."
  function joinHow(rule, items) {
    var segs = [];
    items.forEach(function (it) {
      var h = str(it.how), i = h.indexOf(" Here: ");
      if (i < 0) return;
      h.slice(i + 7).replace(/\.$/, "").split("; ").forEach(function (s) { segs.push(it.label + ": " + s); });
    });
    return how(rule, segs);
  }
  function paceCell(p) {
    if (p.state !== "ahead" && p.state !== "behind") return str(p.text);
    return "Actual to date " + formatCents(p.actualToDate) + " against " + formatCents(p.expectedToDate) + " expected to date: " +
      (p.gap >= 0 ? "ahead by " : "behind by ") + formatCents(Math.abs(p.gap)) + " (" + str(p.label) + ")";
  }
  /* reportTables(report) -> { schema, version, month, title, unit, status, allFinal, tables, notes } from
   * monthlyReport(). Every cell is a display string. tables: [{ key, title, note, columns, rows: [{ id, label,
   * cells, total }], text, how: [strings] }], in the email's order: expenses, sales and margins, marketing,
   * sales targets, top brands, top items. Row ids are unique within a table (they key the diff). */
  function reportTables(r) {
    if (!r || !r.expenses || !r.summary) throw fail("report_missing");
    var fc = formatCents, fp = function (v) { return v === null || v === undefined ? "n/a" : formatPct(v); };
    var ps = r.platforms, tables = [];
    tables.push({ key: "expenses", title: "1. Expenses by fee line", note: r.expenses.note, columns: ["Fee line"].concat(r.expenses.columns),
      rows: r.expenses.rows.map(function (x) { return { id: x.id, label: x.name, says: x.says, cells: x.values.concat([x.total]).map(fc), total: false }; })
        .concat([{ id: "total", label: r.expenses.total.name, cells: r.expenses.total.values.concat([r.expenses.total.total]).map(fc), total: true }]),
      how: [joinHow("Each fee line's Total = the platforms added together.", r.expenses.rows.map(function (x) { return { label: x.name, how: x.how }; })), r.expenses.total.how] });
    tables.push({ key: "summary", title: "2. Sales, profit and margin", note: "S$ ex-GST. Margins and expenses are % of sales." + (r.basis ? " " + r.basis : ""), columns: [""].concat(r.summary.columns),
      rows: r.summary.rows.map(function (x) {
        return { id: x.key, label: x.label, cells: x.cents ? x.cents.map(fc) : x.ratio.map(fp), total: x.key === "profit_after_fees" || x.key === "margin_after_fees" };
      }),
      how: r.summary.rows.map(function (x) { return x.how; }) });
    var mk = r.marketing;
    if (mk.state === "supplied") {
      var cost = function (c) { return c === null ? NOT_IN : fc(-c || 0); }, there = function (list, show) { return list.map(function (v, i) { return mk.spend[i] === null ? NOT_IN : show(v); }); };
      tables.push({ key: "marketing", title: "Marketing costs, from " + mk.from, note: mk.text, columns: ["Marketing cost"].concat(r.summary.columns),
        rows: mk.parts.map(function (x) { return { id: x.id, label: x.name, says: x.says, cells: ps.map(function (p) { return p === x.platform ? cost(x.cents) : NOT_ITS; }).concat([cost(x.cents)]), total: false }; })
          .concat([{ id: "spend", label: "Marketing costs together", cells: mk.spend.map(cost), total: true },
            { id: "profit_after_fees", label: "Profit after fees", cells: mk.profitAfterFees.map(fc), total: false },
            { id: "profit_after_marketing", label: "Profit after fees and marketing", cells: there(mk.profitAfterMarketing, fc), total: true },
            { id: "margin_after_fees", label: "Margin after fees", cells: mk.marginAfterFees.map(fp), total: false },
            { id: "margin_after_marketing", label: "Margin after fees and marketing", cells: there(mk.marginAfterMarketing, fp), total: true }]),
        how: [mk.how] });
    } else if (mk.state !== "none") {
      tables.push({ key: "marketing", title: "Marketing costs", text: mk.text, columns: [], rows: [], how: [] });
    } else {
      tables.push({ key: "marketing", title: "Marketing spend", text: mk.text + " AutoCount does not hold the ads bought on the platforms, so the margins above are before marketing.", columns: [], rows: [], how: [] });
    }
    var bud = r.pace.budget, tgt = r.pace.target;
    tables.push({ key: "pace", title: "3. Sales targets", columns: ["", "Pace"],
      rows: [{ id: "budget", label: "Target" + (bud.channels ? " (" + bud.channels + ")" : ""), cells: [paceCell(bud)], total: false },
        { id: "target", label: "Target" + (tgt.platform ? " (" + tgt.platform + ")" : ""), cells: [paceCell(tgt)], total: false }],
      how: [bud.how, tgt.how] });
    var topRows = function (list, units) {
      return list.map(function (x) {
        return { id: x.key, label: units ? x.key + (x.description ? " " + x.description : "") : x.key,
          cells: (units ? [formatUnits(x.units)] : [fc(x.netSale)]).concat([fc(x.profitAfterFees), fp(x.marginAfterFees)]), total: false };
      });
    };
    // The builder's word for AutoCount's placeholder item (sales_margin_model.UNMATCHED_ITEM).
    var unmatched = function (list) {
      return list.some(function (x) { return x.brand === UNMATCHED_ITEM; }) ? " " + UNMATCHED_NOTE : "";
    };
    tables.push({ key: "brands", title: "4. Top brands by margin after fees", note: ps.join(" + ") + ". The " + r.topBrands.length + " brands with the highest profit after fees." + unmatched(r.topBrands),
      columns: ["Brand", "Sales", "Profit after fees", "Margin after fees"], rows: topRows(r.topBrands, false),
      how: [joinHow("Each brand's platforms added together; margin = profit after fees / sales.", r.topBrands.map(function (x) { return { label: x.key, how: x.how }; }))] });
    tables.push({ key: "items", title: "5. Top items by margin after fees", note: ps.join(" + ") + ". The " + r.topItems.length + " items with the highest profit after fees." + unmatched(r.topItems),
      columns: ["Item", "Units", "Profit after fees", "Margin after fees"], rows: topRows(r.topItems, true),
      how: [joinHow("Each item's platforms added together; margin = profit after fees / sales.", r.topItems.map(function (x) { return { label: x.key, how: x.how }; }))] });
    return {
      schema: REPORT_TABLES_SCHEMA, version: 1, month: r.month, title: "Esales report: " + monthLabel(r.month), unit: "S$ ex-GST",
      status: r.status.map(function (s) { return { platform: s.platform, state: s.state, text: s.text }; }), allFinal: r.allFinal,
      tables: tables, notes: r.notes.slice()
    };
  }

  /* reportSnapshot(view, meta) -> the frozen copy of a report version. meta: { savedAt (ISO
   * time), dataAsOf, builtAt } from the page (this module has no clock). Strings only, no functions. */
  function reportSnapshot(view, meta) {
    if (!view || view.schema !== REPORT_TABLES_SCHEMA) throw fail("snapshot_shape", "not a report view");
    meta = meta || {};
    if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(str(meta.savedAt))) throw fail("snapshot_shape", "savedAt");
    var doc = { schema: SENT_SCHEMA, version: 1, month: view.month, title: view.title, unit: view.unit, savedAt: str(meta.savedAt),
      dataAsOf: str(meta.dataAsOf), builtAt: str(meta.builtAt), status: view.status, tables: view.tables, notes: view.notes };
    // A plain JSON copy, checked as a reader would check it, so a copy that saves is a copy that reads back.
    return parseSnapshot(JSON.parse(JSON.stringify(doc)), view.month);
  }
  var SNAP_LIMITS = { tables: 20, rows: 200, cols: 10, text: 4000 };
  /* parseSnapshot(doc, month) -> the frozen copy, checked field by field (it comes back from shared storage,
   * so it is treated as untrusted data and shown as text only). Throws snapshot_shape. */
  function parseSnapshot(doc, ym) {
    var bad = function (what) { return fail("snapshot_shape", what); };
    var text = function (v, what, empty) {
      if (typeof v !== "string" || v.length > SNAP_LIMITS.text || (!empty && !v)) throw bad(what);
      return v;
    };
    var list = function (v, max, what) { if (!Array.isArray(v) || v.length > max) throw bad(what); return v; };
    if (!doc || typeof doc !== "object" || doc.schema !== SENT_SCHEMA) throw bad("schema");
    if (doc.version !== 1) throw fail("snapshot_version", str(doc.version));
    if (doc.month !== checkMonth(ym)) throw bad("month");
    var seen = {};
    var out = { schema: SENT_SCHEMA, version: 1, month: doc.month, title: text(doc.title, "title"), unit: text(doc.unit, "unit"),
      savedAt: text(doc.savedAt, "savedAt"), dataAsOf: text(doc.dataAsOf, "dataAsOf", true), builtAt: text(doc.builtAt, "builtAt", true),
      status: list(doc.status, 10, "status").map(function (s) {
        if (!s || (s.state !== "final" && s.state !== "provisional")) throw bad("status");
        return { platform: text(s.platform, "status platform"), state: s.state, text: text(s.text, "status text") };
      }),
      tables: list(doc.tables, SNAP_LIMITS.tables, "tables").map(function (t, ti) {
        var w = "table " + ti;
        if (!t || typeof t !== "object") throw bad(w);
        var key = text(t.key, w + " key");
        if (seen[key]) throw bad(w + " key repeated");
        seen[key] = 1;
        var cols = list(t.columns, SNAP_LIMITS.cols, w + " columns").map(function (c) { return text(c, w + " column", true); });
        var ids = {};
        var o = { key: key, title: text(t.title, w + " title"), columns: cols,
          rows: list(t.rows, SNAP_LIMITS.rows, w + " rows").map(function (r, ri) {
            if (!r || typeof r !== "object") throw bad(w + " row " + ri);
            var id = text(r.id, w + " row id");
            if (ids[id]) throw bad(w + " row id repeated");
            ids[id] = 1;
            var cells = list(r.cells, SNAP_LIMITS.cols, w + " cells").map(function (c) { return text(c, w + " cell", true); });
            if (cells.length !== cols.length - 1) throw bad(w + " row " + ri + " has " + cells.length + " cells for " + cols.length + " columns");
            var row = { id: id, label: text(r.label, w + " row label", true), cells: cells, total: r.total === true };
            if (r.says !== undefined) row.says = text(r.says, w + " row says", true);     // versions kept before Dec 2026 have none
            return row;
          }),
          how: list(t.how || [], SNAP_LIMITS.rows, w + " how").map(function (h) { return text(h, w + " how", true); }) };
        if (t.note !== undefined) o.note = text(t.note, w + " note", true);
        if (t.text !== undefined) o.text = text(t.text, w + " text", true);
        return o;
      }),
      notes: list(doc.notes || [], 20, "notes").map(function (n) { return text(n, "note", true); })
    };
    return out;
  }

  /* reportDiff(sent, now) -> what changed since that version: cells by table, row id and column
   * name; rows in one copy only; tables in one copy only. sent and now: reportTables() or parseSnapshot()
   * results. same: true when every table, row and cell is unchanged. */
  function reportDiff(sent, now) {
    var cells = [], added = [], removed = [], tables = [];
    var byKey = function (v) { var m = {}; v.tables.forEach(function (t) { m[t.key] = t; }); return m; };
    var a = byKey(sent), b = byKey(now);
    sent.tables.forEach(function (t) { if (!b[t.key]) tables.push({ table: t.key, title: t.title, change: "only in the earlier version" }); });
    now.tables.forEach(function (t) {
      var s = a[t.key];
      if (!s) { tables.push({ table: t.key, title: t.title, change: "not in the earlier version" }); return; }
      // Marketing costs come in after the month: that is one change, not one for each row. Without figures on both sides only words differ.
      if (t.key === "marketing" && !(s.rows.length && t.rows.length)) {
        if (s.rows.length || t.rows.length) tables.push({ table: t.key, title: t.title, change: t.rows.length ? "came in" : "went out" });
        return;
      }
      if (str(s.text) !== str(t.text)) tables.push({ table: t.key, title: t.title, change: "text changed" });
      var rowsA = {}, rowsB = {};
      s.rows.forEach(function (r) { rowsA[r.id] = r; });
      t.rows.forEach(function (r) { rowsB[r.id] = r; });
      s.rows.forEach(function (r) { if (!rowsB[r.id]) removed.push({ table: t.key, title: t.title, id: r.id, label: r.label }); });
      t.rows.forEach(function (r) {
        var o = rowsA[r.id];
        if (!o) { added.push({ table: t.key, title: t.title, id: r.id, label: r.label }); return; }
        t.columns.slice(1).forEach(function (col, j) {
          var k = s.columns.indexOf(col), was = k > 0 ? o.cells[k - 1] : undefined;
          if (was !== r.cells[j] && !(t.key === "pace" && noTarget(str(was)) && noTarget(r.cells[j]))) cells.push({ table: t.key, title: t.title, id: r.id, label: r.label, column: col, sent: was === undefined ? "" : was, now: r.cells[j] });
        });
      });
    });
    return { same: !cells.length && !added.length && !removed.length && !tables.length, cells: cells, addedRows: added, removedRows: removed, tables: tables };
  }
  /* giftPieces(month) -> { rows, pieces, orders, unknown } of one month of the margin feed: its free gifts (zero price), each row
   * with its pieces. The feed's list has none, so they come from the gift's own line in the month's documents, each line
   * once. A gift without such a line has pieces null and is counted in unknown. */
  function giftPieces(month) {
    var lines = {}, docs = {}, pieces = 0, unknown = 0;
    month.orders.forEach(function (o) { o.documents.forEach(function (d) { d.products.forEach(function (p) {
      if (Math.round(p[3] * 100) !== 0) return;
      var k = d.doc_no + "|" + p[0];
      (lines[k] = lines[k] || []).push(p[2]);
    }); }); });
    var rows = month.issues.giveaways.map(function (g) {
      var n = (lines[g.doc_no + "|" + g.item_code] || []).shift();
      docs[g.doc_no] = 1;
      if (n === undefined) unknown++; else pieces += n;
      return Object.assign({}, g, { pieces: n === undefined ? null : n });
    });
    return { rows: rows, pieces: pieces, orders: Object.keys(docs).length, unknown: unknown };
  }

  // The first few of a list by name, one a line, and how many more there are.
  function named(rows, words) {
    var more = rows.length - DEFAULTS.named;
    return rows.slice(0, DEFAULTS.named).map(words).concat(more > 0 ? ["And " + more + " more."] : []).join("\n");
  }
  // A file's own time in words, "9 Nov 2026, 02:40": the clock of its offset, which is Singapore's.
  function stampWords(iso) { iso = str(iso); return dayLabel(dayNum(iso.slice(0, 10))) + (iso.length > 15 ? ", " + iso.slice(11, 16) : ""); }

  // ---- Home alerts (plan r2 section 9, without AR and AP: owner, 9 Dec 2026), in the plan's order. A
  // source the page has not loaded gives a "Not loaded" line instead of disappearing.
  function notLoaded(kind, title, page) {
    return { kind: kind, level: "idle", word: "Not loaded", name: title, title: title + " not loaded on this page", detail: "", page: page, how: "The page has not read this file yet." };
  }

  /* The products behind Home's "sold out" alert: they sold out fast and are still out (lostDemand), sold at least soldOutMin before
   * that, and their stock record is sound. row = one of salesClearSpeed. Clear speed shows the same ones by the same rule. */
  function soldOut(row) { return row.lostDemand && row.lostUnits >= DEFAULTS.soldOutMin && !row.flags.some(function (f) { return UNSOUND.indexOf(f) >= 0; }); }

  // An item's name for a reader: the style, its colour and its size; the filler word DEFAULT is neither.
  function itemName(ix, code) {
    var parts = ix ? [ix.styleName || ix.description, ix.colour, ix.size].filter(function (x) { return x && x.toUpperCase() !== "DEFAULT"; }) : [];
    return parts.join(" \u00b7 ") || code;
  }

  /* topSellerStock(model, index, sel, opts) -> the period's top sellers by units with their stock now.
   * index: XBTopSellers.parseStockIndex(...) (items byCode with stockNow over sellable locations).
   * sel: { from, to (ISO days), channels }. opts: { top, lowCoverWeeks, onOrder (open purchase order units by item code in
   * capitals; null: not known) }. sellerStock(units, index, from, to, opts): the same for units already counted by item. */
  function topSellerStock(model, index, sel, opts) {
    opts = opts || {};
    if (!index || !index.byCode) throw fail("index_missing");
    var keys = selection(sel.channels || [], groupOptions(model)).values;
    var from = Math.max(dayNum(sel.from), model.dataFrom), to = Math.min(dayNum(sel.to), model.dataTo), days = to - from + 1;
    if (days < 1) throw fail("period", "end before start");
    var units = {};
    model.rows.forEach(function (r) { if (r.day >= from && r.day <= to && keys.indexOf(r.group) >= 0) units[r.item] = (units[r.item] || 0) + r.units; });
    return sellerStock(units, index, from, to, opts);
  }
  function sellerStock(units, index, from, to, opts) {
    opts = opts || {};
    var days = to - from + 1, no = (index.placeholders || []);
    var low = opts.lowCoverWeeks || DEFAULTS.lowCoverWeeks;
    var rule = "Weeks of cover = stock now / (units sold in the period / (days in the period / 7)); low = under " + low + " weeks.";
    var rows = Object.keys(units).filter(function (c) { return units[c] > 0 && no.indexOf(codeKey(c)) < 0; })
      .sort(function (a, b) { return units[b] - units[a] || (a < b ? -1 : 1); }).slice(0, opts.top || DEFAULTS.topSellers)
      .map(function (code) {
        var ix = index.byCode[codeKey(code)], stock = ix ? ix.stockNow : null;
        var cover = stock === null ? null : stock <= 0 ? 0 : stock / (units[code] / (days / 7));
        var state = stock === null ? "not_in_item_list" : stock < 0 ? "below_zero" : stock === 0 ? "zero" : cover < low ? "low" : "ok";
        var h = stock === null ? how("Not in the item list, so its stock is not known.")
          : stock <= 0 ? how("Stock now is 0 or below, so there is no cover.", ["stock now " + tu(stock)])
          : how(rule, ["cover " + tu(stock) + " / (" + tu(units[code]) + " / (" + days + " / 7)) = " + cover.toFixed(2) + " weeks"]);
        return { item: code, description: ix ? ix.description : "", name: itemName(ix, code), brand: ix ? str(ix.brand) : "", units: units[code], stockNow: stock, coverWeeks: cover, state: state,
          onOrder: opts.onOrder ? opts.onOrder[codeKey(code)] || 0 : null, how: h };
      });
    return { from: dayIso(from), to: dayIso(to), lowCoverWeeks: low, rows: rows,
      counts: { belowZero: rows.filter(function (r) { return r.state === "below_zero"; }).length, zero: rows.filter(function (r) { return r.state === "zero"; }).length,
        low: rows.filter(function (r) { return r.state === "low"; }).length, notInItemList: rows.filter(function (r) { return r.state === "not_in_item_list"; }).length } };
  }

  // The readable name of one buying tool row. Its label is a set of parts, and the level ranked decides which:
  // brand, style and style name, then the colour, the size or both. The item code leads where there is one, and
  // where an item has no style code to be known by (its key is then "item <code>").
  function rowName(row) {
    var l = row && row.label;
    if (!l || typeof l !== "object") throw fail("row_label", "a buying tool row is needed");
    var code = l.item || (!l.style && /^item /.test(str(row.key)) ? row.key.slice(5).split(" | ")[0] : "");
    return [code, [l.brand, l.style, l.styleName].filter(Boolean).join(" "), l.colour, l.size].filter(Boolean).join(" \u00b7 ");
  }

  /* homeAlerts(input) -> the Needs attention list.
   * input: { feed, month, marketplaceSold (false: the item days hold no marketplace line in the month, so a month
 *   missing from the feed is not an error), targetPace, speed (buying_tools salesClearSpeed result), stock (topSellerStock),
   *   files: [{ name, asOf (ISO with offset; null: the file is not there), staleAfterMinutes, when (words for that time, if it is no writing time) }], now (ISO with offset) }.
   * detail is text: the lost demand one has a line per item, so the page shows its line breaks.
   * An "ok" title is an all-clear: it says what its rule checked and no more, and how gives the rule's limits. */
  function homeAlerts(input) {
    var out = [], m = null;
    if (input.feed) {
      m = input.feed.months.filter(function (x) { return x.month === input.month; })[0] || null;
      // A month the feed has not written yet (no marketplace sale in it so far) has no status and no checks.
      if (!m && input.marketplaceSold !== false) throw fail("month_not_in_feed", input.month);
    }
    // 1. Target pace.
    var tp = input.targetPace;
    if (!tp) out.push(notLoaded("target", "Target pace", "sales"));
    else if (tp.state === "behind") out.push({ kind: "target", level: "warn", word: "Behind target", title: tp.text, detail: tp.label, page: "sales", how: tp.how });
    else if (tp.state === "ahead") out.push({ kind: "target", level: "ok", word: "On pace", title: tp.text, detail: tp.label, page: "sales", how: tp.how });
    else out.push({ kind: "target", level: "idle", word: tp.state === "none" ? "No target" : "Not shown", title: tp.text, detail: "", page: "sales", how: tp.how });
    // 2. Month still provisional; 3. data checks.
    if (!m && input.feed) {
      var noneHow = "The sales feed writes a month once XB05 Marketplace has sold in it; " + monthLabel(input.month) + " has no marketplace sale yet.";
      out.push({ kind: "provisional", level: "idle", word: "No sales yet", title: "No XB05 Marketplace sales in " + monthLabel(input.month) + " yet", detail: "", page: "report", how: noneHow });
      out.push({ kind: "data_checks", level: "idle", word: "Data", title: "No marketplace sales data checks for " + monthLabel(input.month) + " yet", detail: "", page: "checks", counts: { noFee: 0, unallocated: 0, held: 0 }, how: noneHow });
    } else if (!m) {
      out.push(notLoaded("provisional", "Month status", "report"));
      out.push(notLoaded("data_checks", "Sales data checks", "checks"));
    } else {
      var prov = input.feed.platforms.filter(function (p) { return m.status[p].state !== "final"; });
      var provHow = m.site.length ? SITE_RULE : FINAL_RULE + " From the sales feed's month status.";
      out.push(prov.length
        ? { kind: "provisional", level: "warn", word: "Provisional", title: m.label + " figures are still provisional",
            detail: prov.map(function (p) { return p + ": " + statusText(m.status[p]); }).join(" "), page: "report", how: provHow,
            notFinal: prov.map(function (p) { return { platform: p, reasons: m.status[p].reasons.slice() }; }) }
        : { kind: "provisional", level: "ok", word: "Final", title: input.feed.platforms.join(" and ") + " figures for " + m.label + " are final", detail: "", page: "report", how: provHow });
      var nf = m.issues.noFee.length, un = m.issues.unallocated.length, held = m.held.reduce(function (n, h) { return n + h.orders; }, 0);
      var dcHow = "Counted from the sales feed for " + m.label + ": marketplace invoices with items but no fee line, vouchers or fees not shared to any item, and orders held for payment reconciliation.";
      out.push(nf || un || held
        ? { kind: "data_checks", level: "warn", word: "Data", title: nf + " marketplace orders with no fee lines, " + un + " unallocated vouchers or fees, " + held + " held orders",
            detail: "Margin after fees is overstated for orders whose fees have not arrived.", site: m.site.length > 0, page: "checks", counts: { noFee: nf, unallocated: un, held: held }, how: dcHow }
        : { kind: "data_checks", level: "ok", word: "Data", title: m.label + " has no marketplace order without fees, no voucher or fee that is not shared to an item, and no held order", detail: "", page: "checks", counts: { noFee: 0, unallocated: 0, held: 0 }, how: dcHow });
    }
    // A Final month whose cost has moved since (#520 row 43): any month, since nobody opens an old one to look.
    var moved = input.feed ? input.feed.months.filter(function (x) { return x.costMoved; }) : [];
    if (moved.length) {
      out.push({ kind: "cost_moved", level: "warn", word: "Cost moved", title: "The cost of " + moved.map(function (x) { return x.label; }).join(", ") + " changed in AutoCount after the month was final",
        detail: moved.map(costMovedText).join("\n"), page: "checks", month: moved[moved.length - 1].month, count: moved.length,
        how: "Every night the cost AutoCount has now for each document of a Final month is compared with the cost the month was read with. AutoCount works costs out again when a goods receipt is entered late or costs are recalculated. The month is only read again after the owner's OK." });
    }
    // 4. Lost demand.
    var sp = input.speed;
    if (!sp) out.push(notLoaded("lost_demand", "Lost demand", "buying"));
    else {
      var lost = sp.rows.filter(soldOut).sort(function (a, b) { return b.lostUnits - a.lostUnits || (a.key < b.key ? -1 : 1); });
      // The buying tool states its own rule (with the days it used) in its notes; reuse it word for word.
      var ldHow = (sp.notes || []).filter(function (n) { return /^Lost demand = /.test(str(n)); })[0];
      if (!ldHow) throw fail("speed_shape", "the buying tool result has no lost demand rule note");
      var others = sp.rows.filter(function (r) { return r.lostDemand; }).length - lost.length, blind = sp.rows.filter(function (r) { return r.flags.indexOf("no_stock_history") >= 0; }).length;
      ldHow += " Named here: those that sold " + DEFAULTS.soldOutMin + " or more before they ran out, with a sound stock record." + (others ? " " + others + " more sold fewer, or their stock count is in doubt: Clear speed marks them all." : "") + (blind ? " " + plural(blind, "product has", "products have") + " no stock history, so nobody can tell." : "");
      out.push(lost.length
        ? { kind: "lost_demand", level: "crit", word: "Lost demand", title: plural(lost.length, "product", "products") + " sold out fast and " + (lost.length === 1 ? "is" : "are") + " still out",
            detail: named(lost, function (r) { return rowName(r) + ": " + r.signal + (r.onOrder ? " (" + r.onOrder + " on order)" : ""); }), page: "buying", only: "soldOut", count: lost.length, how: ldHow }
        : { kind: "lost_demand", level: "ok", word: "Lost demand", title: "No product sold out fast and stayed out" + (others ? ", apart from " + others + " that sold fewer than " + DEFAULTS.soldOutMin + (others === 1 ? " or has" : " or have") + " a stock count in doubt" : "") + (blind ? "; " + plural(blind, "product has", "products have") + " no stock history, so nobody can tell" : ""), detail: "", page: "buying", count: 0, how: ldHow });
    }
    // 5. Top sellers at or below zero, or low.
    var st = input.stock;
    if (!st) out.push(notLoaded("stock", "Top seller stock", "stock"));
    else {
      var c = st.counts, of = " of the top " + st.rows.length + " sellers ", left = function (r) { return r.name + ": sold " + tu(r.units) + ", " + tu(r.stockNow) + " left" + (r.onOrder === null ? "" : ", " + tu(r.onOrder) + " on order"); };
      var few = st.rows.filter(function (r) { return r.state === "low" || r.state === "zero"; }), odd = st.rows.filter(function (r) { return r.state === "below_zero" || r.state === "not_in_item_list"; });
      var stHow = "The top " + st.rows.length + " sellers by units from " + st.from + " to " + st.to + ", with stock now across sellable locations. Weeks of cover = stock now / weekly units sold; low = under " + st.lowCoverWeeks + " weeks. A seller not in the item list has no known stock.";
      if (odd.length) {
        out.push({ kind: "stock_count", level: "warn", word: "Stock count", title: odd.length + of + (odd.length === 1 ? "needs" : "need") + " a stock check",
          detail: named(odd, function (r) { return r.name + ": " + (r.stockNow === null ? "not in the item list" : formatUnits(r.stockNow) + " in AutoCount"); }), page: "stock", only: "topSellers", count: odd.length, from: st.from, to: st.to, how: stHow });
      }
      var rest = st.rows.length - odd.length, top = "top " + st.rows.length + " sellers";
      if (!st.rows.length) out.push({ kind: "stock", level: "idle", word: "Stock", title: "No top sellers yet to check the stock of", detail: "", page: "stock", counts: c, how: stHow });
      else if (few.length || rest) out.push(few.length
        ? { kind: "stock", level: "warn", word: "Low stock", title: few.length + of + (few.length === 1 ? "is" : "are") + " low on stock",
            detail: named(few, left), page: "stock", only: "topSellers", count: few.length, counts: c, from: st.from, to: st.to, how: stHow }
        : { kind: "stock", level: "ok", word: "Stock", title: (odd.length ? "The other " + rest + " of the " + top + (rest === 1 ? " has" : " have") : rest === 1 ? "The top seller has" : "The " + top + " all have") + " stock for " + st.lowCoverWeeks + " weeks or more", detail: "", page: "stock", counts: c, how: stHow });
    }
    // 6. Data files older than their schedule.
    if (!input.files) out.push(notLoaded("files", "Data file times", "checks"));
    else {
      var now = Date.parse(str(input.now));
      if (!isFinite(now)) throw fail("now", "a time with its offset is needed");
      var late = input.files.filter(function (f) {
        if (f.asOf === null) return true;
        var at = Date.parse(str(f.asOf));
        if (!isFinite(at) || typeof f.staleAfterMinutes !== "number") throw fail("files", str(f.name) + " time or schedule missing");
        return now - at > f.staleAfterMinutes * 60000;
      });
      var fHow = "Looked at: " + input.files.map(function (f) { return f.name; }).join(", ") + ". A file is late when its data time is older than its schedule allows, or when it could not be read.";
      out.push(late.length
        ? { kind: "files", level: "warn", word: "Late", title: plural(late.length, "data file is", "data files are") + " late",
            detail: late.map(function (f) { return f.name + ": " + (f.asOf === null ? "not loaded" : f.when || "last written " + stampWords(f.asOf)); }).join("\n"), page: "", how: fHow }
        : { kind: "files", level: "ok", word: "On time", title: "The " + plural(input.files.length, "data file checked is", "data files checked are") + " on schedule", detail: "", page: "", how: fHow });
    }
    return out;
  }

  // ---- Home summary (#246 calm Home, owner's pick 12 Dec 2026: the answer first). The headline and the line
  // under it are fixed templates over the Home tiles' own figures: Claude never writes them, and every figure
  // they quote is a tile figure (or the target pace's gap), so the sentence cannot disagree with the numbers.
  var MONTH_WORDS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  // Within 1% either way (inclusive) the headline says "level", so a tiny move never reads as a trend.
  var LEVEL_WITHIN = 0.01;
  function monthWord(ym, withYear) { return MONTH_WORDS[+ym.slice(5, 7) - 1] + (withYear ? " " + ym.slice(0, 4) : ""); }
  // Money in sentences: "S$1,234.56", "-S$10.00".
  function moneyText(c) { return (c < 0 ? "-" : "") + "S$" + formatCents(Math.abs(c)); }
  // A tile period label in a sentence: "from 1 Nov 2026 to 10 Nov 2026" or "in Oct 2026".
  function periodWords(label) { return / to /.test(label) ? "from " + label : "in " + label; }
  function sentence(s) { s = str(s).trim(); return s && !/[.!?]$/.test(s) ? s + "." : s; }

  // The channel groups that rose most and fell most against the compared days, in S$. null when none moved.
  function movers(table, names) {
    var rows = table.rows.filter(function (r) { return r.now !== null && r.then !== null && r.now !== r.then; })
      .map(function (r) { return { name: names[r.key] || r.label, by: r.now - r.then }; }).sort(function (a, b) { return b.by - a.by; });
    if (!rows.length) return null;
    var up = rows[0].by > 0 ? rows[0] : null, down = rows[rows.length - 1].by < 0 ? rows[rows.length - 1] : null;
    return {
      words: up && down ? up.name + " rose most and " + down.name + " fell most" : up ? up.name + " rose most and no channel fell" : down.name + " fell most and no channel rose",
      amounts: [up && up.name + " is up " + moneyText(up.by), down && down.name + (up ? "" : " is") + " down " + moneyText(-down.by)].filter(Boolean).join(", ") + "."
    };
  }

  /* homeSummary(model, feed, sel, opts) -> { headline, line, tone } for Home, from homeTiles(model, feed, sel).
   * sel: as homeTiles ({ month, channels }; the page decides the default scope). opts: { targetPace } (optional:
   * the same targetPace result the page gives homeAlerts; its ahead or behind state adds one sentence).
   * opts.names (optional, Home only: { group key: words }): with every channel picked, the headline goes on to name the
   * channel that rose most and the one that fell most in S$, and the line says by how much (#292 row 129).
   * tone: "ahead", "behind" or "level" against the compared period; "none" with nothing to compare;
   * "no_sales" when nothing has sold (net sales, cost and units all zero) in the period. */
  function homeSummary(model, feed, sel, opts) {
    opts = opts || {};
    var view = homeTiles(model, feed, sel);
    var tile = function (k) { return view.tiles.filter(function (t) { return t.key === k; })[0]; };
    var ns = tile("net_sales"), mb = tile("margin_before_fees"), tot = view.totals;
    var running = view.period.partial, cmp = view.compare;
    var prevYm = cmp ? cmp.from.slice(0, 7) : null;
    var years = !cmp || prevYm.slice(0, 4) !== view.month.slice(0, 4);
    var cur = monthWord(view.month, years), prev = cmp ? monthWord(prevYm, years) : "";
    var tail = [];
    if (mb.pctOfSales !== null) tail.push("Margin before fees is " + formatPct(mb.pctOfSales, 1) + " of net sales.");
    var tp = opts.targetPace;
    if (tp && tp.state === "behind") tail.push(tp.platform + " is " + moneyText(-tp.gap) + " behind its target pace so far this year.");
    else if (tp && tp.state === "ahead") tail.push(tp.platform + (tp.gap === 0 ? " is on its target pace so far this year." : " is " + moneyText(tp.gap) + " ahead of its target pace so far this year."));
    var withTail = function (s) { return [s].concat(tail).join(" "); };

    if (ns.cents === 0 && tot.cost === 0 && tot.units === 0) {
      return { headline: "No sales in " + monthWord(view.month, true) + (running ? " yet." : "."), line: "Figures to " + dayLabel(dayNum(view.period.to)) + ".", tone: "no_sales" };
    }
    var soFar = running ? " so far" : "";
    if (!ns.prior || ns.change === null) {
      var plain = cur + soFar + ": " + moneyText(ns.cents) + " net sales.";
      var why = !ns.prior ? "No earlier period in the data to compare with."
        : "Nothing to compare with: net sales were " + moneyText(ns.prior.thenCents) + " " + periodWords(ns.prior.label) + ".";
      return { headline: plain, line: withTail(why), tone: "none" };
    }
    // A running month is compared with the same days of the month before ("so far"); a finished month with the
    // whole month before (comparePeriod gives no comparison when a month starts late in the data).
    var r = ns.change, level = Math.abs(r) <= LEVEL_WITHIN, tone = level ? "level" : r > 0 ? "ahead" : "behind";
    var headline = level
      ? cur + (running ? " is level with " : " was level with ") + prev + soFar + "."
      : cur + (running ? " is " : " was ") + formatPct(Math.abs(r), 1) + (r > 0 ? " ahead of " : " behind ") + prev + soFar + ".";
    var moved = opts.names && view.channels.all ? movers(channelGroupTable(model, view.month), opts.names) : null;
    if (moved) { headline = headline.replace(/\.$/, ": ") + moved.words + "."; tail.push(moved.amounts); }
    var line = moneyText(ns.prior.nowCents) + " net sales " + periodWords(view.label) + ", against " + moneyText(ns.prior.thenCents) + " " + periodWords(ns.prior.label) + ".";
    // A running month compares item lines on both sides (vouchers on no item are dated by month, not by day).
    if (ns.prior.nowCents !== ns.cents) line += " Both leave out vouchers not tied to an item; with them, net sales are " + moneyText(ns.cents) + ".";
    return { headline: headline, line: withTail(line), tone: tone };
  }

  // "Open ..." link words for an attention item's page, and the question "Ask Claude why" puts in the box
  // (prefill only: the page never sends it without a press).
  // The words name the page or view as its tab does ("Data issues", "Top sellers").
  var OPEN_WORDS = { sales: "Open Sales & margin", report: "Open Marketplace report", checks: "Open Data issues", buying: "Open Buying", stock: "Open Top sellers", inputs: "Open Monthly files" };
  var ASK_WHY = {
    target: "Why are we behind target pace, and what would it take to catch up?",
    data_checks: "Which sales data checks are open this month, and what needs fixing?",
    lost_demand: "Which items sold out fast and are still out, and what is on order?",
    stock: "Which top sellers are low on stock, and what is on order?",
    stock_count: "Which top sellers have a stock count that cannot be right, and what could explain it?",
    cost_moved: "Which final months have another cost in AutoCount now, and by how much?",
    month_files: "Which monthly files are missing, and what waits for them?",
    files: "Which data files are late, and what does that mean for today's figures?",
    provisional: "Why are this month's figures still provisional, and when do they turn final?"
  };
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }
  var LEVEL_ORDER = { crit: 0, warn: 1, ok: 2, idle: 2 };

  /* homeAttention(alerts) -> { items, quiet, clear, unchecked, how } from homeAlerts(...).
   * clear: the words when items is empty. unchecked: something could not be checked, so there is no green tick. how: the rule
   * behind each sentence, those in items first, so the limits of an all-clear are on the page too.
   * items: the warn and crit alerts (crit first, then warn, each in homeAlerts' order), each with `open` (the
   * link words) and `ask` (the "Ask Claude why" question). Month still provisional is a note, not an alarm, so
   * it goes to the quiet line with the ok and idle alerts. quiet: one plain line, "" when there is nothing. */
  function homeAttention(alerts) {
    if (!Array.isArray(alerts)) throw fail("alerts", "a list is needed");
    var items = [], ok = [], idle = [], notLoadedNames = [], provisional = "", rules = [];
    alerts.forEach(function (a) {
      if (!a || !has(LEVEL_ORDER, a.level)) throw fail("alerts", "unknown level " + str(a && a.level));
      if (a.how && a.word !== "Not loaded" && a.level !== "warn" && a.level !== "crit" || a.kind === "provisional" && a.level === "warn") rules.push({ label: a.title, text: a.how });
      if (a.kind === "provisional" && a.level === "warn") {
        // The builder's reasons usually name their platform already ("Shopee final from 10 Dec"): no "Shopee: " then.
        provisional = [sentence(a.title)].concat((a.notFinal || []).map(function (p) {
          var said = p.reasons.join("; ");
          return sentence(!said ? p.platform + " is not final yet" : said.indexOf(p.platform) === 0 ? said : p.platform + ": " + said);
        })).join(" ");
      } else if (a.level === "warn" || a.level === "crit") {
        var item = Object.assign({}, a, { open: a.page ? OPEN_WORDS[a.page] || "Open" : "", ask: ASK_WHY[a.kind] || "Why does this need attention?" });
        if (a.kind === "data_checks") {
          // Plain words, and only the checks that found something.
          var c = a.counts, parts = [];
          if (c.noFee) parts.push(plural(c.noFee, "marketplace order has", "marketplace orders have") + " no fees yet");
          if (c.unallocated) parts.push(plural(c.unallocated, "voucher or fee is", "vouchers or fees are") + " not shared to any item");
          if (c.held) parts.push(plural(c.held, "order is", "orders are") + " held until its payment is matched");
          item.title = parts.join(", ");
          item.detail = !c.noFee ? "" : a.site ? "The margins here use SiteGiant's fees, except for new orders it does not have yet." : "Margin after fees reads high until those fees arrive.";
        }
        items.push(item);
      } else if (a.word === "Not loaded") {
        var n = str(a.name || a.title);
        notLoadedNames.push(n.charAt(0).toLowerCase() + n.slice(1));
      } else if (a.level === "ok") {
        ok.push(sentence(a.title));
      } else if (a.kind === "provisional" || a.kind === "data_checks") {
        // No marketplace sale in the month yet: one sentence covers the month status and the data checks.
        if (a.kind === "provisional") idle.push("No marketplace sales this month yet, so there is no month status or data check.");
      } else {
        idle.push(sentence(a.title));
      }
    });
    items.sort(function (x, y) { return LEVEL_ORDER[x.level] - LEVEL_ORDER[y.level]; });  // stable: ties keep homeAlerts' order
    var quiet = ok.concat(provisional ? [provisional] : [], idle, notLoadedNames.length ? ["Not loaded on this page: " + notLoadedNames.join(", ") + "."] : []);
    var unchecked = notLoadedNames.length > 0;
    return { items: items, quiet: quiet.join(" "), unchecked: unchecked, how: items.map(function (a) { return { label: a.title, text: a.how }; }).concat(rules),
      clear: unchecked ? "Nothing that needs a look was found, but not everything could be checked. See below." : "The checks below found nothing that needs a look." };
  }

  // ---- Order planner (owner ruling, 9 Dec 2026; the Buying page wires it in lane H4).
  // Left at season start = stock today + open PO units arriving before the season - expected sales before
  // the season, not below 0. Order = season forecast - left at season start, rounded to whole units, not
  // below 0. Every input is in units and comes from the caller, labelled there.
  /* orderPlan(rows) -> per row (a size, colour or style) and the total, which is the sum of the rows.
   * rows: [{ key, label, forecast, stockNow, openPoBeforeSeason, salesBeforeSeason }]. */
  function orderPlan(rows) {
    if (!Array.isArray(rows) || !rows.length) throw fail("plan_rows", "no rows");
    var rule = "Left at season start = stock today + open POs arriving before the season - expected sales before the season, not below 0. " +
      "Order = season forecast - left at season start, rounded to whole units, not below 0.";
    var tot = { forecast: 0, stockNow: 0, openPoBeforeSeason: 0, salesBeforeSeason: 0, leftAtStart: 0, order: 0 };
    var out = rows.map(function (r, i) {
      var what = "plan row " + (r && r.key !== undefined ? r.key : i);
      var f = number(r.forecast, what + " forecast"), s = number(r.stockNow, what + " stock now");
      var po = number(r.openPoBeforeSeason, what + " open POs"), sb = number(r.salesBeforeSeason, what + " sales before the season");
      if (f < 0 || po < 0 || sb < 0) throw fail("plan_rows", what + " has a negative forecast, PO or sales figure");
      var rawLeft = s + po - sb, left = Math.max(0, rawLeft), rawOrder = f - left, order = Math.max(0, Math.round(rawOrder));
      var leftSeg = "left " + tu(s) + " + " + tu(po) + " - " + tu(sb) + " = " + formatUnits(Math.round(rawLeft * 100) / 100) + (rawLeft < 0 ? ", so 0" : "");
      var orderSeg = "order " + tu(f) + " - " + tu(left) + " = " + formatUnits(Math.round(rawOrder * 100) / 100) +
        (rawOrder < 0 ? ", so 0" : Math.round(rawOrder) !== rawOrder ? ", rounded " + order : "");
      ["forecast", "stockNow", "openPoBeforeSeason", "salesBeforeSeason"].forEach(function (k) { tot[k] += r[k]; });
      tot.leftAtStart += left; tot.order += order;
      return { key: str(r.key), label: str(r.label || r.key), forecast: f, stockNow: s, openPoBeforeSeason: po, salesBeforeSeason: sb,
        leftAtStart: left, order: order, how: how(rule, [leftSeg, orderSeg]) };
    });
    tot.how = how("Total order = the rows above added together.", ["total order " + out.map(function (r) { return tu(r.order); }).join(" + ") + " = " + formatUnits(tot.order)]);
    return { rows: out, total: tot, label: "Suggestion" };
  }

  // ---- AC1 money history (#246 Hub H5): the one-off file ac1_sales_monthly_money.json.gz in the finance folder.
  // Sales (Subtotal) to the cent and cost (Total Cost) to 4 decimals per item and month, Feb 2023 to Jul 2026,
  // from the old AutoCount 1 reports. Its own series: shown beside AC2 figures, never added to them. A gap month
  // has no figure (never 0); a partial month is marked and never compared.
  var AC1_MONEY_SCHEMA = "xb.ac1.sales_monthly_money", AC1_MONEY_MAJOR = 1;
  var AC1_VIEWS = ["years", "months", "brands", "categories"];
  var AC1_BLANK = { brands: "No brand in AC1", categories: "No category in AC1" };
  // What the old book holds (#292 row 135; the proof is in AC2_DATA_GUIDE.md). The page uses this name, not the file's own.
  var OLD_BOOK = "The old book: the shops only", OLD_BOOK_STORES = ["mg", "jbm"];
  var AC1_COST_RULE = "Sales and cost are AC1's Subtotal and Total Cost as exported; costs are kept to 4 decimals and rounded to the cent once per figure.";
  // Cost in ten-thousandths of a dollar, as the builder keeps it (4 decimals).
  function costUnits(v, what) {
    if (typeof v !== "number" || !isFinite(v)) throw fail("money", what + " missing");
    var u = Math.round(v * 10000);
    if (Math.abs(v * 10000 - u) > 1e-3) throw fail("money", what + " has more than 4 decimals");
    return u;
  }
  // Ten-thousandths to cents, half-up away from zero (the builder's Decimal ROUND_HALF_UP).
  function unitsToCents(u) { return (u < 0 ? -1 : 1) * Math.floor((Math.abs(u) + 50) / 100); }
  function monthSeq(first, last) { var out = []; for (var ym = first; ym <= last; ym = addMonths(ym, 1)) out.push(ym); return out; }
  function strList(v, what) {
    if (!Array.isArray(v)) throw fail("shape", what + " missing");
    return v.map(function (x) { if (typeof x !== "string") throw fail("shape", what + " holds a non-text value"); return x; });
  }
  function indexList(v, n, size, what) {
    if (!Array.isArray(v) || v.length !== n) throw fail("shape", what + " is not one per item");
    return v.map(function (x) {
      if (x === null) return null;
      if (typeof x !== "number" || Math.round(x) !== x || x < 0 || x >= size) throw fail("shape", what + " points outside its list");
      return x;
    });
  }
  function inconsistent(detail) { return fail("ac1_money_inconsistent", detail); }

  /* parseAc1Money(raw) -> the file checked to the cent: every row read by field name, each month's rows tie to
   * month_subtotal and month_cost, months tie to year_totals. Any mismatch throws (no figure rather than a
   * wrong one). Money out in integer cents; cost also kept exact (cost4, ten-thousandths of a dollar). */
  function parseAc1Money(raw) {
    if (!raw || raw.schema !== AC1_MONEY_SCHEMA) throw fail("ac1_money_schema");
    if (parseInt(raw.schema_version, 10) !== AC1_MONEY_MAJOR) throw fail("ac1_money_version");
    fieldMap(raw.fields, ["item", "month", "sold", "subtotal", "cost"], "ac1 money");
    if (!str(raw.label).trim()) throw fail("shape", "ac1 money label missing");
    var months = strList(raw.months, "ac1 money months").map(checkMonth);
    if (!months.length) throw fail("shape", "ac1 money has no months");
    months.forEach(function (m, i) { if (i && m <= months[i - 1]) throw inconsistent("months are not in order at " + m); });
    var gaps = strList(raw.gaps, "ac1 money gaps").map(checkMonth), partial = strList(raw.partial_months, "ac1 money partial months").map(checkMonth);
    if (str(raw.first_month) !== months[0] || str(raw.last_month) !== months[months.length - 1]) throw inconsistent("first or last month is not the months list's");
    var ac2From = checkMonth(str(raw.ac2_from_month));
    if (ac2From <= months[months.length - 1]) throw inconsistent("AC2 starts before AC1's last month");
    // Every month from the first to the last is either in the file or a gap, never both.
    var seq = monthSeq(months[0], months[months.length - 1]);
    gaps.forEach(function (g) { if (months.indexOf(g) >= 0) throw inconsistent(g + " is a gap and also has figures"); });
    if (seq.length !== months.length + gaps.length || seq.some(function (m) { return months.indexOf(m) < 0 && gaps.indexOf(m) < 0; })) throw inconsistent("months and gaps do not cover first to last month");
    partial.forEach(function (p) { if (months.indexOf(p) < 0) throw inconsistent(p + " is partial but has no figures"); });
    var items = strList(raw.items, "ac1 money items"), groups = strList(raw.groups, "ac1 money groups"), types = strList(raw.types, "ac1 money types");
    var itemGroup = indexList(raw.item_group, items.length, groups.length, "ac1 money item_group");
    var itemType = indexList(raw.item_type, items.length, types.length, "ac1 money item_type");
    var c = raw.columns && typeof raw.columns === "object" ? raw.columns : {};
    var ci = c.item, cm = c.month, cs = c.sold, cu = c.subtotal, cc = c.cost;
    if (![ci, cm, cs, cu, cc].every(Array.isArray)) throw fail("shape", "ac1 money columns missing");
    if ([cm, cs, cu, cc].some(function (a) { return a.length !== ci.length; })) throw fail("shape", "ac1 money columns differ in length");
    var mSales = months.map(function () { return 0; }), mCost4 = mSales.slice(), mUnits = mSales.slice();
    var rows = ci.map(function (it, k) {
      var mi = cm[k], what = "ac1 money row " + k;
      if (typeof it !== "number" || items[it] === undefined || typeof mi !== "number" || months[mi] === undefined) throw fail("shape", what + " points outside items or months");
      var r = { item: it, month: mi, sold: number(cs[k], what + " sold"), sales: toCents(cu[k], what + " subtotal"), cost4: costUnits(cc[k], what + " cost") };
      mSales[mi] += r.sales; mCost4[mi] += r.cost4; mUnits[mi] += r.sold;
      return r;
    });
    var fileSales = raw.month_subtotal, fileCost = raw.month_cost, fileUnits = raw.month_units;
    if (![fileSales, fileCost, fileUnits].every(function (a) { return Array.isArray(a) && a.length === months.length; })) throw fail("shape", "ac1 money month totals are not one per month");
    var mCost = mCost4.map(unitsToCents);
    months.forEach(function (m, i) {
      if (toCents(fileSales[i], m + " month_subtotal") !== mSales[i]) throw inconsistent(m + " rows do not add up to month_subtotal");
      if (toCents(fileCost[i], m + " month_cost") !== mCost[i]) throw inconsistent(m + " rows do not add up to month_cost");
      if (Math.abs(number(fileUnits[i], m + " month_units") - mUnits[i]) > 1e-6) throw inconsistent(m + " rows do not add up to month_units");
    });
    var byYear = {};
    months.forEach(function (m, i) {
      var y = byYear[m.slice(0, 4)] = byYear[m.slice(0, 4)] || { year: m.slice(0, 4), months: 0, sold: 0, sales: 0, cost4: 0 };
      y.months += 1; y.sold += mUnits[i]; y.sales += mSales[i]; y.cost4 += mCost4[i];
    });
    if (!Array.isArray(raw.year_totals)) throw fail("shape", "ac1 money year_totals missing");
    var seen = {};
    raw.year_totals.forEach(function (yt) {
      var y = byYear[str(yt && yt.year)];
      if (!y || seen[y.year]) throw inconsistent("year_totals names a year " + str(yt && yt.year) + " that has no months, or twice");
      seen[y.year] = true;
      if (number(yt.months, y.year + " months") !== y.months || Math.abs(number(yt.sold, y.year + " sold") - y.sold) > 1e-6) throw inconsistent(y.year + " months or units do not add up");
      if (toCents(yt.subtotal, y.year + " subtotal") !== y.sales) throw inconsistent(y.year + " months do not add up to its subtotal");
      if (toCents(yt.cost, y.year + " cost") !== unitsToCents(y.cost4)) throw inconsistent(y.year + " months do not add up to its cost");
    });
    var years = Object.keys(byYear).sort().map(function (k) { var y = byYear[k]; y.cost = unitsToCents(y.cost4); return y; });
    if (years.some(function (y) { return !seen[y.year]; })) throw inconsistent("year_totals leaves out a year");
    return {
      firstMonth: months[0], lastMonth: months[months.length - 1], ac2FromMonth: ac2From,
      months: months, gaps: gaps, partial: partial, items: items, groups: groups, types: types, itemGroup: itemGroup, itemType: itemType,
      rows: rows, monthSales: mSales, monthCost: mCost, monthCost4: mCost4, monthUnits: mUnits, years: years
    };
  }

  function ac1Figures(key, label, sales, cost4, units) {
    var cost = unitsToCents(cost4), profit = sales - cost, margin = ratio(profit, sales);
    return { key: key, label: label, sales: sales, cost: cost, profit: profit, margin: margin, units: units };
  }
  function marginSegs(f) {
    return ["margin " + tc(f.sales) + " - " + tc(f.cost) + " = " + formatCents(f.profit), pctSeg("% of sales", f.profit, f.sales, f.margin)];
  }
  function monthNames(list) { return list.map(monthLabel).join(", "); }

  /* ac1History(money, opts) -> one view of the AC1 money history, labelled OLD_BOOK.
   * opts.view: "years" (each year, from the file's year totals), "months" (each month with the same month a
   * year before), "brands" (AC1 Item Type) or "categories" (AC1 Item Group); opts.year: "2025" for one year,
   * empty for every year. Rows carry sales, cost, profit and margin (cents, ratio) and a how text; a gap month
   * is a row with no figures. total = the rows added together (sales exact; cost rounded once). */
  // The old book cut some brand names after 8 characters and spelt others in two kinds of capitals. brandNames(money) -> for each
  // of its names the one the page uses: the whole name for a cut one (when it fits one brand only), else the spelling that sold most.
  var AC1_CUT = 8;
  function brandNames(money) {
    var sold = {}, out = {}, up = function (n) { return n.toUpperCase(); };
    money.types.forEach(function (t) { sold[t] = 0; });
    money.rows.forEach(function (r) { var ix = money.itemType[r.item]; if (ix !== null) sold[money.types[ix]] += r.sales; });
    var all = Object.keys(sold), kinds = all.map(up).filter(function (n, i, a) { return a.indexOf(n) === i; });
    all.forEach(function (n) {
      var whole = n.length === AC1_CUT ? kinds.filter(function (k) { return k.length > AC1_CUT && k.indexOf(up(n)) === 0; }) : [], kind = whole.length === 1 ? whole[0] : up(n);
      out[n] = all.filter(function (x) { return up(x) === kind; }).sort(function (a, b) { return sold[b] - sold[a] || (a < b ? -1 : 1); })[0];
    });
    return out;
  }

  function ac1History(money, opts) {
    opts = opts || {};
    var view = str(opts.view || "years"), year = str(opts.year || "");
    if (AC1_VIEWS.indexOf(view) < 0) throw fail("selection_unknown", view);
    if (year && !money.years.some(function (y) { return y.year === year; })) throw fail("selection_unknown", year);
    var inYear = function (ym) { return !year || ym.slice(0, 4) === year; };
    var monthIx = {};
    money.months.forEach(function (m, i) { monthIx[m] = i; });
    var gaps = money.gaps.filter(inYear), partial = money.partial.filter(inYear);
    var notes = [];
    if (gaps.length) notes.push(monthNames(gaps) + (gaps.length > 1 ? " are gaps" : " is a gap") + ": the old book has no report for " + (gaps.length > 1 ? "them" : "it") + ", so there is no figure (never 0).");
    if (partial.length) notes.push(monthNames(partial) + (partial.length > 1 ? " are" : " is") + " only partly in the old book's reports: shown, but never compared with another month.");
    notes.push("The MG and JBM stores together, up to " + monthLabel(money.lastMonth) + ". Sales without GST. Never added to the new book.");
    var rows;
    if (view === "years") {
      rows = money.years.filter(function (y) { return inYear(y.year + "-01"); }).map(function (y) {
        var yGaps = money.gaps.filter(function (g) { return g.slice(0, 4) === y.year; }), yPart = money.partial.filter(function (p) { return p.slice(0, 4) === y.year; });
        var inY = money.months.filter(function (m) { return m.slice(0, 4) === y.year; });
        var r = ac1Figures(y.year, y.year + " (" + monthLabel(inY[0]).slice(0, 3) + "-" + monthLabel(inY[inY.length - 1]).slice(0, 3) + ")", y.sales, y.cost4, y.sold);
        r.months = y.months; r.gaps = yGaps; r.partial = yPart;
        r.how = how("Margin = sales - cost; % = margin / sales. " + AC1_COST_RULE, marginSegs(r));
        return r;
      });
    } else if (view === "months") {
      rows = monthSeq(money.firstMonth, money.lastMonth).filter(inYear).map(function (ym) {
        var i = monthIx[ym];
        if (i === undefined) return { key: ym, label: monthLabel(ym), gap: true, partial: false, sales: null, cost: null, profit: null, margin: null, units: null, yearBefore: null, change: null };
        var r = ac1Figures(ym, monthLabel(ym), money.monthSales[i], money.monthCost4[i], money.monthUnits[i]);
        var before = addMonths(ym, -12), bi = monthIx[before], isPart = money.partial.indexOf(ym) >= 0;
        r.gap = false; r.partial = isPart;
        r.yearBefore = !isPart && bi !== undefined && money.partial.indexOf(before) < 0 ? money.monthSales[bi] : null;
        r.change = r.yearBefore === null ? null : change(r.sales, r.yearBefore);
        r.how = how("Margin = sales - cost; % = margin / sales. Change = against the same month a year before, when both months are whole AC1 months. " + AC1_COST_RULE,
          marginSegs(r).concat(r.yearBefore === null ? [] : [changeSeg(r.sales, r.yearBefore, r.change)]));
        return r;
      });
    } else {
      var byType = view === "brands", names = byType ? money.types : money.groups, of = byType ? money.itemType : money.itemGroup, acc = {}, called = byType ? brandNames(money) : null, also = {};
      money.rows.forEach(function (row) {
        if (!inYear(money.months[row.month])) return;
        var ix = of[row.item], key = ix === null ? "" : names[ix];
        if (called && key && called[key] !== key) { (also[called[key]] = also[called[key]] || {})[key] = 1; key = called[key]; }
        var a = acc[key] = acc[key] || { sales: 0, cost4: 0, units: 0 };
        a.sales += row.sales; a.cost4 += row.cost4; a.units += row.sold;
      });
      var periodSales = Object.keys(acc).reduce(function (n, k) { return n + acc[k].sales; }, 0);
      rows = Object.keys(acc).map(function (k) {
        var r = ac1Figures(k, k || AC1_BLANK[view], acc[k].sales, acc[k].cost4, acc[k].units);
        r.share = ratio(r.sales, periodSales);
        r.how = how("Margin = sales - cost; % = margin / sales; share = this " + (byType ? "brand" : "category") + "'s sales / the period's sales. " + AC1_COST_RULE,
          marginSegs(r).concat([pctSeg("share", r.sales, periodSales, r.share)])) + (also[k] ? " Also spelt " + Object.keys(also[k]).sort().join(", ") + " in AC1." : "");
        return r;
      }).sort(function (a, b) { return b.sales - a.sales || (a.label < b.label ? -1 : a.label > b.label ? 1 : 0); });
    }
    var shown = rows.filter(function (r) { return !r.gap; });
    var tSales = shown.reduce(function (n, r) { return n + r.sales; }, 0), tUnits = shown.reduce(function (n, r) { return n + r.units; }, 0);
    var tCost4 = money.months.reduce(function (n, m, i) { return inYear(m) ? n + money.monthCost4[i] : n; }, 0);
    var total = ac1Figures("all", year ? "All of " + year + " in the old book" : "All months of the old book", tSales, tCost4, tUnits);
    total.how = how("Total = the rows above added together; margin = sales - cost; % = margin / sales. " + AC1_COST_RULE,
      [sumSeg("sales", shown.map(function (r) { return r.sales; }), tSales)].concat(marginSegs(total)));
    return { label: OLD_BOOK, view: view, year: year, rows: rows, total: total, notes: notes };
  }

  /* ac1BesideAc2(money, model) -> month by month and year by year, AC1 (to its last month) beside AC2 (the
   * MG and JBM stores only, as in AC1, from AC1's ac2_from_month), never added together: a month AC1 covers is AC1 only, even
   * when the AC2 file has sales in it. AC2 figures are net sales and cost from the item days file (cents). */
  function ac1BesideAc2(money, model) {
    var ac2First = monthOf(model.dataFrom), ac2Last = monthOf(model.dataTo), monthIx = {};
    money.months.forEach(function (m, i) { monthIx[m] = i; });
    var last = ac2Last > money.lastMonth ? ac2Last : money.lastMonth;
    var ac2Of = function (ym) {
      if (ym < money.ac2FromMonth || ym < ac2First || ym > ac2Last) return null;
      var p = monthPeriod(model, ym), t = totals(model, p.from, p.to, OLD_BOOK_STORES);
      return { sales: t.sales, cost: t.cost, profit: t.profitBeforeFees, margin: t.marginBeforeFees, units: t.units, partial: p.partial || p.startsLate, from: dayIso(p.from), to: dayIso(p.to) };
    };
    var months = monthSeq(money.firstMonth, last).map(function (ym) {
      var i = monthIx[ym], f = i === undefined ? null : ac1Figures(ym, monthLabel(ym), money.monthSales[i], money.monthCost4[i], money.monthUnits[i]);
      var a1 = f ? { sales: f.sales, cost: f.cost, profit: f.profit, margin: f.margin, units: f.units, partial: money.partial.indexOf(ym) >= 0 } : null;
      return { month: ym, label: monthLabel(ym), ac1: a1, ac1Gap: money.gaps.indexOf(ym) >= 0, ac2: ac2Of(ym) };
    });
    var years = [];
    months.forEach(function (r) {
      var y = r.month.slice(0, 4), row = years.filter(function (x) { return x.year === y; })[0];
      if (!row) { row = { year: y, ac1: null, ac2: null, a1cost4: 0 }; years.push(row); }
      if (r.ac1) {
        row.ac1 = row.ac1 || { months: 0, sales: 0, units: 0 };
        row.ac1.months += 1; row.ac1.sales += r.ac1.sales; row.ac1.units += r.ac1.units; row.a1cost4 += money.monthCost4[monthIx[r.month]];
      }
      if (r.ac2) {
        row.ac2 = row.ac2 || { months: 0, sales: 0, cost: 0, units: 0, partial: false };
        row.ac2.months += 1; row.ac2.sales += r.ac2.sales; row.ac2.cost += r.ac2.cost; row.ac2.units += r.ac2.units; row.ac2.partial = row.ac2.partial || r.ac2.partial;
      }
    });
    years.forEach(function (y) {
      if (y.ac1) { y.ac1.cost = unitsToCents(y.a1cost4); y.ac1.profit = y.ac1.sales - y.ac1.cost; y.ac1.margin = ratio(y.ac1.profit, y.ac1.sales); }
      if (y.ac2) { y.ac2.profit = y.ac2.sales - y.ac2.cost; y.ac2.margin = ratio(y.ac2.profit, y.ac2.sales); }
      delete y.a1cost4;
    });
    // JBM's till came into the new book later than MG's: the days before are MG alone.
    var jbm = model.rows.reduce(function (n, r) { return r.group === "jbm" && r.day < n ? r.day : n; }, Infinity);
    return { label: OLD_BOOK, ac1Last: money.lastMonth, ac2From: money.ac2FromMonth, months: months, years: years,
      note: "The old book holds the MG and JBM stores together, up to " + monthLabel(money.lastMonth) + ". So the same two stores stand beside it from " + monthLabel(money.ac2FromMonth) + ", never beside all channels. The two books are never added together." +
        (jbm === Infinity ? " JBM store has no receipts in the new book yet." : jbm > monthStart(money.ac2FromMonth) ? " JBM store has receipts in the new book since " + dayLabel(jbm) + "." : "") };
  }

  // ---- Margin feed: read the gzipped copy first when the finance folder's latest_manifest.json lists it (with
  // its sha256, checked on the bytes read), else the plain .json (sales margin runbook, feed outputs).
  var FEED_JSON = "sales_margin_feed.json", FEED_GZ = FEED_JSON + ".gz";
  function feedSource(manifest) {
    var out = manifest && typeof manifest === "object" && manifest.outputs && typeof manifest.outputs === "object" ? manifest.outputs : null;
    var fin = out && out.finance && typeof out.finance === "object" ? out.finance : null;
    if (fin && has(fin, FEED_GZ)) {
      var sha = typeof fin[FEED_GZ] === "string" ? fin[FEED_GZ].toLowerCase() : "";
      if (!/^[0-9a-f]{64}$/.test(sha)) throw fail("feed_manifest", "the manifest lists " + FEED_GZ + " without a sha256");
      return { name: FEED_GZ, gz: true, sha256: sha };
    }
    return { name: FEED_JSON, gz: false, sha256: null };
  }

  /* financeWorkbooks(manifest, raw, feed, ym) -> the two Excel workbooks of one month (#292 row 18,
   * INT-AUT292-005), for the Marketplace report's Monthly workbooks button. Never a guessed name: the feed's
   * months[].workbooks names each file (the builder's own record) and the finance folder's latest_manifest.json
   * must list it at "<YYYY-MM>/<name>" with a sha256, which the page checks on the bytes it reads.
   * manifest: latest_manifest.json (null when the folder has none); raw: the margin feed as read; feed:
   * parseMarginFeed(raw), for the month's Final or Provisional words.
   * Returns { month, label, final, statusText, files: [{ key, title, name, folder, path, sha256 }], missing, note }.
   * missing is null when both files are listed, else "no_month" (no sales that month, so no workbooks),
   * "not_built" (the feed names no workbooks) or "not_listed" (last night's build list does not hold them); note
   * says it in plain words. */
  var WORKBOOKS = [{ key: "margin", title: "Mkp Margin" }, { key: "expenses", title: "Mkp Expenses" }];
  function financeWorkbooks(manifest, raw, feed, ym) {
    checkMonth(ym);
    var label = monthLabel(ym), out = { month: ym, label: label, final: false, statusText: "", files: [], missing: null, note: "" };
    var rm = (raw && Array.isArray(raw.months) ? raw.months : []).filter(function (m) { return m && m.month === ym; })[0];
    var fm = feed && Array.isArray(feed.months) ? feed.months.filter(function (m) { return m.month === ym; })[0] : null;
    if (!rm || !fm) {
      out.missing = "no_month";
      out.note = "There are no monthly workbooks for " + label + ": the nightly job writes them only for months with sales in AutoCount.";
      return out;
    }
    var open = feed.platforms.filter(function (p) { return fm.status[p].state !== "final"; });
    out.final = !open.length;
    out.statusText = out.final ? "Final: every platform has finished sending the month. A later correction can still change it." :
      "Provisional: the figures can still change. Not final yet: " + open.map(function (p) {
        var why = fm.status[p].reasons.join("; ");
        return p + (why ? " (" + why + ")" : "");
      }).join("; ") + ".";
    var names = rm.workbooks && typeof rm.workbooks === "object" ? rm.workbooks : null;
    var fin = manifest && typeof manifest === "object" && manifest.outputs && typeof manifest.outputs === "object" &&
      manifest.outputs.finance && typeof manifest.outputs.finance === "object" ? manifest.outputs.finance : null;
    var files = [], unlisted = false, unnamed = !names;
    WORKBOOKS.forEach(function (w) {
      var name = names ? str(names[w.key]) : "";
      if (!/^[^\/\\]+\.xlsx$/.test(name)) { unnamed = true; return; }
      var path = ym + "/" + name, sha = fin && has(fin, path) && typeof fin[path] === "string" ? fin[path].toLowerCase() : "";
      if (!/^[0-9a-f]{64}$/.test(sha)) { unlisted = true; return; }
      files.push({ key: w.key, title: w.title, name: name, folder: ym, path: path, sha256: sha });
    });
    if (unnamed) {
      out.missing = "not_built";
      out.note = "The sales feed names no monthly workbooks for " + label + ", so none are offered. Tell the owner if this stays after the next nightly run.";
    } else if (unlisted) {
      out.missing = "not_listed";
      out.note = "The monthly workbooks for " + label + " are not in last night's build list (latest_manifest.json), so they are not offered. Press Reload after the next nightly run; tell the owner if this stays.";
    } else out.files = files;
    return out;
  }

  return {
    ALL: ALL, NO_TARGET: NO_TARGET, noTarget: noTarget, isFigure: isFigure, UNMATCHED_ITEM: UNMATCHED_ITEM, UNMATCHED_NOTE: UNMATCHED_NOTE, NOTE_RETURNS: NOTE_RETURNS, DEFAULTS: DEFAULTS, SOURCE_LABELS: SOURCE_LABELS, FIXED_GROUPS: FIXED_GROUPS,
    dayNum: dayNum, dayIso: dayIso, monthLabel: monthLabel, comparePeriod: comparePeriod,
    filterOptions: filterOptions, selection: selection, selectionLabel: selectionLabel,
    parseItemDays: parseItemDays, parseMarginFeed: parseMarginFeed, reconcile: reconcile,
    groupOptions: groupOptions, groupLabel: groupLabel, monthPeriod: monthPeriod, totals: totals, storeCompare: storeCompare, storeColumn: storeColumn, seasonOf: seasonOf, seasonList: seasonList, dataChecks: dataChecks, giftPieces: giftPieces, costMovedText: costMovedText,
    homeTiles: homeTiles, channelGroupTable: channelGroupTable,
    budgetPace: budgetPace, targetPace: targetPace, monthlyReport: monthlyReport,
    topSellerStock: topSellerStock, sellerStock: sellerStock, soldOut: soldOut, rowName: rowName, homeAlerts: homeAlerts, homeSummary: homeSummary, homeAttention: homeAttention, orderPlan: orderPlan,
    parseAc1Money: parseAc1Money, ac1History: ac1History, ac1BesideAc2: ac1BesideAc2, feedSource: feedSource, financeWorkbooks: financeWorkbooks,
    reportTables: reportTables, reportSnapshot: reportSnapshot, parseSnapshot: parseSnapshot, reportDiff: reportDiff,
    formatCents: formatCents, wholeDollars: wholeDollars, formatPct: formatPct, formatUnits: formatUnits, moneyDeltaText: moneyDeltaText, costDeltaText: costDeltaText
  };
});
