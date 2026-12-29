"""Offline tests for the hand-over of approved stock bills to the AutoCount poster (#197 row 52).

Node walks the committed workflow against a made-up Drive and Sheet (tests/test_stock_bills_workflows.py). The files it saves
are read, judged and posted by the real poster program against a fake AutoCount book (tests/test_autocount_ap_poster.py).
Every supplier, number, item and amount here is invented.
"""

from __future__ import annotations

import base64
import copy
from datetime import datetime
from decimal import Decimal
import json
import re
import unittest
from unittest import mock

from tests import test_autocount_ap_poster as poster
from tests.test_stock_bills_workflows import (
    CHECK, COLUMNS, FOLDERS, FREIGHT, GR, ON, PEOPLE, PI, PO, ROOT, SHARED, Case, World, ac_doc, ac_line, bill_line, books, drive_file, form, load, runtime, supplier, text)

ap = poster.ap
NEW_COLUMNS = ["undo", "posting", "posting_note", "sent_at"]


def day(at: str, hours: int) -> str:
    """The time `hours` hours after 10:50 on 20 December, and the same for the AutoCount file a little before it."""
    return "2026-12-%02dT%02d:%s+08:00" % (20 + (10 + hours) // 24, (10 + hours) % 24, at)


class HandOverCase(Case):
    def bill(self, forms=None, ac=None, suppliers=None, tick=True, **more) -> World:
        """One bill found, compared, ticked by a person and checked again an hour later."""
        world = World(suppliers=suppliers, **({"items": more.pop("items")} if "items" in more else {}))
        world.ac, world.hour = ac or books([PO], [GR]), 0
        world.books(world.ac)
        world.file("INV 70001.pdf", forms or form())
        self.quiet(world.run("drafts"))
        self.check(world)
        if tick:
            world.fill(world.rows()[0]["invoice_no"], approve=True, approved_check=world.rows()[0]["check_id"])
            self.check(world)
        return world

    def check(self, world: World, code: str | None = None, settings=None, **more) -> dict:
        """The next hourly check, with a fresh AutoCount file."""
        world.hour += 1
        world.now = day("50:00", world.hour)
        if "ac" in more:
            world.ac = more.pop("ac")
        world.books({**world.ac, "as_at_local": day("36:00", world.hour)} if not more.pop("stale", False) else {**world.ac, "as_at_local": day("36:00", world.hour - 3)})
        log = world.run("check", ON if settings is None else settings, **more)
        return self.alerted(log, code) and log if code else self.quiet(log)

    def content(self, world: World, kind="approved") -> str | None:
        found = [f for f in world.data["drive"] if FOLDERS[kind] in f["parents"] and f["name"] == world.rows()[0]["row_id"] + ".json"]
        self.assertLessEqual(len(found), 1)
        return base64.b64decode(found[0]["content"]).decode() if found else None

    def sent(self, world: World, kind="approved") -> dict | None:
        """The file at the poster, as the poster's own reader takes it."""
        content = self.content(world, kind)
        if content is None:
            return None
        raw = json.loads(content)
        (ap.parse_approved if kind == "approved" else ap.parse_undo)(raw, world.rows()[0]["row_id"])
        return raw

    def put(self, world: World, kind: str, content) -> None:
        """A file as somebody else (the poster) leaves it in the queue."""
        row_id = world.rows()[0]["row_id"]
        world.data["drive"] = [f for f in world.data["drive"] if (f["parents"], f["name"]) != ([FOLDERS[kind]], row_id + ".json")]
        world.data["drive"].append(drive_file(row_id + ".json", FOLDERS[kind], content if isinstance(content, str) else json.dumps(content), id=kind + "-file-0001"))

    def drop(self, world: World, *kinds: str) -> None:
        """A person deletes files of the queue folders, or moves them out."""
        world.data["drive"] = [f for f in world.data["drive"] if not any(FOLDERS[kind] in f["parents"] for kind in kinds)]

    def answer(self, world: World, status: str, reason=None, **more) -> dict:
        """An answer of the poster to the file that is there now."""
        file = self.sent(world)
        at = file["approved_at"] if file else None
        record = {"schema": ap.RESULT_SCHEMA, "row_id": world.rows()[0]["row_id"], "status": status, "book": "EXAMPLE", "dry_run": status == "DRY_RUN", "reason": reason,
                  "ac2_doc_no": "PI-EX901" if status in ("POSTED", "CANCELLED") else None, "payload_sha256": "0" * 64, "at": world.now, "approved_at": at, **more}
        self.put(world, "results", record)
        return record

    def says(self, world: World) -> tuple:
        row = world.rows()[0]
        return row["posting"], row["posting_note"]

    def assertSays(self, world: World, posting: str, *parts: str) -> None:
        state, note = self.says(world)
        self.assertEqual(posting, state, note)
        for part in parts:
            self.assertIn(part, note)

    def assertUnticked(self, world: World) -> None:
        """The mark of a check that saw `approve` unticked: it names the row and the approval that ended. Never sent: nothing to end."""
        file = self.sent(world)
        self.assertEqual("unticked after %s (%s)" % (file["approved_at"][:16].replace("T", " "), world.rows()[0]["row_id"]) if file else "", world.rows()[0]["sent_at"])

    def by_hand(self, posting: str, part: str, forms=None, ac=None, **more) -> World:
        """The row says so before anyone ticks it, and a tick sends nothing."""
        world = self.bill(forms, ac, tick=False, **more)
        self.assertSays(world, posting, part)
        row = world.rows()[0]
        self.assertEqual("CHECK", row["status"], row["result"])
        world.fill(row["invoice_no"], approve=True, approved_check=row["check_id"])
        self.check(world)
        self.assertEqual("APPROVED", world.rows()[0]["status"])
        self.assertSays(world, posting, part)
        self.assertIsNone(self.content(world))
        return world

    def payload(self, forms=None, ac=None, **more) -> dict:
        world = self.bill(forms, ac, **more)
        self.assertSays(world, "SENT", "Approved and sent.")
        return self.sent(world)["payload"]


def receipt(*lines, key="2", number="GR-000001", **more) -> dict:
    return ac_doc(key, number, list(lines), **{"supplier_reference": "70001", **more})


def gst_line(key, price="100.00", qty=1, code="TX", inclusive=False, **more) -> dict:
    """A receipt line in Singapore dollars with 9% GST on top of the price, or taken out of it."""
    amount = Decimal(price) * qty
    tax = (amount * 9 / (109 if inclusive else 100)).quantize(Decimal("0.01"))
    return ac_line(key, qty=qty, price=price, **{"tax_code": code, "tax_amount": text(tax), "amount": text(amount), "amount_before_tax": text(amount - tax if inclusive else amount), **more})


SGD = {"currency": "SGD", "rate": "1"}
SGD_SUPPLIER = [supplier(currency="SGD", tax="yes")]


class PlanTests(HandOverCase):
    """What is sent: the very receipt lines, the charges, the tax and the totals."""

    def test_a_bill_for_a_whole_receipt(self) -> None:
        world = self.bill()
        file, row = self.sent(world), world.row()
        self.assertEqual({"supplier": "400-a001", "creditor_code": "400-A001", "invoice_no": "70001", "invoice_date": "2026-12-10", "currency": "USD", "tax_treatment": "none",
                          "item_match": "exact", "charges": [], "goods_total": "50.00", "charges_total": "0.00", "tax_total": "0.00", "total": "50.00",
                          "lines": [{"receipt_no": "GR-000001", "receipt_key": 2, "line_key": 21, "item_code": "ALP-100", "uom": "PCS", "qty": "10", "unit_price": "5"}]}, file["payload"])
        self.assertEqual({"schema", "kind", "row_id", "check_id", "approved_at", "payload", "payload_sha256"}, set(file))
        self.assertEqual(("stock_pi", row["check_id"], "2026-12-20T12:50:00+08:00"), (file["kind"], file["check_id"], file["approved_at"]))
        self.assertEqual(("APPROVED", "SENT", "2026-12-20 12:50"), (row["status"], row["posting"], row["sent_at"]))
        # Nothing of a consignment bill, and no description of an item.
        for name in ("supplier_name", "check_result", "description", "Made-up thing", "KNIFE"):
            self.assertNotIn(name, self.content(world))

    def test_five_receipts_on_one_bill(self) -> None:
        orders = ac_doc("1", "PO-000001", [ac_line("11", qty=50)], day="2026-11-01")
        receipts = [receipt(ac_line(str(200 + i), qty=10, sources=[("PO", "1", "11", 10)]), key=str(20 + i), number="GR-00000%d" % i, supplier_reference="70001 %d/5" % i) for i in range(1, 6)]
        world = World()
        world.ac, world.hour = books([orders], receipts), 0
        world.file("INV 70001.pdf", form(lines=[bill_line(qty=50)]))
        self.quiet(world.run("drafts"))
        world.fill(use_receipts=" ".join(r["number"] for r in receipts))
        self.check(world)
        world.approve()
        self.check(world)
        sent = self.sent(world)["payload"]
        self.assertEqual([("GR-00000%d" % i, 20 + i, 200 + i, "10") for i in range(1, 6)], [(l["receipt_no"], l["receipt_key"], l["line_key"], l["qty"]) for l in sent["lines"]])
        self.assertEqual("250.00", sent["total"])

    def test_a_part_of_a_receipt(self) -> None:
        got = receipt(ac_line("21", qty=12, sources=[("PO", "1", "11", 10)]))
        self.assertEqual([("10", "5")], [(l["qty"], l["unit_price"]) for l in self.payload(ac=books([PO], [got]))["lines"]])
        # On two lines of the receipt nobody can say which of them is billed.
        two = receipt(ac_line("21", qty=6), ac_line("22", qty=6))
        self.by_hand("BY HAND", "only a part of what was received is billed", ac=books([PO], [two]))
        # A whole line left over is no guess: the bill does not bill it.
        more = receipt(*GR["lines"], ac_line("22", "ALP-200", 3, "8.00"))
        self.assertEqual([21], [l["line_key"] for l in self.payload(ac=books([PO], [more]))["lines"]])

    def test_the_rest_of_a_receipt_that_is_partly_billed(self) -> None:
        first = ac_doc("9", "PI-000009", [ac_line("91", qty=4, sources=[("GR", "2", "21", 4)])], supplier_reference="60000")
        sent = self.payload(form(lines=[bill_line(qty=6)]), books([PO], [GR], [first]))
        self.assertEqual([("6", "30.00")], [(l["qty"], sent["total"]) for l in sent["lines"]])

    def test_a_match_by_style_only(self) -> None:
        # The bill names style AB200, AutoCount has it in two colours.
        lines = [ac_line("21", "ALP-200", 4, "8.00"), ac_line("22", "ALP-201", 6, "8.00")]
        sent = self.payload(form(lines=[bill_line("AB200", 10, "8.00")]), books([], [receipt(*lines)]))
        self.assertEqual(("style", ["4", "6"]), (sent["item_match"], [l["qty"] for l in sent["lines"]]))
        for got in (lines, [ac_line("21", "ALP-200", 10, "8.00")]):
            self.by_hand("BY HAND", "only a part of what was received is billed", form(lines=[bill_line("AB200", 9, "8.00")]), books([], [receipt(*got)]))
        self.by_hand("BY HAND", "by style only and does not bill the whole receipt", form(lines=[bill_line("AB200", 10, "8.00")]), books([], [receipt(*lines, ac_line("23", "GAM-1", 1, "3.00"))]))

    def test_freight_and_charges(self) -> None:
        other = {"kind": "other", "description": "Handling", "amount": "2.50"}
        sent = self.payload(form(charges=[FREIGHT, other]))
        self.assertEqual(([{"kind": "freight", "amount": "40.00"}, {"kind": "other", "amount": "2.50"}], "50.00", "42.50", "92.50"),
                         tuple(sent[k] for k in ("charges", "goods_total", "charges_total", "total")))
        # Freight that stands on the receipt is billed from there, and not a second time.
        sent = self.payload(form(charges=[FREIGHT]), books([PO], [receipt(*GR["lines"], ac_line("22", "FREIGHT", 1, "40.00"))]))
        self.assertEqual(([21, 22], [], "90.00", "0.00", "90.00"), ([l["line_key"] for l in sent["lines"]], *(sent[k] for k in ("charges", "goods_total", "charges_total", "total"))))

    def test_a_rounding_posts_and_more_does_not(self) -> None:
        self.assertEqual("50.05", self.payload(form(total="50.05"))["total"])
        self.by_hand("BY HAND", "do not add up to its total", form(total="50.06"))
        yen = {"currency": "JPY", "rate": "0.009"}
        ac = lambda price: books([], [receipt(ac_line("21", price=price), **yen)])
        bill = lambda total: form(lines=[bill_line(price="500")], currency="JPY", total=total)
        self.assertEqual("5005.00", self.payload(bill("5005"), ac("500"), suppliers=[supplier(currency="JPY")])["total"])
        self.by_hand("BY HAND", "do not add up to its total", bill("5006"), ac("500"), suppliers=[supplier(currency="JPY")])

    def test_gst_on_top_and_gst_included(self) -> None:
        added = form(lines=[bill_line(qty=1, price="100.00")], currency="SGD", tax_amount="9")
        sent = self.payload(added, books([], [receipt(gst_line("21"), **SGD)]), suppliers=SGD_SUPPLIER)
        self.assertEqual(("added", "100.00", "9.00", "109.00"), tuple(sent[k] for k in ("tax_treatment", "goods_total", "tax_total", "total")))
        included = form(lines=[bill_line(qty=1, price="109.00")], currency="SGD", tax_amount="9", total="109")
        sent = self.payload(included, books([], [receipt(gst_line("21", "109.00", inclusive=True), tax_inclusive=True, **SGD)]), suppliers=SGD_SUPPLIER)
        self.assertEqual(("included", "109.00", "9.00", "109.00"), tuple(sent[k] for k in ("tax_treatment", "goods_total", "tax_total", "total")))

    def test_the_gst_does_not_fit(self) -> None:
        bill = lambda **more: form(lines=[bill_line(qty=1, price="100.00")], **{"currency": "SGD", "tax_amount": "9", **more})
        on = lambda *lines, **more: books([], [receipt(*(lines or [gst_line("21")]), **{**SGD, **more})])
        self.by_hand("BY HAND", "its GST is not 9%", bill(tax_amount="8"), on(), suppliers=SGD_SUPPLIER)
        self.by_hand("BY HAND", "it shows no GST", bill(tax_amount=""), on(), suppliers=SGD_SUPPLIER)
        # A person corrects the receipt in AutoCount.
        self.by_hand("WAITS", "the GST on GR-000001 is not right", bill(), on(gst_line("21", code="ZR")), suppliers=SGD_SUPPLIER)
        self.by_hand("WAITS", "the GST on GR-000001 is not right", bill(), on(tax_inclusive=True), suppliers=SGD_SUPPLIER)
        # A supplier that charges none.
        no_gst = [supplier(currency="SGD")]
        self.by_hand("BY HAND", "this supplier charges none", bill(), on(), suppliers=no_gst)
        self.by_hand("WAITS", "the GST on GR-000001 is not right", bill(tax_amount=""), on(), suppliers=no_gst)

    def test_every_other_reason_to_key_it_by_hand(self) -> None:
        line = GR["lines"][0]
        gr = lambda **more: books([PO], [receipt({**line, **more})])
        cases = {
            "the price is not the one on the receipt": dict(forms=form(lines=[bill_line(price="5.10")])),
            "1 line of the bill is not found in AutoCount": dict(forms=form(lines=[bill_line(), bill_line("ZZ999", 1, "3.00")])),
            "it takes a discount off the whole bill": dict(forms=form(discount_total="5")),
            "free units or a discount": dict(ac=gr(free_quantity="2")),
            "its invoice number has 31 characters, and AutoCount takes 30": dict(forms=form("7" * 31)),
            "the exchange rate on the receipt cannot be right": dict(ac=books([PO], [{**GR, "rate": "1"}])),
            "holds something that cannot be sent": dict(ac=gr(unit="PCS\u00b2")),
        }
        for part, given in cases.items():
            with self.subTest(part):
                self.by_hand("BY HAND", part, **given)
        with self.subTest("a price with 8 decimals"):
            self.by_hand("BY HAND", "cannot be sent", form(lines=[bill_line(price="5.00")]), gr(unit_price="5.00000001"))
        with self.subTest("no rate"):
            self.by_hand("BY HAND", "the exchange rate", ac=books([PO], [{**GR, "rate": ""}]))
        with self.subTest("a line of the receipt with a discount"):
            self.by_hand("BY HAND", "free units or a discount", ac=gr(discount="1"))

    def test_a_number_of_30_characters_is_sent(self) -> None:
        self.assertEqual("7" * 30, self.payload(form("7" * 30), books([PO], [{**GR, "supplier_reference": "7" * 30}]))["invoice_no"])

    def test_ten_small_roundings_together_are_no_rounding(self) -> None:
        items = [["IT-%d" % i, "AL_AB%d_THING" % (500 + i), "", "A"] for i in range(10)]
        self.by_hand("BY HAND", "the goods on the receipt do not give the total of the bill", form(lines=[bill_line("AB%d" % (500 + i), 10, "3.335", "33.36") for i in range(10)]),
                     books([], [receipt(*[ac_line(str(30 + i), item="IT-%d" % i, qty=10, price="3.335", amount="33.35") for i in range(10)])]), items=items)

    def test_receipts_with_two_rates(self) -> None:
        two = [receipt(ac_line("21", qty=5)), receipt(ac_line("41", qty=5), key="4", number="GR-000002", rate="1.36")]
        world = self.bill(ac=books([], two), tick=False)
        world.fill(use_receipts="GR-000001 GR-000002")
        self.check(world)
        self.assertSays(world, "BY HAND", "different exchange rates")

    def test_400_lines_are_sent_and_401_are_not(self) -> None:
        def many(count):
            return dict(forms=form(lines=[bill_line(qty=count)]), ac=books([], [receipt(*(ac_line(str(1000 + i), qty=1) for i in range(count)))]))
        self.assertEqual(400, len(self.payload(**many(400))["lines"]))
        self.by_hand("BY HAND", "too many lines", **many(401))

    def test_more_billed_than_received_waits_for_the_goods(self) -> None:
        self.by_hand("WAITS", "more is billed than was received", ac=books([PO], [receipt(ac_line("21", qty=8))]))
        self.by_hand("WAITS", "billed, but not on the receipt", form(lines=[bill_line(), bill_line("AB200", 1, "8.00")]))

    def test_two_open_bills_for_the_same_goods_wait(self) -> None:
        world = self.bill(tick=False)
        world.file("INV 70002.pdf", form("70002", references=["GR-000001"]))
        world.now = day("41:00", 5)
        self.quiet(world.run("drafts"))
        world.fill("70002", use_receipts="GR-000001")
        self.check(world)
        for number in ("70001", "70002"):
            self.assertEqual("WAITS", world.row(number)["posting"], world.row(number))
            self.assertIn("another open row bills the same receipt", world.row(number)["posting_note"])

    def test_both_sides_take_the_same_spellings_for_one_number(self) -> None:
        spellings = json.loads((ROOT / "tests" / "fixtures" / "stock_bill_number_spellings.fake.fixture").read_text(encoding="utf-8"))["spellings"]
        code = SHARED.read_text(encoding="utf-8") + "\nreturn [{ json: { keys: %s.map(sbKey) } }];" % json.dumps([typed for typed, _ in spellings])
        result = runtime.run_code_steps([{"code": code, "input": [{"json": {}}]}])[0]
        self.assertEqual([key for _, key in spellings], result["output"][0]["json"]["keys"])


class QueueTests(HandOverCase):
    """When a file is written, and when it is marked as taken back."""

    def test_off_writes_no_file_and_leaves_the_new_cells_empty(self) -> None:
        world = self.bill(tick=False)
        on = copy.deepcopy(world)
        for name in NEW_COLUMNS:
            world.fill(**{name: ""})
        world.approve()
        log = self.check(world, settings={})
        self.assertEqual("APPROVED", world.row()["status"])
        self.assertEqual(["", "", "", ""], [world.row()[name] for name in NEW_COLUMNS])
        self.assertEqual([], log["saved"])
        self.assertFalse({"List Queue Files", "Save Queue File", "Read Sheet After Saving"} & set(log["steps"]))
        # All other cells are the same with it on.
        on.approve()
        self.check(on)
        old = [name for name in COLUMNS if name not in NEW_COLUMNS]
        self.assertEqual([world.row()[name] for name in old], [on.row()[name] for name in old])

    def test_the_export_is_off_and_a_wrong_switch_stops_the_run(self) -> None:
        settings = next(n for n in load(CHECK)["nodes"] if n["name"] == "Stock Check Settings")["parameters"]["assignments"]["assignments"]
        self.assertEqual(["off"], [a["value"] for a in settings if a["name"] == "post_approved"])
        world = self.bill(tick=False)
        for bad in ({"post_approved": "yes"}, {"post_approved": ""}, {**ON, "undo_folder_id": "REPLACE_WITH_AP_UNDO_FOLDER_ID"}):
            with self.subTest(bad):
                self.check(copy.deepcopy(world), "SB_SETTINGS", settings=bad)

    def test_one_approval_is_one_file(self) -> None:
        world = self.bill()
        first = self.content(world)
        for _ in range(2):
            log = self.check(world)
            self.assertEqual(([], first), (log["saved"], self.content(world)))
        self.assertSays(world, "SENT")

    def test_nothing_is_sent_without_a_tick_that_counts(self) -> None:
        for cells in ({}, {"approve": True}, {"approve": True, "approved_check": "c-0000000000000000"}, {"approve": "yes"}, {"set_aside": True, "approve": True}):
            with self.subTest(cells):
                world = self.bill(tick=False)
                world.fill(**cells)
                self.check(world)
                self.assertIsNone(self.content(world))
                self.assertSays(world, "")

    def test_a_tick_that_goes_away_takes_the_file_back(self) -> None:
        keyed = books([PO], [GR], [PI])
        changed = books([PO], [receipt(ac_line("21", qty=11, sources=[("PO", "1", "11", 10)]))])
        for name, act in {"untick": lambda w: w.fill(approve=False), "set aside": lambda w: w.fill(set_aside=True), "undo ticked": lambda w: w.fill(undo=True),
                          "another check": lambda w: setattr(w, "ac", changed), "keyed by staff": lambda w: setattr(w, "ac", keyed)}.items():
            with self.subTest(name):
                world = self.bill()
                before = self.sent(world)
                act(world)
                self.check(world)
                after = self.sent(world)
                self.assertEqual({**before["payload"], "withdrawn": True}, after["payload"])
                self.assertEqual((before["approved_at"], before["check_id"]), (after["approved_at"], after["check_id"]), "the poster knows which approval is taken back")
                self.assertEqual("" if name == "keyed by staff" else "WITHDRAWN", self.says(world)[0])
                # Once.
                self.assertEqual([], self.check(world)["saved"])

    def test_a_new_tick_after_that_is_a_new_approval(self) -> None:
        world = self.bill()
        first = self.sent(world)
        world.fill(approve=False)
        self.check(world)
        world.approve()
        self.check(world)
        again = self.sent(world)
        self.assertNotIn("withdrawn", again["payload"])
        self.assertGreater(again["approved_at"], first["approved_at"])
        self.assertSays(world, "SENT")

    def test_old_autocount_data_changes_nothing_that_was_sent(self) -> None:
        world = self.bill()
        first = self.content(world)
        self.check(world, "SB_AC_FILE_OLD", stale=True)
        self.assertEqual(first, self.content(world))
        self.assertSays(world, "SENT")
        # But a tick that goes away is seen all the same, and the answer is read.
        self.answer(world, "HELD", "receipt_cancelled", retry="new_tick")
        self.check(world, "SB_AC_FILE_OLD", stale=True)
        self.assertSays(world, "NOT POSTED", "the receipt was cancelled")
        world.fill(approve=False)
        self.check(world, "SB_AC_FILE_OLD", stale=True)
        self.assertIs(True, self.sent(world)["payload"]["withdrawn"])

    def test_a_new_approval_never_rests_on_old_data(self) -> None:
        world = self.bill(tick=False)
        world.approve()
        self.check(world, "SB_AC_FILE_OLD", stale=True)
        self.assertIsNone(self.content(world))

    def test_a_save_that_fails_is_said_and_tried_again(self) -> None:
        for how in ("save_fails", "save_breaks_off"):
            with self.subTest(how):
                world = self.bill(tick=False)
                world.approve()
                self.check(world, "SB_QUEUE_SAVE", **{how: True})
                self.assertSays(world, "NOT SENT", "The next check tries again")
                self.assertEqual(("APPROVED", ""), (world.row()["status"], world.row()["sent_at"]))
                self.check(world)
                self.assertSays(world, "SENT")
                self.assertEqual("2026-12-20T13:50:00+08:00", self.sent(world)["approved_at"])

    def test_a_save_told_as_failed_that_did_arrive_is_not_made_twice(self) -> None:
        world = self.bill()
        first = self.content(world)
        world.fill(posting="NOT SENT", posting_note="Approved, but the file could not be saved.", sent_at="")
        self.assertEqual([], self.check(world)["saved"])
        self.assertEqual(first, self.content(world))
        self.assertSays(world, "SENT")
        self.assertEqual("2026-12-20 12:50", world.row()["sent_at"])

    def test_a_file_that_cannot_be_taken_back_is_said_and_tried_again(self) -> None:
        world = self.bill()
        world.fill(approve=False, set_aside=True)
        self.check(world, "SB_QUEUE_SAVE", save_fails=True)
        self.assertSays(world, "NOT TAKEN BACK", "until then the bill can still be posted")
        self.assertNotIn("withdrawn", self.sent(world)["payload"])
        # Set aside or not: the row stays open until that is done.
        self.check(world)
        self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
        self.assertSays(world, "WITHDRAWN")

    def test_a_file_that_cannot_be_read_stops_only_its_row(self) -> None:
        world = self.bill()
        first = self.content(world)
        self.check(world, "SB_QUEUE_READ", fail={"Download Queue File": 500})
        self.assertEqual((first, "SENT"), (self.content(world), world.row()["posting"]))
        self.assertEqual(world.now[:16].replace("T", " "), world.row()["checked_at"], "the comparison itself is written all the same")
        world.fill(approve=False)
        self.check(world, "SB_QUEUE_READ", fail={"Download Queue File": 500})
        self.assertEqual(first, self.content(world), "nobody knows what was sent, so nothing is written over it")
        self.check(world)
        self.assertSays(world, "WITHDRAWN")
        self.assertUnticked(world)

    def test_the_list_of_the_queue_is_complete_or_not_used(self) -> None:
        world = self.bill()
        # The folders hold the files of the other approvals too, so the list comes in pages.
        world.data["drive"][:0] = [drive_file("consign-ex%06d.json" % i, FOLDERS["approved"], "{}", id="other-file-%04d" % i) for i in range(5)]
        self.answer(world, "HELD", "receipt_cancelled", retry="new_tick")
        self.check(world, page_size=2)
        self.assertSays(world, "NOT POSTED")
        before = copy.deepcopy(world.data["sheet"])
        self.check(world, "SB_QUEUE_LIST", fail={"List Queue Files": 500})
        self.assertEqual(before, world.data["sheet"])

    def test_a_download_that_gets_no_answer_stops_the_hand_over(self) -> None:
        # The answers would be taken for the files of other rows, and a bill that was sent would be sent again.
        world = self.bill()
        self.answer(world, "HELD", "receipt_cancelled", retry="new_tick")
        first, sheet = self.content(world), copy.deepcopy(world.data["sheet"])
        world.hour += 1
        world.now = day("50:00", world.hour)
        world.books({**world.ac, "as_at_local": day("36:00", world.hour)})
        for lost in (0, 1):
            log = world.run("check", ON, no_answer={"Download Queue File": lost})
            self.assertEqual({"stock_bills:compare:sb_queue_read", "stock_bills:compare:unexpected_error"}, {a["key"] for a in log["alerts"]})
            self.assertEqual(([], first, sheet), (log["saved"], self.content(world), world.data["sheet"]))

    def test_the_file_of_an_older_check_is_not_the_answer_to_a_new_tick(self) -> None:
        world = self.bill(form(charges=[FREIGHT]))
        other = {**GR, "lines": [{**GR["lines"][0], "key": "29"}], "number": "GR-000009"}
        self.check(world, "SB_QUEUE_SAVE", ac=books([PO], [other]), save_fails=True)
        self.assertSays(world, "NOT TAKEN BACK")
        world.approve()
        self.check(world)
        file = self.sent(world)
        self.assertEqual((world.row()["check_id"], "GR-000009"), (file["check_id"], file["payload"]["lines"][0]["receipt_no"]))

    def test_an_answer_that_cannot_be_read_sends_nothing_new(self) -> None:
        world = self.bill()
        world.fill(approve=False)
        self.check(world)
        before = self.content(world)
        world.approve()
        self.put(world, "results", "damaged")
        self.check(world, "SB_QUEUE_READ")
        self.assertEqual(before, self.content(world))

    def test_two_files_for_one_row_are_left_alone(self) -> None:
        world = self.bill()
        twin = {**next(f for f in world.data["drive"] if FOLDERS["approved"] in f["parents"]), "id": "approved-twin-001"}
        world.data["drive"].append(twin)
        world.fill(approve=False)
        self.assertEqual([], self.check(world, "SB_QUEUE_TWICE")["saved"])
        self.assertSays(world, "SENT")

    def test_a_damaged_file_is_sent_again(self) -> None:
        world = self.bill()
        self.put(world, "approved", '{"schema": "xb.ap_po')
        self.check(world)
        self.assertEqual("2026-12-20T13:50:00+08:00", self.sent(world)["approved_at"])

    def test_a_person_who_changes_the_row_meanwhile_is_not_overruled(self) -> None:
        tick = COLUMNS.index("approve")
        # Unticked after the comparison, or another receipt named: nothing is sent.
        for change in ([1, tick, False], [1, COLUMNS.index("use_receipts"), "GR-000009"]):
            world = self.bill(tick=False)
            world.approve()
            self.check(world, before_read={"Read Sheet Again": [change]})
            self.assertIsNone(self.content(world))
        # Set aside after the comparison: what was sent is taken back at once.
        world = self.bill()
        self.check(world, before_read={"Read Sheet Again": [[1, COLUMNS.index("set_aside"), True]]})
        self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
        # Unticked while the file was saved: the row waits, and the next check takes it back.
        world = self.bill(tick=False)
        world.approve()
        self.check(world, before_read={"Read Sheet After Saving": [[1, tick, False]]})
        self.assertIsNotNone(self.content(world))
        self.assertEqual("", world.row()["posting"])
        self.check(world)
        self.assertIs(True, self.sent(world)["payload"]["withdrawn"])

    def test_rows_that_move_while_a_file_is_saved(self) -> None:
        world = self.bill(tick=False)
        world.file("INV 70002.pdf", form("70002", [bill_line("ZZ999", 3, "8.00")]))
        self.quiet(world.run("drafts"))
        world.approve()
        self.check(world, before_read={"Read Sheet After Saving": "reverse"})
        self.assertEqual([("SENT", "2026-12-20 12:50"), ("", "")], [(world.row(n)["posting"], world.row(n)["sent_at"]) for n in ("70001", "70002")])

    def test_steps_that_n8n_did_not_run_send_and_say_nothing(self) -> None:
        for step in ("Pick Queue Files", "Plan Hand-Over"):
            with self.subTest(step):
                world = self.bill(tick=False)
                world.approve()
                before = copy.deepcopy(world.data["sheet"])
                self.check(world, "SB_STEP_NOT_RUN", not_run=[step])
                self.assertEqual((before, None), (world.data["sheet"], self.content(world)))


class AnswerTests(HandOverCase):
    """What the row says about each answer of the poster, and the undo."""

    def test_every_reason_of_the_poster_has_its_words(self) -> None:
        words = re.search(r"const SB_POSTER_WORDS = \{(.*?)\n\};", SHARED.read_text(encoding="utf-8"), re.S).group(1)
        told = set(re.findall(r"\b([a-z0-9_]+): '", words))
        self.assertEqual(set(), set(ap.STOCK_RETRY) - told)
        self.assertEqual({ap.LOGIN_REFUSED, "approval_changed_after_tick", "approved_file_unreadable"}, told - set(ap.STOCK_RETRY))

    def test_every_answer_in_plain_words_with_the_next_step(self) -> None:
        cases = [
            (("DRY_RUN", None, {"would": "post"}), "DRY RUN", "Trial run: this bill would be posted.", "Key it as today."),
            (("DRY_RUN", "charge_item_not_set", {"would": "hold"}), "DRY RUN", "would not be posted: accounts have not named an AutoCount item", "Key it as today."),
            (("HELD", "charge_item_not_set", {"retry": "auto"}), "HELD", "accounts have not named an AutoCount item", "No new tick is needed."),
            (("HELD", "supplier_not_configured", {"retry": "auto"}), "HELD", "not set up in the poster", "Staff key it in AutoCount, as today"),
            (("HELD", "stock_supplier_off", {"retry": "auto"}), "HELD", "not switched on in the poster", "Staff key it in AutoCount, as today"),
            (("HELD", "before_from_date,charge_item_not_set", {"retry": "auto"}), "HELD", "before the start date", "Staff key it in AutoCount, as today"),
            (("HELD", "supplier_invoice_no_used_by_cancelled", {"retry": "by_hand"}), "BY HAND", "a cancelled invoice in AutoCount keeps this number", "-R1", "tick set_aside"),
            (("HELD", "receipt_changed", {"retry": "new_tick"}), "NOT POSTED", "the receipt was changed after the check", "untick approve", "tick again"),
            (("HELD", "supplier_invoice_no_used,looks_like_another_invoice", {"retry": "by_hand"}), "BY HAND", "already has an invoice with this number; AutoCount has an invoice", "Key this bill in AutoCount by hand"),
            (("HELD", "ac2_refused_example", {"retry": "new_tick"}), "NOT POSTED", "AutoCount refused it (ac2_refused_example)", "tick again"),
            (("HELD", "bridge_no_answer", {"retry": "new_tick"}), "NOT POSTED", "the poster could not finish it (bridge_no_answer)", "tick again"),
            (("POSTED", None, {}), "POSTED", "Posted as PI-EX901.", "To cancel it, tick undo."),
            (("POSTED", "rounding_difference", {}), "POSTED", "The total differs by a rounding."),
            (("POSTED", "posted_after_bridge_error,readback_mismatch_total", {}), "POSTED", "Look at it in AutoCount now", "readback_mismatch_total"),
        ]
        start = self.bill()
        for (status, reason, more), posting, *parts in cases:
            with self.subTest(status=status, reason=reason):
                world = copy.deepcopy(start)
                self.answer(world, status, reason, **more)
                log = self.check(world)
                self.assertSays(world, posting, *parts)
                self.assertEqual([], log["saved"], "an answer alone sends nothing")
                self.assertEqual([], self.check(world)["saved"])
                self.assertSays(world, posting, *parts)

    def test_an_answer_to_an_older_approval_is_ignored(self) -> None:
        world = self.bill()
        old = self.sent(world)["approved_at"]
        world.fill(approve=False)
        self.check(world)
        world.approve()
        self.check(world)
        for status, more in (("HELD", {"retry": "by_hand"}), ("DRY_RUN", {"would": "post"}), ("CANCELLED", {})):
            with self.subTest(status):
                self.answer(world, status, "receipt_changed" if status == "HELD" else None, approved_at=old, **more)
                self.check(world)
                self.assertSays(world, "SENT")
        # An invoice that stands in AutoCount is never ignored: it can be undone.
        self.answer(world, "POSTED", approved_at=old)
        self.check(world)
        self.assertSays(world, "POSTED", "PI-EX901")

    def test_an_approval_given_while_the_bill_was_posted_is_undone_with_it(self) -> None:
        # The answer came late, so the row was unticked and ticked again meanwhile. The poster never uses that second approval.
        world = self.bill()
        old = self.sent(world)["approved_at"]
        world.fill(approve=False)
        self.check(world)
        world.approve()
        self.check(world)
        self.answer(world, "POSTED", approved_at=old)
        self.check(world)
        world.fill(undo=True)
        self.check(world)
        self.answer(world, "CANCELLED", approved_at=old, requested_at=self.sent(world, "undo")["requested_at"])
        world.fill(undo=False)
        self.check(world)
        self.assertSays(world, "CANCELLED")

    def test_an_answer_that_cannot_be_read(self) -> None:
        good = {"schema": ap.RESULT_SCHEMA, "status": "POSTED", "ac2_doc_no": "PI-EX901", "reason": None}
        start = self.bill()
        for bad in ("", "{", "[]", json.dumps({**good, "row_id": "sb-another0000001"}), json.dumps({**good, "row_id": start.row()["row_id"], "ac2_doc_no": None}),
                    json.dumps({**good, "row_id": start.row()["row_id"], "status": "DONE"}), json.dumps({**good, "row_id": start.row()["row_id"], "reason": "Alpha owes 5"})):
            with self.subTest(bad):
                world = copy.deepcopy(start)
                self.put(world, "results", bad)
                self.check(world, "SB_QUEUE_READ")
                self.assertSays(world, "SENT", "Its answer could not be read")
                world.fill(approve=False)
                self.check(world, "SB_QUEUE_READ")
                self.assertIs(True, self.sent(world)["payload"]["withdrawn"], "a tick that goes away is always passed on")
        # A row that was posted keeps what it says.
        world = copy.deepcopy(start)
        self.answer(world, "POSTED")
        self.check(world)
        self.put(world, "results", "{")
        world.fill(undo=True)
        self.assertEqual([], self.check(world, "SB_QUEUE_READ")["saved"])
        self.assertSays(world, "POSTED")

    def posted(self) -> World:
        world = self.bill()
        self.answer(world, "POSTED")
        self.check(world)
        self.assertSays(world, "POSTED")
        return world

    def test_the_undo(self) -> None:
        world = self.posted()
        approved = self.content(world)
        world.fill(undo=True)
        self.check(world)
        file = self.sent(world, "undo")
        self.assertEqual({"schema": ap.UNDO_SCHEMA, "row_id": world.row()["row_id"], "requested_at": "2026-12-20T14:50:00+08:00"}, file)
        self.assertSays(world, "UNDO ASKED", "PI-EX901")
        self.assertEqual(approved, self.content(world))
        # Once, also when the tick goes away again.
        world.fill(undo=False)
        self.assertEqual([], self.check(world)["saved"])
        self.assertSays(world, "UNDO ASKED", "cannot be called back")
        self.answer(world, "CANCELLED", requested_at=file["requested_at"])
        self.check(world)
        self.assertSays(world, "CANCELLED", "PI-EX901 is cancelled", "-R1", "tick set_aside", "not sent again under this tick")
        self.assertIs(True, world.row()["approve"], "the cells of people are never touched")

    def test_an_undo_is_taken_only_from_a_row_that_says_posted(self) -> None:
        # Ticked before: it takes the approval back. The poster was faster, so the bill is posted and stays.
        world = self.bill()
        world.fill(undo=True)
        self.check(world)
        self.assertSays(world, "WITHDRAWN", "Undo works only when posting says POSTED: untick undo.")
        self.answer(world, "POSTED")
        self.check(world)
        self.assertIsNone(self.content(world, "undo"))
        self.assertSays(world, "UNDO NOT DONE", "Posted as PI-EX901", "untick undo")
        self.check(world)
        self.assertIsNone(self.content(world, "undo"))
        world.fill(undo=False)
        self.check(world)
        self.assertSays(world, "POSTED")
        world.fill(undo=True)
        self.check(world)
        self.assertIsNotNone(self.content(world, "undo"))

    def test_an_undo_that_was_refused_can_be_asked_again(self) -> None:
        world = self.posted()
        world.fill(undo=True)
        self.check(world)
        first = self.sent(world, "undo")
        self.answer(world, "POSTED", "undo_example", requested_at=first["requested_at"])
        self.check(world)
        self.assertSays(world, "UNDO NOT DONE", "it is still in AutoCount", "The last undo was refused (undo_example)")
        self.assertEqual(first, self.sent(world, "undo"))
        world.fill(undo=False)
        self.check(world)
        self.assertSays(world, "POSTED", "The last undo was refused")
        world.fill(undo=True)
        self.check(world)
        self.assertGreater(self.sent(world, "undo")["requested_at"], first["requested_at"])
        self.assertSays(world, "UNDO ASKED")

    def test_the_undo_of_an_earlier_invoice_says_nothing_about_this_one(self) -> None:
        world = self.posted()
        old = {"schema": ap.UNDO_SCHEMA, "row_id": world.row()["row_id"], "requested_at": "2026-12-20T09:00:00+08:00"}
        self.put(world, "undo", old)
        self.check(world)
        self.assertSays(world, "POSTED")
        world.fill(undo=True)
        self.check(world)
        self.assertGreater(self.sent(world, "undo")["requested_at"], old["requested_at"])

    def test_an_undo_that_could_not_be_saved(self) -> None:
        for how in ("save_fails", "save_breaks_off"):
            with self.subTest(how):
                world = self.posted()
                world.fill(undo=True)
                self.check(world, "SB_QUEUE_SAVE", **{how: True})
                self.assertSays(world, "POSTED", "The undo could not be sent")
                self.check(world)
                self.assertSays(world, "UNDO ASKED")
                self.assertIsNotNone(self.sent(world, "undo"))

    def test_a_cancelled_bill_is_not_sent_again_by_itself(self) -> None:
        world = self.posted()
        self.answer(world, "CANCELLED")
        first = self.content(world)
        self.check(world)
        self.assertEqual(first, self.content(world))
        # Unticked and ticked again it is a new approval: the poster then holds it for its number.
        world.fill(approve=False)
        self.check(world)
        self.assertSays(world, "CANCELLED")
        world.approve()
        self.check(world)
        self.assertGreater(self.sent(world)["approved_at"], json.loads(first)["approved_at"])

    def test_a_cancelled_bill_whose_file_is_gone_is_not_sent_again(self) -> None:
        world = self.posted()
        world.fill(undo=True)
        self.check(world)
        self.answer(world, "CANCELLED", requested_at=self.sent(world, "undo")["requested_at"])
        self.check(world)
        world.data["drive"] = [f for f in world.data["drive"] if FOLDERS["approved"] not in f["parents"]]
        world.fill(undo=False)
        for tick in (True, False, True):
            world.fill(approve=tick)
            self.check(world)
            self.assertIsNone(self.content(world))
            self.assertSays(world, "CANCELLED")

    def test_a_cancelled_bill_that_staff_keyed_again_closes_with_set_aside(self) -> None:
        world = self.posted()
        world.fill(undo=True)
        self.check(world)
        self.answer(world, "CANCELLED", requested_at=self.sent(world, "undo")["requested_at"])
        # Keyed as the row says, under another number: the check does not take it for this bill.
        self.check(world, ac=books([PO], [GR], [{**PI, "supplier_reference": "70001-R1"}]))
        self.assertSays(world, "CANCELLED", "tick set_aside")
        self.assertNotEqual("IN AUTOCOUNT", world.row()["status"])
        world.fill(set_aside=True)
        self.check(world)
        self.assertEqual(("SET ASIDE", "CANCELLED"), (world.row()["status"], world.row()["posting"]))
        before = copy.deepcopy(world.data["sheet"])
        self.assertEqual([], self.check(world)["saved"])
        self.assertEqual(before, world.data["sheet"])

    def test_the_cells_of_people_are_not_written(self) -> None:
        world = self.posted()
        world.fill(undo=True)
        before = {name: world.row()[name] for name in PEOPLE}
        self.check(world)
        self.check(world)
        self.assertEqual(before, {name: world.row()[name] for name in PEOPLE})


class UsedUpTickTests(HandOverCase):
    """One tick sends one file. After a stop nothing goes out until a check has seen `approve` unticked."""

    NEW_TICK = "untick approve, wait until this note changes"

    def stays_until_a_new_tick(self, world: World, posting: str, *parts: str, ac=None) -> None:
        """Nobody touches `approve`: nothing is sent. Unticked and ticked again within the hour: neither. Then a real new tick."""
        before = self.content(world)
        for _ in range(3):
            self.assertEqual([], self.check(world, **({"ac": ac} if ac else {}))["saved"])
            self.assertSays(world, posting, *parts)
        self.assertEqual(before, self.content(world))
        world.fill(approve=False)
        self.check(world)
        self.assertNotIn(self.NEW_TICK, self.says(world)[1])
        self.assertUnticked(world)
        world.approve()
        self.check(world)
        self.assertSays(world, "SENT")
        self.assertNotIn("withdrawn", self.sent(world)["payload"])
        self.assertNotEqual(before, self.content(world))

    def test_a_bill_that_was_stopped(self) -> None:
        for name in ("undo", "set_aside"):
            with self.subTest(name):
                world = self.bill()
                world.fill(**{name: True})
                self.check(world)
                self.assertSays(world, "WITHDRAWN", self.NEW_TICK)
                world.fill(**{name: False})
                self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)

    def test_a_receipt_that_was_wrong_for_a_while(self) -> None:
        # The tax code changes no check_id, so the tick still names the check of this row.
        bill = form(lines=[bill_line(qty=1, price="100.00")], currency="SGD", tax_amount="9")
        right, wrong = (books([], [receipt(gst_line("21", code=code), **SGD)]) for code in ("TX", "ZR"))
        world = self.bill(bill, right, suppliers=SGD_SUPPLIER)
        check_id = world.row()["check_id"]
        self.check(world, ac=wrong)
        self.assertSays(world, "WAITS", "the GST on GR-000001 is not right", self.NEW_TICK)
        self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
        self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK, ac=right)
        self.assertEqual(check_id, world.row()["check_id"])

    def test_a_bill_that_never_went_out_goes_when_its_receipt_is_put_right(self) -> None:
        bill = form(lines=[bill_line(qty=1, price="100.00")], currency="SGD", tax_amount="9")
        right, wrong = (books([], [receipt(gst_line("21", code=code), **SGD)]) for code in ("TX", "ZR"))
        world = self.bill(bill, wrong, suppliers=SGD_SUPPLIER)
        self.assertSays(world, "WAITS", "the next check sends it")
        self.check(world, ac=right)
        self.assertSays(world, "SENT")
        # The same for a new tick on a bill that was taken back before.
        world.fill(approve=False)
        self.check(world, ac=wrong)
        world.approve()
        self.check(world)
        self.assertSays(world, "WAITS", "the next check sends it")
        self.check(world, ac=right)
        self.assertSays(world, "SENT")
        self.assertNotIn("withdrawn", self.sent(world)["payload"])

    def test_a_bill_that_staff_were_told_to_key(self) -> None:
        discount = receipt({**GR["lines"][0], "discount": "1"})
        for name, bad in (("rate", {**GR, "rate": "1"}), ("discount", discount)):
            with self.subTest(name):
                world = self.bill(ac=books([PO], [bad]))
                self.assertSays(world, "BY HAND", "staff key it in AutoCount")
                check_id = world.row()["check_id"]
                self.stays_until_a_new_tick(world, "BY HAND", self.NEW_TICK, ac=books([PO], [GR]))
                self.assertEqual(check_id, world.row()["check_id"])
        # Also when it waits for something in between.
        bill = form(lines=[bill_line(qty=1, price="100.00")], currency="SGD", tax_amount="9")
        got = lambda code, rate: books([], [receipt(gst_line("21", code=code), currency="SGD", rate=rate)])
        world = self.bill(bill, got("TX", "1.2"), suppliers=SGD_SUPPLIER)
        self.assertSays(world, "BY HAND")
        self.check(world, ac=got("ZR", "1"))
        self.assertSays(world, "BY HAND", self.NEW_TICK)
        self.stays_until_a_new_tick(world, "BY HAND", self.NEW_TICK, ac=got("TX", "1"))

    def test_a_bill_whose_invoice_staff_took_out_again(self) -> None:
        keyed, open_again = books([PO], [GR], [PI]), books([PO], [GR])
        world = self.bill()
        self.check(world, ac=keyed)
        self.assertSays(world, "")
        self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK, ac=open_again)
        # Never sent: approved and keyed before the hand-over was switched on.
        world = self.bill(tick=False)
        world.approve()
        self.check(world, settings={})
        self.check(world, ac=keyed)
        self.assertEqual("IN AUTOCOUNT", world.row()["status"])
        self.stays_until_a_new_tick(world, "BY HAND", self.NEW_TICK, ac=open_again)

    def test_a_quick_untick_that_no_check_saw(self) -> None:
        world = self.bill()
        world.fill(set_aside=True)
        self.check(world)
        world.fill(set_aside=False, approve=False)
        world.approve()
        self.assertEqual([], self.check(world)["saved"])
        self.assertSays(world, "WITHDRAWN", self.NEW_TICK)

    def test_the_file_that_was_taken_back_is_gone(self) -> None:
        world = self.bill()
        world.fill(set_aside=True)
        self.check(world)
        world.data["drive"] = [f for f in world.data["drive"] if FOLDERS["approved"] not in f["parents"]]
        world.fill(set_aside=False)
        self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)

    def test_a_file_that_is_deleted_after_the_stop(self) -> None:
        # Nobody touches `approve`. The row knows what it was told, also when the poster's answer is deleted with the file.
        def waits() -> World:
            world = self.bill()
            world.fill(undo=True)
            self.check(world)
            world.fill(undo=False)
            self.check(world, ac=books([PO], [{**GR, "lines": [{**GR["lines"][0], "tax_code": "TX"}]}]))
            return world

        def refused() -> World:
            world = self.bill()
            self.answer(world, "HELD", "receipt_changed", retry="new_tick")
            self.check(world)
            return world

        def cancelled() -> World:
            world = self.bill()
            self.answer(world, "CANCELLED")
            self.check(world)
            return world

        def not_taken_back() -> World:
            world = self.bill()
            world.fill(undo=True)
            self.check(world, "SB_QUEUE_SAVE", save_fails=True)
            world.fill(undo=False)
            return world

        for posting, state in {"WAITS": waits, "NOT POSTED": refused, "CANCELLED": cancelled, "NOT TAKEN BACK": not_taken_back}.items():
            for gone in (("approved",), ("approved", "undo", "results")):
                with self.subTest(posting, gone=gone):
                    world = state()
                    self.assertSays(world, posting)
                    self.drop(world, *gone)
                    if posting == "CANCELLED" and "results" not in gone:
                        self.assertEqual([], self.check(world, ac=books([PO], [GR]))["saved"])
                        self.assertSays(world, "CANCELLED", "not sent again under this tick")
                    else:
                        self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK, ac=books([PO], [GR]))

    def test_a_file_that_is_deleted_before_the_check_sees_the_stop(self) -> None:
        for before in (None, ("DRY_RUN", None, {"would": "post"}), ("HELD", "charge_item_not_set", {"retry": "auto"})):
            for stop, go_on in (({"undo": True}, {"undo": False}), ({"set_aside": True}, {"set_aside": False})):
                with self.subTest(before=before and before[0], stop=stop):
                    world = self.bill()
                    if before:
                        self.answer(world, *before[:2], **before[2])
                        self.check(world)
                    self.drop(world, "approved")
                    world.fill(**stop)
                    self.check(world)
                    self.assertSays(world, "WITHDRAWN", self.NEW_TICK)
                    world.fill(**go_on)
                    self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)

    def test_a_last_word_stays_while_the_answer_cannot_be_read(self) -> None:
        # Were it to say SENT for that hour and lose its file in it, the old tick would send the bill again.
        for posting, answer in {"NOT POSTED": ("HELD", "receipt_changed", {"retry": "new_tick"}), "BY HAND": ("HELD", "supplier_invoice_no_used", {"retry": "by_hand"}),
                                "CANCELLED": ("CANCELLED", None, {})}.items():
            with self.subTest(posting):
                world = self.bill()
                self.answer(world, *answer[:2], **answer[2])
                self.check(world)
                said = self.says(world)
                self.put(world, "results", "damaged")
                self.check(world, "SB_QUEUE_READ")
                self.assertEqual((posting, said), (said[0], self.says(world)))
                # A tick that goes away is passed on all the same.
                other = copy.deepcopy(world)
                other.fill(approve=False)
                self.check(other, "SB_QUEUE_READ")
                self.assertIs(True, self.sent(other)["payload"]["withdrawn"])
                self.drop(world, "approved", "results")
                self.assertEqual([], self.check(world)["saved"])
                self.assertIn(self.NEW_TICK, self.says(world)[1])
        # Not the word on an older approval: Google refused to write the row when the new one went out.
        world = self.bill()
        self.answer(world, "HELD", "receipt_changed", retry="new_tick")
        self.check(world)
        world.fill(approve=False)
        self.check(world)
        world.approve()
        self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})
        world.fill(posting="NOT POSTED", sent_at="2026-12-20 12:50")
        self.put(world, "results", "damaged")
        self.check(world, "SB_QUEUE_READ")
        self.assertSays(world, "SENT", "Its answer could not be read")

    def test_a_file_that_is_deleted_while_nobody_stopped_the_bill_is_sent_again(self) -> None:
        world = self.bill()
        self.drop(world, "approved")
        self.check(world)
        self.assertSays(world, "SENT")
        self.assertEqual("2026-12-20T13:50:00+08:00", self.sent(world)["approved_at"])

    def test_by_hand_that_a_person_emptied(self) -> None:
        bad, good = books([PO], [{**GR, "rate": "1"}]), books([PO], [GR])
        empty = {"posting": "", "posting_note": ""}

        def never_sent() -> World:
            return self.bill(ac=bad)

        def ticked_in_the_same_hour() -> World:
            world = self.bill(ac=bad, tick=False)
            world.approve()
            return world

        def sent_before() -> World:
            world = self.bill()
            world.fill(approve=False)
            self.check(world, ac=bad)
            world.approve()
            return world

        def waits_now() -> World:
            world = self.bill(ac=bad)
            self.check(world, ac=books([PO], [{**GR, "lines": [{**GR["lines"][0], "tax_code": "TX"}]}]))
            return world

        for state in (never_sent, ticked_in_the_same_hour, sent_before, waits_now):
            with self.subTest(state.__name__):
                world = state()
                self.assertSays(world, "BY HAND")
                mark = world.row()["sent_at"]
                world.fill(**empty)
                self.stays_until_a_new_tick(world, "BY HAND", "left to staff", self.NEW_TICK, ac=good)
                self.assertEqual("left to staff", mark)
        # The other cell alone changes nothing either, and a bill whose reason stays says it again.
        world = never_sent()
        world.fill(sent_at="")
        self.stays_until_a_new_tick(world, "BY HAND", self.NEW_TICK, ac=good)
        world = never_sent()
        world.fill(**empty)
        self.check(world)
        self.assertSays(world, "BY HAND", "the exchange rate")

    def test_a_new_tick_that_was_stopped_before_its_file_was_saved(self) -> None:
        for name in ("undo", "set_aside"):
            with self.subTest(name):
                world = self.bill()
                world.fill(approve=False)
                self.check(world)
                world.approve()
                self.check(world, "SB_QUEUE_SAVE", save_fails=True)
                self.assertSays(world, "NOT SENT")
                world.fill(**{name: True})
                self.check(world)
                self.assertSays(world, "WITHDRAWN", self.NEW_TICK)
                world.fill(**{name: False})
                self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)

    def stopped(self, name="undo") -> World:
        """Sent, stopped by a person and let go again. Nobody touched `approve`."""
        world = self.bill()
        world.fill(**{name: True})
        self.check(world)
        world.fill(**{name: False})
        return world

    def test_a_stopped_bill_whose_cells_were_emptied(self) -> None:
        for cells in ({"sent_at": ""}, {"posting": "", "posting_note": ""}, {"sent_at": "", "posting": "", "posting_note": ""}):
            with self.subTest(cells):
                world = self.stopped()
                world.fill(**cells)
                self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)

    def test_a_stopped_bill_whose_row_could_not_be_written(self) -> None:
        # Google refuses the row twice: the row never learns that a file went out, nor that it was taken back.
        world = self.bill(tick=False)
        world.approve()
        self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})
        world.fill(undo=True)
        self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})
        self.assertEqual(("", ""), (world.row()["sent_at"], world.row()["posting"]))
        world.fill(undo=False)
        self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)

    def test_a_mark_counts_only_for_its_own_approval_and_row(self) -> None:
        # The mark of an earlier approval is still there, because Google refused the row twice after the new tick.
        world = self.bill()
        world.fill(approve=False)
        self.check(world)
        mark = world.row()["sent_at"]
        world.approve()
        self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})
        world.fill(undo=True)
        self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})
        self.assertEqual(mark, world.row()["sent_at"])
        world.fill(undo=False)
        self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)
        # The mark of another row, sent in the same minute, was dragged onto it.
        world = self.stopped()
        world.fill(sent_at="unticked after %s (sb-000000000000)" % self.sent(world)["approved_at"][:16].replace("T", " "))
        self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)

    def test_a_mark_that_was_emptied_asks_for_one_more_new_tick(self) -> None:
        world = self.bill()
        world.fill(approve=False)
        self.check(world)
        world.approve()
        world.fill(sent_at="")
        self.stays_until_a_new_tick(world, "WITHDRAWN", self.NEW_TICK)

    def test_a_new_tick_that_waits_for_its_receipt_keeps_the_mark(self) -> None:
        bill = form(lines=[bill_line(qty=1, price="100.00")], currency="SGD", tax_amount="9")
        right, wrong = (books([], [receipt(gst_line("21", code=code), **SGD)]) for code in ("TX", "ZR"))
        world = self.bill(bill, right, suppliers=SGD_SUPPLIER)
        world.fill(approve=False)
        self.check(world, ac=wrong)
        world.approve()
        for _ in range(2):
            self.check(world)
            self.assertSays(world, "WAITS", "the next check sends it")
            self.assertUnticked(world)

    def test_a_file_that_could_not_be_saved_after_a_new_tick_is_tried_again(self) -> None:
        world = self.bill()
        world.fill(approve=False)
        self.check(world)
        world.approve()
        for _ in range(2):
            self.check(world, "SB_QUEUE_SAVE", save_fails=True)
            self.assertSays(world, "NOT SENT")
        self.check(world)
        self.assertSays(world, "SENT")
        self.assertNotIn("withdrawn", self.sent(world)["payload"])


class SetAsideTests(HandOverCase):
    """A row that a person sets aside says POSTED when the poster was faster, and never asks for something that is done."""

    def test_it_stays_open_until_the_poster_has_answered(self) -> None:
        # The answers from before it was set aside are no last word: the poster may be posting this very bill.
        for before in (None, ("DRY_RUN", None, {"would": "post"}), ("HELD", "stock_supplier_off", {"retry": "auto"})):
            for after, says in ((("POSTED", None, {}), ("POSTED", "Posted as PI-EX901.")), (("HELD", "approval_withdrawn", {"retry": "new_tick"}), ("", ""))):
                with self.subTest(before=before, after=after[0]):
                    world = self.bill()
                    if before:
                        self.answer(world, *before[:2], **before[2])
                        self.check(world)
                    world.fill(set_aside=True)
                    for _ in range(3):
                        self.check(world)
                        self.assertEqual("SET ASIDE", world.row()["status"])
                        self.assertSays(world, "WITHDRAWN", "If the poster was faster, the next check says POSTED")
                    self.answer(world, *after[:2], **after[2])
                    self.check(world)
                    self.assertSays(world, *says)
                    # Now it is closed: nobody looks at it again.
                    self.assertNotIn("Compare Bills", self.check(world)["steps"])

    def test_a_bill_the_poster_had_refused_is_closed_at_once(self) -> None:
        for reason, retry in (("receipt_cancelled", "new_tick"), ("supplier_invoice_no_used", "by_hand")):
            with self.subTest(reason):
                world = self.bill()
                self.answer(world, "HELD", reason, retry=retry)
                self.check(world)
                world.fill(set_aside=True)
                self.check(world)
                self.assertEqual(("SET ASIDE", "", ""), (world.row()["status"], *self.says(world)))
                self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
                # Put back: the old tick is still used up, also when somebody cleared the queue folder.
                world.fill(set_aside=False)
                gone = copy.deepcopy(world)
                gone.data["drive"] = [f for f in gone.data["drive"] if FOLDERS["approved"] not in f["parents"]]
                for back in (world, gone):
                    self.assertEqual([], self.check(back)["saved"])
                    self.assertSays(back, "WITHDRAWN", UsedUpTickTests.NEW_TICK)

    def test_it_stays_open_while_its_files_cannot_be_read(self) -> None:
        # The row does not know that the bill went out: Google refused to write it in that hour.
        def unseen() -> World:
            world = self.bill(tick=False)
            world.approve()
            self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})
            self.assertEqual(("", ""), (world.row()["sent_at"], world.row()["posting"]))
            return world

        # Taken back, and the poster may have been faster.
        def by_hand() -> World:
            world = self.bill()
            self.check(world, ac=books([PO], [{**GR, "rate": "1"}]))
            self.assertSays(world, "BY HAND")
            return world

        def waits() -> World:
            world = self.bill()
            self.check(world, ac=books([PO], [{**GR, "lines": [{**GR["lines"][0], "tax_code": "TX"}]}]))
            self.assertSays(world, "WAITS")
            return world

        def not_given_out(world: World) -> None:
            self.check(world, "SB_QUEUE_READ", fail={"Download Queue File": 500})

        def twice(world: World) -> None:
            drive = list(world.data["drive"])
            twin = {**next(f for f in drive if FOLDERS["approved"] in f["parents"]), "id": "approved-twin-001"}
            world.data["drive"].append(twin)
            self.check(world, "SB_QUEUE_TWICE")
            world.data["drive"] = drive

        for state in (unseen, by_hand, waits):
            for lost in (not_given_out, twice):
                with self.subTest(state.__name__, lost=lost.__name__):
                    world = state()
                    said = self.says(world)
                    world.fill(set_aside=True)
                    for _ in range(2):
                        lost(world)
                        self.assertNotEqual("SET ASIDE", world.row()["status"])
                        self.assertEqual(said, self.says(world))
                    # The file is there again: it is taken back, and the row waits for the poster's answer.
                    self.check(world)
                    self.assertEqual("SET ASIDE", world.row()["status"])
                    self.assertSays(world, "WITHDRAWN")
                    self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
                    self.answer(world, "POSTED")
                    self.check(world)
                    self.assertSays(world, "POSTED", "Posted as PI-EX901.")
                    self.assertNotIn("Compare Bills", self.check(world)["steps"])

    def test_it_stays_open_while_the_answer_cannot_be_read(self) -> None:
        # Taken back before, and only the answer is missing.
        world = self.bill()
        self.check(world, ac=books([PO], [{**GR, "rate": "1"}]))
        self.assertSays(world, "BY HAND")
        world.fill(set_aside=True)
        self.put(world, "results", "damaged")
        for _ in range(2):
            self.check(world, "SB_QUEUE_READ")
            self.assertNotEqual("SET ASIDE", world.row()["status"])
        self.answer(world, "POSTED")
        self.check(world)
        self.assertEqual("SET ASIDE", world.row()["status"])
        self.assertSays(world, "POSTED")

    def test_a_row_without_files_closes_also_when_the_files_of_another_cannot_be_read(self) -> None:
        world = self.bill()
        world.file("INV 70002.pdf", form("70002", [bill_line("ZZ999", 3, "8.00")]))
        self.quiet(world.run("drafts"))
        world.fill("70002", set_aside=True)
        self.check(world, "SB_QUEUE_READ", fail={"Download Queue File": 500})
        self.assertEqual(("SET ASIDE", "SENT"), (world.row("70002")["status"], world.row("70001")["posting"]))

    def aside(self) -> World:
        """Approved and set aside before a check had sent it: the row is closed and never went out."""
        world = self.bill(tick=False)
        world.approve()
        world.fill(set_aside=True)
        self.check(world)
        self.assertEqual(("SET ASIDE", "", ""), (world.row()["status"], *self.says(world)))
        self.assertNotIn("Compare Bills", self.check(world)["steps"])
        return world

    def test_a_row_that_is_put_back_is_sent_by_the_check_after_the_one_that_opened_it(self) -> None:
        world = self.aside()
        world.fill(set_aside=False)
        self.assertEqual([], self.check(world)["saved"])
        self.assertEqual("APPROVED", world.row()["status"])
        self.assertSays(world, "NOT SENT", "The next check sends the bill")
        self.assertEqual(1, len(self.check(world)["saved"]))
        self.assertSays(world, "SENT")
        # Also after an earlier file was taken back, with a new tick that a check could tell from the old one.
        world.fill(set_aside=True)
        self.check(world)
        world.fill(approve=False)
        self.check(world)
        self.assertUnticked(world)
        world.fill(set_aside=False, approve=True)
        self.assertEqual([], self.check(world)["saved"])
        self.assertSays(world, "NOT SENT", "The next check sends the bill")
        self.assertUnticked(world)
        self.assertEqual(1, len(self.check(world)["saved"]))
        self.assertSays(world, "SENT")

    def test_a_row_that_cannot_be_written_after_it_was_put_back_sends_nothing(self) -> None:
        # While the row still says SET ASIDE, setting it aside again closes it: a file sent now would be forgotten.
        world = self.aside()
        world.fill(set_aside=False)
        for _ in range(2):
            self.assertEqual([], self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})["saved"])
            self.assertEqual("SET ASIDE", world.row()["status"])
        self.assertIsNone(self.content(world))

    def test_a_file_that_could_not_be_taken_back_is_taken_back_after_the_row_is_put_back(self) -> None:
        world = self.bill()
        world.fill(set_aside=True)
        self.check(world, "SB_QUEUE_SAVE", save_fails=True)
        self.assertEqual("SET ASIDE", world.row()["status"])
        self.assertSays(world, "NOT TAKEN BACK")
        world.fill(set_aside=False)
        self.check(world)
        self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
        self.assertSays(world, "WITHDRAWN", UsedUpTickTests.NEW_TICK)

    def test_a_row_that_is_set_aside_again_after_an_unwritten_send_takes_its_file_back(self) -> None:
        # The check that opened the row could write it, the one that sent the bill could not.
        for code, step in (("SB_SHEET_WRITE", "Write Rows"), ("SB_SHEET_READ", "Read Sheet After Saving")):
            for also in ({}, {"approve": False}):
                with self.subTest(step, also=also):
                    world = self.aside()
                    world.fill(set_aside=False)
                    self.check(world)
                    self.check(world, code, fail={step: 500})
                    self.assertNotIn("withdrawn", self.sent(world)["payload"])
                    world.fill(set_aside=True, **also)
                    self.check(world)
                    self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
                    self.assertEqual("SET ASIDE", world.row()["status"])
                    self.assertSays(world, "WITHDRAWN")

    def test_a_bill_that_staff_keyed_is_not_for_staff_to_key(self) -> None:
        # Never sent: approved and keyed before the hand-over was switched on.
        world = self.bill(tick=False)
        world.approve()
        self.check(world, settings={})
        self.check(world, ac=books([PO], [GR], [PI]))
        self.assertEqual("IN AUTOCOUNT", world.row()["status"])
        world.fill(set_aside=True)
        self.check(world)
        self.assertSays(world, "BY HAND", "This row is set aside, so there is nothing to do here.")
        self.assertNotIn("ey it", self.says(world)[1])
        # Put back after staff took the invoice out again: the old tick stays used up.
        world.fill(set_aside=False)
        self.assertEqual([], self.check(world, ac=books([PO], [GR]))["saved"])
        self.assertSays(world, "BY HAND", UsedUpTickTests.NEW_TICK)


class MatrixTests(HandOverCase):
    """Who may do what, in which state (plan #197 row 52, 5.4), seen from the check. The poster's side of the same cells is
    StockClosureMatrixTests in tests/test_autocount_ap_poster.py."""

    # state -> the poster's answer, or None when it has not answered
    STATES = {"check": None, "by_hand": None, "sent": None, "held": ("HELD", "receipt_cancelled", {"retry": "new_tick"}), "posting": None, "posted": ("POSTED", None, {}),
              "dry_run": ("DRY_RUN", None, {"would": "post"}), "cancelled": ("CANCELLED", None, {}), "in_autocount": None}
    NOTHING, BACK, UNDO, NEW = "nothing", "taken back", "undo file", "new approval"
    # (state, who): what the check writes to the queue, and what the row says after it
    CELLS = {
        ("check", "tick"): (NEW, "SENT"), ("check", "untick"): (NOTHING, ""), ("check", "again"): (NOTHING, ""), ("check", "undo"): (NOTHING, ""), ("check", "staff"): (NOTHING, ""),
        ("by_hand", "tick"): (NOTHING, "BY HAND"), ("by_hand", "untick"): (NOTHING, "BY HAND"), ("by_hand", "again"): (NOTHING, "BY HAND"), ("by_hand", "undo"): (NOTHING, "BY HAND"),
        ("by_hand", "staff"): (NOTHING, "BY HAND"),
        ("sent", "tick"): (NOTHING, "SENT"), ("sent", "untick"): (BACK, "WITHDRAWN"), ("sent", "again"): (NOTHING, "SENT"), ("sent", "undo"): (BACK, "WITHDRAWN"), ("sent", "staff"): (BACK, ""),
        ("held", "tick"): (NOTHING, "NOT POSTED"), ("held", "untick"): (BACK, "WITHDRAWN"), ("held", "again"): (NOTHING, "NOT POSTED"), ("held", "undo"): (BACK, "WITHDRAWN"), ("held", "staff"): (BACK, ""),
        ("posted", "tick"): (NOTHING, "POSTED"), ("posted", "untick"): (NOTHING, "POSTED"), ("posted", "again"): (NOTHING, "POSTED"), ("posted", "undo"): (UNDO, "UNDO ASKED"),
        ("posted", "staff"): (NOTHING, "POSTED"),
        ("cancelled", "tick"): (NOTHING, "CANCELLED"), ("cancelled", "untick"): (BACK, "CANCELLED"), ("cancelled", "again"): (NOTHING, "CANCELLED"), ("cancelled", "undo"): (BACK, "CANCELLED"),
        ("cancelled", "staff"): (BACK, "CANCELLED"),
        ("in_autocount", "tick"): (NOTHING, ""), ("in_autocount", "untick"): (NOTHING, ""), ("in_autocount", "again"): (NOTHING, ""), ("in_autocount", "undo"): (NOTHING, ""),
        ("in_autocount", "staff"): (NOTHING, ""),
        ("dry_run", "tick"): (NOTHING, "DRY RUN"), ("dry_run", "untick"): (BACK, "WITHDRAWN"), ("dry_run", "again"): (NOTHING, "DRY RUN"), ("dry_run", "undo"): (BACK, "WITHDRAWN"),
        ("dry_run", "staff"): (BACK, "DRY RUN"),
        ("check", "aside"): (NOTHING, ""), ("by_hand", "aside"): (NOTHING, "BY HAND"), ("sent", "aside"): (BACK, "WITHDRAWN"), ("held", "aside"): (BACK, ""), ("dry_run", "aside"): (BACK, "WITHDRAWN"),
        ("posted", "aside"): (NOTHING, "POSTED"), ("cancelled", "aside"): (BACK, "CANCELLED"), ("in_autocount", "aside"): (NOTHING, ""),
    }

    def state(self, name: str) -> World:
        if name == "by_hand":
            return self.bill(form(discount_total="5"))
        world = self.bill(ac=books([PO], [GR], [PI]) if name == "in_autocount" else None, tick=name not in ("check", "in_autocount"))
        if self.STATES[name]:
            self.answer(world, *self.STATES[name][:2], **self.STATES[name][2])
            self.check(world)
        return world

    def test_every_cell(self) -> None:
        # While the poster posts (POSTING) it gives no answer: for the check that is the same as SENT.
        states = set(self.STATES) - {"posting"}
        self.assertEqual({(state, who) for state in states for who in ("tick", "untick", "again", "undo", "staff", "aside")}, set(self.CELLS))
        acts = {"tick": lambda w: w.approve(), "untick": lambda w: w.fill(approve=False), "again": lambda w: None, "undo": lambda w: w.fill(undo=True),
                "staff": lambda w: setattr(w, "ac", books([PO], [GR], [PI])), "aside": lambda w: w.fill(set_aside=True)}
        for state in sorted(states):
            start = self.state(state)
            for who, act in acts.items():
                with self.subTest(state=state, who=who):
                    world = copy.deepcopy(start)
                    before = self.content(world), self.content(world, "undo")
                    act(world)
                    self.check(world)
                    after = self.sent(world)
                    wrote, posting = self.CELLS[(state, who)]
                    if wrote == self.NOTHING:
                        self.assertEqual(before, (self.content(world), self.content(world, "undo")))
                    elif wrote == self.UNDO:
                        self.assertEqual(before[0], self.content(world))
                        self.assertIsNotNone(self.sent(world, "undo"))
                    else:
                        self.assertEqual(wrote == self.BACK, after["payload"].get("withdrawn", False))
                    self.assertEqual(posting, world.row()["posting"], world.row()["posting_note"])


class RealPosterTests(HandOverCase):
    """The files of the workflow, posted and undone by the real poster program against the fake AutoCount book."""

    def setUp(self) -> None:
        early = mock.patch.object(poster, "NOW", datetime.fromisoformat("2026-12-01T10:00:00+08:00"))
        early.start()
        self.addCleanup(early.stop)
        self.case = poster.StockCase()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        book = self.case.book
        # The receipt of the made-up AutoCount file, as the poster's own reader finds it.
        book.creditors["400-A001"] = True
        head = {"creditor_code": "400-A001", "cancelled": "F", "currency_code": "USD", "currency_rate": Decimal("1.35"), "inclusive_tax": "F"}
        book.receipts = {2: dict(head, doc_key=2, doc_no="GR-000001")}
        book.receipt_rows = [book.receipt_row(2, 21, "ALP-100", "10", "5"), book.receipt_row(2, 22, "FREIGHT", "1", "40")]
        for row in book.receipt_rows:
            row["uom"] = "PCS"

    def go(self, world: World, mode="post", dry_run=False, supplier_key="400-a001") -> dict | None:
        """The queue folders go to the poster's PC, it runs, and its answers come back."""
        queue = self.case.tmp / "queue"
        name = world.rows()[0]["row_id"] + ".json"
        for kind in ("approved", "undo"):
            if self.content(world, kind) is not None:
                (queue / kind / name).write_text(self.content(world, kind), encoding="utf-8")
        self.case.now = datetime.fromisoformat(world.now[:14] + "55:00+08:00")
        entry = {"mode": mode, "creditor_code": "400-A001", "from_date": "2026-12-01", "tax_treatment": "none", "freight_item": None, "other_charge_item": None, "description": "Supplier invoice (auto)"}
        self.case.run_poster(self.case.settings(dry_run=dry_run, stock_suppliers={supplier_key: entry}))
        if not (queue / "results" / name).exists():
            return None
        result = json.loads((queue / "results" / name).read_text(encoding="utf-8"))
        self.put(world, "results", result)
        return result

    def test_from_the_tick_to_the_invoice_and_back(self) -> None:
        world = self.bill(form(charges=[FREIGHT]), books([PO], [receipt(*GR["lines"], ac_line("22", "FREIGHT", 1, "40.00"))]))
        result = self.go(world)
        self.assertEqual(("POSTED", None), (result["status"], result["reason"]))
        invoice = next(iter(self.case.book.pis.values()))
        self.assertEqual(("70001", Decimal("90.00"), 2), (invoice["head"]["supplier_invoice_no"], invoice["head"]["total"], len(invoice["lines"])))
        self.check(world)
        self.assertSays(world, "POSTED", "Posted as " + invoice["head"]["doc_no"])
        world.fill(undo=True)
        self.check(world)
        self.assertEqual("CANCELLED", self.go(world)["status"])
        self.assertEqual("T", next(iter(self.case.book.pis.values()))["head"]["cancelled"])
        self.check(world)
        self.assertSays(world, "CANCELLED", "is cancelled in AutoCount")
        # Ticked again: the number is used up in AutoCount, and the row says what to do.
        world.fill(undo=False, approve=False)
        self.check(world)
        world.approve()
        self.check(world)
        self.go(world)
        self.check(world)
        self.assertSays(world, "BY HAND", "a cancelled invoice in AutoCount keeps this number")
        self.assertEqual(1, len(self.case.bridge.posts))

    def books_now(self) -> dict:
        """AutoCount's next hourly file: the invoices that stand in the poster's made-up book now."""
        invoices = [ac_doc(str(key), pi["head"]["doc_no"], [ac_line(str(key) + "1", sources=[("GR", "2", "21", 10)])], supplier_reference=pi["head"]["supplier_invoice_no"])
                    for key, pi in self.case.book.pis.items() if pi["head"]["cancelled"] == "F"]
        return books([PO], [GR], invoices)

    def test_a_bill_that_was_stopped_is_not_posted_without_a_new_tick(self) -> None:
        world = self.bill()
        world.fill(undo=True)
        self.check(world)
        self.go(world)
        world.fill(undo=False)
        self.check(world)
        self.go(world)
        self.assertEqual([], self.case.bridge.posts)

    def test_a_cancelled_bill_is_not_sent_again_by_an_old_tick(self) -> None:
        # AutoCount's file shows the posted invoice, as it does in real life, and may be from before the cancel for an hour.
        for late in (False, True):
            for renamed in (False, True):
                with self.subTest(late_file=late, number_changed_on_the_cancelled_invoice=renamed):
                    self.case.doCleanups()
                    self.setUp()
                    world = self.bill()
                    self.go(world)
                    self.check(world, ac=self.books_now())
                    self.assertEqual("IN AUTOCOUNT", world.row()["status"])
                    world.fill(undo=True)
                    self.check(world, ac=self.books_now())
                    before = self.books_now()
                    self.assertEqual("CANCELLED", self.go(world)["status"])
                    if renamed:
                        next(iter(self.case.book.pis.values()))["head"]["supplier_invoice_no"] += "-X"
                    world.fill(undo=False)
                    self.check(world, ac=before if late else self.books_now())
                    self.assertSays(world, "CANCELLED")
                    first = self.content(world)
                    for _ in range(2):
                        self.check(world, ac=self.books_now())
                        self.go(world)
                        self.assertSays(world, "CANCELLED")
                    self.assertEqual((first, 1), (self.content(world), len(self.case.bridge.posts)))

    def test_a_first_file_the_poster_never_reads_does_not_stay_at_sent(self) -> None:
        # #197 row 182: the row said "Approved and sent" for good, and no alert came.
        world = self.bill()
        whole = self.content(world)
        with mock.patch.object(self, "content", lambda _world, kind="approved": whole[:200] if kind == "approved" else None):
            self.assertIsNone(self.go(world))  # one bad moment: nothing is said
            self.check(world)
            self.assertSays(world, "SENT", "Approved and sent.")
            self.assertEqual(("HELD", None), tuple(self.go(world)[k] for k in ("status", "approved_at")))
        self.check(world)
        self.assertSays(world, "HELD", "the poster cannot read the file of this approval. It is tried again by itself")
        self.assertEqual(whole, self.content(world))  # no second file, no new tick
        self.assertEqual("POSTED", self.go(world)["status"])
        self.check(world)
        self.assertSays(world, "POSTED")

    def test_a_second_file_the_poster_never_reads_does_not_stay_at_sent(self) -> None:
        # #197 row 186: AutoCount refused the bill, a person ticked it again, and the row said "Approved and sent" for good.
        world = self.bill()
        self.case.bridge.mode = "refused"
        self.assertEqual("ac2_refused_duplicate", self.go(world)["reason"])
        self.case.bridge.mode = "ok"
        self.check(world)
        self.assertSays(world, "NOT POSTED", "AutoCount refused it")
        world.fill(approve=False)
        self.check(world)
        world.approve()
        self.check(world)
        self.assertSays(world, "SENT", "Approved and sent.")
        whole = self.content(world)
        with mock.patch.object(self, "content", lambda _world, kind="approved": whole[:200] if kind == "approved" else None):
            self.go(world)  # one bad moment: nothing is said
            self.check(world)
            self.assertSays(world, "SENT", "Approved and sent.")
            for _ in range(2):
                self.go(world)
                self.check(world)
                self.assertSays(world, "HELD", "the poster cannot read the file of this approval. It is tried again by itself", "No new tick is needed.")
        self.assertEqual((whole, 1), (self.content(world), len(self.case.bridge.posts)))  # no second file, and nothing posted
        self.assertEqual("POSTED", self.go(world)["status"])
        self.check(world)
        self.assertSays(world, "POSTED")
        self.assertEqual(2, len(self.case.bridge.posts))

    def test_a_bill_stays_held_when_its_unreadable_file_is_then_gone_from_the_posters_folder(self) -> None:
        # #197 row 188: a second tick went back to "Approved and sent" while nothing could be posted.
        unread = "the poster cannot read the file of this approval. It is tried again by itself"
        for before in ("first file", "refused under an earlier tick", "stopped in the middle of the post"):
            for ends in ("reads again", "taken back"):
                with self.subTest(before=before, ends=ends):
                    self.case.doCleanups()
                    self.setUp()
                    world = self.bill()
                    if before == "refused under an earlier tick":
                        self.case.bridge.mode = "refused"
                        self.go(world)
                        self.check(world)
                        world.fill(approve=False)
                        self.check(world)
                        world.approve()
                        self.check(world)
                    elif before == "stopped in the middle of the post":
                        self.case.bridge.mode = "killed_before_save"
                        with self.assertRaises(KeyboardInterrupt):
                            self.go(world)
                        self.check(world)
                    self.case.bridge.mode = "ok"
                    whole = self.content(world)
                    with mock.patch.object(self, "content", lambda _world, kind="approved": whole[:200] if kind == "approved" else None):
                        for _ in range(3):
                            self.go(world)
                            self.check(world)
                    self.assertSays(world, "HELD", unread)
                    (self.case.tmp / "queue" / "approved" / (world.rows()[0]["row_id"] + ".json")).unlink()
                    with mock.patch.object(self, "content", lambda _world, kind="approved": None):
                        for _ in range(3):
                            self.go(world)
                            self.check(world)
                            self.assertSays(world, "HELD", unread)
                    if ends == "taken back":
                        world.fill(approve=False)
                        self.check(world)
                        self.assertSays(world, "WITHDRAWN")
                        self.assertEqual("approval_withdrawn", self.go(world)["reason"])
                        self.check(world)
                        self.assertSays(world, "WITHDRAWN")
                        self.assertEqual({}, self.case.book.pis)
                        world.approve()
                        self.check(world)
                        self.assertSays(world, "SENT", "Approved and sent.")
                    self.assertEqual("POSTED", self.go(world)["status"])
                    self.check(world)
                    self.assertSays(world, "POSTED")
                    self.assertEqual(1, len(self.case.book.pis))

    def test_a_bill_refused_for_good_keeps_that_answer_when_its_file_is_damaged_later(self) -> None:
        # #197 row 189: "No new tick is needed" would be wrong, because the poster never tries this tick again.
        world = self.bill()
        self.case.bridge.mode = "refused"
        self.go(world)
        self.case.bridge.mode = "ok"
        self.check(world)
        said = self.says(world)
        self.assertSays(world, "NOT POSTED", "AutoCount refused it", "then tick again")
        whole = self.content(world)
        with mock.patch.object(self, "content", lambda _world, kind="approved": whole[:200] if kind == "approved" else None):
            answers = [self.go(world) for _ in range(3)]
        self.assertEqual("approval_shape_invalid", answers[-1]["approved_file_unreadable"])  # the poster does say it
        self.check(world)
        self.assertEqual(said, self.says(world))
        self.go(world)
        self.check(world)
        self.assertEqual((said, 1), (self.says(world), len(self.case.bridge.posts)))

    def test_a_file_that_could_not_be_read_says_nothing_about_a_tick_made_after_it(self) -> None:
        world = self.bill()
        old = self.sent(world)["approved_at"]
        self.answer(world, "HELD", "ac2_refused_duplicate", retry="new_tick", approved_file_unreadable="approval_shape_invalid")
        self.check(world)
        self.assertSays(world, "NOT POSTED", "AutoCount refused it")  # the last word on this very tick stands
        record = json.loads(self.content(world, "results"))
        world.fill(approve=False)
        self.check(world)
        world.approve()
        self.check(world)
        self.assertNotEqual(old, self.sent(world)["approved_at"])
        self.assertSays(world, "SENT", "Approved and sent.")
        self.check(world)
        self.assertSays(world, "SENT", "Approved and sent.")
        self.put(world, "results", {**record, "at": world.now})  # tried again since: now it is about this tick
        self.check(world)
        self.assertSays(world, "HELD", "the poster cannot read the file of this approval")
        world.fill(approve=False)  # and it can still be taken back
        self.check(world)
        self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
        self.assertSays(world, "WITHDRAWN")

    def test_a_trial_run_posts_nothing(self) -> None:
        world = self.bill(ac=books([PO], [GR]))
        for given in ({"dry_run": True}, {"mode": "dry_run"}):
            self.assertEqual(("DRY_RUN", "post"), tuple(self.go(world, **given)[k] for k in ("status", "would")))
        self.check(world)
        self.assertSays(world, "DRY RUN", "this bill would be posted")
        self.assertEqual({}, self.case.book.pis)
        # Then posting is switched on: the same approval posts, without a new tick.
        self.assertEqual("POSTED", self.go(world)["status"])

    def test_a_bill_that_staff_key_during_the_trial_does_not_stop_the_check(self) -> None:
        world = self.bill()
        self.go(world, mode="dry_run")
        self.check(world)
        self.assertSays(world, "DRY RUN", "Key it as today")
        other = ac_doc("9", "GR-000009", [ac_line("91", qty=3, price="5.00")], supplier_reference="70009")
        world.file("INV 70009.pdf", form(number="70009", lines=[bill_line(qty=3)]))
        self.quiet(world.run("drafts"))
        # Staff key the first bill. In that hour the file is taken back, and the other row is compared as usual.
        self.check(world, ac=books([PO], [GR, other], [PI]))
        row = world.rows()[0]
        self.assertEqual(("IN AUTOCOUNT", "DRY RUN"), (row["status"], row["posting"]))
        self.assertIs(True, self.sent(world)["payload"]["withdrawn"])
        self.assertNotEqual("", world.row("70009")["checked_at"])
        self.check(world)
        # Live step L6 of the runbook: unticked, this row keeps every word, so nobody waits for a change in it.
        said = lambda: [world.row("70001")[name] for name in ("status", "posting", "posting_note", "sent_at")]
        before = said()
        self.assertEqual("2026-12-20 12:50", before[-1])
        world.fill("70001", approve=False)
        for _ in range(2):
            self.check(world)
            self.assertEqual(before, said())

    def test_a_stopped_bill_whose_file_was_deleted_is_not_posted(self) -> None:
        world = self.bill()
        world.fill(undo=True)
        self.check(world)
        self.go(world)
        world.fill(undo=False)
        self.check(world, ac=books([PO], [{**GR, "lines": [{**GR["lines"][0], "tax_code": "TX"}]}]))
        self.assertSays(world, "WAITS")
        self.drop(world, "approved")
        for _ in range(2):
            self.check(world, ac=books([PO], [GR]))
            self.go(world)
        self.assertEqual([], self.case.bridge.posts)

    def test_a_bill_that_was_posted_while_its_set_aside_row_could_not_read_the_file(self) -> None:
        world = self.bill(tick=False)
        world.approve()
        self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})
        world.fill(set_aside=True)
        self.check(world, "SB_QUEUE_READ", fail={"Download Queue File": 500})
        self.assertEqual("POSTED", self.go(world)["status"])
        self.check(world, ac=self.books_now())
        self.assertSays(world, "POSTED", "To cancel it, tick undo")

    def test_a_bill_that_is_put_back_and_set_aside_again_is_not_posted(self) -> None:
        world = self.bill(tick=False)
        world.approve()
        world.fill(set_aside=True)
        self.check(world)
        world.fill(set_aside=False)
        self.check(world, "SB_SHEET_WRITE", fail={"Write Rows": 500})
        world.fill(set_aside=True)
        self.check(world)
        self.go(world)
        self.assertEqual([], self.case.bridge.posts)

    def test_a_bill_that_was_set_aside_too_late_says_that_it_was_posted(self) -> None:
        world = self.bill()
        seen = self.content(world)
        world.fill(set_aside=True)
        self.check(world)
        taken = self.content(world)
        # The poster is busy with the file it read before.
        self.put(world, "approved", seen)
        self.assertEqual("POSTED", self.go(world)["status"])
        self.put(world, "approved", taken)
        self.check(world, ac=self.books_now())
        self.assertEqual("SET ASIDE", world.row()["status"])
        self.assertSays(world, "POSTED", "To cancel it, tick undo")
        # And the undo works from there.
        world.fill(undo=True)
        self.check(world)
        self.assertEqual("CANCELLED", self.go(world)["status"])

    def test_a_bill_that_was_set_aside_in_time_is_closed_after_the_answer(self) -> None:
        world = self.bill()
        world.fill(set_aside=True)
        self.check(world)
        self.assertEqual(("HELD", "approval_withdrawn"), tuple(self.go(world)[k] for k in ("status", "reason")))
        self.check(world)
        self.assertSays(world, "")
        self.assertEqual([], self.case.bridge.posts)

    def test_an_approval_that_was_taken_back_is_not_posted(self) -> None:
        world = self.bill()
        world.fill(approve=False)
        self.check(world)
        self.assertEqual(("HELD", "approval_withdrawn"), tuple(self.go(world)[k] for k in ("status", "reason")))
        self.check(world)
        self.assertSays(world, "WITHDRAWN")
        world.approve()
        self.check(world)
        self.assertEqual("POSTED", self.go(world)["status"])

    def test_a_supplier_that_is_not_set_up_waits(self) -> None:
        world = self.bill()
        self.go(world, supplier_key="another-supplier")
        self.check(world)
        self.assertSays(world, "HELD", "this supplier is not set up in the poster")
        self.assertEqual("POSTED", self.go(world)["status"])

    def test_a_receipt_changed_after_the_check_asks_for_a_new_tick(self) -> None:
        world = self.bill()
        self.case.book.receipt_rows[0]["unit_price"] = Decimal("6")
        self.go(world)
        self.check(world)
        self.assertSays(world, "NOT POSTED", "the receipt was changed after the check", "untick approve")


if __name__ == "__main__":
    unittest.main()
