/* XB Performance Hub: Items and brands, for every sales channel (#292 rows 85 and 86).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js, hub_shopify.js and hub_fees.js. tests/test_hub_brands.py runs
 * it with Node on made-up data. Pure: no network, no DOM, no clock.
 *
 * With SiteGiant's figures (XBHubMarketplace.shared), every channel comes from the one set of rows that Top sellers
 * reads too (#520 rows 1 and 96): the same item, period and channel gives the same figure in both views and in the
 * order cards behind it, because all of them only add those rows. The item panel and the order card here serve both.
 *
 * Without them (no such key in the weekly file yet, or refused) there are two sources, never mixed for one figure:
 * Shopee and Lazada come from the margin feed, every other channel from the per-item sales file. HM.reconcile has
 * already proved that the marketplace is the same in both. This way can go once every file has the key.
 *
 * The orders of the other channels come from a file of their own (XBHubOrders.read), which join() puts behind the rows once it
 * is in. It adds up to those rows to the cent, so no total waits for it or changes with it; without it only those orders are missing.
 *
 * What the nightly check against Shopify adds (hub_shopify.js) stands in rows of its own, as "Shopify difference": AutoCount's
 * price, discounts and returns stay as its documents have them, and with the difference they lead to the net sale.
 *
 * A running month is compared with the same days of the month before (HM.comparePeriod, the rule of the Home tiles).
 * The feed has no day in its brand list, so Shopee and Lazada take those days from its dated orders.
 *
 * All money here is in whole cents without GST; fees, discounts and returns are minus amounts. "Fees" are Shopee and
 * Lazada fees; other channels have null, not 0: their fees are not in AutoCount.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = node ? factory(require("./hub_metrics.js"), require("./hub_shopify.js"), require("./hub_fees.js")) : factory(root.XBHubMetrics, root.XBHubShopify, root.XBHubFees);
  if (node) module.exports = api;
  else root.XBHubBrands = api;
})(typeof self !== "undefined" ? self : this, function (HM, HS, FE) {
  "use strict";
  var ALL = "all", BOTH = "marketplace", ESALES = "esales";
  var NO_BRAND = "Brand missing in AutoCount", PLACEHOLDERS = ["DEFAULT ITEM", "NOT IN AUTOCOUNT YET"];     // AutoCount's own, and the weekly file's for a sale without an invoice yet

  function fail(code, detail) { var e = new Error(code + (detail ? ": " + detail : "")); e.code = code; return e; }
  function cents(v) { return typeof v === "number" && isFinite(v) ? Math.round(v * 100) : 0; }
  function keyOf(code) { return String(code || "").trim().toUpperCase(); }
  function ratio(a, b) { return b > 0 ? a / b : null; }
  // One rule for every channel: the item's AutoCount Brand in capitals, as the sales builder writes it.
  function brandOf(b) { b = String(b || "").trim(); return !b ? NO_BRAND : b === NO_BRAND || b === HM.UNMATCHED_ITEM ? b : b.toUpperCase(); }

  /* channels(model, platforms) -> the options of the Channel filter: all, both marketplaces, each on its own, then
   * every other channel group of the sales file. */
  function channels(model, platforms) {
    return [{ value: ALL, label: "All channels" }, { value: BOTH, label: platforms.join(" and ") }]
      .concat(platforms.map(function (p) { return { value: p, label: p }; }))
      .concat(model.groups.filter(function (g) { return g.key !== ESALES; }).map(function (g) { return { value: g.key, label: g.label }; }));
  }
  function partsOf(model, platforms, pick) {
    var all = platforms.map(function (p) { return { key: p, label: p, marketplace: true }; })
      .concat(model.groups.filter(function (g) { return g.key !== ESALES; }).map(function (g) { return { key: g.key, label: g.label, marketplace: false }; }));
    if (pick === ALL) return all;
    var got = all.filter(function (x) { return pick === BOTH ? x.marketplace : x.key === pick; });
    if (!got.length) throw fail("channel_unknown", String(pick));
    return got;
  }
  // "1 to 21 Oct 2026", or "Oct 2026" for a whole month.
  function range(cp) {
    if (!cp.sameDays) return HM.monthLabel(cp.month);
    var a = +HM.dayIso(cp.from).slice(8), b = +HM.dayIso(cp.to).slice(8);
    return (a === b ? a : a + " to " + b) + " " + HM.monthLabel(cp.month);
  }

  // ---- One record for an item, a brand, a channel, an order or a total. null = this channel has no such figure.
  var FEES = ["commission", "payment", "programme", "shipping", "affiliate", "other"];
  var DIFFERENCE = "shopify_difference", MAYBE = ["price", "returns", "discounts", DIFFERENCE].concat(FEES, ["fresh", "fees"]), COUNTS = ["units", "net", "cost", "noCost", "back", "notBack"];
  // A fee as a column: [key, its name]. fresh = all fees of an order that SiteGiant has no payout of: AutoCount has them in one figure.
  function feeColumn(k) { return [k, FE.KINDS[k].name]; }
  var FEE_COLUMNS = FEES.concat(["fresh"]).map(feeColumn);
  function rec(more) {
    var t = { gift: false };
    COUNTS.forEach(function (k) { t[k] = 0; });
    MAYBE.forEach(function (k) { t[k] = null; });
    return Object.assign(t, more);
  }
  function add(t, r) {
    COUNTS.forEach(function (k) { t[k] += r[k] || 0; });
    MAYBE.forEach(function (k) { if (r[k] !== null && r[k] !== undefined) t[k] = (t[k] || 0) + r[k]; });
    t.gift = t.gift || !!r.gift;
    return t;
  }
  function sumBy(list, key, start) {
    var by = {};
    list.forEach(function (r) { var k = key(r); add(by[k] = by[k] || start(r), r); });
    return Object.keys(by).map(function (k) { return by[k]; });
  }
  /* finish(sums, one): the two margins. A sale without a cost in AutoCount (noCost holds its net sale) has no margin and no
   * profit. one = the shared rows are in use: a channel without fees then has the same margin before and after them, as in
   * Top sellers; without them it has none after fees. */
  function finish(t, one) {
    t.without = t.noCost > 0 && t.noCost >= t.net;
    if (t.without) t.cost = null;
    t.margin = t.without ? null : ratio(t.net - t.cost, t.net);
    t.profitAfterFees = t.without || (t.fees === null && !one) ? null : t.net - t.cost + (t.fees || 0);
    t.marginAfterFees = t.profitAfterFees === null ? null : ratio(t.profitAfterFees, t.net);
    return t;
  }

  /* rows(days, model): days = the per-item sales file as read or as shared() gives it, model = HM.parseItemDays(days)
   * -> { shared, shopify: the list whose lines are in it (hub_figures.js), list: [record + { day, channel, part, key, code, name, order, and
   *      from: the place of its order in that list, on a row of it }], off: [{ month, part, cents, fees }: vouchers and fees on no item] }. */
  var TILLS = { mg_pos: 1, jbm_pos: 1 };
  function rows(days, model) {
    var F = {}, U = {};
    days.row_fields.forEach(function (f, i) { F[f] = i; });
    days.unallocated_fields.forEach(function (f, i) { U[f] = i; });
    var NAME = days.item_fields.indexOf("description"), one = F.platform !== undefined;
    return { shared: one, docs: { on: false, why: "loading" }, list: model.rows.map(function (m, i) {
      var r = days.rows[i], of = function (k) { return F[k] === undefined || r[F[k]] === null || r[F[k]] === undefined ? null : r[F[k]]; }, market = m.group === ESALES;
      var t = rec({ day: m.day, channel: m.channel, part: market ? of("platform") || BOTH : m.group, key: keyOf(m.item), code: m.item, name: days.items[r[F.item]][NAME] || "", order: of("order"), units: m.units, net: m.sales, cost: m.cost, fees: market ? m.fees : null });
      if (of(HS.ORDER_FIELD)) { t.from = of(HS.ORDER_FIELD) - 1; t[DIFFERENCE] = m.sales; t.noCost = of(HS.NO_COST_FIELD) ? m.sales : 0; return t; }
      if (market && one) {
        ["price", "returns", "discounts"].concat(FEES, ["back"]).forEach(function (k) { t[k] = of(k); });
        if (t.commission === null) { t.fresh = t.other; t.other = null; }     // the shared rows keep AutoCount's one figure under "other"
        t.notBack = of("not_back"); t.noCost = of("no_cost") ? m.sales : 0;
      } else {
        // The file keeps a return inside gross and discount; here it stands on its own. The tills have no discount lines.
        // A day with only a return has no sale of its own, so no price and no discount either.
        var only = of("returned_units") > 0 && m.units === -of("returned_units"), off = only ? 0 : of("discount") || 0;
        t.returns = only ? m.sales : -(of("returned_sales") || 0) || 0; t.discounts = TILLS[m.channel] && !off ? null : off;
        t.price = m.sales - t.returns - (t.discounts || 0);
      }
      return t;
    }), off: model.unallocated.map(function (u, i) { return { month: u.month, part: u.group === ESALES ? (one && days.unallocated[i][U.platform]) || BOTH : u.group, cents: u.discounts, fees: u.fees }; }) };
  }
  /* join(rows, docs): puts the orders of the other channels behind their rows. docs = XBHubOrders.read(), or { on: false, why: "loading",
   * "missing" or "failed", ref }. An order of theirs is known by "d" and its place in docs.orders, one of Shopee or Lazada by its
   * place in shared.orders. The item file has one discount for a day's sales and returns together; the documents tell them
   * apart, so the rows take price, discount and returns from there. Nothing else in the rows changes. The rows of the check against
   * Shopify go to their order here; an order that AutoCount never had is added. */
  function join(r, docs) {
    r.docs = docs; r.byOrder = null;
    if (!docs.on) return r;
    var at = r.shopify && r.shopify.on ? withShopify(r, docs) : [];
    docs = r.docs;
    var cells = {}, cell = function (x) { return x.day + "|" + x.part + "|" + x.code; };
    docs.list = docs.lines.map(function (l) {
      var gone = l.units < 0, off = gone ? 0 : l.discount;
      var t = rec({ day: l.day, channel: l.channel, part: l.part, key: keyOf(l.code), code: l.code, name: l.name, order: "d" + l.order, units: l.units, back: gone ? -l.units : 0, net: l.net, cost: l.cost,
        price: gone ? 0 : l.gross, returns: gone ? l.net : 0, discounts: TILLS[l.channel] && !off ? null : off, doc: l.doc });
      add(cells[cell(t)] = cells[cell(t)] || rec(), t);
      return t;
    }).concat(r.list.filter(isDifference).map(function (x) { return Object.assign({}, x, { order: "d" + at[x.from], doc: "" }); }));
    r.list.forEach(function (x) { var c = x.channel === BOTH || isDifference(x) ? null : cells[cell(x)]; if (c) { x.price = c.price; x.returns = c.returns; x.discounts = c.discounts; } });
    return r;
  }
  function isDifference(x) { return x.from !== undefined; }
  // The documents with the check's reason on each of its orders, on a copy -> the place of each order of the list in it. An order that
  // AutoCount never had is added only with a row in these figures: one of a day after them has nothing to show yet.
  function withShopify(r, docs) {
    var orders = docs.orders.slice(), by = {}, rowed = {};
    r.list.forEach(function (x) { if (isDifference(x)) rowed[x.from] = 1; });
    orders.forEach(function (o, i) { if (o.part === HS.CHANNEL) by[o.number] = i; });
    r.docs = Object.assign({}, docs, { orders: orders });
    return r.shopify.orders.map(function (o, n) {
      var number = o.number || o.document, i = by[number];
      if (i === undefined && !rowed[n]) return null;
      if (i === undefined) { i = by[number] = orders.length; orders.push({ number: number, title: "Order " + number, part: HS.CHANNEL, label: "Shopify", docs: [], day: o.lines.length ? o.lines[0].day : r.shopify.to }); }
      orders[i] = Object.assign({}, orders[i], { shopify: o });
      return i;
    });
  }
  function firstDay(o) { return o.docs.length ? o.docs[0].day : o.day; }
  // Every row that has its order, of all channels.
  function behind(r) { return r.list.filter(function (x) { return x.order !== null; }).concat(r.docs.on ? r.docs.list : []); }
  function other(r, id) { return typeof id === "string" && id.charAt(0) === "d" ? r.docs.orders[+id.slice(1)] : null; }
  // Why orders of the other channels are not here: one short line.
  function noDocs(docs) {
    return "Shopify, store and wholesale orders " + (docs.why === "loading" ? "are still loading." : docs.why === "missing" ? "are not here yet: their nightly file is not in the folder."
      : "could not be read. No sales figure is affected. Press Reload; if this stays, tell the owner" + (docs.ref ? ": " + docs.ref : "") + ".");
  }
  // Which orders of these rows are not in the list, a short line each. o = the days and channels as ordersOf() takes them, wanted(row) = one of the items.
  function gaps(r, o, wanted) {
    var bare = r.list.filter(function (x) { return x.order === null && x.day >= o.from && x.day <= o.to && wanted(x) && (o.keep(x) || (o.market && x.channel === BOTH)); });
    return (!r.docs.on && bare.some(function (x) { return x.channel !== BOTH; }) ? [noDocs(r.docs)] : []).concat(bare.some(function (x) { return x.channel === BOTH; }) ? ["Shopee and Lazada orders are in Order lookup only."] : []);
  }
  /* catalogue(items, index): the per-item file's items and, first, the stock item list (either as Top sellers reads it)
   * -> { CODE: { description, brand } }, so an item has one brand in both views. */
  function catalogue(items, index) {
    var out = {};
    items.forEach(function (it) {
      var k = keyOf(it.code), ix = index ? index.byCode[k] : null;
      out[k] = { description: it.description || (ix && ix.description) || "", brand: (ix && ix.brand) || it.brand };
    });
    return out;
  }

  function feedItems(m, p) {
    return (m && m.items || []).filter(function (r) { return r.platform === p; }).map(function (r) {
      return rec({ code: String(r.item_code), description: String(r.description || ""), brand: brandOf(r.brand), units: r.units, price: cents(r.gross), discounts: cents(r.discount), net: cents(r.net_sale), cost: cents(r.cost), fees: cents(r.fees), gift: r.giveaway_lines > 0 });
    });
  }
  function feedBrands(m, p) {
    return (m && m.brands || []).filter(function (r) { return r.platform === p; }).map(function (r) { return rec({ brand: brandOf(r.brand), units: r.units, net: cents(r.net_sale), cost: cents(r.cost), fees: cents(r.fees) }); });
  }
  // A placeholder is in no row, here and in Top sellers (EXCLUDE_CODES); under() says what was sold on it.
  function placeholder(r) { return PLACEHOLDERS.indexOf(r.key) >= 0; }
  function dayItems(input, part, from, to) {
    var list = input.rows.list.filter(function (r) { return r.part === part.key && r.day >= from && r.day <= to && !(input.rows.shared && placeholder(r)); });
    return sumBy(list, function (r) { return r.key; }, function (r) { var it = input.catalogue[r.key] || {}; return rec({ code: r.code, description: it.description || "", brand: brandOf(it.brand) }); });
  }
  function toBrands(items) { return sumBy(items, function (i) { return i.brand; }, function (i) { return rec({ brand: i.brand }); }); }
  // Net sale by brand of one platform between two days of a month, from the dated documents of the feed's orders.
  function feedDays(pm, p, cp) {
    var brand = {}, out = {}, lo = HM.dayIso(cp.from), hi = HM.dayIso(cp.to);
    (pm.items || []).forEach(function (i) { brand[keyOf(i.item_code)] = brandOf(i.brand); });
    (pm.orders || []).forEach(function (o) {
      if (o.platform !== p) return;
      (o.documents || []).forEach(function (d) {
        if (d.date < lo || d.date > hi) return;
        (d.products || []).forEach(function (x) {       // [code, description, qty, gross, cost, voucher share, ...]
          var b = brand[keyOf(x[0])];
          if (!b) throw fail("order_item_unknown", String(x[0]));
          out[b] = (out[b] || 0) + cents(x[3]) + cents(x[5]);
        });
      });
    });
    return out;
  }
  function before(input, part, pm, cp) {
    var out = {};
    if (!part.marketplace || input.rows.shared) toBrands(dayItems(input, part, cp.from, cp.to)).forEach(function (b) { out[b.brand] = b.net; });
    else if (!pm) return out;
    else if (cp.sameDays) return feedDays(pm, part.key, cp);
    else feedBrands(pm, part.key).forEach(function (b) { out[b.brand] = b.net; });
    return out;
  }
  function compared(t) { t.change = t.prev > 0 ? (t.net - t.prev) / t.prev : null; return t; }
  // Brand rows with their earlier figure; a brand that sold only then keeps a line, so the lines add up to the total.
  function brandRows(list, prev) {
    if (prev) Object.keys(prev).forEach(function (b) { if (!list.some(function (r) { return r.brand === b; })) list.push(rec({ brand: b })); });
    list.forEach(function (r) { if (prev) { r.prev = Object.prototype.hasOwnProperty.call(prev, r.brand) ? prev[r.brand] : null; compared(r); } });
    return list.sort(function (a, b) { return b.net - a.net || (b.prev || 0) - (a.prev || 0) || (a.brand < b.brand ? -1 : 1); });
  }
  function total(list, prev, one) {
    var t = finish(list.reduce(add, rec()), one);
    if (prev) { t.prev = Object.keys(prev).reduce(function (n, k) { return n + prev[k]; }, 0); compared(t); }
    return t;
  }

  /* view({ model, rows, shared, catalogue, raw, month, channel, compare }): model = HM.parseItemDays() of the same file as
   * rows(), shared = XBHubMarketplace.shared(), catalogue = catalogue(), raw = the margin feed as read, channel = a
   * channels() value.
   * -> { month, label, channel, channelLabel, partial, parts: [{ key, label, marketplace, brands, total, offItem }],
   *      together: { brands, total } or null (one channel only), items: [one for each item, with by: { part key: record }],
   *      facts, orders(item, open order, ui): its orders as HTML, file(table id, html()'s sel): fileParts() of that table, compare: { label, sameDays } or null }
   * offItem = vouchers on no item: in the month's net sales, in no brand. */
  function view(input) {
    var model = input.model, raw = input.raw, ym = input.month, one = input.rows.shared, p = HM.monthPeriod(model, ym), cp = input.compare ? HM.comparePeriod(model, p) : null;
    var month = function (k) { return raw.months.filter(function (m) { return m.month === k; })[0] || null; }, m = month(ym), pm = cp ? month(cp.month) : null;
    var parts = partsOf(model, raw.platforms, input.channel), by = {}, sumPrev = cp ? {} : null, together = null, keys = {};
    parts.forEach(function (part) {
      var feed = part.marketplace && !one, its = feed ? feedItems(m, part.key) : dayItems(input, part, p.from, p.to), prev = cp ? before(input, part, pm, cp) : null;
      keys[part.key] = 1;
      part.brands = brandRows(feed ? feedBrands(m, part.key) : toBrands(its), prev);
      part.total = total(part.brands, prev, one);
      part.offItem = feed ? (m ? cents(m.platforms[part.key].sales) : 0) - part.total.net : input.rows.off.reduce(function (n, u) { return n + (u.month === ym && u.part === part.key ? u.cents : 0); }, 0);
      if (prev) Object.keys(prev).forEach(function (b) { sumPrev[b] = (sumPrev[b] || 0) + prev[b]; });
      its.forEach(function (i) {
        var k = keyOf(i.code), t = by[k] = by[k] || rec({ code: i.code, description: i.description, brand: i.brand, by: {} });
        add(t, i);
        t.description = t.description || i.description;
        t.by[part.key] = finish(i, one);
      });
    });
    if (input.channel === ALL) {
      var brands = {};
      parts.forEach(function (part) {
        part.brands.forEach(function (b) { var t = brands[b.brand] = brands[b.brand] || rec({ brand: b.brand, by: {} }); add(t, b); t.by[part.key] = b.net; });
      });
      var list = brandRows(Object.keys(brands).map(function (k) { return brands[k]; }), sumPrev);
      together = { brands: list, total: total(list, sumPrev, one) };
      list.forEach(function (b) { finish(b, one); });
    }
    parts.forEach(function (part) { part.brands.forEach(function (b) { finish(b, one); }); });
    var inside = { from: p.from, to: p.to, market: parts.some(function (part) { return part.marketplace; }), keep: function (r) { return keys[r.part] === 1; } };
    var out = { month: ym, label: HM.monthLabel(ym), channel: input.channel, partial: p.partial ? +HM.dayIso(p.to).slice(8) + " " + HM.monthLabel(ym) : "", hasFeed: !!m, from: p.from, to: p.to,
      channelLabel: channels(model, raw.platforms).filter(function (c) { return c.value === input.channel; })[0].label,
      parts: parts, together: together, items: Object.keys(by).map(function (k) { return finish(by[k], one); }), offItem: parts.reduce(function (n, x) { return n + x.offItem; }, 0),
      facts: facts(input.rows, input.shared, inside),
      orders: function (item, open, ui) { return ordersOf(input.rows, input.shared, Object.assign({ codes: [item.code], id: item.code, order: open }, inside), ui); },
      file: function (id, sel) { return viewFile(out, input.rows, input.shared, keys, id, sel); },
      compare: cp ? { label: range(cp), sameDays: cp.sameDays } : null };
    return out;
  }

  /* itemRows(view, { query, brand, sort, dir }) -> the items on screen, in order. */
  function itemRows(v, sel) {
    var q = String(sel.query || "").trim().toLowerCase(), key = sel.sort || "net", dir = sel.dir || -1;
    var val = function (i) { return i[key]; };
    return v.items.filter(function (i) { return (!sel.brand || i.brand === sel.brand) && (!q || (i.code + " " + i.description).toLowerCase().indexOf(q) >= 0); }).sort(function (a, b) {
      var x = val(a), y = val(b), n;
      if (typeof x === "string" || typeof y === "string") n = String(x || "").localeCompare(String(y || ""));
      else if (x == null || y == null) return x == null && y == null ? (a.code < b.code ? -1 : 1) : x == null ? 1 : -1;     // no figure: last, both ways
      else n = x - y;
      return dir * n || (a.code < b.code ? -1 : 1);
    });
  }
  function brandNames(v) { return Array.from(new Set(v.items.map(function (i) { return i.brand; }))).sort(); }

  // ---- What the page says about the figures, in plain words. How they are worked out is in the guide (hub_words.js).
  /* notes(view, "items" when the items stand open) -> the lines above the table. */
  function notes(v, tab) {
    var top = [], market = v.parts.some(function (p) { return p.marketplace; });
    if (v.compare && tab !== "items" && v.partial) top.push(v.label + " runs to " + v.partial + ", so Change compares it with the same days of the month before: " + v.compare.label + ".");
    if (market && !v.hasFeed) top.push("Shopee and Lazada have no sales in " + v.label + " yet.");
    if (v.offItem) top.push("Vouchers on no item, S$" + HM.formatCents(v.offItem) + ", are in the month's net sales but in no " + (tab === "items" ? "item." : "brand."));
    if (!market) top.push("AutoCount has no fees for " + v.channelLabel + ", so there is no Margin after fees here.");
    return top;
  }
  /* facts(rows, shared, { from, to, keep(row), market: true when Shopee or Lazada is in the view, picked: true when a search leaves
   * rows out of the total }): what the total of these days and channels leaves out or still waits for. */
  function facts(r, sh, sel) {
    var inside = function (x) { return x.day >= sel.from && x.day <= sel.to && sel.keep(x); }, mine = r.list.filter(inside), codes = {}, noItem = { net: 0, units: 0, fees: 0 }, noCost = 0, all = { net: 0, profit: 0 }, gone = {};
    var f = { market: !!sel.market || sel.keep({ channel: BOTH, part: BOTH }) || mine.some(function (x) { return x.channel === BOTH; }), shopify: sel.keep({ channel: "shopify", part: "shopify" }), lazada: sel.keep({ channel: BOTH, part: "Lazada" }), shared: sh.on, why: sh.why, ref: sh.ref || "",
      siteOrders: 0, newOrders: 0, oldOrders: 0, monthOrders: 0, first: sh.first, readOn: sh.readOn, received: sh.received, warning: sh.warning || "", lost: { orders: 0, cents: 0 } };
    mine.forEach(function (x) {
      all.net += x.net; all.profit += x.net - x.cost + (x.fees || 0);
      if (r.shared && placeholder(x)) { noItem.net += x.net; noItem.units += x.units; noItem.fees += x.fees || 0; }
      else if (x.noCost) { codes[x.code] = 1; noCost += x.noCost; }
    });
    sh.orders.forEach(function (o) {
      var day = Math.round(Date.parse(o.day) / 864e5);
      if (!inside({ day: day, channel: BOTH, part: o.platform })) return;
      if (o.source === "AutoCount") { f[GAPS[o.gap]]++; if (o.gap === "month") gone[monthOf(o)] = 1; return; }
      f.siteOrders++;
      if (!o.lines.length && o.payout) { f.lost.orders++; f.lost.cents += Math.round(o.payout * 100 / (100 + sh.gst)); }
    });
    // Only Shopee and Lazada in the total, and all of their rows: it and what is in no row add up to all of SiteGiant's money.
    f.whole = f.market && !sel.picked && mine.every(function (x) { return x.channel === BOTH; }) ? { net: all.net, profit: all.profit + f.lost.cents } : null;
    f.shop = f.shopify && r.shopify ? HS.says(r.shopify, function (day) { return inside({ day: day, channel: HS.CHANNEL, part: HS.CHANNEL }); }) : null;
    return Object.assign(f, { monthsGone: Object.keys(gone).sort(), noItem: noItem, noCost: { net: noCost, codes: Object.keys(codes).sort() } });
  }
  var GAPS = { before: "oldOrders", month: "monthOrders", "new": "newOrders" };
  function monthOf(o) { return o.platform + " of " + HM.monthLabel(o.day.slice(0, 7)); }
  // What the margin leaves out: the sentence in bold, then the rest.
  function ads(f) {
    return (f.lazada ? ["Before ads, campaign packages and Lazada's programme fee.", "Lazada bills that fee apart from its orders" + (f.shared ? ", so it is not in the " + FE.KINDS.programme.name.toLowerCase() : "") + ". All of these come off in " + FE.COST_FILE.margin + ", so it is lower."]
      : ["Before ads and campaign packages.", "Those come off too in " + FE.COST_FILE.margin + ", so it is lower."]).concat(f.shopify ? ["Shopify's payment fees are not in it either."] : []);
  }
  // How old SiteGiant's figures are, and the list of goods received back that goes with them. When that list is too old, the weekly tool says so.
  function age(f) {
    return "SiteGiant's figures were read on " + dayText(f.readOn) + (f.received ? ", the list of goods received back on " + dayText(f.received) : "") + "." +
      (f.received === null ? " There is no list of goods received back, so returned goods count as lost until AutoCount has their credit note." : "");
  }
  function s(c) { return "S$" + HM.formatCents(c); }
  function many(n, one, more) { return n.toLocaleString("en-SG") + " " + (n === 1 ? one : more); }
  function reading(f) {
    return !f.siteOrders && !f.newOrders && !f.monthOrders ? [] : [age(f)].concat(f.warning ? [f.warning + (/[.!?]$/.test(f.warning) ? "" : ".")] : []);
  }
  // The figures that are AutoCount's, and why.
  function autocounts(f) {
    var out = [];
    if (f.market && f.why === "missing") out.push("The weekly file with SiteGiant's figures was not found. Shopee and Lazada use AutoCount's vouchers and fees until it is there.");
    if (f.market && f.why === "failed") out.push("The weekly file with SiteGiant's figures could not be loaded. Shopee and Lazada use AutoCount's vouchers and fees until it is.");
    if (f.market && f.why === "absent") out.push("Shopee and Lazada use AutoCount's vouchers and fees: SiteGiant's figures per item are not in the weekly file yet.");
    if (f.market && f.why === "refused") out.push("SiteGiant's figures per item could not be used, because they do not add up. Shopee and Lazada use AutoCount's vouchers and fees until that is fixed." + (f.ref ? " Reference: " + f.ref + "." : ""));
    if (f.newOrders) out.push(many(f.newOrders, "new order still uses", "new orders still use") + " AutoCount's fees.");
    if (f.monthOrders) out.push(many(f.monthOrders, "order uses", "orders use") + " AutoCount's vouchers and fees: SiteGiant's figures do not have " + f.monthsGone.join(", ") + ".");
    if (f.oldOrders) out.push(many(f.oldOrders, "order", "orders") + " from before " + HM.monthLabel(f.first) + (f.oldOrders === 1 ? " uses" : " use") + " AutoCount's vouchers and fees: SiteGiant's figures start there.");
    return out;
  }
  function withoutCost(f) {
    return !f.noCost.codes.length ? [] : ["No cost in AutoCount for " + many(f.noCost.codes.length, "item", "items") + ", " + s(f.noCost.net) + " of sales: " + f.noCost.codes.slice(0, 5).join(", ") + (f.noCost.codes.length > 5 ? " and more" : "") + ". The margin of the total reads a little too high."];
  }
  /* basis(f, compared) -> { line, lead: its first sentence, more } for a page whose total holds every sale (Home, Trend, the Marketplace report). f = the facts of
   * the days shown, compared = of those days and the ones they are compared with. line = its one line, more = the rest. */
  function basis(f, compared) {
    var shop = f.shop || { line: "", more: [] };
    if (!f.market) return { line: shop.line, lead: "", more: f.shop ? shop.more.concat(withoutCost(f)) : [] };
    return { lead: ads(f)[0], line: ads(f).slice(0, 1).concat(autocounts(compared), shop.line || []).join(" "), more: [ads(f).slice(1).join(" ")].concat(compared.siteOrders ? [HM.NOTE_RETURNS] : [], reading(f), shop.more, withoutCost(f),
      f.noItem.net ? [s(f.noItem.net) + " was sold without an item in AutoCount. It is in these figures, and in no row of Items and brands."] : [],
      f.lost.orders ? [s(f.lost.cents) + " was paid for " + many(f.lost.orders, "order", "orders") + " without goods, such as a lost parcel. It is not in these figures."] : []) };
  }
  function lines(f) {
    var out = (f.market ? [ads(f).join(" ")] : []).concat(reading(f), autocounts(f), f.shop ? [f.shop.line].concat(f.shop.more) : [], withoutCost(f));
    var lost = f.lost.orders ? " paid for " + many(f.lost.orders, "order", "orders") + " without goods, such as a lost parcel" : "";
    if (f.whole) {
      if (f.noItem.net || lost) out.push("Not in the total: " + [f.noItem.net ? s(f.noItem.net) + " sold without an item in AutoCount" : "", lost ? s(f.lost.cents) + lost : ""].filter(Boolean).join(" and ") + ". With " + (f.noItem.net && lost ? "them" : "that") + ", " + (f.newOrders || f.oldOrders || f.monthOrders ? "the total" : "SiteGiant's total") + " is " + s(f.whole.net) + " net sale and " + s(f.whole.profit) + " profit." +
        (lost ? " The money paid without goods counts in the profit only." : ""));
      return out;
    }
    if (f.noItem.net) out.push("Sold without an item in AutoCount: " + s(f.noItem.net) + ". It is in no row and not in the total.");
    if (f.lost.orders) out.push(s(f.lost.cents) + " was" + lost + ". It is not in the total.");
    return out;
  }
  // The lines under the total, the same in both views.
  function under(f, ui) {
    return '<div class="under-total">' + lines(f).map(function (t, i) { return "<p>" + (i === 0 && f.market ? "<strong>" + ui.esc(ads(f)[0]) + "</strong>" + ui.esc(t.slice(ads(f)[0].length)) : ui.esc(t)) + "</p>"; }).join("") + "</div>";
  }

  /* snapshot(view, itemRows, cap) -> what Ask Claude gets: the rows on screen, in dollars. At most cap items, and fewer when
   * the answer would pass what one tool result may hold (xb_ask.js RESULT_MAX_BYTES, with room for its source lines). */
  var ROOM = 27000;
  function snapshot(v, rows, cap) {
    var sgd = function (c) { return c === null || c === undefined ? null : c / 100; }, pc = function (r) { return r === null || r === undefined ? "n/a" : Math.round(r * 1000) / 10; };
    var NO = "no cost in AutoCount", margins = function (o, b) {
      o.margin_before_fees_pct = b.without ? NO : pc(b.margin);
      if (b.fees !== null) { o.marketplace_fees_sgd = sgd(b.fees); o.margin_after_fees_pct = b.without ? NO : pc(b.marginAfterFees); }
      return o;
    };
    var line = function (b) {
      var o = margins({ units: b.units, net_sale_sgd: sgd(b.net) }, b);
      if (v.compare) { o.before_sgd = sgd(b.prev); o.change_pct = pc(b.change); }
      return o;
    };
    var named = function (by) { var o = {}; v.parts.forEach(function (p) { var x = by[p.key]; if (x && typeof x === "object") x = x.net; if (x) o[p.label] = sgd(x); }); return o; };
    var out = { month: v.label, channel: v.channelLabel, compared_with: v.compare ? v.compare.label + (v.compare.sameDays ? " (the same days)" : "") : "nothing", notes: notes(v).concat(lines(v.facts)) };
    if (v.together) out.brands = v.together.brands.map(function (b) { return Object.assign({ brand: b.brand }, line(b), { net_sale_by_channel_sgd: named(b.by) }); }).concat([Object.assign({ brand: "Total" }, line(v.together.total))]);
    else out.brands_by_channel = v.parts.map(function (p) { return { channel: p.label, brands: p.brands.map(function (b) { return Object.assign({ brand: b.brand }, line(b)); }), total: line(p.total) }; });
    var said = rows.slice(0, cap).map(function (i) {
      var o = margins({ item_code: i.code, description: i.description, brand: i.brand, units: i.units, net_sale_sgd: sgd(i.net), cost_sgd: i.without ? NO : sgd(i.cost) }, i);
      MAYBE.forEach(function (k) { if (k !== "fees" && i[k]) o[(FE.KINDS[k] ? FE.KINDS[k].name.toLowerCase().replace(/ /g, "_") : k) + "_sgd"] = sgd(i[k]); });
      if (i.notBack) o.returned_not_seen_back_in_stock = i.notBack;
      if (partCost(i)) o.sales_without_cost_sgd = sgd(i.noCost);
      o.net_sale_by_channel_sgd = named(i.by);
      if (i.gift) o.free_gift = true;
      return o;
    }), left = ROOM - JSON.stringify(out).length, n = 0;
    while (n < said.length && (left -= JSON.stringify(said[n]).length + 1) >= 0) n++;
    out.items = said.slice(0, n);
    out.items_listed = n + " of " + rows.length + " shown (" + v.items.length + " items for this month and channel)";
    return out;
  }

  /* ---- The tables. ui = the page's own small helpers: { esc, tbar, moreBtn, moreCls, shortCls, allBtn, isAll, cls, arrow,
   * seg, guide }. A table's data-box names the guide, which takes the meaning of its columns (xb_columns.js). */
  var LONG = 200, LATEST = 10;    // items, and orders of an item, on screen before "Show all"
  var BOX = ' data-box="itemGuide"', NO_COST = '<span class="muted">No cost</span>';
  function money(c) { return c === null || c === undefined ? "n/a" : HM.formatCents(c); }
  function pct(r) { return r === null || r === undefined ? "n/a" : (r * 100).toFixed(1) + "%"; }
  function units(n) { return (Math.round(n * 100) / 100).toLocaleString("en-SG"); }
  // One cell of a step: a dash where the channel has no such figure, "No cost" where AutoCount has none, never 0 for either.
  function shown(t, k, kind) { return t.without && (k === "cost" || kind === "pct" || k === "profitAfterFees") ? NO_COST : t[k] === null || t[k] === undefined ? (kind === "pct" ? "n/a" : "-") : kind === "units" ? units(t[k]) : kind === "pct" ? pct(t[k]) : money(t[k]); }
  function back(t) { return t.back ? units(t.back) + " returned" + (t.notBack ? ", " + units(t.notBack) + " not seen back in stock" : "") : ""; }
  // A cost on only some of its sales: the margin of that row is not the whole truth.
  function partCost(t) { return t.noCost > 0 && !t.without ? "no cost for S$" + HM.formatCents(t.noCost) + " of its sales, so its margin reads too high" : ""; }
  function num(ui, v, text, extra) { return '<td class="n' + (extra || "") + ui.cls(v) + '">' + text + "</td>"; }
  // Discounts, fees and cost are always taken off, so only a loss stands in red.
  var RED = { net: 1, margin: 1, profitAfterFees: 1, marginAfterFees: 1 };
  function step(ui, t, k, kind, extra) { return num(ui, RED[k] ? t[k] : 0, shown(t, k, kind), extra); }
  function brandTable(v, rows, tot, o, ui) {
    var c = v.compare, fees = o.fees, x = o.feesLater ? " x" : "";
    function cells(b) {
      return num(ui, b.units, units(b.units)) + num(ui, b.net, money(b.net)) +
        (c ? '<td class="n">' + (b.prev === null ? "none" : money(b.prev)) + '</td><td class="n">' + (b.prev === null ? "n/a" : ui.arrow(b.change)) + "</td>" : "") +
        num(ui, b.margin, shown(b, "margin", "pct"), fees && !o.feesLater ? " x" : "") + (fees ? num(ui, b.fees, shown(b, "fees"), " x") + num(ui, b.marginAfterFees, shown(b, "marginAfterFees", "pct"), x) : "");
    }
    var head = '<th>Brand</th><th class="n">Units</th><th class="n">Net sale</th>' + (c ? '<th class="n">' + ui.esc(c.label) + '</th><th class="n">Change</th>' : "") +
      '<th class="n' + (fees && !o.feesLater ? " x" : "") + '">Margin before fees</th>' + (fees ? '<th class="n x">All fees</th><th class="n' + x + '">Margin after fees</th>' : "");
    var span = 4 + (c ? 2 : 0) + (fees ? 2 : 0);
    return "<div>" + ui.tbar(o.title, fees ? ui.moreBtn("brands") : "") + '<div class="scroll cx' + ui.moreCls("brands") + '"><table id="' + ui.esc(o.id) + '" class="pin1"' + BOX + ' data-tkey="' + ui.esc(o.id) + '" data-ttitle="' + ui.esc(o.sheet) + '"><thead><tr>' + head + "</tr></thead><tbody>" +
      (rows.length ? rows.map(function (b) { return "<tr><td>" + ui.esc(b.brand) + "</td>" + cells(b) + "</tr>"; }).join("") + '<tr class="total"><td>All brands</td>' + cells(tot) + "</tr>"
        : '<tr><td colspan="' + span + '" class="empty">Nothing sold on ' + ui.esc(o.where) + " this month.</td></tr>") + "</tbody></table></div></div>";
  }
  function byChannelTable(v, ui) {
    var ps = v.parts.filter(function (p) { return p.brands.length; }), t = v.together;
    return '<div class="split">' + ui.tbar("Net sale by channel", "") + '<div class="scroll"><table id="brandsByChannel" class="pin1"' + BOX + ' data-ttitle="Brands by channel, ' + ui.esc(v.label) + '"><thead><tr><th>Brand</th>' + ps.map(function (p) { return '<th class="n">' + ui.esc(p.label) + "</th>"; }).join("") + '<th class="n">Total</th></tr></thead><tbody>' +
      t.brands.filter(function (b) { return b.net || b.units; }).map(function (b) { return "<tr><td>" + ui.esc(b.brand) + "</td>" + ps.map(function (p) { var n = b.by[p.key]; return n ? num(ui, n, money(n)) : '<td class="n z">0.00</td>'; }).join("") + num(ui, b.net, "<strong>" + money(b.net) + "</strong>") + "</tr>"; }).join("") +
      '<tr class="total"><td>All brands</td>' + ps.map(function (p) { return num(ui, p.total.net, money(p.total.net)); }).join("") + num(ui, t.total.net, money(t.total.net)) + "</tr></tbody></table></div></div>";
  }
  // Items: one row for each item, every step from price to margin. [key, title, kind, kept on a phone]
  var COLUMNS = [["code", "Item", "item", 1], ["units", "Units", "units", 1], ["price", "Price"], ["returns", "Returns"], ["discounts", "Discounts"], [DIFFERENCE, "Shopify difference"], ["net", "Net sale", "", 1], ["cost", "Cost"], ["margin", "Margin before fees", "pct"]]
    .concat(FEE_COLUMNS, [["fees", "All fees"], ["profitAfterFees", "Profit", "", 1], ["marginAfterFees", "Margin after fees", "pct", 1]]);
  // A figure that no channel here has gets no column. Where nothing has fees, the margin after them is the one before.
  function itemColumns(v) {
    var market = v.parts.some(function (p) { return p.marketplace; });
    return COLUMNS.filter(function (c) { return (MAYBE.indexOf(c[0]) < 0 && c[0] !== "profitAfterFees") || v.items.some(function (i) { return i[c[0]] !== null; }); }).filter(function (c) { return market || c[0] !== "marginAfterFees"; })
      .map(function (c) { return market ? c : c.slice(0, 3).concat([1]); });
  }
  function itemTable(v, sel, ui) {
    var list = itemRows(v, sel), cols = itemColumns(v), key = sel.sort || "net", dir = sel.dir || -1, sum = finish(list.reduce(add, rec()), v.facts.shared), more = cols.some(function (c) { return !c[3]; });
    function cells(i, first) {
      return cols.map(function (c) { return c[2] === "item" ? first : step(ui, i, c[0], c[2], c[3] ? "" : " px"); }).join("");
    }
    function row(i, n) {
      var on = sel.open === i.code, note = [i.gift ? "free gift" : "", back(i), partCost(i)].filter(Boolean).join(" \u00b7 ");
      return '<tr class="item' + (n >= LONG ? " older" : "") + '" data-openi="' + ui.esc(i.code) + '" tabindex="0" aria-expanded="' + on + '">' + cells(i, '<td data-raw><span class="tw" data-xskip>' + (on ? "\u25be" : "\u25b8") + "</span> " + ui.esc(i.code) + '<div class="muted small"><span data-xsub="Description">' + ui.esc(i.description) + '</span> \u00b7 <span data-xsub="Brand">' + ui.esc(i.brand) + "</span></div>" +
        (note ? '<div class="small">' + ui.esc(note) + "</div>" : "") + "</td>") + "</tr>" + (on ? wide(cols.length, itemPanel(v, i, sel, ui), n >= LONG ? " older" : "") : "");
    }
    return '<p class="facts">' + list.length.toLocaleString("en-SG") + " of " + v.items.length.toLocaleString("en-SG") + " items. Press one for its steps and orders.</p>" + ui.tbar("", (list.length > LONG ? ui.allBtn("items", list.length, "items") : "") + (more ? '<span class="phone">' + ui.moreBtn("itemSteps") + "</span>" : "")) +
      '<div class="scroll cx' + ui.moreCls("itemSteps") + ui.shortCls("items") + '"><table id="items" class="pin1 full"' + BOX + ' data-ttitle="Items on ' + ui.esc(v.channelLabel) + ", " + ui.esc(v.label) + '"><thead><tr>' + cols.map(function (c) {
        var on = key === c[0];
        return '<th class="sort' + (c[2] === "item" ? "" : " n") + (c[3] ? "" : " px") + '" data-key="' + ui.esc(c[0]) + '" tabindex="0" aria-sort="' + (on ? (dir < 0 ? "descending" : "ascending") : "none") + '">' + ui.esc(c[1]) + (on ? (dir < 0 ? " \u2193" : " \u2191") : "") + "</th>";
      }).join("") + "</tr></thead><tbody>" + (list.length ? list.map(row).join("") + '<tr class="total">' + cells(sum, "<td>Total</td>") + "</tr>" : '<tr><td colspan="' + cols.length + '" class="empty">No item matches.</td></tr>') + "</tbody></table></div>";
  }

  // ---- Press an item: its steps for each channel, and its orders. Press an order: its card. Both views use these.
  // A row across the whole table that stays in view when the table scrolls sideways. Excel leaves it out (class empty).
  function wide(n, html, cls) { return '<tr class="opened' + (cls || "") + '"><td colspan="' + n + '" class="empty"><div class="inrow">' + html + "</div></td></tr>"; }
  function table(key, title, cls) { return '<div class="scroll"><table class="in ' + (cls || "") + '" data-dressed data-noexport data-tkey="' + key + '"' + (title ? ' aria-label="' + title + '"' : "") + ">"; }
  var STEPS = [["units", "Units", "units"], ["price", "Price"], ["discounts", "Discounts"], ["returns", "Returns"], [DIFFERENCE, "Shopify difference"], ["net", "Net sale", "", 1]]
    .concat(FEE_COLUMNS, [["fees", "All fees", "", 1], ["cost", "Cost"], ["profitAfterFees", "Profit", "", 1], ["margin", "Margin before fees", "pct"], ["marginAfterFees", "Margin after fees", "pct", 1]]);
  function minus(t, k) { return k === "cost" && t.cost ? Object.assign({}, t, { cost: -t.cost }) : t; }      // the cost is taken off here, as every other step
  function steps(cols, ui) {
    var list = STEPS.filter(function (s) { return cols.some(function (c) { return c.sum[s[0]] !== null || (s[0] === "cost" && c.sum.without); }); });
    return table("itemSteps", "From price to margin") + '<thead><tr><th data-nosort></th>' + cols.map(function (c) { return '<th class="n" data-nosort>' + ui.esc(c.label) + "</th>"; }).join("") + "</tr></thead><tbody>" + list.map(function (s) {
      return "<tr" + (s[3] ? ' class="key"' : "") + '><th scope="row">' + s[1] + "</th>" + cols.map(function (c) { return step(ui, minus(c.sum, s[0]), s[0], s[2]); }).join("") + "</tr>";
    }).join("") + "</tbody></table></div>";
  }
  function withTotal(cols, one) {
    cols = cols.filter(function (c) { return c.sum; });
    var sum = finish(cols.reduce(function (t, c) { return add(t, c.sum); }, rec()), one);
    return cols.length > 1 ? cols.concat([{ label: "Total", sum: sum }]) : cols;
  }
  function dayText(iso) { return +iso.slice(8) + " " + HM.monthLabel(iso.slice(0, 7)); }
  /* ordersOf(rows, shared, { codes, from, to, keep, id, order }, ui): the orders of these items on every channel, the latest
   * first, each opening its card, and a line on orders that are not here. A row and its card hold what these days have of the order. */
  function ordersOf(r, sh, o, ui) {
    var want = {}, id = "ord|" + o.id, all = ui.isAll(id), wanted = function (x) { return want[x.key] === 1; };
    o.codes.forEach(function (c) { want[keyOf(c)] = 1; });
    var list = sumBy(behind(r).filter(function (x) { return wanted(x) && x.day >= o.from && x.day <= o.to && o.keep(x); }), function (x) { return x.order; }, function (x) { return rec({ order: x.order, day: x.day }); });
    var says = gaps(r, o, wanted).map(function (t) { return '<p class="small muted">' + ui.esc(t) + "</p>"; }).join("");
    if (!list.length) return says;
    list.sort(function (a, b) { return b.day - a.day; });       // of one day: in the order they came in
    var fees = list.some(function (t) { return !other(r, t.order); });
    return '<div class="under-head"><h4>Orders</h4>' + (list.length > LATEST ? ui.allBtn(id, list.length, "orders") : "") + "</div>" + says + table("itemOrders", "Orders") + '<thead><tr><th class="px" data-nosort>Day</th><th data-nosort>Order</th><th class="n px" data-nosort>Units</th><th class="n" data-nosort>Net sale</th><th class="n" data-nosort>Profit</th><th class="n" data-nosort>Margin ' + (fees ? "after" : "before") + ' fees</th></tr></thead><tbody>' +
      list.slice(0, all ? list.length : LATEST).map(function (t) {
        var x = other(r, t.order) || sh.orders[t.order], day = dayText(HM.dayIso(t.day)), on = String(o.order) === String(t.order);
        finish(t, true);
        return '<tr class="ord" data-order="' + t.order + '" tabindex="0" aria-expanded="' + on + '"><td class="px">' + ui.esc(day) + '</td><td data-raw><span class="tw">' + (on ? "\u25be" : "\u25b8") + "</span> " + ui.esc(x.number) + '<div class="muted small">' + ui.esc(x.platform || x.label) + '<span class="phone"> \u00b7 ' + ui.esc(day) + "</span>" + (back(t) ? " \u00b7 " + ui.esc(back(t)) : "") + "</div></td>" +
          num(ui, t.units, shown(t, "units", "units"), " px") + num(ui, t.net, shown(t, "net")) + num(ui, t.profitAfterFees, shown(t, "profitAfterFees")) + num(ui, t.marginAfterFees, shown(t, "marginAfterFees", "pct")) + "</tr>" + (on ? wide(6, orderCard(r, sh, t.order, ui, o)) : "");
      }).join("") + "</tbody></table></div>";
  }
  /* panel(rows, shared, { codes, from, to, keep, id, order, channels }, ui) -> { steps, orders, wide(columns, html): the row they
   * stand in } of one product, for Top sellers. channels = channels(). */
  function panel(r, sh, o, ui) {
    var want = {};
    o.codes.forEach(function (c) { want[keyOf(c)] = 1; });
    var mine = r.list.filter(function (x) { return want[x.key] && x.day >= o.from && x.day <= o.to && o.keep(x); });
    var cols = o.channels.map(function (c) {
      var list = mine.filter(function (x) { return x.part === c.value; });
      return { label: c.label, sum: list.length ? finish(list.reduce(add, rec()), r.shared) : null };
    });
    return { steps: steps(withTotal(cols, r.shared), ui), orders: ordersOf(r, sh, o, ui), wide: wide };
  }
  /* fileParts(rows, shared, { codes: the items in the table, or null for all, from, to, keep, picked }) -> what goes into the
   * Excel file with a table of Top sellers or Items and brands: { notes: the lines under its total, orders: the orders behind
   * its items, one row for an item of an order (of a document, off Shopee and Lazada), as a table for XBHubTables.sheet, or null }. */
  var ORDER_COLUMNS = [["units", "Units", "units"], ["price", "Price"], ["discounts", "Discounts"], ["returns", "Returns"], [DIFFERENCE, "Shopify difference"], ["net", "Net sale"]]
    .concat(FEE_COLUMNS, [["fees", "All fees"], ["cost", "Cost"], ["profitAfterFees", "Profit"], ["marginAfterFees", "Margin after fees", "pct"]]);
  function fileParts(r, sh, o) {
    var want = null, notes = lines(facts(r, sh, o));
    if (o.codes) { want = {}; o.codes.forEach(function (c) { want[keyOf(c)] = 1; }); }
    var wanted = function (x) { return want ? want[x.key] === 1 : !(r.shared && placeholder(x)); }, list = behind(r).filter(function (x) { return x.day >= o.from && x.day <= o.to && o.keep(x) && wanted(x); });
    if (!list.length) return { notes: notes, orders: null };
    var cols = ORDER_COLUMNS.filter(function (c) { return (c[0] !== DIFFERENCE && c[0] !== "fresh") || list.some(function (x) { return x[c[0]] !== null; }); });
    var figures = function (t) { return cols.map(function (c) { var h = shown(t, c[0], c[2]); return h === NO_COST ? "No cost" : h; }); }, sum = finish(list.reduce(add, rec()), true);
    list = list.map(function (x) { return finish(Object.assign({}, x), true); }).sort(function (a, b) { return b.day - a.day; });
    return { notes: notes, orders: { name: "Orders", notes: gaps(r, o, wanted),
      columns: ["Day", "Order", "Channel", "Item", "Description"].map(function (l) { return { label: l }; }).concat(cols.map(function (c) { return { label: c[1], num: true }; }), [{ label: "Figures from" }, { label: "AutoCount document" }, { label: "Note" }]),
      rows: list.map(function (x) {
        var d = other(r, x.order), m = d ? null : sh.orders[x.order];
        return [dayText(HM.dayIso(x.day)), (d || m).number, d ? d.label : m.platform, x.code, x.name].concat(figures(x), isDifference(x) ? ["Shopify", "", reasonText(d.shopify)] : [d ? "AutoCount" : m.source, d ? x.doc : m.docs.map(function (y) { return y.number; }).join("; "), [back(x), partCost(x)].filter(Boolean).join("; ")]);
      }).concat([["Total", "", "", "", ""].concat(figures(sum), ["", "", ""])]) } };
  }
  // The same for one table of Items and brands, by the table's id.
  function viewFile(v, r, sh, keys, id, sel) {
    var one = v.parts.filter(function (p) { return id === "brands-" + p.key.toLowerCase(); })[0], items = id === "items";
    return fileParts(r, sh, { from: v.from, to: v.to, codes: items ? itemRows(v, sel).map(function (i) { return i.code; }) : null, picked: items && !!(sel.brand || String(sel.query || "").trim()),
      market: one ? one.marketplace : v.facts.market, keep: function (x) { return one ? x.part === one.key : keys[x.part] === 1; } });
  }
  function itemPanel(v, i, sel, ui) {
    return "<h4>From price to margin, S$ without GST</h4>" + steps(withTotal(v.parts.map(function (p) { return { label: p.label, sum: i.by[p.key] || null }; }), v.facts.shared), ui) + v.orders(i, sel.order, ui);
  }

  /* order(rows, shared, n, span) -> { lines, total }: the order's own rows, without GST. span = { from, to }: only what those days have
   * of it, or null for all. An invoice and its credit note have one line for an item. */
  function order(r, sh, n, span) {
    if (!r.byOrder) { r.byOrder = {}; behind(r).forEach(function (x) { (r.byOrder[x.order] = r.byOrder[x.order] || []).push(x); }); }
    var list = (r.byOrder[n] || []).filter(function (x) { return !span || (x.day >= span.from && x.day <= span.to); });
    var o = other(r, n), late = !!o && list.some(isDifference) && HS.unseen(r.shopify, o, function (day) { return !span || (day >= span.from && day <= span.to); });
    if (late) list = list.filter(function (x) { return !isDifference(x); });
    if (o) list = sumBy(list, function (x) { return x.key; }, function (x) { return rec({ code: x.code, name: x.name }); });
    return { late: late, lines: list.map(function (x) { return finish(Object.assign({}, x), true); }), total: finish(list.reduce(add, rec()), true) };
  }
  var BUNDLE = { one: "SiteGiant", exact: "Each item's own", open: "By price, our split: the report does not split it", "item unknown": "By price, our split: the returned item is not known" }, OURS = "By net sale, our split";
  /* A card: the items side by side, the steps from top to bottom. title and about = its heading, says = the lines under it, f = order(),
   * steps(line, book) puts in the steps: line(name, a figure a column, how, class, kind), book(a heading). */
  function card(title, about, says, f, ui, steps) {
    var many = f.lines.length > 1, cols = f.lines.length + (many ? 1 : 0), out = [];
    var head = '<div class="order"><h4 data-raw>' + ui.esc(title) + ' <span class="muted small">' + ui.esc(about) + "</span></h4>" + says.map(function (t) { return '<p class="small muted" data-raw>' + ui.esc(t) + "</p>"; }).join("");
    if (!f.lines.length) return head + "</div>";
    // A phone has no room for names over its narrow columns, nor for How beside them.
    function named(t) { return t.name && t.name !== t.code; }
    head += '<div class="phone">' + f.lines.filter(named).map(function (t) { return '<p class="small muted" data-raw>' + ui.esc(t.code) + ": " + ui.esc(t.name) + "</p>"; }).join("") + "</div>";
    steps(function (name, values, how, cls, kind) {
      if (values.every(function (v) { return !v; }) && !cls) return;
      out.push("<tr" + (cls ? ' class="' + cls + '"' : "") + '><th scope="row">' + name + (/our split/.test(how) ? ' <span class="phone"><span class="muted small">(our split)</span></span>' : "") + "</th>" + values.map(function (v) { return num(ui, typeof v === "number" && cls === "key" ? v : 0, typeof v === "string" ? v : v === null ? "n/a" : kind === "pct" ? pct(v) : money(v)); }).join("") + '<td class="how">' + ui.esc(how || "") + "</td></tr>");
    }, function (text) { out.push('<tr class="book"><td colspan="' + (cols + 2) + '">' + text + "</td></tr>"); });
    return head + table("orderCard", "", "card") + "<thead><tr><th data-nosort></th>" + f.lines.map(function (t) { return '<th class="n" data-nosort data-raw>' + ui.esc(t.code) + '<div class="small muted">' + (named(t) ? '<span class="name">' + ui.esc(t.name) + "</span>" : "") + units(t.units) + (t.units === 1 ? " unit" : " units") + (back(t) ? ", " + ui.esc(back(t)) : "") + "</div></th>"; }).join("") + (many ? '<th class="n" data-nosort>Order</th>' : "") + "<th data-nosort>How</th></tr></thead><tbody>" + out.join("") + "</tbody></table></div></div>";
  }
  function reasonText(o) { return "Shopify difference: " + o.why.map(HS.words).join("; ") + (o.right ? ". To put right in AutoCount." : "."); }
  function docsText(docs) { return docs.map(function (d) { return d.no + (d.credit ? " (credit note)" : "") + ", " + dayText(HM.dayIso(d.day)); }).join("; ") + "."; }
  var LESS = { cost: 1, profitAfterFees: 1, margin: 1 };      // what a sale without a cost does not have
  // An order of Shopify, a store, wholesale or Metro: AutoCount's documents, without GST and without fees.
  function docCard(r, sh, n, ui, span) {
    var o = other(r, n), f = order(r, sh, n, span), inside = function (d) { return !span || (d.day >= span.from && d.day <= span.to); }, here = o.docs.filter(inside), rest = o.docs.filter(function (d) { return !inside(d); }), says = [];
    if (here.length && o.number !== here[0].no) says.push("AutoCount: " + docsText(here));
    if (rest.length) says.push("Not in the days on screen: " + docsText(rest));
    if (f.lines.some(function (t) { return t[DIFFERENCE] !== null; })) says.push(reasonText(o.shopify));
    var only = HS.cardNote(r.shopify, o, f.late);
    if (only) says.push(only);
    if (!f.lines.length) says.push("No item on it, for example a credit of a discount only.");
    if (f.total.noCost > 0) says.push("AutoCount has no cost for one or more of these items" + (f.total.without ? "." : ", so the order's margin reads too high."));
    return card(o.title, o.label + " \u00b7 " + dayText(HM.dayIso(here.length ? here[0].day : firstDay(o))), says, f, ui, function (line, book) {
      var of = function (k) { return f.lines.concat(f.lines.length > 1 ? [f.total] : []).map(function (t) { return t.without && LESS[k] ? NO_COST : t[k]; }); };
      book("Without GST");
      line("Price", of("price"), "AutoCount", "plain"); line("Discounts", of("discounts")); line("Returns", of("returns")); line("Shopify difference", of(DIFFERENCE), "The check against Shopify"); line("Net sale", of("net"), "", "key");
      line("Cost", of("cost").map(function (c) { return c === NO_COST ? c : -c || 0; }), "AutoCount", "plain"); line("Profit", of("profitAfterFees"), "", "key"); line("Margin before fees", of("margin"), "", "key", "pct");
    });
  }
  /* orderCard(rows, shared, n, ui, span): SiteGiant's order with its total, and how each line was shared. With GST down to the
   * payout, as SiteGiant shows it; then without GST. An order that only AutoCount has starts without GST. span = the days on
   * screen, for an order of another channel, whose credit note counts on its own day. */
  function orderCard(r, sh, n, ui, span) {
    if (other(r, n)) return docCard(r, sh, n, ui, span);
    var o = sh.orders[n], f = order(r, sh, n), many = f.lines.length > 1, site = o.source === "SiteGiant", cols = f.lines.concat(many ? [f.total] : []), says = [];
    if (!site) says.push((o.gap === "before" ? "SiteGiant's figures start in " + HM.monthLabel(sh.first) : o.gap === "month" ? "SiteGiant's figures do not have " + monthOf(o) : "SiteGiant has no amounts for this order yet") + ", so the vouchers and fees are AutoCount's.");
    if (!o.lines.length) says.push(o.payout ? "Paid S$" + HM.formatCents(o.payout) + " with GST, without goods. It is in no item." : "Cancelled, without money.");
    if (o.note) says.push(o.note);
    if (partCost(f.total)) says.push("AutoCount has no cost for one or more of these items, so the order's margin reads too high.");
    if (o.docs.length) says.push("AutoCount: " + o.docs.map(function (d) { return d.number + (d.credit ? " (credit note)" : "") + ", " + dayText(d.day); }).join("; ") + ".");
    return card("Order " + o.number, o.platform + " \u00b7 " + dayText(o.day), says, f, ui, function (line, book) {
    if (site) {
      var gst = o.lines.map(function (l) { return l.gst; }), all = gst.reduce(function (t, g) { Object.keys(g).forEach(function (k) { t[k] = (t[k] || 0) + g[k]; }); return t; }, {}), split = !many ? "SiteGiant" : o.split === "open" || o.split === "item unknown" ? OURS : "By net sale";
      var of = function (fn) { return (many ? gst.concat([all]) : gst).map(fn); }, net = function (g) { return g.price + g.discounts + g.returns; }, fees = function (g) { return FEES.reduce(function (t, k) { return t + g[k]; }, 0); }, fee = function (k) { return of(function (g) { return -g[k] || 0; }); };
      book("With GST, as SiteGiant shows it");
      line("Price", of(function (g) { return g.price; }), "AutoCount invoice", "plain");
      line("Bundles and vouchers", of(function (g) { return g.discounts; }), many ? BUNDLE[o.split] || o.split : "SiteGiant");
      line("Returns", of(function (g) { return g.returns; }), !many ? "SiteGiant" : o.split === "item unknown" ? BUNDLE[o.split] : "The returned item");
      line("Net sale", of(net), "SiteGiant", "key");
      FEES.forEach(function (k) { line(FE.KINDS[k].name, fee(k), !many ? "SiteGiant" : k === "shipping" ? "Per piece, our split" : k === "affiliate" || k === "other" ? OURS : split); });
      line("Payout", of(function (g) { return net(g) - fees(g); }), o.notInPayout ? "SiteGiant's payout is " + HM.formatCents(o.payout) : "SiteGiant's payout", "key");
    }
    book("Without GST");
    line(site ? "Net sale without GST" : "Net sale", cols.map(function (t) { return t.net; }), site ? "Divided by " + (100 + sh.gst) / 100 : "AutoCount", "plain");
    line(site ? "Fees without GST" : "Fees", cols.map(function (t) { return t.fees; }), site ? "" : many ? "AutoCount, " + OURS.charAt(0).toLowerCase() + OURS.slice(1) : "AutoCount", "plain");
    line("Cost", cols.map(function (t) { return t.without ? NO_COST : -t.cost || 0; }), "AutoCount", "plain");
    line("Profit", cols.map(function (t) { return t.without ? NO_COST : t.profitAfterFees; }), "", "key");
    line("Margin before fees", cols.map(function (t) { return t.without ? NO_COST : t.margin; }), "", "plain", "pct");
    line("Margin after fees", cols.map(function (t) { return t.without ? NO_COST : t.marginAfterFees; }), "", "key", "pct");
    });
  }
  /* findOrders(rows, shared, hits, query) -> what Order lookup shows, the number typed in full first, each newest month first:
   * { month, at: what orderCard() takes } for an order of SiteGiant's figures or of another channel, once, else the hit itself.
   * hits = what hub_orders.js finds in the margin feed, which knows AutoCount's own order ID too. */
  function findOrders(r, sh, hits, query) {
    var q = String(query || "").trim().toLowerCase(), out = [], site = {}, seen = {};
    if (!q) return out;
    // 2 = typed in full, 1 = holds what is typed, 0 = neither.
    function fit(numbers) {
      return numbers.reduce(function (n, x) { x = String(x === null || x === undefined ? "" : x).toLowerCase(); return Math.max(n, x === q ? 2 : x.indexOf(q) >= 0 ? 1 : 0); }, 0);
    }
    function put(k, x, n) {
      if (k && seen[k]) { seen[k].fit = Math.max(seen[k].fit, n); return; }
      var one = { x: x, fit: n, n: out.length };
      if (k) seen[k] = one;
      out.push(one);
    }
    sh.orders.forEach(function (o, i) {
      if (o.source !== "SiteGiant") return;
      var k = o.platform + "|" + o.number, n = fit([o.number].concat(o.docs.map(function (d) { return d.number; })));
      site[k] = { month: o.day.slice(0, 7), at: i };
      if (n) put(k, site[k], n);
    });
    if (r.docs.on) r.docs.orders.forEach(function (o, i) {
      var n = fit([o.number, o.number.replace(/^#/, "")].concat(o.docs.map(function (d) { return d.no; })));
      if (n) put("", { month: HM.dayIso(firstDay(o)).slice(0, 7), at: "d" + i }, n);
    });
    hits.forEach(function (h) {
      var o = h.order, k = o.platform + "|" + o.mp_order_id;
      // AutoCount's own order ID heads the card of an order that only AutoCount has, but it can be another order's number too:
      // typed in full it comes after the order whose own number it is, and before longer numbers that hold it.
      put(site[k] ? k : "", site[k] || h, Math.max(fit([o.mp_order_id].concat(o.documents.map(function (d) { return d.doc_no; }))), fit([o.order_id]) * 0.75));
    });
    return out.sort(function (a, b) { return b.fit - a.fit || (a.x.month < b.x.month ? 1 : a.x.month > b.x.month ? -1 : a.n - b.n); }).map(function (x) { return x.x; });
  }

  /* html(view, { tab: "items" or "brands", query, brand, sort, dir, open: an item code, order: the order that is open },
   * ui) -> the whole view. The guide stands closed at the top. */
  function html(v, sel, ui) {
    var tab = sel.tab === "brands" ? "brands" : "items", picked = tab === "items" && (sel.brand || String(sel.query || "").trim()), body;
    if (tab === "items") body = itemTable(v, sel, ui);
    else if (v.together) body = brandTable(v, v.together.brands, v.together.total, { id: "brandsAll", title: "All channels together", sheet: "Brands, " + v.label, where: "any channel", fees: v.hasFeed, feesLater: true }, ui) + byChannelTable(v, ui);
    else {
      body = v.parts.map(function (p) { return brandTable(v, p.brands, p.total, { id: "brands-" + p.key.toLowerCase(), title: p.label, sheet: "Brands on " + p.label + ", " + v.label, where: p.label, fees: p.marketplace }, ui); });
      body = body.length > 1 ? '<div class="pair">' + body.join("") + "</div>" : body[0];
    }
    return '<div class="panel-head"><div><h2>Items and brands, ' + ui.esc(v.label) + " \u00b7 " + ui.esc(v.channelLabel) + "</h2></div>" + ui.seg("data-itab", [["items", "Items"], ["brands", "Brands"]], tab, "Show") + "</div>" + ui.guide() +
      notes(v, tab).map(function (t) { return '<p class="facts">' + ui.esc(t) + "</p>"; }).join("") + '<div data-ipanel="' + tab + '">' + body + under(picked ? Object.assign({}, v.facts, { whole: null }) : v.facts, ui) + "</div>";
  }

  return { ALL: ALL, BOTH: BOTH, NO_BRAND: NO_BRAND, channels: channels, view: view, rows: rows, catalogue: catalogue, itemRows: itemRows, brandNames: brandNames, notes: notes, facts: facts, lines: lines, basis: basis, under: under, snapshot: snapshot, html: html,
    join: join, noDocs: noDocs, panel: panel, fileParts: fileParts, ordersOf: ordersOf, order: order, orderCard: orderCard, findOrders: findOrders };
});
