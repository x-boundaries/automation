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
   * profit. Its cost is still the cost that is known, for the sums made of it; costOf() is what is shown. one = the shared rows are in use: a channel without fees then has the same margin before and after them, as in
   * Top sellers; without them it has none after fees. */
  function finish(t, one) {
    t.without = t.noCost > 0 && t.noCost >= t.net;
    t.margin = t.without ? null : ratio(t.net - t.cost, t.net);
    t.profitAfterFees = t.without || (t.fees === null && !one) ? null : t.net - t.cost + (t.fees || 0);
    t.marginAfterFees = t.profitAfterFees === null ? null : ratio(t.profitAfterFees, t.net);
    return t;
  }
  function costOf(t) { return t.without ? null : t.cost; }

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
  /* catalogue(items, index, products): the per-item file's items and, first, the stock item list (either as Top sellers reads it)
   * -> { CODE: { description, brand, of } }, so an item has one brand in both views. products = XBTopSellers.products(the item list):
   * of = what it says of the item, first of all which product it is. */
  function catalogue(items, index, products) {
    var out = {};
    items.forEach(function (it) {
      var k = keyOf(it.code), ix = index ? index.byCode[k] : null;
      out[k] = { description: it.description || (ix && ix.description) || "", brand: (ix && ix.brand) || it.brand, of: products.of(it.code) };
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
   *      facts, orders(item, open order, ui, part): its orders as HTML, of one part or of all, file(table id, html()'s sel): fileParts() of that table, compare: { label, sameDays } or null }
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
        // The codes of one item are one line (XBTopSellers.joinCodes, #292 row 310): same = all of them, also one that did not sell here.
        var it = input.catalogue[keyOf(i.code)], same = it && it.of && it.of.codes && it.of.codes.length > 1 ? it.of.codes : null, k = keyOf(same ? same[0] : i.code);
        var t = by[k] = by[k] || rec({ code: same ? same[0] : i.code, same: same, description: i.description, brand: i.brand, by: {}, of: (it || {}).of || { key: "I|" + k, name: "", alone: true, style: "" } });
        add(t, i);
        t.description = t.description || i.description;
        t.by[part.key] = finish(t.by[part.key] ? add(t.by[part.key], i) : i, one);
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
      orders: function (item, open, ui, part) { return ordersOf(input.rows, input.shared, Object.assign({ codes: item.codes || codesOf(item), id: item.key || item.code, order: open }, inside, part ? { market: part.marketplace, keep: function (r) { return r.part === part.key; } } : {}), ui); },
      file: function (id, sel) { return viewFile(out, input.rows, input.shared, keys, id, sel); },
      compare: cp ? { label: range(cp), sameDays: cp.sameDays } : null };
    return out;
  }

  // Every code of an item, and the same as text for the reader.
  function codesOf(i) { return i.same || [i.code]; }
  function codeText(i) { return codesOf(i).join(" / "); }
  /* itemRows(view, { query, brand, sort, dir }) -> the items on screen, in order. */
  function itemRows(v, sel) {
    var q = String(sel.query || "").trim().toLowerCase();
    return ordered(v.items.filter(function (i) { return (!sel.brand || i.brand === sel.brand) && (!q || (codesOf(i).join(" ") + " " + i.description + " " + i.of.name).toLowerCase().indexOf(q) >= 0); }), sel);
  }
  function ordered(list, sel) {
    var key = sel.sort || "net", dir = sel.dir || -1, val = function (i) { return key === "cost" ? costOf(i) : i[key]; };
    return list.slice().sort(function (a, b) {
      var x = val(a), y = val(b), n;
      if (typeof x === "string" || typeof y === "string") n = String(x || "").localeCompare(String(y || ""));
      else if (x == null || y == null) return x == null && y == null ? (a.code < b.code ? -1 : 1) : x == null ? 1 : -1;     // no figure: last, both ways
      else n = x - y;
      return dir * n || (a.code < b.code ? -1 : 1);
    });
  }
  /* productRows(view, sel) -> the same items as whole products, in order: { key, code: the name on the page, brand, codes, list: its items,
   * of: the first one's, by: { part key: record } }, each figure the sum of its items. What one product is, Top sellers says (products()). */
  function productRows(v, sel) { return ordered(products(itemRows(v, sel), v.facts.shared), sel); }
  function products(list, one) {
    var by = {};
    list.forEach(function (i) {
      var t = by[i.of.key] = by[i.of.key] || rec({ key: i.of.key, code: i.of.name || i.description || i.code, brand: i.brand, of: i.of, codes: [], list: [], by: {} });
      add(t, i); t.codes = t.codes.concat(codesOf(i)); t.list.push(i);
      Object.keys(i.by).forEach(function (p) { add(t.by[p] = t.by[p] || rec(), i.by[p]); });
    });
    return Object.keys(by).map(function (k) { var t = by[k]; Object.keys(t.by).forEach(function (p) { finish(t.by[p], one); }); return finish(t, one); });
  }
  function brandNames(v) { return Array.from(new Set(v.items.map(function (i) { return i.brand; }))).sort(); }

  // ---- What the page says about the figures, in plain words. How they are worked out is in the guide (hub_words.js).
  /* notes(view, the tab that stands open) -> the lines above the table. */
  function notes(v, tab) { return noted(v, tab).map(function (n) { return n.text; }); }
  // The same with fault: true for what the reader must see: no sales yet, and money that no row holds.
  function noted(v, tab) {
    var top = [], say = function (text, fault) { top.push({ text: text, fault: !!fault }); }, market = v.parts.some(function (p) { return p.marketplace; });
    if (v.compare && (!tab || tab === "brands") && v.partial) say(v.label + " runs to " + v.partial + ", so Change compares it with the same days of the month before: " + v.compare.label + ".");
    if (market && !v.hasFeed) say("Shopee and Lazada have no sales in " + v.label + " yet.", true);
    if (v.offItem) say("Vouchers on no item, S$" + HM.formatCents(v.offItem) + ", are in the month's net sales but in no " + (tab === "brands" ? "brand." : "item."), true);
    if (!market) say("AutoCount has no fees for " + v.channelLabel + ", so there is no Margin after fees here.");
    return top;
  }
  /* facts(rows, shared, { from, to, keep(row), market: true when Shopee or Lazada is in the view, picked: true when a search leaves
   * rows out of the total }): what the total of these days and channels leaves out or still waits for. */
  function facts(r, sh, sel) {
    var inside = function (x) { return x.day >= sel.from && x.day <= sel.to && sel.keep(x); }, mine = r.list.filter(inside), codes = {}, noItem = { net: 0, units: 0, fees: 0 }, noCost = 0, all = { net: 0, profit: 0 }, gone = {};
    var f = { market: !!sel.market || sel.keep({ channel: BOTH, part: BOTH }) || mine.some(function (x) { return x.channel === BOTH; }), shopify: sel.keep({ channel: "shopify", part: "shopify" }), lazada: sel.keep({ channel: BOTH, part: "Lazada" }), shared: sh.on, why: sh.why, ref: sh.ref || "",
      siteOrders: 0, fileOrders: 0, newOrders: 0, oldOrders: 0, monthOrders: 0, lackOrders: 0, lacks: [], own: [], first: sh.first, readOn: sh.readOn, received: sh.received, warning: sh.warning || "", lost: { orders: 0, cents: 0 }, unbooked: { orders: 0, units: 0, cents: 0, charged: { orders: 0, cents: 0 } } };
    mine.forEach(function (x) {
      all.net += x.net; all.profit += x.net - x.cost + (x.fees || 0);
      if (r.shared && placeholder(x)) { noItem.net += x.net; noItem.units += x.units; noItem.fees += x.fees || 0; }
      else if (x.noCost) { codes[x.code] = 1; noCost += x.noCost; }
    });
    var u = f.unbooked, net = function (cents) { return Math.round(cents * 100 / (100 + sh.gst)); };
    sh.orders.forEach(function (o) {
      var day = Math.round(Date.parse(o.day) / 864e5);
      if (!inside({ day: day, channel: BOTH, part: o.platform })) return;
      if (o.source === "AutoCount") { f[GAPS[o.gap]]++; if (o.gap === "month") gone[monthOf(o)] = 1; if (o.gap === "file" && f.lacks.indexOf(o.lacks) < 0) f.lacks.push(o.lacks); return; }
      if (o.source === "SiteGiant") f.siteOrders++;
      else {
        f.fileOrders++;
        if (!f.own.some(function (m) { return m.month === o.day.slice(0, 7) && m.source === o.source; })) f.own.push({ month: o.day.slice(0, 7), source: o.source });
      }
      var paid = o.cameBack ? u.charged : f.lost;
      if (o.cameBack) { u.orders++; u.cents += o.cameBack.cents; u.units = u.units === null || o.cameBack.units === null ? null : u.units + o.cameBack.units; }
      if (!o.lines.length && o.payout) { paid.orders++; paid.cents += net(o.payout); }
    });
    u.cents = net(u.cents);        // their total without GST, so that no order's own rounding is in it
    // Only Shopee and Lazada in the total, and all of their rows: it and what is in no row add up to all of SiteGiant's money.
    f.whole = f.market && !sel.picked && mine.every(function (x) { return x.channel === BOTH; }) ? { net: all.net, profit: all.profit + f.lost.cents + f.unbooked.charged.cents } : null;
    f.shop = f.shopify && r.shopify ? HS.says(r.shopify, function (day) { return inside({ day: day, channel: HS.CHANNEL, part: HS.CHANNEL }); }) : null;
    return Object.assign(f, { monthsGone: Object.keys(gone).sort(), noItem: noItem, noCost: { net: noCost, codes: Object.keys(codes).sort() } });
  }
  var GAPS = { before: "oldOrders", month: "monthOrders", "new": "newOrders", file: "lackOrders" };
  function monthOf(o) { return o.platform + " of " + HM.monthLabel(o.day.slice(0, 7)); }
  // What the margin leaves out: the sentence in bold, then the rest.
  function ads(f) {
    return (f.lazada ? ["Before ads, campaign packages and Lazada's programme fee.", "Lazada bills that fee apart from its orders" + (f.shared ? ", so it is not in the " + FE.KINDS.programme.name.toLowerCase() : "") + ". All of these come off in " + FE.COST_FILE.margin + ", so it is lower."]
      : ["Before ads and campaign packages.", "Those come off too in " + FE.COST_FILE.margin + ", so it is lower."]).concat(f.shopify ? ["Shopify's payment fees are not in it either."] : []);
  }
  // How old SiteGiant's figures are, and the list of goods received back that goes with them. When that list is too old, the weekly tool says so.
  function age(f) {
    var site = f.siteOrders || f.newOrders || f.monthOrders;
    return site ? "SiteGiant's figures were read on " + dayText(f.readOn) + (f.received ? ", the list of goods received back on " + dayText(f.received) : "") + "." : f.received ? "The list of goods received back was read on " + dayText(f.received) + "." : "";
  }
  function s(c) { return "S$" + HM.formatCents(c); }
  function many(n, one, more) { return n.toLocaleString("en-SG") + " " + (n === 1 ? one : more); }
  function reading(f) { return !read(f) ? [] : [age(f)].filter(Boolean).concat(tooOld(f)); }
  function read(f) { return !!(f.siteOrders || f.newOrders || f.monthOrders || f.fileOrders); }
  // What is wrong with that list: it is not there, or it is too old.
  function tooOld(f) {
    return !read(f) ? [] : (f.received === null ? ["There is no list of goods received back, so returned goods count as lost until AutoCount has their credit note."] : [])
      .concat(f.warning ? [f.warning + (/[.!?]$/.test(f.warning) ? "" : ".")] : []);
  }
  // The months that come from the platforms' own files, by the name the weekly file gives them.
  function ownFiles(f) {
    var by = {};
    f.own.slice().sort(function (a, b) { return a.source < b.source ? 1 : -1; }).forEach(function (m) { (by[m.month] = by[m.month] || []).push(m.source); });
    return Object.keys(by).sort().map(function (ym) { return HM.monthLabel(ym) + " is from " + by[ym].join(" and ") + ", because SiteGiant does not have that month."; });
  }
  // The figures that are AutoCount's, and why. of = what a page takes from them: MONEY, or the units of the Buying pages (hub_figures.js, units).
  var MONEY = { all: "vouchers and fees", fresh: "fees" }, UNITS = { all: "units", fresh: "units" };
  function autocounts(f, of) { return standsIn(f, of).concat(waiting(f, of)); }
  // What stands in for figures that should be SiteGiant's and are not there: a page says these in plain sight.
  function standsIn(f, of) {
    var out = [], uses = " AutoCount's " + (of || MONEY).all;
    if (f.market && f.why === "missing") out.push("The weekly file with SiteGiant's figures was not found. Shopee and Lazada use" + uses + " until it is there.");
    if (f.market && f.why === "failed") out.push("The weekly file with SiteGiant's figures could not be loaded. Shopee and Lazada use" + uses + " until it is.");
    if (f.market && f.why === "absent") out.push("Shopee and Lazada use" + uses + ": SiteGiant's figures per item are not in the weekly file yet.");
    if (f.market && f.why === "refused") out.push("SiteGiant's figures per item could not be used, because they do not add up. Shopee and Lazada use" + uses + " until that is fixed." + (f.ref ? " Reference: " + f.ref + "." : ""));
    if (f.monthOrders) out.push(many(f.monthOrders, "order uses", "orders use") + uses + ": SiteGiant's figures do not have " + f.monthsGone.join(", ") + ".");
    if (f.lackOrders) out.push(many(f.lackOrders, "order uses", "orders use") + uses + ": " + f.lacks.join(" and ") + (f.lacks.length === 1 ? " does" : " do") + " not have " + (f.lackOrders === 1 ? "it." : "them."));
    return out;
  }
  /* faultsIn(text) -> the sentences of standsIn() in a text that was written before, such as the note of a kept version of the report: its figures had
   * those faults, whatever today's have. A new sentence there needs its line here; tests/test_hub_faults_open.py holds the two together. */
  var USES = "AutoCount's vouchers and fees", FAULTS = new RegExp(["The weekly file with SiteGiant's figures (?:was not found|could not be loaded)\\. Shopee and Lazada use " + USES + " until it is(?: there)?\\.",
    "Shopee and Lazada use " + USES + ": SiteGiant's figures per item are not in the weekly file yet\\.",
    "SiteGiant's figures per item could not be used, because they do not add up\\. Shopee and Lazada use " + USES + " until that is fixed\\.(?: Reference: [\\w-]+\\.)?",
    "[\\d,]+ orders? uses? " + USES + ": [^.]+ do(?:es)? not have [^.]+\\."].join("|"), "g");
  function faultsIn(text) { return String(text || "").match(FAULTS) || []; }
  // Orders that SiteGiant cannot have: nothing is wrong, and the new ones come by themselves.
  function waiting(f, of) {
    var w = of || MONEY;
    return (f.newOrders ? [many(f.newOrders, "new order still uses", "new orders still use") + " AutoCount's " + w.fresh + "."] : []).concat(
      f.oldOrders ? [many(f.oldOrders, "order", "orders") + " from before " + HM.monthLabel(f.first) + (f.oldOrders === 1 ? " uses" : " use") + " AutoCount's " + w.all + ": SiteGiant's figures start there."] : []);
  }
  function withoutCost(f) {
    return !f.noCost.codes.length ? [] : ["No cost in AutoCount for " + many(f.noCost.codes.length, "item", "items") + ", " + s(f.noCost.net) + " of sales: " + f.noCost.codes.slice(0, 5).join(", ") + (f.noCost.codes.length > 5 ? " and more" : "") + ". " + (f.leftOut ? "The margin of all brands leaves out " + f.leftOut.names.join(", ") + (f.leftOut.all ? "." : ", and still reads a little too high.") : "The margin of the total reads a little too high.")];
  }
  // Money of orders without an item: [the amount, the rest of the sentence after "was"].
  function noGoods(f) {
    var c = f.unbooked.charged;
    return (f.lost.orders ? [[s(f.lost.cents), "paid for " + many(f.lost.orders, "order", "orders") + " without goods, such as a lost parcel"]] : []).concat(
      c.orders ? [[s(-c.cents), "charged for " + many(c.orders, "order that came back whole", "orders that came back whole")]] : []);
  }
  function wasPaid(f, where) { return noGoods(f).map(function (x) { return x[0] + " was " + x[1] + ". It is not in " + where + "."; }); }
  // Sold and returned, but on no item: the rows show fewer returns than the platform's own file.
  function onNoItem(f) {
    var u = f.unbooked;
    return !u.orders ? [] : [many(u.orders, "order", "orders") + " came back whole and AutoCount never had " + (u.orders === 1 ? "it" : "them") + ": " + (u.units === null ? "" : many(u.units, "unit", "units") + ", ") + s(u.cents) + " sold and the same returned. No item has " + (u.orders === 1 ? "it" : "them") + ", so the units and returns in the rows are without " + (u.orders === 1 ? "it." : "them.")];
  }
  /* basis(f, compared) -> { line, lead: its first sentence, faults, rest, more } for a page whose total holds every sale (Home, Summary, the Marketplace report). f = the facts of
   * the days shown, compared = of those days and the ones they are compared with. line = its one line, more = the rest.
   * faults = the sentences of line that say what is missing or stands in for it, rest = line without them: a page keeps the first in plain sight. */
  function basis(f, compared) {
    var shop = f.shop || { line: "", more: [] }, off = shop.fault ? [shop.line] : [], on = shop.fault ? [] : shop.line || [];
    if (!f.market) return { line: shop.line, lead: "", faults: off, rest: off.length ? "" : shop.line, more: f.shop ? shop.more.concat(withoutCost(f)) : [] };
    var faults = standsIn(compared).concat(off), own = ads(f).slice(0, 1).concat(ownFiles(compared)), wait = waiting(compared);
    return { lead: ads(f)[0], line: own.concat(standsIn(compared), wait, shop.line || []).join(" "), faults: faults, rest: own.concat(wait, on).join(" "), more: [ads(f).slice(1).join(" ")].concat(compared.siteOrders || compared.fileOrders ? [HM.NOTE_RETURNS] : [], reading(f), shop.more, withoutCost(f),
      f.noItem.net ? [s(f.noItem.net) + " was sold without an item in AutoCount. It is in these figures, and in no row of Items and brands."] : [],
      wasPaid(f, "these figures"), onNoItem(f)) };
  }
  /* told(f) -> what the total of these days leaves out or rests on: [{ fault, text, more }]. fault: something is missing, or in no row and not in
   * the total: under() keeps its text in plain sight, and more (what follows from it) goes with the lines that explain. lines(f) = the same, as whole lines. */
  function lines(f) { return told(f).map(function (l) { return l.text + (l.more ? " " + l.more : ""); }); }
  function told(f) {
    var says = function (list, fault) { return list.map(function (t) { return { fault: !!fault, text: t, more: "" }; }); };
    var out = says(f.market ? [ads(f).join(" ")] : []).concat(says(read(f) ? [age(f)].filter(Boolean) : []), says(tooOld(f), true), says(ownFiles(f)), says(standsIn(f), true), says(waiting(f)),
      f.shop ? says([f.shop.line], f.shop.fault).concat(says(f.shop.more)) : [], says(withoutCost(f), true), says(onNoItem(f)));
    var off = (f.noItem.net ? [s(f.noItem.net) + " sold without an item in AutoCount"] : []).concat(noGoods(f).map(function (x) { return x.join(" "); }));
    if (f.whole) {
      if (off.length) out.push({ fault: true, text: "Not in the total: " + off.join(" and ") + ".", more: "With " + (off.length > 1 ? "them" : "that") + ", " + (f.newOrders || f.oldOrders || f.monthOrders || f.lackOrders || f.fileOrders ? "the total" : "SiteGiant's total") + " is " + s(f.whole.net) + " net sale and " + s(f.whole.profit) + " profit." +
        (f.lost.orders ? " The money paid without goods counts in the profit only." : "") + (f.unbooked.charged.orders ? " What orders that came back whole were charged counts in the profit only." : "") });
      return out;
    }
    return out.concat(says(f.noItem.net ? ["Sold without an item in AutoCount: " + s(f.noItem.net) + ". It is in no row and not in the total."] : [], true), says(wasPaid(f, "the total"), true));
  }
  // Lines that report something missing or left out: each a short line in plain sight, wherever the page puts what explains (hub_notes.js, tuck).
  function kept(list, esc) { return list.map(function (t) { return '<p class="facts" data-keep>' + esc(t) + "</p>"; }).join(""); }
  // The lines under the total, the same in both views: what is missing or left out stays open, what explains goes into the box (hub_notes.js, tuck).
  function under(f, ui) {
    var all = told(f), lead = f.market ? ads(f)[0] : "", rest = all.map(function (l) { return l.fault ? l.more : l.text; }).filter(Boolean);
    return kept(all.filter(function (l) { return l.fault; }).map(function (l) { return l.text; }), ui.esc) +
      (rest.length ? '<div class="under-total">' + rest.map(function (t, i) { return "<p>" + (i === 0 && lead ? "<strong>" + ui.esc(lead) + "</strong>" + ui.esc(t.slice(lead.length)) : ui.esc(t)) + "</p>"; }).join("") + "</div>" : "");
  }

  /* snapshot(view, itemRows or productRows, cap) -> what Ask Claude gets: the rows on screen, in dollars. At most cap items, and fewer when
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
    if (v.together) out.brands = v.together.brands.map(function (b) { return Object.assign({ brand: b.brand }, line(b), { net_sale_by_channel_sgd: named(b.by) }); }).concat([Object.assign({ brand: "Total" }, line(brandTotal(v.together.brands, v.together.total, v.facts.shared)))]);
    else out.brands_by_channel = v.parts.map(function (p) { return { channel: p.label, brands: p.brands.map(function (b) { return Object.assign({ brand: b.brand }, line(b)); }), total: line(brandTotal(p.brands, p.total, v.facts.shared)) }; });
    var whole = rows.length > 0 && !!rows[0].codes, said = rows.slice(0, cap).map(function (i) {
      var o = margins(Object.assign(whole ? { product: i.code, style_numbers: numbers(i).join(", "), sizes_and_colours: i.list.length } : { item_code: codeText(i), description: i.description }, { brand: i.brand, units: i.units, net_sale_sgd: sgd(i.net), cost_sgd: i.without ? NO : sgd(i.cost) }), i);
      MAYBE.forEach(function (k) { if (k !== "fees" && i[k]) o[(FE.KINDS[k] ? FE.KINDS[k].name.toLowerCase().replace(/ /g, "_") : k) + "_sgd"] = sgd(i[k]); });
      if (i.notBack) o.returned_not_seen_back_in_stock = i.notBack;
      if (partCost(i)) o.sales_without_cost_sgd = sgd(i.noCost);
      o.net_sale_by_channel_sgd = named(i.by);
      if (i.gift) o.free_gift = true;
      return o;
    }), left = ROOM - JSON.stringify(out).length, n = 0;
    while (n < said.length && (left -= JSON.stringify(said[n]).length + 1) >= 0) n++;
    out[whole ? "products" : "items"] = said.slice(0, n);
    out[whole ? "products_listed" : "items_listed"] = n + " of " + rows.length + " shown (" + v.items.length + " items for this month and channel)";
    return out;
  }

  /* ---- The tables. ui = the page's own small helpers: { esc, tbar, moreBtn, moreCls, shortCls, allBtn, isAll, cls, arrow,
   * seg, guide, charts: XBCharts, styles, grids and words: XBTopSellers.styles, grids and WORDS }. A table's data-box names the guide, which takes the meaning of its columns (xb_columns.js). */
  var CHARTS = { steps: "itemSteps", brands: "brands", lines: "itemLines" }, DOTS = 12, TEN = 10;      // on screen from the start; "Show all" brings the rest. lines: the best ones beside the picked one, a list for each tab, and for each channel of the brands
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
  // The margins of all brands leave out a brand without a cost in AutoCount: 100% of it would not be true. Its sales stay in the total.
  function brandTotal(list, tot, one) {
    var out = list.filter(function (b) { return b.without; }), t;
    if (!out.length) return tot;
    t = finish(list.filter(function (b) { return !b.without; }).reduce(add, rec()), one);
    return Object.assign({}, tot, { without: false, noCost: t.noCost, margin: t.margin, marginAfterFees: t.marginAfterFees, leftOut: out.map(function (b) { return b.brand; }) });
  }
  function some(names) { return names.slice(0, 3).join(", ") + (names.length > 3 ? " and " + (names.length - 3) + " more" : ""); }
  function names(all) { return all.join(", "); }
  // A brand without net sales: money went back for returns (Shopify's own count too), or nothing was ever paid for it.
  function cameBack(b) { return b.net < 0 || (b.returns || 0) + (b[DIFFERENCE] || 0) < 0; }
  /* brandChart: a dot for each of the DOTS brands that sold most, or after "Show all" for every brand with sales, sales across and margin before fees up. A press opens the brand in
   * the list above it (pickBrand). A dot's key = o.part + "|" + the brand. */
  function brandChart(v, list, tot, o, sel, ui) {
    var XC = ui.charts, sold = selling(list), side = sideOf(sel, brandList(o.part)), top = sold.slice(0, side.dots ? sold.length : DOTS), rest = sold.slice(top.length), none = list.filter(function (b) { return b.net <= 0 && (b.net || b.units || b.returns); }), out = tot.leftOut || [], says = [], open = XC.openLine(brandLines(v, sold, o.part, sel, XC), side);
    var all = out.length ? "All brands with a cost" : "All brands", line = tot.margin === null ? null : { y: tot.margin, text: all + " " + pct(tot.margin) };
    says.push("Right is more sales, up is a better margin." + (line ? " The dashed line is " + all.toLowerCase() + " together: " + pct(tot.margin) + "." : ""));
    if (out.length) says.push("No cost in AutoCount for " + some(out) + ": " + (top.some(function (b) { return b.without; }) ? "a dashed ring, and " : "") + "left out of the margin of all brands.");
    if (rest.length) says.push(many(rest.length, "smaller brand", "smaller brands") + " sold " + s(rest.reduce(function (n, b) { return n + b.net; }, 0)) + (rest.length === 1 ? " and is" : " together and are") + " in the table only.");
    [[true, "no sales are left after returns"], [false, "all of it was given away"]].forEach(function (why) {
      var these = none.filter(function (b) { return cameBack(b) === why[0]; });
      if (these.length) says.push("In the table only, because " + why[1] + ": " + (side.dots ? names : some)(these.map(function (b) { return b.brand; })) + ".");
    });
    var items = top.map(function (b) {
      return { key: o.part + "|" + b.brand, name: b.brand, open: b.brand === open, x: b.net / 100, y: b.margin, c: "one", loss: b.margin < 0, none: b.without ? "no cost" : "", value: pct(b.margin) + (b.margin < 0 ? " (loss)" : ""),
        tip: [b.without ? "No cost in AutoCount" : pct(b.margin) + " margin before fees", b.brand + ", " + v.label, "Net sale " + s(b.net), "Press for its products"] };
    });
    return says.map(function (t) { return '<p class="facts">' + ui.esc(t) + "</p>"; }).join("") + XC.dots({ id: CHARTS.brands, label: "Sales and margin by brand, " + o.where, items: items, xName: "Net sale, each step ten times the one before", yName: "Margin before fees", xAxis: function (d) { return XC.money(d * 100); }, yAxis: function (y) { return Math.round(y * 100) + "%"; }, line: line });
  }
  // ---- Side by side (XBCharts.beside): the TEN that sold most, and all of the picked one. sel.sides holds what is open in each list.
  function sideIn(sides, list) { return sides[list] = sides[list] || {}; }
  function sideOf(sel, list) { return sideIn(sel.sides || {}, list); }
  function lineId(list) { return CHARTS.lines + ":" + list; }
  function brandList(part) { return "brands" + (part ? "-" + part.toLowerCase() : ""); }
  // A press on a dot -> the list its brand is opened in. A brand after the first TEN gets a line under them.
  function pickBrand(sides, key) {
    var at = key.indexOf("|"), list = brandList(key.slice(0, at));
    var was = sideIn(sides, list);
    sides[list] = { line: key.slice(at + 1), extra: key.slice(at + 1), over: true, shown: was.shown, dots: was.dots };     // a dot was pressed: in a narrow window its brand opens over the page
    return lineId(list);
  }
  function selling(list, k) { k = k || "net"; return list.filter(function (t) { return t[k] > 0; }).sort(function (a, b) { return b[k] - a[k] || b.net - a.net || (nameOf(a) < nameOf(b) ? -1 : 1); }); }
  function nameOf(t) { return t.code || t.brand; }
  function sold(t, k) { return k === "units" ? units(t.units) + (t.units === 1 ? " unit" : " units") : s(t.net); }
  function marginOf(t) { return t.without ? "no cost" : pct(t.margin); }
  function stockOf(t) { return t.list ? t.of.productStock : t.of.stock; }
  function inStock(n) { return typeof n === "number" ? n.toLocaleString("en-SG") : null; }
  function about(t) {
    var market = t.fees === null ? "" : s(-t.fees) + " of Shopee and Lazada fees, " + (t.without ? "" : pct(t.marginAfterFees) + " margin after them");
    return [[s(t.net), t.without ? "no cost in AutoCount" : pct(t.margin) + " margin before fees"].join(", "), market.replace(/, $/, "")];
  }
  function big(t, stock) { return { value: sold(t, "units"), sub: inStock(stock) === null ? "" : inStock(stock) + " in stock", bad: inStock(stock) !== null && stock <= 0 }; }
  // What one amount goes to: cost, fees, and what is left of it. A loss has no part of its own: the mark says where the net sale ends.
  function goes(t, ui) {
    var fees = -(t.fees || 0), left = t.net - t.cost - fees, share = t.fees === null ? t.margin : t.marginAfterFees, says = t.net > 0 ? "" : cameBack(t) ? "No sales are left after returns." : "All of it was given away.";
    var none = { name: "Shopee and Lazada fees", v: 0, text: "none here" }, fee = t.fees === null ? none : { name: "Shopee and Lazada fees", short: "Fees", v: fees, c: "fees", text: s(fees) };
    var parts = t.without ? [fee, { name: "Cost and what is left", v: Math.max(0, t.net - fees), text: "not known: no cost in AutoCount" }]
      : [{ name: "Cost", v: t.cost, c: "cost", text: s(t.cost) }, fee, left < 0 ? { name: "Loss", v: 0, loss: true, text: s(left) + (share === null ? "" : ", " + pct(share)) } : { name: "Left", v: left, c: "left", text: s(left) + (share === null ? "" : ", " + pct(share)) }];
    if (says) parts.forEach(function (p) { p.v = 0; });
    return "<p><strong>" + (says ? s(t.net) + " net sale" : "Where the " + s(t.net) + " goes") + '</strong> <span class="muted small">' + (says || "net sale, without GST") + "</span></p>" + ui.charts.split({ items: parts, over: left < 0 && !t.without && !says ? { at: t.net, text: "Net sale" } : null }) + (partCost(t) ? '<p class="small">' + ui.esc("AutoCount has " + partCost(t) + ".") + "</p>" : "");
  }
  // A product or an item, opened: where its money goes, its colours and sizes, and behind a press each figure, the steps and its orders.
  function detail(v, i, part, sel, list, ui) {
    var XC = ui.charts, id = lineId(list), side = sideOf(sel, list), notes = [i.gift ? "free gift" : "", back(i)].filter(Boolean).join(" \u00b7 "), orders = v.orders(i, sel.order, ui, part);
    return '<p class="small muted">' + ui.esc((i.list ? numbers(i).concat(many(i.list.length, "size or colour", "sizes and colours")) : [i.description]).concat(notes || []).filter(Boolean).join(" \u00b7 ")) + "</p>" + goes(i, ui) + ui.grids(ui.styles(i.list || [i]), XC) + '<div class="xbc-folds">' +
      (i.list ? XC.fold(id, side, "figures", "Every figure, by size and colour", function () { return sizeTable(i, ui); }) : "") + XC.fold(id, side, "steps", "Each step from price to margin", function () { return stepsOf(v, i, ui); }) +
      (orders ? XC.fold(id, side, "orders", "Its orders", function () { return orders; }) : "") + "</div>";
  }
  // Products or items as lines: { items, says, more: the buttons that show more of them }, by units when the table is sorted by them, else by net sale.
  function itemLines(v, rows, sel, whole, XC) {
    var k = sel.sort === "units" ? "units" : "net", all = selling(rows, k), side = sideOf(sel, sel.tab), words = whole ? "products" : "items", top = all.slice(0, Math.max(TEN, side.shown || 0)), sum = function (l) { return l.reduce(function (n, t) { return n + t[k]; }, 0); }, by = k === "units" ? "units" : "net sale";
    return { more: XC.more(lineId(sel.tab), all.length, side, TEN, words), items: XC.part(all.map(function (t) { return { key: t.key || t.code, of: t }; }), side, TEN).map(function (x) { var t = x.of; return { key: x.key, name: whole ? t.code : t.description || t.code, v: t[k], value: sold(t, k) }; }),
      says: (top.length < all.length ? "The first " + top.length + " of " : "") + many(all.length, whole ? "product" : "item", words) + " by " + by + (sum(top) <= sum(rows) ? ": " + Math.round(sum(top) / sum(rows) * 100) + "% of all " + (k === "units" ? "units" : "net sales") + " here." : ".") + (rows.length > all.length ? " " + many(rows.length - all.length, "more without sales is", "more without sales are") + " in the table only." : "") };
  }
  function itemsBeside(v, rows, chart, sel, ui) {
    var list = sel.tab;
    return ui.charts.beside({ id: lineId(list), label: "Best " + (list === "products" ? "products" : "items"), items: chart.items, more: chart.more, side: sideOf(sel, list), stack: true, panel: function (key) {
      var t = rows.filter(function (x) { return (x.key || x.code) === key; })[0];
      return { title: t.list ? t.code : t.description || t.code, about: [[t.list ? "" : codeText(t), t.brand, t.of.category].filter(Boolean).join(" \u00b7 ")].concat(about(t)), big: big(t, stockOf(t)), html: detail(v, t, null, sel, list, ui) };
    } });
  }
  // The items of one brand on one channel (part "": all), as whole products with the figures of that channel only.
  function brandProducts(v, brand, part) {
    return products(v.items.filter(function (i) { return i.brand === brand && (!part || i.by[part]); }).map(function (i) { var by = {}; if (part) by[part] = i.by[part]; return part ? Object.assign({}, i, i.by[part], { by: by }) : i; }), v.facts.shared);
  }
  function brandLines(v, all, part, sel, XC) {
    return XC.part(all.map(function (b) { return { key: b.brand, of: b }; }), sideOf(sel, brandList(part)), TEN).map(function (x) { var b = x.of; return { key: b.brand, name: b.brand, note: many(brandProducts(v, b.brand, part).length, "product", "products"), v: b.net, value: s(b.net) }; });
  }
  function moreBrands(all, o, sel, ui) { var list = brandList(o.part); return ui.charts.more(lineId(list), all.length, sideOf(sel, list), TEN, "brands"); }
  function brandsBeside(v, all, o, sel, ui) {
    var list = brandList(o.part), part = v.parts.filter(function (p) { return p.key === o.part; })[0] || null, side = sideOf(sel, list), top = all.slice(0, Math.max(TEN, side.shown || 0)), sum = function (l) { return l.reduce(function (n, b) { return n + b.net; }, 0); };
    return '<p class="say">' + (top.length < all.length ? "The first " + top.length + " of " : "") + many(all.length, "brand", "brands") + " by net sale: " + Math.round(sum(top) / sum(all) * 100) + "% of these brands' net sales.</p>" + ui.charts.beside({ id: lineId(list), label: "Best brands, " + o.where, items: brandLines(v, all, o.part, sel, ui.charts), more: moreBrands(all, o, sel, ui), side: side, panel: function (key) {
      var b = all.filter(function (x) { return x.brand === key; })[0], own = brandProducts(v, key, o.part);
      return { title: key, big: big(b), about: about(b).concat(v.compare && b.prev !== null && b.change !== null ? (b.change >= 0 ? "Up " : "Down ") + pct(Math.abs(b.change)) + " against " + v.compare.label + ", " + s(b.prev) : []),
        best: { label: "Best products of " + key, word: "products", items: own.slice().sort(function (x, y) { return y.net - x.net || (x.code < y.code ? -1 : 1); }).map(function (t) {
          var stock = inStock(stockOf(t));
          return { key: t.key, name: t.code, note: t.of.category, v: t.net, value: s(t.net), sub: sold(t, "units") + ", " + marginOf(t), extra: { value: stock === null ? "n/a" : stock, sub: "in stock", bad: stock !== null && stockOf(t) <= 0 } };
        }), detail: function (k) { return detail(v, own.filter(function (t) { return t.key === k; })[0], part, sel, list, ui); } },
        foot: '<button type="button" class="xbc-link" data-ibrand="' + ui.esc(key) + '">See all its products</button>' };
    } });
  }
  function brandTable(v, rows, tot, o, sel, ui) {
    tot = brandTotal(rows, tot, v.facts.shared);
    var all = selling(rows), drawn = all.length > 0 && ui.charts.view(CHARTS.brands) === "chart", more = o.fees ? ui.moreBtn("brands") : "";
    var c = v.compare, fees = o.fees, x = o.feesLater ? " x" : "";
    function cells(b) {
      return num(ui, b.units, units(b.units)) + num(ui, b.net, money(b.net)) +
        (c ? '<td class="n">' + (b.prev === null ? "none" : money(b.prev)) + '</td><td class="n">' + (b.prev === null ? "n/a" : ui.arrow(b.change)) + "</td>" : "") +
        num(ui, b.margin, shown(b, "margin", "pct"), fees && !o.feesLater ? " x" : "") + (fees ? num(ui, b.fees, shown(b, "fees"), " x") + num(ui, b.marginAfterFees, shown(b, "marginAfterFees", "pct"), x) : "");
    }
    var head = '<th>Brand</th><th class="n">Units</th><th class="n">Net sale</th>' + (c ? '<th class="n">' + ui.esc(c.label) + '</th><th class="n">Change</th>' : "") +
      '<th class="n' + (fees && !o.feesLater ? " x" : "") + '">Margin before fees</th>' + (fees ? '<th class="n x">All fees</th><th class="n' + x + '">Margin after fees</th>' : "");
    var span = 4 + (c ? 2 : 0) + (fees ? 2 : 0);
    return "<div>" + ui.tbar(o.title, (drawn ? moreBrands(all, o, sel, ui) : more) + (all.length ? ui.charts.viewSwitch(CHARTS.brands) : "")) + (drawn ? brandsBeside(v, all, o, sel, ui) + ui.tbar("", "") : "") + '<div class="scroll cx' + ui.moreCls("brands") + (drawn ? ui.charts.away(CHARTS.brands) : "") + '"><table id="' + ui.esc(o.id) + '" class="pin1"' + BOX + ' data-tkey="' + ui.esc(o.id) + '" data-ttitle="' + ui.esc(o.sheet) + '"><thead><tr>' + head + "</tr></thead><tbody>" +
      (rows.length ? rows.map(function (b) { return "<tr><td>" + ui.esc(b.brand) + "</td>" + cells(b) + "</tr>"; }).join("") + '<tr class="total"><td>All brands' + (tot.leftOut ? '<div class="small muted">margins without ' + ui.esc(some(tot.leftOut)) + ": no cost</div>" : "") + "</td>" + cells(tot) + "</tr>"
        : '<tr><td colspan="' + span + '" class="empty">Nothing sold on ' + ui.esc(o.where) + " this month.</td></tr>") + "</tbody></table></div>" + (drawn ? '<div class="split"><div class="tbar xb-title"><h3>Sales and margin by brand' + (o.part ? ", " + ui.esc(o.title) : "") + '</h3><div class="tbar-r">' + ui.charts.fewer(lineId(brandList(o.part)), all.length, !!sideOf(sel, brandList(o.part)).dots, DOTS, "brands") + "</div></div>" + brandChart(v, rows, tot, o, sel, ui) + "</div>" : "") + "</div>";
  }
  function byChannelTable(v, ui) {
    var ps = v.parts.filter(function (p) { return p.brands.length; }), t = v.together;
    return '<div class="split">' + ui.tbar("Net sale by channel", "") + '<div class="scroll"><table id="brandsByChannel" class="pin1"' + BOX + ' data-ttitle="Brands by channel, ' + ui.esc(v.label) + '"><thead><tr><th>Brand</th>' + ps.map(function (p) { return '<th class="n">' + ui.esc(p.label) + "</th>"; }).join("") + '<th class="n">Total</th></tr></thead><tbody>' +
      t.brands.filter(function (b) { return b.net || b.units; }).map(function (b) { return "<tr><td>" + ui.esc(b.brand) + "</td>" + ps.map(function (p) { var n = b.by[p.key]; return n ? num(ui, n, money(n)) : '<td class="n z">0.00</td>'; }).join("") + num(ui, b.net, "<strong>" + money(b.net) + "</strong>") + "</tr>"; }).join("") +
      '<tr class="total"><td>All brands</td>' + ps.map(function (p) { return num(ui, p.total.net, money(p.total.net)); }).join("") + num(ui, t.total.net, money(t.total.net)) + "</tr></tbody></table></div></div>";
  }
  function numbers(p) { var out = []; p.list.forEach(function (i) { if (i.of.styleCode && out.indexOf(i.of.styleCode) < 0) out.push(i.of.styleCode); }); return out; }
  // Products or items: one row for each, every step from price to margin. [key, title, kind, kept on a phone]
  var COLUMNS = [["code", "Item", "item", 1], ["units", "Units", "units", 1], ["price", "Price"], ["returns", "Returns"], ["discounts", "Discounts"], [DIFFERENCE, "Shopify difference"], ["net", "Net sale", "", 1], ["cost", "Cost"], ["margin", "Margin before fees", "pct"]]
    .concat(FEE_COLUMNS, [["fees", "All fees"], ["profitAfterFees", "Profit", "", 1], ["marginAfterFees", "Margin after fees", "pct", 1]]);
  // A figure that no channel here has gets no column. Where nothing has fees, the margin after them is the one before.
  function itemColumns(v) {
    var market = v.parts.some(function (p) { return p.marketplace; });
    return COLUMNS.filter(function (c) { return (MAYBE.indexOf(c[0]) < 0 && c[0] !== "profitAfterFees") || v.items.some(function (i) { return i[c[0]] !== null; }); }).filter(function (c) { return market || c[0] !== "marginAfterFees"; })
      .map(function (c) { return market ? c : c.slice(0, 3).concat([1]); });
  }
  function itemTable(v, sel, ui) {
    var whole = sel.tab === "products", its = itemRows(v, sel), list = whole ? ordered(products(its, v.facts.shared), sel) : its, all = whole ? products(v.items, v.facts.shared).length : v.items.length, alone = whole ? list.filter(function (p) { return p.of.alone; }).length : 0, cols = itemColumns(v), key = sel.sort || "net", dir = sel.dir || -1, sum = finish(list.reduce(add, rec()), v.facts.shared), more = cols.some(function (c) { return !c[3]; });
    function cells(i, first) {
      return cols.map(function (c) { return c[2] === "item" ? first : step(ui, i, c[0], c[2], c[3] ? "" : " px"); }).join("");
    }
    var chart = itemLines(v, list, sel, whole, ui.charts), drawn = chart.items.length > 0 && ui.charts.view(CHARTS.lines) === "chart";
    function row(i, n) {
      var id = whole ? i.key : i.code, on = !drawn && sel.open === id, note = [i.gift ? "free gift" : "", back(i), partCost(i)].filter(Boolean).join(" \u00b7 ");
      return '<tr class="item' + (n >= LONG ? " older" : "") + '" data-openi="' + ui.esc(id) + '" tabindex="0" aria-expanded="' + on + '">' + cells(i, '<td data-raw><span class="tw" data-xskip>' + (on ? "\u25be" : "\u25b8") + "</span> " + ui.esc(codeText(i)) + '<div class="muted small">' + (whole ? '<span data-xsub="Brand">' + ui.esc(i.brand) + "</span>" + (numbers(i).length ? ' \u00b7 <span data-xsub="Style number">' + ui.esc(some(numbers(i))) + "</span>" : "") + ' \u00b7 <span data-xsub="Sizes and colours" data-xnum>' + i.list.length + '</span><span data-xskip> ' + (i.list.length === 1 ? "size or colour" : "sizes and colours") + "</span>"
          : '<span data-xsub="Description">' + ui.esc(i.description) + '</span> \u00b7 <span data-xsub="Brand">' + ui.esc(i.brand) + "</span>") + "</div>" +
        (note ? '<div class="small">' + ui.esc(note) + "</div>" : "") + "</td>") + "</tr>" + (on ? wide(cols.length, itemPanel(v, i, sel, ui), n >= LONG ? " older" : "") : "");
    }
    return '<p class="facts">' + list.length.toLocaleString("en-SG") + " of " + many(all, whole ? "product" : "item", whole ? "products" : "items") + (whole ? ". " + ui.words.whole : ".") + " Press one for its sizes, steps and orders.</p>" + (drawn ? '<p class="facts">' + ui.words.sizes + "</p>" : "") + (alone ? '<p class="facts">' + ui.words.alone(alone) + "</p>" : "") +
      ui.tbar(whole ? "Products" : "Single items", (drawn ? chart.more : (list.length > LONG ? ui.allBtn("items", list.length, whole ? "products" : "items") : "") + (more ? '<span class="phone">' + ui.moreBtn("itemSteps") + "</span>" : "")) + (chart.items.length ? ui.charts.viewSwitch(CHARTS.lines) : "")) +
      (drawn ? '<p class="say">' + chart.says + "</p>" + itemsBeside(v, list, chart, sel, ui) : "") +
      '<div class="scroll cx' + ui.moreCls("itemSteps") + ui.shortCls("items") + (drawn ? ui.charts.away(CHARTS.lines) : "") + '"><table id="items" class="pin1 full"' + BOX + ' data-ttitle="' + (whole ? "Products" : "Items") + " on " + ui.esc(v.channelLabel) + ", " + ui.esc(v.label) + '"><thead><tr>' + cols.map(function (c) {
        var on = key === c[0];
        return '<th class="sort' + (c[2] === "item" ? "" : " n") + (c[3] ? "" : " px") + '" data-key="' + ui.esc(c[0]) + '" tabindex="0" aria-sort="' + (on ? (dir < 0 ? "descending" : "ascending") : "none") + '">' + ui.esc(whole && c[2] === "item" ? "Product" : c[1]) + (on ? (dir < 0 ? " \u2193" : " \u2191") : "") + "</th>";
      }).join("") + "</tr></thead><tbody>" + (list.length ? list.map(row).join("") + '<tr class="total">' + cells(sum, "<td>Total</td>") + "</tr>" : '<tr><td colspan="' + cols.length + '" class="empty">No ' + (whole ? "product" : "item") + ' matches.</td></tr>') + "</tbody></table></div>";
  }

  // ---- Press an item: its steps for each channel, and its orders. Press an order: its card. Both views use these.
  // A row across the whole table that stays in view when the table scrolls sideways. Excel leaves it out (class empty).
  function wide(n, html, cls) { return '<tr class="opened' + (cls || "") + '"><td colspan="' + n + '" class="empty"><div class="inrow">' + html + "</div></td></tr>"; }
  function table(key, title, cls, away) { return '<div class="scroll' + (away || "") + '"><table class="in ' + (cls || "") + '" data-dressed data-noexport data-tkey="' + key + '"' + (title ? ' aria-label="' + title + '"' : "") + ">"; }
  var STEPS = [["units", "Units", "units"], ["price", "Price"], ["discounts", "Discounts"], ["returns", "Returns"], [DIFFERENCE, "Shopify difference"], ["net", "Net sale", "", 1]]
    .concat(FEE_COLUMNS, [["fees", "All fees", "", 1], ["cost", "Cost"], ["profitAfterFees", "Profit", "", 1], ["margin", "Margin before fees", "pct"], ["marginAfterFees", "Margin after fees", "pct", 1]]);
  function minus(t, k) { return k === "cost" && t.cost ? Object.assign({}, t, { cost: -t.cost }) : t; }      // the cost is taken off here, as every other step
  /* The steps of an item or a product, as bars for the total of its channels or as a table with every channel. Each slice starts where
   * the one before ended; the tip has the channels. Without a price (a channel that has none) the bars start at the net sale. */
  function stepBars(cols, XC) {
    var t = cols[cols.length - 1].sum, own = cols.length > 1 ? cols.slice(0, -1) : [], at = 0, out = [];
    var tip = function (k, name, v) { return own.length < 2 ? undefined : [money(v), name].concat(own.filter(function (c) { return c.sum[k] !== null && !(k === "cost" && c.sum.without); }).map(function (c) { return c.label + " " + money(k === "cost" ? -c.sum[k] : c.sum[k]); })); };
    var share = function (v) { return t.net > 0 ? pct(Math.abs(v) / t.net) + " of net sale" : ""; };
    var stand = function (k, name, last) { at = t[k]; out.push({ key: k, name: name, total: last, segs: [{ v: at, c: "one" }], value: money(at), sub: at < 0 ? "Loss" : share(at), tip: tip(k, name, at) }); };
    var off = function (k, name, v) { if (!v) return; out.push({ key: k, name: name, from: at, segs: [{ v: v, c: "other" }], value: money(v), sub: share(v), tip: tip(k, name, v) }); at += v; };
    var lead = ["discounts", "returns", DIFFERENCE];
    if (t.price !== null && lead.reduce(function (n, k) { return n + (t[k] || 0); }, t.price) === t.net) {
      stand("price", "Price"); lead.forEach(function (k) { off(k, COLUMNS.filter(function (c) { return c[0] === k; })[0][1], t[k]); });
    }
    stand("net", "Net sale");
    if (FEE_COLUMNS.reduce(function (n, c) { return n + (t[c[0]] || 0); }, 0) === (t.fees || 0)) FEE_COLUMNS.forEach(function (c) { off(c[0], c[1], t[c[0]]); });
    else off("fees", "All fees", t.fees);
    if (t.without) out.push({ key: "cost", name: "Cost", none: "No cost in AutoCount", segs: [], value: "No figure" }, { key: "profitAfterFees", name: "Profit", total: true, none: "Not known without a cost", segs: [], value: "No figure" });
    else { off("cost", "Cost", -t.cost); at = t.net - t.cost + (t.fees || 0); out.push({ key: "profitAfterFees", name: "Profit", total: true, segs: [{ v: at, c: "one" }], value: money(at), sub: at < 0 ? "Loss" : share(at), tip: tip("profitAfterFees", "Profit", at) }); }
    return XC.rows({ id: CHARTS.steps, label: "From price to margin", items: out }) + XC.legend([{ c: "one", text: "What is left" }, { c: "other", text: "What comes off" }]);
  }
  function steps(cols, ui) {
    if (!cols.length) return "";
    var XC = ui.charts, drawn = XC.view(CHARTS.steps) === "chart";
    return '<div class="tbar xb-title"><h4>From price to margin, S$ without GST</h4><div class="tbar-r">' + XC.viewSwitch(CHARTS.steps) + "</div></div>" + (drawn ? stepBars(cols, XC) : "") + stepTable(cols, ui, XC.away(CHARTS.steps));
  }
  function stepTable(cols, ui, away) {
    var list = STEPS.filter(function (s) { return cols.some(function (c) { return c.sum[s[0]] !== null || (s[0] === "cost" && c.sum.without); }); });
    return table("itemSteps", "From price to margin", "", away) + '<thead><tr><th data-nosort></th>' + cols.map(function (c) { return '<th class="n" data-nosort>' + ui.esc(c.label) + "</th>"; }).join("") + "</tr></thead><tbody>" + list.map(function (s) {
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
    return '<div class="tbar xb-title"><h4>Orders</h4><div class="tbar-r">' + (list.length > LATEST ? ui.allBtn(id, list.length, "orders") : "") + "</div></div>" + says + table("itemOrders", "Orders") + '<thead><tr><th class="px" data-nosort>Day</th><th data-nosort>Order</th><th class="n px" data-nosort>Units</th><th class="n" data-nosort>Net sale</th><th class="n" data-nosort>Profit</th><th class="n" data-nosort>Margin ' + (fees ? "after" : "before") + ' fees</th></tr></thead><tbody>' +
      list.slice(0, all ? list.length : LATEST).map(function (t) {
        var x = other(r, t.order) || sh.orders[t.order], day = dayText(HM.dayIso(t.day)), on = String(o.order) === String(t.order);
        finish(t, true);
        return '<tr class="ord" data-order="' + t.order + '" tabindex="0" aria-expanded="' + on + '"><td class="px">' + ui.esc(day) + '</td><td data-raw><span class="tw">' + (on ? "\u25be" : "\u25b8") + "</span> " + ui.esc(x.number) + '<div class="muted small">' + ui.esc(x.platform || x.label) + '<span class="phone"> \u00b7 ' + ui.esc(day) + "</span>" + (back(t) ? " \u00b7 " + ui.esc(back(t)) : "") + "</div></td>" +
          num(ui, t.units, shown(t, "units", "units"), " px") + num(ui, t.net, shown(t, "net")) + num(ui, t.profitAfterFees, shown(t, "profitAfterFees")) + num(ui, t.marginAfterFees, shown(t, "marginAfterFees", "pct")) + "</tr>" + (on ? wide(6, orderCard(r, sh, t.order, ui, o)) : "");
      }).join("") + "</tbody></table></div>";
  }
  /* panel(rows, shared, { codes, from, to, keep, id, order, channels }, ui) -> { steps, orders, wide(columns, html): the row they
   * stand in, goes: where its money goes } of one product, for Top sellers. channels = channels(). */
  function panel(r, sh, o, ui) {
    var want = {};
    o.codes.forEach(function (c) { want[keyOf(c)] = 1; });
    var mine = r.list.filter(function (x) { return want[x.key] && x.day >= o.from && x.day <= o.to && o.keep(x); });
    var cols = o.channels.map(function (c) {
      var list = mine.filter(function (x) { return x.part === c.value; });
      return { label: c.label, sum: list.length ? finish(list.reduce(add, rec()), r.shared) : null };
    });
    cols = withTotal(cols, r.shared);
    return { goes: cols.length ? goes(cols[cols.length - 1].sum, ui) : "", steps: steps(cols, ui), orders: ordersOf(r, sh, o, ui), wide: wide };
  }
  /* fileParts(rows, shared, { codes: the items in the table, or null for all, from, to, keep, picked }) -> what goes into the
   * Excel file with a table of Top sellers or Items and brands: { notes: the lines under its total, orders: the orders behind
   * its items, one row for an item of an order (of a document, off Shopee and Lazada), as a table for XBHubTables.sheet, or null }. */
  var ORDER_COLUMNS = [["units", "Units", "units"], ["price", "Price"], ["discounts", "Discounts"], ["returns", "Returns"], [DIFFERENCE, "Shopify difference"], ["net", "Net sale"]]
    .concat(FEE_COLUMNS, [["fees", "All fees"], ["cost", "Cost"], ["profitAfterFees", "Profit"], ["marginAfterFees", "Margin after fees", "pct"]]);
  function fileParts(r, sh, o) {
    var want = null, notes = lines(Object.assign(facts(r, sh, o), { leftOut: o.leftOut || null }));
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
    return fileParts(r, sh, { from: v.from, to: v.to, leftOut: items ? null : leftOut(v, one), codes: items ? [].concat.apply([], itemRows(v, sel).map(codesOf)) : null, picked: items && !!(sel.brand || String(sel.query || "").trim()),
      market: one ? one.marketplace : v.facts.market, keep: function (x) { return one ? x.part === one.key : keys[x.part] === 1; } });
  }
  function stepsOf(v, i, ui) { return steps(withTotal(v.parts.map(function (p) { return { label: p.label, sum: i.by[p.key] || null }; }), v.facts.shared), ui); }
  function itemPanel(v, i, sel, ui) {
    return stepsOf(v, i, ui) + (i.list ? sizeTable(i, ui) : "") + v.orders(i, sel.order, ui);
  }
  // The sizes and colours of a product, under the name of their style when there is more than one. They add up to its line.
  function sizeTable(p, ui) {
    var styles = ui.styles(p.list), after = p.fees !== null;
    return "<h4>" + (styles.length > 1 ? "Styles, sizes and colours" : "Sizes and colours") + "</h4>" + table("itemSizes", "Sizes and colours") + '<thead><tr><th data-nosort>Size or colour</th><th class="n" data-nosort>Units</th><th class="n" data-nosort>Net sale</th><th class="n px" data-nosort>Profit</th><th class="n" data-nosort>Margin ' + (after ? "after" : "before") + " fees</th></tr></thead><tbody>" + styles.map(function (st) {
      return (styles.length > 1 ? '<tr class="book"><td colspan="5" data-raw>' + ui.esc(st.title) + ' <span class="muted small">' + many(st.units, "unit", "units") + "</span></td></tr>" : "") + ordered(st.list, { sort: "units" }).map(function (i) {
        var name = [i.of.colour, i.of.size].filter(Boolean).join(" \u00b7 ");
        return "<tr><td data-raw>" + ui.esc(name || i.description || i.code) + '<div class="muted small">' + ui.esc(codeText(i)) + "</div></td>" + step(ui, i, "units", "units") + step(ui, i, "net") + step(ui, i, "profitAfterFees", "", " px") + step(ui, i, after ? "marginAfterFees" : "margin", "pct") + "</tr>";
      }).join("");
    }).join("") + "</tbody></table></div>";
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
  var BUNDLE = { exact: "Each item's own", open: "By price, our split: the report does not split it", "item unknown": "By price, our split: the returned item is not known" }, OURS = "By net sale, our split";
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
    var o = sh.orders[n], f = order(r, sh, n), many = f.lines.length > 1, site = o.source !== "AutoCount", from = o.source, cols = f.lines.concat(many ? [f.total] : []), says = [];
    if (!site) says.push((o.gap === "before" ? "SiteGiant's figures start in " + HM.monthLabel(sh.first) : o.gap === "month" ? "SiteGiant's figures do not have " + monthOf(o) : o.gap === "file" ? o.lacks.charAt(0).toUpperCase() + o.lacks.slice(1) + " does not have this order" : "SiteGiant has no amounts for this order yet") + ", so the vouchers and fees are AutoCount's.");
    if (o.cameBack) says.push("Sold and came back whole: " + (o.cameBack.units === null ? "" : units(o.cameBack.units) + (o.cameBack.units === 1 ? " unit, " : " units, ")) + "S$" + HM.formatCents(o.cameBack.cents) + " with GST, and the same went back." + (o.payout ? " " + o.platform + " charged S$" + HM.formatCents(-o.payout) + " with GST for it." : ""));
    else if (!o.lines.length) says.push(o.payout ? "Paid S$" + HM.formatCents(o.payout) + " with GST, without goods. It is in no item." : "Cancelled, without money.");
    if (o.note) says.push(o.note);
    if (partCost(f.total)) says.push("AutoCount has no cost for one or more of these items, so the order's margin reads too high.");
    if (o.docs.length) says.push("AutoCount: " + o.docs.map(function (d) { return d.number + (d.credit ? " (credit note)" : "") + ", " + dayText(d.day); }).join("; ") + ".");
    return card("Order " + o.number, o.platform + " \u00b7 " + dayText(o.day), says, f, ui, function (line, book) {
    if (site) {
      var gst = o.lines.map(function (l) { return l.gst; }), all = gst.reduce(function (t, g) { Object.keys(g).forEach(function (k) { t[k] = (t[k] || 0) + g[k]; }); return t; }, {}), split = !many ? from : o.split === "open" || o.split === "item unknown" ? OURS : "By net sale";
      var of = function (fn) { return (many ? gst.concat([all]) : gst).map(fn); }, net = function (g) { return g.price + g.discounts + g.returns; }, fees = function (g) { return FEES.reduce(function (t, k) { return t + g[k]; }, 0); }, fee = function (k) { return of(function (g) { return -g[k] || 0; }); };
      book("With GST, as " + from + " shows it");
      line("Price", of(function (g) { return g.price; }), "AutoCount invoice", "plain");
      line("Bundles and vouchers", of(function (g) { return g.discounts; }), many ? BUNDLE[o.split] || (o.split === "one" ? from : o.split) : from);
      line("Returns", of(function (g) { return g.returns; }), !many ? from : o.split === "item unknown" ? BUNDLE[o.split] : "The returned item");
      line("Net sale", of(net), from, "key");
      FEES.forEach(function (k) { line(FE.KINDS[k].name, fee(k), !many ? from : k === "shipping" ? "Per piece, our split" : k === "affiliate" || k === "other" ? OURS : split); });
      line("Payout", of(function (g) { return net(g) - fees(g); }), (from === "SiteGiant" ? "SiteGiant's payout" : "Payout in " + from) + (o.notInPayout ? " is " + HM.formatCents(o.payout) : ""), "key");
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
      if (o.source === "AutoCount") return;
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

  /* html(view, { tab: one of TABS, query, brand, sort, dir, open: a product's key or an item code, order: the order that is open,
   * sides: {} to start with, what is open side by side, kept by the page },
   * ui) -> the whole view. The guide stands closed at the top. */
  var TABS = [["products", "Products"], ["items", "Single items"], ["brands", "Brands"]];     // the first one is on the page as it opens
  function html(v, sel, ui) {
    var tab = TABS.some(function (t) { return t[0] === sel.tab; }) ? sel.tab : TABS[0][0], facts = v.facts, picked = tab !== "brands" && (sel.brand || String(sel.query || "").trim()), body;
    if (tab !== "brands") body = itemTable(v, Object.assign({}, sel, { tab: tab }), ui);
    else if (v.together) body = brandTable(v, v.together.brands, v.together.total, { id: "brandsAll", title: "All channels together", sheet: "Brands, " + v.label, where: "any channel", fees: v.hasFeed, feesLater: true, part: "" }, sel, ui) + byChannelTable(v, ui);
    else {
      body = v.parts.map(function (p) { return brandTable(v, p.brands, p.total, { id: "brands-" + p.key.toLowerCase(), title: p.label, sheet: "Brands on " + p.label + ", " + v.label, where: p.label, fees: p.marketplace, part: p.key }, sel, ui); });
      body = body.length > 1 ? '<div class="pair">' + body.join("") + "</div>" : body[0];
    }
    if (tab === "brands") facts = Object.assign({}, facts, { leftOut: leftOut(v, null) });
    if (picked) facts = Object.assign({}, facts, { whole: null });
    return '<div class="panel-head"><div><h2>Items and brands, ' + ui.esc(v.label) + " \u00b7 " + ui.esc(v.channelLabel) + '</h2></div><div class="picks">' + ui.seg("data-itab", TABS, tab, "Show") + "</div></div>" +
      noted(v, tab).map(function (n) { return n.fault ? kept([n.text], ui.esc) : '<p class="facts">' + ui.esc(n.text) + "</p>"; }).join("") + '<div data-ipanel="' + tab + '">' + body + under(facts, ui) + "</div>" + ui.guide();
  }
  // The brands without a cost, which the tables of brands leave out of their margins; all: no item of another brand is without one.
  // one = the table of one channel, null for what the page shows.
  function leftOut(v, one) {
    var names = [], no = {};
    (one ? [one] : v.together ? [v.together] : v.parts).forEach(function (t) { t.brands.forEach(function (b) { if (b.without && names.indexOf(b.brand) < 0) names.push(b.brand); }); });
    v.items.forEach(function (i) { var t = one ? i.by[one.key] : i; if (t && t.noCost > 0 && names.indexOf(i.brand) < 0) no[i.code] = 1; });
    return names.length ? { names: names, all: !Object.keys(no).length } : null;
  }

  return { ALL: ALL, BOTH: BOTH, NO_BRAND: NO_BRAND, channels: channels, view: view, rows: rows, catalogue: catalogue, itemRows: itemRows, productRows: productRows, TABS: TABS, CHARTS: CHARTS, sideIn: sideIn, pickBrand: pickBrand, brandNames: brandNames, notes: notes, facts: facts, reading: reading, ownFiles: ownFiles, standsIn: standsIn, faultsIn: faultsIn, kept: kept, autocounts: autocounts, UNITS: UNITS, lines: lines, basis: basis, under: under, snapshot: snapshot, html: html,
    join: join, noDocs: noDocs, panel: panel, fileParts: fileParts, ordersOf: ordersOf, order: order, orderCard: orderCard, findOrders: findOrders };
});
