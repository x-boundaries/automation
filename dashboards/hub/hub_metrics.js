/* XB Performance Hub: metrics for Home, budget and target pace, and the monthly report (#246 lane H1).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this
 * file unchanged (lanes H2 and H3 wire it in), and tests/test_hub_metrics.py runs it with Node over fake
 * data. Fields are always read by name, never by position.
 *
 * Inputs (read by the page through the viewer's own Google Drive connector):
 *   - finance/sales_item_days.json.gz    xb.ac2.sales_item_days v1: sales, cost and fees per day x channel
 *     x item (x customer group on a split channel), money in integer cents. Every channel group's figures
 *     come from here, so all groups share one definition of sales.
 *   - finance/sales_margin_feed.json(.gz) xb.ac2.sales_margin_feed v1: the marketplace month figures per
 *     platform (Shopee, Lazada), month status, fee lines, brands and items, data issues. Money in SGD.
 *   - arap_dashboard_feed.json.gz        xb.ac2.arap_dashboard_feed v1: AR ageing and the AP schedule.
 *   - Budget, target and marketing figures: there is no inputs file (owner ruling Q3, 8 Dec 2026). They
 *     exist only when someone supplies them on request, and every figure carries its source label
 *     ("Manual figure" or "AI analysis"). With none, pace shows "No budget loaded yet". Never invented.
 *
 * Correctness rules (owner, 8 Dec 2026: data must be 100% correct):
 *   - money is summed in integer cents; every total is the sum of the parts shown beside it;
 *   - parseMarginFeed checks the feed adds up (platforms to the whole month, fee lines to the fees,
 *     profit = sales - cost + fees) and reconcile() ties the marketplace channel of the item days file to
 *     the feed to the cent. Any mismatch, missing field or unknown channel throws: no figure is shown
 *     rather than a wrong one, and nothing missing ever becomes a silent zero.
 *
 * Filters (owner, 9 Dec 2026): list filters are multi-select with "All" first and as the default.
 * selection(picked, options) turns a list of picks into the values to use; "All" means no filter.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubMetrics = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var ITEM_DAYS_SCHEMA = "xb.ac2.sales_item_days";
  var FEED_SCHEMA = "xb.ac2.sales_margin_feed";
  var ARAP_SCHEMA = "xb.ac2.arap_dashboard_feed";
  var ALL = "All";
  var NO_BUDGET = "No budget loaded yet";
  var NO_TARGET = "No target loaded yet";
  var MARKETPLACE = "marketplace";
  var REST_CHANNEL = "other";
  // Channel groups for Home and the channel filter (plan r2 section 9; the 2027 budget groups Shopify
  // with the MG store). The rest channel ("other") is split by the file's customer groups when the sales
  // extract writes them (#246 L8-B), else it is one row.
  var FIXED_GROUPS = [
    { key: "esales", label: "Esales (XB05 Marketplace: Shopee + Lazada)", channels: [MARKETPLACE] },
    { key: "shopify_mg", label: "Shopify + MG store", channels: ["shopify", "mg_pos"] },
    { key: "jbm", label: "JBM store", channels: ["jbm_pos"] }
  ];
  var REST_UNSPLIT = { key: "rest", label: "Wholesale and other (not split by customer yet)" };
  var SOURCE_LABELS = { manual: "Manual figure", ai_analysis: "AI analysis" };
  var DEFAULTS = { top: 5, topSellers: 20, lowCoverWeeks: 2, arOverDays: 90 };
  var NOTE_FEES = "Fees are marketplace fees only: other channels' fees are not in AutoCount.";
  var NOTE_SALES = "Sales are ex-GST, after vouchers and discounts; credit notes and till returns are negative.";
  var NOTE_MARKETING = "Marketing spend outside AutoCount is not included.";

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
  // Whole cents from the item days file: must already be an integer.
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
    var start = dayNum(raw.data_from), end = dayNum(raw.data_to);
    if (end < start) throw fail("shape", "data_to before data_from");
    var channels = (raw.channels || []).map(function (c) { return { name: str(c.name), label: str(c.label || c.name) }; });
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
    var codes = (raw.items || []).map(function (r) { return str(r[IF.code]); });
    var rows = (raw.rows || []).map(function (r, i) {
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
    var unallocated = (raw.unallocated || []).map(function (u, i) {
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
    var t = { sales: 0, cost: 0, fees: 0, units: 0, unallocatedDiscounts: 0, unallocatedFees: 0, leftOut: null };
    model.rows.forEach(function (r) {
      if (r.day < from || r.day > to || keys.indexOf(r.group) < 0) return;
      t.sales += r.sales; t.cost += r.cost; t.fees += r.fees; t.units += r.units;
    });
    var ud = 0, uf = 0, m0 = monthOf(from), m1 = monthOf(to);
    model.unallocated.forEach(function (u) {
      if (u.month < m0 || u.month > m1 || keys.indexOf(u.group) < 0) return;
      ud += u.discounts; uf += u.fees;
    });
    if (!opts.itemLinesOnly && holdsWholeMonths(model, from, to)) {
      t.sales += ud; t.fees += uf; t.unallocatedDiscounts = ud; t.unallocatedFees = uf;
    } else if (ud || uf) {
      t.leftOut = { discounts: ud, fees: uf };
    }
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
  function parseMarginFeed(raw) {
    if (!raw || raw.schema !== FEED_SCHEMA) throw fail("feed_schema");
    if (raw.version !== 1) throw fail("feed_version");
    var platforms = Array.isArray(raw.platforms) ? raw.platforms.map(str) : [];
    if (!platforms.length) throw fail("shape", "feed lists no platforms");
    var months = (raw.months || []).map(function (m) {
      var ym = checkMonth(str(m.month)), what = "feed " + ym;
      if (!m.platforms || !m.whole || !m.status) throw fail("shape", what + " figures missing");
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
      // rounding of each platform's cost, at most 1 cent per platform.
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
          var row = { name: str(r.name), byPlatform: {}, total: 0 };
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
        var reasons = st.state === "final" ? [] : (Array.isArray(st.reasons) && st.reasons.length ? st.reasons : [st.reason]).map(str);
        status[p] = { state: st.state, finalSince: str(st.final_since), reasons: reasons, restated: Array.isArray(st.restated) ? st.restated.length : 0 };
      });
      var rowsOf = function (list, key) {
        return (list || []).map(function (r) {
          var w = what + " " + key + " " + str(r[key]);
          if (platforms.indexOf(str(r.platform)) < 0) throw fail("feed_inconsistent", w + " names an unknown platform");
          return { key: str(r[key]), description: str(r.description), brand: str(r.brand), platform: str(r.platform), units: number(r.units, w + " units"),
            netSale: toCents(r.net_sale, w + " net_sale"), profitAfterFees: toCents(r.profit_after_fees, w + " profit_after_fees") };
        });
      };
      var issues = m.issues || {}, count = function (k) { return Array.isArray(issues[k]) ? issues[k] : []; };
      return {
        month: ym, label: str(m.label) || monthLabel(ym), status: status, platforms: fig, whole: whole,
        feeLines: lines(m.fee_items, "fees", "fee"), discountLines: lines(m.discount_items, "discounts", "voucher"),
        brands: rowsOf(m.brands, "brand"), items: rowsOf(m.items, "item_code"),
        issues: { noFee: count("no_fee_orders"), unallocated: count("unallocated") },
        held: Object.keys(m.held_orders || {}).map(function (p) { var h = m.held_orders[p] || {}; return { platform: p, orders: Array.isArray(h.orders) ? h.orders.length : 0, text: str(h.text) }; })
      };
    });
    return { asOf: str(raw.as_of_local), dataFrom: raw.data_from ? dayNum(raw.data_from) : null, platforms: platforms, months: months };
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
  function change(cur, prev) { return prev && prev > 0 ? (cur - prev) / prev : null; }

  /* homeTiles(model, feed, sel) -> the Home tiles for a month and the picked channel groups.
   * sel: { month: "YYYY-MM", channels: [picked group keys or "All"] }. feed may be null only when Esales
   * is not picked (orders and month status come from it). */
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
      fm = feedMonth(feed, sel.month);
    }
    var orders = esalesOnly ? fm.whole.orders : null;
    var tiles = [
      { key: "net_sales", label: "Net sales (ex-GST)", cents: cur.sales, change: prev ? change(prev.now.sales, prev.then.sales) : null },
      { key: "margin_before_fees", label: "Margin before fees", cents: cur.profitBeforeFees, pctOfSales: cur.marginBeforeFees, change: prev ? change(prev.now.profitBeforeFees, prev.then.profitBeforeFees) : null },
      { key: "fees", label: "Platform fees and vouchers", cents: cur.fees, pctOfSales: cur.feesPctOfSales },
      { key: "margin_after_fees", label: "Margin after fees", cents: cur.profitAfterFees, pctOfSales: cur.marginAfterFees,
        pointsChange: prev && prev.now.marginAfterFees !== null && prev.then.marginAfterFees !== null ? (prev.now.marginAfterFees - prev.then.marginAfterFees) * 100 : null },
      { key: "orders", label: "Orders", count: orders, units: cur.units, averageCents: orders ? Math.round(cur.sales / orders) : null,
        note: orders === null ? "Orders are counted for Esales only (from the marketplace documents)." : "" }
    ];
    var notes = [NOTE_SALES, NOTE_FEES];
    if (p.startsLate) notes.push("The file starts on " + dayLabel(model.dataFrom) + ", so " + monthLabel(p.month) + " starts there.");
    if (prev && basis === "item_lines") notes.push("Compared on item lines only: vouchers and fees on no item are dated by month, not by day.");
    if (!cp) notes.push("No earlier period in the file to compare with.");
    if (cur.leftOut) notes.push("Vouchers and fees on no item are left out of this period.");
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

  /* channelGroupTable(model, month) -> one row per channel group for the month, plus the all-channels row,
   * which is the sum of the rows above it. */
  function channelGroupTable(model, ym) {
    var p = monthPeriod(model, ym), cp = comparePeriod(model, p);
    var linesOnly = cp ? !holdsWholeMonths(model, cp.from, cp.to) : false;
    var all = { sales: 0, cost: 0, fees: 0, units: 0, unallocatedDiscounts: 0, unallocatedFees: 0, leftOut: null }, nowAll = 0, thenAll = 0;
    var rows = model.groups.map(function (g) {
      var t = totals(model, p.from, p.to, [g.key]);
      ["sales", "cost", "fees", "units", "unallocatedDiscounts", "unallocatedFees"].forEach(function (k) { all[k] += t[k]; });
      var row = { key: g.key, label: g.label, totals: t, change: null };
      if (cp) {
        var now = linesOnly ? totals(model, p.from, p.to, [g.key], { itemLinesOnly: true }).sales : t.sales;
        var then = totals(model, cp.from, cp.to, [g.key], { itemLinesOnly: linesOnly }).sales;
        nowAll += now; thenAll += then;
        row.change = change(now, then);
      }
      return row;
    });
    finishTotals(all);
    rows.forEach(function (r) { r.share = ratio(r.totals.sales, all.sales); });
    return { month: ym, rows: rows, total: { key: "all", label: "All channels", totals: all, share: all.sales > 0 ? 1 : null, change: cp ? change(nowAll, thenAll) : null },
      compare: cp ? { from: dayIso(cp.from), to: dayIso(cp.to), basis: linesOnly ? "item_lines" : "whole" } : null };
  }

  // ---- Budget and target pace. Figures are supplied on request only, with a source label.
  function suppliedLabel(s, what) {
    if (!s || !has(SOURCE_LABELS, s.source)) throw fail("supplied_source", what + " needs source manual or ai_analysis");
    return SOURCE_LABELS[s.source] + (s.note ? ": " + str(s.note) : "");
  }
  /* paceCore: the plan (per month, or an annual figure spread by days) against actual sales to a day.
   * actualByMonth: {ym: cents}; covered(ym): the data holds that whole month (up to asOf in its month). */
  function paceCore(year, planMonths, annual, actualByMonth, covered, asOf) {
    if (asOf < dayNum(year + "-01-01")) return { year: year, state: "not_started", text: "The " + year + " figures start on 1 Jan " + year + ".", assumptions: [] };
    asOf = Math.min(asOf, dayNum(year + "-12-31"));
    var ymAsOf = monthOf(asOf);
    var months = [], missing = [];
    for (var k = 0; k < 12; k++) months.push(addMonths(year + "-01", k));
    var elapsed = months.filter(function (ym) { return ym <= ymAsOf; });
    elapsed.forEach(function (ym) { if (!covered(ym)) missing.push(ym); });
    var yearDays = dayNum((year + 1) + "-01-01") - dayNum(year + "-01-01");
    var dayOfMonth = asOf - monthStart(ymAsOf) + 1, monthDays = monthEnd(ymAsOf) - monthStart(ymAsOf) + 1;
    var plan, expected, assumptions = [];
    if (planMonths) {
      plan = months.reduce(function (n, ym) { return n + (planMonths[ym] || 0); }, 0);
      expected = 0;
      elapsed.forEach(function (ym) {
        expected += ym < ymAsOf ? (planMonths[ym] || 0) : Math.round((planMonths[ym] || 0) * dayOfMonth / monthDays);
      });
      assumptions.push(monthLabel(ymAsOf) + " counts pro rata by day: " + dayOfMonth + " of " + monthDays + " days.");
    } else {
      plan = annual;
      expected = Math.round(annual * (asOf - dayNum(year + "-01-01") + 1) / yearDays);
      assumptions.push("The annual figure is spread evenly by day: " + (asOf - dayNum(year + "-01-01") + 1) + " of " + yearDays + " days.");
    }
    var out = { year: year, asOf: dayIso(asOf), plan: plan, expectedToDate: expected, assumptions: assumptions };
    if (missing.length) {
      out.state = "missing_actuals";
      out.missingMonths = missing;
      out.text = "Actual sales for " + missing.map(monthLabel).join(", ") + " are not in the data, so the pace is not shown.";
      return out;
    }
    var actual = elapsed.reduce(function (n, ym) { return n + (actualByMonth[ym] || 0); }, 0);
    var daysLeft = dayNum((year + 1) + "-01-01") - asOf - 1, monthsLeft = daysLeft / yearDays * 12;
    out.actualToDate = actual;
    out.gap = actual - expected;
    out.state = out.gap >= 0 ? "ahead" : "behind";
    out.remaining = plan - actual;
    out.monthsLeft = Math.round(monthsLeft * 100) / 100;
    out.neededPerMonth = daysLeft > 0 ? Math.round(out.remaining / monthsLeft) : null;
    assumptions.push("Needed per month = what is left of the year's figure / months left (days left in the year / days in the year x 12).");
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
      return { year: year, months: pm, annual: null };
    }
    if (has(s, "annual_cents")) return { year: year, months: null, annual: intCents(s.annual_cents, what + " annual") };
    throw fail("supplied_shape", what + " needs months or annual_cents");
  }

  /* budgetPace(model, supplied, sel) -> sales against the budget for the picked channel groups.
   * supplied: null, or { budget: { source, note, year, groups: { <group key>: { months: {ym: cents} } or
   * { annual_cents } } } }. sel: { asOfMonth, channels }. The as-of day is the file's last day in its
   * last month, else the month end. */
  function budgetPace(model, supplied, sel) {
    var b = supplied && supplied.budget;
    if (!b) return { state: "none", text: NO_BUDGET };
    var label = suppliedLabel(b, "budget");
    var pick = selection(sel.channels || [], groupOptions(model)), keys = pick.values;
    Object.keys(b.groups || {}).forEach(function (k) { if (groupOptions(model).indexOf(k) < 0) throw fail("supplied_shape", "budget group " + k + " is not a channel group"); });
    var lacking = keys.filter(function (k) { return !b.groups || !b.groups[k]; });
    if (lacking.length) return { state: "none", label: label, text: NO_BUDGET + " for " + lacking.map(function (k) { return groupLabel(model, k); }).join(", ") + "." };
    var plans = keys.map(function (k) { return planOf(Object.assign({ year: b.year }, b.groups[k]), "budget " + k); });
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
    model.months.forEach(function (ym) { if (ym <= ymAsOf) actual[ym] = totals(model, monthPeriod(model, ym).from, monthPeriod(model, ym).to, keys).sales; });
    var covered = function (ym) { return model.dataFrom <= monthStart(ym) && model.months.indexOf(ym) >= 0; };
    var out = paceCore(b.year, planMonths, annual, actual, covered, asOf);
    out.label = label;
    out.channels = selectionLabel(pick, function (k) { return groupLabel(model, k); }, "All channels");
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
    if (!t || !t.platforms || !t.platforms[platform]) return { state: "none", platform: platform, text: NO_TARGET + (t ? " for " + platform + "." : "") };
    var label = suppliedLabel(t, "target");
    var pl = planOf(Object.assign({ year: t.year }, t.platforms[platform]), "target " + platform);
    var ymAsOf = checkMonth(sel.asOfMonth), last = feed.months.length ? feed.months[feed.months.length - 1].month : null;
    var asOf = ymAsOf === last && feed.asOf ? dayNum(feed.asOf) : monthEnd(ymAsOf);
    if (monthOf(asOf) !== ymAsOf) asOf = monthEnd(ymAsOf);
    var actual = {};
    feed.months.forEach(function (m) { actual[m.month] = m.platforms[platform].sales; });
    var covered = function (ym) {
      return feed.months.some(function (m) { return m.month === ym; }) && (feed.dataFrom === null || feed.dataFrom <= monthStart(ym));
    };
    var out = paceCore(pl.year, pl.months, pl.annual, actual, covered, asOf);
    out.label = label;
    out.platform = platform;
    out.assumptions.unshift("Actual = " + platform + " sales in AutoCount 2, ex-GST after vouchers. The platform's own \"net sales\" may be defined differently.");
    if (out.state === "behind") out.text = platform + " behind target pace by S$" + formatCents(-out.gap) + ".";
    else if (out.state === "ahead") out.text = platform + " on or ahead of target pace by S$" + formatCents(out.gap) + ".";
    return out;
  }

  // ---- Monthly report (plan r2 section 10): laid out like the finance lead's monthly Esales email.
  function topBy(rows, key, n) {
    var by = {};
    rows.forEach(function (r) {
      var k = r[key];
      var o = by[k] || (by[k] = { key: k, description: r.description, brand: r.brand, units: 0, netSale: 0, profitAfterFees: 0 });
      o.units += r.units; o.netSale += r.netSale; o.profitAfterFees += r.profitAfterFees;
    });
    return Object.keys(by).map(function (k) { var o = by[k]; o.marginAfterFees = ratio(o.profitAfterFees, o.netSale); return o; })
      .sort(function (a, b) { return b.profitAfterFees - a.profitAfterFees || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0); })
      .slice(0, n);
  }
  /* monthlyReport(feed, ym, opts) -> the report's tables for one month. opts: { supplied, model,
   * budgetChannels, targetPlatform, top }. The Total / Whole month columns are the sums of the platform
   * columns, so every table adds up. */
  function monthlyReport(feed, ym, opts) {
    opts = opts || {};
    var m = feedMonth(feed, checkMonth(ym)), ps = feed.platforms, top = opts.top || DEFAULTS.top;
    var sum = function (k) { return ps.reduce(function (n, p) { return n + m.platforms[p][k]; }, 0); };
    var expenseRows = m.feeLines.map(function (r) { return { name: r.name, values: ps.map(function (p) { return r.byPlatform[p]; }), total: r.total }; });
    var expenseTotal = { name: "Total expenses (net)", values: ps.map(function (p) { return m.platforms[p].fees; }), total: sum("fees") };
    var col = function (k) { return ps.map(function (p) { return m.platforms[p][k]; }).concat([sum(k)]); };
    var sales = col("sales"), before = col("profit_before_fees"), fees = col("fees"), after = col("profit_after_fees");
    var pcts = function (a) { return a.map(function (v, i) { return ratio(v, sales[i]); }); };
    var check = before.map(function (v, i) { return v + fees[i] - after[i]; });
    if (check.some(function (c) { return c !== 0; })) throw fail("report_inconsistent", ym + " profit before fees + expenses - profit after fees is not 0");
    var summary = [
      { key: "sales", label: "Sales", cents: sales },
      { key: "profit_before_fees", label: "Profit before fees", cents: before },
      { key: "margin_before_fees", label: "Margin before fees", ratio: pcts(before) },
      { key: "expenses", label: "Total expenses (net)", cents: fees },
      { key: "expenses_pct", label: "Expenses as % of sales", ratio: pcts(fees.map(function (v) { return -v; })) },
      { key: "profit_after_fees", label: "Profit after fees", cents: after },
      { key: "margin_after_fees", label: "Margin after fees", ratio: pcts(after) }
    ];
    var marketing = { state: "none", text: NOTE_MARKETING };
    var mk = opts.supplied && opts.supplied.marketing;
    if (mk && mk.months && mk.months[ym]) {
      var mm = mk.months[ym];
      var spend = ps.map(function (p) {
        if (!has(mm, p)) throw fail("supplied_shape", "marketing " + ym + " has no " + p + " figure");
        return intCents(mm[p], "marketing " + ym + " " + p);
      });
      spend.push(spend.reduce(function (n, v) { return n + v; }, 0));
      var net = after.map(function (v, i) { return v - spend[i]; });
      marketing = { state: "supplied", label: suppliedLabel(mk, "marketing"), spend: spend, profitAfterMarketing: net, marginAfterMarketing: pcts(net),
        text: "Marketing spend outside AutoCount, as supplied (" + suppliedLabel(mk, "marketing") + "). Not AutoCount data." };
    }
    var allFinal = ps.every(function (p) { return m.status[p].state === "final"; });
    var pace = {
      budget: opts.model ? budgetPace(opts.model, opts.supplied || null, { asOfMonth: ym, channels: opts.budgetChannels || ["esales"] }) : { state: "none", text: NO_BUDGET },
      target: targetPace(feed, opts.supplied || null, { platform: opts.targetPlatform || ps[0], asOfMonth: ym })
    };
    return {
      month: ym, label: m.label, title: "Esales report: " + monthLabel(ym), platforms: ps,
      status: ps.map(function (p) { return { platform: p, state: m.status[p].state, text: statusText(m.status[p]), restatedAfterFinal: m.status[p].restated }; }),
      allFinal: allFinal,
      expenses: { columns: ps.concat(["Total"]), note: "Negatives are costs, positives are rebates. S$ ex-GST.", rows: expenseRows, total: expenseTotal },
      summary: { columns: ps.concat(["Whole month"]), rows: summary, check: check },
      marketing: marketing, pace: pace,
      topBrands: topBy(m.brands, "key", top), topItems: topBy(m.items, "key", top),
      notes: [NOTE_SALES, "Margin = profit / sales (sales before fees).", "Figures include credit notes dated in the month, so reversed fees on returns appear as positive amounts."]
    };
  }

  // ---- Home alerts (plan r2 section 9), in the plan's order. A source the page has not loaded gives a
  // "Not loaded" line instead of disappearing.
  function notLoaded(what, page) { return { kind: what.kind, level: "idle", word: "Not loaded", title: what.title + " not loaded on this page", detail: "", page: page }; }
  function arapCheck(side, what) {
    var t = side && side.totals;
    if (!t || !Array.isArray(t.by_bucket_due)) throw fail("arap_shape", what + " totals missing");
    var buckets = t.by_bucket_due.map(function (v, i) { return toCents(v, what + " bucket " + i); });
    if (buckets.reduce(function (n, v) { return n + v; }, 0) + toCents(t.unapplied, what + " unapplied") !== toCents(t.outstanding, what + " outstanding")) {
      throw fail("arap_inconsistent", what + " buckets + unapplied do not add up to outstanding");
    }
    return buckets;
  }
  /* arapFacts(raw, opts) -> AR overdue over N days (default 90) and AP due this week, checked to add up. */
  function arapFacts(raw, opts) {
    opts = opts || {};
    if (!raw || raw.schema !== ARAP_SCHEMA) throw fail("arap_schema");
    if (parseInt(raw.schema_version, 10) !== 1) throw fail("arap_version");
    var over = opts.arOverDays || DEFAULTS.arOverDays;
    var bounds = raw.aging && raw.aging.boundaries, k = Array.isArray(bounds) ? bounds.indexOf(over) : -1;
    if (k < 0) throw fail("arap_shape", "no ageing boundary at " + over + " days");
    var ar = arapCheck(raw.ar, "AR"), arOver = ar.slice(k + 1).reduce(function (n, v) { return n + v; }, 0);
    var parties = (raw.ar.parties || []).filter(function (p) {
      return (p.by_bucket_due || []).slice(k + 1).some(function (v) { return toCents(v, "AR party bucket") !== 0; });
    });
    var sch = raw.ap && raw.ap.schedule, wk = sch && sch.this_week;
    if (!wk) throw fail("arap_shape", "AP schedule missing");
    var apWeek = toCents(wk.total, "AP this week"), apParties = (wk.parties || []);
    if (apParties.reduce(function (n, p) { return n + toCents(p.amount, "AP this week party"); }, 0) !== apWeek) throw fail("arap_inconsistent", "AP this week parties do not add up to its total");
    return { asAt: str(raw.as_at_local), staleAfterMinutes: raw.stale_after_minutes, overDays: over, arOverdueOver: arOver, arOverParties: parties.length,
      arOverdue: toCents(raw.ar.totals.overdue, "AR overdue"), apWeekStart: str(sch.week_starts), apThisWeek: apWeek, apThisWeekParties: apParties.length };
  }

  /* topSellerStock(model, index, sel, opts) -> the period's top sellers by units with their stock now.
   * index: XBTopSellers.parseStockIndex(...) (items byCode with stockNow over sellable locations).
   * sel: { from, to (ISO days), channels }. opts: { top, lowCoverWeeks }. */
  function topSellerStock(model, index, sel, opts) {
    opts = opts || {};
    if (!index || !index.byCode) throw fail("index_missing");
    var keys = selection(sel.channels || [], groupOptions(model)).values;
    var from = Math.max(dayNum(sel.from), model.dataFrom), to = Math.min(dayNum(sel.to), model.dataTo), days = to - from + 1;
    if (days < 1) throw fail("period", "end before start");
    var units = {};
    model.rows.forEach(function (r) { if (r.day >= from && r.day <= to && keys.indexOf(r.group) >= 0) units[r.item] = (units[r.item] || 0) + r.units; });
    var low = opts.lowCoverWeeks || DEFAULTS.lowCoverWeeks;
    var rows = Object.keys(units).filter(function (c) { return units[c] > 0; })
      .sort(function (a, b) { return units[b] - units[a] || (a < b ? -1 : 1); }).slice(0, opts.top || DEFAULTS.topSellers)
      .map(function (code) {
        var ix = index.byCode[codeKey(code)], stock = ix ? ix.stockNow : null;
        var cover = stock === null ? null : stock <= 0 ? 0 : stock / (units[code] / (days / 7));
        var state = stock === null ? "not_in_item_list" : stock < 0 ? "below_zero" : stock === 0 ? "zero" : cover < low ? "low" : "ok";
        return { item: code, description: ix ? ix.description : "", units: units[code], stockNow: stock, coverWeeks: cover, state: state };
      });
    return { from: dayIso(from), to: dayIso(to), lowCoverWeeks: low, rows: rows,
      counts: { belowZero: rows.filter(function (r) { return r.state === "below_zero"; }).length, zero: rows.filter(function (r) { return r.state === "zero"; }).length,
        low: rows.filter(function (r) { return r.state === "low"; }).length, notInItemList: rows.filter(function (r) { return r.state === "not_in_item_list"; }).length } };
  }

  /* homeAlerts(input) -> the Needs attention list.
   * input: { feed, month, targetPace, speed (buying_tools salesClearSpeed result), stock (topSellerStock),
   *   arap (arapFacts), files: [{ name, asOf (ISO with offset), staleAfterMinutes }], now (ISO with offset) }. */
  function homeAlerts(input) {
    var out = [], m = input.feed ? feedMonth(input.feed, input.month) : null;
    // 1. Target pace.
    var tp = input.targetPace;
    if (!tp) out.push(notLoaded({ kind: "target", title: "Target pace" }, "sales"));
    else if (tp.state === "behind") out.push({ kind: "target", level: "warn", word: "Behind target", title: tp.text, detail: tp.label, page: "sales" });
    else if (tp.state === "ahead") out.push({ kind: "target", level: "ok", word: "On pace", title: tp.text, detail: tp.label, page: "sales" });
    else out.push({ kind: "target", level: "idle", word: tp.state === "none" ? "No target" : "Not shown", title: tp.text, detail: "", page: "sales" });
    // 2. Month still provisional; 3. data checks.
    if (!m) {
      out.push(notLoaded({ kind: "provisional", title: "Month status" }, "report"));
      out.push(notLoaded({ kind: "data_checks", title: "Sales data checks" }, "checks"));
    } else {
      var prov = input.feed.platforms.filter(function (p) { return m.status[p].state !== "final"; });
      out.push(prov.length
        ? { kind: "provisional", level: "warn", word: "Provisional", title: m.label + " figures are still provisional",
            detail: prov.map(function (p) { return p + ": " + statusText(m.status[p]); }).join(" "), page: "report" }
        : { kind: "provisional", level: "ok", word: "Final", title: m.label + " figures are final on every platform", detail: "", page: "report" });
      var nf = m.issues.noFee.length, un = m.issues.unallocated.length, held = m.held.reduce(function (n, h) { return n + h.orders; }, 0);
      out.push(nf || un || held
        ? { kind: "data_checks", level: "warn", word: "Data", title: nf + " marketplace orders with no fee lines, " + un + " unallocated vouchers or fees, " + held + " held orders",
            detail: "Margin after fees is overstated for orders whose fees have not arrived.", page: "checks", counts: { noFee: nf, unallocated: un, held: held } }
        : { kind: "data_checks", level: "ok", word: "Data", title: "No open sales data checks for " + m.label, detail: "", page: "checks", counts: { noFee: 0, unallocated: 0, held: 0 } });
    }
    // 4. Lost demand.
    var sp = input.speed;
    if (!sp) out.push(notLoaded({ kind: "lost_demand", title: "Lost demand" }, "buying"));
    else {
      var lost = sp.rows.filter(function (r) { return r.lostDemand; }).sort(function (a, b) { return b.units - a.units || (a.key < b.key ? -1 : 1); });
      out.push(lost.length
        ? { kind: "lost_demand", level: "crit", word: "Lost demand", title: lost.length + " sold out fast and are still out",
            detail: lost.slice(0, 3).map(function (r) { return r.label + ": " + r.signal + (r.onOrder ? " (" + r.onOrder + " on order)" : ""); }).join(" "), page: "buying", count: lost.length }
        : { kind: "lost_demand", level: "ok", word: "Lost demand", title: "Nothing sold out fast and stayed out", detail: "", page: "buying", count: 0 });
    }
    // 5. Top sellers at or below zero, or low.
    var st = input.stock;
    if (!st) out.push(notLoaded({ kind: "stock", title: "Top seller stock" }, "stock"));
    else {
      var c = st.counts, bad = c.belowZero + c.zero + c.low;
      out.push(bad
        ? { kind: "stock", level: c.belowZero ? "crit" : "warn", word: "Stock", title: bad + " of the top " + st.rows.length + " sellers are low, out or below zero",
            detail: c.belowZero + " below zero, " + c.zero + " at zero, " + c.low + " under " + st.lowCoverWeeks + " weeks of cover.", page: "stock", counts: c }
        : { kind: "stock", level: "ok", word: "Stock", title: "Top sellers all have " + st.lowCoverWeeks + " weeks of cover or more", detail: "", page: "stock", counts: c });
    }
    // 6. AR overdue; 7. AP due this week.
    var a = input.arap;
    if (!a) {
      out.push(notLoaded({ kind: "ar", title: "AR" }, "stock"));
      out.push(notLoaded({ kind: "ap", title: "AP" }, "stock"));
    } else {
      out.push(a.arOverdueOver > 0
        ? { kind: "ar", level: "crit", word: "AR", title: "AR overdue over " + a.overDays + " days: S$" + formatCents(a.arOverdueOver), detail: a.arOverParties + " customer" + (a.arOverParties === 1 ? "" : "s") + ". Total AR overdue S$" + formatCents(a.arOverdue) + ".", page: "stock" }
        : { kind: "ar", level: "ok", word: "AR", title: "Nothing overdue over " + a.overDays + " days", detail: "Total AR overdue S$" + formatCents(a.arOverdue) + ".", page: "stock" });
      out.push({ kind: "ap", level: a.apThisWeek ? "info" : "ok", word: "AP", title: "AP due this week: S$" + formatCents(a.apThisWeek), detail: a.apThisWeekParties + " supplier" + (a.apThisWeekParties === 1 ? "" : "s") + ", week from " + a.apWeekStart + ".", page: "stock" });
    }
    // 8. Data files older than their schedule.
    if (!input.files) out.push(notLoaded({ kind: "files", title: "Data file times" }, "checks"));
    else {
      var now = Date.parse(str(input.now));
      if (!isFinite(now)) throw fail("now", "a time with its offset is needed");
      var late = input.files.filter(function (f) {
        var at = Date.parse(str(f.asOf));
        if (!isFinite(at) || typeof f.staleAfterMinutes !== "number") throw fail("files", str(f.name) + " time or schedule missing");
        return now - at > f.staleAfterMinutes * 60000;
      });
      out.push(late.length
        ? { kind: "files", level: "warn", word: "Late", title: late.length + " data file" + (late.length === 1 ? " is" : "s are") + " older than " + (late.length === 1 ? "its" : "their") + " schedule",
            detail: late.map(function (f) { return f.name; }).join(", "), page: "checks" }
        : { kind: "files", level: "ok", word: "On time", title: "All data files are on schedule", detail: "", page: "checks" });
    }
    return out;
  }

  // ---- Formatting for tables and copy: "1,234.56" (cents in), "32.08%" (ratio in), "n/a" for null.
  function formatCents(c) {
    if (typeof c !== "number" || !isFinite(c)) return "n/a";
    var neg = c < 0, a = Math.abs(Math.round(c)), whole = String(Math.floor(a / 100)), frac = String(a % 100);
    return (neg ? "-" : "") + whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + "." + (frac.length < 2 ? "0" : "") + frac;
  }
  function formatPct(r, dp) {
    if (typeof r !== "number" || !isFinite(r)) return "n/a";
    return (r * 100).toFixed(dp === undefined ? 2 : dp) + "%";
  }

  return {
    ALL: ALL, NO_BUDGET: NO_BUDGET, NO_TARGET: NO_TARGET, DEFAULTS: DEFAULTS, SOURCE_LABELS: SOURCE_LABELS, FIXED_GROUPS: FIXED_GROUPS,
    dayNum: dayNum, dayIso: dayIso, monthLabel: monthLabel,
    filterOptions: filterOptions, selection: selection, selectionLabel: selectionLabel,
    parseItemDays: parseItemDays, parseMarginFeed: parseMarginFeed, reconcile: reconcile,
    groupOptions: groupOptions, groupLabel: groupLabel, monthPeriod: monthPeriod, totals: totals,
    homeTiles: homeTiles, channelGroupTable: channelGroupTable,
    budgetPace: budgetPace, targetPace: targetPace, monthlyReport: monthlyReport,
    arapFacts: arapFacts, topSellerStock: topSellerStock, homeAlerts: homeAlerts,
    formatCents: formatCents, formatPct: formatPct
  };
});
