"""AutoCount item probe bridge (#546 A1) under Windows PowerShell 5.1.

The AutoCount folder is replaced by compiled stand-in DLLs, so the real bridge runs its real path: pins, login
through the member adapter, book check, reflection over the item types, the claim file and SaveData. The
stand-in keeps items as small files, which the SQLite book reads back through the probe's own SQL texts, so the
engine, the bridge and the read-back run together. Fake data only; no AutoCount, no server.
"""

from __future__ import annotations

import io
import json
import shutil
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _item_probe_support as support  # noqa: E402
from _item_probe_support import ITEM_FILE, ROOT, USER, Book, StandInCase, ip, powershell  # noqa: E402

BRIDGE = ROOT / "autocount-item-probe" / "ac2_item_probe_bridge.ps1"
CODE = "XBPROBE-20270110100005"
REAL_CODE = "ITEMA01-EX"


@unittest.skipUnless(powershell(), "Windows PowerShell 5.1 is not installed")
class ItemBridgeTests(StandInCase):
    script = BRIDGE

    # the whole probe ------------------------------------------------------

    def probe(self, *args: str, mode="", root="full", password="example-only", pins=None) -> tuple[int, dict, Book]:
        book = Book(store=self.store)
        self.addCleanup(book.conn.close)
        raw = support.settings(self.tmp, ac2={"assembly_root": str(self.root(root)), "assembly_pins": pins or self.pins(root), "bridge_timeout_seconds": 120})
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = ip.main([*args, "--settings", str(path)], cred_read=lambda _target: (USER, password),
                           reader_factory=lambda s: ip.ItemReader(s, connect=lambda _conn: book),
                           bridge_factory=lambda s, c: ip.ItemBridge(s, c, environ=self.env(mode)))
        self.assertNotIn("vendor text", out.getvalue())
        self.assertNotIn(password, out.getvalue())
        return code, json.loads(out.getvalue().strip().splitlines()[-1]), book

    def test_a_full_run_proves_every_field_through_the_real_bridge(self):
        code, out, book = self.probe("run", "--write")
        self.assertEqual((code, out["ok"], out["item_left"], book.codes()), (0, True, "none", []), out)
        facts = out["facts"]
        self.assertEqual({n: f["outcome"] for n, f in facts["fields"].items()}, {**{n: "proved" for n in ip.FIELDS}, "Rate": "default"})
        self.assertEqual(facts["defaults"]["BaseUOM"], "as_sent")
        routes = {n: f["set"] for n, f in facts["fields"].items()}
        self.assertEqual({n: routes[n] for n in ("UDF_StockColour", "UDF_UOM_AutoSync", "UOM", "Price", "Cost", "BarCode")},
                         {"UDF_StockColour": "udf:StockColour", "UDF_UOM_AutoSync": "udf:AutoSync", "UOM": "property:Uom",
                          "Price": "property:StandardSellingPrice", "Cost": "property:StandardCost", "BarCode": "property:BarCode"})
        self.assertEqual(facts["duplicate"], {"outcome": "refused", "refusal": {"code": "ac2_refused_other", "exception_type": "AutoCount.AppException",
                                                                               "call": "ItemDataAccess.SaveData", "hints": "duplicate,item_code"}})
        required = facts["required_fields"]
        self.assertEqual((required["outcome"], required["accepted_with"]), ("accepted", ["ItemCode", "Description", "ItemGroup"]))
        self.assertEqual(required["tries"][0]["refusal"]["hints"], "required,item_group")

    def test_a_book_that_reuses_the_last_values_is_told_apart_from_one_that_saves_what_was_sent(self):
        for mode, outcome in (("reuses_last", "proved"), ("ignores_sent", "reads_back_different")):
            with self.subTest(mode=mode):
                (self.store / "last.txt").unlink(missing_ok=True)
                code, out, book = self.probe("run", "--write", mode=mode)
                facts = out["facts"]
                self.assertEqual({n: facts["fields"][n]["outcome"] for n in ip.FILLED_IN}, {n: outcome for n in ip.FILLED_IN}, out)
                self.assertEqual((code, facts["not_proved"]), (0, []) if outcome == "proved" else (2, list(ip.FILLED_IN)))
                self.assertEqual((facts["required_fields"]["accepted_with"], book.codes()), (["ItemCode"], []))

    def test_an_item_class_from_a_file_without_a_checked_hash_is_never_used(self):
        code, out, book = self.probe("run", "--write", root="moved")  # all four hashes are right
        self.assertEqual((code, out["facts"]["required_fields"].get("error"), out["item_left"]), (2, "sdk_surface_item_unpinned", "none"), out)
        self.assertEqual((book.codes(), list(self.store.iterdir()), list((self.tmp / "state" / "claims").iterdir())), ([], [], []))
        code, out, _book = self.probe("members", root="moved")
        self.assertEqual((code, out["supported"]), (2, False))
        # a checked file that only points to the class in the unchecked one: found without a login, and still refused
        code, out, _book = self.probe("members", root="pointed")
        self.assertEqual((code, out.get("error")), (2, "sdk_surface_item_unpinned"), out)

    def test_when_delete_is_refused_the_item_ends_inactive(self):
        code, out, book = self.probe("run", "--write", mode="no_delete")
        self.assertEqual((code, out["ok"], out["item_left"], len(book.codes())), (2, False, "inactive", 1), out)
        self.assertEqual(out["facts"]["cleanup_after_required"]["delete"]["refusal"], {"code": "ac2_refused_other", "exception_type": "AutoCount.AppException",
                                                                                       "call": "ItemDataAccess.Delete", "hints": "in_use"})

    def test_a_build_without_the_members_says_so_field_by_field(self):
        code, out, book = self.probe("run", "--write", root="bare")
        self.assertEqual((code, out["ok"]), (2, False), out)
        fields = out["facts"]["fields"]
        self.assertEqual({n: fields[n] for n in ("BarCode", "UDF_StockColour", "UDF_UOM_AutoSync")},
                         {n: {"outcome": "not_set", "set": "no_member"} for n in ("BarCode", "UDF_StockColour", "UDF_UOM_AutoSync")})
        self.assertEqual(fields["LeadTime"], {"outcome": "not_set", "set": "read_only"})
        self.assertEqual((out["facts"]["duplicate"]["outcome"], out["item_left"], book.codes()), ("refused", "none", []))

    def test_a_build_without_the_delete_call_leaves_one_inactive_item(self):
        code, out, book = self.probe("run", "--write", root="no-delete")
        self.assertEqual((code, out["facts"]["cleanup_after_required"]["delete"]["refusal"], out["item_left"]), (2, {"code": "sdk_no_delete_call"}, "inactive"), out)
        self.assertEqual((out["facts"]["create"], len(book.codes())), ({"saved": False, "reason": "item_not_deleted"}, 1))

    def test_a_field_autocount_refuses_does_not_hide_the_others(self):
        code, out, _book = self.probe("run", "--write", mode="udf_refused")
        self.assertEqual((code, out["facts"]["not_proved"]), (2, ["UDF_StockSize"]), out)
        self.assertEqual(out["facts"]["fields"]["UDF_StockSize"], {"outcome": "not_set", "set": "refused", "refusal": {
            "code": "ac2_call_failed", "exception_type": "System.ArgumentException", "call": "Item.UDF_StockSize", "hints": "too_long"}})

    def test_a_book_that_guards_only_barcodes_is_not_called_refused(self):
        code, out, book = self.probe("run", "--write", mode="barcode_only")
        self.assertEqual((code, out["facts"]["duplicate"], book.codes()), (2, {"outcome": "saved_over_the_first"}, []), out)

    def test_a_missing_value_the_database_refuses_still_names_the_needed_fields(self):
        code, out, _book = self.probe("run", "--write", mode="null_refused")
        required = out["facts"]["required_fields"]
        self.assertEqual((code, required["outcome"], required["accepted_with"]), (0, "accepted", ["ItemCode", "Description", "ItemGroup"]), out)
        self.assertEqual(required["tries"][0]["refusal"], {"code": "ac2_call_failed", "exception_type": "System.Data.NoNullAllowedException",
                                                           "call": "ItemDataAccess.SaveData", "hints": "required,item_group"})

    def test_an_item_that_does_not_hold_the_fake_code_is_never_saved(self):
        code, out, _book = self.probe("run", "--write", mode="own_code")
        self.assertEqual((code, out["facts"]["required_fields"]["error"], out["item_left"], list(self.store.iterdir())), (2, "item_not_ours", "none", []), out)
        code, out, _book = self.probe("run", "--write", mode="code_refused")
        self.assertEqual((code, out["facts"]["required_fields"]["tries"][0]["refusal"]["call"], list(self.store.iterdir())), (2, "Item.ItemCode", []), out)
        code, out = self.direct("create", self.create_payload(), env={"XB_ITEM_FAKE_MODE": "own_code"})
        self.assertEqual((code, out["error"]), (1, "item_not_ours"))
        self.fence = "fence-" + "c" * 32
        code, out = self.direct("create", self.create_payload(), env={"XB_ITEM_FAKE_MODE": "code_refused"})
        self.assertEqual((code, out["saved"], out["refusal"]["call"], list(self.store.iterdir())), (0, False, "Item.ItemCode", []))

    def test_a_refused_login_or_a_wrong_dll_writes_nothing(self):
        code, out, book = self.probe("run", "--write", password="example-wrong")
        self.assertEqual((code, out["facts"]["required_fields"]["error"], out["item_left"], book.codes()), (2, "ac2_login_refused", "none", []))
        code, out, book = self.probe("run", "--write", pins={**self.pins(), ITEM_FILE: "0" * 64})
        required = out["facts"]["required_fields"]
        self.assertEqual((code, required["error"], required["step"]), (2, "autocount_build_not_qualified", "Bridge.Pins"))
        self.assertEqual((book.codes(), list((self.tmp / "state" / "claims").iterdir())), ([], []))

    def test_members_lists_the_hashes_calls_and_field_members_without_a_login(self):
        code, out, _book = self.probe("members")
        self.assertEqual((code, out["supported"], out["assembly_sha256"]), (0, True, self.pins()), out)
        self.assertEqual(out["fields"]["UDF_UOM_AutoSync"], "udf:AutoSync")
        self.assertEqual(out["calls"]["Delete"], "ItemDataAccess.Delete(System.String itemCode)")
        self.assertIn("BarCode : System.String", out["members"][2]["properties"])
        _code, out, _book = self.probe("members", root="bare")
        self.assertEqual(out["fields"]["BarCode"], "no_member")
        _code, out, _book = self.probe("members", root="no-delete")
        self.assertIsNone(out["calls"]["Delete"])

    def test_the_item_class_is_found_in_the_one_file_that_holds_it(self):
        holds = [p.name for p in sorted(self.root().glob("*.dll")) if b"ItemDataAccess" in p.read_bytes()]
        self.assertEqual(holds, [ITEM_FILE])
        code, out, _book = self.probe("members")
        self.assertEqual((code, out["supported"], sorted(out["assembly_sha256"])), (0, True, sorted(ip.ASSEMBLIES)), out)
        self.assertIn(ITEM_FILE, out["assembly_sha256"])

    def test_without_the_file_that_holds_the_item_class_nothing_runs(self):
        folder = self.tmp / "no-item-file"
        shutil.copytree(self.root(), folder)
        (folder / ITEM_FILE).unlink()
        code, out, _book = self.probe("members", root=folder, pins=self.pins())
        self.assertEqual((code, out["error"]), (2, "autocount_assembly_missing"), out)
        code, out, book = self.probe("run", "--write", root=folder, pins=self.pins())
        required = out["facts"]["required_fields"]
        self.assertEqual((code, required["error"], required["step"]), (2, "autocount_build_not_qualified", "Bridge.Pins"), out)
        self.assertEqual((book.codes(), list((self.tmp / "state" / "claims").iterdir())), ([], []))

    # the bridge's own gates -----------------------------------------------

    def direct(self, operation: str, payload: dict | None = None, **kw) -> tuple[int, dict]:
        return self.call_bridge(operation, payload if payload is not None else {"book": ip.BOOK, "item_code": CODE}, **kw)

    def create_payload(self, **over) -> dict:
        return {"book": ip.BOOK, "item_code": CODE, "fields": ip.ItemProbe.fake_fields(CODE, support.FIRST), **over}

    def test_every_gate_refuses_before_any_claim_or_item(self):
        self.keep(REAL_CODE)
        fields = ip.ItemProbe.fake_fields(CODE, support.FIRST)
        cases = {
            "no switch": (("delete",), {"switch": False}, "autocount_adapter_disabled"),
            "no book": (("delete",), {"book": None}, "target_book_not_allowed"),
            "live book": (("create", self.create_payload()), {"book": "AED_XBOUNDARIES"}, "target_book_not_allowed"),
            "live book in the payload": (("create", self.create_payload(book="AED_XBOUNDARIES")), {}, "target_book_not_allowed"),
            "live book in the environment": (("delete",), {"database": "AED_XBOUNDARIES"}, "book_environment_mismatch"),
            "session lands in another book": (("delete",), {"env": {"XB_ITEM_FAKE_MODE": "other_book"}}, "book_identity_mismatch"),
            "sa": (("delete",), {"user": "sa"}, "ac2_user_refused"),
            "administrator": (("delete",), {"user": "ADMIN"}, "ac2_user_refused"),
            "no pins": (("delete",), {"pins": {}}, "autocount_build_not_qualified"),
            **{"no hash for " + n: (("delete",), {"pins": {k: v for k, v in self.pins().items() if k != n}}, "autocount_build_not_qualified") for n in ip.ASSEMBLIES},
            **{"another hash for " + n: (("delete",), {"pins": {**self.pins(), n: "0" * 64}}, "autocount_build_not_qualified") for n in ip.ASSEMBLIES},
            **{"the item class in a file without a hash, " + o: ((o, *([self.create_payload()] if o in ("create", "duplicate") else [])), {"root": "moved"},
                                                                 "sdk_surface_item_unpinned") for o in ("create", "duplicate", "delete", "inactivate")},
            "digest": (("delete",), {"tamper": True}, "payload_digest_mismatch"),
            "fence": (("delete",), {"fence": "fence-" + "b" * 32}, "fence_binding_mismatch"),
            "deadline": (("delete",), {"minutes": -5}, "writer_deadline_expired"),
            "a real item code, delete": (("delete", {"book": ip.BOOK, "item_code": REAL_CODE}), {}, "item_code_not_ours"),
            "a real item code, inactivate": (("inactivate", {"book": ip.BOOK, "item_code": REAL_CODE}), {}, "item_code_not_ours"),
            "a code with a line break": (("delete", {"book": ip.BOOK, "item_code": CODE + "\n"}), {}, "item_code_not_ours"),
            "another code in the fields": (("create", self.create_payload(fields={**fields, "ItemCode": REAL_CODE})), {}, "item_request_invalid"),
            "not the fake name": (("create", self.create_payload(fields={**fields, "Description": "Example Jacket"})), {}, "item_request_invalid"),
            "a missing field": (("create", self.create_payload(fields={k: v for k, v in fields.items() if k != "BarCode"})), {}, "item_request_invalid"),
            "a try without the code": (("required", self.create_payload(tries=[["Description"]])), {}, "item_request_invalid"),
        }
        # Separate processes that must all leave the claims and the store untouched, so they can run side by side.
        with ThreadPoolExecutor(4) as pool:
            answers = {name: pool.submit(self.direct, *args, **kw) for name, (args, kw, _error) in cases.items()}
        for name, (_args, _kw, error) in cases.items():
            with self.subTest(name=name):
                code, out = answers[name].result()
                self.assertEqual((code, out.get("error")), (1, error))
        self.assertEqual((list(self.claims.iterdir()), [p.name for p in self.store.iterdir()]), ([], [REAL_CODE + ".item"]))

    def test_a_used_fence_never_writes_twice(self):
        (self.claims / (self.fence + ".claim")).write_text("", encoding="ascii")
        code, out = self.direct("create", self.create_payload())
        self.assertEqual((code, out["error"], list(self.store.iterdir())), (3, "fence_already_claimed", []))
        before = self.keep(CODE)
        for operation in ("delete", "inactivate"):
            with self.subTest(operation=operation):
                code, out = self.direct(operation)
                self.assertEqual((code, out["error"], self.kept(CODE)), (3, "fence_already_claimed", before))

    def test_another_item_that_autocount_loads_is_never_made_inactive(self):
        before = [self.keep(CODE), self.keep(REAL_CODE)]
        code, out = self.direct("inactivate", env={"XB_ITEM_FAKE_MODE": "loads_other"})
        self.assertEqual((code, out["error"], list(self.claims.iterdir())), (1, "item_not_ours", []))
        self.assertEqual([self.kept(CODE), self.kept(REAL_CODE)], before)

    def test_the_needed_fields_step_stops_at_the_first_save(self):
        code, out = self.direct("required", self.create_payload(tries=[list(t) for t in ip.REQUIRED_TRIES]))
        self.assertEqual((code, [t["saved"] for t in out["tries"]]), (0, [False, False, True]))

    def keep(self, code: str) -> str:
        (self.store / (code + ".item")).write_text(f"Item\tItemCode\t{code}\nItem\tIsActive\tT\nItemUOM\tItemCode\t{code}\n", encoding="utf-8")
        return self.kept(code)

    def kept(self, code: str) -> str:
        path = self.store / (code + ".item")
        return path.read_text(encoding="utf-8") if path.exists() else "gone"
