"""Offline tests for the delivery rules (dashboards/shared/xb_deliveries.js, #292 row 20, docs/delivery_tracker.md).

Node runs the real module. Each scenario starts from a fake hourly order file and an empty Sheet, then plays what
people and AutoCount do: a person saves (through the same check and row builder the page uses), goods arrive, an
order changes. Every vendor, order and item is made up. A missing Node runtime fails the tests.
"""

import copy
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "shared" / "xb_deliveries.js"
RANDOM_PLAY = ROOT / "tests" / "fixtures" / "delivery_tracker_random_play.js"
TODAY = "2026-12-22"

DRIVER = r"""
const D = require(process.argv[1]);
let buf = '';
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('end', () => {
  const s = JSON.parse(buf);
  let file = s.file, today = s.today, n = 0;
  const sheet = { deliveries: [D.DELIVERY_HEADERS.slice()], items: [D.ITEM_HEADERS.slice()] };
  let broken = null;   // an order whose count fails, as a fault in the rules would; "together": only when orders are put side by side
  const look = () => {
    const book = D.readOrderFile(file);
    const saved = D.parseSheet(sheet.deliveries, sheet.items);
    if (broken === 'together') for (const o of book.orders.values()) o.vendor = Symbol('fake');   // cannot be compared
    else if (broken && book.orders.has(broken)) book.orders.get(broken).lines = null;
    else if (broken) for (const e of saved.events) if (e.poKey === broken) e.items = null;
    return D.position(book, saved, today);
  };
  const seen = {};   // what each person has on screen
  const out = [];
  const plain = (v) => ({ totals: v.totals, vendors: v.vendors, orders: v.orders, deliveries: v.deliveries,
    history: v.history, problems: v.problems, faults: v.faults, noOrder: v.noOrder });
  for (const step of s.steps) {
    if (step.do === 'file') file = step.file;
    else if (step.do === 'break') broken = step.order;
    else if (step.do === 'today') today = step.today;
    else if (step.do === 'open') seen[step.who] = look();
    else if (step.do === 'empty') { sheet.deliveries.length = 1; sheet.items.length = 1; }
    else if (step.do === 'raw') { sheet[step.tab].push(step.row); }
    else if (step.do === 'view') out.push(plain(look()));
    else if (step.do === 'sheet') out.push(JSON.parse(JSON.stringify(sheet)));
    else if (step.do === 'save') {
      // blind: this person's check ran before the other person's rows landed (the same moment).
      const mine = seen[step.who] || look();
      const now = step.blind ? mine : look();
      const draft = Object.assign({}, step.draft);
      if (draft.ref) { draft.id = draft.ref; delete draft.ref; }
      if (draft.id) draft.basedOn = mine.byId[draft.id].heads;
      if (draft.state === 'checked') draft.note = mine.orders.filter((o) => o.key === draft.poKey).flatMap((o) => o.lines.filter((l) => l.item in draft.items)).map((l) => l.check)[0];
      draft.seen = D.shown(mine, draft.poKey, draft.id, draft.pick);
      const errors = D.checkDraft(now, draft);
      if (errors.length) { out.push({ saved: false, errors }); continue; }
      n += 1;
      const rows = D.draftRows(now, draft, { by: step.who || 'someone', at: '2026-12-22T15:' + String(n).padStart(2, '0') + ':00+08:00',
        change: 'c-' + n, id: step.id || 'd-' + n });
      if (!step.lost) { sheet.items.push(...rows.items); sheet.deliveries.push(rows.delivery); }
      out.push({ saved: true, itemRows: rows.items.length, change: 'c-' + n, outcome: step.blindResult ? null : D.outcome(look(), rows) });
      delete seen[step.who];
    } else if (step.do === 'outcome') out.push(D.outcome(look(), step.rows));
    else throw new Error('unknown step ' + step.do);
  }
  process.stdout.write(JSON.stringify(out));
});
"""


def book(lines, orders=None, receipts=(), unlinked=(), as_of="2026-12-22T15:00:06+08:00"):
    """A fake hourly file. lines: (order key, item, ordered, received)."""
    orders = orders or [["101", "PO-FAKE-01", 0, "2026-11-17", "open"]]
    codes = sorted({r[1] for r in lines} | {u[0] for u in unlinked})
    return {
        "schema": "xb.ac2.purchase_orders_open", "schema_version": 1, "as_of_local": as_of, "stale_after_minutes": 70,
        "vendors": ["Vendor A", "Vendor B"],
        "orders_fields": ["key", "no", "vendor", "day", "state"], "orders": orders,
        "items_fields": ["item", "description", "brand", "size", "size_order", "colour"],
        "items": [[c, "Fake " + c, "FAKE-BRD", "M", 1, "NAVY"] for c in codes],
        "lines_fields": ["order", "item", "ordered", "received", "lines"], "lines": [list(r) + [1] for r in lines],
        "receipts_fields": ["order", "item", "kind", "day", "units"], "receipts": [list(r) for r in receipts],
        "unlinked_fields": ["item", "vendor", "day", "units"], "unlinked": [list(u) for u in unlinked], "counts": {},
    }


def play(file, *steps, today=TODAY):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps({"file": file, "today": today, "steps": list(steps)}),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


def add(date, items, who="a", order="101", note="", **extra):
    return dict({"do": "save", "who": who, "draft": {"state": "active", "poKey": order, "date": date, "note": note, "items": items}}, **extra)


def edit(ref, who="a", **draft):
    extra = {k: draft.pop(k) for k in ("blind", "lost") if k in draft}
    return dict({"do": "save", "who": who, "draft": dict({"ref": ref, "state": "active", "poKey": "101", "note": ""}, **draft)}, **extra)


def checked(item="FAKE-A", who="a", order="101", **extra):
    """The button "Mark as checked" beside an item."""
    return dict({"do": "save", "who": who, "draft": {"state": "checked", "poKey": order, "items": {item: 0}}}, **extra)


VIEW = {"do": "view"}


def arrive(file, received, day="2026-12-22", kind="GR", hour=16):
    """The next hour's file: received is {item: units received so far} on order 101."""
    new = copy.deepcopy(file)
    new["as_of_local"] = "2026-12-22T%02d:00:06+08:00" % hour
    for line in new["lines"]:
        if line[0] == "101" and line[1] in received:
            more = received[line[1]] - line[3]
            line[3] = received[line[1]]
            if more > 0:
                new["receipts"].append(["101", line[1], kind, day, more])
    return {"do": "file", "file": new}, new


def line(view, item="FAKE-A", order="101"):
    return next(x for x in next(o for o in view["orders"] if o["key"] == order)["lines"] if x["item"] == item)


def delivery(view, ref):
    return next(d for d in view["deliveries"] if d["id"] == ref)


class CountTests(unittest.TestCase):
    def test_dated_units_come_off_the_units_with_no_date(self):
        got = play(book([("101", "FAKE-A", 10, 0), ("101", "FAKE-B", 5, 1)]), VIEW, add("2027-01-05", {"FAKE-A": 6}), VIEW)
        self.assertEqual(got[0]["totals"], {"open": 14, "dated": 0, "undated": 14, "late": 0, "notComing": 0})
        self.assertEqual(got[1]["outcome"]["result"], "saved")
        self.assertEqual(got[2]["totals"], {"open": 14, "dated": 6, "undated": 8, "late": 0, "notComing": 0})
        self.assertEqual((line(got[2])["dated"], line(got[2])["undated"], line(got[2])["next"]), (6, 4, "2027-01-05"))
        (vendor,) = got[2]["vendors"]
        self.assertEqual((vendor["name"], vendor["open"], vendor["dated"]), ("Vendor A", 14, 6))
        self.assertEqual(vendor["items"][0]["orders"], [{"key": "101", "no": "PO-FAKE-01", "open": 10, "dated": 6, "undated": 4}])

    def test_a_receipt_comes_off_the_earliest_delivery_first_then_the_next_then_no_date(self):
        file = book([("101", "FAKE-A", 30, 0)])
        for received, left, undated in ((4, (10, 6), 10), (13, (7, 0), 10), (25, (0, 0), 5)):
            step, _ = arrive(file, {"FAKE-A": received})
            view = play(file, add("2027-01-20", {"FAKE-A": 10}, id="d-late"), add("2027-01-05", {"FAKE-A": 10}, id="d-soon"), step, VIEW)[-1]
            with self.subTest(received):
                self.assertEqual((delivery(view, "d-late")["left"], delivery(view, "d-soon")["left"]), left)
                self.assertEqual(line(view)["undated"], undated)
                self.assertEqual(view["totals"]["open"], 30 - received)

    def test_units_received_before_a_delivery_was_entered_never_come_off_it(self):
        view = play(book([("101", "FAKE-A", 10, 4)]), add("2027-01-05", {"FAKE-A": 6}), VIEW)[-1]
        self.assertEqual((delivery(view, "d-1")["left"], line(view)["open"]), (6, 6))

    def test_states_upcoming_part_arrived_early_and_late(self):
        file = book([("101", "FAKE-A", 10, 0)])
        part, half = arrive(file, {"FAKE-A": 4})
        full, _ = arrive(half, {"FAKE-A": 10}, day="2026-12-30", hour=17)
        got = play(file, add("2027-01-05", {"FAKE-A": 10}), VIEW, part, VIEW, {"do": "today", "today": "2027-01-05"}, VIEW,
                   {"do": "today", "today": "2027-01-07"}, VIEW, full, VIEW)[1:]
        d = [delivery(v, "d-1") for v in got]
        self.assertEqual([(x["status"], x["left"], x["lateDays"]) for x in d],
                         [("upcoming", 10, 0), ("part", 6, 0), ("part", 6, 0), ("late", 6, 2), ("early", 0, 0)])
        self.assertEqual((got[3]["totals"]["late"], d[4]["arrivedDay"]), (6, "2026-12-30"))
        on_time, _ = arrive(half, {"FAKE-A": 10}, day="2027-01-05", hour=17)
        view = play(file, add("2027-01-05", {"FAKE-A": 10}), part, on_time, VIEW)[-1]
        self.assertEqual(delivery(view, "d-1")["status"], "arrived")

    def test_a_purchase_invoice_counts_as_received_with_its_own_date(self):
        file = book([("101", "FAKE-A", 10, 0)])
        step, _ = arrive(file, {"FAKE-A": 10}, day="2026-12-21", kind="PI")
        view = play(file, add("2027-01-05", {"FAKE-A": 10}), step, VIEW)[-1]
        self.assertEqual((delivery(view, "d-1")["status"], delivery(view, "d-1")["arrivedDay"]), ("early", "2026-12-21"))
        self.assertEqual(line(view)["receipts"], [{"day": "2026-12-21", "units": 10, "kind": "PI"}])

    def test_order_quantity_cut_shows_a_check_and_deletes_nothing(self):
        file = book([("101", "FAKE-A", 10, 0)])
        cut = book([("101", "FAKE-A", 6, 0)])
        view = play(file, add("2027-01-05", {"FAKE-A": 10}), {"do": "file", "file": cut}, VIEW)[-1]
        self.assertEqual((line(view)["check"], line(view)["undated"], delivery(view, "d-1")["left"]), ("over", 0, 10))

    def test_order_cancelled_removed_or_closed(self):
        file = book([("101", "FAKE-A", 10, 0), ("102", "FAKE-A", 3, 0)],
                    [["101", "PO-FAKE-01", 0, "2026-11-17", "open"], ["102", "PO-FAKE-02", 0, "2026-12-01", "open"]])
        other = [["102", "PO-FAKE-02", 0, "2026-12-01", "open"]]
        for orders, status in ((other + [["101", "PO-FAKE-01", 0, "2026-11-17", "cancelled"]], "gone"), (other, "gone"),
                               (other + [["101", "PO-FAKE-01", 0, "2026-11-17", "closed"]], "arrived")):
            now = {"do": "file", "file": book([("102", "FAKE-A", 3, 0)], orders)}
            view = play(file, add("2026-12-22", {"FAKE-A": 10}), {"do": "today", "today": "2026-12-25"}, now, VIEW)[-1]
            with self.subTest(status):
                self.assertEqual((delivery(view, "d-1")["status"], view["totals"]),
                                 (status, {"open": 3, "dated": 0, "undated": 3, "late": 0, "notComing": 0}))
                self.assertEqual(len(view["history"]), 1)

    def test_a_reversed_receipt_gives_nothing_back_and_asks_for_a_check(self):
        file = book([("101", "FAKE-A", 10, 0)])
        up, half = arrive(file, {"FAKE-A": 4})
        down, less = arrive(half, {"FAKE-A": 1}, hour=17)
        again, _ = arrive(less, {"FAKE-A": 3}, hour=18)
        got = play(file, add("2027-01-05", {"FAKE-A": 8}), up, edit("d-1", date="2027-01-05", items={"FAKE-A": 3}), down, VIEW,
                   edit("d-1", date="2027-01-05", items={"FAKE-A": 6}), VIEW, again, VIEW)
        self.assertEqual((line(got[2])["check"], delivery(got[2], "d-1")["left"]), ("reversed", 3))
        self.assertEqual((line(got[4])["check"], delivery(got[4], "d-1")["left"]), ("", 6))
        self.assertEqual((line(got[5])["check"], delivery(got[5], "d-1")["left"]), ("", 4))


class UnlinkedReceiptTests(unittest.TestCase):
    ORDERS = [["101", "PO-FAKE-01", 0, "2026-08-14", "open"], ["102", "PO-FAKE-02", 0, "2026-11-17", "open"],
              ["103", "PO-FAKE-03", 1, "2026-08-01", "open"]]

    def test_oldest_open_order_of_the_same_vendor_first_and_the_rest_to_the_next(self):
        file = book([("101", "FAKE-A", 24, 0), ("102", "FAKE-A", 10, 0), ("103", "FAKE-A", 5, 0)], self.ORDERS,
                    unlinked=[("FAKE-A", 0, "2026-12-01", 30)])
        view = play(file, VIEW)[0]
        self.assertEqual([(line(view, order=k)["open"], line(view, order=k)["unlinked"]) for k in ("101", "102", "103")],
                         [(0, 24), (4, 6), (5, 0)])
        self.assertEqual(view["noOrder"], [])

    def test_a_receipt_never_comes_off_an_order_dated_after_it(self):
        file = book([("101", "FAKE-B", 1, 0), ("102", "FAKE-A", 10, 0)], self.ORDERS, unlinked=[("FAKE-A", 0, "2026-09-10", 12)])
        view = play(file, VIEW)[0]
        self.assertEqual(line(view, order="102")["open"], 10)
        self.assertEqual(view["noOrder"], [{"item": "FAKE-A", "vendor": "Vendor A", "day": "2026-09-10", "units": 12}])

    def test_same_day_orders_take_the_lower_number_and_an_unknown_vendor_matches_nothing(self):
        orders = [["102", "PO-FAKE-02", 0, "2026-08-14", "open"], ["101", "PO-FAKE-01", 0, "2026-08-14", "open"]]
        file = book([("101", "FAKE-A", 2, 0), ("102", "FAKE-A", 2, 0)], orders, unlinked=[("FAKE-A", 0, "2026-09-10", 2)])
        view = play(file, VIEW)[0]
        self.assertEqual([line(view, order=k)["open"] for k in ("101", "102")], [0, 2])
        file["vendors"][0] = "(no vendor name)"
        self.assertEqual(line(play(file, VIEW)[0], order="101")["open"], 2)

    def test_an_unlinked_receipt_comes_off_the_expected_delivery(self):
        file = book([("101", "FAKE-A", 10, 0)])
        later = book([("101", "FAKE-A", 10, 0)], unlinked=[("FAKE-A", 0, "2026-12-22", 4)])
        view = play(file, add("2027-01-05", {"FAKE-A": 10}), {"do": "file", "file": later}, VIEW)[-1]
        self.assertEqual((delivery(view, "d-1")["left"], line(view)["receipts"]), (6, [{"day": "2026-12-22", "units": 4, "kind": "unlinked"}]))

    def test_a_renumbered_order_keeps_its_dates_and_counts_its_receipt_once(self):
        file = book([("101", "FAKE-A", 143, 0), ("102", "FAKE-A", 200, 0)],
                    [["101", "PO-FAKE-OLD", 0, "2026-10-01", "open"], ["102", "PO-FAKE-02", 0, "2026-10-20", "open"]])
        after = copy.deepcopy(file)
        after["orders"][0][1] = "PO-FAKE-NEW"
        after["lines"][0][3] = 100
        after["receipts"] = [["101", "FAKE-A", "GR", "2026-12-22", 100]]
        view = play(file, add("2027-01-05", {"FAKE-A": 143}), {"do": "file", "file": after}, VIEW)[-1]
        d = delivery(view, "d-1")
        self.assertEqual((d["poNo"], d["left"], d["status"]), ("PO-FAKE-NEW", 43, "part"))
        self.assertEqual(line(view, order="102")["open"], 200)


class SaveCheckTests(unittest.TestCase):
    FILE = book([("101", "FAKE-A", 10, 0), ("101", "FAKE-B", 5, 0)])

    def errors(self, *steps):
        got = play(self.FILE, *steps)[-1]
        self.assertFalse(got["saved"], got)
        return got["errors"]

    def test_more_units_than_still_open_is_refused_by_item(self):
        (e,) = self.errors(add("2027-01-05", {"FAKE-A": 6}), add("2027-01-09", {"FAKE-A": 5, "FAKE-B": 5}))
        self.assertEqual((e["code"], e["items"]), ("over", [{"item": "FAKE-A", "units": 5, "max": 4}]))

    def test_bad_entries_are_refused(self):
        for draft, code in ((add("", {"FAKE-A": 1}), "date"), (add("2027-02-30", {"FAKE-A": 1}), "date"),
                            (add("2026-12-21", {"FAKE-A": 1}), "date_past"), (add("2027-01-05", {}), "no_items"),
                            (add("2027-01-05", {"FAKE-A": 0}), "units"), (add("2027-01-05", {"FAKE-A": 1.5}), "units"),
                            (add("2027-01-05", {"FAKE-A": "2"}), "units"), (add("2027-01-05", {"FAKE-Z": 1}), "over"),
                            (add("2027-01-05", {"FAKE-A": 1}, note="=IMPORTXML(1)"), "note"),
                            (add("2027-01-05", {"FAKE-A": 1}, note="x" * 301), "note"),
                            (add("2027-01-05", {"FAKE-A": 1}, order="999"), "order")):
            with self.subTest(code):
                self.assertIn(code, [e["code"] for e in self.errors(draft)])

    def test_not_coming_needs_a_note_and_leaves_no_date_yet(self):
        nc = add("", {"FAKE-A": 4}, note="Vendor dropped it")
        nc["draft"]["state"] = "not_coming"
        bare = copy.deepcopy(nc)
        bare["draft"]["note"] = " "
        self.assertEqual([e["code"] for e in self.errors(bare)], ["note"])
        file = self.FILE
        step, _ = arrive(file, {"FAKE-A": 8})
        got = play(file, nc, VIEW, add("2027-01-05", {"FAKE-A": 7}), step, VIEW)
        self.assertEqual(got[1]["totals"], {"open": 15, "dated": 0, "undated": 11, "late": 0, "notComing": 4})
        self.assertEqual((got[2]["errors"][0]["items"], line(got[3])["undated"], line(got[3])["notComing"]),
                         ([{"item": "FAKE-A", "units": 7, "max": 6}], 0, 2))

    def test_a_late_delivery_can_keep_its_date_while_its_units_change(self):
        got = play(self.FILE, add("2026-12-22", {"FAKE-A": 6}), {"do": "today", "today": "2026-12-28"},
                   edit("d-1", date="2026-12-22", items={"FAKE-A": 3}), VIEW)
        self.assertTrue(got[1]["saved"])
        self.assertEqual((delivery(got[2], "d-1")["left"], line(got[2])["undated"]), (3, 7))


class EditTests(unittest.TestCase):
    def test_a_date_change_alone_writes_no_item_rows(self):
        file = book([("101", "FAKE-A", 10, 0), ("101", "FAKE-B", 5, 0)])
        got = play(file, add("2027-01-05", {"FAKE-A": 10, "FAKE-B": 5}), edit("d-1", date="2027-01-09", items={"FAKE-A": 10, "FAKE-B": 5}), VIEW)
        self.assertEqual((got[0]["itemRows"], got[1]["itemRows"]), (2, 0))
        d = delivery(got[2], "d-1")
        self.assertEqual((d["date"], d["left"], d["version"]), ("2027-01-09", 15, 2))

    def test_units_that_already_arrived_stay_with_the_delivery_they_came_off(self):
        # 4 units came off the 5 Jan delivery. Editing, moving or removing it later must not hand them to the other.
        file = book([("101", "FAKE-A", 30, 0)])
        up, half = arrive(file, {"FAKE-A": 4})
        more, _ = arrive(half, {"FAKE-A": 5}, hour=17)
        start = [add("2027-01-05", {"FAKE-A": 10}), add("2027-01-10", {"FAKE-A": 10}), up]
        for name, change, left in (("units", edit("d-1", date="2027-01-05", items={"FAKE-A": 5}), (5, 10)),
                                   ("date", edit("d-1", date="2027-02-01", items={"FAKE-A": 6}), (6, 10)),
                                   ("other date", edit("d-2", date="2027-01-01", items={"FAKE-A": 10}), (6, 10)),
                                   ("removed", edit("d-1", state="removed"), (0, 10))):
            with self.subTest(name):
                view = play(file, *start, change, VIEW)[-1]
                self.assertEqual((delivery(view, "d-1")["left"], delivery(view, "d-2")["left"]), left)
                self.assertEqual(delivery(view, "d-1")["arrived"], 4)
                self.assertEqual(delivery(view, "d-2")["arrived"], 0)
        view = play(file, *start, edit("d-1", date="2027-02-01", items={"FAKE-A": 6}), more, VIEW)[-1]
        self.assertEqual((delivery(view, "d-1")["left"], delivery(view, "d-2")["left"]), (6, 9), "the new date decides from now on")

    def test_dropping_an_item_puts_its_units_back_to_no_date(self):
        file = book([("101", "FAKE-A", 10, 0), ("101", "FAKE-B", 5, 0)])
        view = play(file, add("2027-01-05", {"FAKE-A": 10, "FAKE-B": 5}), edit("d-1", date="2027-01-05", items={"FAKE-B": 5}), VIEW)[-1]
        self.assertEqual((line(view)["undated"], line(view, "FAKE-B")["undated"]), (10, 0))

    def test_history_says_who_when_and_what_changed(self):
        file = book([("101", "FAKE-A", 10, 0)])
        view = play(file, add("2027-01-05", {"FAKE-A": 10}, who="u-1", note="by sea"),
                    edit("d-1", who="u-2", date="2027-01-09", note="by air", items={"FAKE-A": 8}), edit("d-1", who="u-1", state="removed"), VIEW)[-1]
        got = [(h["what"], h["by"], h["at"], h["before"], h["after"]) for h in view["history"]]
        self.assertEqual(got, [
            ("removed", "u-1", "2026-12-22T15:03:00+08:00", {"date": "2027-01-09", "units": 8, "note": "by air"}, None),
            ("changed", "u-2", "2026-12-22T15:02:00+08:00", {"date": "2027-01-05", "units": 10, "note": "by sea"},
             {"date": "2027-01-09", "units": 8, "note": "by air"}),
            ("added", "u-1", "2026-12-22T15:01:00+08:00", None, {"date": "2027-01-05", "units": 10, "note": "by sea"})])


class TwoPeopleTests(unittest.TestCase):
    FILE = book([("101", "FAKE-A", 10, 0), ("101", "FAKE-B", 5, 0)])
    START = [add("2027-01-05", {"FAKE-A": 6}, id="d-1"), {"do": "open", "who": "ann"}, {"do": "open", "who": "ben"}]

    def test_the_second_save_from_the_same_version_is_refused_and_sees_the_newer_one(self):
        got = play(self.FILE, *self.START, edit("d-1", who="ann", date="2027-01-09", items={"FAKE-A": 6}),
                   edit("d-1", who="ben", date="2027-01-05", items={"FAKE-A": 4}), VIEW)
        self.assertEqual(got[1]["outcome"]["result"], "saved")
        self.assertEqual([e["code"] for e in got[2]["errors"]], ["newer"])
        d = delivery(got[3], "d-1")
        self.assertEqual((d["date"], d["left"], d["by"]), ("2027-01-09", 6, "ann"))

    def test_two_saves_in_the_same_moment_keep_both_and_say_so(self):
        got = play(self.FILE, *self.START, edit("d-1", who="ann", date="2027-01-09", items={"FAKE-A": 6}, blind=True),
                   edit("d-1", who="ben", date="2027-01-05", items={"FAKE-A": 4}, blind=True), VIEW, {"do": "sheet"},
                   {"do": "open", "who": "ann"}, edit("d-1", who="ann", date="2027-01-09", items={"FAKE-A": 6}), VIEW)
        self.assertEqual(got[2]["outcome"]["result"], "two_changes")
        d = delivery(got[3], "d-1")
        self.assertEqual((d["left"], d["date"], d["by"]), (4, "2027-01-05", "ben"), "the later one counts")
        self.assertEqual([(v["by"], v["date"], v["units"]) for v in d["choices"]], [("ann", "2027-01-09", 6), ("ben", "2027-01-05", 4)])
        self.assertEqual(len(got[4]["deliveries"]), 4, "header and all three versions: nothing lost")
        d = delivery(got[6], "d-1")
        self.assertEqual((d["left"], d["date"], d["choices"]), (6, "2027-01-09", []), "a pick settles it")

    def test_a_date_only_change_in_the_same_moment_keeps_its_own_units(self):
        got = play(self.FILE, *self.START, edit("d-1", who="ann", date="2027-01-05", items={"FAKE-A": 2}, blind=True),
                   edit("d-1", who="ben", date="2027-01-09", items={"FAKE-A": 6}, blind=True), VIEW)
        self.assertEqual(got[2]["itemRows"], 0)
        self.assertEqual((delivery(got[3], "d-1")["left"], delivery(got[3], "d-1")["date"]), (6, "2027-01-09"))

    def test_two_new_deliveries_in_the_same_moment_that_are_too_many_together(self):
        got = play(self.FILE, {"do": "open", "who": "ann"}, {"do": "open", "who": "ben"},
                   add("2027-01-05", {"FAKE-A": 7}, who="ann", blind=True), add("2027-01-09", {"FAKE-A": 8}, who="ben", blind=True), VIEW)
        self.assertEqual((got[0]["outcome"]["result"], got[1]["outcome"]["result"], got[1]["outcome"]["items"]), ("saved", "over", ["FAKE-A"]))
        self.assertEqual((line(got[2])["check"], len(got[2]["deliveries"])), ("over", 2))

    def test_an_old_tab_cannot_turn_back_the_received_count(self):
        # ben's page still holds the 15:00 file (0 received) after ann saved on the 16:00 file (4 received).
        file = self.FILE
        up, _ = arrive(file, {"FAKE-A": 4})
        old = {"do": "file", "file": file}
        got = play(file, add("2027-01-05", {"FAKE-A": 10}), up, edit("d-1", date="2027-01-09", items={"FAKE-A": 6}),
                   old, add("2027-01-20", {"FAKE-B": 5}), edit("d-1", date="2027-01-12", items={"FAKE-A": 6}), up, VIEW)
        self.assertEqual(delivery(got[-1], "d-1")["left"], 6, "the 4 units come off once")

    def test_a_save_from_before_a_receipt_is_refused_only_where_the_count_matters(self):
        # d-1 is due before d-2: 4 of FAKE-A arrive and come off d-1. ann looks at the page from before that.
        up, _ = arrive(self.FILE, {"FAKE-A": 4})
        start = [add("2027-01-05", {"FAKE-A": 6}, id="d-1"), add("2027-01-09", {"FAKE-A": 4}, id="d-2"), {"do": "open", "who": "ann"}, up]
        for name, save, refused in (
                ("date of the one it came off", edit("d-1", who="ann", date="2027-01-06", items={"FAKE-A": 6}), True),
                ("removing the one it came off", edit("d-1", who="ann", state="removed"), True),
                ("date of another", edit("d-2", who="ann", date="2027-01-12", items={"FAKE-A": 4}), False),
                ("typed units of another", edit("d-2", who="ann", date="2027-01-09", items={"FAKE-A": 2}), True),
                ("a new one with another item", add("2027-01-09", {"FAKE-B": 5}, who="ann"), False)):
            got = play(self.FILE, *start, save, VIEW)
            with self.subTest(name):
                self.assertEqual(got[2].get("errors", [{}])[0].get("code"), "changed" if refused else None)
                self.assertEqual(delivery(got[3], "d-1")["left"], 2)
        (e,) = play(self.FILE, *start, edit("d-1", who="ann", date="2027-01-06", items={"FAKE-A": 6}))[2]["errors"]
        self.assertEqual([(i["item"], *(i[k][n] for k in ("was", "now") for n in ("left", "received"))) for i in e["items"]], [("FAKE-A", 6, 0, 2, 4)])

    def test_dates_and_not_coming_together_are_checked_but_late_arrivals_are_not(self):
        def drop(units, who):
            return dict(add("", {"FAKE-A": units}, who=who, note="Discontinued", blind=True), draft={
                "state": "not_coming", "poKey": "101", "date": "", "note": "Discontinued", "items": {"FAKE-A": units}})
        both = [{"do": "open", "who": "ann"}, {"do": "open", "who": "ben"}]
        got = play(self.FILE, *both, drop(6, "ann"), add("2027-01-09", {"FAKE-A": 6}, who="ben", blind=True), VIEW)
        self.assertEqual((got[1]["outcome"], line(got[2])["check"]), ({"result": "over", "items": ["FAKE-A"]}, "over"))
        got = play(self.FILE, *both, add("2027-01-09", {"FAKE-A": 6}, who="ann", blind=True), drop(6, "ben"), VIEW)
        self.assertEqual((got[1]["outcome"], line(got[2])["check"]), ({"result": "over", "items": ["FAKE-A"]}, "over"))
        got = play(self.FILE, *both, drop(6, "ann"), drop(6, "ben"), VIEW)
        self.assertEqual((got[1]["outcome"]["result"], line(got[2])["check"]), ("over", "over"))
        up, _ = arrive(self.FILE, {"FAKE-A": 8})
        got = play(self.FILE, drop(4, "ann"), add("2027-01-09", {"FAKE-A": 6}, who="ben"), VIEW, up, VIEW)
        self.assertEqual([line(v)["check"] for v in got[2:]], ["", ""], "4 were not coming, 8 of 10 came: nothing clashes")

    def test_a_save_that_never_landed_is_reported(self):
        got = play(self.FILE, add("2027-01-05", {"FAKE-A": 1}, lost=True))
        self.assertEqual(got[0]["outcome"]["result"], "missing")


    def test_a_version_whose_date_has_passed_can_still_be_picked(self):
        got = play(self.FILE, *self.START, edit("d-1", who="ann", date="2026-12-23", items={"FAKE-A": 6}, blind=True),
                   edit("d-1", who="ben", date="2027-01-05", items={"FAKE-A": 4}, blind=True), {"do": "today", "today": "2026-12-28"},
                   {"do": "open", "who": "ann"}, edit("d-1", who="ann", date="2026-12-23", items={"FAKE-A": 6}), VIEW)
        self.assertTrue(got[3]["saved"], got[3])
        self.assertEqual((delivery(got[4], "d-1")["date"], delivery(got[4], "d-1")["choices"]), ("2026-12-23", []))


class NeverStopsTests(unittest.TestCase):
    """No saved row, arrival or order change may stop the page for everyone."""

    def test_the_rest_of_a_part_arrived_item_can_be_entered(self):
        file = book([("101", "FAKE-A", 10, 0)])
        up, later = arrive(file, {"FAKE-A": 4})
        more, _ = arrive(later, {"FAKE-A": 7}, hour=17)
        rest = add("2027-01-20", {"FAKE-A": 4}, id="d-rest")
        drop = dict(rest, draft={"state": "not_coming", "poKey": "101", "date": "", "note": "Discontinued", "items": {"FAKE-A": 4}})
        for name, save, counts, then in (("a date", rest, (6, 0, 0), (0, 3)), ("not coming", drop, (2, 0, 4), (0, 4))):
            got = play(file, add("2027-01-05", {"FAKE-A": 6}, id="d-soon"), up, save, VIEW, more, VIEW)
            with self.subTest(name):
                self.assertEqual(got[1]["outcome"], {"result": "saved"})
                self.assertEqual((delivery(got[2], "d-soon")["left"], delivery(got[2], "d-soon")["arrived"], delivery(got[2], "d-rest")["left"]), (2, 4, 4))
                self.assertEqual(tuple(line(got[2])[k] for k in ("dated", "undated", "notComing")), counts)
                self.assertEqual((delivery(got[3], "d-soon")["left"], delivery(got[3], "d-rest")["left"]), then, "3 more arrive")

    def test_random_play_never_stops_the_page_or_loses_count(self):
        proc = subprocess.run(["node", str(RANDOM_PLAY), str(MODULE), "3000"], capture_output=True, text=True, timeout=120, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        got = json.loads(proc.stdout)
        self.assertEqual(got["bad"], [], json.dumps(got["bad"][:2], indent=1))
        self.assertGreater(got["judged"], 50000, "deliveries compared with their own running count")
        self.assertGreater(got["pressed"], 500, "checks settled on a copy, and more units counted with and without that")
        for what in ("date", "not coming", "new date", "new units", "item dropped", "remove", "keep", "date, same moment", "arrive", "arrive, no order link",
                     "receipt reversed", "quantity cut", "item taken off the order", "order renumbered", "order cancelled or back",
                     "order removed or back", "order closed or back", "row deleted by hand", "cell changed by hand", "empty row", "refused: changed",
                     "mark as checked", "saved on an older file", "no order link, not coming"):
            self.assertGreater(got["did"].get(what, 0), 20, what)

    def test_a_fault_in_one_order_leaves_only_that_order_out_and_says_so(self):
        file = book([("101", "FAKE-A", 10, 0), ("102", "FAKE-A", 7, 0)], orders=[["101", "PO-FAKE-01", 0, "2026-11-17", "open"], ["102", "PO-FAKE-02", 0, "2026-12-01", "open"]])
        got = play(file, add("2027-01-05", {"FAKE-A": 6}), add("2027-01-06", {"FAKE-A": 5}, order="102"), VIEW, {"do": "open", "who": "ann"},
                   {"do": "break", "order": "101"}, VIEW, edit("d-1", who="ann", date="2027-01-09", items={"FAKE-A": 6}),
                   add("2027-01-09", {"FAKE-A": 2}, order="102"), VIEW)
        self.assertEqual(got[2]["faults"], [])
        self.assertEqual(got[3]["faults"], [{"poKey": "101", "no": "PO-FAKE-01", "vendor": "Vendor A"}])
        self.assertEqual(([o["key"] for o in got[3]["orders"]], [d["id"] for d in got[3]["deliveries"]]), (["102"], ["d-2"]))
        self.assertEqual(got[3]["totals"], {"open": 7, "dated": 5, "undated": 2, "late": 0, "notComing": 0})
        self.assertEqual([e["code"] for e in got[4]["errors"]], ["fault"], "nothing is saved for an order that cannot be counted")
        self.assertEqual((got[5]["outcome"]["result"], got[6]["totals"]["dated"]), ("saved", 7), "the other orders go on")

    def test_a_fault_in_an_order_no_longer_in_the_file_leaves_the_others_in_use(self):
        both = [["101", "PO-FAKE-01", 0, "2026-11-17", "open"], ["102", "PO-FAKE-02", 0, "2026-12-01", "open"]]
        file = book([("101", "FAKE-A", 10, 0), ("102", "FAKE-A", 7, 0)], orders=both)
        got = play(file, add("2027-01-05", {"FAKE-A": 6}), add("2027-01-06", {"FAKE-A": 5}, order="102"),
                   {"do": "file", "file": book([("102", "FAKE-A", 7, 0)], orders=both[1:])}, {"do": "break", "order": "101"}, VIEW)
        self.assertEqual(got[2]["faults"], [{"poKey": "101", "no": "PO-FAKE-01", "vendor": "Vendor A"}])
        self.assertEqual(([d["id"] for d in got[2]["deliveries"]], got[2]["totals"]["dated"]), (["d-2"], 5))

    def test_a_fault_of_no_single_order_is_never_hidden(self):
        both = [["101", "PO-FAKE-01", 0, "2026-11-17", "open"], ["102", "PO-FAKE-02", 0, "2026-12-01", "open"]]
        file = book([("101", "FAKE-A", 10, 0), ("102", "FAKE-A", 7, 0)], orders=both)
        self.assertEqual(len(play(file, VIEW)[0]["orders"]), 2)
        with self.assertRaisesRegex(AssertionError, "TypeError"):
            play(file, {"do": "break", "order": "together"}, VIEW)

    def test_a_save_whose_order_fails_right_after_is_not_called_missing(self):
        got = play(book([("101", "FAKE-A", 10, 0)]), {"do": "open", "who": "ann"}, {"do": "break", "order": "101"},
                   add("2027-01-05", {"FAKE-A": 6}, who="ann", blind=True))
        self.assertEqual(got[0]["outcome"], {"result": "fault"}, "or the person would enter it again")

    def test_a_delivery_whose_rows_were_deleted_by_hand_is_refused(self):
        got = play(book([("101", "FAKE-A", 10, 0)]), add("2027-01-05", {"FAKE-A": 6}), {"do": "open", "who": "ann"}, {"do": "empty"},
                   edit("d-1", who="ann", date="2027-01-09", items={"FAKE-A": 6}))
        self.assertEqual([e["code"] for e in got[1]["errors"]], ["gone"])


class ArrivedUnitsStayTests(unittest.TestCase):
    """Units that arrived stay with the delivery they came off, whatever is changed afterwards."""

    # d-1 is due first and holds the 4 of FAKE-A that arrive, and more to come. d-2 waits for the next 6 of FAKE-A.
    FILE = book([("101", "FAKE-A", 10, 0), ("101", "FAKE-B", 20, 0), ("101", "FAKE-C", 9, 0)])
    ENTRIES = [add("2027-01-08", {"FAKE-A": 4, "FAKE-B": 5, "FAKE-C": 2}, id="d-1"), add("2027-01-20", {"FAKE-A": 6}, id="d-2")]
    REST = {"FAKE-B": 5, "FAKE-C": 2}
    NOT_COMING = {"state": "not_coming", "poKey": "101", "date": "", "note": "Discontinued"}

    def held(self, view):
        return {d["id"]: {i["item"][-1]: (i["left"], i["arrived"]) for i in d["items"]} for d in view["deliveries"]}

    def check(self, saves, want, start=(), second=(5, 1)):
        """want: what the deliveries hold after the saves. d-2 keeps its 6 of FAKE-A, and takes the next one that arrives."""
        up, later = arrive(self.FILE, {"FAKE-A": 4})
        more, _ = arrive(later, {"FAKE-A": 5}, hour=17)
        got = play(self.FILE, *self.ENTRIES, *start, up, VIEW, *saves, VIEW, more, VIEW)
        before, after, last = got[-len(saves) - 3], got[-2], got[-1]
        self.assertEqual((self.held(before)["d-1"], self.held(before)["d-2"]), ({"A": (0, 4), "B": (5, 0), "C": (2, 0)}, {"A": (6, 0)}))
        for s in got[-len(saves) - 2:-2]:
            self.assertTrue(s["saved"], s)
        self.assertEqual(self.held(after), dict({"d-2": {"A": (6, 0)}}, **want))
        self.assertEqual(self.held(last)["d-2"], {"A": second})
        self.assertEqual([x["check"] for x in last["orders"][0]["lines"]], ["", "", ""])

    def test_later_date(self):
        self.check([edit("d-1", date="2027-01-29", items=self.REST)], {"d-1": {"A": (0, 4), "B": (5, 0), "C": (2, 0)}})

    def test_fewer_units(self):
        self.check([edit("d-1", date="2027-01-08", items={"FAKE-B": 3, "FAKE-C": 2})], {"d-1": {"A": (0, 4), "B": (3, 0), "C": (2, 0)}})

    def test_more_units(self):
        self.check([edit("d-1", date="2027-01-08", items={"FAKE-B": 9, "FAKE-C": 2})], {"d-1": {"A": (0, 4), "B": (9, 0), "C": (2, 0)}})

    def test_one_item_removed(self):
        self.check([edit("d-1", date="2027-01-08", items={"FAKE-B": 5})], {"d-1": {"A": (0, 4), "B": (5, 0)}})

    def test_whole_delivery_removed(self):
        self.check([edit("d-1", state="removed")], {"d-1": {"A": (0, 4)}})

    def test_not_coming(self):
        drop = dict(add("", {}, id="d-3"), draft=dict(self.NOT_COMING, items={"FAKE-B": 15}))
        self.check([drop], {"d-1": {"A": (0, 4), "B": (5, 0), "C": (2, 0)}, "d-3": {"B": (15, 0)}})
        # The rest of the part arrived delivery turns out not to be coming, and that entry is changed again.
        rest = dict(add("", {}, id="d-3"), draft=dict(self.NOT_COMING, items=self.REST))
        self.check([edit("d-1", state="removed"), rest, dict(rest, draft=dict(rest["draft"], ref="d-3", items={"FAKE-B": 4}))], {"d-1": {"A": (0, 4)}, "d-3": {"B": (4, 0)}})

    def test_split_over_two_dates(self):
        self.check([edit("d-1", date="2027-01-08", items={"FAKE-B": 5}), add("2027-02-02", {"FAKE-C": 2}, id="d-3")],
                   {"d-1": {"A": (0, 4), "B": (5, 0)}, "d-3": {"C": (2, 0)}})

    def test_two_deliveries_merged(self):
        other = add("2027-01-10", {"FAKE-B": 4}, id="d-3")
        kept = edit("d-3", date="2027-01-10", items={"FAKE-B": 9, "FAKE-C": 2})
        self.check([edit("d-1", state="removed"), kept], {"d-1": {"A": (0, 4)}, "d-3": {"B": (9, 0), "C": (2, 0)}}, start=[other])
        kept = edit("d-1", date="2027-01-08", items={"FAKE-B": 9, "FAKE-C": 2})
        self.check([edit("d-3", state="removed"), kept], {"d-1": {"A": (0, 4), "B": (9, 0), "C": (2, 0)}}, start=[other])

    def test_picking_one_of_two_versions(self):
        both = [{"do": "open", "who": "ann"}, {"do": "open", "who": "ben"}, edit("d-1", who="ann", date="2027-01-29", items=self.REST, blind=True),
                edit("d-1", who="ben", date="2027-01-09", items={"FAKE-B": 1, "FAKE-C": 2}, blind=True)]
        up, later = arrive(self.FILE, {"FAKE-A": 4})
        more, _ = arrive(later, {"FAKE-A": 5}, hour=17)
        for name, start in (("both after the goods arrived", [*self.ENTRIES, up, *both]), ("both before", [*self.ENTRIES, *[
                dict(s, draft=dict(s["draft"], items=dict(s["draft"]["items"], **{"FAKE-A": 4}))) if s["do"] == "save" else s for s in both], up])):
            got = play(self.FILE, *start, edit("d-1", date="2027-01-29", items=self.REST), VIEW, more, VIEW)
            with self.subTest(name):
                self.assertEqual(self.held(got[-2]), {"d-1": {"A": (0, 4), "B": (5, 0), "C": (2, 0)}, "d-2": {"A": (6, 0)}})
                self.assertEqual(self.held(got[-1])["d-2"], {"A": (5, 1)})

    def without(self, file, item):
        gone = copy.deepcopy(file)
        for part in ("lines", "receipts"):
            gone[part] = [r for r in gone[part] if r[1] != item]
        return {"do": "file", "file": gone}

    def test_an_item_taken_off_the_order_is_never_saved_as_none_received(self):
        # 4 of FAKE-A are counted by a save, then the item is off the order while d-1 is changed, then it is back.
        file = book([("101", "FAKE-A", 12, 0), ("101", "FAKE-B", 20, 0)])
        up, later = arrive(file, {"FAKE-A": 4})
        got = play(file, add("2027-01-08", {"FAKE-A": 6, "FAKE-B": 5}, id="d-1"), add("2027-01-20", {"FAKE-A": 6}, id="d-2"), up,
                   edit("d-1", date="2027-01-09", items={"FAKE-A": 2, "FAKE-B": 5}), self.without(later, "FAKE-A"),
                   edit("d-1", date="2027-01-10", items={"FAKE-B": 5}), up, VIEW)
        self.assertEqual(self.held(got[-1]), {"d-1": {"A": (0, 4), "B": (5, 0)}, "d-2": {"A": (6, 0)}})
        self.assertEqual(line(got[-1])["check"], "", "nothing arrived since the count was last saved")

    def test_a_count_that_was_missing_at_the_save_asks_for_a_check(self):
        # 4 of FAKE-A arrived for d-1, but no save has counted them yet when the file loses the item, or the whole order.
        up, later = arrive(self.FILE, {"FAKE-A": 4})
        more, _ = arrive(later, {"FAKE-A": 5}, hour=17)
        cancelled = copy.deepcopy(later)
        cancelled.update(lines=[], receipts=[], orders=[["101", "PO-FAKE-01", 0, "2026-11-17", "cancelled"]])
        for name, off, change in (("item off the order", self.without(later, "FAKE-A"), edit("d-1", date="2027-01-29", items=self.REST)),
                                  ("item off, delivery removed", self.without(later, "FAKE-A"), edit("d-1", state="removed")),
                                  ("order cancelled, delivery removed", {"do": "file", "file": cancelled}, edit("d-1", state="removed"))):
            got = play(self.FILE, *self.ENTRIES, up, off, change, up, VIEW, checked(), VIEW, more, VIEW)
            with self.subTest(name):
                self.assertTrue(got[2]["saved"], got[2])
                self.assertEqual([x["check"] for x in got[3]["orders"][0]["lines"]], ["unsure", "", ""])
                self.assertEqual((got[4]["outcome"], line(got[5])["check"]), ({"result": "saved"}, ""), "marked as checked")
                self.assertEqual((line(got[6])["check"], self.held(got[6])["d-2"]), ("", {"A": (1, 5)}), "also when more arrives later")
            got = play(self.FILE, *self.ENTRIES, off, change, {"do": "file", "file": self.FILE}, VIEW)
            self.assertEqual(line(got[-1])["check"], "", "nothing had arrived")


class ChecksStayTests(unittest.TestCase):
    """A check on an item goes only when someone sets that item's units, or marks it as checked."""

    # d-1 holds the 4 of FAKE-A that arrive and 5 of FAKE-B, d-2 the next 6 of FAKE-A. The receipt of the 4 is then reversed.
    FILE = book([("101", "FAKE-A", 10, 0), ("101", "FAKE-B", 20, 0)])
    ENTRIES = [add("2027-01-08", {"FAKE-A": 4, "FAKE-B": 5}, id="d-1"), add("2027-01-20", {"FAKE-A": 6}, id="d-2")]
    REST = {"FAKE-B": 5}

    def setUp(self):
        self.up, half = arrive(self.FILE, {"FAKE-A": 4})
        self.down, less = arrive(half, {"FAKE-A": 0}, hour=17)
        self.again, _ = arrive(less, {"FAKE-A": 4}, hour=18)
        self.start = [*self.ENTRIES, self.up, edit("d-1", date="2027-01-11", items=self.REST)]

    def units(self, view, ref="d-2"):
        d = delivery(view, ref)
        return next((i["left"], i["arrived"]) for i in d["items"] if i["item"] == "FAKE-A")

    def test_a_save_for_another_item_keeps_the_reversed_check_and_the_next_receipt_right(self):
        for name, save in (("date of the rest", edit("d-1", date="2027-01-12", items=self.REST)), ("units of the other item", edit("d-1", date="2027-01-11", items={"FAKE-B": 3})),
                           ("the delivery removed", edit("d-1", state="removed")), ("only the date of the other delivery", edit("d-2", date="2027-01-25", items={"FAKE-A": 6}))):
            got = play(self.FILE, *self.start, self.down, VIEW, save, VIEW, self.again, VIEW)
            with self.subTest(name):
                self.assertTrue(got[4]["saved"], got[4])
                self.assertEqual([line(v)["check"] for v in (got[3], got[5], got[6])], ["reversed", "reversed", ""])
                self.assertEqual((self.units(got[6]), self.units(got[6], "d-1")), ((6, 0), (0, 4)))

    def test_a_form_opened_before_the_receipt_was_reversed_keeps_it_too(self):
        got = play(self.FILE, *self.start, {"do": "open", "who": "ann"}, self.down, edit("d-1", who="ann", date="2027-01-12", items=self.REST), VIEW, self.again, VIEW)
        self.assertTrue(got[3]["saved"], got[3])
        self.assertEqual((line(got[4])["check"], self.units(got[5])), ("reversed", (6, 0)))

    def test_picking_one_of_two_versions_keeps_it(self):
        both = [{"do": "open", "who": "ann"}, {"do": "open", "who": "ben"}, edit("d-1", who="ann", date="2027-01-12", items=self.REST, blind=True),
                edit("d-1", who="ben", date="2027-01-13", items={"FAKE-B": 1}, blind=True)]
        got = play(self.FILE, *self.start, *both, self.down, edit("d-1", date="2027-01-12", items=self.REST), VIEW)
        self.assertEqual((delivery(got[-1], "d-1")["choices"], line(got[-1])["check"]), ([], "reversed"))

    def test_settling_a_reversed_receipt_never_moves_the_receipt_keyed_again_to_another_entry(self):
        # Left alone, marked as checked, or the units put back on the entry they came off: the end is the same.
        back = edit("d-1", date="2027-01-11", items={"FAKE-A": 4, "FAKE-B": 5})
        for name, saves, check, between in (("left alone", [], "reversed", (0, 4)), ("marked", [checked()], "", (0, 4)), ("units put back", [back], "", (4, 0)),
                                            ("marked, then put back", [checked(), back], "", (4, 0))):
            got = play(self.FILE, *self.start, self.down, *saves, VIEW, self.again, VIEW)
            with self.subTest(name):
                self.assertEqual([s["outcome"] for s in got[3:-2]], [{"result": "saved"}] * len(saves))
                self.assertEqual((line(got[-2])["check"], self.units(got[-2], "d-1"), self.units(got[-2])), (check, between, (6, 0)))
                self.assertEqual((line(got[-1])["check"], self.units(got[-1], "d-1"), self.units(got[-1])), ("", (0, 4), (6, 0)))

    def test_only_units_put_back_on_an_entry_count_as_the_reversed_ones(self):
        # Fewer units on another entry say nothing about them: the check stays, and the receipt keyed again is still right.
        got = play(self.FILE, *self.start, self.down, edit("d-2", date="2027-01-20", items={"FAKE-A": 5}), VIEW, self.again, VIEW)
        self.assertEqual((got[3]["saved"], line(got[4])["check"], self.units(got[5], "d-1"), self.units(got[5])), (True, "reversed", (0, 4), (5, 0)))
        # 3 of the 4 go back on d-1: the last one still asks, and takes nothing off d-2 when all 4 are back.
        got = play(self.FILE, *self.start, self.down, edit("d-1", date="2027-01-11", items={"FAKE-A": 3, "FAKE-B": 5}), VIEW, checked(), VIEW, self.again, VIEW)
        self.assertEqual([line(got[n])["check"] for n in (4, 6, 7)], ["reversed", "", ""])
        self.assertEqual([(self.units(got[n], "d-1"), self.units(got[n])) for n in (4, 6, 7)], [((3, 1), (6, 0)), ((3, 1), (6, 0)), ((0, 4), (6, 0))])
        # They will come with d-2 instead: they leave d-1, and what comes next comes off d-2.
        got = play(self.FILE, *self.start, self.down, edit("d-2", date="2027-01-20", items={"FAKE-A": 10}), VIEW, self.again, VIEW)
        self.assertEqual((line(got[4])["check"], self.units(got[5]), delivery(got[5], "d-1")["arrived"]), ("", (6, 4), 0))

    def test_units_put_back_leave_the_entry_they_are_put_on_first_then_the_latest_arrivals(self):
        # 7 arrive: 4 on d-1, 3 on d-2. 4 are reversed and go back on d-1, though the latest came off d-2.
        seven, half = arrive(self.FILE, {"FAKE-A": 7})
        three, _ = arrive(half, {"FAKE-A": 3}, hour=17)
        seen = edit("d-1", date="2027-01-09", items=self.REST)          # a save that records the higher count
        got = play(self.FILE, *self.ENTRIES, seven, seen, three, edit("d-1", date="2027-01-08", items={"FAKE-A": 4, "FAKE-B": 5}), VIEW)
        self.assertEqual((line(got[-1])["check"], self.units(got[-1], "d-1"), self.units(got[-1])), ("", (4, 0), (3, 3)))
        # 8 arrive: 4 on d-1, 4 on no entry. The last 4 are reversed and will come with a new delivery: d-1 keeps its 4.
        eight, more = arrive(self.FILE, {"FAKE-A": 8})
        four, _ = arrive(more, {"FAKE-A": 4}, hour=17)
        got = play(self.FILE, self.ENTRIES[0], eight, seen, four, add("2027-01-20", {"FAKE-A": 4}, id="d-2"), VIEW)
        self.assertEqual((line(got[-1])["check"], self.units(got[-1], "d-1"), self.units(got[-1])), ("", (0, 4), (4, 0)))

    def test_a_reversal_marked_as_checked_asks_again_only_when_more_is_reversed(self):
        half, _ = arrive(self.down["file"], {"FAKE-A": 2}, hour=18)
        less, _ = arrive(half["file"], {"FAKE-A": 1}, hour=19)
        half2, less2, again = (arrive(self.down["file"], {"FAKE-A": n}, hour=h)[0] for n, h in ((2, 20), (1, 21), (4, 22)))
        got = play(self.FILE, *self.start, half, checked(), VIEW, less, VIEW, checked(), VIEW, half2, VIEW, edit("d-1", date="2027-01-12", items=self.REST), less2, VIEW, again, VIEW)
        self.assertEqual([line(v)["check"] for v in got if "orders" in v], ["", "reversed", "", "", "reversed", ""], "2, then 1, then 2 again, which a save records, then 1, then all 4")
        self.assertEqual((self.units(got[-1], "d-1"), self.units(got[-1])), ((0, 4), (6, 0)))

    def test_a_receipt_keyed_again_and_reversed_again_asks_again(self):
        # The date of d-2 is saved while the receipt is back: that save must record its count, or the second reversal goes unseen.
        twice, _ = arrive(self.again["file"], {"FAKE-A": 0}, hour=19)
        got = play(self.FILE, *self.start, self.down, checked(), self.again, edit("d-2", date="2027-01-22", items={"FAKE-A": 6}), VIEW, twice, VIEW)
        self.assertEqual([line(got[n])["check"] for n in (5, 6)], ["", "reversed"])

    def test_a_save_on_an_older_file_after_a_marked_reversal_asks_nothing(self):
        # ben's page read the file of the hour before. Its count is the same, so his save missed nothing.
        later = {"do": "file", "file": dict(self.down["file"], as_of_local="2026-12-22T18:00:06+08:00")}
        got = play(self.FILE, *self.start, self.down, {"do": "open", "who": "ben"}, later, checked(), edit("d-2", who="ben", date="2027-01-20", items={"FAKE-A": 5}, blind=True), VIEW, self.again, VIEW)
        self.assertEqual([line(got[n])["check"] for n in (5, 6)], ["", ""])
        self.assertEqual((self.units(got[6], "d-1"), self.units(got[6])), ((0, 4), (5, 0)))

    def test_a_person_cannot_confirm_counts_that_changed_after_the_question(self):
        # ann reads "2 with a date, 4 with no date yet". ben then changes the entry, or marks units as not coming.
        drop = {"do": "save", "who": "ben", "draft": {"state": "not_coming", "poKey": "101", "date": "", "note": "Discontinued", "items": {"FAKE-A": 1}}}
        for name, bens, now in (("units", edit("d-2", who="ben", date="2027-01-20", items={"FAKE-A": 1}), (1, 5, 0)), ("not coming", drop, (2, 3, 1))):
            got = play(self.FILE, *self.ENTRIES, self.off(self.FILE), edit("d-1", date="2027-01-09", items=self.REST), self.up, {"do": "open", "who": "ann"}, VIEW, bens, checked(who="ann"), VIEW, checked(), VIEW)
            with self.subTest(name):
                self.assertEqual([line(got[3])[k] for k in ("dated", "undated", "notComing", "check")], [2, 4, 0, "unsure"])
                self.assertEqual([e["code"] for e in got[5].get("errors", [])], ["changed"])
                self.assertEqual(tuple(got[5]["errors"][0]["items"][0]["now"][k] for k in ("dated", "undated", "notComing")), now)
                self.assertEqual((line(got[6])["check"], got[7]["saved"], line(got[8])["check"]), ("unsure", True, ""), "from a fresh screen it goes")

    def test_a_second_doubt_never_hides_the_first(self):
        up, later = arrive(self.FILE, {"FAKE-A": 4}, hour=17)
        gone = self.off(later)
        gone["file"]["as_of_local"] = "2026-12-22T18:00:06+08:00"
        got = play(self.FILE, self.ENTRIES[0], add("2027-01-20", {"FAKE-A": 6, "FAKE-B": 1}, id="d-2"), self.off(self.FILE), edit("d-1", date="2027-01-08", items=self.REST), up, VIEW,
                   edit("d-2", date="2027-01-20", items={"FAKE-A": 1, "FAKE-B": 1}), gone, edit("d-2", date="2027-01-20", items={"FAKE-B": 1}),
                   {"do": "file", "file": dict(later, as_of_local="2026-12-22T19:00:06+08:00")}, VIEW)
        self.assertEqual([line(got[n])["check"] for n in (3, 6)], ["unsure", "unsure"])

    def test_keeping_either_of_two_versions_keeps_the_reversed_check(self):
        for ann, ben, units in ((6, 3, 6), (6, 3, 3), (3, 6, 6), (3, 6, 3)):
            got = play(self.FILE, add("2027-01-08", {"FAKE-A": 4}, id="d-0"), add("2027-01-20", {"FAKE-A": 5}, id="d-1"), self.up, add("2027-01-25", {"FAKE-A": 1}, id="d-2"), edit("d-2", state="removed"),
                       {"do": "open", "who": "ann"}, {"do": "open", "who": "ben"}, edit("d-1", who="ann", date="2027-01-20", items={"FAKE-A": ann}, blind=True),
                       edit("d-1", who="ben", date="2027-01-21", items={"FAKE-A": ben}, blind=True), self.down, VIEW, edit("d-1", date="2027-01-20", items={"FAKE-A": units}), VIEW, self.again, VIEW)
            with self.subTest((ann, ben, units)):
                self.assertEqual((line(got[-4])["check"], got[-3]["saved"], line(got[-2])["check"]), ("reversed", True, "reversed"))
                self.assertEqual((self.units(got[-1], "d-0"), self.units(got[-1], "d-1")), ((0, 4), (units, 0)))

    def test_marking_as_checked_changes_no_count_and_is_in_the_history(self):
        got = play(self.FILE, *self.start, self.down, VIEW, checked(who="ann"), VIEW, {"do": "sheet"})
        before, after = got[3], got[5]
        self.assertEqual((after["totals"], after["deliveries"]), (before["totals"], before["deliveries"]))
        self.assertEqual({k: after["history"][0][k] for k in ("what", "by", "item", "check", "poNo")}, {"what": "checked", "by": "ann", "item": "FAKE-A", "check": "reversed", "poNo": "PO-FAKE-01"})
        self.assertEqual((got[6]["deliveries"][-1][7:11], got[6]["items"][-1][2:]), (["reversed", "checked", 0, 1], ["FAKE-A", 0, 0]))

    def off(self, file):
        gone = copy.deepcopy(file)
        gone.update(lines=[r for r in gone["lines"] if r[1] != "FAKE-A"], receipts=[])
        return {"do": "file", "file": gone}

    def test_marking_one_check_never_clears_another_that_was_not_shown(self):
        # It is not clear for which entry 4 arrived. Then the receipt goes down to 2: only that shows, until it is settled.
        less, _ = arrive(self.up["file"], {"FAKE-A": 2}, hour=17)
        got = play(self.FILE, *self.ENTRIES, self.off(self.FILE), edit("d-1", date="2027-01-09", items=self.REST), self.up, VIEW, edit("d-2", date="2027-01-20", items={"FAKE-A": 1}), VIEW,
                   less, VIEW, {"do": "open", "who": "ann"}, checked(), VIEW, checked(who="ann"), checked(), VIEW)
        self.assertEqual([line(got[n])["check"] for n in (3, 5, 6, 8, 11)], ["unsure", "unsure", "reversed", "unsure", ""], "setting units does not settle the first either")
        self.assertEqual([e["code"] for e in got[9]["errors"]], ["no_check"], "ann's screen still showed the one that is settled")

    def test_an_item_back_with_no_more_received_needs_no_check_later(self):
        more, _ = arrive(self.FILE, {"FAKE-A": 1}, hour=18)
        got = play(self.FILE, *self.ENTRIES, self.off(self.FILE), edit("d-1", date="2027-01-09", items=self.REST), {"do": "file", "file": self.FILE},
                   edit("d-2", date="2027-01-20", items={"FAKE-A": 5}), more, VIEW)
        self.assertEqual((line(got[-1])["check"], self.units(got[-1])), ("", (4, 1)))

    def test_marking_as_checked_from_an_old_screen_or_twice_is_refused(self):
        more, _ = arrive(self.down["file"], {"FAKE-A": 1}, hour=18)
        got = play(self.FILE, *self.start, self.down, {"do": "open", "who": "ann"}, {"do": "open", "who": "ben"}, more, checked(who="ann"), self.down, checked(), checked(who="ben"))
        self.assertEqual([e["code"] for e in got[3]["errors"]], ["changed"])
        self.assertEqual(got[3]["errors"][0]["items"][0]["now"]["received"], 1)
        self.assertEqual([e["code"] for e in got[5]["errors"]], ["no_check"])
        got = play(self.FILE, *self.start, self.down, {"do": "open", "who": "ann"}, edit("d-1", who="ben", date="2027-01-11", items={"FAKE-B": 2}), checked(who="ann"))
        self.assertTrue(got[-1]["saved"], "only another item changed")
        self.assertEqual([e["code"] for e in play(self.FILE, checked())[0]["errors"]], ["no_check"], "an item that needs no check")

    def test_the_unclear_entry_check_of_an_item_no_entry_holds_can_be_cleared(self):
        # All 4 ordered arrive while the item is off the order and d-1 is changed. Nothing is open, so no entry can hold it.
        file = book([("101", "FAKE-A", 4, 0), ("101", "FAKE-B", 20, 0)])
        up, later = arrive(file, {"FAKE-A": 4})
        off = copy.deepcopy(later)
        off["lines"] = [r for r in off["lines"] if r[1] != "FAKE-A"]
        off["receipts"] = []
        got = play(file, add("2027-01-08", {"FAKE-A": 4, "FAKE-B": 5}), {"do": "file", "file": off}, edit("d-1", date="2027-01-09", items=self.REST), up, VIEW,
                   edit("d-1", date="2027-01-12", items=self.REST), VIEW, checked(), VIEW)
        self.assertEqual([line(got[n])["check"] for n in (2, 4, 6)], ["unsure", "unsure", ""], "a save for another item does not clear it either")
        # The same when the whole order was received by then.
        got = play(file, add("2027-01-08", {"FAKE-A": 4}), {"do": "file", "file": book([("101", "FAKE-B", 20, 0)])}, edit("d-1", state="removed"),
                   {"do": "file", "file": book([("101", "FAKE-A", 4, 4)], [["101", "PO-FAKE-01", 0, "2026-11-17", "received"]], as_of="2026-12-22T17:00:06+08:00")}, VIEW, checked(), VIEW)
        self.assertEqual((line(got[2])["check"], got[3]["saved"], line(got[4])["check"]), ("unsure", True, ""))


class OlderFileTests(unittest.TestCase):
    """The hourly file is replaced between the reads of two people who save in the same moment. Ben's page read the older one, and his rows land last."""

    FILE = book([("101", "FAKE-A", 20, 0), ("101", "FAKE-B", 5, 0)])

    def run_it(self, bens, anns=None, start=None, newer=None):
        up, _ = arrive(self.FILE, {"FAKE-A": 4})
        return play(self.FILE, start or add("2026-12-28", {"FAKE-A": 6, "FAKE-B": 2}, id="d-1"), {"do": "open", "who": "ben"}, newer or up,
                    anns or add("2027-01-15", {"FAKE-A": 3}, who="ann", id="d-2"), bens, VIEW, {"do": "file", "file": up["file"]}, VIEW, checked(), VIEW)

    def test_arrived_units_never_go_back_without_a_check(self):
        for name, bens in (("more units", edit("d-1", who="ben", date="2026-12-28", items={"FAKE-A": 7, "FAKE-B": 2}, blind=True)),
                           ("another item changed", edit("d-1", who="ben", date="2026-12-28", items={"FAKE-A": 6, "FAKE-B": 1}, blind=True)),
                           ("a new delivery", add("2026-12-27", {"FAKE-A": 5}, who="ben", blind=True))):
            got = self.run_it(bens)
            with self.subTest(name):
                self.assertEqual((line(got[3])["check"], line(got[3], "FAKE-B")["check"]), ("unsure", ""))
                self.assertEqual((got[5]["saved"], line(got[6])["check"]), (True, ""), "and it can be cleared")

    def test_a_save_that_puts_nothing_back_shows_none(self):
        got = self.run_it(edit("d-1", who="ben", date="2026-12-29", items={"FAKE-A": 6, "FAKE-B": 2}, blind=True))
        self.assertEqual((line(got[3])["check"], delivery(got[3], "d-1")["left"], delivery(got[3], "d-1")["arrived"]), ("", 4, 4), "only the date: 2 of FAKE-A and 2 of FAKE-B are still to come")
        got = self.run_it(edit("d-1", who="ben", state="removed", blind=True))
        self.assertEqual((line(got[3])["check"], delivery(got[3], "d-1")["left"]), ("", 0))

    def test_an_older_file_that_changes_no_units_of_the_item_asks_nothing(self):
        # The 4 come off d-0. ben, on the older file, changes another item of d-1, or keeps one of its two versions.
        up, _ = arrive(self.FILE, {"FAKE-A": 4})
        start = [add("2026-12-24", {"FAKE-A": 4}, id="d-0"), add("2026-12-28", {"FAKE-A": 6, "FAKE-B": 2}, id="d-1")]
        two = [{"do": "open", "who": "x"}, {"do": "open", "who": "y"}, edit("d-1", who="x", date="2026-12-28", items={"FAKE-A": 5, "FAKE-B": 2}, blind=True), edit("d-1", who="y", date="2026-12-29", items={"FAKE-A": 3, "FAKE-B": 2}, blind=True)]
        for name, more, units in (("another item", [], 6), ("the first version", two, 5), ("the second version", two, 3)):
            got = play(self.FILE, *start, *more, {"do": "open", "who": "ben"}, up, add("2027-01-15", {"FAKE-A": 3}, who="ann", id="d-2"),
                       edit("d-1", who="ben", date="2026-12-28", items={"FAKE-A": units, "FAKE-B": 1}, blind=True), VIEW)
            with self.subTest(name):
                self.assertEqual((line(got[-1])["check"], delivery(got[-1], "d-0")["arrived"], delivery(got[-1], "d-1")["left"], delivery(got[-1], "d-1")["choices"]), ("", 4, units + 1, []))

    def test_an_item_only_in_the_older_file_asks_for_a_check_once_goods_arrive(self):
        # Both change d-1: ben on the older file, which has FAKE-A, ann on the newer one, which does not. Then FAKE-A is back with 4 received.
        off = copy.deepcopy(self.FILE)
        off.update(as_of_local="2026-12-22T15:30:06+08:00", lines=[r for r in self.FILE["lines"] if r[1] != "FAKE-A"])
        up, _ = arrive(self.FILE, {"FAKE-A": 4})
        old, new = {"do": "file", "file": self.FILE}, {"do": "file", "file": off}
        start = [add("2026-12-28", {"FAKE-A": 4, "FAKE-B": 2}, id="d-1"), add("2027-01-15", {"FAKE-A": 9}, id="d-2"), {"do": "open", "who": "ben"}, new, {"do": "open", "who": "ann"}]
        ben = edit("d-1", who="ben", date="2026-12-29", items={"FAKE-A": 3, "FAKE-B": 2}, blind=True)
        ann = edit("d-1", who="ann", date="2026-12-30", items={"FAKE-B": 1}, blind=True)
        for name, saves in (("the newer file last", (ben, ann)), ("the older file last", (ann, ben))):
            got = play(self.FILE, *start, *saves, up, VIEW, checked(), VIEW, old, VIEW)
            with self.subTest(name):
                self.assertEqual(len(delivery(got[4], "d-1")["choices"]), 2)
                self.assertEqual((line(got[4])["check"], line(got[6])["check"]), ("unsure", ""))
            got = play(self.FILE, *start, *saves, old, VIEW)
            self.assertEqual(line(got[-1])["check"], "", "nothing arrived")


class NotComingTests(unittest.TestCase):
    FILE = book([("101", "FAKE-A", 10, 0)])

    def drop(self, units, who="a", order="101", **extra):
        return dict({"do": "save", "who": who, "draft": {"state": "not_coming", "poKey": order, "date": "", "note": "Discontinued", "items": {"FAKE-A": units}}}, **extra)

    def test_units_that_came_after_all_give_no_warning_however_many_entries_there_are(self):
        up, later = arrive(self.FILE, {"FAKE-A": 7})
        note = {"do": "save", "who": "a", "draft": {"ref": "d-1", "state": "not_coming", "poKey": "101", "date": "", "note": "Vendor confirmed", "items": {"FAKE-A": 2}}}
        for name, entries in (("one", [self.drop(4)]), ("two", [self.drop(2), self.drop(2)])):
            got = play(self.FILE, *entries, up, VIEW)
            with self.subTest(name):
                self.assertEqual([line(got[-1])[k] for k in ("open", "notComing", "undated", "check")], [3, 3, 0, ""])
        got = play(self.FILE, self.drop(2), self.drop(2), up, note, VIEW)
        self.assertEqual((got[2]["outcome"], line(got[3])["check"]), ({"result": "saved"}, ""), "the next save blames nobody")

    def test_a_reversed_receipt_is_no_clash_for_units_that_fit_without_it(self):
        # 8 of 10 are not coming, 4 arrive and are reversed. The 2 dated then fit. The 4 keyed again blame nobody.
        up, more = arrive(self.FILE, {"FAKE-A": 4})
        down, less = arrive(more, {"FAKE-A": 0}, hour=17)
        again, _ = arrive(less, {"FAKE-A": 4}, hour=18)
        got = play(self.FILE, self.drop(4), self.drop(4), up, {"do": "save", "who": "a", "draft": {"ref": "d-1", "state": "not_coming", "poKey": "101", "date": "", "note": "Vendor confirmed", "items": {"FAKE-A": 4}}},
                   down, checked(), add("2027-01-20", {"FAKE-A": 2}), again, VIEW)
        self.assertEqual((got[4]["outcome"], line(got[-1])["check"]), ({"result": "saved"}, ""))

    def test_entries_that_never_fitted_are_still_flagged_after_goods_arrive(self):
        both = [{"do": "open", "who": "ann"}, {"do": "open", "who": "ben"}]
        dated = add("2027-01-09", {"FAKE-A": 6}, who="ben", blind=True)
        up, _ = arrive(self.FILE, {"FAKE-A": 3})
        for name, saves in (("not coming twice", (self.drop(6, "ann", blind=True), self.drop(6, "ben", blind=True))), ("not coming, then a date", (self.drop(6, "ann", blind=True), dated)),
                            ("a date, then not coming", (dated, self.drop(6, "ann", blind=True)))):
            got = play(self.FILE, *both, *saves, VIEW, up, VIEW)
            with self.subTest(name):
                self.assertEqual((got[1]["outcome"]["result"], line(got[2])["check"], line(got[3])["check"]), ("over", "over", "over"))
        got = play(self.FILE, *both, self.drop(6, "ann", blind=True), self.drop(6, "ben", blind=True), edit("d-2", state="removed"), up, VIEW)
        self.assertEqual(line(got[-1])["check"], "", "one of the two removed")
        for name, cure in (("one lowered", [self.drop(4, "ann")]), ("one removed, a smaller one added", [edit("d-2", state="removed"), self.drop(4)])):
            if name == "one lowered":
                cure[0]["draft"]["ref"] = "d-2"
            got = play(self.FILE, *both, self.drop(6, "ann", blind=True), self.drop(6, "ben", blind=True), VIEW, *cure, up, VIEW)
            with self.subTest(name):
                self.assertEqual((line(got[2])["check"], line(got[-1])["check"]), ("over", ""), "put right, so units that come after all are no clash")
        cut = {"do": "file", "file": book([("101", "FAKE-A", 3, 0)])}
        self.assertEqual(line(play(self.FILE, self.drop(2), self.drop(2), cut, VIEW)[-1])["check"], "over", "the order was cut below them")


class NoLinkToNotComingTests(unittest.TestCase):
    """#292 row 30: a receipt with no order link, while the oldest open order's units are marked as not coming."""

    ORDERS = [["101", "PO-FAKE-01", 0, "2026-08-14", "open"], ["102", "PO-FAKE-02", 0, "2026-11-17", "open"]]
    LINES = [("101", "FAKE-A", 4, 0), ("102", "FAKE-A", 10, 0)]
    DROP = {"do": "save", "who": "a", "id": "d-old", "draft": {"state": "not_coming", "poKey": "101", "date": "", "note": "Discontinued", "items": {"FAKE-A": 4}}}
    ENTRIES = [DROP, add("2026-12-20", {"FAKE-A": 10}, order="102", id="d-new")]

    def came(self, units=4, lines=LINES, orders=ORDERS, day="2026-12-22"):
        return {"do": "file", "file": book(lines, orders, unlinked=[("FAKE-A", 0, day, units)], as_of="2026-12-22T16:00:06+08:00")}

    def checks(self, view):
        return [line(view, order=k)["check"] for k in ("101", "102")]

    def test_it_stays_on_the_oldest_order_and_both_orders_ask_for_a_check(self):
        file, day = book(self.LINES, self.ORDERS), {"do": "today", "today": "2026-12-19"}
        got = play(file, day, *self.ENTRIES, VIEW, self.came(), VIEW, checked(who="ann"), VIEW, self.came(5), VIEW)
        self.assertEqual((self.checks(got[2]), self.checks(got[3])), (["", ""], ["no_link", "no_link_other"]))
        self.assertEqual([(line(got[3], order=k)["open"], line(got[3], order=k)["unlinked"]) for k in ("101", "102")], [(0, 4), (10, 0)])
        self.assertEqual((got[4]["saved"], self.checks(got[5])), (True, ["", ""]), "marked as checked on the order that holds the receipt")

    def test_more_with_no_link_after_it_was_checked_asks_again(self):
        lines = [("101", "FAKE-A", 6, 0), ("102", "FAKE-A", 10, 0)]
        drop = dict(self.DROP, draft=dict(self.DROP["draft"], items={"FAKE-A": 6}))
        four, five = self.came(4, lines), self.came(5, lines)
        got = play(book(lines, self.ORDERS), drop, four, checked(), VIEW, five, VIEW, {"do": "open", "who": "ann"}, self.came(6, lines), checked(who="ann", blind=True), VIEW)
        self.assertEqual((got[1]["outcome"], self.checks(got[2]), self.checks(got[3])), ({"result": "saved"}, ["", ""], ["no_link", "no_link_other"]))
        self.assertEqual((got[4]["outcome"], self.checks(got[5])), ({"result": "still"}, ["no_link", "no_link_other"]), "one more came in the moment of the save")

    def test_it_shows_once_the_check_before_it_is_settled(self):
        lines = [("101", "FAKE-A", 6, 0), ("101", "FAKE-B", 5, 0), ("102", "FAKE-A", 10, 0)]
        got = play(book(lines, self.ORDERS), self.DROP, add("2027-01-08", {"FAKE-A": 2, "FAKE-B": 5}, id="d-1"), {"do": "file", "file": book(lines[1:], self.ORDERS)},
                   edit("d-1", date="2027-01-09", items={"FAKE-B": 5}), self.came(4, lines), VIEW, checked(), VIEW, checked(), VIEW)
        self.assertEqual([line(got[n])["check"] for n in (3, 5, 7)], ["unsure", "no_link", ""])

    def test_marking_units_as_not_coming_never_moves_a_receipt_to_another_order(self):
        lines = [("101", "FAKE-A", 8, 0), ("102", "FAKE-A", 10, 0)]
        got = play(self.came(lines=lines)["file"], VIEW, self.DROP, VIEW)
        self.assertEqual([[line(v, order=k)["received"] for k in ("101", "102")] for v in (got[0], got[2])], [[4, 0], [4, 0]])
        self.assertEqual(self.checks(got[2]), ["", ""], "the 4 still open are the ones not coming: nothing is unclear")

    def test_no_check_when_only_one_order_can_be_meant(self):
        file, day = book(self.LINES, self.ORDERS), {"do": "today", "today": "2026-12-19"}
        later = [self.ORDERS[0], ["102", "PO-FAKE-02", 0, "2026-12-23", "open"]]
        other = [self.ORDERS[0], ["102", "PO-FAKE-02", 1, "2026-11-17", "open"]]
        full = [self.LINES[0], ("102", "FAKE-A", 10, 10)]
        for name, step in (("the other order is newer than the receipt", self.came(orders=later)), ("another vendor", self.came(orders=other)), ("the other order has it all", self.came(lines=full))):
            with self.subTest(name):
                self.assertEqual(self.checks(play(file, day, *self.ENTRIES, step, VIEW)[-1])[0], "")
        # Not coming on the other order either: no order waits for it.
        both = dict(self.DROP, id="d-new", draft=dict(self.DROP["draft"], poKey="102", items={"FAKE-A": 10}))
        self.assertEqual(self.checks(play(file, self.DROP, both, self.came(), VIEW)[-1]), ["", ""])
        some = dict(both, draft=dict(both["draft"], items={"FAKE-A": 9}))
        self.assertEqual(self.checks(play(file, self.DROP, some, self.came(), VIEW)[-1]), ["no_link", "no_link_other"], "it waits for 1")
        # 6 of 10 are still expected on the oldest order: 3 with no link are some of those.
        wide = [("101", "FAKE-A", 10, 0), ("102", "FAKE-A", 10, 0)]
        self.assertEqual(self.checks(play(book(wide, self.ORDERS), self.DROP, self.came(3, lines=wide), VIEW)[-1]), ["", ""])


class SheetRowTests(unittest.TestCase):
    FILE = book([("101", "FAKE-A", 10, 0)])
    GOOD = ["d-9", 1, "", "101", "PO-FAKE-01", "Vendor A", "2027-01-05", "", "active", 4, 1, "u-1", "2026-12-22T15:00:00+08:00",
            "2026-12-22T15:00:06+08:00", "c-9"]

    def test_rows_damaged_by_hand_are_listed_and_ignored(self):
        def row(**changes):
            out = list(self.GOOD)
            for at, value in changes.items():
                out[int(at[1:])] = value
            return {"do": "raw", "tab": "deliveries", "row": out}
        good_item = {"do": "raw", "tab": "items", "row": ["c-9", "d-9", "FAKE-A", 4, 0]}
        for name, steps in (("date", [good_item, row(_6="5/1/2027")]), ("state", [good_item, row(_8="maybe")]),
                            ("units", [good_item, row(_9="four")]), ("items missing", [row()]),
                            ("items do not add up", [good_item, row(_9=5)]), ("based on nothing", [row(_10=0)]),
                            ("item units", [{"do": "raw", "tab": "items", "row": ["c-9", "d-9", "FAKE-A", "x", 0]}, row()]),
                            ("a check that holds units", [good_item, row(_7="reversed", _8="checked")]),
                            ("a check of nothing known", [{"do": "raw", "tab": "items", "row": ["c-9", "d-9", "FAKE-A", 0, 0]}, row(_8="checked", _9=0)])):
            with self.subTest(name):
                view = play(self.FILE, *steps, VIEW)[0]
                self.assertEqual((view["deliveries"], view["totals"]["dated"]), ([], 0))
                self.assertGreaterEqual(len(view["problems"]), 1)
                self.assertTrue(all(p["row"] >= 2 and p["tab"] for p in view["problems"]))
        view = play(self.FILE, good_item, row(), row(), {"do": "raw", "tab": "deliveries", "row": ["", None]}, VIEW)[0]
        self.assertEqual((len(view["deliveries"]), view["totals"]["dated"], view["problems"]), (1, 4, []))
        self.assertEqual(view["deliveries"][0]["choices"], [], "one change written twice is not two changes")

    def test_an_empty_row_stops_saving_only_when_rows_follow_it(self):
        blank = {"do": "raw", "tab": "deliveries", "row": [""] * 15}
        self.assertTrue(play(self.FILE, blank, add("2027-01-05", {"FAKE-A": 1}))[0]["saved"])
        got = play(self.FILE, blank, {"do": "raw", "tab": "deliveries", "row": self.GOOD}, add("2027-01-05", {"FAKE-A": 1}))[0]
        self.assertEqual([e["code"] for e in got["errors"]], ["gap"])
        self.assertIn("Deliveries row 2 is empty", got["errors"][0]["message"])

    def test_numbers_that_the_sheet_returns_as_text_or_the_other_way_round_still_read(self):
        row = list(self.GOOD)
        row[1], row[3], row[9], row[10] = "1", 101, "4", "1"
        view = play(self.FILE, {"do": "raw", "tab": "items", "row": ["c-9", "d-9", "FAKE-A", "4", "0"]},
                    {"do": "raw", "tab": "deliveries", "row": row}, VIEW)[0]
        self.assertEqual((view["totals"]["dated"], view["problems"]), (4, []))

    def test_a_value_the_sheet_changed_is_caught_after_the_save(self):
        # A Sheet column that is not plain text turns the code 00123 into 123: the read-back must not say saved.
        rows = {"delivery": self.GOOD, "items": [["c-9", "d-9", "00123", 4, 0]]}
        got = play(self.FILE, {"do": "raw", "tab": "items", "row": ["c-9", "d-9", 123, 4, 0]},
                   {"do": "raw", "tab": "deliveries", "row": self.GOOD}, {"do": "outcome", "rows": rows})
        self.assertEqual(got[0]["result"], "changed_by_sheet")

    def test_wrong_headers_and_a_wrong_file_are_refused(self):
        code = ("const D=require(process.argv[1]);const t=(f)=>{try{f();return 'ok'}catch(e){return e.code}};"
                "process.stdout.write(JSON.stringify([t(()=>D.parseSheet([D.DELIVERY_HEADERS.slice(1)],[D.ITEM_HEADERS])),"
                "t(()=>D.parseSheet([],[D.ITEM_HEADERS])),t(()=>D.readOrderFile({schema:'other'})),t(()=>D.readOrderFile(null))]))")
        proc = subprocess.run(["node", "-e", code, str(MODULE)], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(proc.stdout), ["sheet_layout", "sheet_layout", "file_schema", "file_schema"])


class ClockTests(unittest.TestCase):
    def test_today_is_singapore_time_and_the_file_goes_stale_after_its_limit(self):
        code = ("const D=require(process.argv[1]);const b={asOf:'2026-12-22T15:00:00+08:00',staleAfter:70};"
                "process.stdout.write(JSON.stringify([D.today(Date.parse('2026-12-22T15:59:00Z')),D.today(Date.parse('2026-12-22T16:01:00Z')),"
                "D.isStale(b,Date.parse('2026-12-22T16:10:00+08:00')),D.isStale(b,Date.parse('2026-12-22T16:11:00+08:00')),"
                "D.stamp(Date.parse('2026-12-22T16:01:02Z'))]))")
        proc = subprocess.run(["node", "-e", code, str(MODULE)], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(proc.stdout), ["2026-12-22", "2026-12-23", False, True, "2026-12-23T00:01:02+08:00"])


if __name__ == "__main__":
    unittest.main()
