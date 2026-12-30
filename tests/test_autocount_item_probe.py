"""AutoCount item probe (#546 A1): offline tests of the engine with a SQLite test book and a fake bridge.

Fake data only. Covers each refusal (book, sa, administrator, DLL pins, no write switch, STOP file), the field
mapping for sheet columns S to AJ, what each AutoCount answer becomes, and that at most one fake item exists
and none is left active. The real bridge runs in test_autocount_item_probe_bridge_ps.py.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _item_probe_support as support  # noqa: E402
from _item_probe_support import ROOT, USER, Book, ap, ip  # noqa: E402

SGT = timezone(timedelta(hours=8))
NOW = datetime(2027, 1, 10, 10, 0, 5, tzinfo=SGT)
CODE = "XBPROBE-20270110100005"
BRIDGE_SOURCE = "".join((ROOT / "autocount-item-probe" / name).read_text(encoding="utf-8") for name in ("ac2_item_common.ps1", "ac2_item_probe_bridge.ps1"))
DUPLICATE = {"code": "ac2_refused_duplicate", "exception_type": "AutoCount.Data.DuplicateRecordException", "call": "ItemDataAccess.SaveData", "hints": "duplicate"}
IN_USE = {"code": "ac2_refused_other", "exception_type": "AutoCount.AppException", "call": "ItemDataAccess.Delete", "hints": "none"}
MISSING = {"code": "ac2_refused_other", "exception_type": "AutoCount.AppException", "call": "ItemDataAccess.SaveData", "hints": "required,item_group"}
# The product sheet's header row, columns S to AJ (G0 plan, 1.2).
SHEET = {"S": "ItemCode", "T": "Description", "U": "Desc2", "V": "ItemGroup", "W": "ItemType", "X": "ItemBrand", "Y": "ItemCategory", "Z": "ItemClass",
         "AA": "LeadTime", "AB": "StockControl", "AC": "UOM", "AD": "Rate", "AE": "Price", "AF": "Cost", "AG": "UDF_StockColour", "AH": "UDF_StockSize",
         "AI": "UDF_StockGender", "AJ": "UDF_UOM_AutoSync"}


class FakeBridge:
    """AutoCount behind the bridge, over the SQLite book. `on` changes one answer at a time. `last` is a book that
    fills in the group, type and unit of the item saved before; `ignores` names fields whose setter does nothing."""

    def __init__(self, book: Book, **on):
        self.book, self.on, self.calls, self.most_items = book, on, [], 0
        self.before = on.pop("before", None)
        self.last = on.pop("last", None)

    def _save(self, fields: dict, only=None) -> None:
        lose = (*self.on.get("lose", ()), *self.on.get("ignores", ()))
        item, unit = {**support.DEFAULTS}, {"UOM": "UNIT", "Rate": 1, **self.on.get("unit_defaults", {})}
        if self.last:
            item.update(ItemGroup=self.last["ItemGroup"], ItemType=self.last["ItemType"])
            unit["UOM"] = self.last["UOM"]
        for name, spec in ip.FIELDS.items():
            if name in lose or (only is not None and name not in only):
                continue
            # SQL returns AutoCount's decimal(25,8) columns with all their places
            value = f"{Decimal(fields[name]):.8f}" if name in ip.NUMBER_FIELDS else fields[name]
            (item if spec.table == "Item" else unit)[spec.column] = value
        unit["ItemCode"] = item["ItemCode"]
        item["BaseUOM"] = unit["UOM"]
        if self.last:
            self.last = {"ItemGroup": item["ItemGroup"], "ItemType": item["ItemType"], "UOM": unit["UOM"]}
        self.book.drop_item(item["ItemCode"])
        self.book.put(item, unit)
        self.most_items = max(self.most_items, len(self.book.codes()))

    def run(self, operation: str, payload: dict) -> dict:
        if self.before:
            self.before(operation)
        self.calls.append((operation, payload))
        answer = self.on.get(operation)
        if callable(answer):
            return answer(self, payload)
        code, fields = payload["item_code"], payload.get("fields")
        routes = {name: {"set": "property:" + name} for name in fields or ()}
        if operation in ("create", "duplicate"):
            if code in self.book.codes():
                return {"saved": False, "fields": routes, "refusal": answer or DUPLICATE}
            if answer:
                return {"saved": False, "fields": routes, "refusal": answer}
            for name in self.on.get("lose", ()):
                routes[name] = {"set": "no_member"}
            self._save(fields)
            return {"saved": True, "fields": routes, "refusal": None}
        if operation == "required":
            tries = []
            for names in payload["tries"]:
                done = "ItemGroup" in names or bool(self.last)
                tries.append({"fields": names, "saved": done, "refusal": None if done else MISSING})
                if done:
                    self._save(fields, only=names)
                    break
            return {"tries": tries}
        if operation == "delete":
            if answer:
                return {"done": False, "refusal": answer}
            self.book.drop_item(code)
            return {"done": True, "refusal": None}
        if operation == "inactivate":
            if answer:
                return {"done": False, "refusal": answer}
            self.book.conn.execute("UPDATE Item SET IsActive = 'F' WHERE ItemCode = ?", (code,))
            return {"done": True, "refusal": None}
        raise AssertionError(operation)


class ProbeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-item-probe-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def main(self, *args: str, book: Book | None = None, bridge=None, user=USER, raw: dict | None = None) -> tuple[int, dict]:
        book = book or Book()
        self.addCleanup(book.conn.close)
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(raw or support.settings(self.tmp)), encoding="utf-8")
        self.sessions = 0

        def make_bridge(_settings, credential):
            self.sessions += 1
            self.assertEqual(credential.user_id, user)
            return bridge or FakeBridge(book)

        out = io.StringIO()
        with redirect_stdout(out):
            code = ip.main([*args, "--settings", str(path)], clock=lambda: NOW, cred_read=lambda _target: (user, "example-only"),
                           reader_factory=lambda s: ip.ItemReader(s, connect=lambda _conn: book), bridge_factory=make_bridge)
        self.text = out.getvalue()
        return code, json.loads(self.text.strip().splitlines()[-1])

    def results(self) -> list[dict]:
        folder = self.tmp / "state" / "results"
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))] if folder.is_dir() else []


class FieldMappingTests(ProbeCase):
    def test_every_sheet_column_s_to_aj_and_the_barcode_has_one_field(self):
        self.assertEqual({spec.sheet: name for name, spec in ip.FIELDS.items() if spec.sheet}, SHEET)
        self.assertEqual([name for name, spec in ip.FIELDS.items() if not spec.sheet], ["BarCode"])
        where = {name: (spec.table, spec.column) for name, spec in ip.FIELDS.items()}
        for name in ("ItemCode", "Description", "Desc2", "ItemGroup", "ItemType", "ItemBrand", "ItemCategory", "ItemClass", "LeadTime", "StockControl",
                     "UDF_StockColour", "UDF_StockSize", "UDF_StockGender"):
            self.assertEqual(where[name], ("Item", name))
        for name in ("UOM", "Rate", "Price", "Cost", "BarCode"):
            self.assertEqual(where[name], ("ItemUOM", name))
        # the sheet's "UDF_UOM_<name>" is the unit's own user field
        self.assertEqual(where["UDF_UOM_AutoSync"], ("ItemUOM", "UDF_AutoSync"))

    def test_the_bridge_maps_the_same_fields_in_the_same_order(self):
        block = BRIDGE_SOURCE.split("$script:XbItemFields = [ordered]@{", 1)[1].split("\n}", 1)[0]
        rows = re.findall(r'(?m)^    (\w+)\s*= @\{ Level = "(item|unit)"', block)
        self.assertEqual(rows, [(name, "item" if spec.table == "Item" else "unit") for name, spec in ip.FIELDS.items()])

    def test_the_bridge_and_the_engine_pin_the_same_autocount_files(self):
        self.assertIn("AutoCount.Accounting.dll", ip.ASSEMBLIES)  # holds ItemDataAccess in the installed build
        # Every file name in the bridge script, so a second list there fails too.
        self.assertEqual(tuple(re.findall(r'"(AutoCount[\w.]*\.dll)"', BRIDGE_SOURCE)), ip.ASSEMBLIES)

    def test_the_payload_is_fake_complete_and_uses_the_books_own_master_codes(self):
        bridge = FakeBridge(book := Book())
        self.assertEqual(self.main("run", "--write", book=book, bridge=bridge)[0], 0)
        operation, payload = bridge.calls[0]
        self.assertEqual((operation, payload["book"], payload["item_code"], payload["tries"][0]), ("required", "AED_TESTINGAPI", CODE, ["ItemCode"]))
        self.assertEqual({k: payload["fields"][k] for k in support.FIRST}, support.FIRST)
        operation, payload = bridge.calls[2]
        self.assertEqual((operation, payload["book"], payload["item_code"]), ("create", "AED_TESTINGAPI", CODE))
        fields = payload["fields"]
        self.assertEqual(list(fields), list(ip.FIELDS))
        self.assertTrue(all(isinstance(v, str) and v for v in fields.values()))
        # the first item was given GRP-EX and got no type and UNIT, so this one gets another group and unit
        self.assertEqual({k: fields[k] for k in support.FIRST}, {**support.FIRST, "ItemGroup": "GRP-EX2"})
        self.assertTrue(fields["Description"].startswith("XB PROBE FAKE ITEM"))
        self.assertEqual((fields["ItemCode"], fields["StockControl"], fields["Rate"], fields["UDF_UOM_AutoSync"]), (CODE, "F", "1", "T"))
        self.assertNotEqual(fields["BarCode"], CODE)  # its own value, so the read-back proves the barcode field itself
        self.assertNotEqual(fields["Price"], fields["Cost"])


class RefusalTests(ProbeCase):
    def assert_refused(self, code: str, *args, **kw):
        """Refused, with no AutoCount session and no item."""
        book = kw["book"] = kw.get("book") or Book()
        exit_code, out = self.main(*(args or ("run", "--write")), **kw)
        self.assertNotEqual(exit_code, 0)
        self.assertFalse(out["ok"])
        self.assertIn(code, [out.get("error"), *out.get("problems", [])])
        self.assertEqual((self.sessions, book.codes()), (0, []))
        return out

    def test_any_other_book_is_refused(self):
        for name in ("AED_XBOUNDARIES", "AED_STAGINGAPI", "aed_testingapi", "", None):
            with self.subTest(book=name):
                self.assert_refused("settings_book_not_allowed", raw=support.settings(self.tmp, book=name))
        self.assert_refused("settings_keys_invalid", raw=support.settings(self.tmp, live_ok=True))

    def test_a_connection_that_lands_in_another_book_is_refused(self):
        self.assert_refused("sql_book_identity_mismatch", book=Book(database="AED_XBOUNDARIES"))

    def test_the_sa_login_is_refused_for_autocount_and_for_sql(self):
        self.assert_refused("ac2_credential_sa_refused", user="SA")
        self.assert_refused("sql_identity_sa_refused", book=Book(login="sa"), raw=support.settings(self.tmp, sql={
            "identity": {"auth_mode": "windows_integrated", "allow_privileged_identity": True}}))

    def test_an_administrator_login_is_refused(self):
        self.assert_refused("ac2_user_refused", user="Admin")
        self.assert_refused("ac2_user_is_admins_member", book=Book(admins=[USER]))

    def test_missing_dll_pins_are_refused(self):
        for missing in (set(support.PINS), *({name} for name in support.PINS)):
            with self.subTest(missing=missing):
                pins = {name: value for name, value in support.PINS.items() if name not in missing}
                self.assert_refused("assembly_pins_required", raw=support.settings(self.tmp, ac2={"assembly_pins": pins}))
        self.assert_refused("settings_ac2_assembly_pins_invalid", raw=support.settings(self.tmp, ac2={"assembly_pins": {"AutoCount.Purchase.dll": "a" * 64}}))

    def test_without_the_write_switch_it_is_a_dry_run(self):
        book = Book()
        code, out = self.main("run", book=book)
        self.assertEqual((code, out["ok"], out["mode"], out["problems"], out["item_left"]), (0, True, "dry_run", [], "none"))
        self.assertEqual((self.sessions, book.codes()), (0, []))
        self.assertEqual(out["would_set"], list(ip.FIELDS))
        self.assertNotIn("GRP-EX", self.text)  # the book's own codes stay out of the output

    def test_a_dry_run_names_every_problem_at_once(self):
        book = Book(rights=(), masters={"ItemGroup": "GRP-EX", "ItemBrand": "BRAND-EX", "ItemCategory": "CAT-EX", "ItemClass": "CLASS-EX"})
        code, out = self.main("run", book=book, raw=support.settings(self.tmp, ac2={"assembly_pins": {}}))
        self.assertEqual((code, out["ok"]), (2, False))
        self.assertEqual(out["problems"], ["assembly_pins_required", "ac2_right_missing:STK_ITEM_NEW", "ac2_right_missing:STK_ITEM_EDIT", "master_code_missing:ItemType"])
        self.assert_refused("ac2_right_missing:STK_ITEM_EDIT", book=Book(rights=("STK_ITEM_NEW",)))

    def test_a_book_with_one_group_type_or_unit_is_refused_before_any_write(self):
        for name in support.OTHER:
            with self.subTest(only_one=name):
                others = {n: code for n, code in support.OTHER.items() if n != name}
                self.assert_refused("second_code_missing:" + name, book=Book(others=others))
                code, out = self.main("run", book=Book(others=others))
                self.assertEqual((code, out["ok"], out["problems"]), (2, False, ["second_code_missing:" + name]))
                # the same code in other letters is not a second one for AutoCount's database
                self.assert_refused("second_code_missing:" + name, book=Book(others={**others, name: support.FIRST[name].lower()}))
        book = Book()
        book.conn.execute("DELETE FROM ItemUOM")
        self.assertEqual(self.main("run", book=book)[1]["problems"], ["master_code_missing:UOM"])

    def test_a_book_without_the_expected_columns_is_refused(self):
        out = self.assert_refused("columns_missing", book=Book(drop=("ItemUOM.BarCode",)))
        self.assertEqual(out["missing_columns"], ["ItemUOM.BarCode"])

    def test_a_code_or_barcode_already_in_the_book_is_refused(self):
        rows = {"the item code": (CODE, None), "a unit row of that code": (None, CODE), "the first barcode": (None, "XBPBAR-20270110100005"),
                "the second save's barcode": (None, "XBPBAR-20270110100005-2")}
        for name, (item, unit) in rows.items():
            with self.subTest(name=name):
                book = Book()
                book.put({**support.DEFAULTS, "ItemCode": item, "IsActive": "F"} if item else None,
                         {"ItemCode": unit if unit == CODE else "ITEMA01-EX", "BarCode": unit} if unit else None)
                code, out = self.main("run", "--write", book=book)
                self.assertEqual((code, out["problems"], self.sessions), (2, ["item_code_in_use"], 0))

    def test_only_one_run_at_a_time(self):
        with ap.run_lock(self.tmp / "state"):
            code, out = self.main("run", "--write", book=(book := Book()))
        self.assertEqual((code, out, self.sessions, book.texts), (4, {"ok": False, "error": "probe_already_running"}, 0, []))

    def test_the_write_switch_and_the_posters_rights_list_are_refused_where_they_mean_nothing(self):
        code, out = self.main("members", "--write")
        self.assertEqual((code, out["error"], self.sessions), (1, "write_not_for_this_command", 0))
        code, out = self.main("run", raw=support.settings(self.tmp, ac2={"expected_rights": ["STK_ITEM_NEW"]}))
        self.assertEqual((code, out["error"]), (1, "settings_ac2_keys_invalid"))

    def test_cleanup_needs_the_rights_and_the_dll_hashes_before_it_writes(self):
        for name, rights, pins in (("right", ("STK_ITEM_NEW",), support.PINS), ("hashes", support.RIGHTS, {})):
            with self.subTest(name=name):
                book = Book(rights=rights)
                book.put({**support.DEFAULTS, "ItemCode": CODE}, None)
                code, out = self.main("cleanup", "--write", book=book, raw=support.settings(self.tmp, ac2={"assembly_pins": pins}))
                self.assertEqual((code, out["result"], self.sessions, book.codes()), (2, "refused", 0, [CODE]))

    def test_a_stop_file_ends_every_command_before_any_read(self):
        (self.tmp / "state").mkdir()
        (self.tmp / "state" / "STOP").write_text("", encoding="ascii")
        for args in (("run",), ("run", "--write"), ("cleanup", "--write")):
            with self.subTest(args=args):
                book = Book()
                code, out = self.main(*args, book=book)
                self.assertEqual((code, out["result"], self.sessions, book.texts), (3, "stopped", 0, []))

    def test_an_item_left_by_an_earlier_run_is_cleaned_first(self):
        book = Book()
        book.put({**support.DEFAULTS, "ItemCode": "XBPROBE-20270109090000"}, None)
        code, out = self.main("run", "--write", book=book)
        self.assertEqual((code, out["problems"], self.sessions), (2, ["probe_item_left_over"], 0))
        # an inactive one is a finished run's and does not block
        book = Book()
        book.put({**support.DEFAULTS, "ItemCode": "XBPROBE-20270109090000", "IsActive": "F"}, None)
        self.assertEqual(self.main("run", "--write", book=book)[0], 0)

    def test_every_sql_text_is_a_read(self):
        for name, sql in ip.ItemReader.texts.items():
            with self.subTest(name=name):
                ap.assert_read_only(sql)


class RunTests(ProbeCase):
    def test_a_clean_run_proves_every_fact_and_leaves_nothing(self):
        bridge = FakeBridge(book := Book())
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual((code, out["ok"], out["result"], out["item_left"], out["item_code"]), (0, True, "done", "none", CODE))
        facts = out["facts"]
        self.assertEqual(facts["create"], {"saved": True})
        self.assertEqual(facts["fields"]["UDF_UOM_AutoSync"], {"outcome": "proved", "set": "property:UDF_UOM_AutoSync"})
        self.assertEqual((set(facts["fields"]), facts["not_proved"]), (set(ip.FIELDS), []))
        self.assertEqual(facts["duplicate"], {"outcome": "refused", "refusal": DUPLICATE})
        required = facts["required_fields"]
        self.assertEqual((required["outcome"], required["saved"], required["accepted_with"]), ("accepted", True, ["ItemCode", "Description", "ItemGroup"]))
        # rate 1 is what every base unit has, so its setter is never called proved
        self.assertEqual([n for n, f in facts["fields"].items() if f["outcome"] != "proved"], ["Rate"])
        self.assertEqual([t["saved"] for t in facts["required_fields"]["tries"]], [False, False, True])
        self.assertEqual(facts["defaults"]["CostingMethod"], "1")
        # the needed-field tries and delete; then the full item with the same code, that code again, and delete
        self.assertEqual([c[0] for c in bridge.calls], ["required", "delete", "create", "duplicate", "delete"])
        self.assertEqual({c[1]["item_code"] for c in bridge.calls}, {CODE})
        self.assertEqual((bridge.most_items, book.codes()), (1, []))
        self.assertEqual(self.results(), [out])
        self.assertEqual((facts["defaults"]["BaseUOM"], facts["defaults"]["SalesUOM"]), ("as_sent", "UNIT"))
        for code in support.FIRST.values():
            self.assertNotIn(code, self.text)  # the book's own codes, and those that start with one

    def test_a_book_that_reuses_the_last_group_type_and_unit_is_told_apart_from_one_that_saves_what_was_sent(self):
        three = ["ItemGroup", "ItemType", "UOM"]
        for start in (support.FIRST, {**support.FIRST, **support.OTHER}, {"ItemGroup": "GRP-OLD", "ItemType": None, "UOM": "pair"}):
            for ignores in ((), three, ["ItemType"]):
                with self.subTest(last=start, ignores=ignores):
                    bridge = FakeBridge(book := Book(), last=dict(start), ignores=ignores)
                    code, out = self.main("run", "--write", book=book, bridge=bridge)
                    fields = out["facts"]["fields"]
                    self.assertEqual({n: fields[n]["outcome"] for n in three}, {n: "reads_back_different" if n in ignores else "proved" for n in three})
                    self.assertEqual((code, out["ok"], out["facts"]["not_proved"]), (2, False, ignores) if ignores else (0, True, []))
                    self.assertEqual(out["facts"]["required_fields"]["accepted_with"], ["ItemCode"])
                    self.assertEqual((bridge.most_items, book.codes()), (1, []))

    def test_a_code_with_a_blank_at_either_end_is_proved_when_the_book_kept_it(self):
        blanks = {"ItemGroup": "GRP-EX2 ", "ItemType": " TYPE-EX3", "UOM": "UNIT "}
        for name, sent in blanks.items():
            for ignores in ((), (name,)):
                with self.subTest(name=name, ignores=ignores):
                    others = {**support.OTHER, name: sent}
                    bridge = FakeBridge(book := Book(others=others), last=dict(support.FIRST), ignores=ignores)
                    code, out = self.main("run", "--write", book=book, bridge=bridge)
                    used = [payload["fields"][name] for operation, payload in bridge.calls if operation in ("required", "create")]
                    self.assertIn(sent, used)
                    wanted = (2, "reads_back_different") if ignores else (0, "proved")
                    self.assertEqual((code, out["facts"]["fields"][name]["outcome"]), wanted, out["facts"]["fields"][name])

    def test_a_blank_that_the_book_drops_is_ignored_at_the_end_only(self):
        class Dropping(FakeBridge):
            """AutoCount cuts the blanks off the codes it is sent."""

            def _save(self, fields, **kw):
                return super()._save({n: v.strip() if isinstance(v, str) else v for n, v in fields.items()}, **kw)

        for name, sent, outcome in (("ItemGroup", "GRP-EX2 ", "proved"), ("ItemGroup", " GRP-EX2", "reads_back_different"),
                                    ("UOM", "UNIT ", "proved"), ("UOM", " UNIT", "reads_back_different")):
            with self.subTest(name=name, sent=sent):
                bridge = Dropping(book := Book(others={**support.OTHER, name: sent}), last=dict(support.FIRST))
                code, out = self.main("run", "--write", book=book, bridge=bridge)
                self.assertEqual((code, out["facts"]["fields"][name]["outcome"]), (0 if outcome == "proved" else 2, outcome))
                if name == "UOM":  # the unit AutoCount kept is shown when it is not the one that was sent
                    self.assertEqual(out["facts"]["defaults"]["BaseUOM"], "as_sent" if outcome == "proved" else "UNIT")

    def test_after_a_refusal_that_was_not_clear_the_full_item_is_still_made(self):
        no_right = {**MISSING, "code": "ac2_refused_no_access_right", "hints": "access_right"}

        def unclear(bridge, payload):
            names = payload["tries"][1]
            bridge._save(payload["fields"], only=names)
            return {"tries": [{"fields": payload["tries"][0], "saved": False, "refusal": no_right}, {"fields": names, "saved": True, "refusal": None}]}

        bridge = FakeBridge(book := Book(), required=unclear)
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        facts = out["facts"]
        self.assertEqual((facts["required_fields"]["outcome"], facts["create"], facts["not_proved"]), ("refused_unclear", {"saved": True}, []))
        self.assertEqual((code, out["ok"], facts["duplicate"]["outcome"], out["item_left"], book.codes()), (2, False, "refused", "none", []))

    def test_without_a_clear_first_item_the_full_item_is_not_made(self):
        def silent(bridge, payload):
            bridge._save(payload["fields"], only=("ItemCode",))
            return {"error": "bridge_no_answer", "stage": "bridge_timeout"}

        def none(_bridge, payload):
            return {"tries": [{"fields": n, "saved": False, "refusal": MISSING} for n in payload["tries"]]}

        for on, reason, left in (({"required": silent}, "own_values_unknown", "none"), ({"required": none}, "own_values_unknown", "none"),
                                 ({"delete": IN_USE}, "item_not_deleted", "inactive")):
            with self.subTest(on=list(on), reason=reason):
                bridge = FakeBridge(book := Book(), **on)
                code, out = self.main("run", "--write", book=book, bridge=bridge)
                self.assertEqual((code, out["ok"], out["result"], out["facts"]["create"], out["item_left"]), (2, False, "done", {"saved": False, "reason": reason}, left))
                self.assertEqual((out["facts"]["not_proved"], out["facts"]["duplicate"]), (list(ip.FIELDS), {"outcome": "not_tried"}))
                self.assertNotIn("create", [c[0] for c in bridge.calls])

    def test_a_field_autocount_did_not_keep_is_named(self):
        bridge = FakeBridge(book := Book(), lose=("BarCode", "UDF_StockSize", "Rate", "StockControl"))
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        fields = out["facts"]["fields"]
        self.assertEqual(fields["BarCode"], {"outcome": "not_set", "set": "no_member"})
        self.assertEqual(fields["UDF_StockSize"]["outcome"], "not_set")
        # AutoCount's own default holds the rate, which is enough for a base unit; StockControl's default is another value
        self.assertEqual((fields["Rate"]["outcome"], fields["StockControl"]["outcome"]), ("default", "not_set"))
        self.assertEqual((code, out["ok"], out["facts"]["not_proved"]), (2, False, ["StockControl", "UDF_StockSize", "BarCode"]))
        # a field the first save never took is not a change made by the second
        self.assertEqual(out["facts"]["duplicate"]["outcome"], "refused")
        self.assertEqual(book.codes(), [])

    def test_a_value_that_reads_back_different_is_not_proved(self):
        def cut(bridge, payload):
            bridge._save({**payload["fields"], "Desc2": payload["fields"]["Desc2"][:5], "Price": "12.3"})
            return {"saved": True, "fields": {n: {"set": "property:" + n} for n in payload["fields"]}, "refusal": None}

        book = Book()
        _code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, create=cut))
        self.assertEqual(out["facts"]["not_proved"], ["Desc2", "Price"])
        self.assertEqual(out["facts"]["fields"]["Price"]["outcome"], "reads_back_different")

    def test_a_setter_that_does_nothing_is_never_proved_by_autocounts_default(self):
        def create(lose):
            def answer(bridge, payload):
                kept = {n for n in payload["fields"] if n != lose}
                bridge._save(payload["fields"], only=kept)
                return {"saved": True, "fields": {n: {"set": "property:" + n} for n in payload["fields"]}, "refusal": None}
            return answer

        # a new item starts with StockControl T, so the probe sets the other value
        book = Book()
        code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, create=create("StockControl")))
        self.assertEqual((code, out["facts"]["fields"]["StockControl"]["outcome"]), (2, "reads_back_different"))
        # what an unknown default is, the item saved with the needed fields only shows
        book = Book()
        bridge = FakeBridge(book, create=create("UDF_UOM_AutoSync"), unit_defaults={"UDF_AutoSync": "T"})
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual((code, out["facts"]["fields"]["UDF_UOM_AutoSync"]["outcome"], out["facts"]["not_proved"]), (2, "default", ["UDF_UOM_AutoSync"]))
        book = Book()
        with mock.patch.dict(support.DEFAULTS, LeadTime="PROBE"):
            code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, create=create("LeadTime")))
        self.assertEqual((code, out["facts"]["fields"]["LeadTime"]["outcome"], out["facts"]["not_proved"]), (2, "default", ["LeadTime"]))

    def test_a_refused_create_says_why_and_tries_nothing_more(self):
        refusal = {"code": "ac2_refused_no_access_right", "exception_type": "AutoCount.AccessRightException", "call": "ItemDataAccess.SaveData", "hints": "access_right"}
        bridge = FakeBridge(book := Book(), create=refusal)
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual((code, out["ok"], out["item_left"], out["facts"]["create"]), (2, False, "none", {"saved": False, "refusal": refusal}))
        self.assertEqual([c[0] for c in bridge.calls], ["required", "delete", "create"])

    def test_a_second_save_that_goes_through_is_reported_not_hidden(self):
        def over(bridge, payload):
            bridge._save(payload["fields"])
            return {"saved": True, "fields": {}, "refusal": None}

        def nothing(_bridge, _payload):
            return {"saved": True, "fields": {}, "refusal": None}

        for answer, outcome in ((over, "saved_over_the_first"), (nothing, "saved_no_change")):
            with self.subTest(outcome=outcome):
                book = Book()
                code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, duplicate=answer))
                self.assertEqual((code, out["ok"], out["facts"]["duplicate"]["outcome"], out["item_left"]), (2, False, outcome, "none"))

    def test_the_second_save_repeats_the_item_code_only(self):
        bridge = FakeBridge(book := Book())
        self.main("run", "--write", book=book, bridge=bridge)
        first, second = (payload["fields"] for operation, payload in bridge.calls if operation in ("create", "duplicate"))
        self.assertEqual(first["ItemCode"], second["ItemCode"])
        self.assertNotEqual(first["BarCode"], second["BarCode"])

    def test_a_second_save_is_refused_only_when_the_answer_is_about_a_duplicate_and_the_book_is_unchanged(self):
        def refuse(change=None, refusal=DUPLICATE):
            def answer(bridge, payload):
                if change:
                    change(bridge, payload["fields"])
                return {"saved": False, "fields": {}, "refusal": refusal}
            return answer

        def new_barcode(bridge, fields):
            bridge.book.conn.execute("UPDATE ItemUOM SET BarCode = ?", (fields["BarCode"],))

        def new_class(bridge, _fields):
            bridge.book.conn.execute("UPDATE Item SET ItemClass = 'OTHER-EX'")

        def second_row(bridge, fields):
            bridge.book.put({**support.DEFAULTS, "ItemCode": fields["ItemCode"]}, None)

        right = {"code": "ac2_refused_no_access_right", "exception_type": "AutoCount.AccessRightException", "call": "ItemDataAccess.SaveData", "hints": "access_right"}
        cases = {"refused_but_changed": (refuse(lambda b, fields: b._save(fields)), refuse(new_barcode), refuse(new_class)), "second_item": (refuse(second_row),),
                 "refused_unclear": (refuse(refusal=right), refuse(refusal=None))}
        for outcome, answers in cases.items():
            for answer in answers:
                with self.subTest(outcome=outcome):
                    book = Book()
                    code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, duplicate=answer))
                    self.assertEqual((code, out["ok"], out["facts"]["duplicate"]["outcome"], book.codes()), (2, False, outcome, []))

    def test_a_second_save_refusal_is_about_the_code_only_when_nothing_else_is_named(self):
        other = {**DUPLICATE, "code": "ac2_refused_other", "exception_type": "AutoCount.AppException"}
        cases = {
            "the message says duplicate": ({**other, "hints": "duplicate"}, "refused"),
            "and names the item code": ({**other, "hints": "duplicate,item_code"}, "refused"),
            "only the exception type says duplicate": ({**DUPLICATE, "hints": "none"}, "refused"),
            "the barcode too": ({**other, "hints": "duplicate,barcode"}, "refused_unclear"),
            "the item code and the barcode": ({**other, "hints": "duplicate,item_code,barcode"}, "refused_unclear"),
            "a right too": ({**other, "hints": "duplicate,access_right"}, "refused_unclear"),
            "a unit too": ({**other, "hints": "duplicate,uom"}, "refused_unclear"),
            "an item in use too": ({**other, "hints": "duplicate,in_use"}, "refused_unclear"),
            "a duplicate type about the barcode": ({**DUPLICATE, "hints": "barcode"}, "refused_unclear"),
            "a missing right that says exists": ({**other, "code": "ac2_refused_no_access_right", "hints": "duplicate"}, "refused_unclear"),
            "a failed call that says duplicate": ({**other, "code": "ac2_call_failed", "hints": "duplicate"}, "refused_unclear"),
            "the item code only": ({**other, "hints": "item_code"}, "refused_unclear"),
        }
        for name, (refusal, outcome) in cases.items():
            with self.subTest(name=name):
                book = Book()
                bridge = FakeBridge(book, duplicate=lambda _b, _p, r=refusal: {"saved": False, "fields": {}, "refusal": r})
                code, out = self.main("run", "--write", book=book, bridge=bridge)
                self.assertEqual(out["facts"]["duplicate"], {"outcome": outcome, "refusal": refusal})
                self.assertEqual((code, out["ok"]), (0, True) if outcome == "refused" else (2, False))

    def test_the_needed_fields_are_an_answer_only_when_sql_agrees(self):
        no = {"code": "ac2_refused_other", "exception_type": "AutoCount.AppException", "call": "ItemDataAccess.SaveData", "hints": "none"}

        def tries(payload, saved_at=None):
            return {"tries": [{"fields": n, "saved": i == saved_at, "refusal": None if i == saved_at else no} for i, n in enumerate(payload["tries"])
                              if saved_at is None or i <= saved_at]}

        def says_refused_but_saved(bridge, payload):
            bridge._save(payload["fields"], only=payload["tries"][-1])
            return tries(payload)

        def saves_without_the_description(bridge, payload):
            bridge._save(payload["fields"], only=("ItemCode",))
            return tries(payload, 1)

        def dies_after_the_save(bridge, payload):
            bridge._save(payload["fields"], only=("ItemCode",))
            return {"error": "bridge_no_answer", "stage": "bridge_timeout"}

        cases = {
            "the bridge died": (lambda _b, _p: {"error": "bridge_no_answer", "stage": "bridge_timeout"}, "no_answer", False, "none"),
            "it died after a save": (dies_after_the_save, "no_answer", True, "none"),
            "every try refused": (lambda _b, p: tries(p), "all_tries_refused", False, "none"),
            "says saved, no item": (lambda _b, p: tries(p, 0), "answer_and_book_differ", False, "unknown"),
            "says refused, item there": (says_refused_but_saved, "answer_and_book_differ", True, "none"),
            "accepted, but a field did not stay": (saves_without_the_description, "answer_and_book_differ", True, "none"),
            "two saves in one answer": (lambda _b, p: {"tries": [{"fields": n, "saved": True, "refusal": None} for n in p["tries"][:2]]}, "answer_incomplete", False, "unknown"),
            "an answer without tries": (lambda _b, _p: {}, "answer_incomplete", False, "none"),
            "an answer about other fields": (lambda _b, p: {"tries": list(reversed(tries(p)["tries"]))}, "answer_incomplete", False, "none"),
        }
        for name, (answer, outcome, saved, left) in cases.items():
            with self.subTest(name=name):
                book = Book()
                code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, required=answer))
                required = out["facts"]["required_fields"]
                self.assertEqual((code, out["ok"], required["outcome"], required["saved"], out["item_left"]), (2, False, outcome, saved, left))
                self.assertNotIn("accepted_with", required)
                self.assertEqual(book.codes(), [])

    def test_a_shorter_list_is_not_enough_only_when_a_missing_field_is_why(self):
        def second_try_saves(refusal):
            def answer(bridge, payload):
                first, second = payload["tries"][:2]
                bridge._save(payload["fields"], only=second)
                return {"tries": [{"fields": first, "saved": False, "refusal": refusal}, {"fields": second, "saved": True, "refusal": None}]}
            return answer

        null = {**MISSING, "code": "ac2_call_failed", "hints": "required"}
        cases = {
            "a missing field": (MISSING, "accepted"),
            "a NULL the database refused": ({**null, "exception_type": "System.Data.SqlClient.SqlException"}, "accepted"),
            "a NULL the data set refused": ({**null, "exception_type": "System.Data.NoNullAllowedException"}, "accepted"),
            "a right": ({**MISSING, "code": "ac2_refused_no_access_right", "hints": "access_right"}, "refused_unclear"),
            "a right, known by its type only": ({**MISSING, "code": "ac2_refused_no_access_right"}, "refused_unclear"),
            "a required right": ({**MISSING, "hints": "required,access_right"}, "refused_unclear"),
            "a failed call": ({**null, "exception_type": "System.Data.SqlClient.SqlException", "hints": "none"}, "refused_unclear"),
            "a failed call that says must be": ({**null, "exception_type": "System.InvalidOperationException"}, "refused_unclear"),
            "a duplicate": ({**MISSING, "hints": "duplicate,item_code"}, "refused_unclear"),
            "a duplicate that must not be": ({**MISSING, "hints": "duplicate,required,item_code"}, "refused_unclear"),
            "a value too long": ({**MISSING, "hints": "required,too_long"}, "refused_unclear"),
            "an item in use": ({**MISSING, "hints": "required,in_use"}, "refused_unclear"),
            "no reason": ({**MISSING, "hints": "none"}, "refused_unclear"),
            "no refusal at all": (None, "refused_unclear"),
        }
        for name, (refusal, outcome) in cases.items():
            with self.subTest(name=name):
                book = Book()
                code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, required=second_try_saves(refusal)))
                required = out["facts"]["required_fields"]
                clean = outcome == "accepted"
                self.assertEqual((required["outcome"], required.get("accepted_with")), (outcome, ["ItemCode", "Description"] if clean else None))
                self.assertEqual((code, out["ok"], out["item_left"], book.codes()), (0 if clean else 2, clean, "none", []))
                self.assertEqual([t["saved"] for t in required["tries"]], [False, True])  # what was saved is still shown

    def test_every_shorter_list_must_be_refused_for_a_missing_field(self):
        right = {**MISSING, "code": "ac2_refused_no_access_right", "hints": "access_right"}

        def last_try_saves(refusals):
            def answer(bridge, payload):
                *shorter, accepted = payload["tries"][:len(refusals) + 1]
                bridge._save(payload["fields"], only=accepted)
                return {"tries": [*({"fields": n, "saved": False, "refusal": r} for n, r in zip(shorter, refusals)),
                                  {"fields": accepted, "saved": True, "refusal": None}]}
            return answer

        cases = {"all for a missing field": ([MISSING] * 3, "accepted"), "the first for a right": ([right, MISSING, MISSING], "refused_unclear"),
                 "the middle one for a right": ([MISSING, right, MISSING], "refused_unclear"), "the last for a right": ([MISSING, MISSING, right], "refused_unclear")}
        for name, (refusals, outcome) in cases.items():
            with self.subTest(name=name):
                book = Book()
                code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, required=last_try_saves(refusals)))
                self.assertEqual((code, out["ok"], out["facts"]["required_fields"]["outcome"]), (0, True, outcome) if outcome == "accepted" else (2, False, outcome))

    def test_a_save_or_delete_the_book_does_not_show_is_never_a_clean_answer(self):
        book = Book()
        saved = {"saved": True, "fields": {}, "refusal": None}
        code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, create=lambda _b, _p: saved))
        self.assertEqual((code, out["facts"]["create"], out["item_left"]), (2, {"saved": False, "error": "answer_and_book_differ"}, "unknown"))
        book = Book()
        code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, delete=lambda _b, _p: {"done": True, "refusal": None}))
        self.assertEqual((code, out["facts"]["cleanup_after_required"]["delete"], out["item_left"]), (2, {"done": False, "error": "answer_and_book_differ"}, "inactive"))

        def deletes_but_refuses(bridge, payload):
            bridge.book.drop_item(payload["item_code"])
            return {"done": False, "refusal": IN_USE}

        book = Book()
        code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, delete=deletes_but_refuses))
        self.assertEqual((code, out["facts"]["cleanup"]["delete"]["error"], out["item_left"]), (2, "answer_and_book_differ", "none"))

    def test_an_item_left_by_either_step_is_not_a_clean_run(self):
        def refused(bridge, on_delete, payload):
            if [c[0] for c in bridge.calls].count("delete") == on_delete:
                return {"done": False, "refusal": IN_USE}
            bridge.book.drop_item(payload["item_code"])
            return {"done": True, "refusal": None}

        def unit_row_stays(bridge, on_delete, payload):
            bridge.book.drop_item(payload["item_code"])
            if [c[0] for c in bridge.calls].count("delete") == on_delete:
                bridge.book.put(None, {"ItemCode": payload["item_code"]})
            return {"done": True, "refusal": None}

        for on_delete, create in ((1, {"saved": False, "reason": "item_not_deleted"}), (2, {"saved": True})):
            for delete, left in ((refused, "inactive"), (unit_row_stays, "unit_row")):
                with self.subTest(delete=on_delete, left=left):
                    book = Book()
                    bridge = FakeBridge(book, delete=lambda b, p, d=delete, n=on_delete: d(b, n, p))
                    code, out = self.main("run", "--write", book=book, bridge=bridge)
                    self.assertEqual((code, out["ok"], out["facts"]["required_fields"]["outcome"], out["facts"]["create"], out["item_left"]),
                                     (2, False, "accepted", create, left))
                    self.assertEqual(bridge.most_items, 1)

    def test_every_delete_counts_even_when_the_item_is_gone(self):
        silent = {"error": "bridge_no_answer", "stage": "bridge_timeout"}
        refused = {"done": False, "refusal": IN_USE}

        def gone(answer, on_delete):
            def delete(bridge, payload):
                bridge.book.drop_item(payload["item_code"])
                return dict(answer) if [c[0] for c in bridge.calls].count("delete") == on_delete else {"done": True, "refusal": None}
            return delete

        for answer, error in ((refused, "answer_and_book_differ"), (silent, "bridge_no_answer")):
            for on_delete, bad, good in ((1, "cleanup_after_required", "cleanup"), (2, "cleanup", "cleanup_after_required")):
                with self.subTest(step=bad, error=error):
                    book = Book()
                    code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, delete=gone(answer, on_delete)))
                    facts = out["facts"]
                    self.assertEqual((facts[good], facts["required_fields"]["outcome"], out["item_left"]), ({"delete": {"done": True}}, "accepted", "none"))
                    self.assertEqual((code, out["ok"], facts[bad]["delete"]["error"]), (2, False, error))
            with self.subTest(after="cleanup", error=error):
                book = Book()
                book.put({**support.DEFAULTS, "ItemCode": CODE}, None)
                code, out = self.main("cleanup", "--write", book=book, bridge=FakeBridge(book, delete=gone(answer, 1)))
                self.assertEqual((code, out["ok"], out["left"], out["cleanup"][CODE]["delete"]["error"]), (2, False, {CODE: "none"}, error))

    def test_a_unit_row_left_by_a_refused_save_is_named(self):
        def create(bridge, payload):
            bridge.book.put(None, {"ItemCode": payload["item_code"]})
            return {"saved": False, "fields": {}, "refusal": MISSING}

        def required(bridge, payload):
            bridge.book.put(None, {"ItemCode": payload["item_code"]})
            return {"tries": [{"fields": n, "saved": False, "refusal": MISSING} for n in payload["tries"]]}

        for step, answer in (("create", create), ("required", required)):
            with self.subTest(step=step):
                book = Book()
                code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, **{step: answer}))
                self.assertEqual((code, out["ok"], out["item_left"], book.codes()), (2, False, "unit_row", []))

    def test_a_refused_login_has_one_name(self):
        book = Book()
        answer = {"error": ap.LOGIN_FAILED_CODE, "step": ap.LOGIN_STEP}
        code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, create=lambda _b, _p: answer))
        self.assertEqual((code, out["facts"]["create"]["error"], out["item_left"]), (2, "ac2_login_refused", "none"))

    def test_a_unit_row_that_stays_is_named_by_the_run_and_by_cleanup(self):
        def item_only(bridge, payload):
            bridge.book.conn.execute("DELETE FROM Item WHERE ItemCode = ?", (payload["item_code"],))
            return {"done": True, "refusal": None}

        book = Book()
        for other in ("ITEMA01-EX", "XBPROBE-REAL"):
            book.put(None, {"ItemCode": other})
        code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, delete=item_only))
        self.assertEqual((code, out["ok"], out["item_left"]), (2, False, "unit_row"))
        for args in (("cleanup",), ("cleanup", "--write")):
            code, out = self.main(*args, book=book)
            self.assertEqual((code, out["ok"], out["unit_rows"]), (2, False, [CODE]))

    def test_when_delete_is_refused_the_item_is_made_inactive_and_no_second_one_is_made(self):
        bridge = FakeBridge(book := Book(), delete=IN_USE)
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual([c[0] for c in bridge.calls], ["required", "delete", "inactivate"])
        self.assertEqual((code, out["ok"], out["item_left"], book.codes()), (2, False, "inactive", [CODE]))
        self.assertEqual(out["facts"]["cleanup_after_required"], {"delete": {"done": False, "refusal": IN_USE}, "inactivate": {"done": True}})
        self.assertEqual((out["facts"]["create"], out["facts"]["required_fields"]["outcome"]), ({"saved": False, "reason": "item_not_deleted"}, "accepted"))

    def test_an_item_that_could_not_be_cleaned_is_named_for_cleanup(self):
        bridge = FakeBridge(book := Book(), delete=IN_USE, inactivate=IN_USE)
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual((code, out["ok"], out["item_left"]), (2, False, "active"))

    def test_sql_decides_when_the_bridge_leaves_no_answer(self):
        silent = {"error": "bridge_no_answer", "stage": "bridge_timeout"}

        def saved_then_silent(bridge, payload):
            bridge._save(payload["fields"])
            return dict(silent)

        bridge = FakeBridge(book := Book(), create=saved_then_silent)
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual((code, out["ok"], out["facts"]["create"], out["item_left"]), (2, False, {"saved": True, **silent}, "none"))
        self.assertEqual([c[0] for c in bridge.calls], ["required", "delete", "create", "delete"])
        bridge = FakeBridge(book := Book(), create=lambda _b, _p: dict(silent))
        _code, out = self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual((out["facts"]["create"], out["item_left"], [c[0] for c in bridge.calls]), ({"saved": False, **silent}, "none", ["required", "delete", "create"]))

    def test_a_stop_file_during_a_run_stops_before_the_next_autocount_call(self):
        def stop(operation):
            if operation == "duplicate":
                (self.tmp / "state" / "STOP").write_text("", encoding="ascii")

        bridge = FakeBridge(book := Book(), before=stop)
        code, out = self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual(([c[0] for c in bridge.calls], code, out["result"], out["item_left"]), (["required", "delete", "create", "duplicate"], 3, "stopped", "active"))
        self.assertEqual(self.results()[-1]["item_left"], "active")

    def test_the_result_file_exists_before_the_first_write(self):
        seen = []
        bridge = FakeBridge(book := Book(), before=lambda operation: seen.append((operation, [(r["result"], r["item_code"], r["item_left"]) for r in self.results()])))
        self.main("run", "--write", book=book, bridge=bridge)
        self.assertEqual(seen[0], ("required", [("running", CODE, "unknown")]))
        self.assertEqual(seen[2], ("create", [("running", CODE, "unknown")]))

    def test_a_crash_mid_run_leaves_a_result_that_names_the_item(self):
        def crash(_bridge, _payload):
            raise RuntimeError("example")

        book = Book()
        with self.assertRaises(RuntimeError):
            self.main("run", "--write", book=book, bridge=FakeBridge(book, duplicate=crash))
        self.assertEqual([(r["result"], r["item_code"], r["item_left"]) for r in self.results()], [("running", CODE, "active")])

    def test_cleanup_touches_only_the_probes_own_items(self):
        book = Book()
        for code in ("XBPROBE-20270109090000", "XBPROBE-REAL", "ITEMA01-EX"):
            book.put({**support.DEFAULTS, "ItemCode": code}, None)
        code, out = self.main("cleanup", book=book)
        self.assertEqual((code, out["mode"], out["items"], self.sessions), (2, "dry_run", {"XBPROBE-20270109090000": "active"}, 0))
        code, out = self.main("cleanup", "--write", book=book)
        self.assertEqual((code, out["ok"], out["left"]), (0, True, {"XBPROBE-20270109090000": "none"}))
        self.assertEqual(out["unit_rows"], [])
        self.assertEqual(book.codes(), ["ITEMA01-EX", "XBPROBE-REAL"])
        code, out = self.main("cleanup", book=book)
        self.assertEqual((code, out["ok"], out["items"]), (0, True, {}))

    def test_cleanup_is_clean_only_when_nothing_is_left(self):
        def left(active="T"):
            book = Book()
            book.put({**support.DEFAULTS, "ItemCode": CODE, "IsActive": active}, {"ItemCode": CODE})
            return book

        for active, state in (("T", "active"), ("F", "inactive")):
            with self.subTest(dry_run=state):
                code, out = self.main("cleanup", book=left(active))
                # a unit row is listed only when its item is gone
                self.assertEqual((code, out["ok"], out["items"], out["unit_rows"], self.sessions), (2, False, {CODE: state}, [], 0))
        for on, state in (({"delete": IN_USE}, "inactive"), ({"delete": IN_USE, "inactivate": IN_USE}, "active")):
            with self.subTest(write=state):
                book = left()
                code, out = self.main("cleanup", "--write", book=book, bridge=FakeBridge(book, **on))
                self.assertEqual((code, out["ok"], out["result"], out["left"]), (2, False, "done", {CODE: state}))

    def test_cleanup_of_several_items_is_clean_only_when_every_delete_is(self):
        codes = ["XBPROBE-20270109090000", "XBPROBE-20270109100000", CODE]

        def refuses(bad, gone):
            def delete(bridge, payload):
                code = payload["item_code"]
                if code != bad or gone:
                    bridge.book.drop_item(code)
                return {"done": False, "refusal": IN_USE} if code == bad else {"done": True, "refusal": None}
            return delete

        for bad in (None, *codes):
            for gone in (True, False):
                with self.subTest(refused=bad, gone_all_the_same=gone):
                    book = Book()
                    for code in codes:
                        book.put({**support.DEFAULTS, "ItemCode": code}, {"ItemCode": code})
                    exit_code, out = self.main("cleanup", "--write", book=book, bridge=FakeBridge(book, delete=refuses(bad, gone)))
                    self.assertEqual((exit_code, out["ok"]), (0, True) if bad is None else (2, False))
                    self.assertEqual(out["left"], {c: "inactive" if c == bad and not gone else "none" for c in codes})

    def test_a_dry_cleanup_of_an_empty_book_is_not_clean_while_something_is_missing(self):
        for name, rights, pins, problem in (("right", ("STK_ITEM_NEW",), support.PINS, "ac2_right_missing:STK_ITEM_EDIT"),
                                            ("hashes", support.RIGHTS, {}, "assembly_pins_required")):
            with self.subTest(missing=name):
                code, out = self.main("cleanup", book=Book(rights=rights), raw=support.settings(self.tmp, ac2={"assembly_pins": pins}))
                self.assertEqual((code, out["ok"], out["problems"], out["items"], out["unit_rows"]), (2, False, [problem], {}, []))

    def test_cleanup_names_a_unit_row_that_its_own_delete_left(self):
        def item_only(bridge, payload):
            bridge.book.conn.execute("DELETE FROM Item WHERE ItemCode = ?", (payload["item_code"],))
            return {"done": True, "refusal": None}

        book = Book()
        book.put({**support.DEFAULTS, "ItemCode": CODE}, {"ItemCode": CODE})
        code, out = self.main("cleanup", "--write", book=book, bridge=FakeBridge(book, delete=item_only))
        self.assertEqual((code, out["ok"], out["left"], out["unit_rows"]), (2, False, {CODE: "unit_row"}, [CODE]))

    def test_only_codes_and_names_leave_a_bridge_answer(self):
        noisy = {"code": "Item XX already exists", "exception_type": "C:\\Users\\someone", "call": "ItemDataAccess.SaveData", "hints": "duplicate,secret", "message": "vendor text"}
        self.assertEqual(ip.clean_refusal(noisy), {"code": "bridge_failed", "call": "ItemDataAccess.SaveData"})
        self.assertEqual(ip.clean_refusal(DUPLICATE), DUPLICATE)
        self.assertIsNone(ip.clean_refusal(None))

        def create(bridge, payload):
            bridge._save(payload["fields"])
            return {"saved": True, "fields": {n: {"set": "C:\\Users\\someone"} for n in payload["fields"]}, "refusal": None}

        book = Book()
        with mock.patch.dict(support.DEFAULTS, SalesUOM="vendor text"):
            _code, out = self.main("run", "--write", book=book, bridge=FakeBridge(book, create=create))
        self.assertEqual((out["facts"]["fields"]["Desc2"]["set"], out["facts"]["defaults"]["SalesUOM"]), ("unknown", "other"))
        self.assertNotIn("someone", self.text)

    def test_the_bridge_and_the_engine_know_the_same_hint_names(self):
        block = BRIDGE_SOURCE.split("$script:XbApRefusalHints = [ordered]@{", 1)[1].split("\n}", 1)[0]
        self.assertEqual(tuple(re.findall(r"(?m)^    (\w+)\s*=", block)), ip.HINTS)


if __name__ == "__main__":
    unittest.main()
