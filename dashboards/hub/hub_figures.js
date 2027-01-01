/* XB Performance Hub: the one set of figures behind every money page (#520 slice 3).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_shopify.js, hub_brands.js and top_sellers.js.
 * tests/test_hub_figures.py runs it with Node on made-up data. Pure: no network, no DOM, no clock.
 *
 * Home, Summary, the Marketplace report, Ask Claude, Top sellers and Items and brands all read what of() returns, so the
 * same month has the same sale, cost, fees and margin on each of them. Shopee and Lazada come from SiteGiant's figures
 * (XBHubMarketplace.shared) for the months those hold, on the day of the order. A month they do not hold, and an order
 * SiteGiant does not have yet, keeps AutoCount's figures, and basis() says so in one line. Without the weekly file, or
 * when it does not add up, every page falls back to AutoCount's figures together.
 *
 * Shopify is put right first, here and nowhere else: the nightly list of what differs from Shopify's own sales goes into the
 * item file before any figure is made from it (hub_shopify.js). Without a list that can be used, Shopify is AutoCount's.
 *
 * The store tables of the sales feed are AutoCount's too. The Stores page shows them with Shopify put right and with the Marketplace
 * column made from the same orders as every other page, so its months are Home's; each figure of that column that is AutoCount's says so.
 *
 * The files come in cut to finished days (hub_finished.js), so SiteGiant's orders and the running month end on one day.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports;
  var api = node ? factory(require("./hub_metrics.js"), require("./hub_marketplace.js"), require("./hub_brands.js"), require("../sales_margin_desk/top_sellers.js"), require("./hub_shopify.js"), require("./hub_fees.js"))
    : factory(root.XBHubMetrics, root.XBHubMarketplace, root.XBHubBrands, root.XBTopSellers, root.XBHubShopify, root.XBHubFees);
  if (node) module.exports = api;
  else root.XBHubFigures = api;
})(typeof self !== "undefined" ? self : this, function (HM, HN, HB, TS, HS, FE) {
  "use strict";
  var BOOKS = HN.BOOKS, MARKET = "marketplace";
  var KINDS = ["commission", "payment", "programme", "shipping", "affiliate", "other"], NEW_FEES = FE.KINDS.fresh.id;     // the lines are added up by their id
  var NEW_OFF = "New orders", OFF = "Vouchers and discounts";

  function cents(v) { return Math.round((v || 0) * 100); }
  function sgd(c) { return c / 100 + 0; }
  function ratio(a, b) { return b > 0 ? a / b : null; }
  function put(lines, name, platform, c) { var l = lines[name] = lines[name] || {}; l[platform] = (l[platform] || 0) + c; }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }

  // What one platform sold in a month, from its cents.
  function figures(t) {
    var before = t.sales - t.cost, after = before + t.fees;
    return { orders: t.orders, sales: sgd(t.sales), discounts: sgd(t.discounts), cost: sgd(t.cost), profit_before_fees: sgd(before), margin_before_fees: ratio(before, t.sales),
      fees: sgd(t.fees), fees_pct_of_sales: ratio(-t.fees, t.sales), profit_after_fees: sgd(after), margin_after_fees: ratio(after, t.sales) };
  }
  // The largest cost first, as in the sales feed; a line of nothing is left out.
  function linesOf(lines, platforms) {
    return Object.keys(lines).map(function (name) {
      var r = { name: name, by_platform: {}, total: 0 }, all = 0;
      platforms.forEach(function (p) { var c = lines[name][p] || 0; r.by_platform[p] = sgd(c); all += c; });
      r.total = sgd(all);
      return r;
    }).filter(function (r) { return platforms.some(function (p) { return r.by_platform[p]; }); }).sort(function (a, b) { return a.total - b.total || (a.name < b.name ? -1 : 1); });
  }

  /* The margin feed in its own shape, with every month's sale, cost, fees, brands and items added up from the shared rows.
   * What only AutoCount knows stays: its data checks, held orders, costs that moved, stores and workbooks. Each month has
   * `sitegiant`: the platforms with figures per order from SiteGiant or from their own files, and `own_files`: the names of those files. */
  function months(sh, model, rows, cat, raw) {
    var ps = raw.platforms, by = {}, old = {};
    raw.months.forEach(function (m) { old[m.month] = m; });
    function at(ym, p) {
      if (ps.indexOf(p) < 0) throw new Error("an order of a platform the sales feed does not name");
      var m = by[ym] = by[ym] || { fees: {}, off: {}, of: {} };
      return m.of[p] = m.of[p] || { orders: 0, sales: 0, discounts: 0, cost: 0, fees: 0, site: 0, fresh: 0 };
    }
    sh.orders.forEach(function (o) {
      var t = at(o.day.slice(0, 7), o.platform);
      if (o.lines.some(function (l) { return l.units > 0; })) t.orders++;   // only a return in it: no second order
      if (o.source === BOOKS) t.fresh++; else t.site++;
    });
    rows.list.forEach(function (r) {
      if (r.channel !== MARKET) return;
      var ym = HM.dayIso(r.day).slice(0, 7), t = at(ym, r.part), site = sh.orders[r.order].source !== BOOKS;
      t.sales += r.net; t.cost += r.cost; t.fees += r.fees;
      if (!site) return;
      t.discounts += r.discounts; put(by[ym].off, OFF, r.part, r.discounts);
      KINDS.forEach(function (k) { put(by[ym].fees, FE.KINDS[k].id, r.part, r[k]); });
    });
    rows.off.forEach(function (u) { if (ps.indexOf(u.part) >= 0) { var t = at(u.month, u.part); t.sales += u.cents; t.fees += u.fees; } });
    // AutoCount's own names for the fees and vouchers of the orders only it has. In a month of SiteGiant's they are one line.
    sh.orders.forEach(function (o) {
      if (o.source !== BOOKS) return;
      var ym = o.day.slice(0, 7), t = at(ym, o.platform), m = by[ym];
      o.feed.forEach(function (f) {
        f.documents.forEach(function (d) {
          if (d.date > sh.days.data_to) return;
          d.fees.forEach(function (x) { put(m.fees, t.site ? NEW_FEES : String(x[0]), o.platform, cents(x[1])); });
          d.discounts.forEach(function (x) { t.discounts += cents(x[1]); put(m.off, t.site ? NEW_OFF : String(x[0]), o.platform, cents(x[1])); });
        });
      });
    });
    var all = Object.keys(old).concat(Object.keys(by)).filter(function (ym, i, a) { return a.indexOf(ym) === i; }).sort();
    return Object.assign({}, raw, { months: all.map(function (ym) {
      var had = old[ym], whole = { orders: 0, sales: 0, discounts: 0, cost: 0, fees: 0 }, out = { platforms: {}, status: {}, items: [], brands: [] };
      ps.forEach(function (p) {
        var t = at(ym, p);
        Object.keys(whole).forEach(function (k) { whole[k] += t[k]; });
        out.platforms[p] = figures(t);
        out.status[p] = t.site || !had ? status(sh, ym, p, t) : had.status[p];
        // The rows of Items and brands. What has no cost has no profit there, so there is nothing to rank it by.
        var v = HB.view({ model: model, rows: rows, shared: sh, catalogue: cat, raw: raw, month: ym, channel: p });
        var line = function (x, more) { return Object.assign(more, { brand: x.brand, platform: p, units: x.units, net_sale: sgd(x.net), profit_after_fees: sgd(x.profitAfterFees) }); };
        v.items.forEach(function (x) { if (!x.without) out.items.push(line(x, { item_code: x.code, description: x.description })); });
        v.parts[0].brands.forEach(function (x) { if (!x.without) out.brands.push(line(x, {})); });
      });
      return Object.assign({ month: ym, label: HM.monthLabel(ym), issues: {}, held_orders: {}, orders: [], workbooks: null, changed_since_final: null }, had, out, {
        whole: figures(whole), fee_items: linesOf(by[ym].fees, ps).map(function (r) { return Object.assign({ id: r.name }, r, { name: FE.line(r.name).name }); }), discount_items: linesOf(by[ym].off, ps), sitegiant: ps.filter(function (p) { return at(ym, p).site > 0; }),
        own_files: ps.map(function (p) { return sh.months.filter(function (m) { return m.month === ym && m.platform === p; }).map(function (m) { return m.source; })[0]; }).filter(Boolean) });
    }) });
  }
  // The margin feed counts an order in every month it has a document in, so one that only has a credit note there counts twice.
  // Without SiteGiant's figures the pages read the feed's own counts: here they become the orders with goods sold in the month.
  function countSold(raw) {
    var off = 0, out = Object.assign({}, raw, { months: raw.months.map(function (m) {
      var less = {}, all = 0;
      m.orders.forEach(function (o) {
        var lines = o.documents.reduce(function (n, d) { return n.concat(d.products); }, []);
        if (lines.length && !lines.some(function (p) { return p[2] > 0; })) { less[o.platform] = (less[o.platform] || 0) + 1; all++; }
      });
      if (!all) return m;
      off += all;
      var ps = Object.assign({}, m.platforms);
      Object.keys(less).forEach(function (p) { ps[p] = Object.assign({}, ps[p], { orders: ps[p].orders - less[p] }); });
      return Object.assign({}, m, { platforms: ps, whole: Object.assign({}, m.whole, { orders: m.whole.orders - all }) });
    }) });
    return off ? out : raw;
  }
  // Final here is Confirmed in the weekly file (hub_marketplace.js), with no order left that only AutoCount has.
  function status(sh, ym, p, t) {
    var net = sh.months.filter(function (m) { return m.month === ym && m.platform === p; })[0], why = [];
    // Every order of the month, as in the weekly file; the pages count the orders with goods.
    if (net && net.open) why.push(net.open + " of " + plural(net.orders, "order", "orders") + " can still change, cancelled ones included");
    if (t.site && t.fresh) why.push(plural(t.fresh, "new order still uses", "new orders still use") + " AutoCount's fees");
    if (!t.site) why.push("no sales yet");
    if (!why.length && !net.confirmed) why.push(net.waitsFor ? "it waits for " + net.waitsFor : "the month is not over yet");
    return { state: why.length ? "provisional" : "final", final_since: "", reason: why[0] || "no order of it can change any more", reasons: why, restated: [] };
  }

  /* market(shared, from, to, had) -> what stands in the Marketplace column of the store tables for these days (day numbers), or only whose figure it
   * is when SiteGiant's part is not used. Sales, units and orders count on the day of the order, as on every page; the number of sales is the
   * orders with goods sold. had = the column as it was: the running month has neither the number of sales nor the average basket. */
  var OWN = "AutoCount's figure";
  function market(sh, from, to, had) {
    if (!sh.on) return { own: OWN };
    var c = 0, units = 0, sold = 0, all = 0, own = 0;
    sh.orders.forEach(function (o) {
      var day = HM.dayNum(o.day);
      if (day < from || day > to || !o.lines.length && !o.loose) return;
      all++;
      if (o.source === BOOKS) own++;
      if (o.lines.some(function (l) { return l.units > 0; })) sold++;
      c += o.loose || 0;
      o.lines.forEach(function (l) { c += l.net; units += l.units - l.back; });
    });
    var out = { sales: sgd(c), units: Math.round(units * 10000) / 10000, own: !own ? "" : own === all ? OWN : own + " of " + all + " orders from AutoCount" };
    return "documents" in had ? Object.assign(out, { documents: sold, average_basket: sold ? sgd(Math.round(c / sold)) : null }) : out;
  }
  /* storeCompare(figures, month) -> HM.storeCompare for the Stores page, where the Marketplace row also has own and thenOwn. */
  function storeCompare(f, ym) {
    var c = f.stores && f.stores.views ? HM.storeCompare(f.model, f.stores.views, ym) : null;
    if (!c) return null;
    var p = HM.monthPeriod(f.model, ym), cp = HM.comparePeriod(f.model, p), own = function (x) { return market(f.sg, x.from, x.to, {}).own; };
    return Object.assign({}, c, { rows: c.rows.map(function (r) { return r.name === MARKET ? Object.assign({}, r, { own: own(p), thenOwn: own(cp) }) : r; }) });
  }
  // Whose figure a cell has, under the figure; a column of its own in Excel. "" when there is nothing to say.
  function ownHtml(v, label, esc) { return v && v.own ? '<div class="small muted"><span data-xsub="' + esc(label) + ', whose figure">' + esc(v.own) + "</span></div>" : ""; }
  /* storesWords(figures) -> { note, faults, rest, how, workbook }: the words of the Stores page. note = what the Marketplace and Shopify columns are, faults = its
   * sentences on what is missing, for plain sight, rest = the others;
   * how = what the number of sales counts; workbook = what the weekly workbook, made in AutoCount's figures, does not have. */
  function storesWords(f) {
    var has = function (name) { return !!f.stores && (f.stores.views || []).some(function (x) { return x.name === name; }); }, two = has(MARKET), shop = has(HS.CHANNEL), note = [], faults = [], rest = [], say = function (list, t) { note.push(t); list.push(t); };
    if (two && f.sg.on) say(rest, "Marketplace is Shopee and Lazada after returns, by the day of the order, the same as on Home. Its number of sales counts orders. A figure with orders that only AutoCount has says so.");
    if (two && !f.sg.on) {
      var b = basis(f, { spans: [{ from: f.model.dataFrom, to: f.model.dataTo }], channels: ["esales"] });
      b.faults.forEach(function (t) { say(faults, t); });
      say(rest, [b.rest.slice(b.lead.length).trim(), "Marketplace is AutoCount's figure here, by the day of its documents: a return that was never booked there is still in it."].filter(Boolean).join(" "));
    }
    if (shop) say(f.shopify.on ? rest : faults, HS.storesNote(f.shopify));
    return { note: note.join(" "), faults: faults, rest: rest.join(" "),
      how: "The number of sales counts receipts and invoices" + (two && f.sg.on ? "; for Marketplace it counts the orders with goods sold, and the average basket is after returns" : "") + ".",
      workbook: two || shop ? "The workbook has AutoCount's own figures" + (two ? ": a return that was never booked there is still in its Marketplace part" : "") + "." : "" };
  }

  /* of({ days, raw, model, feed, read, index, shopify, docs }) -> the figures every page reads.
   * days, raw = the nightly item file and the margin feed on finished days; model, feed = the same two as HM.parseItemDays and
   * HM.parseMarginFeed read them; read = XBHubMarketplace.items() of the weekly file; index = the stock item list, or null;
   * shopify = { raw, why, today } and docs = the orders behind the rows, both as XBHubShopify.read() takes them.
   * -> { sg: the answer of XBHubMarketplace.shared(), model, raw, feed: the three with Shopee and Lazada from SiteGiant (the ones
   *      that came in when that cannot be used), ts, rows, cat: the rows of Top sellers and of Items and brands,
   *      keep: may a version of the report be kept from these figures,
   *      shopify: the list as XBHubShopify.read() gives it,
   *      stores: the store tables for the Stores page, with these figures in Shopify's and the Marketplace's column. In the latter
   *      own = whose figure it is where it is not all SiteGiant's, else "" }
   * The parts are proved equal to each other to the cent, or SiteGiant's part is refused as a whole. */
  function of(input) {
    var list = HS.read(input.shopify, input.days, input.docs), days = input.days, books = input.model, tables = input.raw.stores;
    try {
      days = HS.apply(input.days, list, input.index);
      if (days !== input.days) books = HM.parseItemDays(days);
      tables = HS.stores(input.raw.stores, days, list);
    } catch (e) { days = input.days; books = input.model; tables = input.raw.stores; list = Object.assign({}, list, { on: false, why: "refused", detail: String((e && (e.message || e.code)) || "rows"), orders: [], left: [] }); }
    function use(sh) {
      var model = sh.on ? HM.parseItemDays(sh.days) : books, ts = TS.parseItemDays(sh.days), rows = HB.rows(sh.days, model), cat = HB.catalogue(ts.items, sh.on ? input.index : null, TS.products(input.index));
      var raw = sh.on ? months(sh, model, rows, cat, input.raw) : input.feed ? countSold(input.raw) : input.raw, feed = raw === input.raw ? input.feed : HM.parseMarginFeed(raw);
      if (sh.on) HM.reconcile(model, feed);
      rows.shopify = list;
      return { sg: sh, model: model, raw: raw, feed: feed, ts: ts, rows: rows, cat: cat, keep: sh.on || sh.why === "absent", shopify: list, stores: HM.storeColumn(tables, sh.days, MARKET, function (from, to, had) { return market(sh, from, to, had); }) };
    }
    try { return use(HN.shared(days, input.raw, input.read)); }
    catch (e) { return use(HN.shared(days, input.raw, { block: null, why: "refused", detail: String((e && (e.message || e.code)) || "rows") })); }
  }

  /* basis(figures, { spans: [{ from, to }], channels }) -> { line, lead, faults, rest, more }: what these figures are, in words. spans = the days
   * shown first, then the days they are compared with (day numbers); channels = channel group keys, [] for all.
   * line: the one line for the page: what the margin leaves out, which figures are AutoCount's, and how far Shopify is checked;
   * lead: its first sentence, in bold; "" without Shopee and Lazada.
   * faults: its sentences on what is missing and what stands in for it; rest: line without them.
   * more: [the rest], for "How this is worked out". */
  function basis(f, sel) { return HB.basis(factsOf(f, sel.spans.slice(0, 1), sel.channels), factsOf(f, sel.spans, sel.channels)); }
  function factsOf(f, spans, channels) {
    var picked = HM.selection(channels || [], HM.groupOptions(f.model)).values;
    return HB.facts(f.rows, f.sg, { from: Math.min.apply(null, spans.map(function (s) { return s.from; })), to: Math.max.apply(null, spans.map(function (s) { return s.to; })),
      keep: function (r) { return picked.indexOf(r.channel === MARKET ? "esales" : r.part) >= 0 && (r.day === undefined || spans.some(function (s) { return r.day >= s.from && r.day <= s.to; })); } });
  }

  /* units(figures) -> { whose, standIn, faults: the sentences of standIn on what is missing, rest: its others } for the Buying pages, over every day the files hold: whose units they are, and what stands in for a file
   * that is missing, cannot be used or is too old ("" when nothing does). An order that SiteGiant cannot have yet is no missing file. */
  function units(f) {
    var g = factsOf(f, [{ from: f.model.dataFrom, to: f.model.dataTo }], []), shop = g.shop || { line: "" }, on = !!f.shopify && f.shopify.on, whose = [], standIn = [], rest = [];
    if (g.market && g.shared) {
      whose = ["Shopee and Lazada units are SiteGiant's: what came back is taken off, on the day of the order."].concat(HB.reading(g), HB.ownFiles(g), HB.autocounts(Object.assign({}, g, { monthOrders: 0 }), HB.UNITS));
      standIn = HB.standsIn(g, HB.UNITS);
      if ((f.model.dataTo + 1 - HM.dayNum(g.readOn)) * 1440 > HM.DEFAULTS.late.weekly) standIn.unshift("SiteGiant's figures are too old: they were last read on " + +g.readOn.slice(8) + " " + HM.monthLabel(g.readOn.slice(0, 7)) + ". Newer Shopee and Lazada orders use AutoCount's units until the next weekly file.");
    } else if (g.market) { standIn = HB.standsIn(g, HB.UNITS); rest = ["A return that was never booked in AutoCount still counts as sold there."]; }
    if (shop.line) (on ? whose : standIn).push(shop.line);
    var own = [g.market && !g.shared ? "Shopee, Lazada" : "", shop.line && !on ? "Shopify" : "", "the shops", "wholesale", "key accounts"].filter(Boolean);
    whose.push("Units of " + own.slice(0, -1).join(", ") + " and " + own[own.length - 1] + " are AutoCount's.");
    return { whose: whose.join(" "), standIn: standIn.concat(rest).join(" "), faults: standIn, rest: rest.join(" ") };
  }

  // The line on a page: what is missing in lines of their own that stay open (HB.kept), then what the margin leaves out in bold, as under the totals of Items and brands.
  function lineHtml(b, esc) { return HB.kept(b.faults, esc) + (b.rest ? '<p class="facts" data-basis>' + (b.lead ? "<strong>" + esc(b.lead) + "</strong>" : "") + esc(b.rest.slice(b.lead.length)) + "</p>" : ""); }

  /* weeklyFile(figures) -> the weekly file as HM.homeAlerts takes the data files, so Home names it when it is late. It is read on
   * Mondays: late from the ninth day after that, the same day as in the daily health check (more than eight whole days).
   * A file that is not there, or cannot be used, is not on schedule either (#292 row 133). One without SiteGiant's part is no
   * file to wait for, and the pages say that in their own line. */
  function weeklyFile(f) {
    var day = f.sg.readOn, key = "weekly", name = "SiteGiant's weekly figures";
    if (!f.sg.on) return f.sg.why === "absent" ? [] : [{ key: key, name: name, asOf: null, staleAfterMinutes: HM.DEFAULTS.late.weekly }];
    return [{ key: key, name: name, when: "read on " + +day.slice(8) + " " + HM.monthLabel(day.slice(0, 7)), asOf: day + "T00:00:00+08:00", staleAfterMinutes: HM.DEFAULTS.late.weekly }];
  }

  return { of: of, storeCompare: storeCompare, storesWords: storesWords, ownHtml: ownHtml, basis: basis, units: units, lineHtml: lineHtml, kept: HB.kept, weeklyFile: weeklyFile };
});
