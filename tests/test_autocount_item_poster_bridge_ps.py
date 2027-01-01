"""The item poster's bridge (#546 slice N1) under Windows PowerShell 5.1.

The AutoCount folder is the item probe's compiled stand-in, so the real bridge runs its real path: pins, login, book check, the item
members, the claim file and SaveData. In the whole-run tests the real engine starts it and reads the items back by SQL. Fake data only.
"""

from __future__ import annotations

import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _item_poster_support import SGT, USER, Book, PosterCase, ap, code, ip, poster, row, rows  # noqa: E402
from _item_probe_support import ITEM_FILE, ROOT, StandInCase, powershell  # noqa: E402

BRIDGE = ROOT / "autocount-item-poster" / "ac2_item_poster_bridge.ps1"
NEW = "EX-2001"


def request(fields: dict, book: str = ap.TEST_BOOK, new_class: str = "") -> dict:
    return {"book": book, "fields": fields, "settings": dict(poster.ITEM_SETTINGS), "new_class": new_class}


@unittest.skipUnless(powershell(), "Windows PowerShell 5.1 is not installed")
class WholeRun(PosterCase, StandInCase):
    """The engine, the real bridge and the read-back together."""

    script = BRIDGE
    mode = ""
    build = "full"
    password = "example-only"
    changed_pins: dict | None = None

    def setUp(self):
        StandInCase.setUp(self)
        store = self.store
        PosterCase.setUp(self)
        # The bridge takes a deadline at most an hour from the real time; the first item is saved 30 minutes after this one.
        self.now = datetime.now(SGT).replace(microsecond=0) - timedelta(minutes=28)
        self.book.conn.close()
        self.book = StoreBook(store=store)
        self.addCleanup(self.book.conn.close)

    def main(self, *args, **over):
        over["ac2"] = {"assembly_root": str(self.root(self.build)), "assembly_pins": self.changed_pins or self.pins(self.build)}
        return super().main(*args, **over)

    def make_bridge(self, settings, credential):
        return poster.ItemBridge(settings, ap.Ac2Credential(credential.user_id, self.password), environ=self.env(self.mode))

    def create(self, *items, mode="", build="full", password="example-only"):
        self.mode, self.build, self.password = mode, build, password
        self.start()
        return self.run_twice(*items)

    def test_every_value_of_a_row_reaches_autocount_and_reads_back(self):
        result = self.create(row(1), row(2, ItemBrand="", UDF_StockGender=""), row(3, StockControl="F", Description='A "quoted" $name `tick` 100% caf\u00e9'))
        self.assertEqual(result["counts"], {"CREATED": 2, "WAITING": 1}, result)
        self.assertEqual(self.book.codes(), [code(1), code(3)])
        self.over["may_be_empty"] = ["ItemBrand", "UDF_StockGender"]
        self.later()
        self.run_twice(row(2, ItemBrand="", UDF_StockGender=""))
        self.assertEqual(self.status(2), ("CREATED", []))

    def test_an_item_autocount_already_has_is_refused_there_too(self):
        # The engine never gets this far; the second save of a code is AutoCount's own refusal.
        self.create(row(1))
        kept = (self.store / (code(1) + ".item")).read_bytes()
        code_, out = StandInCase.call_bridge(self, "create", request(row(1, Price="1")))
        self.assertEqual((code_, out["saved"], out["refusal"]["hints"]), (0, False, "duplicate,item_code"))
        self.assertEqual((self.store / (code(1) + ".item")).read_bytes(), kept)

    def test_nothing_is_saved_when_a_value_is_not_taken(self):
        for n, (mode, build, reasons) in enumerate((("", "bare", ["not_taken:LeadTime", *("not_taken:UDF_" + n for n in ("StockColour", "StockSize", "StockGender", "UOM_AutoSync"))]),
                                     ("udf_refused", "full", ["not_taken:UDF_StockSize"])), start=1):
            with self.subTest(mode=mode, build=build):
                self.create(row(n), mode=mode, build=build)
                self.assertEqual(self.status(n), ("HELD", reasons))
                self.assertEqual((self.book.codes(), list((self.tmp / "state" / "claims").iterdir())), ([], []))
                self.later()

    def test_both_settings_are_saved_as_the_bulk_import_sets_them(self):
        for build in ("full", "nullable"):
            with self.subTest(build):
                self.setUp()
                self.create(row(1), build=build)
                self.assertEqual(self.status(1), ("CREATED", []))
                saved = (self.store / (code(1) + ".item")).read_text(encoding="utf-8")
                self.assertIn("Item\tIsCalcBonusPoint\tF\n", saved)
                self.assertNotIn("AutoUOMConversion", saved)
        self.setUp()
        self.create(row(1), build="no-table")
        self.assertEqual((self.status(1), self.book.codes()), (("HELD", ["not_taken:AutoUOMConversion"]), []))

    def test_a_new_style_number_is_added_once_and_before_its_items(self):
        self.over["new_item_class"] = "send"
        self.create(row(1, ItemClass=NEW), row(2, ItemClass=NEW))
        self.assertEqual((self.status(1), self.status(2)), (("CREATED", []), ("CREATED", [])))
        self.assertEqual(sorted(p.name for p in self.store.iterdir()), sorted([code(1) + ".item", code(2) + ".item", NEW + ".class"]))
        self.assertEqual([e["item_code"] for e in self.events("new_class")], [code(1)])

    def test_a_new_style_number_that_autocount_does_not_take(self):
        right, refused = ("WAITING", ["new_class_right:STK_ITEMCLASS_NEW"]), ("HELD", ["new_class_refused:" + NEW])
        for mode, build, status in (("class_no_right", "full", right), ("class_refused", "full", refused), ("class_null", "full", refused),
                                    ("", "no-class", ("WAITING", ["save_failed"])), ("udf_refused", "full", ("HELD", ["not_taken:UDF_StockSize"]))):
            with self.subTest(mode=mode, build=build):
                self.setUp()
                self.over["new_item_class"] = "send"
                self.create(row(1, ItemClass=NEW), mode=mode, build=build)
                self.assertEqual((self.status(1), list(self.store.iterdir())), (status, []))

    def test_a_stop_or_a_failure_after_the_style_and_a_refused_item_leave_one_style(self):
        for mode, status in (("stops_after_class", ("WAITING", ["save_not_confirmed"])), ("class_times_out", ("WAITING", ["save_failed"])), ("refused_after_class", ("HELD", ["refused_by_autocount"]))):
            with self.subTest(mode):
                self.setUp()
                self.over["new_item_class"] = "send"
                self.create(row(1, ItemClass=NEW), mode=mode)
                self.assertEqual((self.status(1), [p.name for p in self.store.iterdir()]), (status, [NEW + ".class"]))
                self.assertIn("Its item is not in AutoCount yet.", self.events("new_class")[0]["message"])
                self.now = datetime.now(SGT).replace(microsecond=0) + timedelta(minutes=20)  # past the wait after a stop
                self.mode = ""
                for _ in range(2):
                    self.put(row(1, ItemClass=NEW, Description="Corrected"))
                    self.main("run")
                    self.now += timedelta(minutes=16)
                self.assertEqual((self.status(1), len(self.events("new_class"))), (("CREATED", []), 1))

    def test_a_refused_login_and_a_changed_autocount_file_save_nothing(self):
        result = self.create(row(1), password="example-wrong")
        self.assertEqual([p["code"] for p in result["problems"]], [ap.LOGIN_REFUSED])
        self.password = "example-only"
        self.changed_pins = {**self.pins(), ITEM_FILE: "0" * 64}
        self.later()
        self.put(row(1))
        self.assertEqual(self.main("run")[1]["problems"], ["autocount_build_not_qualified"])
        self.assertEqual(self.book.codes(), [])


class StoreBook(Book):
    """The stand-in AutoCount does not write who made an item; its only user is the tool's."""

    def _load(self) -> None:
        super()._load()
        if self.store is not None:
            self.conn.execute("UPDATE Item SET CreatedUserID = ?", (USER,))
            self.conn.execute("DELETE FROM ItemClass WHERE ItemClass NOT IN ('', 'CLASS-EX')")
            self.conn.executemany("INSERT INTO ItemClass VALUES (?)", [(p.stem,) for p in self.store.glob("*.class")])


@unittest.skipUnless(powershell(), "Windows PowerShell 5.1 is not installed")
class Gates(StandInCase):
    script = BRIDGE

    def payload(self, book=ap.TEST_BOOK, **fields) -> dict:
        return request({**row(1), **fields}, book)

    def test_every_gate_refuses_before_any_claim_or_item(self):
        good = self.payload()
        no_cost = {**good, "fields": {k: v for k, v in good["fields"].items() if k != "Cost"}}
        new_style = request(row(1, ItemClass=NEW), new_class=NEW)
        live = {"book": ap.LIVE_BOOK, "database": ap.LIVE_BOOK}
        cases = {
            "no switch": (good, {"switch": False}, "autocount_adapter_disabled"),
            "no book": (good, {"book": None}, "target_book_not_allowed"),
            "another book": (self.payload("AED_OTHER"), {"book": "AED_OTHER", "database": "AED_OTHER", "more": ("-LiveOk",)}, "target_book_not_allowed"),
            "the live book without -LiveOk": (self.payload(ap.LIVE_BOOK), live, "target_book_not_allowed"),
            "the live book only in the payload": (self.payload(ap.LIVE_BOOK), {"more": ("-LiveOk",)}, "target_book_not_allowed"),
            "the live book only in the environment": (good, {"database": ap.LIVE_BOOK}, "book_environment_mismatch"),
            "the session lands in another book": (good, {"env": {"XB_ITEM_FAKE_MODE": "other_book"}}, "book_identity_mismatch"),
            "sa": (good, {"user": "sa"}, "ac2_user_refused"),
            "administrator": (good, {"user": "ADMIN"}, "ac2_user_refused"),
            **{"another hash for " + n: (good, {"pins": {**self.pins(), n: "0" * 64}}, "autocount_build_not_qualified") for n in ip.ASSEMBLIES},
            "the item class in a file without a hash": (good, {"root": "moved"}, "sdk_surface_item_unpinned"),
            "a changed payload": (good, {"tamper": True}, "payload_digest_mismatch"),
            "another fence": (good, {"fence": "fence-" + "b" * 32}, "fence_binding_mismatch"),
            "a passed deadline": (good, {"minutes": -5}, "writer_deadline_expired"),
            "a missing field": (no_cost, {}, "item_request_invalid"),
            "a field the sheet does not have": (self.payload(BarCode="1"), {}, "item_request_invalid"),
            "a value that is no text": (self.payload(Price=1), {}, "item_request_invalid"),
            "no code": (self.payload(ItemCode=""), {}, "item_request_invalid"),
            "no settings": ({k: v for k, v in good.items() if k != "settings"}, {}, "item_request_invalid"),
            "a setting of another form": ({**good, "settings": {**good["settings"], "IsCalcBonusPoint": "Yes"}}, {}, "item_request_invalid"),
            "a setting too many": ({**good, "settings": {**good["settings"], "IsActive": "F"}}, {}, "item_request_invalid"),
            "a new style number that is not the item's": ({**good, "new_class": NEW}, {}, "item_request_invalid"),
            "a new style number that is no text": ({**good, "new_class": None}, {}, "item_request_invalid"),
            "a new style number for an item with another code": (new_style, {"env": {"XB_ITEM_FAKE_MODE": "own_code"}}, "item_not_ours"),
            "the style class in a file without a hash": (new_style, {"root": "class-moved"}, "sdk_surface_item_unpinned"),
            "autocount puts another style number": (new_style, {"env": {"XB_ITEM_FAKE_MODE": "class_own_code"}}, "item_class_not_ours"),
            "a code with a line break": (self.payload(ItemCode="A1\n"), {}, "item_request_invalid"),
            "a code that is too long": (self.payload(ItemCode="1" * 31), {}, "item_request_invalid"),
            "autocount puts another code": (good, {"env": {"XB_ITEM_FAKE_MODE": "own_code"}}, "item_not_ours"),
        }
        # Separate processes that must all leave the claims and the store untouched, so they can run side by side.
        with ThreadPoolExecutor(4) as pool:
            answers = {name: pool.submit(self.call_bridge, "create", payload, **kw) for name, (payload, kw, _error) in cases.items()}
        for name, (_payload, _kw, error) in cases.items():
            with self.subTest(name=name):
                exit_code, out = answers[name].result()
                self.assertEqual((exit_code, out.get("error")), (1, error))
        self.assertEqual((list(self.claims.iterdir()), list(self.store.iterdir())), ([], []))

    def test_the_live_book_opens_with_the_switch(self):
        exit_code, out = self.call_bridge("create", self.payload(ap.LIVE_BOOK), book=ap.LIVE_BOOK, database=ap.LIVE_BOOK, more=("-LiveOk",))
        self.assertEqual((exit_code, out["saved"]), (0, True))

    def test_a_used_fence_never_writes_twice(self):
        first = self.call_bridge("create", self.payload())
        second = self.call_bridge("create", self.payload(ItemCode=code(2)))
        self.assertEqual((first[1]["saved"], second[0], second[1]["error"]), (True, 3, "fence_already_claimed"))
        self.assertEqual([p.name for p in self.store.iterdir()], [code(1) + ".item"])

    def test_a_permit_of_another_form_or_without_its_folder_is_refused(self):
        for name, value, error in (("fence", "../fence", "fence_id_invalid"), ("claims", self.claims / "gone", "claim_directory_invalid")):
            with self.subTest(name=name), patch.object(self, name, value):
                exit_code, out = self.call_bridge("create", self.payload())
                self.assertEqual((exit_code, out["error"], list(self.store.iterdir())), (1, error, []))

    def test_no_value_and_no_autocount_message_leaves_the_bridge(self):
        _exit, out = self.call_bridge("create", self.payload(), env={"XB_ITEM_FAKE_MODE": "udf_refused"})
        self.assertEqual(out["not_taken"], ["UDF_StockSize"])
        for private in ("vendor text", "129.9", code(1), "Example Jacket"):
            self.assertNotIn(private, str(out))


class Source(unittest.TestCase):
    def test_the_bridge_only_creates_and_names_what_the_engine_names(self):
        source = BRIDGE.read_text(encoding="utf-8")
        self.assertIn('[ValidateSet("create")]', source)
        self.assertNotRegex(source, r"\.LoadItem|\.Delete|GetItemClass|DeleteItemClass|ExecuteNonQuery|SqlCommand")
        for name in poster.ITEM_SETTINGS:
            self.assertIn(f'"{name}"', source)
        self.assertIn(f'"{ap.TEST_BOOK}"', source)
        self.assertIn(f'"{ap.LIVE_BOOK}"', source)
        self.assertEqual([n for n in ip.FIELDS if n != "BarCode"], list(rows.HEADINGS))


if __name__ == "__main__":
    unittest.main()
