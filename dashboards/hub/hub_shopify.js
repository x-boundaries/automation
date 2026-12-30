/* XB Performance Hub: Shopify's sales as Shopify has them (#520 row 203).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js and before hub_brands.js.
 * tests/test_hub_shopify.py runs it with Node on made-up data. Pure: no network, no DOM, no clock.
 *
 * Every night scripts/sales_checks_daily.py writes shopify_differences.json: for each order that differs, what to add to
 * AutoCount's sales to get Shopify's. apply() puts those lines into the per-item sales file before any figure is made from it
 * (hub_figures.js), so every money page has the same Shopify figure. AutoCount itself is not changed, and the cost stays
 * AutoCount's for each unit, so the total cost follows the units. Layout and rules of the list: docs/sales_checks.md.
 *
 * Never a figure from half a list: a list that is missing, broken or too old is not used at all, the file comes back
 * untouched and says() has one line on it. An order counts with all its lines or with none. With a list of another night, an
 * order counts only when AutoCount's documents of it are still the ones the list was made from; any other keeps AutoCount's
 * figures, so nothing is corrected twice. For the same reason the list's lines never stand beside AutoCount's documents of a
 * day after `last`, the last day that both the list and the per-item file have.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_metrics.js") : root.XBHubMetrics);
  if (node) module.exports = api;
  else root.XBHubShopify = api;
})(typeof self !== "undefined" ? self : this, function (HM) {
  "use strict";
  var SCHEMA = "xb.shopify_differences.v1", CHANNEL = "shopify", OLDEST_DAYS = 3, LINE = ["day", "item_code", "units", "net_sale", "cost"];
  var NO_CODE = "No code in Shopify", NO_NAME = "Not in the item list";
  // The fields a row of the per-item file gets: the place of its order in the list (from 1; 0 for AutoCount's own rows), whether AutoCount has no cost for
  // the item, and the units of the order that AutoCount still has as sold and Shopify does not: they came back, and AutoCount's stock does not have them.
  var ORDER_FIELD = "shopify_order", NO_COST_FIELD = "shopify_no_cost", NOT_BACK_FIELD = "shopify_not_back";
  var WHY = { refund_twice: "Refund taken off twice", replacement_not_invoiced: "Exchanged item never invoiced", credit_note_at_list_price: "Credit note at the price before the discount",
    no_gst: "Sold without GST, but AutoCount took GST off", gift_card: "Gift card invoiced as a sale", money_on_no_item: "Money on no item in AutoCount", credit_note_on_another_day: "Credit note on another day",
    never_in_autocount: "Never reached AutoCount", not_in_autocount_yet: "Not in AutoCount yet", no_order_number: "Document without an order number", not_in_shopify: "Order number that Shopify does not know", not_explained: "No reason found" };

  function bad(detail) { var e = new Error(detail); e.code = "shopify_list"; return e; }
  function whole(v, what) { if (typeof v !== "number" || Math.round(v) !== v) throw bad(what + " is not whole"); return v; }
  function amount(v, what) { if (typeof v !== "number" || !isFinite(v)) throw bad(what + " is no number"); return v; }
  function list(v, what) { if (!Array.isArray(v)) throw bad(what + " missing"); return v; }
  function sum(rows, k) { return rows.reduce(function (n, r) { return n + r[k]; }, 0); }
  function near(a, b) { return Math.abs(a - b) < 1e-6; }
  function same(a, b) { return a.trim().toUpperCase() === b.trim().toUpperCase(); }
  function words(why) { return WHY[why] || String(why).replace(/_/g, " "); }
  function dayText(n) { var d = HM.dayIso(n); return +d.slice(8) + " " + HM.monthLabel(d.slice(0, 7)); }
  function s(c) { return "S$" + HM.formatCents(c); }
  function many(n, one, more) { return n.toLocaleString("en-SG") + " " + (n === 1 ? one : more); }

  // The list's orders, each with its lines on day numbers. Everything in it must add up, or none of it is used.
  function orders(raw) {
    var at = {}, seen = {}, start = HM.dayNum(raw.data_from), to = HM.dayNum(raw.checked_to), per = {};
    list(raw.line_fields, "line fields").forEach(function (f, i) { at[f] = i; });
    LINE.forEach(function (f) { if (at[f] === undefined) throw bad("no field " + f); });
    var out = list(raw.orders, "orders").map(function (o, i) {
      var what = "order " + (i + 1), id = o.order ? "order|" + o.order : "document|" + o.document;
      if (typeof o.order !== "string" || typeof o.document !== "string" || !(o.order || o.document) || seen[id]) throw bad(what + " without a number, or twice");
      seen[id] = 1;
      if (!list(o.why, what + " reasons").length) throw bad(what + " without a reason");
      var lines = list(o.lines, what + " lines").map(function (l) {
        var day = start + whole(l[at.day], what + " day"), code = l[at.item_code], cost = l[at.cost];
        if (day < start || day > to || (code !== null && typeof code !== "string")) throw bad(what + " has a line on a day or an item it cannot have");
        var x = { day: day, code: code, units: amount(l[at.units], what + " units"), net: whole(l[at.net_sale], what + " net sale"), cost: cost === null ? null : whole(cost, what + " cost") };
        var ym = HM.dayIso(day).slice(0, 7);
        per[ym] = (per[ym] || 0) + x.net;
        return x;
      });
      var had = list(o.autocount, what + " AutoCount"), has = list(o.shopify, what + " Shopify"), items = lines.filter(function (l) { return l.code !== null; });
      if (!near(amount(had[0], what) + sum(items, "units"), amount(has[0], what)) || whole(had[1], what) + sum(items, "net") !== whole(has[1], what)) throw bad(what + " does not lead from AutoCount's sale to Shopify's");
      var sold = list(o.autocount_lines, what + " AutoCount lines").map(function (l) { return { day: start + whole(l[0], what + " day"), code: String(l[1]), units: amount(l[2], what + " units"), net: whole(l[3], what + " net sale") }; });
      if (!near(sum(sold, "units"), had[0]) || sum(sold, "net") !== had[1]) throw bad(what + " has other lines in AutoCount than its sale");
      items.forEach(function (l) { var mine = sold.filter(function (x) { return x.day === l.day && same(x.code, l.code); }); l.had = { units: sum(mine, "units"), net: sum(mine, "net") }; });
      return { number: o.order, document: o.document, why: o.why.map(String), right: o.to_put_right === true, sold: perItem(sold), documents: whole(o.autocount_documents, what + " documents"), onNoItem: items.length < lines.length,
        lines: lines.filter(function (l) { return l.code !== null || l.net; }) };       // money on no item that cancels out has nothing to add
    });
    var months = raw.months || {};
    Object.keys(per).concat(Object.keys(months)).forEach(function (ym) {
      var m = months[ym];
      if (!m || whole(m.autocount, ym) + (per[ym] || 0) + whole(m.rounding_left, ym) !== whole(m.shopify, ym)) throw bad(ym + " does not add up");
    });
    return out;
  }
  // Lines as one text for each day and item with something sold, so that two sets of them can be compared.
  function perItem(lines) {
    var by = {};
    lines.forEach(function (l) { var k = l.day + "|" + l.code.trim().toUpperCase(), t = by[k] = by[k] || [0, 0]; t[0] += l.units; t[1] += l.net; });
    return Object.keys(by).sort().map(function (k) { return k + "|" + by[k][0].toFixed(4) + "|" + by[k][1]; }).filter(function (t) { return !/\|-?0\.0000\|0$/.test(t); }).join("\n");
  }
  // What AutoCount's documents have now: { order or document number: { sold: perItem(), documents: up to the day, later: one after it } }.
  function booked(docs, to) {
    var by = docs.orders.map(function () { return { lines: [], documents: 0, later: false }; }), out = {};
    docs.orders.forEach(function (o, i) {
      if (o.part !== CHANNEL) return;
      out[o.number] = by[i];
      o.docs.forEach(function (d) { if (d.day <= to) by[i].documents++; else by[i].later = true; });
    });
    docs.lines.forEach(function (l) { if (l.day <= to) by[l.order].lines.push(l); });
    Object.keys(out).forEach(function (k) { out[k].sold = perItem(out[k].lines); });
    return out;
  }

  /* read({ raw, why, today }, days, docs): raw = the list as read, or null with why "missing" or "failed"; today = the day in
   * Singapore; days = the per-item file on finished days; docs = XBHubOrders.read() or null, needed only for a list of another night.
   * -> { on, why, detail, madeAt, from, to: the first and the last day checked, last: the last day that the per-item file has too, same: made from these
   *      very files, orders: the ones put right, left: the ones that keep AutoCount's figures, because AutoCount changed since, or
   *      because nobody can see whether it did (waits: true): the orders file has no money on no item, months }
   * why: "" used, "missing", "failed", "refused" (broken; detail says where, without an order number), "old" (more than three
   * days), "unchecked" (of another night, and AutoCount's documents are not there to compare it with). */
  function read(input, days, docs) {
    var off = function (why, detail, more) { return Object.assign({ on: false, why: why, detail: detail || "", madeAt: "", orders: [], left: [], months: {} }, more); };
    if (!input || !input.raw) return off((input && input.why) || "missing");
    var raw = input.raw, all, to, night, out;
    try {
      if (raw.schema !== SCHEMA) throw bad("another file");
      night = String(raw.autocount_as_of).slice(0, 19); to = HM.dayNum(raw.checked_to); all = orders(raw);
      out = { madeAt: String(raw.made_at), from: HM.dayNum(raw.data_from), to: to, last: Math.min(to, HM.dayNum(days.data_to)), of: HM.dayNum(night.slice(0, 10)), same: night === String(days.as_of_local).slice(0, 19), months: raw.months };
    } catch (e) { return off("refused", e.code ? String(e.message) : "not in the agreed shape"); }
    if (HM.dayNum(input.today) - out.of > OLDEST_DAYS) return off("old", "", { madeAt: out.madeAt, to: to });
    if (!out.same && !(docs && docs.on)) return off("unchecked", "", { madeAt: out.madeAt, to: to });
    if (!out.same) {
      var now = booked(docs, to), none = { sold: "", documents: 0, later: false };
      all.forEach(function (o) {
        var b = now[o.number || o.document] || none;
        o.still = !b.later && b.documents === o.documents && b.sold === o.sold;
        if (o.still && o.onNoItem) { o.still = false; o.waits = true; }
      });
    }
    return Object.assign({ on: true, why: "", detail: "", orders: all.filter(function (o) { return o.still !== false; }), left: all.filter(function (o) { return o.still === false; }) }, out);
  }

  /* apply(days, list, index) -> the per-item file with the list's lines as rows of their own, or the very same file when there is
   * nothing to add. Money that AutoCount has on no item comes off where the file has it, by month. index = the stock item list, for
   * the name of an item AutoCount never sold, or null. */
  function apply(days, l, index) {
    if (!l.on || !l.orders.some(function (o) { return o.lines.length; })) return days;
    var F = days.row_fields, at = {}, items = days.items.slice(), code = days.item_fields.indexOf("code"), start = HM.dayNum(days.data_from), end = HM.dayNum(days.data_to), loose = {}, added = [];
    var channel = days.channels.map(function (c) { return c.name; }).indexOf(CHANNEL);
    if (channel < 0 || code < 0) throw bad("no Shopify in the per-item file");
    items.forEach(function (r, i) { at[String(r[code]).trim().toUpperCase()] = i; });
    function item(name) {
      name = name.trim() || NO_CODE;
      var k = name.toUpperCase(), known = (index && index.byCode[k]) || {};
      if (at[k] === undefined) { at[k] = items.length; items.push(days.item_fields.map(function (f) { return f === "code" ? name : known[f] || (f === "description" && index ? NO_NAME : ""); })); }
      return at[k];
    }
    var G = F.indexOf("giveaway_units"), given = {};      // AutoCount's own free gifts, by day and item
    days.rows.forEach(function (r) { if (G >= 0 && r[G] && r[F.indexOf("channel")] === channel) given[r[F.indexOf("day")] + "|" + r[F.indexOf("item")]] = r[G]; });
    // What a line changes in the free gifts. In Shopify a piece at nothing is one; what AutoCount has at nothing is one only where its row says so.
    function gifts(x, at1) {
      var was = x.had.net ? 0 : Math.min(Math.max(x.had.units, 0), given[(x.day - start) + "|" + at1] || 0), now = x.had.net + x.net ? 0 : Math.max(x.had.units + x.units, 0);
      return now - was;
    }
    l.orders.forEach(function (o, n) {
      var inFile = o.lines.filter(function (x) { return x.code !== null && x.day >= start && x.day <= end; }), last = {};
      inFile.forEach(function (x) { if (x.units < 0) last[x.code.trim().toUpperCase()] = x; });
      o.lines.forEach(function (x) {
        if (x.day < start || x.day > end) return;       // the per-item file does not have that day
        if (x.code === null) { var ym = HM.dayIso(x.day).slice(0, 7); loose[ym] = (loose[ym] || 0) + x.net; return; }
        var it = item(x.code), v = { day: x.day - start, channel: channel, item: it, units: x.units, gross: x.net, net_sale: x.net, cost: x.cost || 0, giveaway_units: gifts(x, it), customer_group: null };
        // The whole order counts: a credit note on another day takes the units off here and there, and nothing is missing in the stock.
        var gone = last[x.code.trim().toUpperCase()] !== x ? 0 : Math.max(0, -sum(inFile.filter(function (y) { return same(y.code, x.code); }), "units"));
        added.push(F.map(function (f) { return f in v ? v[f] : 0; }).concat([n + 1, x.cost === null ? 1 : 0, gone]));
      });
    });
    return Object.assign({}, days, { items: items, row_fields: F.concat([ORDER_FIELD, NO_COST_FIELD, NOT_BACK_FIELD]), rows: days.rows.map(function (r) { return r.concat([0, 0, 0]); }).concat(added),
      unallocated: days.unallocated.concat(Object.keys(loose).sort().map(function (ym) {
        var v = { month: ym, channel: channel, discounts: loose[ym], customer_group: null };
        return days.unallocated_fields.map(function (f) { return f in v ? v[f] : 0; });
      })) });
  }

  /* stores(tables, days, list) -> the store tables of the sales feed with the same lines in Shopify's column: its sales, units and
   * top items. The number of sales and the average basket stay AutoCount's, because they count its invoices. days = apply()'s file. */
  function stores(tables, days, l) {
    if (!l.on || !l.orders.length) return tables;
    var end = HM.dayNum(days.data_to);
    return HM.storeColumn(tables, days, CHANNEL, function (from, to, had) {
      var net = 0, units = 0, hit = false;
      l.orders.forEach(function (o) { o.lines.forEach(function (x) { if (x.day >= from && x.day <= Math.min(to, end)) { hit = true; net += x.net; units += x.units; } }); });
      return hit ? { sales: (Math.round(had.sales * 100) + net) / 100, units: Math.round((had.units + units) * 10000) / 10000 } : null;
    });
  }

  // The orders with a line on a day that inside() holds: { orders, net } for each first reason, most money first.
  function reasons(l, inside) {
    var by = {};
    l.orders.forEach(function (o) {
      var mine = o.lines.filter(function (x) { return inside(x.day); });
      if (!mine.length) return;
      var t = by[o.why[0]] = by[o.why[0]] || { why: o.why[0], orders: 0, net: 0 };
      t.orders++; t.net += sum(mine, "net");
    });
    return Object.keys(by).map(function (k) { return by[k]; }).sort(function (a, b) { return Math.abs(b.net) - Math.abs(a.net) || (a.why < b.why ? -1 : 1); });
  }
  /* says(list, inside) -> { line, more, fault: no check can be used, so line says what stands in }: what Shopify's figures of these days are, in one line, and the rest for "How this is worked out". */
  function says(l, inside) {
    var NOT = " Shopify uses AutoCount's sales until ";
    if (!l.on) return { fault: true, more: [], line:
      l.why === "missing" ? "The nightly check against Shopify is not in the folder." + NOT + "it is." :
      l.why === "failed" ? "The nightly check against Shopify could not be loaded." + NOT + "it is." + (l.ref ? " Reference: " + l.ref + "." : "") :
      l.why === "old" ? "Shopify was last checked up to " + dayText(l.to) + ", too long ago to use." + NOT + "there is a new check." :
      l.why === "unchecked" ? "The newest check against Shopify is of an earlier night and could not be compared with AutoCount's orders." + NOT + "there is a new check." :
      "The nightly check against Shopify could not be used, because it does not add up." + NOT + "that is fixed." + (l.ref ? " Reference: " + l.ref + "." : "") };
    var why = reasons(l, inside), n = sum(why, "orders"), here = l.left.filter(function (o) { return o.lines.some(function (x) { return inside(x.day); }); }), waits = here.filter(function (o) { return o.waits; }).length, left = here.length - waits;
    return { line: "Shopify is checked against Shopify's own sales up to " + dayText(l.last) + ": " + (n ? many(n, "order", "orders") + (n === 1 ? " is" : " are") + " put right here." : "nothing to put right here.") +
        (left ? " " + many(left, "more order keeps", "more orders keep") + " AutoCount's figures, because AutoCount changed since that check." : "") +
        (waits ? " " + many(waits, "order with money on no item keeps", "orders with money on no item keep") + " AutoCount's figures until there is a new check." : ""),
      more: n ? ["Put right for Shopify, without GST: " + why.map(function (r) { return words(r.why) + ", " + many(r.orders, "order", "orders") + ", " + s(r.net); }).join("; ") + ". AutoCount itself is not changed. The total cost follows the units, at AutoCount's cost of each item."] : [] };
  }
  /* unseen(list, order, inside) -> has AutoCount a document of this order (XBHubOrders) after the last day that was checked, on a day
   * that inside() holds? Then the list's lines may not be added to it. */
  function unseen(l, o, inside) { return !!l && l.on && o.docs.some(function (d) { return d.day > l.last && inside(d.day); }); }
  /* cardNote(list, order, late) -> why the card of an order of Shopify's has AutoCount's figures only, or "". late = unseen(). */
  function cardNote(l, o, late) {
    if (!l || o.part !== CHANNEL) return "";
    if (!l.on) return says(l, function () { return true; }).line;
    var left = l.left.filter(function (x) { return (x.number || x.document) === o.number; })[0];
    var why = late ? "The check against Shopify goes up to " + dayText(l.last) + ", and AutoCount has a newer document of this order." :
      !left ? "" : left.waits ? "This order has money on no item, so it waits for a new check against Shopify." : "AutoCount changed this order since the check against Shopify.";
    return why && why + " So this card has AutoCount's figures only.";
  }
  /* storesNote(list) -> the line on the Stores page. */
  function storesNote(l) {
    var t = says(l, function () { return true; });
    return l.on ? "Shopify here is put right as on Home, up to " + dayText(l.last) + ". Its number of sales and average basket count AutoCount's invoices." : t.line;
  }

  /* month(list, ym, hub, end) -> the way from AutoCount's Shopify sale of a month to Shopify's own, for Data issues: { autocount, reasons, hub,
   * rounding, shopify, orders: [{ number, why, net, right }], left }. hub = the Hub's figure in cents, end = the file's last day.
   * rounding and shopify are null unless the list has the month on the same days and the Hub's figure leads to them. */
  function month(l, ym, hub, end) {
    var inside = function (day) { return day <= end && HM.dayIso(day).slice(0, 7) === ym; }, why = reasons(l, inside), m = l.months[ym] || null;
    var fits = l.on && m && !l.left.length && l.to === end && hub + m.rounding_left === m.shopify;
    var rows = function (from) {
      return from.map(function (o) { var mine = o.lines.filter(function (x) { return inside(x.day); }); return mine.length ? { number: o.number || o.document, why: o.why, net: sum(mine, "net"), right: o.right, waits: o.waits === true } : null; }).filter(Boolean)
        .sort(function (a, b) { return b.right - a.right || Math.abs(b.net) - Math.abs(a.net) || (a.number < b.number ? -1 : 1); });
    };
    return { autocount: hub - sum(why, "net"), reasons: why, hub: hub, rounding: fits ? m.rounding_left : null, shopify: fits ? m.shopify : null, orders: rows(l.orders), left: rows(l.left) };
  }

  /* issue(list, ym, hub, end, ui) -> month() as one item of Data issues: { title, n, word, level, help, rows: HTML }. ui = { esc }. */
  function issue(l, ym, hub, end, ui) {
    var title = "Shopify against AutoCount";
    if (!l.on) return { title: title, n: 1, word: "Not available", level: "idle", help: says(l, function () { return true; }).line, rows: "" };
    var m = month(l, ym, hub, end), wrong = m.orders.filter(function (o) { return o.right; }).length;
    function td(c, bold) { return '<td class="n' + (c < 0 ? " neg" : "") + '">' + (bold ? "<strong>" + HM.formatCents(c) + "</strong>" : HM.formatCents(c)) + "</td>"; }
    function table(key, name, heads, rows) {
      return '<div class="scroll"><table data-tkey="' + key + '" data-ttitle="' + ui.esc(name + ", " + HM.monthLabel(ym)) + '"><thead><tr>' + heads.map(function (h) { return "<th" + (h[1] ? ' class="n"' : "") + ">" + h[0] + "</th>"; }).join("") + "</tr></thead><tbody>" + rows.join("") + "</tbody></table></div>";
    }
    var way = [["AutoCount's Shopify sale", m.autocount, 1]].concat(m.reasons.map(function (r) { return [words(r.why) + ", " + many(r.orders, "order", "orders"), r.net]; }), [["Shopify in the Hub", m.hub, 1]], m.shopify === null ? [] : [["Rounding left", m.rounding], ["Shopify's own net sales", m.shopify, 1]]);
    var rows = table("iss-shopify", "From AutoCount to Shopify", [["Step"], ["Amount", 1]], way.map(function (r) { return "<tr><td>" + ui.esc(r[0]) + "</td>" + td(r[1], r[2]) + "</tr>"; }));
    var each = m.orders.map(function (o) { return [o, o.right ? "Correct it" : "Nothing to do"]; }).concat(m.left.map(function (o) { return [o, o.waits ? "Waits for a new check" : "Changed since the check"]; }));
    if (each.length) rows += table("iss-shopify-orders", "Shopify orders that differ", [["Order"], ["Why"], ["To add", 1], ["In AutoCount"]], each.map(function (x) {
      return "<tr><td data-raw>" + ui.esc(x[0].number) + "</td><td>" + ui.esc(x[0].why.map(words).join("; ")) + "</td>" + td(x[0].net) + "<td>" + x[1] + "</td></tr>";
    }));
    return { title: title, n: each.length, word: wrong ? wrong + " to correct" : many(each.length, "order", "orders"), level: wrong ? "warn" : "idle", rows: rows,
      help: "What the Hub adds to AutoCount's sales to show Shopify's own, without GST, up to " + dayText(l.last) + ". An order leaves this list by itself once it is right in AutoCount. Its items are in Order lookup." };
  }

  return { read: read, issue: issue, apply: apply, stores: stores, says: says, storesNote: storesNote, unseen: unseen, cardNote: cardNote, month: month, words: words, OLDEST_DAYS: OLDEST_DAYS, CHANNEL: CHANNEL, NO_CODE: NO_CODE, ORDER_FIELD: ORDER_FIELD, NO_COST_FIELD: NO_COST_FIELD, NOT_BACK_FIELD: NOT_BACK_FIELD };
});
