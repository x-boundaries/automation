/* Expected deliveries: the rules of the delivery tracker (#292 row 20, docs/delivery_tracker.md).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The tracker page embeds this file unchanged
 * (scripts/dashboard_embed.py); tests/test_xb_deliveries.py runs it with Node.
 *
 * Two counts meet here, per order item (one order key and one item code):
 *   - AutoCount's: ordered and received, from the hourly file purchase_orders_open.json.gz. Receipts AutoCount did
 *     not link to an order are given here to the oldest open order of the same item and vendor, dated on or before
 *     the receipt.
 *   - Ours: expected deliveries people enter, kept as rows that are only ever added to a Google Sheet.
 *
 * Every saved change carries how many units of each item AutoCount had received at that moment. position() replays
 * the changes in order: before each one, units received since the last come off the deliveries as they stood then,
 * earliest expected date first. So units that came off a delivery stay with it, whatever is edited afterwards. That
 * holds only if a change carries the count of every item its delivery held, items that arrived in full included.
 *
 * Where the data cannot tell, the item shows a check instead of a silent guess. Someone settles it with "Mark as checked"
 * (a row of its own, state "checked", with the check it settles as its note). That stops the question and nothing else: it
 * never changes how later receipts are counted. For a reversed receipt, putting its units back on an entry settles it too.
 * A change that only carries the item's count never clears a check.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBDeliveries = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const FILE_SCHEMA = "xb.ac2.purchase_orders_open";
  const NO_VENDOR = "(no vendor name)";
  /* One row per change. based_on: the change ids it replaces (two when it settles two changes made at once).
   * item_rows: how many rows it has on the items tab. 0 = same items as the change it is based on, and nothing arrived
   * since; on a removal, 0 = the order was not in the hourly file. */
  const DELIVERY_HEADERS = ["delivery_id", "version", "based_on", "po_key", "po_no", "vendor", "expected_date", "note",
    "state", "units", "item_rows", "saved_by", "saved_at", "data_as_of", "change_id"];
  /* units: still to come when saved. received_at_save: AutoCount's received count of that order item then. */
  const ITEM_HEADERS = ["change_id", "delivery_id", "item", "units", "received_at_save"];
  const STATES = ["active", "not_coming", "removed", "checked"];
  /* line.check says what needs a person. "Mark as checked" settles these. over: the entries never fitted in what
   * is open. no_link_other: the other order a receipt with no order link may be for; it goes with no_link. */
  const SETTLED_BY_HAND = ["reversed", "unsure", "no_link"];
  const ID = /^[A-Za-z]-[A-Za-z0-9-]{1,60}$/;
  const NOTE_MAX = 300;
  const FORMULA = /^[=+\-@]/;            // a Sheet could read such text as a formula
  const HOUR_MS = 3600000, DAY_MS = 24 * HOUR_MS, SGT_MS = 8 * HOUR_MS;

  function fail(code, message) { const e = new Error(message); e.code = code; return e; }
  function text(v) { return v === null || v === undefined ? "" : String(v).trim(); }
  function number(v) {
    if (typeof v === "number") return Number.isFinite(v) ? v : null;
    return /^\d+(\.\d+)?$/.test(text(v)) ? Number(text(v)) : null;
  }
  function validDay(v) {
    if (!/^20\d{2}-\d{2}-\d{2}$/.test(v)) return false;
    const t = Date.parse(v + "T00:00:00Z");
    return !isNaN(t) && new Date(t).toISOString().slice(0, 10) === v;
  }
  function daysBetween(a, b) { return Math.round((Date.parse(b + "T00:00:00Z") - Date.parse(a + "T00:00:00Z")) / DAY_MS); }
  function today(nowMs) { return new Date(nowMs + SGT_MS).toISOString().slice(0, 10); }
  function stamp(nowMs) { return new Date(nowMs + SGT_MS).toISOString().slice(0, 19) + "+08:00"; }
  function isStale(book, nowMs) { return nowMs - Date.parse(book.asOf) > book.staleAfter * 60000; }
  function sum(list, of) { return list.reduce((n, x) => n + of(x), 0); }
  function compare(a, b) { return a < b ? -1 : a > b ? 1 : 0; }

  // ---------- AutoCount's count
  function records(payload, name) {
    const fields = payload[name + "_fields"], rows = payload[name];
    if (!Array.isArray(fields) || !Array.isArray(rows)) throw fail("file_schema", "the file has no " + name);
    return rows.map((r) => Object.fromEntries(fields.map((f, i) => [f, r[i]])));
  }

  /* readOrderFile(payload): the hourly file as {asOf, staleAfter, orders: Map key -> order, noOrder}. Each order's
   * lines is a Map item -> {ordered, received, unlinked, invoiced, open, receipts}; received includes the units of
   * receipts with no order link (unlinked) and of purchase invoices (invoiced). */
  function readOrderFile(payload) {
    if (!payload || payload.schema !== FILE_SCHEMA || payload.schema_version !== 1) throw fail("file_schema", "not an order file this page can read");
    if (isNaN(Date.parse(payload.as_of_local)) || !(payload.stale_after_minutes > 0)) throw fail("file_schema", "the file has no time");
    const info = new Map(records(payload, "items").map((i) => [i.item, i]));
    const about = (code) => {
      const i = info.get(code) || {};
      return { item: code, description: i.description || "", brand: i.brand || "", size: i.size || "",
        sizeOrder: i.size_order === undefined ? null : i.size_order, colour: i.colour || "" };
    };
    const orders = new Map(records(payload, "orders").map((o) => [String(o.key), {
      key: String(o.key), no: o.no, vendor: payload.vendors[o.vendor], day: o.day, state: o.state, lines: new Map() }]));
    for (const l of records(payload, "lines")) {
      orders.get(String(l.order)).lines.set(l.item, Object.assign(about(l.item), {
        ordered: l.ordered, received: l.received, unlinked: 0, invoiced: 0, open: Math.max(l.ordered - l.received, 0), receipts: [] }));
    }
    for (const r of records(payload, "receipts")) {
      const line = orders.get(String(r.order)).lines.get(r.item);
      line.receipts.push({ day: r.day, units: r.units, kind: r.kind });
      if (r.kind === "PI") line.invoiced += r.units;
    }

    // Receipts with no order link, oldest first, to the oldest order that was already placed by then.
    const byAge = [...orders.values()].sort((a, b) => compare(a.day, b.day) || compare(a.no, b.no) || compare(a.key, b.key));
    const noOrder = [];
    const unlinked = records(payload, "unlinked").map((u) => Object.assign(u, { vendor: payload.vendors[u.vendor] }));
    unlinked.sort((a, b) => compare(a.day, b.day) || compare(a.item, b.item));
    for (const u of unlinked) {
      let left = u.units;
      for (const o of byAge) {
        const line = o.lines.get(u.item);
        if (left <= 0 || u.vendor === NO_VENDOR || o.vendor !== u.vendor || o.day > u.day || !line || line.open <= 0) continue;
        const take = Math.min(left, line.open);
        line.unlinked += take; line.received += take; line.open -= take; left -= take;
        line.receipts.push({ day: u.day, units: take, kind: "unlinked" });
      }
      if (left > 0) noOrder.push({ item: u.item, vendor: u.vendor, day: u.day, units: left });
    }
    for (const o of byAge) for (const l of o.lines.values()) l.receipts.sort((a, b) => compare(a.day, b.day));
    return { asOf: payload.as_of_local, staleAfter: payload.stale_after_minutes, orders, noOrder };
  }

  // ---------- the Sheet
  function table(values, headers, tab, gaps) {
    const head = (values && values[0] || []).map(text);
    // New rows are added in this order, so the columns must be in this order too.
    if (headers.some((h, i) => head[i] !== h)) throw fail("sheet_layout", "Row 1 of the " + tab + " tab must be: " + headers.join(", "));
    const rows = values.slice(1).map((cells, i) => {
      const r = { row: i + 2, blank: !(cells || []).some((c) => text(c) !== "") };
      headers.forEach((h, j) => { r[h] = text((cells || [])[j]); });
      return r;
    });
    const gap = rows.findIndex((r) => r.blank);
    if (gap >= 0 && rows.slice(gap).some((r) => !r.blank)) gaps.push({ tab, row: rows[gap].row });
    return rows.filter((r) => !r.blank);
  }

  /* parseSheet(deliveryRows, itemRows): {events, problems, gaps}. gaps: the first empty row of a tab that has rows below
   * it. Google Sheets adds new rows after the first block of rows, so a save would write over the rows below the gap. A row that was damaged by hand is listed in problems
   * (tab, row, why) and left out, so the change before it counts. Item rows without their delivery row (a save that
   * stopped half way) are ignored. */
  function parseSheet(deliveryValues, itemValues) {
    const problems = [], events = [], gaps = [], items = new Map(), changes = new Map(), orderOf = new Map();
    const problem = (tab, r, why) => { problems.push({ tab, row: r.row, why, change: r.change_id }); };
    for (const r of table(itemValues, ITEM_HEADERS, "Delivery items", gaps)) {
      const units = number(r.units), at = number(r.received_at_save);
      if (!ID.test(r.change_id) || r.item === "" || units === null || at === null) { problem("Delivery items", r, "a value is missing or not a number"); continue; }
      const rows = items.get(r.change_id) || new Map(), had = rows.get(r.item);
      if (had && (had.units !== units || had.at !== at)) { problem("Delivery items", r, "the same item twice in one change"); continue; }
      items.set(r.change_id, rows.set(r.item, { units, at }));
    }
    for (const r of table(deliveryValues, DELIVERY_HEADERS, "Deliveries", gaps)) {
      if (changes.has(r.change_id)) continue;                 // the same change written twice counts once
      const units = number(r.units), count = number(r.item_rows), based = r.based_on.split(/\s+/).filter(Boolean);
      const own = items.get(r.change_id) || new Map();
      const base = based.map((c) => changes.get(c)).find((e) => e && e.id === r.delivery_id);
      const why = !ID.test(r.change_id) || !ID.test(r.delivery_id) ? "the ids are not readable"
        : !STATES.includes(r.state) ? "unknown state"
          : !/^\d+$/.test(r.po_key) || (orderOf.has(r.delivery_id) && orderOf.get(r.delivery_id) !== r.po_key) ? "the order key does not fit"
            : r.state === "active" && !validDay(r.expected_date) ? "the expected date is not a date (YYYY-MM-DD)"
              : isNaN(Date.parse(r.saved_at)) || isNaN(Date.parse(r.data_as_of)) ? "the save time is not readable"
                : units === null || count === null ? "the units are not a number"
                  : own.size !== count ? "its item rows are missing"
                    : count > 0 && sum([...own.values()], (i) => i.units) !== units ? "its item rows do not add up to its units"
                      : r.state === "checked" && (units !== 0 || count === 0 || orderOf.has(r.delivery_id) || !SETTLED_BY_HAND.includes(r.note)) ? "it is not a check the page wrote"
                      : count === 0 && !base ? "the change it builds on is missing" : "";
      if (why) { problem("Deliveries", r, why); continue; }
      const e = { id: r.delivery_id, version: number(r.version) || 1, basedOn: based, poKey: r.po_key, poNo: r.po_no, vendor: r.vendor,
        date: r.expected_date, note: r.note, state: r.state, units, itemRows: count, by: r.saved_by, at: r.saved_at,
        asOf: Date.parse(r.data_as_of), change: r.change_id, items: own };
      changes.set(e.change, e);
      orderOf.set(e.id, e.poKey);
      events.push(e);
    }
    return { events, problems, gaps };
  }

  // ---------- replay
  function total(units) { return sum([...units.values()], (n) => n); }

  /* What the saved changes knew of each order item, and the deliveries of its order. By order item:
   *   levels: {at, now, asOf, checked}. at: the units received that the entries have been counted against. now: the received
   *     count of the newest save. When a receipt is reversed now goes below at; at stays, so the receipt keyed again takes
   *     nothing off another entry. checked: the count at which someone marked the reversal as checked, or null.
   *   doubts: {from, asOf}: units received above `from` may have come off the wrong entry. Either a change took the item off
   *     a delivery while the hourly file had no count for it, or a change set its units on an older file than the one before it.
   *   clashes: the entries covered more than was open when they were saved. Units that came after all are no clash.
   *   linkChecked: the received count at which someone last marked its receipts with no order link as checked.
   * ordered(poKey, item): the units ordered now. */
  class Ledger {
    constructor(ordered) {
      this.ordered = ordered; this.deliveries = new Map(); this.levels = new Map(); this.doubts = new Map(); this.clashes = new Set(); this.linkChecked = new Map();
      this.changes = new Map(); this.history = [];
    }

    ofOrder(poKey) { return [...this.deliveries.values()].filter((d) => d.poKey === poKey); }
    level(poKey, item) { return this.levels.get(poKey + "|" + item) || null; }

    // Units received since the last known count come off the deliveries as they stand now, earliest date first.
    receive(poKey, item, received) {
      const level = this.level(poKey, item);
      if (!level || received <= level.at) return;
      let from = level.at, left = received - level.at;
      level.at = received;
      const waiting = this.ofOrder(poKey).filter((d) => d.now.state === "active" && (d.left.get(item) || 0) > 0)
        .sort((a, b) => compare(a.now.date, b.now.date) || a.seq - b.seq);
      for (const d of waiting) {
        const take = Math.min(left, d.left.get(item));
        if (take <= 0) break;
        for (const units of d.versions.values()) if (units.has(item)) units.set(item, Math.max(units.get(item) - take, 0));
        from += take; left -= take;
        d.arrived.set(item, { units: ((d.arrived.get(item) || {}).units || 0) + take, upTo: from });
      }
    }

    // Someone put units of a reversed receipt back on an entry, own: they are to come again, so they leave what had arrived:
    // on that entry first, then where the last units came off.
    putBack(poKey, item, own, units) {
      if (units <= 0) return;
      const level = this.level(poKey, item), all = this.ofOrder(poKey).filter((d) => d.arrived.has(item)).sort((a, b) => (b === own) - (a === own) || b.arrived.get(item).upTo - a.arrived.get(item).upTo);
      level.at -= units;
      for (const d of all) {
        const came = d.arrived.get(item), take = Math.min(units, came.units, d === own ? units : Math.max(came.upTo - level.at, 0));
        units -= take;
        if (take === came.units) d.arrived.delete(item);
        else d.arrived.set(item, { units: came.units - take, upTo: Math.min(came.upTo, level.at) });
      }
    }

    doubt(key, from, asOf) {
      const had = this.doubts.get(key) || { from, asOf };
      this.doubts.set(key, { from: Math.min(had.from, from), asOf: Math.max(had.asOf, asOf) });
    }

    apply(e) {
      const settles = e.state === "checked" ? e.note : "";      // only the check the person was shown
      this.changes.set(e.change, e);
      const was = this.deliveries.get(e.id), bases = was ? e.basedOn.filter((c) => was.versions.has(c)) : [];
      // First what arrived before this save, off the deliveries as they were then. A new delivery joins them after that.
      for (const [item, i] of e.items) {
        const key = e.poKey + "|" + item, level = this.level(e.poKey, item);
        if (settles === "no_link") this.linkChecked.set(key, i.at);
        if (!level) { this.levels.set(key, { at: i.at, now: i.at, asOf: e.asOf, checked: null }); continue; }
        this.receive(e.poKey, item, i.at);
        // stated: this save sets the item's units. Else it only carries the item's count along.
        const before = bases.map((c) => was.versions.get(c).get(item) || 0), stated = !settles && e.state !== "removed" && !before.includes(i.units);
        if (e.asOf >= level.asOf) {
          level.now = i.at;
          if (settles === "reversed") level.checked = i.at;
          else if (level.checked !== null) level.checked = Math.max(level.checked, i.at);   // less than this save knew is a new reversal
          if (stated) this.putBack(e.poKey, item, was, Math.min(level.at - i.at, Math.max(i.units - Math.max(0, ...before), 0)));
        } else if (stated && i.at < level.now) this.doubt(key, i.at, level.asOf);           // it did not know of the units that came since its file
        const doubt = this.doubts.get(key);
        // Setting units does not settle a doubt: a save made in the same moment may not have seen the entry it is about.
        if (doubt && e.asOf >= doubt.asOf && (settles === "unsure" || level.at <= doubt.from)) this.doubts.delete(key);   // or nothing had arrived
        level.asOf = Math.max(level.asOf, e.asOf);              // a page that still held an older file changes nothing
      }
      if (settles) {
        this.history.unshift({ id: e.id, poKey: e.poKey, poNo: e.poNo, vendor: e.vendor, by: e.by, at: e.at, before: null, what: "checked", after: null, item: [...e.items.keys()].join(", "), check: settles });
        return;
      }
      if (e.itemRows || e.state === "removed") {
        for (const c of bases) if (was.events.get(c).state === "active") {
          for (const [item, left] of was.versions.get(c)) if (left > 0 && !e.items.has(item)) this.doubt(e.poKey + "|" + item, this.level(e.poKey, item).at, e.asOf);
        }
      }
      const held = was && was.now.state !== "removed" ? was.left : new Map();
      const d = was || { id: e.id, poKey: e.poKey, seq: this.deliveries.size, heads: [], versions: new Map(), events: new Map(), arrived: new Map() };
      const base = e.basedOn.find((c) => d.versions.has(c));
      const before = base ? { date: d.events.get(base).date, units: total(d.versions.get(base)), note: d.events.get(base).note } : null;
      d.left = e.itemRows ? new Map([...e.items].map(([item, i]) => [item, i.units])) : new Map(d.versions.get(base));
      d.versions.set(e.change, d.left);
      d.events.set(e.change, e);
      d.heads = d.heads.filter((c) => !e.basedOn.includes(c)).concat(e.change);
      d.now = e;
      this.deliveries.set(e.id, d);
      const all = this.ofOrder(e.poKey);
      for (const [item, left] of d.left) {
        const key = e.poKey + "|" + item, over = sum(all, (x) => (x.now.state === "removed" ? 0 : x.left.get(item) || 0)) > Math.max(this.ordered(e.poKey, item) - this.level(e.poKey, item).now, 0);
        if (!over) this.clashes.delete(key);
        else if (left > (held.get(item) || 0)) this.clashes.add(key);
      }
      this.history.unshift({ id: e.id, poKey: e.poKey, poNo: e.poNo, vendor: e.vendor, by: e.by, at: e.at, before,
        what: e.state === "removed" ? "removed" : e.state === "not_coming" ? "not_coming" : before ? "changed" : "added",
        after: e.state === "removed" ? null : { date: e.date, units: total(d.left), note: e.note } });
    }
  }

  function dayReached(receipts, upTo) {
    let n = 0;
    for (const r of receipts) { n += r.units; if (n >= upTo) return r.day; }
    return null;
  }

  /* position(book, sheet, day): everything the page shows on that day. Totals leave out cancelled and removed orders.
   * One order that cannot be worked out must not stop the page for everyone: it is left out of every count and listed in
   * faults (poKey, no, vendor), which the page shows. Orders never depend on each other, so the others stay right. */
  function position(book, sheet, day) {
    const only = (keep) => workOut(Object.assign({}, book, { orders: new Map([...book.orders].filter(([key]) => keep(key))) }),
      Object.assign({}, sheet, { events: sheet.events.filter((e) => keep(e.poKey)) }), day);
    try { return Object.assign(workOut(book, sheet, day), { faults: [] }); } catch (err) {
      const faults = [];
      for (const key of new Set([...book.orders.keys(), ...sheet.events.map((e) => e.poKey)])) {
        try { only((k) => k === key); } catch (e) {
          const o = book.orders.get(key) || {}, last = sheet.events.filter((x) => x.poKey === key).pop() || {};
          faults.push({ poKey: key, no: o.no || last.poNo || key, vendor: o.vendor || last.vendor || "" });
        }
      }
      if (!faults.length) throw err;                          // not the fault of one order: the page says so and stops
      return Object.assign(only((k) => !faults.some((f) => f.poKey === k)), { faults });
    }
  }

  function workOut(book, sheet, day) {
    const ledger = new Ledger((poKey, item) => { const o = book.orders.get(poKey), l = o && o.lines.get(item); return l ? l.ordered : 0; });
    sheet.events.forEach((e) => ledger.apply(e));
    const saved = new Map([...ledger.levels].map(([k, l]) => [k, l.now]));
    const reversed = new Set(), unsure = new Set();
    for (const [key, level] of ledger.levels) {
      const cut = key.indexOf("|"), poKey = key.slice(0, cut), item = key.slice(cut + 1);
      const order = book.orders.get(poKey), line = order && order.lines.get(item);
      if (!line) continue;
      const known = level.checked === null ? level.at : Math.min(level.checked, level.at);
      if (line.received < known && Date.parse(book.asOf) >= level.asOf) reversed.add(key);
      if (ledger.doubts.has(key) && line.received > ledger.doubts.get(key).from) unsure.add(key);
      ledger.receive(poKey, item, line.received);
    }

    const deliveries = [], byId = {}, byChange = Object.fromEntries(ledger.changes);
    for (const d of ledger.deliveries.values()) {
      const order = book.orders.get(d.poKey), gone = !order || order.state === "cancelled";
      if (order && order.state === "closed") for (const units of d.versions.values()) for (const item of units.keys()) units.set(item, 0);
      const active = d.now.state === "active", codes = new Set([...d.left.keys(), ...d.arrived.keys()]);
      const items = [...codes].sort().map((item) => {
        const came = d.arrived.get(item), line = order && order.lines.get(item), left = d.now.state === "removed" ? 0 : d.left.get(item) || 0;
        return { item, left, arrived: came ? came.units : 0, day: came && line ? dayReached(line.receipts, came.upTo) : null };
      }).filter((i) => i.left > 0 || i.arrived > 0 || (order && order.state === "closed"));
      const left = sum(items, (i) => i.left), arrived = sum(items, (i) => i.arrived), days = items.map((i) => i.day);
      const arrivedDay = left === 0 && days.length && days.every(Boolean) ? days.reduce((a, b) => (a > b ? a : b)) : null;
      const lateDays = active && !gone && left > 0 && d.now.date < day ? daysBetween(d.now.date, day) : 0;
      const row = { id: d.id, poKey: d.poKey, poNo: order ? order.no : d.now.poNo, vendor: order ? order.vendor : d.now.vendor,
        state: d.now.state, date: d.now.date, note: d.now.note, by: d.now.by, at: d.now.at, version: d.now.version, heads: d.heads.slice(),
        items, left, arrived, arrivedDay, lateDays,
        choices: d.heads.length < 2 ? [] : d.heads.map((c) => { const e = d.events.get(c); return { change: c, by: e.by, at: e.at, date: e.date, note: e.note,
          state: e.state, units: total(d.versions.get(c)), items: Object.fromEntries(d.versions.get(c)) }; }),
        status: gone ? "gone" : d.now.state === "not_coming" ? "not_coming" : left === 0 ? (arrivedDay && arrivedDay < d.now.date ? "early" : "arrived")
          : lateDays ? "late" : arrived > 0 ? "part" : "upcoming" };
      byId[d.id] = row;
      if (d.now.state !== "removed" || arrived > 0 || row.choices.length) deliveries.push(row);
    }
    deliveries.sort((a, b) => compare(a.date, b.date) || compare(a.at, b.at));

    const orders = [], astray = [];
    for (const o of book.orders.values()) {
      if (o.state !== "open" && o.state !== "received") continue;
      const mine = deliveries.filter((d) => d.poKey === o.key), coming = mine.filter((d) => d.state === "active");
      const lines = new Map([...o.lines].map(([item, l]) => [item, Object.assign({}, l, { dated: 0, late: 0, dropped: 0, entries: 0, next: null })]));
      const lineOf = (item) => {                              // an item taken off the order (offOrder) still shows its dates
        if (!lines.has(item)) lines.set(item, { item, offOrder: true, description: "", brand: "", size: "", sizeOrder: null, colour: "", ordered: 0, received: 0,
          unlinked: 0, invoiced: 0, open: 0, receipts: [], dated: 0, late: 0, dropped: 0, entries: 0, next: null });
        return lines.get(item);
      };
      for (const d of coming) for (const i of d.items) {
        if (i.left <= 0) continue;
        const l = lineOf(i.item);
        l.dated += i.left;
        l.entries += 1;
        if (d.lateDays) l.late += i.left;
        if (!l.next || d.date < l.next) l.next = d.date;
      }
      for (const d of mine) if (d.state === "not_coming") for (const i of d.items) {
        if (i.left <= 0) continue;
        const l = lineOf(i.item);
        l.dropped += i.left;
        l.entries += 1;
      }
      for (const l of lines.values()) {
        const key = o.key + "|" + l.item;
        l.notComing = Math.min(l.dropped, Math.max(l.open - l.dated, 0));
        l.undated = Math.max(l.open - l.dated - l.notComing, 0);
        // "Not coming" entries may be more than is open: their units came after all. Entries that never fitted together may not.
        l.check = reversed.has(key) ? "reversed" : unsure.has(key) ? "unsure"
          : l.dated > l.open || (l.entries > 1 && l.dated + l.dropped > l.open && ledger.clashes.has(key)) ? "over" : "";
        l.savedLevel = saved.has(key) ? saved.get(key) : null;
        if (l.unlinked > 0 && l.dropped > l.notComing && ledger.linkChecked.get(key) !== l.received) astray.push({ order: o, line: l });
        delete l.dropped;
        delete l.entries;
      }
      const list = [...lines.values()].sort((a, b) => compare(a.item, b.item));
      orders.push(Object.assign({ key: o.key, no: o.no, vendor: o.vendor, day: o.day, state: o.state, lines: list }, totals(list)));
    }
    // A receipt with no order link stays on the oldest open order, whatever people enter, so it never moves between orders by
    // itself. Where it used up units marked as not coming there, and another order still waits for some, both ask for a check.
    for (const { order, line } of astray) {
      const last = line.receipts.filter((r) => r.kind === "unlinked").pop().day;
      const others = orders.filter((o) => o.key !== order.key && o.vendor === order.vendor && o.day <= last)
        .flatMap((o) => o.lines.filter((l) => l.item === line.item && l.open > l.notComing));
      if (others.length) for (const [l, check] of [[line, "no_link"], ...others.map((x) => [x, "no_link_other"])]) l.check = l.check || check;
    }
    orders.sort((a, b) => compare(a.vendor, b.vendor) || compare(a.day, b.day) || compare(a.no, b.no));

    const vendors = new Map();
    for (const o of orders) for (const l of o.lines) {
      if (l.open <= 0 && l.dated <= 0) continue;
      const v = vendors.get(o.vendor) || { name: o.vendor, items: new Map() };
      vendors.set(o.vendor, v);
      const i = v.items.get(l.item) || { item: l.item, description: l.description, brand: l.brand, size: l.size, sizeOrder: l.sizeOrder,
        colour: l.colour, open: 0, dated: 0, undated: 0, notComing: 0, late: 0, next: null, orders: [] };
      v.items.set(l.item, i);
      for (const k of ["open", "dated", "undated", "notComing", "late"]) i[k] += l[k];
      if (l.next && (!i.next || l.next < i.next)) i.next = l.next;
      i.orders.push({ key: o.key, no: o.no, open: l.open, dated: l.dated, undated: l.undated });
    }
    const vendorRows = [...vendors.values()].map((v) => { const list = [...v.items.values()].sort((a, b) => compare(a.item, b.item));
      return Object.assign({ name: v.name, items: list }, totals(list)); });
    return { day, asOf: book.asOf, totals: totals(vendorRows), vendors: vendorRows, orders, deliveries, byId, byChange,
      history: ledger.history, problems: sheet.problems, gaps: sheet.gaps, noOrder: book.noOrder };
  }
  function totals(rows) {
    return { open: sum(rows, (r) => r.open), dated: sum(rows, (r) => r.dated), undated: sum(rows, (r) => r.undated),
      late: sum(rows, (r) => r.late), notComing: sum(rows, (r) => r.notComing) };
  }

  // ---------- saving
  /* roomFor(view, poKey, item, id): the units delivery id (null for a new one) may hold of this order item. */
  function roomFor(view, poKey, item, id) {
    const order = view.orders.find((o) => o.key === poKey), line = order && order.lines.find((l) => l.item === item);
    if (!line) return 0;
    const own = id && view.byId[id] ? view.byId[id] : null, mine = own ? (own.items.find((i) => i.item === item) || { left: 0 }).left : 0;
    const dated = line.dated - (own && own.state === "active" ? mine : 0);
    const dropped = Math.max(line.notComing - (own && own.state === "not_coming" ? mine : 0), 0);
    return Math.max(line.open - dated - dropped, 0);
  }

  /* shown(view, poKey, id, change): what a screen shows that a save rests on, {item: {left, received}}. left: the units
   * to come on delivery id (null: a new one), or on its version `change` when someone picks one of two. received:
   * AutoCount's count of that order item. dated, undated, notComing: its counts over all entries, which "Mark as checked"
   * confirms. A draft carries it as `seen`, taken when the person started. */
  function shown(view, poKey, id, change) {
    const own = id ? view.byId[id] : null, order = view.orders.find((o) => o.key === poKey), out = {};
    const version = own && change ? own.choices.find((c) => c.change === change) : null;
    for (const l of order ? order.lines : []) out[l.item] = { left: 0, received: l.received, dated: l.dated, undated: l.undated, notComing: l.notComing };
    for (const [item, left] of version ? Object.entries(version.items) : own ? own.items.map((i) => [i.item, i.left]) : []) {
      out[item] = Object.assign({ received: 0 }, out[item], { left });
    }
    return out;
  }

  /* changed(view, draft): [] or one error that lists the items whose counts moved since `seen`: units came off (or
   * back to) this delivery, or AutoCount received some of an item whose units the person entered. Saving such a draft
   * would put arrived units back. For "Mark as checked": any count of the item, as the person confirms them all. */
  function changed(view, draft) {
    const now = shown(view, draft.poKey, draft.id, draft.pick), seen = draft.seen, items = draft.items || {}, none = { left: 0, received: 0 };
    const list = [...new Set([...Object.keys(seen), ...Object.keys(now), ...Object.keys(items)])].sort().map((item) => ({ item, was: seen[item] || none, now: now[item] || none }));
    if (draft.state === "checked") {
      const other = list.filter((m) => m.item in items && ["received", "dated", "undated", "notComing"].some((k) => m.was[k] !== m.now[k]));
      return other.length ? [{ code: "changed", message: "The counts of this item changed after you opened this. Look at them again, then mark it.", items: other }] : [];
    }
    const moved = list.filter((m) => m.was.left !== m.now.left
      || (draft.state !== "removed" && (items[m.item] || 0) !== m.was.left && m.was.received !== m.now.received));
    return moved.length ? [{ code: "changed", message: "The received count in AutoCount changed after you opened this. Check the units, then save again.", items: moved }] : [];
  }

  /* checkDraft(view, draft): [] when it can be saved, else {code, message, items?} each. draft: {id (none: new),
   * basedOn (the heads the person had open), seen (from shown), pick (the version chosen, when settling two changes),
   * poKey, state, date, note, items: {code: units}}. "Mark as checked" is a draft with no id, state "checked",
   * items {code: 0} and the check the person was shown as its note. */
  function checkDraft(view, draft) {
    const errors = [], own = draft.id ? view.byId[draft.id] : null;
    const add = (code, message, items) => errors.push(items ? { code, message, items } : { code, message });
    if (view.gaps.length) {
      add("gap", view.gaps.map((g) => g.tab + " row " + g.row + " is empty, with rows below it").join("; ") + ". A save could write over those rows. Ask the automation owner to delete the empty row, then save again.");
      return errors;
    }
    if (view.faults.some((f) => f.poKey === draft.poKey)) {
      add("fault", "The page could not work out the counts of this order, so nothing can be saved for it. Tell the automation owner.");
      return errors;
    }
    if (draft.id && !own) {
      add("gone", "This delivery is no longer in the Sheet, or its row there was changed by hand. Select Cancel, then Reload.");
      return errors;
    }
    if (draft.id && own.heads.slice().sort().join(" ") !== (draft.basedOn || []).slice().sort().join(" ")) {
      add("newer", "Someone changed this delivery after you opened it. Check their version below, then save again.");
      return errors;
    }
    if (draft.state === "removed") return changed(view, draft);
    const order = view.orders.find((o) => o.key === draft.poKey), note = text(draft.note);
    if (draft.state === "checked") {                          // also on an order received in full: a check must never stay for good
      const waits = order && SETTLED_BY_HAND.includes(note) && Object.keys(draft.items).every((item) => order.lines.some((l) => l.item === item && l.check === note));
      if (!waits) add("no_check", "This item no longer needs this check. Someone else may have settled it.");
      return waits ? changed(view, draft) : errors;
    }
    if (!order || order.state !== "open") {
      add("order", "This order has nothing left to come in AutoCount.");
      return errors;
    }
    errors.push(...changed(view, draft));
    if (errors.length) return errors;
    if (draft.state === "active") {
      if (!validDay(text(draft.date))) add("date", "Pick the expected date.");
      else if (draft.date < view.day && !(own && (own.date === draft.date || own.choices.some((c) => c.date === draft.date)))) add("date_past", "The expected date has passed. Pick today or later.");
    } else if (note === "") add("note", "Write a note: why are these units not coming?");
    if (note.length > NOTE_MAX || FORMULA.test(note) || /[\u0000-\u001f]/.test(note)) add("note", "Keep the note to one line of " + NOTE_MAX + " characters that does not start with =, +, - or @.");
    const items = Object.entries(draft.items || {});
    if (!items.length) add("no_items", "Pick at least one item.");
    const bad = [], over = [];
    for (const [item, units] of items) {
      const max = roomFor(view, draft.poKey, item, draft.id);
      if (typeof units !== "number" || !(units > 0) || !(Number.isInteger(units) || units === max)) bad.push({ item, units });
      else if (units > max) over.push({ item, units, max });
    }
    if (bad.length) add("units", "Units must be whole numbers above 0.", bad);
    if (over.length) add("over", "More units than are still open without a date.", over);
    return errors;
  }

  /* draftRows(view, draft, meta): the Sheet rows of a draft that passed checkDraft: {delivery: [cells], items: [[cells]]}.
   * Write the items first and the delivery row last: without its delivery row a change does not count.
   * The items are every one the delivery, or one of its two versions, holds or has received units of, not only those still
   * to come: see the top of this file. An item the hourly file has no count for is left out, never written as 0 received.
   * No item rows are needed when the items and units are as they were and nothing has arrived since the last save. */
  function draftRows(view, draft, meta) {
    const own = draft.id ? view.byId[draft.id] : null, id = draft.id || meta.id, removed = draft.state === "removed";
    const before = own ? Object.fromEntries(own.items.filter((i) => i.left > 0).map((i) => [i.item, i.left])) : {};
    const units = removed ? before : draft.items, codes = [...new Set([...(own ? own.items.map((i) => i.item).concat(own.choices.flatMap((c) => Object.keys(c.items))) : []), ...Object.keys(units)])].sort();
    const order = view.orders.find((o) => o.key === draft.poKey), lines = new Map((order ? order.lines : []).filter((l) => !l.offOrder).map((l) => [l.item, l]));
    const same = own && !removed && own.heads.length === 1 && codes.every((c) => units[c] === before[c] && lines.has(c) && lines.get(c).savedLevel === lines.get(c).received);
    const counted = same ? [] : codes.filter((c) => lines.has(c)), items = counted.map((c) => [meta.change, id, c, units[c] || 0, lines.get(c).received]);
    const from = own || { version: 0, heads: [], poNo: order.no, vendor: order.vendor };
    const date = draft.state === "active" ? draft.date : removed ? own.date : "", note = removed ? own.note : text(draft.note);
    return { delivery: [id, from.version + 1, from.heads.join(" "), draft.poKey, order ? order.no : from.poNo, order ? order.vendor : from.vendor,
      date, note, draft.state, sum(items.length ? counted : codes, (c) => units[c] || 0), items.length, meta.by, meta.at, view.asOf, meta.change], items };
  }

  /* outcome(view, rows): what happened to a save, from the Sheet as read back. result: saved; still (marked as checked, but
   * the item's count changed in the same moment, so the check stays); two_changes (someone
   * saved the same delivery in the same moment, both are kept); over (someone else's save in the same moment makes
   * the entries, dates and "not coming" together, cover more than is open; items lists which); missing (it is not in
   * the Sheet); fault (the counts of its order cannot be worked out); changed_by_sheet (the Sheet holds other values
   * than were written, for example a code read as a number). */
  function outcome(view, rows) {
    const cell = (name) => text(rows.delivery[DELIVERY_HEADERS.indexOf(name)]), change = cell("change_id"), e = view.byChange[change];
    if (view.faults.some((f) => f.poKey === cell("po_key"))) return { result: "fault" };
    if (!e) return { result: view.problems.some((p) => p.change === change) ? "changed_by_sheet" : "missing" };
    const kept = e.date === cell("expected_date") && e.state === cell("state") && e.poKey === cell("po_key") && e.note === cell("note")
      && e.basedOn.join(" ") === cell("based_on") && e.items.size === rows.items.length
      && rows.items.every((r) => { const i = e.items.get(String(r[2])); return i && i.units === r[3] && i.at === r[4]; });
    if (!kept) return { result: "changed_by_sheet" };
    const d = view.byId[e.id], order = view.orders.find((o) => o.key === e.poKey);
    if (e.state === "checked") return { result: order && order.lines.some((l) => e.items.has(l.item) && l.check === e.note) ? "still" : "saved" };
    if (d.heads.length > 1) return { result: "two_changes" };
    const mine = new Set(d.items.map((i) => i.item));
    const over = order ? order.lines.filter((l) => l.check === "over" && mine.has(l.item)).map((l) => l.item) : [];
    return over.length ? { result: "over", items: over } : { result: "saved" };
  }

  return { DELIVERY_HEADERS, ITEM_HEADERS, NOTE_MAX, SETTLED_BY_HAND, readOrderFile, parseSheet, position, roomFor, shown, changed, checkDraft, draftRows, outcome,
    isStale, today, stamp };
});
