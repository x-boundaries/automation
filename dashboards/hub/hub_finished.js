/* XB Performance Hub: the finished-days rule (#292 row 128).
 *
 * The sales files are read a few hours into a day, so that day is never a whole day. This is the one place that
 * leaves it out: the page cuts both sales files here once, straight after it has read them, and every page then
 * works from the same finished days. No view has a rule of its own, so one period has one figure everywhere.
 *
 * Last finished day = the day before the files were read (as_of_local), or the file's last day when that is earlier.
 *
 * cut(feed, days) takes the two files as read and gives new ones (the ones given are not changed):
 *   - days (xb.ac2.sales_item_days): the lines after the last finished day go, and data_to is that day.
 *   - feed (xb.ac2.sales_margin_feed): the running month's platforms, whole, items, brands, fee and voucher lines and
 *     store figures leave out the documents dated after that day, from the feed's own order documents. Its data_to is
 *     that day. The orders lists are not cut, so an order of last night can still be looked up.
 *   - A month with no finished day yet (files read on the 1st) is left out of both.
 *   - left = null when every day is finished, else { to, from, until, readAt, text, lookup }: text says what the figures
 *     leave out, lookup that Order lookup still holds it.
 * The page checks the two files against each other (HM.reconcile) before and after the cut. Anything that cannot be
 * worked out to the cent throws: no figure is shown rather than a wrong one.
 *
 * Vouchers and fees on no item are dated by month in the item days file, so for the other channels they stay in the
 * running month. For the marketplace the documents say which day they are from.
 * Pure functions: no DOM, no network, no clock. Tests: tests/test_hub_finished.py.
 */
(function (root, factory) {
  "use strict";
  var api = typeof module === "object" && module.exports ? factory(require("./hub_metrics.js")) : factory(root.XBHubMetrics);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubFinished = api;
})(typeof self !== "undefined" ? self : this, function (HM) {
  "use strict";

  var MARKETPLACE = "marketplace";
  // How the sales builder says where a document's vouchers and fees went (scripts/sales_margin_build.py).
  var SHARED = "deductions shared over ", LOOSE = "deductions unallocated";
  var MONEY = ["sales", "discounts", "cost", "profit_before_fees", "fees", "profit_after_fees"];

  function fail(code, detail) { var e = new Error(code + (detail ? ": " + detail : "")); e.code = code; return e; }
  function cents(v) { return Math.round((v || 0) * 100); }
  function sgd(c) { return c / 100 + 0; }
  function units(v) { return Math.round(v * 10000) / 10000 + 0; }
  function ratio(a, b) { return b ? Math.round(a / b * 1000000) / 1000000 + 0 : null; }
  function str(v) { return v === null || v === undefined ? "" : String(v); }
  function add(o, k, n) { o[k] = (o[k] || 0) + n; }
  function sum(rows, at) { return rows.reduce(function (n, r) { return n + cents(r[at]); }, 0); }
  // The builder's own way to share an amount (split_cents): pro rata in whole cents, the spare cents to the largest parts.
  function split(total, weights) {
    var all = weights.reduce(function (n, w) { return n + w; }, 0), sign = total < 0 ? -1 : 1, left = Math.abs(total);
    if (!all) return weights.map(function () { return 0; });
    var parts = weights.map(function (w, i) { var v = Math.abs(total) * w, q = Math.floor(v / all); left -= q; return { i: i, q: q, r: v - q * all }; });
    parts.slice().sort(function (a, b) { return b.r - a.r || a.i - b.i; }).slice(0, left).forEach(function (x) { x.q++; });
    return parts.map(function (x) { return sign * x.q; });
  }

  // The last finished day of a file read at as_of_local, as a day number.
  function lastDay(days) { return Math.min(HM.dayNum(days.data_to), HM.dayNum(days.as_of_local) - 1); }

  function label(iso) { var m = HM.monthLabel(iso.slice(0, 7)).split(" "); return +iso.slice(8, 10) + " " + m[0] + " " + m[1]; }
  function leftOut(days, last) {
    var to = HM.dayIso(last), from = HM.dayIso(last + 1), until = str(days.data_to).slice(0, 10), at = str(days.as_of_local);
    var time = /T(\d\d:\d\d)/.exec(at);
    return { to: to, from: from, until: until, readAt: time ? time[1] : "",
      text: "Sales count finished days only, to " + label(to) + ". " + (from === until ? label(from) + " is" : label(from) + " to " + label(until) + " are") +
        " left out, because AutoCount was read " + (time ? "at " + time[1] + " " : "") + "on " + label(at.slice(0, 10)) + ", before the day was over.",
      lookup: "Order lookup also holds " + label(from) + (from === until ? "" : " to " + label(until)) + (time ? ", up to " + time[1] : "") + ", when AutoCount was read. That day was not over, so an order of that day may not be complete." };
  }

  function cut(feed, days) {
    var start = HM.dayNum(days.data_from), last = lastDay(days);
    if (HM.dayNum(days.data_to) <= last || last < start) return { feed: feed, days: days, left: null };   // nothing to leave out, or nothing finished yet
    var ym = HM.dayIso(last).slice(0, 7), D = {}, gone = [];
    (days.row_fields || []).forEach(function (f, i) { D[f] = i; });
    var rows = days.rows.filter(function (r) { var keep = start + r[D.day] <= last; if (!keep) gone.push(r); return keep; });
    var U = {};
    (days.unallocated_fields || []).forEach(function (f, i) { U[f] = i; });
    var market = days.channels.map(function (c) { return str(c.name); }).indexOf(MARKETPLACE);
    var out = cutFeed(feed, HM.dayIso(last), ym);
    var loose = days.unallocated.filter(function (u) { return str(u[U.month]) <= ym; }).map(function (u) { return u.slice(); });
    loose.forEach(function (u) {
      if (u[U.channel] !== market || str(u[U.month]) !== ym) return;
      u[U.discounts] -= out.loose.discounts; u[U.fees] -= out.loose.fees;
    });
    loose = loose.filter(function (u) {
      return u[U.channel] !== market || str(u[U.month]) !== ym || u.some(function (v, i) { return i !== U.month && i !== U.channel && i !== U.customer_group && v; });
    });
    var newDays = Object.assign({}, days, { data_to: HM.dayIso(last), rows: rows, unallocated: loose });
    if (Array.isArray(days.months)) newDays.months = days.months.filter(function (m) { return str(m.month) <= ym; });
    if (out.month) {
      var cost = rows.reduce(function (n, r) { return r[D.channel] === market && HM.dayIso(start + r[D.day]).slice(0, 7) === ym ? n + r[D.cost] : n; }, 0);
      settleCost(out.month, cost, out.lines);
    }
    if (out.feed.stores) out.feed.stores = cutStores(out.feed.stores, days, D, gone, start, ym, out.loose.discounts, HM.dayIso(last + 1).slice(0, 7) !== ym);
    return { feed: out.feed, days: newDays, left: leftOut(days, last) };
  }

  // ---- The margin feed's running month, less the documents after the last finished day.
  function cutFeed(feed, to, ym) {
    var res = { feed: Object.assign({}, feed, { data_to: to }), month: null, lines: 0, loose: { discounts: 0, fees: 0 } };
    res.feed.months = feed.months.filter(function (m) { return m.month <= ym; }).map(function (m) {
      if (m.month !== ym) return m;
      var late = false;
      (m.orders || []).forEach(function (o) { o.documents.forEach(function (d) { if (d.date > to) late = true; }); });
      return late ? (res.month = cutMonth(m, to, res)) : m;
    });
    // A month whose only sales are on the day left out has not begun on finished days.
    if (res.month && !res.month.kept) { res.feed.months = res.feed.months.filter(function (m) { return m !== res.month; }); res.month = null; }
    if (res.month) delete res.month.kept;
    return res;
  }

  function cutMonth(m, to, res) {
    var brandOf = {}, off = {}, items = {}, brands = {}, kept = { items: {}, brands: {}, fees: {}, discounts: {} }, names = { fees: {}, discounts: {} }, count = {}, docs = {}, late = [], keptAny = false;
    m.items.forEach(function (i) { brandOf[i.platform + "|" + i.item_code] = i.brand; });
    Object.keys(m.platforms).forEach(function (p) { off[p] = { sales: 0, discounts: 0, cost: 0, fees: 0 }; count[p] = { orders: {}, documents: 0, noFee: 0, noFeeValue: 0 }; });
    m.orders.forEach(function (o) { o.documents.forEach(function (d) { docs[d.doc_no] = d; }); });
    function brandKey(p, code) {
      if (!Object.prototype.hasOwnProperty.call(brandOf, p + "|" + code)) throw fail("feed_inconsistent", "an order's item is not in the month's items");
      return p + "|" + brandOf[p + "|" + code];
    }
    // What comes off the item's row and off its brand's row.
    function offOf(p, code) {
      return [[items, p + "|" + code], [brands, brandKey(p, code)]].map(function (k) {
        return k[0][k[1]] = k[0][k[1]] || { units: 0, gross: 0, discount: 0, cost: 0, fees: 0, late_fees: 0, giveaway_lines: 0 };
      });
    }

    m.orders.forEach(function (o) {
      var p = o.platform, c = count[p], t = off[p];
      if (!t) throw fail("feed_inconsistent", "an order names an unknown platform");
      o.documents.forEach(function (d) {
        var keep = d.date <= to;
        d.products.forEach(function (x) {   // [code, description, units, gross, cost, voucher share, fee share, late fee share]
          if (keep) {
            [[kept.items, p + "|" + x[0]], [kept.brands, brandKey(p, x[0])]].forEach(function (k) { (k[0][k[1]] = k[0][k[1]] || {})[o.order_id] = 1; });
            return;
          }
          res.lines++;
          offOf(p, x[0]).forEach(function (a) {
            a.units += x[2]; a.gross += cents(x[3]); a.cost += cents(x[4]); a.discount += cents(x[5]); a.fees += cents(x[6]); a.late_fees += cents(x[7]);
            if (!cents(x[3])) a.giveaway_lines++;
          });
        });
        if (keep) {
          keptAny = true; c.documents++;
          if (d.products.length || d.discounts.length) c.orders[o.order_id] = 1;
          if (d.doc_type === "IV" && !d.fees.length && (d.products.length || d.discounts.length)) {
            c.noFee++; c.noFeeValue += sum(d.discounts, 1) + sum(d.products, 3);
          }
        } else {
          // The document's own voucher and fee lines, wherever they were shared to.
          var vouchers = sum(d.discounts, 1), fees = sum(d.fees, 1);
          t.sales += sum(d.products, 3) + vouchers; t.cost += sum(d.products, 4); t.discounts += vouchers; t.fees += fees;
          if (str(d.note).indexOf(LOOSE) === 0) {
            var g = t.loose = t.loose || { discounts: 0, fees: 0, documents: 0 };
            g.documents++; g.discounts += vouchers; g.fees += fees; res.loose.discounts += vouchers; res.loose.fees += fees;
          } else if (str(d.note).indexOf(SHARED) === 0) late.push({ p: p, over: str(d.note).slice(SHARED.length).split(", "), discounts: vouchers, fees: fees });
        }
        ["fees", "discounts"].forEach(function (kind) {
          d[kind].forEach(function (l) {
            var k = p + "|" + l[0];
            if (keep) kept[kind][k] = 1; else add(names[kind], k, cents(l[1]));
          });
        });
      });
    });
    // Vouchers and fees of a document with no product, shared over the order's earlier sales: they come off those items.
    late.forEach(function (x) {
      var lines = [];
      x.over.forEach(function (n) { if (docs[n]) lines = lines.concat(docs[n].products); });
      var weights = lines.map(function (l) { return Math.abs(cents(l[3])); }), ds = split(x.discounts, weights), fs = split(x.fees, weights);
      var i = 0;
      x.over.forEach(function (n) {
        if (!docs[n]) return;
        docs[n].products.forEach(function (l) {
          if (docs[n].date <= to) offOf(x.p, l[0]).forEach(function (a) { a.discount += ds[i]; a.fees += fs[i]; a.late_fees += fs[i]; });
          i++;   // a sale of the day left out took its share with it above
        });
      });
    });

    var out = Object.assign({}, m, { platforms: {}, kept: keptAny });
    Object.keys(m.platforms).forEach(function (p) {
      var f = m.platforms[p], t = off[p], c = count[p], n = Object.assign({}, f);
      ["sales", "discounts", "cost", "fees"].forEach(function (k) { n[k] = sgd(cents(f[k]) - t[k]); });
      n.orders = Object.keys(c.orders).length;
      if (f.documents !== undefined) n.documents = c.documents;
      if (f.no_fee_orders) n.no_fee_orders = { count: c.noFee, value: sgd(c.noFeeValue), pct_of_sales: ratio(c.noFeeValue, cents(n.sales)) };
      out.platforms[p] = profits(n);
    });
    out.whole = wholeOf(m.whole, out.platforms);
    out.items = cutRows(m.items, items, kept.items, "item_code");
    out.brands = cutRows(m.brands, brands, kept.brands, "brand");
    out.fee_items = cutNames(m.fee_items, names.fees, kept.fees);
    out.discount_items = cutNames(m.discount_items, names.discounts, kept.discounts);
    if (m.unallocated) {
      out.unallocated = {};
      Object.keys(m.unallocated).forEach(function (p) {
        var u = m.unallocated[p], g = (off[p] && off[p].loose) || { discounts: 0, fees: 0, documents: 0 }, left = u.documents - g.documents;
        if (left > 0) out.unallocated[p] = { discounts: sgd(cents(u.discounts) - g.discounts), fees: sgd(cents(u.fees) - g.fees), documents: left };
      });
    }
    if (m.issues) {
      out.issues = {};
      Object.keys(m.issues).forEach(function (k) { out.issues[k] = Array.isArray(m.issues[k]) ? m.issues[k].filter(function (r) { return !r.date || r.date <= to; }) : m.issues[k]; });
    }
    return out;
  }
  function profits(f) {
    var s = cents(f.sales), before = s - cents(f.cost), after = before + cents(f.fees);
    f.profit_before_fees = sgd(before); f.profit_after_fees = sgd(after);
    f.margin_before_fees = ratio(before, s); f.fees_pct_of_sales = ratio(-cents(f.fees), s); f.margin_after_fees = ratio(after, s);
    return f;
  }
  function wholeOf(was, platforms) {
    var w = Object.assign({}, was, { orders: 0 }), t = {};
    Object.keys(platforms).forEach(function (p) { w.orders += platforms[p].orders; MONEY.forEach(function (k) { add(t, k, cents(platforms[p][k])); }); });
    MONEY.forEach(function (k) { w[k] = sgd(t[k] || 0); });
    return profits(w);
  }
  function cutRows(rows, off, kept, key) {
    return rows.filter(function (r) { return kept[r.platform + "|" + r[key]]; }).map(function (r) {
      var k = r.platform + "|" + r[key], a = off[k], n = Object.assign({}, r);
      if (r.orders !== undefined) n.orders = Object.keys(kept[k]).length;
      if (!a) return n;
      n.units = units(r.units - a.units);
      ["gross", "discount", "cost", "fees", "late_fees"].forEach(function (f) { if (r[f] !== undefined) n[f] = sgd(cents(r[f]) - a[f]); });
      if (r.giveaway_lines !== undefined) n.giveaway_lines = r.giveaway_lines - a.giveaway_lines;
      var net = cents(r.net_sale) - a.gross - a.discount, profit = net - cents(n.cost), after = profit + cents(n.fees);
      n.net_sale = sgd(net); n.net_profit = sgd(profit); n.net_margin = ratio(profit, net);
      n.profit_after_fees = sgd(after); n.margin_after_fees = ratio(after, net);
      return n;
    }).sort(function (a, b) { return cents(b.net_sale) - cents(a.net_sale) || (a.platform < b.platform ? -1 : a.platform > b.platform ? 1 : a[key] < b[key] ? -1 : a[key] > b[key] ? 1 : 0); });
  }
  // Fee and voucher lines by name (HM.parseMarginFeed checks that they still add up to each platform's figure).
  function cutNames(rows, off, kept) {
    return (rows || []).map(function (r) {
      var by = {}, total = 0;
      Object.keys(r.by_platform).forEach(function (p) {
        var k = p + "|" + r.name, c = cents(r.by_platform[p]) - (off[k] || 0);
        if (c || kept[k]) { by[p] = sgd(c); total += c; }
      });
      return { name: r.name, by_platform: by, total: sgd(total) };
    }).filter(function (r) { return Object.keys(r.by_platform).length; })
      .sort(function (a, b) { return cents(a.total) - cents(b.total) || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0); });
  }
  // Cost is rounded per order line in the feed and per item and day in the item days file, so after the cut the two can
  // differ by part of a cent a line. The item days file is right to the cent; more than that is a real mismatch.
  function settleCost(m, target, lines) {
    var ps = Object.keys(m.platforms), diff = target - ps.reduce(function (n, p) { return n + cents(m.platforms[p].cost); }, 0);
    if (!diff) return;
    if (Math.abs(diff) > lines) throw fail("feed_mismatch", m.month + " marketplace cost on finished days differs by " + diff + " cents");
    var big = ps.sort(function (a, b) { return cents(m.platforms[b].cost) - cents(m.platforms[a].cost); })[0];
    m.platforms[big].cost = sgd(cents(m.platforms[big].cost) + diff);
    profits(m.platforms[big]);
    m.whole = wholeOf(m.whole, m.platforms);
  }
  /* The store months: the running month's sales and units, less the lines left out. The number of sales documents, the
   * average basket and the top items cannot be cut by day, so that month goes without them, as does a store view that is
   * not a channel of the item days file. The weeks are whole weeks already. */
  function cutStores(stores, days, D, gone, start, ym, looseDiscounts, ends) {
    var off = {};
    gone.forEach(function (r) {
      if (HM.dayIso(start + r[D.day]).slice(0, 7) !== ym) return;
      var c = str(days.channels[r[D.channel]].name), o = off[c] = off[c] || { sales: 0, units: 0 };
      o.sales += r[D.net_sale]; o.units += r[D.units];
    });
    if (looseDiscounts) (off[MARKETPLACE] = off[MARKETPLACE] || { sales: 0, units: 0 }).sales += looseDiscounts;
    var channels = days.channels.map(function (c) { return str(c.name); });
    return Object.assign({}, stores, { months: (stores.months || []).filter(function (m) { return m.month <= ym; }).map(function (m) {
      if (m.month !== ym || ends) return m;
      var views = {};
      Object.keys(m.views).forEach(function (v) {
        var o = off[v] || { sales: 0, units: 0 };
        if (channels.indexOf(v) >= 0) views[v] = { sales: sgd(cents(m.views[v].sales) - o.sales), units: units(m.views[v].units - o.units) };
      });
      return { month: m.month, views: views };
    }) });
  }

  return { lastDay: lastDay, cut: cut };
});
