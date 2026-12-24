/* Random play for the delivery rules (tests/test_xb_deliveries.py, tests/test_delivery_tracker_page.py). Fake data only.
 *
 * node delivery_tracker_random_play.js <xb_deliveries.js> <games> [first game] [keep every nth end state]
 *
 * Each game is one made-up Sheet and order file. Three people date units, mark them as not coming, change, remove and
 * settle entries and mark checks as checked, from fresh and from old screens, alone and in the same moment, also when one of
 * them read the hourly file before it was replaced. Between saves goods arrive (linked, by
 * invoice, with no order link) or are reversed, orders are cut, raised, renumbered, cancelled, closed or gone, items
 * leave and join orders, and now and then someone edits the Sheet by hand. The same game number always plays the same.
 *
 * After every step the page's own path is run (readOrderFile, parseSheet, position). Printed: {games, steps, saves,
 * did, judged, pressed, bad, kept}. bad lists what broke a rule: the page stopped, an order was left out, a count that does not
 * add up without a check, an undamaged save not found again, arrived units put back, a check that went though nobody marked
 * it as checked (or, for a reversed receipt, set that item's units), or a delivery whose units to come
 * or arrived differ from its own running count (Truth below; judged says how often one was compared), or a "Mark as checked"
 * that changes how later units are counted (pressed says how often that was compared). kept: end states
 * for the page test.
 */
"use strict";
const D = require(require("path").resolve(process.argv[2]));
const GAMES = Number(process.argv[3] || 100), FIRST = Number(process.argv[4] || 1), KEEP = Number(process.argv[5] || 0);
const HOUR = 3600000, START = Date.parse("2026-12-22T07:00:00Z");
const DAYS = ["2026-12-22", "2026-12-24", "2027-01-08", "2027-01-15"], PEOPLE = ["u-ann", "u-ben", "u-cat"], ITEMS = ["AAA", "BBB", "0012"];
let seed = 1;
function rnd(n) { seed = (Math.imul(seed, 1103515245) + 12345) & 0x7fffffff; return (seed >>> 8) % n; }
function pick(list) { return list[rnd(list.length)]; }

/* A running count of every delivery, kept apart from the page's rules: each arrival comes off at the moment the hourly
 * file first shows it (earliest date first, then first saved), and each save replaces what its delivery still holds. */
class Truth {
  constructor() { this.deliveries = new Map(); this.counted = new Map(); this.open = new Map(); }
  // An order is no longer judged once a receipt was reversed, or once the page itself said it cannot be sure.
  stop(poKey) { this.open.set(poKey, false); }
  judges(poKey) { return this.open.get(poKey) !== false; }
  read(book) {
    for (const o of book.orders.values()) for (const [item, l] of o.lines) {
      const key = o.key + "|" + item, came = l.received - (this.counted.get(key) || 0);
      this.counted.set(key, l.received);
      if (came < 0) this.stop(o.key);
      let left = Math.max(came, 0);
      const waiting = [...this.deliveries.values()].filter((d) => d.poKey === o.key && d.state === "active" && d.left[item] > 0)
        .sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.seq - b.seq));
      for (const d of waiting) {
        const take = Math.min(left, d.left[item]);
        d.left[item] -= take; left -= take;
        d.arrived[item] = (d.arrived[item] || 0) + take;
      }
    }
  }
  saved(id, draft) {
    const d = this.deliveries.get(id) || { poKey: draft.poKey, seq: this.deliveries.size, arrived: {} };
    this.deliveries.set(id, Object.assign(d, { state: draft.state, date: draft.date, left: draft.state === "removed" ? {} : Object.assign({}, draft.items) }));
  }
}

class World {
  constructor() {
    this.hour = 0; this.ids = 0; this.damaged = false; this.truth = new Truth();
    this.missed = false;          // an order or item was missing from the file for a while, so its count was not known
    this.sheet = { deliveries: [D.DELIVERY_HEADERS.slice()], items: [D.ITEM_HEADERS.slice()] };
    this.unlinked = [];
    this.before = null;           // the hourly file before the last change
    this.checks = new Map();      // "order|item" -> {check, received} as last shown
    this.set = new Set(); this.marked = new Set();   // "order|item" whose units someone set, and those marked as checked, since then
    this.orders = [1, 2, 3].map((n) => ({ key: String(100 + n), no: "PO-FAKE-0" + n, vendor: n === 3 ? 1 : 0, day: "2026-11-0" + n, state: "", gone: false,
      lines: new Map(ITEMS.filter(() => rnd(4) > 0).map((i) => [i, { ordered: 4 + rnd(9), receipts: [] }])) }));
  }
  now() { return START + this.hour * HOUR; }
  day() { return D.today(this.now()); }
  id(prefix) { this.ids += 1; return prefix + "-" + this.ids; }
  received(line) { return line.receipts.reduce((n, r) => n + r.units, 0); }
  // As scripts/autocount_purchase_orders.py writes it: cancelled and closed orders have no lines, receipts only for lines.
  file() {
    const there = this.orders.filter((o) => !o.gone);
    const state = (o) => o.state || (![...o.lines.values()].length ? "closed" : [...o.lines.values()].some((l) => l.ordered > this.received(l)) ? "open" : "received");
    const shown = there.filter((o) => ["open", "received"].includes(state(o))), lines = shown.flatMap((o) => [...o.lines].map(([item, l]) => [o, item, l]));
    return { schema: "xb.ac2.purchase_orders_open", schema_version: 1, as_of_local: D.stamp(this.now()), stale_after_minutes: 70, vendors: ["Vendor A", "Vendor B"],
      orders_fields: ["key", "no", "vendor", "day", "state"], orders: there.map((o) => [o.key, o.no, o.vendor, o.day, state(o)]),
      items_fields: ["item", "description", "brand", "size", "size_order", "colour"], items: ITEMS.map((i) => [i, "Fake " + i, "FAKE-BRD", "", null, ""]),
      lines_fields: ["order", "item", "ordered", "received", "lines"], lines: lines.map(([o, item, l]) => [o.key, item, l.ordered, this.received(l), 1]),
      receipts_fields: ["order", "item", "kind", "day", "units"], receipts: lines.flatMap(([o, item, l]) => l.receipts.map((r) => [o.key, item, r.kind, r.day, r.units])),
      unlinked_fields: ["item", "vendor", "day", "units"], unlinked: this.unlinked, counts: {} };
  }
  look() { if (!this.damaged) this.truth.read(D.readOrderFile(this.file())); }
  view(file) { return D.position(D.readOrderFile(file || this.file()), D.parseSheet(this.sheet.deliveries, this.sheet.items), this.day()); }

  // ---- AutoCount
  change() {
    const o = pick(this.orders), item = pick(ITEMS), line = o.lines.get(item), what = rnd(20);
    this.before = this.file();
    this.hour += 1 + rnd(3);
    if (what < 9 && line) { line.receipts.push({ kind: rnd(4) ? "GR" : "PI", day: this.day(), units: 1 + rnd(5) }); return "arrive"; }
    if (what === 9) { this.unlinked.push([item, rnd(2), this.day(), 1 + rnd(4)]); return "arrive, no order link"; }
    if (what === 10 && line && line.receipts.length) { line.receipts.splice(rnd(line.receipts.length), 1); return "receipt reversed"; }
    if (what === 11 && this.unlinked.length) { this.unlinked.pop(); return "receipt with no order link reversed"; }
    if (what === 12 && line) { line.ordered = Math.max(line.ordered - 1 - rnd(4), 1); return "quantity cut"; }
    if (what === 13 && line) { line.ordered += 1 + rnd(4); return "quantity raised"; }
    if (what === 14 && line) { this.missed = true; o.lines.delete(item); return "item taken off the order"; }
    if (what === 15 && !line) { o.lines.set(item, { ordered: 1 + rnd(9), receipts: [] }); return "item put on the order"; }
    if (what === 16) { o.no += "A"; return "order renumbered"; }
    if (what === 17) { this.missed = true; o.state = o.state ? "" : "cancelled"; return "order cancelled or back"; }
    if (what === 18) { this.missed = true; o.gone = !o.gone; return "order removed or back"; }
    if (what === 19) { this.missed = true; o.state = o.state ? "" : "closed"; return "order closed or back"; }
    return "an hour passes";
  }
  // ---- the Sheet, by hand
  byHand() {
    const tab = this.sheet[rnd(2) ? "deliveries" : "items"], row = 1 + rnd(Math.max(tab.length - 1, 1)), what = rnd(5);
    const empty = tab.findIndex((r) => r.every((c) => c === ""));
    if (empty > 0) { tab.splice(empty, 1); return "empty row deleted"; }
    if (row >= tab.length) return "nothing by hand";
    if (what === 0) { tab.splice(row, 0, []); return "empty row"; }
    this.damaged = true;
    if (what < 3) { tab.splice(row, 1); return "row deleted by hand"; }
    if (what === 3) { tab.push(tab[row].slice()); return "row copied by hand"; }
    tab[row] = tab[row].slice();
    tab[row][rnd(tab[row].length)] = pick(["", "x", "7", "8/1/2027", "d-1", "c-1", "active", "removed"]);
    return "cell changed by hand";
  }
  // ---- people: a draft as the page makes it from the screen a person has open
  draft(v) {
    const open = v.orders.filter((o) => o.state === "open"), mine = v.deliveries.filter((d) => d.state !== "removed"), kind = rnd(9);
    const base = (d, version) => ({ id: d.id, basedOn: d.heads, seen: D.shown(v, d.poKey, d.id, version), poKey: d.poKey });
    const clash = v.deliveries.filter((d) => d.choices.length), waits = v.orders.flatMap((o) => o.lines.filter((l) => D.SETTLED_BY_HAND.includes(l.check)).map((l) => [o, l]));
    if (waits.length && rnd(3) === 0) {
      const [o, l] = pick(waits);
      return { did: "mark as checked", id: null, basedOn: [], seen: D.shown(v, o.key, null), poKey: o.key, state: "checked", note: l.check, items: { [l.item]: 0 } };
    }
    if (clash.length && rnd(2)) {
      const d = pick(clash), c = pick(d.choices);
      return Object.assign(base(d, c.change), { did: "keep", pick: c.change, state: c.state, date: c.date, note: c.note, items: Object.fromEntries(Object.entries(c.items).filter(([, n]) => n > 0)) });
    }
    if (kind < 4 && open.length) {
      const o = pick(open), coming = kind < 2, items = {};
      for (const l of o.lines) { const room = D.roomFor(v, o.key, l.item, null); if (room > 0 && rnd(3)) items[l.item] = rnd(2) ? room : 1 + rnd(room); }
      return { did: coming ? "date" : "not coming", id: null, basedOn: [], seen: D.shown(v, o.key, null), poKey: o.key, state: coming ? "active" : "not_coming",
        date: coming ? pick(DAYS) : "", note: coming ? "" : "Discontinued", items };
    }
    if (!mine.length) return null;
    const d = pick(mine), items = Object.fromEntries(d.items.filter((i) => i.left > 0).map((i) => [i.item, i.left]));
    if (kind === 4) return Object.assign(base(d), { did: "remove", state: "removed" });
    if (kind === 8 && Object.keys(items).length > 1) delete items[pick(Object.keys(items))];
    if (kind === 5 && Object.keys(items).length) items[pick(Object.keys(items))] = 1 + rnd(9);
    return Object.assign(base(d), { did: kind === 5 ? "new units" : kind === 8 ? "item dropped" : "new date", state: d.state, date: d.state === "active" ? pick(DAYS) : "", note: d.note, items });
  }
  add(rows) { this.sheet.items.push(...rows.items); this.sheet.deliveries.push(rows.delivery); }
}

const out = { games: GAMES, steps: 0, saves: 0, judged: 0, pressed: 0, did: {}, bad: [], kept: [] };
let game, log;
function count(what) { out.did[what] = (out.did[what] || 0) + 1; log.push(what); }
function bad(rule, about) { if (out.bad.length < 5) out.bad.push({ rule, game, about: String(about).slice(0, 400), log: log.slice() }); }

function save(w, screens) {
  const people = rnd(6) ? [pick(PEOPLE)] : PEOPLE.slice(0, 2), fresh = w.view(), sent = [], stale = [];
  // Two in the same moment: the hourly file may be replaced between their reads. Either one's rows can land last.
  const older = people.length > 1 && w.before && rnd(2) ? pick(people) : null, received = (book, r) => { const o = book.orders.get(r[0]), l = o && o.lines.get(r[1]); return l ? l.received : null; };
  for (const who of people) {
    const read = who === older ? w.view(w.before) : fresh, screen = who === older || rnd(3) ? read : screens[who] || read, draft = w.draft(screen);
    screens[who] = screen;
    if (!draft) continue;
    const errors = D.checkDraft(read, draft);
    if (errors.length) { count("refused: " + errors[0].code); continue; }
    // A save that only moves a date holds what is still to come now, whatever the screen showed.
    if (draft.did === "new date") {
      const left = new Map(read.byId[draft.id].items.map((i) => [i.item, i.left]));
      for (const [item, n] of Object.entries(draft.items)) if (n !== left.get(item)) bad("arrived units put back", item);
    }
    const rows = D.draftRows(read, draft, { by: who, at: D.stamp(w.now()), change: w.id("c"), id: w.id("d") });
    sent.push(rows);
    if (draft.state !== "checked") w.truth.saved(rows.delivery[0], draft);
    for (const [item, n] of Object.entries(draft.seen)) if (!["checked", "removed"].includes(draft.state) && !draft.pick && (draft.items[item] || 0) !== n.left) w.set.add(draft.poKey + "|" + item);
    if (draft.state === "checked") Object.keys(draft.items).forEach((item) => w.marked.add(draft.poKey + "|" + item + "|" + draft.note));
    if (who === older) {
      // My own count of what this save did not know. The page must say so where it matters; from then on the order is not judged.
      const now = D.readOrderFile(w.file()), then = D.readOrderFile(w.before), order = now.orders.get(draft.poKey), was = then.orders.get(draft.poKey);
      const items = new Set([...(order ? order.lines.keys() : []), ...(was ? was.lines.keys() : [])]);
      if ([...items].some((item) => received(now, [draft.poKey, item]) !== received(then, [draft.poKey, item]))) {
        w.missed = true; w.truth.stop(draft.poKey);
        count("saved on an older file");
        stale.push({ rows, left: Object.fromEntries((fresh.byId[rows.delivery[0]] || { items: [] }).items.map((i) => [i.item, i.left])) });
      }
    }
    out.saves += 1;
    count(draft.did + (people.length > 1 ? ", same moment" : ""));
  }
  if (sent.length && fresh.gaps.length) bad("saved above an empty row", "");
  sent.forEach((rows) => w.add(rows));
  const after = w.view();
  for (const rows of sent) {
    const o = D.outcome(after, rows);
    // After a cell was changed by hand the page may say that the Sheet holds other values, but never that nothing is there.
    if (!["saved", "over", "two_changes"].concat(stale.length || people.length > 1 ? ["still"] : [], w.damaged ? ["changed_by_sheet"] : []).includes(o.result)) bad("an undamaged save is not found again", JSON.stringify(o));
  }
  // Units that arrived after an older file was read, and that a save above it has counted, may not go back onto its delivery unseen.
  const counted = (key, item, n, rows) => w.sheet.items.slice(0, w.sheet.items.indexOf(rows.items[0])).some((r) => r[2] === item && r[4] === n && w.sheet.deliveries.some((x) => x[14] === r[0] && x[3] === key));
  for (const { rows, left } of w.damaged ? [] : stale) for (const [, id, item, , at] of rows.items) {
    const d = after.byId[id], o = after.orders.find((x) => x.key === rows.delivery[3]), l = o && o.lines.find((x) => x.item === item);
    if (!l || l.received <= at || !counted(rows.delivery[3], item, l.received, rows)) continue;
    const now = (d ? d.items.find((i) => i.item === item) : null) || { left: 0 };
    // The other person's save of the same delivery, on the newer file, may have landed last. Both versions are then shown.
    if (now.left > (left[item] || 0) && !l.check && !d.choices.length) bad("a save on an older file put arrived units back, and no check", JSON.stringify([id, item, now.left, l]));
  }
  for (const who of people) screens[who] = after;
}
/* Settling a check stops the question and nothing else. On a copy of the Sheet the check is marked as checked: it goes, and
 * every count is the same as without it, now and when 1 or 4 more units of the item arrive. */
function pressed(w, v, o, l) {
  const draft = { id: null, basedOn: [], seen: D.shown(v, o.key, null), poKey: o.key, state: "checked", note: l.check, items: { [l.item]: 0 } };
  if (v.gaps.length) return;
  const errors = D.checkDraft(v, draft), say = JSON.stringify([o.key, l.item, l.check, l.received]);
  if (errors.length) { bad("a check cannot be settled", say + JSON.stringify(errors)); return; }
  const rows = D.draftRows(v, draft, { by: "u-ann", at: D.stamp(w.now()), change: "c-press", id: "d-press" });
  const marked = D.parseSheet([...w.sheet.deliveries, rows.delivery], [...w.sheet.items, ...rows.items]), left = D.parseSheet(w.sheet.deliveries, w.sheet.items);
  const counts = (x) => JSON.stringify([x.totals, x.deliveries.map((d) => [d.id, d.items]), x.orders.map((q) => q.lines.map((k) => [q.key, k.item, k.dated, k.undated, k.notComing]))]);
  for (const more of [0, 1, 4]) {
    const file = w.file(), line = file.lines.find((r) => r[0] === o.key && r[1] === l.item);
    if (more) { line[3] += more; file.receipts.push([o.key, l.item, "GR", w.day(), more]); }
    const [then, plain] = [marked, left].map((sheet) => D.position(D.readOrderFile(file), sheet, w.day()));
    out.pressed += 1;
    if (counts(then) !== counts(plain)) bad("settling a check changed how " + more + " more units are counted", say);
    if (!more && then.orders.find((q) => q.key === o.key).lines.find((k) => k.item === l.item).check === l.check) bad("a settled check still shows", say);
  }
}
function check(w, v) {
  if (v.faults && v.faults.length) bad("an order is left out", JSON.stringify(v.faults));
  for (const o of v.orders) for (const l of o.lines) {
    const of = (state) => v.deliveries.filter((d) => d.poKey === o.key && d.state === state).reduce((n, d) => n + (d.items.find((i) => i.item === l.item) || { left: 0 }).left, 0);
    const say = JSON.stringify([o.key, l.item, l.open, l.dated, l.notComing, l.undated, l.check]);
    if (![l.open, l.dated, l.notComing, l.undated, l.late].every((n) => Number.isFinite(n) && n >= 0)) bad("a count is not a number", say);
    if (l.dated !== of("active")) bad("the dates do not add up", say);
    if (l.dated + l.notComing + l.undated !== l.open && !l.check) bad("a line does not add up and has no check", say);
    if (l.check === "unsure") { count("said it is not sure"); w.truth.stop(o.key); }
    if (l.check === "unsure" && !w.missed && !w.damaged) bad("not sure, though no count was ever missing", say);
    if (l.check === "no_link") count("no order link, not coming");
    const key = o.key + "|" + l.item, had = w.checks.get(key);
    if (had && !w.damaged && ["reversed", "unsure"].includes(had.check) && !["reversed", "unsure"].includes(l.check) && !l.offOrder && l.received === had.received && !w.marked.has(key + "|" + had.check) && !(had.check === "reversed" && w.set.has(key))) {
      bad("a check went though nobody settled it", say);
    }
    w.checks.set(key, { check: l.check, received: l.received });
  }
  w.set.clear();
  w.marked.clear();
  if (w.damaged) return;
  for (const o of v.orders) for (const l of o.lines) if (D.SETTLED_BY_HAND.includes(l.check)) pressed(w, v, o, l);
  for (const [id, t] of w.truth.deliveries) {
    const o = v.orders.find((x) => x.key === t.poKey), d = v.byId[id];
    if (!o || !w.truth.judges(t.poKey)) continue;
    for (const l of o.lines.filter((x) => x.ordered > 0)) {
      const i = d.items.find((x) => x.item === l.item) || { left: 0, arrived: 0 }, should = [t.left[l.item] || 0, t.arrived[l.item] || 0];
      out.judged += 1;
      if (i.left !== should[0] || i.arrived !== should[1]) bad("a delivery's units are wrong", JSON.stringify({ id, item: l.item, page: [i.left, i.arrived], should }));
    }
  }
}

for (game = FIRST; game < FIRST + GAMES; game++) {
  seed = game * 7919; log = [];
  const w = new World(), screens = {}, hand = rnd(3) === 0;
  for (let s = 0; s < 18; s++) {
    out.steps += 1;
    try {
      if (rnd(5) < 2) { count(w.change()); w.look(); }
      else if (hand && rnd(8) === 0) count(w.byHand());
      else save(w, screens);
      check(w, w.view());
    } catch (e) { bad("the page stops", e && e.stack || e); break; }
  }
  if (KEEP && game % KEEP === 0) out.kept.push({ file: w.file(), tabs: { "Deliveries": w.sheet.deliveries, "Delivery items": w.sheet.items } });
}
process.stdout.write(JSON.stringify(out));
