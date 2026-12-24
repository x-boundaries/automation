"""Offline tests for the monthly consignment units file (#197 row 13, #292 row 22, slice S1).

The night's run is driven the way the exporter drives it: the real SELECTs run on an in-memory SQLite
book of fake StockDTL, ISS, PurchaseConsignment and PurchaseConsignmentDTL rows, and the files land in
temp folders. No SQL Server, AutoCount or Drive. Every item, vendor, name and document is synthetic.
The exporter-level tests (setting off, manifest, status, exit code) are in
test_autocount_stock_balance_hourly.py.
"""

import gzip
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import autocount_consignment_month as cm  # noqa: E402
import autocount_stock_analysis as an  # noqa: E402
import autocount_stock_balance_hourly as hourly  # noqa: E402

FORBIDDEN_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|ALTER|CREATE|DROP|EXEC|EXECUTE|TRUNCATE|GRANT|INTO)\b", re.I)
MONEY = re.compile(r"price|cost|amount|subtotal|total(?!s\b)|discount|tax|margin", re.I)
JAN_1 = date(2027, 1, 1)
FEB_1 = date(2027, 2, 1)


def cfg(**overrides):
    raw = {"enabled": True, "pools": {"retail": ["LOC-A"]}, "highlights": {"pool": "retail"},
           "consignment": dict({"enabled": True}, **overrides)}
    return an.validate_analysis(raw)


def master(code, group="CSGN", desc2=None, brand="FAKE-BRAND", description="Fake bottle 750ml"):
    return {"ItemCode": code, "ItemDescription": description, "Desc2": desc2 or "V-" + code, "ItemBrand": brand,
            "ItemClass": "FAKE-MODEL", "ItemGroup": group, "StockControl": "T", "IsActive": "T"}


ITEMS = {c: master(c) for c in ("FAKE-1", "FAKE-2", "FAKE-NOPC", "FAKE-TWO")}
ITEMS["FAKE-XB"] = master("FAKE-XB", group="XB")
ITEMS["FAKE-XBPC"] = master("FAKE-XBPC", group="XB")


class Book:
    """A fake AutoCount book. session() gives the read method the exporter's SQL session has."""

    def __init__(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("ATTACH ':memory:' AS dbo")
        self.con.execute("CREATE TABLE dbo.StockDTL (ItemCode, Location, DocDate, DocType, DocKey, Qty)")
        self.con.execute("CREATE TABLE dbo.ISS (DocKey, Description, Cancelled)")
        self.con.execute("CREATE TABLE dbo.PurchaseConsignment (DocKey, CreditorCode, CreditorName, Cancelled)")
        self.con.execute("CREATE TABLE dbo.PurchaseConsignmentDTL (DocKey, ItemCode)")
        self.key = 100
        self.reads = []

    def move(self, item, day, doc_type, qty, key=None, loc="LOC-A"):
        self.key += 1
        self.con.execute("INSERT INTO dbo.StockDTL VALUES (?, ?, ?, ?, ?, ?)",
                         (item, loc, day + " 00:00:00", doc_type, key or self.key, qty))

    def issue(self, day, text, lines, cancelled="F"):
        """One stock issue document. lines: [(item, units out)] or [(item, units out, location)]."""
        self.key += 1
        key = self.key
        self.con.execute("INSERT INTO dbo.ISS VALUES (?, ?, ?)", (key, text, cancelled))
        for item, units, *loc in lines:
            self.move(item, day, "SI", -units, key=key, loc=loc[0] if loc else "LOC-A")

    def pc(self, vendor, items, code=None, cancelled="F"):
        self.key += 1
        self.con.execute("INSERT INTO dbo.PurchaseConsignment VALUES (?, ?, ?, ?)",
                         (self.key, code or "ZZ-CR-" + str(vendor), vendor, cancelled))
        self.con.executemany("INSERT INTO dbo.PurchaseConsignmentDTL VALUES (?, ?)", [(self.key, i) for i in items])
        return self.key

    def read_consignment(self, sql, params):
        self.reads.append((sql, list(params)))
        text = re.sub(r"CAST\((\w+)\.DocDate AS date\)", r"date(\1.DocDate)", sql)
        text = text.replace("COUNT_BIG(", "COUNT(").replace("N'", "'")
        for left in ("AS date)", "N'", "COUNT_BIG"):
            assert left not in text, "untranslated T-SQL: %s" % left
        cur = self.con.execute(text, [p.isoformat() if isinstance(p, date) else p for p in params])
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for r in rows:
            if "DocDay" in r:
                r["DocDay"] = date.fromisoformat(r["DocDay"])
        return rows


class NightTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name) / "archive"
        self.drive = Path(tmp.name) / "drive"
        self.archive.mkdir()
        self.drive.mkdir()
        self.book = Book()
        self.addCleanup(self.book.con.close)
        self.items = dict(ITEMS)

    def store(self, config=None):
        return cm.ClosedMonthStore(self.archive, self.drive, (config or cfg())["consignment"]["first_month"],
                                   publish=hourly.publish_verified_set, replace=hourly.replace_atomic, tag="testtag")

    def night(self, today, config=None, at="00:00"):
        """The consignment part of the first good run on `today` (data up to the day before)."""
        config = config or cfg()
        last_day = date.fromordinal(today.toordinal() - 1)
        run = cm.ConsignmentRun(config, self.store(config), last_day, encode=hourly.gzip_json_bytes)
        run.read(self.book)
        header = {"job": "fake_job", "run_id": "0" * 32, "as_of_local": "%sT%s:00+08:00" % (today.isoformat(), at),
                  "timezone": "Asia/Singapore", "built_from_close_day": last_day.isoformat()}
        result = run.finish(self.items, header, today.isoformat() + "T00:01:00+08:00")
        self.mtd = [json.loads(gzip.decompress(data)) for _name, data in result.entries]
        return result

    def path(self, kind, month, root=None):
        return (root or self.drive) / ("%s_%s.json.gz" % (kind, month))

    def file(self, kind, month, root=None):
        return json.loads(gzip.decompress(self.path(kind, month, root).read_bytes()))

    @staticmethod
    def rows(payload, name="rows"):
        """Rows of one table as dicts, fields found by name and item/vendor/location/reason decoded."""
        fields = payload["fields" if name == "rows" else name + "_fields"]
        out = []
        for raw in payload[name]:
            row = dict(zip(fields, raw))
            row["item"] = payload["items"][row["item"]][0]
            if row.get("vendor") is not None and isinstance(row["vendor"], int):
                row["vendor"] = payload["vendors"][row["vendor"]]
            for key, table in (("location", "locations"), ("reason", "reasons")):
                if isinstance(row.get(key), int):
                    row[key] = payload[table][row[key]]
            out.append(row)
        return out

    def one(self, payload, item, name="rows"):
        found = [r for r in self.rows(payload, name) if r["item"] == item]
        self.assertEqual(len(found), 1, (item, name, found))
        return found[0]

    def full_figure(self, month, later, running=None):
        """One month's units, added up as the data guide says. later: every month closed after it.

        running: the running month's payload, when asked between two closes. It counts as the newest file.
        """
        on_pc = {r[0] for r in self.book.con.execute("SELECT ItemCode FROM dbo.PurchaseConsignmentDTL")}
        own = self.file("consignment", month)
        files = [self.file("consignment", m) for m in later] + ([running] if running else [])

        def units(rows):
            return [(r["item"], r["sold"] + r["issued"]) for r in rows]

        def on_list(payload):
            """{item: (units for the month, reason, vendor last told)} of one file's to-fix list."""
            why = {r["item"]: (r["reason"], r.get("reported_vendor")) for r in self.rows(payload, "to_fix")}
            rows = self.rows(own, "to_fix") if payload is own else [
                r for r in self.rows(payload, "late") if r["month"] == month and not r["vendor"]]
            return {item: (n,) + why[item] for item, n in units(rows)}

        parts = units(self.rows(own))
        parts += units(r for f in files for r in self.rows(f, "late") if r["month"] == month and r["vendor"])
        parts += [(item, n) for item, (n, reason, told) in on_list((files or [own])[-1]).items()
                  if reason != "not_consignment" or told]
        still = on_pc | {code for code, m in self.items.items() if m["ItemGroup"] == "CSGN"}  # In AutoCount now.
        counted = {item for item, n in parts if n} | still
        untold = {}
        for payload in [own] + files:
            for item, (n, reason, _told) in on_list(payload).items():
                untold[item] = n + (untold.get(item, 0) if reason == "not_consignment" else 0)
        return sum(n for _item, n in parts) + sum(n for item, n in untold.items() if item not in counted)

    def ok(self, result):
        self.assertEqual((result.block["status"], result.block["failure_class"]), ("published", None))
        return result


class QueryContractTests(unittest.TestCase):
    def queries(self, config=None):
        config = config or cfg()
        return cm.queries(config, date(2026, 11, 1), date(2026, 12, 1), date(2026, 12, 31))

    def test_select_only_one_statement_and_no_money(self):
        for name, sql, params in self.queries():
            self.assertTrue(sql.startswith("SELECT"), name)
            self.assertIsNone(FORBIDDEN_SQL.search(sql), name)
            self.assertIsNone(MONEY.search(sql), name)
            for word in (";", "NOLOCK", "SNAPSHOT", "DocNo"):
                self.assertNotIn(word, sql, name)
            self.assertEqual(sql.count("?"), len(params), name)
            self.assertNotIn("?", sql.split("GROUP BY")[-1], name)

    def test_reads_stop_before_the_running_day(self):
        for name, _sql, params in self.queries():
            if name != "vendors":
                start = date(2026, 11, 1) if name == "units" else date(2026, 12, 1)
                self.assertEqual(params[-2:], [start, date(2027, 1, 1)], name)

    def test_codes_document_keys_and_issue_text_never_come_back(self):
        for name, sql, _params in self.queries():
            outer = sql.split("FROM (", 1)[0]
            for word in ("CreditorCode", "CreditorName", "Description", "Debtor"):
                self.assertNotIn(word, outer, (name, word))
            self.assertNotIn("DocKey", outer.replace("COUNT(DISTINCT s.DocKey)", ""), name)

    def test_only_these_tables_are_read(self):
        tables = set()
        for _name, sql, _params in self.queries():
            tables |= set(re.findall(r"dbo\.(\w+)", sql))
        self.assertEqual(tables, {"StockDTL", "ISS", "PurchaseConsignment", "PurchaseConsignmentDTL"})

    def test_reason_markers_are_parameters_with_literal_wildcards(self):
        config = cfg(issue_reasons=[{"label": "Odd", "markers": ["100%_x'; DROP"]}])
        for name, sql, params in self.queries(config):
            self.assertNotIn("DROP", sql, name)
            if name.startswith("issue"):
                self.assertIn("%100!%!_X'; DROP%", params)


class SettingsTests(unittest.TestCase):
    def test_default_is_off_and_starts_with_december(self):
        block = an.validate_analysis(None)["consignment"]
        self.assertEqual((block["enabled"], block["groups"], block["first_month"]), (False, ["CSGN"], "2026-12"))
        self.assertFalse(an.consignment_enabled(an.validate_analysis({"consignment": {"enabled": True}})),
                         "it needs analysis.enabled too")
        self.assertTrue(an.consignment_enabled(cfg()))

    def test_bad_values_name_the_path_only(self):
        bad = [({"enabled": 1}, "enabled"), ({"groups": []}, "groups"), ({"first_month": "2026-13"}, "first_month"),
               ({"first_month": "2026-07"}, "first_month"),
               ({"issue_reasons": [{"label": "FAKE-SECRET", "markers": []}]}, "issue_reasons"),
               ({"issue_reasons": [{"label": "A", "markers": ["X"]}, {"label": "A", "markers": ["Y"]}]}, "issue_reasons"),
               ({"issue_reasons": [{"label": "Other", "markers": ["FAKE-SECRET"]}]}, "issue_reasons"),
               ({"unknown": 1}, "unknown")]
        for block, path in bad:
            with self.subTest(block=block), self.assertRaises(an.AnalysisSettingsError) as caught:
                cfg(**block)
            self.assertIn(path, str(caught.exception))
            self.assertNotIn("FAKE-SECRET", str(caught.exception))

    def test_a_later_golive_day_is_refused_only_while_the_block_is_on(self):
        later = {"golive_day": "2026-12-31", "stock_take_day": "2026-12-31"}
        for block in ({}, {"consignment": {"enabled": False}}):
            self.assertEqual(an.validate_analysis(dict(later, **block))["golive_day"], "2026-12-31")
        with self.assertRaises(an.AnalysisSettingsError) as caught:
            an.validate_analysis(dict(later, consignment={"enabled": True}))
        self.assertIn("first_month", str(caught.exception))

    def test_issue_and_adjustment_types_may_not_double_as_sales(self):
        raw = {"enabled": True, "pools": {"retail": ["LOC-A"]}, "highlights": {"pool": "retail"},
               "consignment": {"enabled": True}, "doc_types": {"sales": ["OS", "SI"]}}
        with self.assertRaises(an.AnalysisSettingsError):
            an.validate_analysis(raw)

    def test_digest_is_unchanged_while_off(self):
        config = an.validate_analysis({"consignment": {"enabled": False, "groups": ["OTHER"]}})
        without = {k: v for k, v in config.items() if k != "consignment"}
        self.assertEqual(an.settings_digest(config), an.settings_digest(without))
        self.assertNotEqual(an.settings_digest(cfg()), an.settings_digest(dict(cfg(), consignment={"enabled": False})))


class MonthCountTests(NightTestCase):
    def test_sold_net_of_returns_plus_issued_and_transfers_ignored(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.book.move("FAKE-1", "2026-12-09", "CN", 1)
        self.book.issue("2026-12-10", "customer exchange size", [("FAKE-1", 2)])
        self.book.move("FAKE-1", "2026-12-11", "ST", -5)
        self.book.move("FAKE-1", "2026-12-11", "ST", 5, loc="LOC-B")
        self.book.move("FAKE-1", "2026-12-12", "SA", -4)
        self.book.move("FAKE-1", "2026-12-12", "SA", 9)
        self.ok(self.night(JAN_1))
        row = self.one(self.file("consignment", "2026-12"), "FAKE-1")
        self.assertEqual(row, {"vendor": "Vendor A", "item": "FAKE-1", "sold": 2, "returned": 1, "issued": 2,
                               "late_sold": 0, "late_issued": 0, "adjusted_out": 4, "qty": 4})

    def test_every_sales_type_counts_and_a_till_return_comes_off(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        for doc_type, qty in (("OS", -4), ("OS", 1), ("IV", -2), ("DO", -1)):
            self.book.move("FAKE-1", "2026-12-31", doc_type, qty)
        self.ok(self.night(JAN_1))
        row = self.one(self.file("consignment", "2026-12"), "FAKE-1")
        self.assertEqual((row["sold"], row["returned"], row["qty"]), (6, 1, 6))

    def test_net_returns_stay_negative(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-09", "CN", 2)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.one(self.file("consignment", "2026-12"), "FAKE-1")["qty"], -2)

    def test_cancelled_issue_is_not_counted_anywhere(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.issue("2026-12-10", "exchange", [("FAKE-1", 7)], cancelled="T")
        self.book.issue("2026-12-11", "exchange", [("FAKE-1", 1)], cancelled=None)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.one(self.file("consignment", "2026-12"), "FAKE-1")["issued"], 1)
        self.assertEqual(self.file("stock_issues", "2026-12")["counts"]["units"], 1)

    def test_an_item_on_no_pc_goes_to_the_to_fix_list(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -3)
        self.book.issue("2026-12-06", "exchange", [("FAKE-NOPC", 1)])
        result = self.ok(self.night(JAN_1))
        payload = self.file("consignment", "2026-12")
        self.assertEqual(payload["rows"], [])
        fix = self.one(payload, "FAKE-NOPC", "to_fix")
        self.assertEqual((fix["reason"], fix["sold"], fix["issued"], fix["qty"], fix["pc_vendors"]),
                         ("no_vendor", 3, 1, 4, []))
        self.assertEqual((payload["counts"]["to_fix_items"], payload["counts"]["to_fix_units"]), (1, 4))
        self.assertEqual(result.block["failure_class"], None)

    def test_net_returns_with_no_vendor_are_on_the_to_fix_list(self):
        self.book.move("FAKE-NOPC", "2026-12-09", "CN", 2)
        self.ok(self.night(JAN_1))
        fix = self.one(self.file("consignment", "2026-12"), "FAKE-NOPC", "to_fix")
        self.assertEqual((fix["sold"], fix["qty"]), (-2, -2))

    def test_an_item_with_only_a_stock_adjustment_is_not_on_the_to_fix_list(self):
        self.book.move("FAKE-NOPC", "2026-12-09", "SA", -2)
        self.ok(self.night(JAN_1))
        payload = self.file("consignment", "2026-12")
        self.assertEqual((payload["to_fix"], payload["counts"]["to_fix_items"], payload["items"]), ([], 0, []))

    def test_the_placeholder_item_is_left_out(self):
        self.items["Default Item"] = master("Default Item")
        self.book.pc("Vendor A", ["FAKE-1", "Default Item"])
        for item in ("FAKE-1", "DEFAULT ITEM"):
            self.book.move(item, "2026-12-05", "OS", -1)
        self.ok(self.night(JAN_1))
        payload = self.file("consignment", "2026-12")
        self.assertEqual([i[0] for i in payload["items"]], ["FAKE-1"])
        self.assertEqual((payload["counts"]["qty"], payload["counts"]["to_fix_units"]), (1, 0))

    def test_two_vendors_and_a_main_group_item_on_a_pc_are_never_guessed(self):
        self.book.pc("Vendor A", ["FAKE-TWO", "FAKE-XBPC"])
        self.book.pc("Vendor B", ["FAKE-TWO"])
        for item in ("FAKE-TWO", "FAKE-XBPC", "FAKE-XB"):
            self.book.move(item, "2026-12-05", "OS", -1)
        self.ok(self.night(JAN_1))
        payload = self.file("consignment", "2026-12")
        self.assertEqual(payload["rows"], [])
        two = self.one(payload, "FAKE-TWO", "to_fix")
        self.assertEqual((two["reason"], [payload["vendors"][v] for v in two["pc_vendors"]]),
                         ("two_vendors", ["Vendor A", "Vendor B"]))
        self.assertEqual(self.one(payload, "FAKE-XBPC", "to_fix")["reason"], "other_group")
        self.assertNotIn("FAKE-XB", json.dumps(payload["items"]).replace("FAKE-XBPC", ""), "main stock is not consignment")

    def test_vendor_comes_from_live_pcs_and_one_name_per_creditor(self):
        self.book.pc("Vendor A", ["FAKE-1"], code="ZZ-1")
        self.book.pc("Vendor A Pte Ltd", ["FAKE-1", "FAKE-2"], code="ZZ-1")
        self.book.pc("Vendor B", ["FAKE-1"], code="ZZ-2", cancelled="T")
        self.book.pc(None, ["FAKE-NOPC"], code="ZZ-3")
        for item in ("FAKE-1", "FAKE-NOPC"):
            self.book.move(item, "2026-12-05", "OS", -1)
        self.ok(self.night(JAN_1))
        payload = self.file("consignment", "2026-12")
        self.assertEqual(self.one(payload, "FAKE-1")["vendor"], "Vendor A Pte Ltd")
        self.assertEqual(self.one(payload, "FAKE-NOPC", "to_fix")["reason"], "no_vendor", "a PC with no name")
        self.assertNotIn("ZZ-", json.dumps(payload))

    def test_codes_match_the_item_master_without_regard_to_case(self):
        self.book.pc("Vendor A", ["fake-1"])
        self.book.move("Fake-1", "2026-12-05", "OS", -1)
        self.book.move("FAKE-1", "2026-12-05", "OS", -1)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.one(self.file("consignment", "2026-12"), "FAKE-1")["sold"], 2)

    def test_item_details_and_vendors_with_nothing_sold(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.pc("Vendor Quiet", ["FAKE-2"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -1)
        self.ok(self.night(JAN_1))
        payload = self.file("consignment", "2026-12")
        self.assertEqual(payload["vendors"], ["Vendor A", "Vendor Quiet"])
        self.assertEqual(dict(zip(payload["item_fields"], payload["items"][0])),
                         {"code": "FAKE-1", "description": "Fake bottle 750ml", "desc2": "V-FAKE-1",
                          "brand": "FAKE-BRAND", "model": "FAKE-MODEL", "group": "CSGN"})

    def test_units_in_equal_units_out_across_rows_and_to_fix(self):
        # Nothing is dropped: every consignment unit in the ledger is in a vendor row or on the to-fix list.
        self.book.pc("Vendor A", ["FAKE-1", "FAKE-TWO"])
        self.book.pc("Vendor B", ["FAKE-2", "FAKE-TWO"])
        for n, item in enumerate(("FAKE-1", "FAKE-2", "FAKE-NOPC", "FAKE-TWO"), 1):
            self.book.move(item, "2026-12-%02d" % n, "OS", -n)
            self.book.issue("2026-12-20", "exchange", [(item, 10 * n)])
        self.ok(self.night(JAN_1))
        counts = self.file("consignment", "2026-12")["counts"]
        self.assertEqual((counts["sold"], counts["issued"], counts["qty"]), (3, 30, 33))
        self.assertEqual(counts["to_fix_units"], 77)
        self.assertEqual(counts["qty"] + counts["to_fix_units"], 110)


class LateTests(NightTestCase):
    def december(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.ok(self.night(JAN_1))

    def test_a_december_document_keyed_in_january_is_late_in_january_only(self):
        self.december()
        frozen = self.path("consignment", "2026-12").read_bytes()
        self.book.move("FAKE-1", "2026-12-31", "IV", -1)
        self.book.issue("2026-12-30", "exchange", [("FAKE-1", 2)])
        self.book.move("FAKE-1", "2027-01-15", "OS", -4)
        self.ok(self.night(FEB_1))
        self.assertEqual(self.path("consignment", "2026-12").read_bytes(), frozen, "a closed month never changes")
        jan = self.file("consignment", "2027-01")
        row = self.one(jan, "FAKE-1")
        self.assertEqual((row["sold"], row["issued"], row["late_sold"], row["late_issued"], row["qty"]), (4, 0, 1, 2, 7))
        self.assertEqual(self.one(jan, "FAKE-1", "late"),
                         {"item": "FAKE-1", "vendor": "Vendor A", "month": "2026-12", "sold": 1, "issued": 2})
        self.ok(self.night(date(2027, 3, 1)))
        self.assertEqual(self.file("consignment", "2027-02")["rows"], [], "a late unit is reported once")

    def test_a_late_change_in_stock_issues_alone_is_told(self):
        self.december()
        self.book.issue("2026-12-30", "exchange", [("FAKE-1", 2)])
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        row = self.one(jan, "FAKE-1")
        self.assertEqual((row["late_sold"], row["late_issued"], row["qty"]), (0, 2, 2))
        self.assertEqual(self.one(jan, "FAKE-1", "late")["issued"], 2)

    def test_a_removed_sale_comes_back_as_minus(self):
        self.december()
        self.book.con.execute("UPDATE dbo.StockDTL SET Qty = -1 WHERE DocType = 'OS'")
        self.ok(self.night(FEB_1))
        row = self.one(self.file("consignment", "2027-01"), "FAKE-1")
        self.assertEqual((row["late_sold"], row["qty"]), (-2, -2))

    def test_months_before_the_first_month_are_never_carried(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-11-20", "IV", -9)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.file("consignment", "2026-12")["rows"], [], "November was reported by hand")
        self.assertFalse(self.path("consignment", "2026-11").exists())
        for _sql, params in self.book.reads:
            for value in params:
                if isinstance(value, date):
                    self.assertGreaterEqual(value, date(2026, 12, 1))

    def test_a_fixed_vendor_gets_the_earlier_units_once(self):
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -3)
        self.ok(self.night(JAN_1))
        self.ok(self.night(FEB_1))
        still = self.one(self.file("consignment", "2027-01"), "FAKE-NOPC", "to_fix")
        self.assertEqual((still["sold"], still["late_sold"], still["qty"]), (0, 3, 3), "listed until it is fixed")
        self.book.pc("Vendor C", ["FAKE-NOPC"])
        self.ok(self.night(date(2027, 3, 1)))
        feb = self.file("consignment", "2027-02")
        self.assertEqual((self.one(feb, "FAKE-NOPC")["late_sold"], feb["to_fix"]), (3, []))
        self.ok(self.night(date(2027, 4, 1)))
        self.assertEqual(self.file("consignment", "2027-03")["rows"], [])

    def test_an_unfixed_unit_stays_listed_and_is_counted_again_every_month(self):
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -3)
        for month in range(1, 8):
            self.ok(self.night(date(2027, month, 1)))
        self.assertEqual(self.one(self.file("consignment", "2027-06"), "FAKE-NOPC", "to_fix")["late_sold"], 3)
        self.book.move("FAKE-NOPC", "2026-12-06", "OS", -1)
        self.ok(self.night(date(2027, 8, 1)))
        self.assertEqual(self.one(self.file("consignment", "2027-07"), "FAKE-NOPC", "to_fix")["late_sold"], 4)

    def test_the_data_guides_way_to_one_months_full_figure(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        for item, units in (("FAKE-1", 5), ("FAKE-NOPC", 3)):
            self.book.move(item, "2026-12-05", "OS", -units)
        self.ok(self.night(JAN_1))
        self.book.move("FAKE-1", "2026-12-30", "IV", -2)
        for month in (2, 3, 4):
            self.ok(self.night(date(2027, month, 1)))
        self.assertEqual(self.full_figure("2026-12", ["2027-01", "2027-02", "2027-03"]), 10)

    def told(self):
        """Units of FAKE-1 told to vendors, all closed months together."""
        months = sorted(p.name[12:19] for p in self.drive.glob("consignment_*.json.gz"))
        return sum(r["qty"] for m in months for r in self.rows(self.file("consignment", m)) if r["item"] == "FAKE-1")

    def test_a_change_to_a_much_older_month_is_never_lost_or_counted_twice(self):
        changes = {
            "re-dated": ("UPDATE dbo.StockDTL SET DocDate = '2027-09-10 00:00:00' WHERE DocKey = 9002", 14, -4, 4),
            "removed": ("DELETE FROM dbo.StockDTL WHERE DocKey = 9002", 10, -4, 0),
            "keyed late": ("INSERT INTO dbo.StockDTL VALUES ('FAKE-1', 'LOC-A', '2026-12-30 00:00:00', 'IV', 9003, -2)", 16, 2, 0),
        }
        for name, (sql, ledger, late, sold) in changes.items():
            with self.subTest(change=name):
                self.setUp()
                self.book.pc("Vendor A", ["FAKE-1"])
                self.book.move("FAKE-1", "2026-12-05", "OS", -10, key=9001)
                self.book.move("FAKE-1", "2026-12-06", "OS", -4, key=9002)
                for month in range(1, 10):
                    self.ok(self.night(date(2027, month, 1)))
                self.assertEqual(self.told(), 14)
                self.book.con.execute(sql)
                self.ok(self.night(date(2027, 10, 1)))
                self.ok(self.night(date(2027, 11, 1)))
                row = self.one(self.file("consignment", "2027-09"), "FAKE-1")
                self.assertEqual((row["sold"], row["late_sold"], self.told()), (sold, late, ledger))
                self.assertEqual(self.file("consignment", "2027-10")["rows"], [], "reported once")

    def test_a_sale_moved_between_two_closed_months_is_shown_though_nothing_more_is_owed(self):
        self.december()
        self.ok(self.night(FEB_1))
        self.book.con.execute("UPDATE dbo.StockDTL SET DocDate = '2027-01-10 00:00:00' WHERE DocType = 'OS'")
        self.ok(self.night(date(2027, 3, 1)))
        feb = self.file("consignment", "2027-02")
        self.assertEqual((feb["rows"], feb["counts"]["qty"]), ([], 0))
        self.assertEqual([(r["item"], r["vendor"], r["month"], r["sold"]) for r in self.rows(feb, "late")],
                         [("FAKE-1", "Vendor A", "2026-12", -3), ("FAKE-1", "Vendor A", "2027-01", 3)])
        self.ok(self.night(date(2027, 4, 1)))
        self.assertEqual(self.file("consignment", "2027-03")["late"], [])

    def test_a_changed_vendor_keeps_reported_units_and_is_listed_once(self):
        self.december()
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignment")
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL")
        self.book.pc("Vendor B", ["FAKE-1"])
        self.book.move("FAKE-1", "2027-01-05", "OS", -1)
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual([(r["vendor"], r["qty"]) for r in self.rows(jan)], [("Vendor B", 1)],
                         "the 3 units already reported to Vendor A are not reported again")
        self.assertEqual(self.one(jan, "FAKE-1", "vendor_changed"),
                         {"item": "FAKE-1", "reported_vendor": "Vendor A", "vendor": "Vendor B", "units": 3})
        self.ok(self.night(date(2027, 3, 1)))
        self.assertEqual(self.file("consignment", "2027-02")["vendor_changed"], [])

    def test_a_reported_item_that_leaves_consignment_is_not_taken_back(self):
        self.december()
        self.items["FAKE-1"] = master("FAKE-1", group="XB")
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL")
        self.ok(self.night(date(2027, 1, 3)))
        self.book.move("FAKE-1", "2027-01-05", "OS", -8)
        self.book.move("FAKE-1", "2026-12-28", "IV", -1)
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual(jan["rows"], [])
        fix = self.one(jan, "FAKE-1", "to_fix")
        self.assertEqual((fix["reason"], fix["sold"], fix["late_sold"]), ("not_consignment", 0, 1))

    def test_a_to_fix_row_clears_when_the_item_was_never_consignment(self):
        # The two fixes the runbook gives: take the item off the wrong PC, or correct its item group.
        wrong_pc = self.book.pc("Vendor A", ["FAKE-XBPC"])
        self.book.move("FAKE-XBPC", "2026-12-05", "OS", -3)
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -2)
        self.ok(self.night(JAN_1))
        self.ok(self.night(FEB_1))
        self.assertEqual([(r["item"], r["reason"], r["qty"]) for r in self.rows(self.file("consignment", "2027-01"), "to_fix")],
                         [("FAKE-NOPC", "no_vendor", 2), ("FAKE-XBPC", "other_group", 3)])
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL WHERE DocKey = ?", (wrong_pc,))
        self.items["FAKE-NOPC"] = master("FAKE-NOPC", group="XB")
        for month in (3, 4):
            self.ok(self.night(date(2027, month, 1)))
        for month in ("2027-02", "2027-03"):
            self.assertEqual(self.file("consignment", month)["to_fix"], [], "no vendor was ever told about them")

    def test_units_not_yet_told_stay_listed_when_a_told_item_leaves_consignment(self):
        # December was told to Vendor A; January was on the list (two vendors) when the item left.
        self.december()
        self.book.pc("Vendor B", ["FAKE-1"])
        self.book.move("FAKE-1", "2027-01-05", "OS", -4)
        self.ok(self.night(FEB_1))
        self.assertEqual(self.one(self.file("consignment", "2027-01"), "FAKE-1", "to_fix")["reason"], "two_vendors")
        self.items["FAKE-1"] = master("FAKE-1", group="XB")
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL")
        self.ok(self.night(date(2027, 2, 3)))
        self.book.move("FAKE-1", "2027-02-05", "OS", -8)
        for month in (3, 4):
            self.ok(self.night(date(2027, month, 1)))
            fix = self.one(self.file("consignment", "2027-%02d" % (month - 1)), "FAKE-1", "to_fix")
            self.assertEqual((fix["reason"], fix["sold"], fix["late_sold"]), ("not_consignment", 0, 4))

    def test_a_told_month_that_went_to_zero_and_came_back_still_counts(self):
        # The item has left consignment: only what a vendor was told keeps its December in the count.
        self.december()
        self.items["FAKE-1"] = master("FAKE-1", group="XB")
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL")
        self.book.con.execute("UPDATE dbo.StockDTL SET Qty = 0")
        self.ok(self.night(FEB_1))
        self.assertEqual(self.one(self.file("consignment", "2027-01"), "FAKE-1", "to_fix")["late_sold"], -3)
        self.book.con.execute("UPDATE dbo.StockDTL SET Qty = -3")
        self.ok(self.night(date(2027, 3, 1)))
        feb = self.file("consignment", "2027-02")
        self.assertEqual((feb["to_fix"], feb["late"]), ([], []), "all 3 units are back, as told")

    def test_an_item_told_as_net_nothing_counts_as_never_told(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.book.move("FAKE-1", "2026-12-06", "CN", 3)
        self.ok(self.night(JAN_1))
        self.book.pc("Vendor B", ["FAKE-1"])
        self.book.move("FAKE-1", "2027-01-05", "OS", -4)
        self.ok(self.night(FEB_1))
        self.items["FAKE-1"] = master("FAKE-1", group="XB")
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL")
        self.ok(self.night(date(2027, 3, 1)))
        self.assertEqual(self.file("consignment", "2027-02")["to_fix"], [])

    def test_a_renamed_code_goes_out_again_with_the_minus_on_the_to_fix_list(self):
        # What the runbook tells purchasing to expect when AutoCount renames an item code.
        self.december()
        self.items["FAKE-NEW"] = master("FAKE-NEW")
        del self.items["FAKE-1"]
        for table in ("StockDTL", "PurchaseConsignmentDTL"):
            self.book.con.execute("UPDATE dbo.%s SET ItemCode = 'FAKE-NEW' WHERE ItemCode = 'FAKE-1'" % table)
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual(self.one(jan, "FAKE-NEW")["late_sold"], 3)
        fix = self.one(jan, "FAKE-1", "to_fix")
        self.assertEqual((fix["reason"], fix["late_sold"]), ("not_consignment", -3))

    def test_a_correction_after_a_vendor_change_goes_to_the_new_vendor(self):
        self.december()
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL")
        self.book.pc("Vendor B", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-30", "CN", 1)
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual(self.one(jan, "FAKE-1", "late"),
                         {"item": "FAKE-1", "vendor": "Vendor B", "month": "2026-12", "sold": -1, "issued": 0})
        self.assertEqual(self.one(jan, "FAKE-1", "vendor_changed")["reported_vendor"], "Vendor A")


class StatusChangeTests(NightTestCase):
    """An item that becomes consignment, or stops being it. The nights in between are what tell the days apart."""

    def become(self, item="FAKE-XB", vendor="Vendor A"):
        self.items[item] = master(item)
        return self.book.pc(vendor, [item])

    def leave(self, item="FAKE-1"):
        self.items[item] = master(item, group="XB")
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL WHERE ItemCode = ?", (item,))

    def own_stock(self, payload):
        return [(r["item"], r["vendor"], r["month"], r["sold"], r["issued"]) for r in self.rows(payload, "own_stock")]

    def test_own_stock_sold_earlier_in_the_month_is_not_told_to_the_vendor(self):
        self.book.move("FAKE-XB", "2026-12-05", "OS", -5)
        self.book.issue("2026-12-06", "exchange", [("FAKE-XB", 2)])
        self.ok(self.night(date(2026, 12, 14)))
        self.become()
        self.ok(self.night(date(2026, 12, 15)))
        self.book.move("FAKE-XB", "2026-12-15", "OS", -1)
        self.ok(self.night(JAN_1))
        dec = self.file("consignment", "2026-12")
        row = self.one(dec, "FAKE-XB")
        self.assertEqual((row["vendor"], row["sold"], row["issued"], row["qty"]), ("Vendor A", 1, 0, 1))
        self.assertEqual(self.own_stock(dec), [("FAKE-XB", "Vendor A", "2026-12", 5, 2)])
        self.assertEqual((dec["counts"]["own_stock_units"], dec["item_status_from"]), (7, "2026-12-14"))
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual((jan["rows"], jan["to_fix"], jan["late"], jan["own_stock"]), ([], [], [], []), "listed once")

    def test_own_stock_of_closed_months_is_not_sent_as_late_units(self):
        for month in (12, 1):
            self.book.move("FAKE-XB", "%d-%02d-05" % (2026 if month == 12 else 2027, month), "OS", -month)
        self.ok(self.night(JAN_1))
        self.ok(self.night(FEB_1))
        self.become()
        self.ok(self.night(date(2027, 2, 10)))
        self.book.move("FAKE-XB", "2027-02-11", "OS", -4)
        self.ok(self.night(date(2027, 3, 1)))
        feb = self.file("consignment", "2027-02")
        row = self.one(feb, "FAKE-XB")
        self.assertEqual((row["sold"], row["late_sold"], row["qty"]), (4, 0, 4))
        self.assertEqual(self.own_stock(feb), [("FAKE-XB", "Vendor A", "2026-12", 12, 0),
                                               ("FAKE-XB", "Vendor A", "2027-01", 1, 0)])
        self.book.move("FAKE-XB", "2026-12-20", "IV", -3)
        self.ok(self.night(date(2027, 4, 1)))
        mar = self.file("consignment", "2027-03")
        self.assertEqual((mar["rows"], self.own_stock(mar)), ([], [("FAKE-XB", "Vendor A", "2026-12", 3, 0)]),
                         "a late own-stock sale is shown, not sent")

    def test_an_item_new_in_autocount_was_never_own_stock(self):
        # Its first sale can be dated before the day the item code was made.
        self.ok(self.night(date(2026, 12, 10)))
        self.items["FAKE-NEW"] = master("FAKE-NEW")
        self.book.pc("Vendor A", ["FAKE-NEW"])
        self.book.move("FAKE-NEW", "2026-12-08", "IV", -2)
        self.ok(self.night(JAN_1))
        dec = self.file("consignment", "2026-12")
        self.assertEqual((self.one(dec, "FAKE-NEW")["sold"], dec["own_stock"]), (2, []))

    def test_fixing_the_group_or_vendor_of_a_consignment_item_keeps_its_earlier_units(self):
        self.book.pc("Vendor A", ["FAKE-XBPC"])
        for item in ("FAKE-XBPC", "FAKE-NOPC"):
            self.book.move(item, "2026-12-05", "OS", -3)
        self.ok(self.night(date(2026, 12, 10)))
        self.items["FAKE-XBPC"] = master("FAKE-XBPC")
        self.book.pc("Vendor B", ["FAKE-NOPC"])
        self.ok(self.night(JAN_1))
        dec = self.file("consignment", "2026-12")
        self.assertEqual([(r["item"], r["qty"]) for r in self.rows(dec)], [("FAKE-XBPC", 3), ("FAKE-NOPC", 3)])
        self.assertEqual(dec["own_stock"], [])

    def test_units_of_the_month_an_item_leaves_consignment_are_in_its_file(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -4)
        self.ok(self.night(date(2026, 12, 10)))
        self.leave()
        self.ok(self.night(date(2026, 12, 15)))
        self.book.move("FAKE-1", "2026-12-20", "OS", -9)
        self.ok(self.night(JAN_1))
        fix = self.one(self.file("consignment", "2026-12"), "FAKE-1", "to_fix")
        self.assertEqual((fix["reason"], fix["sold"], fix["qty"]), ("not_consignment", 4, 4))
        self.ok(self.night(FEB_1))
        self.assertEqual(self.file("consignment", "2027-01")["to_fix"], [], "listed once: no vendor was told")

    def test_units_of_the_leaving_month_stay_listed_when_a_vendor_was_told_before(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3, key=9001)
        self.ok(self.night(JAN_1))
        self.book.move("FAKE-1", "2027-01-05", "OS", -4)
        self.leave()
        self.ok(self.night(date(2027, 1, 10)))
        self.book.move("FAKE-1", "2027-01-20", "OS", -8)
        self.ok(self.night(FEB_1))
        fix = self.one(self.file("consignment", "2027-01"), "FAKE-1", "to_fix")
        self.assertEqual((fix["reason"], fix["sold"], fix["late_sold"]), ("not_consignment", 4, 0))
        # The December sale is re-dated to a January day the item was still consignment: a minus and a plus.
        self.book.con.execute("UPDATE dbo.StockDTL SET DocDate = '2027-01-06 00:00:00' WHERE DocKey = 9001")
        self.ok(self.night(date(2027, 3, 1)))
        feb = self.file("consignment", "2027-02")
        self.assertEqual([(r["month"], r["sold"]) for r in self.rows(feb, "late")], [("2026-12", -3), ("2027-01", 7)])

    def test_the_data_guides_way_to_a_full_figure_counts_items_that_left_once(self):
        # FAKE-2 leaves with no vendor ever told: only December's file has its units. FAKE-3 leaves after a
        # vendor was told about it: every later file repeats its January units.
        self.items["FAKE-3"] = master("FAKE-3")
        self.book.pc("Vendor A", ["FAKE-1", "FAKE-2", "FAKE-3"])
        for item, units in (("FAKE-1", 2), ("FAKE-2", 4), ("FAKE-3", 1)):
            self.book.move(item, "2026-12-05", "OS", -units)
        self.ok(self.night(date(2026, 12, 10)))
        self.leave("FAKE-2")
        self.ok(self.night(JAN_1))
        self.book.move("FAKE-3", "2027-01-05", "OS", -6)
        self.ok(self.night(date(2027, 1, 10)))
        self.leave("FAKE-3")
        for month in (2, 3, 4):
            self.ok(self.night(date(2027, month, 1)))
        self.assertEqual(self.full_figure("2026-12", ["2027-01", "2027-02", "2027-03"]), 7)
        self.assertEqual(self.full_figure("2027-01", ["2027-02", "2027-03"]), 6)

    def test_an_item_that_leaves_and_comes_back_keeps_its_told_units(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.ok(self.night(JAN_1))
        self.leave()
        self.ok(self.night(date(2027, 1, 10)))
        self.book.move("FAKE-1", "2027-01-12", "OS", -2)
        self.become("FAKE-1")
        self.ok(self.night(date(2027, 1, 15)))
        self.book.move("FAKE-1", "2027-01-16", "OS", -1)
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        row = self.one(jan, "FAKE-1")
        self.assertEqual((row["sold"], row["late_sold"]), (1, 0))
        self.assertEqual(self.own_stock(jan), [("FAKE-1", "Vendor A", "2027-01", 2, 0)])

    def test_listed_own_stock_is_not_taken_back_or_listed_again_when_the_item_leaves_and_returns(self):
        self.book.move("FAKE-XB", "2026-12-05", "OS", -5)
        self.ok(self.night(date(2026, 12, 14)))
        self.become()
        self.ok(self.night(JAN_1))
        self.assertEqual(self.own_stock(self.file("consignment", "2026-12")), [("FAKE-XB", "Vendor A", "2026-12", 5, 0)])
        self.leave("FAKE-XB")
        self.ok(self.night(FEB_1))
        self.become()
        self.ok(self.night(date(2027, 3, 1)))
        for month in ("2027-01", "2027-02"):
            self.assertEqual(self.file("consignment", month)["own_stock"], [], month)

    def test_a_change_undone_the_same_day_leaves_no_trace(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.ok(self.night(date(2026, 12, 9)))
        before = (self.archive / cm.STATUS_NAME).read_bytes()
        self.leave()
        self.ok(self.night(date(2026, 12, 10)))
        self.become("FAKE-1")
        self.ok(self.night(date(2026, 12, 10)))
        self.assertEqual((self.archive / cm.STATUS_NAME).read_bytes(), before)

    def test_a_change_first_seen_by_a_daytime_run_counts_from_the_next_day(self):
        # The night failed and the run at 15:00 is the first to see the change: that morning's sales were own stock.
        for at, told, own in (("15:00", 1, 6), ("06:00", 1, 6), ("05:59", 7, 0), ("00:05", 7, 0)):
            with self.subTest(at=at):
                self.setUp()
                self.ok(self.night(date(2026, 12, 14)))
                self.book.move("FAKE-XB", "2026-12-15", "OS", -6)
                self.become()
                self.ok(self.night(date(2026, 12, 15), at=at))
                self.book.move("FAKE-XB", "2026-12-16", "OS", -1)
                self.ok(self.night(JAN_1))
                dec = self.file("consignment", "2026-12")
                self.assertEqual((self.one(dec, "FAKE-XB")["sold"], dec["counts"]["own_stock_units"]), (told, own))
                self.assertEqual(dec["item_status_from"], "2026-12-14")

    def test_an_item_a_daytime_run_first_sees_as_left_keeps_that_mornings_units_listed(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.ok(self.night(date(2026, 12, 14)))
        self.book.move("FAKE-1", "2026-12-15", "OS", -4)
        self.leave()
        self.ok(self.night(date(2026, 12, 15), at="15:00"))
        self.book.move("FAKE-1", "2026-12-16", "OS", -9)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.one(self.file("consignment", "2026-12"), "FAKE-1", "to_fix")["sold"], 4)

    def test_a_change_undone_before_it_counts_leaves_no_trace(self):
        self.ok(self.night(date(2026, 12, 9)))
        before = (self.archive / cm.STATUS_NAME).read_bytes()
        self.become()
        self.ok(self.night(date(2026, 12, 10), at="15:00"))
        self.assertNotEqual((self.archive / cm.STATUS_NAME).read_bytes(), before)
        self.leave("FAKE-XB")
        self.ok(self.night(date(2026, 12, 11)))
        self.assertEqual((self.archive / cm.STATUS_NAME).read_bytes(), before)

    def late_then_left(self):
        """FAKE-1 sells 5 on consignment in December, keyed on 5 January. It leaves on 10 January, no vendor told."""
        self.book.pc("Vendor A", ["FAKE-1"])
        self.ok(self.night(JAN_1))
        self.book.move("FAKE-1", "2026-12-28", "OS", -5)
        self.leave()
        self.ok(self.night(date(2027, 1, 11)))

    def test_units_keyed_late_for_an_item_that_left_are_listed_once(self):
        self.late_then_left()
        self.book.move("FAKE-1", "2027-01-20", "OS", -9)
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        fix = self.one(jan, "FAKE-1", "to_fix")
        self.assertEqual((fix["reason"], fix["sold"], fix["late_sold"], fix["qty"], fix["reported_vendor"]),
                         ("not_consignment", 0, 5, 5, None))
        self.assertEqual(self.one(jan, "FAKE-1", "late"),
                         {"item": "FAKE-1", "vendor": None, "month": "2026-12", "sold": 5, "issued": 0})
        self.ok(self.night(date(2027, 3, 1)))
        feb = self.file("consignment", "2027-02")
        self.assertEqual((feb["to_fix"], feb["late"]), ([], []), "listed once: no vendor was told")
        # Keyed even later, long after it left: only the new units.
        self.book.issue("2026-12-29", "exchange", [("FAKE-1", 2)])
        self.ok(self.night(date(2027, 4, 1)))
        fix = self.one(self.file("consignment", "2027-03"), "FAKE-1", "to_fix")
        self.assertEqual((fix["late_sold"], fix["late_issued"]), (0, 2))
        self.ok(self.night(date(2027, 5, 1)))
        self.assertEqual(self.file("consignment", "2027-04")["to_fix"], [])

    def test_an_item_that_left_before_the_close_with_no_units_lists_late_ones(self):
        # The closed month's record has nothing about it: that must read as "nothing listed yet".
        self.book.pc("Vendor A", ["FAKE-1"])
        self.ok(self.night(date(2026, 12, 10)))
        self.leave()
        self.ok(self.night(JAN_1))
        self.book.move("FAKE-1", "2026-12-08", "OS", -5)
        self.ok(self.night(FEB_1))
        self.assertEqual(self.one(self.file("consignment", "2027-01"), "FAKE-1", "to_fix")["late_sold"], 5)

    def test_a_listed_sale_that_became_a_stock_issue_is_not_listed_again(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -5, key=9001)
        self.ok(self.night(date(2026, 12, 10)))
        self.leave()
        self.ok(self.night(JAN_1))
        self.book.con.execute("UPDATE dbo.StockDTL SET Qty = -3 WHERE DocKey = 9001")
        self.book.issue("2026-12-05", "exchange", [("FAKE-1", 2)])
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual((jan["to_fix"], jan["late"]), ([], []))

    def test_only_units_never_listed_come_up_when_an_item_on_the_to_fix_list_leaves(self):
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -3, key=9001)
        self.ok(self.night(JAN_1))
        self.leave("FAKE-NOPC")
        self.book.move("FAKE-NOPC", "2026-12-28", "OS", -2)
        self.ok(self.night(FEB_1))
        self.assertEqual(self.one(self.file("consignment", "2027-01"), "FAKE-NOPC", "to_fix")["late_sold"], 2)
        # A sale taken out and keyed again later is not news: December's list already had it.
        self.book.con.execute("UPDATE dbo.StockDTL SET Qty = 0 WHERE DocKey = 9001")
        self.ok(self.night(date(2027, 3, 1)))
        self.book.con.execute("UPDATE dbo.StockDTL SET Qty = -3 WHERE DocKey = 9001")
        self.ok(self.night(date(2027, 4, 1)))
        for month in ("2027-02", "2027-03"):
            self.assertEqual(self.file("consignment", month)["to_fix"], [], month)

    def test_a_listed_return_removed_after_the_item_left_comes_up_as_units(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.ok(self.night(date(2026, 12, 9)))
        self.book.move("FAKE-1", "2026-12-05", "CN", 5)
        self.leave()
        self.ok(self.night(JAN_1))
        self.assertEqual(self.one(self.file("consignment", "2026-12"), "FAKE-1", "to_fix")["qty"], -5)
        self.book.con.execute("DELETE FROM dbo.StockDTL")
        self.ok(self.night(FEB_1))
        self.assertEqual(self.one(self.file("consignment", "2027-01"), "FAKE-1", "to_fix")["late_sold"], 5)

    def test_a_month_closed_by_the_code_before_lists_nothing_twice(self):
        # That code kept no units of an item that had left before the close in its record.
        self.book.pc("Vendor A", ["FAKE-1", "FAKE-2"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -4)
        self.ok(self.night(date(2026, 12, 10)))
        self.leave("FAKE-1")
        self.ok(self.night(JAN_1))
        self.assertEqual(self.one(self.file("consignment", "2026-12"), "FAKE-1", "to_fix")["qty"], 4)
        path = self.archive / cm.RECORD_DIR / "2026-12.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record.pop("left_items_counted", None)
        record["counted"]["2026-12"].pop("FAKE-1", None)
        path.write_text(json.dumps(record), encoding="utf-8")
        self.book.move("FAKE-2", "2026-12-28", "OS", -5)
        self.leave("FAKE-2")
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual([(r["item"], r["late_sold"]) for r in self.rows(jan, "to_fix")], [("FAKE-2", 5)],
                         "FAKE-1 is in December's file already; FAKE-2 was never listed")
        self.ok(self.night(date(2027, 3, 1)))
        self.assertEqual(self.file("consignment", "2027-02")["to_fix"], [])

    def test_an_item_that_left_names_the_vendor_last_told(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -1)
        self.ok(self.night(JAN_1))
        self.assertIsNone(self.one(self.file("consignment", "2026-12"), "FAKE-NOPC", "to_fix")["reported_vendor"])
        self.book.con.execute("DELETE FROM dbo.PurchaseConsignmentDTL")
        self.book.pc("Vendor B", ["FAKE-1"])
        self.book.move("FAKE-1", "2027-01-05", "OS", -1)
        self.ok(self.night(FEB_1))
        self.leave()
        self.book.move("FAKE-1", "2026-12-30", "CN", 3)
        self.ok(self.night(date(2027, 3, 1)))
        feb = self.file("consignment", "2027-02")
        fix = self.one(feb, "FAKE-1", "to_fix")
        self.assertEqual((fix["reason"], fix["late_sold"], fix["reported_vendor"]), ("not_consignment", -3, "Vendor B"))

    def test_the_vendor_is_named_when_what_it_was_told_cancels_out(self):
        # +4 for December and -4 for January in one file: no row for the item, but the vendor was told of both.
        self.book.pc("Vendor A", ["FAKE-1"])
        self.ok(self.night(JAN_1))
        self.ok(self.night(FEB_1))
        self.book.move("FAKE-1", "2026-12-30", "OS", -4)
        self.book.move("FAKE-1", "2027-01-30", "CN", 4)
        self.ok(self.night(date(2027, 3, 1)))
        self.assertEqual(self.file("consignment", "2027-02")["rows"], [])
        self.leave()
        self.book.move("FAKE-1", "2026-12-31", "CN", 1)
        self.ok(self.night(date(2027, 4, 1)))
        fix = self.one(self.file("consignment", "2027-03"), "FAKE-1", "to_fix")
        self.assertEqual((fix["late_sold"], fix["reported_vendor"]), (-1, "Vendor A"))

    def test_the_vendor_is_named_when_all_it_was_told_was_cancelled_before_the_item_left(self):
        # Told 5 for December, then -5 in January: nothing is left of it in the count, but the vendor was told.
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -5, key=9001)
        self.ok(self.night(JAN_1))
        self.book.con.execute("DELETE FROM dbo.StockDTL WHERE DocKey = 9001")
        self.ok(self.night(FEB_1))
        self.assertEqual(self.one(self.file("consignment", "2027-01"), "FAKE-1")["late_sold"], -5)
        self.leave()
        self.book.move("FAKE-1", "2026-12-28", "OS", -3)
        later = ["2027-01"]
        for month in (3, 4):  # Like every item a vendor was told about, it stays on the list.
            self.ok(self.night(date(2027, month, 1)))
            later.append("2027-%02d" % (month - 1))
            fix = self.one(self.file("consignment", later[-1]), "FAKE-1", "to_fix")
            self.assertEqual((fix["reason"], fix["late_sold"], fix["reported_vendor"]), ("not_consignment", 3, "Vendor A"))
            self.assertEqual(self.full_figure("2026-12", later), 3)

    def test_a_vendor_told_about_no_units_is_not_named(self):
        # Only a stock adjustment in December: a row with 0 units, so nothing was told.
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "SA", -2)
        self.ok(self.night(JAN_1))
        self.book.move("FAKE-1", "2027-01-05", "OS", -1)
        self.leave()
        self.ok(self.night(date(2027, 1, 10)))
        self.ok(self.night(FEB_1))
        self.assertIsNone(self.one(self.file("consignment", "2027-01"), "FAKE-1", "to_fix")["reported_vendor"])

    def test_the_data_guides_way_does_not_take_a_row_with_0_units_as_counted(self):
        # Only a stock adjustment in December, so December's file has a row with 0 units. The item leaves, and 3 units
        # for December are keyed late: January's file lists them once, with no vendor.
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "SA", -2)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.full_figure("2026-12", []), 0)
        self.leave()
        self.book.move("FAKE-1", "2026-12-28", "OS", -3)
        later = []
        for month in (2, 3):
            self.ok(self.night(date(2027, month, 1)))
            later.append("2027-%02d" % (month - 1))
            self.assertEqual(self.full_figure("2026-12", later), 3)

    def test_the_data_guides_way_counts_an_item_that_was_on_the_list_and_left_later(self):
        # FAKE-NOPC: 4 units on December's list for another reason, 1 more keyed while it is still there, 2 more
        # keyed after it left in February. No vendor was ever told, so the newest file does not hold them.
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -2)
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -4)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.full_figure("2026-12", []), 6)
        self.book.move("FAKE-NOPC", "2026-12-30", "OS", -1)
        self.ok(self.night(FEB_1))
        self.assertEqual(self.full_figure("2026-12", ["2027-01"]), 7)
        self.leave("FAKE-NOPC")
        self.book.move("FAKE-NOPC", "2026-12-31", "OS", -2)
        for month, later in ((3, ["2027-01", "2027-02"]), (4, ["2027-01", "2027-02", "2027-03"])):
            self.ok(self.night(date(2027, month, 1)))
            self.assertEqual(self.full_figure("2026-12", later), 9)

    def test_the_data_guides_way_leaves_out_an_item_still_on_consignment_with_no_units_left(self):
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -3, key=9001)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.full_figure("2026-12", []), 3)
        self.book.con.execute("DELETE FROM dbo.StockDTL WHERE DocKey = 9001")
        self.ok(self.night(FEB_1))
        self.assertEqual(self.full_figure("2026-12", ["2027-01"]), 0)

    def test_the_data_guides_way_counts_an_item_that_left_came_back_and_left_again_once(self):
        # December lists it as left, January as having no vendor, then it leaves again: the same 4 units.
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -4)
        self.ok(self.night(date(2026, 12, 10)))
        self.leave("FAKE-NOPC")
        self.ok(self.night(JAN_1))
        self.items["FAKE-NOPC"] = master("FAKE-NOPC")
        self.ok(self.night(FEB_1))
        self.assertEqual([self.one(self.file("consignment", m), "FAKE-NOPC", "to_fix")["reason"]
                          for m in ("2026-12", "2027-01")], ["not_consignment", "no_vendor"])
        self.assertEqual(self.full_figure("2026-12", ["2027-01"]), 4)
        self.leave("FAKE-NOPC")
        self.ok(self.night(date(2027, 3, 1)))
        self.assertEqual(self.full_figure("2026-12", ["2027-01", "2027-02"]), 4)

    def test_the_data_guides_way_between_two_closes_counts_an_item_put_back(self):
        # It left by mistake with 4 units on December's list, and is put back in January: with no vendor, or with one.
        for item in ("FAKE-NOPC", "FAKE-2"):
            self.book.move(item, "2026-12-05", "OS", -4)
        self.ok(self.night(date(2026, 12, 10)))
        for item in ("FAKE-NOPC", "FAKE-2"):
            self.leave(item)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.full_figure("2026-12", [], self.mtd[0]), 8, "still off")
        self.items["FAKE-NOPC"] = master("FAKE-NOPC")
        self.become("FAKE-2")
        self.ok(self.night(date(2027, 1, 11)))
        self.assertEqual(self.full_figure("2026-12", [], self.mtd[0]), 8, "put back, January not closed yet")
        self.ok(self.night(FEB_1))
        self.assertEqual(self.full_figure("2026-12", ["2027-01"]), 8)
        self.assertEqual(self.full_figure("2026-12", ["2027-01"], self.mtd[0]), 8)

    def test_a_late_return_is_not_taken_off_twice_when_an_item_left_with_no_vendor_told(self):
        # What the runbook says: settle AutoCount's figure for the month less what was already settled.
        self.book.move("FAKE-NOPC", "2026-12-05", "OS", -5)
        self.ok(self.night(date(2026, 12, 10)))
        self.leave("FAKE-NOPC")
        self.ok(self.night(JAN_1))
        settled = self.one(self.file("consignment", "2026-12"), "FAKE-NOPC", "to_fix")["qty"]
        self.book.move("FAKE-NOPC", "2026-12-06", "CN", 2)
        self.book.move("FAKE-NOPC", "2026-12-07", "OS", -5)
        self.ok(self.night(FEB_1))
        in_autocount = -self.book.con.execute("SELECT SUM(Qty) FROM dbo.StockDTL WHERE ItemCode = 'FAKE-NOPC'").fetchone()[0]
        self.assertEqual((settled, in_autocount), (5, 8))
        self.assertEqual(self.one(self.file("consignment", "2027-01"), "FAKE-NOPC", "to_fix")["late_sold"],
                         in_autocount - settled, "the return is in it already")

    def test_a_listed_own_stock_sale_removed_later_shows_as_a_minus(self):
        self.book.move("FAKE-XB", "2026-12-05", "OS", -5, key=9001)
        self.book.move("FAKE-XB", "2026-12-06", "OS", -1)
        self.ok(self.night(date(2026, 12, 14)))
        self.become()
        self.ok(self.night(JAN_1))
        self.assertEqual(self.own_stock(self.file("consignment", "2026-12")), [("FAKE-XB", "Vendor A", "2026-12", 6, 0)])
        self.book.con.execute("DELETE FROM dbo.StockDTL")
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual((self.own_stock(jan), jan["counts"]["own_stock_units"], jan["rows"]),
                         ([("FAKE-XB", "Vendor A", "2026-12", -6, 0)], -6, []))

    def test_a_group_added_after_a_close_sends_no_earlier_units(self):
        # What the runbook says about changing `groups`.
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-XB", "2026-12-05", "OS", -5)
        self.ok(self.night(JAN_1))
        self.book.move("FAKE-XB", "2027-01-20", "OS", -1)
        both = cfg(groups=["CSGN", "XB"])
        self.ok(self.night(date(2027, 1, 15), both))
        self.ok(self.night(FEB_1, both))
        jan = self.file("consignment", "2027-01")
        fix = self.one(jan, "FAKE-XB", "to_fix")
        self.assertEqual((fix["reason"], fix["sold"], fix["late_sold"]), ("no_vendor", 1, 0))
        self.assertEqual(self.own_stock(jan), [("FAKE-XB", None, "2026-12", 5, 0)])

    def test_a_group_change_keeps_an_item_on_a_purchase_consignment_as_consignment(self):
        # What the runbook says about changing `groups`: only items on no Purchase Consignment change status.
        self.book.pc("Vendor A", ["FAKE-XBPC"])
        both = cfg(groups=["CSGN", "XB"])
        self.book.move("FAKE-XBPC", "2026-12-05", "OS", -3)
        self.ok(self.night(date(2026, 12, 10), both))
        self.ok(self.night(JAN_1))
        dec = self.file("consignment", "2026-12")
        fix = self.one(dec, "FAKE-XBPC", "to_fix")
        self.assertEqual((fix["reason"], fix["sold"], dec["own_stock"]), ("other_group", 3, []), "group removed")
        self.ok(self.night(FEB_1, both))
        jan = self.file("consignment", "2027-01")
        row = self.one(jan, "FAKE-XBPC")
        self.assertEqual((row["vendor"], row["late_sold"], jan["own_stock"]), ("Vendor A", 3, []), "group added")

    def test_own_stock_renamed_and_made_consignment_goes_out_unless_a_build_ran_in_between(self):
        # What the runbook warns about: the builds see a new code, and nobody noted it as own stock.
        for old, new, build_between, sold in (("FAKE-XB", "FAKE-N1", False, 5), ("FAKE-XBPC", "FAKE-N2", True, 0)):
            self.book.move(old, "2026-12-05", "OS", -5)
            self.ok(self.night(date(2026, 12, 10)))
            self.book.con.execute("UPDATE dbo.StockDTL SET ItemCode = ? WHERE ItemCode = ?", (new, old))
            self.items[new] = dict(self.items.pop(old), ItemCode=new)
            if build_between:
                self.ok(self.night(date(2026, 12, 11)))
            self.become(new)
            self.ok(self.night(date(2026, 12, 12)))
            told = [r["sold"] for r in self.rows(self.mtd[0]) if r["item"] == new]
            self.assertEqual(sum(told), sold, new)

    def test_tracking_that_starts_after_a_close_keeps_what_a_vendor_was_told(self):
        # A month closed by the code before the status file existed: no file, and a record that names none.
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.ok(self.night(JAN_1))
        (self.archive / cm.STATUS_NAME).unlink()
        path = self.archive / cm.RECORD_DIR / "2026-12.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        del record["item_status_from"], record["own_stock"]
        path.write_text(json.dumps(record), encoding="utf-8")
        self.leave()
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual((jan["to_fix"], jan["late"]), ([], []), "the 3 told units are not taken back")

    def test_a_lost_or_damaged_status_file_stops_the_build(self):
        self.ok(self.night(JAN_1))
        path = self.archive / cm.STATUS_NAME
        kept = path.read_bytes()
        for damage in (path.unlink, lambda: path.write_text("{", encoding="utf-8"),
                       lambda: path.write_text(json.dumps({"schema": "other"}), encoding="utf-8")):
            damage()
            result = self.night(FEB_1)
            self.assertEqual(result.block["failure_class"], cm.FAILURE_STATUS)
            self.assertEqual((result.entries, result.files), ([], []))
            self.assertFalse(self.path("consignment", "2027-01").exists())
            path.write_bytes(kept)
        self.ok(self.night(FEB_1))

    def test_a_status_file_started_again_after_a_loss_is_never_accepted(self):
        self.book.move("FAKE-XB", "2026-12-05", "OS", -5)
        self.ok(self.night(date(2026, 12, 14)))
        self.become()
        self.ok(self.night(JAN_1))
        status, record = self.archive / cm.STATUS_NAME, self.archive / cm.RECORD_DIR / "2026-12.json"
        kept, closed = status.read_bytes(), record.read_bytes()
        shutil.rmtree(self.archive)
        self.archive.mkdir()
        # The whole archive is gone: the run stops, but it has already started a new status file.
        self.assertEqual(self.night(date(2027, 1, 2)).block["failure_class"], cm.FAILURE_RECORD)
        self.assertNotEqual(status.read_bytes(), kept)
        record.parent.mkdir()
        record.write_bytes(closed)
        result = self.night(FEB_1)
        self.assertEqual(result.block["status"], "failed", "only the records were restored")
        self.assertEqual(result.block["failure_class"], cm.FAILURE_STATUS)
        self.assertFalse(self.path("consignment", "2027-01").exists())
        status.write_bytes(kept)
        self.ok(self.night(FEB_1))
        jan = self.file("consignment", "2027-01")
        self.assertEqual((jan["rows"], jan["late"], jan["own_stock"]), ([], [], []), "the 5 own-stock units stay held back")


class FrozenMonthTests(NightTestCase):
    def setUp(self):
        super().setUp()
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)

    def snapshot(self):
        return {p.relative_to(self.archive.parent).as_posix(): p.read_bytes()
                for p in self.archive.parent.rglob("*") if p.is_file()}

    def test_a_second_build_of_the_same_month_changes_nothing(self):
        self.ok(self.night(JAN_1))
        before = self.snapshot()
        self.book.move("FAKE-1", "2026-12-31", "IV", -1)
        self.ok(self.night(JAN_1))
        self.ok(self.night(date(2027, 1, 2)))
        self.assertEqual(self.snapshot(), before)

    def test_the_record_stays_on_the_server(self):
        self.ok(self.night(JAN_1))
        self.assertTrue((self.archive / cm.RECORD_DIR / "2026-12.json").exists())
        self.assertTrue((self.archive / cm.STATUS_NAME).exists())
        self.assertEqual(sorted(p.name for p in self.drive.rglob("*")),
                         ["consignment_2026-12.json.gz", "stock_issues_2026-12.json.gz"])

    def test_missed_months_are_built_in_order(self):
        self.book.move("FAKE-1", "2027-01-05", "OS", -1)
        result = self.ok(self.night(date(2027, 3, 4)))
        self.assertEqual(result.block["closed_months"], ["2026-12", "2027-01", "2027-02"])
        self.assertEqual([self.file("consignment", m)["counts"]["qty"] for m in result.block["closed_months"]], [3, 1, 0])

    def test_the_runbook_redo_builds_the_newest_month_again(self):
        self.ok(self.night(FEB_1))
        december = self.path("consignment", "2026-12").read_bytes()
        self.book.move("FAKE-1", "2027-01-05", "OS", -5)
        for path in [self.archive / cm.RECORD_DIR / "2027-01.json"] + [
                self.path(kind, "2027-01", root) for kind in ("consignment", "stock_issues")
                for root in (self.archive, self.drive)]:
            path.unlink()
        self.ok(self.night(date(2027, 2, 2)))
        self.assertEqual(self.file("consignment", "2027-01")["counts"]["qty"], 5)
        self.assertEqual(self.path("consignment", "2026-12").read_bytes(), december)

    def test_a_missing_or_damaged_drive_copy_is_put_back_from_the_archive(self):
        self.ok(self.night(JAN_1))
        good = self.path("consignment", "2026-12").read_bytes()
        self.path("consignment", "2026-12").write_bytes(good[:20])
        self.path("stock_issues", "2026-12").unlink()
        self.ok(self.night(date(2027, 1, 2)))
        self.assertEqual(self.path("consignment", "2026-12").read_bytes(), good)
        self.assertTrue(self.path("stock_issues", "2026-12").exists())

    def test_both_copies_of_a_closed_file_gone_is_a_failure(self):
        self.ok(self.night(JAN_1))
        for root in (self.archive, self.drive):
            self.path("consignment", "2026-12", root).unlink()
        result = self.night(date(2027, 1, 2))
        self.assertEqual((result.block["status"], result.block["failure_class"]), ("failed", cm.FAILURE_PUBLISH))
        self.assertEqual((result.entries, result.files, result.block["closed_months"]), ([], [], []))
        self.assertFalse(self.path("consignment", "2026-12").exists(), "never counted again under the same name")

    def test_a_lost_record_never_rewrites_a_published_month(self):
        self.ok(self.night(JAN_1))
        (self.archive / cm.RECORD_DIR / "2026-12.json").unlink()
        before = self.snapshot()
        self.book.move("FAKE-1", "2026-12-31", "IV", -1)
        result = self.night(date(2027, 1, 2))
        self.assertEqual((result.block["status"], result.block["failure_class"]), ("failed", cm.FAILURE_RECORD))
        self.assertEqual((result.entries, result.files), ([], []))
        self.assertEqual(self.snapshot(), before)

    def test_an_unreadable_record_or_a_gap_stops_the_build(self):
        self.ok(self.night(FEB_1))
        folder = self.archive / cm.RECORD_DIR
        kept = (folder / "2026-12.json").read_bytes()
        for damage in (lambda: (folder / "2026-12.json").unlink(),
                       lambda: (folder / "2026-12.json").write_text("{", encoding="utf-8"),
                       lambda: (folder / "2026-12.json").write_text(json.dumps({"schema": "other"}), encoding="utf-8")):
            damage()
            self.assertEqual(self.night(date(2027, 2, 2)).block["failure_class"], cm.FAILURE_RECORD)
            (folder / "2026-12.json").write_bytes(kept)
        self.ok(self.night(date(2027, 2, 2)))

    def test_a_crash_before_the_record_is_retried(self):
        store = self.store()
        with mock.patch.object(hourly, "replace_atomic", side_effect=OSError("disk")):
            result = self.night(JAN_1)
        self.assertEqual(result.block["failure_class"], cm.FAILURE_PUBLISH)
        self.assertEqual(list(self.drive.iterdir()), [], "nothing reaches Drive before the record is kept")
        self.assertEqual(store.closed_months(), [])
        self.ok(self.night(JAN_1))
        self.assertEqual(self.file("consignment", "2026-12")["counts"]["qty"], 3)

    def test_a_failed_drive_copy_is_reported_and_the_next_run_delivers_the_same_bytes(self):
        real = hourly.copy_bytes_exclusive

        def bad(path, data):
            if Path(path).parent == self.drive:
                raise PermissionError("held")
            real(path, data)

        with mock.patch.object(hourly, "copy_bytes_exclusive", side_effect=bad):
            result = self.night(JAN_1)
        self.assertEqual((result.block["failure_class"], result.files), (cm.FAILURE_PUBLISH, []))
        archived = self.path("consignment", "2026-12", self.archive).read_bytes()
        self.book.move("FAKE-1", "2026-12-31", "IV", -1)
        self.ok(self.night(JAN_1))
        self.assertEqual(self.path("consignment", "2026-12").read_bytes(), archived)

    def test_a_failed_read_still_lists_the_closed_months(self):
        self.ok(self.night(JAN_1))
        with mock.patch.object(self.book, "read_consignment", side_effect=hourly.SourceReadError("SQL read failed")):
            result = self.night(date(2027, 1, 2))
        self.assertEqual((result.block["status"], result.block["failure_class"]), ("failed", cm.FAILURE_READ))
        self.assertEqual([f["name"] for f in result.files], ["consignment_2026-12.json.gz", "stock_issues_2026-12.json.gz"])
        self.assertEqual(result.entries, [])

    def test_a_builder_error_writes_no_month(self):
        with mock.patch.object(cm, "count_units", side_effect=RuntimeError("bug")):
            result = self.night(JAN_1)
        self.assertEqual(result.block["failure_class"], cm.FAILURE_BUILD)
        self.assertEqual([p.name for p in self.archive.parent.rglob("*") if p.is_file()], [cm.STATUS_NAME],
                         "what the night saw is kept, so a later build still knows the day")


class MonthToDateTests(NightTestCase):
    def test_mid_month_gives_only_the_month_to_date_file(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.book.move("FAKE-1", "2026-12-23", "OS", -1)
        result = self.ok(self.night(date(2026, 12, 23)))
        self.assertEqual([name for name, _ in result.entries], [cm.MTD_NAME])
        payload = self.mtd[0]
        self.assertEqual((payload["month"], payload["month_closed"], payload["through_day"]), ("2026-12", False, "2026-12-22"))
        self.assertEqual(payload["item_status_from"], "2026-12-23", "step C4 of the runbook reads it here")
        self.assertEqual(self.one(payload, "FAKE-1")["qty"], 3)
        self.assertEqual((result.block["closed_months"], result.block["month_to_date"]), ([], "2026-12"))
        self.assertEqual([p.name for p in self.archive.parent.rglob("*") if p.is_file()], [cm.STATUS_NAME],
                         "nothing is frozen mid-month")

    def test_month_to_date_shows_late_units_so_far(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "OS", -3)
        self.ok(self.night(JAN_1))
        self.assertEqual((self.mtd[0]["month"], self.mtd[0]["rows"]), ("2027-01", []))
        self.book.move("FAKE-1", "2026-12-31", "IV", -2)
        self.ok(self.night(date(2027, 1, 10)))
        self.assertEqual(self.one(self.mtd[0], "FAKE-1")["late_sold"], 2)

    def test_before_the_first_month_there_is_nothing(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        result = self.ok(self.night(date(2026, 12, 23), cfg(first_month="2027-01")))
        self.assertEqual((result.entries, result.files, self.book.reads), ([], [], []))


class StockIssueTests(NightTestCase):
    def test_reasons_are_grouped_and_the_free_text_never_leaves(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.issue("2026-12-02", "FAKE-NAME staff purchase", [("FAKE-1", 1), ("FAKE-XB", 2)])
        self.book.issue("2026-12-03", "Shopee Customer Exchange Size", [("FAKE-XB", 1, "LOC-B")])
        self.book.issue("2026-12-04", "lazada customer exchange size", [("FAKE-XB", 1, "LOC-B")])
        self.book.issue("2026-12-05", "FAKE-NAME bday", [("FAKE-NOPC", 1)])
        self.book.issue("2026-12-06", "FAKE-NAME stock out", [("FAKE-XB", 5)])
        self.book.issue("2026-12-07", "  ", [("FAKE-XB", 1)])
        self.book.issue("2026-12-08", None, [("FAKE-XB", 1)])
        self.book.issue("2026-12-09", "Shopee customer missing item", [("FAKE-XB", 1)])
        self.ok(self.night(JAN_1))
        payload = self.file("stock_issues", "2026-12")
        self.assertEqual((payload["counts"]["documents"], payload["counts"]["units"]), (8, 14))
        got = {(r["reason"], r["item"], r["location"]): (r["docs"], r["units"]) for r in self.rows(payload)}
        self.assertEqual(got, {
            ("Staff purchase", "FAKE-1", "LOC-A"): (1, 1), ("Staff purchase", "FAKE-XB", "LOC-A"): (1, 2),
            ("Exchange", "FAKE-XB", "LOC-B"): (2, 2), ("Gift", "FAKE-NOPC", "LOC-A"): (1, 1),
            ("Other", "FAKE-XB", "LOC-A"): (1, 5), ("No reason", "FAKE-XB", "LOC-A"): (2, 2),
            ("Missing item", "FAKE-XB", "LOC-A"): (1, 1)})
        self.assertEqual(dict((payload["reasons"][r], d) for r, d in payload["reason_docs"]),
                         {"Staff purchase": 1, "Exchange": 2, "Gift": 1, "Other": 1, "No reason": 2, "Missing item": 1})
        flags = {row[0]: dict(zip(payload["item_fields"], row)) for row in payload["items"]}
        self.assertEqual((flags["FAKE-1"]["vendor"], flags["FAKE-1"]["consignment"]), ("Vendor A", True))
        self.assertEqual((flags["FAKE-NOPC"]["vendor"], flags["FAKE-NOPC"]["consignment"]), (None, True))
        self.assertEqual((flags["FAKE-XB"]["vendor"], flags["FAKE-XB"]["consignment"]), (None, False))
        for path in self.archive.parent.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                text = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
                self.assertNotIn(b"FAKE-NAME", text, path.name)

    def test_the_file_holds_only_its_own_month(self):
        for day, units in (("2026-12-10", 1), ("2027-01-10", 2), ("2027-02-02", 4)):
            self.book.issue(day, "exchange", [("FAKE-XB", units)])
        self.ok(self.night(date(2027, 2, 4)))
        for month, units in (("2026-12", 1), ("2027-01", 2)):
            payload = self.file("stock_issues", month)
            self.assertEqual((payload["counts"]["units"], payload["counts"]["documents"]), (units, 1), month)
            self.assertEqual([r["units"] for r in self.rows(payload)], [units], month)

    def test_the_file_says_it_leaves_late_issues_out(self):
        self.ok(self.night(JAN_1))
        self.book.issue("2026-12-30", "exchange", [("FAKE-XB", 2)])
        self.ok(self.night(FEB_1))
        payload = self.file("stock_issues", "2027-01")
        self.assertEqual(payload["counts"]["units"], 0)
        self.assertIn("not in any stock issue file", payload["rules"]["late"])

    def test_a_month_with_no_issue_still_has_a_file(self):
        self.ok(self.night(JAN_1))
        payload = self.file("stock_issues", "2026-12")
        self.assertEqual((payload["rows"], payload["counts"]["documents"], payload["counts"]["units"]), ([], 0, 0))


class PrivacyTests(NightTestCase):
    def keys(self, value):
        if isinstance(value, dict):
            for k, v in value.items():
                yield k
                if k.endswith("fields"):
                    yield from v
                yield from self.keys(v)
        elif isinstance(value, list):
            for v in value:
                yield from self.keys(v)

    def test_units_only_in_every_file(self):
        self.book.pc("Vendor A", ["FAKE-1"])
        self.book.move("FAKE-1", "2026-12-05", "IV", -3)
        self.book.issue("2026-12-05", "exchange", [("FAKE-1", 1), ("FAKE-NOPC", 1)])
        self.ok(self.night(JAN_1))
        payloads = self.mtd + [self.file(kind, "2026-12") for kind in ("consignment", "stock_issues")]
        self.assertEqual(len(payloads), 3)
        for payload in payloads:
            for key in self.keys(payload):
                self.assertIsNone(MONEY.search(key), key)
                self.assertNotRegex(key, r"doc_?no|doc_?key|creditor|debtor|customer")
            self.assertNotIn("ZZ-CR-", json.dumps(payload))


if __name__ == "__main__":
    unittest.main()
