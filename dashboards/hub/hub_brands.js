/* XB Performance Hub: Items and brands, for every sales channel (#292 rows 85 and 86).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js. tests/test_hub_brands.py runs
 * it with Node on made-up data. Pure: no network, no DOM, no clock.
 *
 * Two sources, never mixed for one figure: Shopee and Lazada come from the margin feed (the only file that has them
 * apart, with vouchers and fees per item); every other channel comes from the per-item sales file, by the same channel
 * groups as the Channel filter. HM.reconcile has already proved that the marketplace is the same in both.
 *
 * A running month is compared with the same days of the month before (HM.comparePeriod, the rule of the Home tiles).
 * The feed has no day in its brand list, so Shopee and Lazada take those days from its dated orders.
 *
 * All money here is in whole cents. "Fees" are Shopee and Lazada fees; other channels have null, not 0: their fees are
 * not in AutoCount.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_metrics.js") : root.XBHubMetrics);
  if (node) module.exports = api;
  else root.XBHubBrands = api;
})(typeof self !== "undefined" ? self : this, function (HM) {
  "use strict";
  var ALL = "all", BOTH = "marketplace", ESALES = "esales";
  var NO_BRAND = "Brand missing in AutoCount";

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

  // ---- Rows by item. A row's fees, gross and voucher are null where the channel has none in the data.
  function feedItems(m, p) {
    return (m && m.items || []).filter(function (r) { return r.platform === p; }).map(function (r) {
      return { code: String(r.item_code), description: String(r.description || ""), brand: brandOf(r.brand), channel: p, units: r.units, gross: cents(r.gross), discount: cents(r.discount), net: cents(r.net_sale), cost: cents(r.cost), fees: cents(r.fees), gift: r.giveaway_lines > 0 };
    });
  }
  function feedBrands(m, p) {
    return (m && m.brands || []).filter(function (r) { return r.platform === p; }).map(function (r) { return { brand: brandOf(r.brand), units: r.units, net: cents(r.net_sale), cost: cents(r.cost), fees: cents(r.fees) }; });
  }
  function dayItems(model, catalogue, part, from, to) {
    var by = {};
    model.rows.forEach(function (r) {
      if (r.group !== part.key || r.day < from || r.day > to) return;
      var k = keyOf(r.item), it = catalogue[k] || {}, t = by[k] = by[k] || { code: r.item, description: it.description || "", brand: brandOf(it.brand), channel: part.label, units: 0, gross: null, discount: null, net: 0, cost: 0, fees: null, gift: false };
      t.units += r.units; t.net += r.sales; t.cost += r.cost;
    });
    return Object.keys(by).map(function (k) { return by[k]; });
  }
  function toBrands(items) {
    var by = {};
    items.forEach(function (i) { var t = by[i.brand] = by[i.brand] || { brand: i.brand, units: 0, net: 0, cost: 0, fees: null }; t.units += i.units; t.net += i.net; t.cost += i.cost; if (i.fees !== null) t.fees = (t.fees || 0) + i.fees; });
    return Object.keys(by).map(function (k) { return by[k]; });
  }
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
    if (!part.marketplace) toBrands(dayItems(input.model, input.catalogue, part, cp.from, cp.to)).forEach(function (b) { out[b.brand] = b.net; });
    else if (!pm) return out;
    else if (cp.sameDays) return feedDays(pm, part.key, cp);
    else feedBrands(pm, part.key).forEach(function (b) { out[b.brand] = b.net; });
    return out;
  }
  function finish(t) {
    t.margin = ratio(t.net - t.cost, t.net);
    t.profitAfterFees = t.fees === null ? null : t.net - t.cost + t.fees;
    t.marginAfterFees = t.fees === null ? null : ratio(t.profitAfterFees, t.net);
    return t;
  }
  function compared(t) { t.change = t.prev > 0 ? (t.net - t.prev) / t.prev : null; return t; }
  // Brand rows with their earlier figure; a brand that sold only then keeps a line, so the lines add up to the total.
  function brandRows(rows, prev) {
    if (prev) Object.keys(prev).forEach(function (b) { if (!rows.some(function (r) { return r.brand === b; })) rows.push({ brand: b, units: 0, net: 0, cost: 0, fees: null }); });
    rows.forEach(function (r) { finish(r); if (prev) { r.prev = Object.prototype.hasOwnProperty.call(prev, r.brand) ? prev[r.brand] : null; compared(r); } });
    return rows.sort(function (a, b) { return b.net - a.net || (b.prev || 0) - (a.prev || 0) || (a.brand < b.brand ? -1 : 1); });
  }
  function total(rows, prev) {
    var t = { units: 0, net: 0, cost: 0, fees: null };
    rows.forEach(function (r) { t.units += r.units; t.net += r.net; t.cost += r.cost; if (r.fees !== null) t.fees = (t.fees || 0) + r.fees; });
    finish(t);
    if (prev) { t.prev = Object.keys(prev).reduce(function (n, k) { return n + prev[k]; }, 0); compared(t); }
    return t;
  }

  /* view({ model, catalogue, raw, month, channel, compare }): model = HM.parseItemDays(), catalogue = { CODE: { description,
   * brand } } of the same file, raw = the margin feed as read, channel = a channels() value.
   * -> { month, label, channel, channelLabel, partial, parts: [{ key, label, marketplace, brands, total, offItem }],
   *      together: { brands, total } or null (one channel only), items, compare: { label, sameDays } or null }
   * offItem = vouchers on no item: in the month's net sales, in no brand. */
  function view(input) {
    var model = input.model, raw = input.raw, ym = input.month, p = HM.monthPeriod(model, ym), cp = input.compare ? HM.comparePeriod(model, p) : null;
    var month = function (k) { return raw.months.filter(function (m) { return m.month === k; })[0] || null; }, m = month(ym), pm = cp ? month(cp.month) : null;
    var parts = partsOf(model, raw.platforms, input.channel), items = [], sumPrev = cp ? {} : null, together = null;
    parts.forEach(function (part) {
      var its = part.marketplace ? feedItems(m, part.key) : dayItems(model, input.catalogue, part, p.from, p.to), prev = cp ? before(input, part, pm, cp) : null;
      part.brands = brandRows(part.marketplace ? feedBrands(m, part.key) : toBrands(its), prev);
      part.total = total(part.brands, prev);
      part.offItem = part.marketplace ? (m ? cents(m.platforms[part.key].sales) : 0) - part.total.net
        : model.unallocated.reduce(function (n, u) { return n + (u.month === ym && u.group === part.key ? u.discounts : 0); }, 0);
      if (prev) Object.keys(prev).forEach(function (b) { sumPrev[b] = (sumPrev[b] || 0) + prev[b]; });
      items = items.concat(its.map(finish));
    });
    if (input.channel === ALL) {
      var by = {};
      parts.forEach(function (part) {
        part.brands.forEach(function (b) {
          var t = by[b.brand] = by[b.brand] || { brand: b.brand, units: 0, net: 0, cost: 0, fees: null, by: {} };
          t.units += b.units; t.net += b.net; t.cost += b.cost; if (b.fees !== null) t.fees = (t.fees || 0) + b.fees;
          t.by[part.key] = b.net;
        });
      });
      var rows = brandRows(Object.keys(by).map(function (k) { return by[k]; }), sumPrev);
      together = { brands: rows, total: total(rows, sumPrev) };
      items = joinItems(items, parts);
    }
    return { month: ym, label: HM.monthLabel(ym), channel: input.channel, partial: p.partial ? +HM.dayIso(p.to).slice(8) + " " + HM.monthLabel(ym) : "", hasFeed: !!m,
      channelLabel: channels(model, raw.platforms).filter(function (c) { return c.value === input.channel; })[0].label,
      parts: parts, together: together, items: items, offItem: parts.reduce(function (n, x) { return n + x.offItem; }, 0),
      compare: cp ? { label: range(cp), sameDays: cp.sameDays } : null };
  }
  // All channels: one line for each item, with its net sale in each channel.
  function joinItems(items, parts) {
    var by = {}, key = {};
    parts.forEach(function (p) { key[p.label] = p.key; });
    items.forEach(function (i) {
      var k = keyOf(i.code), t = by[k] = by[k] || { code: i.code, description: i.description, brand: i.brand, channel: "", units: 0, gross: null, discount: null, net: 0, cost: 0, fees: null, gift: false, by: {} };
      t.units += i.units; t.net += i.net; t.cost += i.cost; if (i.fees !== null) t.fees = (t.fees || 0) + i.fees;
      t.gift = t.gift || i.gift; t.description = t.description || i.description;
      t.by[key[i.channel]] = i.net;
    });
    return Object.keys(by).map(function (k) { return finish(by[k]); });
  }

  /* itemRows(view, { query, brand, sort, dir }) -> the items on screen, in order. */
  function itemRows(v, sel) {
    var q = String(sel.query || "").trim().toLowerCase(), key = sel.sort || "net", dir = sel.dir || -1;
    var val = function (i) { return key.indexOf("by:") === 0 ? (i.by && i.by[key.slice(3)]) : i[key]; };
    return v.items.filter(function (i) { return (!sel.brand || i.brand === sel.brand) && (!q || (i.code + " " + i.description).toLowerCase().indexOf(q) >= 0); }).sort(function (a, b) {
      var x = val(a), y = val(b), n;
      if (typeof x === "string" || typeof y === "string") n = String(x || "").localeCompare(String(y || ""));
      else if (x == null || y == null) return x == null && y == null ? (a.code < b.code ? -1 : 1) : x == null ? 1 : -1;     // no figure: last, both ways
      else n = x - y;
      return dir * n || (a.code < b.code ? -1 : 1);
    });
  }
  function brandNames(v) { return Array.from(new Set(v.items.map(function (i) { return i.brand; }))).sort(); }

  // ---- What the page says about the figures, in plain words.
  /* notes(view, "items" when the items stand open) -> { top: [lines that stand open], how: [the closed box] }. */
  function notes(v, tab) {
    var top = [], how = [], change = v.compare && tab !== "items", market = v.parts.some(function (p) { return p.marketplace; }), other = v.parts.some(function (p) { return !p.marketplace; });
    if (change && v.partial) top.push(v.label + " runs to " + v.partial + ", so Change compares it with the same days of the month before: " + v.compare.label + ".");
    if (market && !v.hasFeed) top.push("Shopee and Lazada have no sales in " + v.label + " yet.");
    if (v.offItem) top.push("Vouchers on no item, S$" + HM.formatCents(v.offItem) + ", are in the month's net sales but in no brand.");
    if (other) top.push((market ? "Fees are Shopee and Lazada fees only. " : "") + "AutoCount has no fees for " + (market ? "the other channels" : v.channelLabel) + ", so " + (market ? "they are not in Margin after fees." : "there is no Margin after fees here."));
    how.push("Brand is the item's AutoCount Brand. Where that is blank, it reads \"" + NO_BRAND + "\".");
    if (v.items.some(function (i) { return i.brand === HM.UNMATCHED_ITEM; })) how.push(HM.UNMATCHED_NOTE);
    if (market) how.push("Shopee and Lazada: net sale = gross sale + the item's share of its order's vouchers; fees are shared over an order's items by sale value.");
    if (other) how.push("Other channels: net sale = the item's sales lines after discounts, with returns taken off, from the per-item sales file. Gross sale and voucher share are kept for Shopee and Lazada only.");
    how.push("Net margin = (net sale - cost) / net sale." + (market ? " Margin after fees = (net sale - cost + fees) / net sale." : ""));
    if (change) how.push("Change = (this month - " + v.compare.label + ") / " + v.compare.label + ". A brand that sold only then keeps its line, with 0 now.");
    return { top: top, how: how };
  }

  /* snapshot(view, itemRows, cap) -> what Ask Claude gets: the rows on screen, in dollars. */
  function snapshot(v, rows, cap) {
    var sgd = function (c) { return c === null || c === undefined ? null : c / 100; }, pc = function (r) { return r === null || r === undefined ? "n/a" : Math.round(r * 1000) / 10; };
    var line = function (b) {
      var o = { units: b.units, net_sale_sgd: sgd(b.net), net_margin_pct: pc(b.margin) };
      if (b.fees !== null) { o.marketplace_fees_sgd = sgd(b.fees); o.margin_after_fees_pct = pc(b.marginAfterFees); }
      if (v.compare) { o.before_sgd = sgd(b.prev); o.change_pct = pc(b.change); }
      return o;
    };
    var named = function (by) { var o = {}; v.parts.forEach(function (p) { if (by[p.key]) o[p.label] = sgd(by[p.key]); }); return o; };
    var out = { month: v.label, channel: v.channelLabel, compared_with: v.compare ? v.compare.label + (v.compare.sameDays ? " (the same days)" : "") : "nothing", notes: notes(v).top };
    if (v.together) out.brands = v.together.brands.map(function (b) { return Object.assign({ brand: b.brand }, line(b), { net_sale_by_channel_sgd: named(b.by) }); }).concat([Object.assign({ brand: "Total" }, line(v.together.total))]);
    else out.brands_by_channel = v.parts.map(function (p) { return { channel: p.label, brands: p.brands.map(function (b) { return Object.assign({ brand: b.brand }, line(b)); }), total: line(p.total) }; });
    out.items = rows.slice(0, cap).map(function (i) {
      var o = { item_code: i.code, description: i.description, brand: i.brand, units: i.units, net_sale_sgd: sgd(i.net), cost_sgd: sgd(i.cost), net_margin_pct: pc(i.margin) };
      if (i.fees !== null) { o.marketplace_fees_sgd = sgd(i.fees); o.margin_after_fees_pct = pc(i.marginAfterFees); }
      if (i.gross !== null) { o.gross_sale_sgd = sgd(i.gross); o.voucher_share_sgd = sgd(i.discount); }
      if (i.by) o.net_sale_by_channel_sgd = named(i.by); else o.channel = i.channel;
      if (i.gift) o.free_gift = true;
      return o;
    });
    out.items_listed = Math.min(cap, rows.length) + " of " + rows.length + " shown (" + v.items.length + " items for this month and channel)";
    return out;
  }

  // ---- The tables. ui = the page's own small helpers: { esc, tbar, moreBtn, moreCls, allBtn, cls, arrow, howBox, seg }.
  var LONG = 200;    // items on screen before "Show all"
  function money(c) { return c === null || c === undefined ? "n/a" : HM.formatCents(c); }
  function pct(r) { return r === null || r === undefined ? "n/a" : (r * 100).toFixed(1) + "%"; }
  function units(n) { return (Math.round(n * 100) / 100).toLocaleString("en-SG"); }
  function num(ui, v, text, extra) { return '<td class="n' + (extra || "") + ui.cls(v) + '">' + text + "</td>"; }
  function brandTable(v, rows, tot, o, ui) {
    var c = v.compare, fees = o.fees, x = o.feesLater ? " x" : "";
    function cells(b) {
      return num(ui, b.units, units(b.units)) + num(ui, b.net, money(b.net)) +
        (c ? '<td class="n">' + (b.prev === null ? "none" : money(b.prev)) + '</td><td class="n">' + (b.prev === null ? "n/a" : ui.arrow(b.change)) + "</td>" : "") +
        num(ui, b.margin, pct(b.margin), fees && !o.feesLater ? " x" : "") + (fees ? num(ui, b.fees, money(b.fees), " x") + num(ui, b.marginAfterFees, pct(b.marginAfterFees), x) : "");
    }
    var head = '<th>Brand</th><th class="n">Units</th><th class="n">Net sale</th>' + (c ? '<th class="n">' + ui.esc(c.label) + '</th><th class="n">Change</th>' : "") +
      '<th class="n' + (fees && !o.feesLater ? " x" : "") + '">Net margin</th>' + (fees ? '<th class="n x">Fee share</th><th class="n' + x + '">Margin after fees</th>' : "");
    var span = 4 + (c ? 2 : 0) + (fees ? 2 : 0);
    return "<div>" + ui.tbar(o.title, fees ? ui.moreBtn("brands") : "") + '<div class="scroll cx' + ui.moreCls("brands") + '"><table id="' + ui.esc(o.id) + '" class="pin1" data-tkey="' + ui.esc(o.id) + '" data-ttitle="' + ui.esc(o.sheet) + '"><thead><tr>' + head + "</tr></thead><tbody>" +
      (rows.length ? rows.map(function (b) { return "<tr><td>" + ui.esc(b.brand) + "</td>" + cells(b) + "</tr>"; }).join("") + '<tr class="total"><td>All brands</td>' + cells(tot) + "</tr>"
        : '<tr><td colspan="' + span + '" class="empty">Nothing sold on ' + ui.esc(o.where) + " this month.</td></tr>") + "</tbody></table></div>" + (o.how ? ui.howBox(o.how) : "") + "</div>";
  }
  function byChannelTable(v, ui) {
    var ps = v.parts.filter(function (p) { return p.brands.length; }), t = v.together;
    return '<div class="split">' + ui.tbar("Net sale by channel", "") + '<div class="scroll"><table id="brandsByChannel" class="pin1" data-ttitle="Brands by channel, ' + ui.esc(v.label) + '"><thead><tr><th>Brand</th>' + ps.map(function (p) { return '<th class="n">' + ui.esc(p.label) + "</th>"; }).join("") + '<th class="n">Total</th></tr></thead><tbody>' +
      t.brands.filter(function (b) { return b.net || b.units; }).map(function (b) { return "<tr><td>" + ui.esc(b.brand) + "</td>" + ps.map(function (p) { var n = b.by[p.key]; return n ? num(ui, n, money(n)) : '<td class="n z">0.00</td>'; }).join("") + num(ui, b.net, "<strong>" + money(b.net) + "</strong>") + "</tr>"; }).join("") +
      '<tr class="total"><td>All brands</td>' + ps.map(function (p) { return num(ui, p.total.net, money(p.total.net)); }).join("") + num(ui, t.total.net, money(t.total.net)) + "</tr></tbody></table></div></div>";
  }
  function itemColumns(v) {      // [key, title, how to show it, only under More columns]
    var one = v.parts.length === 1, market = v.parts.every(function (p) { return p.marketplace; });
    if (v.together) return [["code", "Item", "item"], ["units", "Units", "units"], ["net", "Net sale", "money"], ["margin", "Net margin", "pct"], ["brand", "Brand", "text", 1], ["cost", "Cost", "money", 1], ["fees", "Fee share", "money", 1], ["marginAfterFees", "Margin after fees", "pct", 1]]
      .concat(v.parts.filter(function (p) { return p.brands.length; }).map(function (p) { return ["by:" + p.key, p.label, "money", 1]; }));
    if (!market) return [["code", "Item", "item"], ["brand", "Brand", "text"], ["units", "Units", "units"], ["net", "Net sale", "money"], ["margin", "Net margin", "pct"], ["cost", "Cost", "money", 1]];
    return [["code", "Item", "item"]].concat(one ? [] : [["channel", "Platform", "text"]], [["units", "Units", "units"], ["gross", "Gross sale", "money", 1], ["discount", "Voucher share", "money", 1], ["net", "Net sale", "money"], ["cost", "Cost", "money", 1],
      ["margin", "Net margin", "pct", 1], ["fees", "Fee share", "money", 1], ["profitAfterFees", "Profit after fees", "money", 1], ["marginAfterFees", "Margin after fees", "pct"]]);
  }
  function itemTable(v, sel, ui, how) {
    var rows = itemRows(v, sel), cols = itemColumns(v), key = sel.sort || "net", dir = sel.dir || -1, shown = sel.all ? rows : rows.slice(0, LONG), more = cols.some(function (c) { return c[3]; });
    function cell(i, c) {
      var x = c[3] ? " x" : "", val = c[0].indexOf("by:") === 0 ? i.by[c[0].slice(3)] || 0 : i[c[0]];
      if (c[2] === "item") return "<td data-raw>" + ui.esc(i.code) + '<div class="muted small" data-xsub="Description">' + ui.esc(i.description) + (i.gift ? " \u00b7 free gift" : "") + "</div></td>";
      if (c[2] === "text") return "<td" + (x ? ' class="x"' : "") + ">" + ui.esc(val) + "</td>";
      return num(ui, val, c[2] === "units" ? units(val) : c[2] === "pct" ? pct(val) : money(val), x);
    }
    return '<p class="facts">' + rows.length.toLocaleString("en-SG") + " of " + v.items.length.toLocaleString("en-SG") + " items</p>" + ui.tbar("", (rows.length > LONG ? ui.allBtn("items", rows.length, "items") : "") + (more ? ui.moreBtn("items") : "")) +
      '<div class="scroll cx' + ui.moreCls("items") + '"><table id="items" class="pin1" data-ttitle="Items on ' + ui.esc(v.channelLabel) + ", " + ui.esc(v.label) + '"><thead><tr>' + cols.map(function (c) {
        var on = key === c[0];
        return '<th class="sort' + (c[2] === "item" || c[2] === "text" ? "" : " n") + (c[3] ? " x" : "") + '" data-key="' + ui.esc(c[0]) + '" tabindex="0" aria-sort="' + (on ? (dir < 0 ? "descending" : "ascending") : "none") + '">' + ui.esc(c[1]) + (on ? (dir < 0 ? " \u2193" : " \u2191") : "") + "</th>";
      }).join("") + "</tr></thead><tbody>" + (shown.map(function (i) { return "<tr>" + cols.map(function (c) { return cell(i, c); }).join("") + "</tr>"; }).join("") || '<tr><td colspan="' + cols.length + '" class="empty">No item matches.</td></tr>') + "</tbody></table></div>" + ui.howBox(how) +
      (shown.length < rows.length ? '<p class="note">The first ' + LONG + " of " + rows.length.toLocaleString("en-SG") + " items are listed. Show all, or use the filters, to see the rest.</p>" : "");
  }
  /* The notes stand in the "How this is worked out" box of the first table, or the one box
   * two tables side by side share.
   * html(view, { tab: "brands" or "items", query, brand, sort, dir, all }, ui) -> the whole view. */
  function html(v, sel, ui) {
    var tab = sel.tab === "items" ? "items" : "brands", n = notes(v, tab), all = !!v.together, body;
    if (tab === "items") body = itemTable(v, sel, ui, n.how);
    else if (all) body = brandTable(v, v.together.brands, v.together.total, { id: "brandsAll", title: "All channels together", sheet: "Brands, " + v.label, where: "any channel", fees: v.hasFeed, feesLater: true, how: n.how }, ui) + byChannelTable(v, ui);
    else {
      var pair = v.parts.map(function (p) { return brandTable(v, p.brands, p.total, { id: "brands-" + p.key.toLowerCase(), title: p.label, sheet: "Brands on " + p.label + ", " + v.label, where: p.label, fees: p.marketplace, how: v.parts.length > 1 ? null : n.how }, ui); });
      body = pair.length > 1 ? '<div class="pair">' + pair.join("") + "</div>" + ui.howBox(n.how) : pair[0];
    }
    return '<div class="panel-head"><div><h2>Items and brands, ' + ui.esc(v.label) + " \u00b7 " + ui.esc(v.channelLabel) + "</h2></div>" + ui.seg("data-itab", [["brands", "Brands"], ["items", "Items"]], tab, "Show") + "</div>" +
      n.top.map(function (t) { return '<p class="facts">' + ui.esc(t) + "</p>"; }).join("") + '<div data-ipanel="' + tab + '">' + body + "</div>";
  }

  return { ALL: ALL, BOTH: BOTH, NO_BRAND: NO_BRAND, channels: channels, view: view, itemRows: itemRows, brandNames: brandNames, notes: notes, snapshot: snapshot, html: html };
});
