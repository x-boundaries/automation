"""Offline tests for the nightly AC2 sales extract (#246 slice S2).

No SQL Server, Drive, n8n or VM is contacted. A fake source serves SQL-shaped rows built from the
fake fixture tests/fixtures/sales_margin_lines.fake.fixture (values exactly as the SQL returns
them: credit notes already negative), the real builder runs as a child process (the job's own
path), and every output lands in temporary folders. Every value here is synthetic.
"""

import copy
import csv
import gzip
import hashlib
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import autocount_sales_extract as ext  # noqa: E402
import autocount_stock_balance_hourly as stock  # noqa: E402

if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from test_overseas_cost import Book  # noqa: E402 - the made-up stock book

EXAMPLE = ROOT / "config" / "autocount_sales_extract.example.json"
BUILDER_SETTINGS = ROOT / "config" / "sales_margin.example.json"
FIXTURE = ROOT / "tests" / "fixtures" / "sales_margin_lines.fake.fixture"
INSTALLER = ROOT / "scripts" / "install_autocount_sales_extract_task.ps1"
RUNBOOK = ROOT / "docs" / "autocount2-automation" / "sales_extract_runbook.md"
SGT = timezone(timedelta(hours=8))
ENV = {
    "AUTOCOUNT_EXPECTED_SQL_LOGIN": "EXAMPLE\\reader",
    "AUTOCOUNT_EXPECTED_SQL_USER": "dbo",
    "AUTOCOUNT_EXPECTED_SQL_DATABASE": "AED_EXAMPLE_BOOK",
}
IDENTITY = {"login": "EXAMPLE\\reader", "user": "dbo", "database": "AED_EXAMPLE_BOOK", "is_sysadmin": 0, "is_db_owner": 0}
CANARY_DOC = "IV-2610-0001"
CANARY_COMPANY = "SHOPEE SG"


def fixture_rows():
    """The fake fixture as the SQL would return it (one dict per document, item and location)."""
    with FIXTURE.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for r in rows:
        last = r["last_modified"].strip()
        out.append({
            "DocType": r["doc_type"],
            "DocKey": int(hashlib.sha256((r["doc_type"] + r["doc_no"]).encode()).hexdigest()[:8], 16),
            "DocNo": r["doc_no"],
            "DocDate": datetime.fromisoformat(r["doc_date"]),
            "LastModified": datetime.fromisoformat(last) if last else None,
            "OrderId": r["order_id"] or None,
            "MpOrderId": r["mp_order_id"] or None,
            "DebtorCode": r["debtor_code"] or None,
            "CompanyName": r["company_name"] or None,
            "ItemCode": r["item_code"],
            "ItemDescription": r["item_description"],
            "ItemGroup": r["item_group"],
            "ItemCategory": "FAKE-CATEGORY",
            "ItemBrand": "FAKE-BRAND",
            "Location": r["location"] or None,
            "Outlet": r["outlet"] or None,
            "Qty": Decimal(r["qty"]),
            "SubTotal": Decimal(r["subtotal"]),
            "Cost": Decimal(r["cost"]),
            "SourceLines": 1,
        })
    return out


class FakeSession:
    def __init__(self, source):
        self.source = source

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read_identity(self):
        return dict(self.source.identity)

    def read_sql_time(self):
        return self.source.now

    def read_window(self, key, start, end):
        self.source.calls.append((key, start, end))
        if self.source.on_read:
            self.source.on_read(key, start, end)
        if key == "other_documents":
            return [{"DocType": t, "Documents": self.source.other.get(t, 0)} for t in ("CS", "DN")]
        wanted = ("POS",) if key == "pos_lines" else ("IV", "CN")
        rows = [dict(r) for r in self.source.rows if r["DocType"] in wanted and start <= r["DocDate"] < end]
        if key == "pos_lines":
            for r in rows:
                for k in ("LastModified", "OrderId", "MpOrderId", "DebtorCode", "CompanyName"):
                    r.pop(k, None)
        return rows

    def read_check(self, key, params):
        # Kept apart from calls, so "this month was not read again" stays checkable.
        self.source.check_calls.append((key,) + tuple(params[:3]))
        if key == "delivered_not_invoiced":
            return [dict(r) for r in self.source.delivered]
        if key == "till_times":
            start, end = params
            return [{"DocNo": number, "CreatedTime": self.source.rung.get(number, day + timedelta(hours=12))}
                    for number, day in sorted({(r["DocNo"], r["DocDate"]) for r in self.source.rows if r["DocType"] == "POS"
                                               and start <= r["DocDate"] < end})]
        if key == "item_brands":
            if self.source.item_brands_error:
                raise self.source.item_brands_error
            return [{"ItemCode": code, "ItemBrand": brand} for code, brand in self.source.item_brands]
        if key == "newest_invoice_created":
            (account,) = params
            times = [t for t in self.source.created.get(account, []) if t is not None]
            return [{"LastCreated": max(times) if times else None}]
        if key in ("cost_now", "pos_cost_now"):
            return self.costs(key, *params)
        if key in ext.OVERSEAS_QUERIES:
            self.source.test.assertEqual(params, ())
            return [dict(r) for r in self.source.stock_rows(key)]
        start, end, since = params[:3]
        self.source.test.assertEqual(tuple(params[3:]), (start, end, since))
        out = []
        for doc_type in ("IV", "CN"):
            changed = {r["DocKey"]: r["LastModified"] for r in self.source.rows + self.source.cancelled
                       if r["DocType"] == doc_type and start <= r["DocDate"] < end and r.get("LastModified")
                       and r["LastModified"] > since}
            out.append({"DocType": doc_type, "Documents": len(changed),
                        "LastChange": max(changed.values()) if changed else None})
        return out

    def costs(self, key, start, end, *again):
        """What AutoCount has now: one sum per document that is not cancelled."""
        self.source.test.assertEqual(again, (start, end) if key == "cost_now" else ())
        sums = {}
        for r in self.source.rows:
            if (r["DocType"] == "POS") == (key == "pos_cost_now") and start <= r["DocDate"] < end:
                doc = (r["DocType"], r["DocNo"])
                sums[doc] = sums.get(doc, Decimal(0)) + r["Cost"]
        return [{"DocType": doc_type, "DocNo": doc_no, "Cost": cost} for (doc_type, doc_no), cost in sums.items()]


class FakeSource:
    def __init__(self, rows=None, now=datetime(2026, 12, 1, 2, 40, tzinfo=SGT), identity=IDENTITY):
        self.rows = fixture_rows() if rows is None else rows
        self.now = now
        self.identity = identity
        self.other = {}
        self.calls = []
        self.check_calls = []
        self.cancelled = []  # cancelled documents: not sales, but a change to their month
        self.delivered = []  # delivered_not_invoiced rows
        self.rung = {}  # till receipt number -> when it was rung (noon of its own day when not named)
        self.created = {}  # customer account -> created times of its invoices
        self.item_brands = [("ZP404", "FAKE-BRAND")]  # (item code, brand) of the item list now
        self.item_brands_error = None  # raised by every read of the item list
        self.ledger = {}  # overseas cost query -> its rows
        self.test = unittest.TestCase()
        self.on_read = None
        self.opened = 0

    def stock_rows(self, key):
        """The four overseas cost queries. Without a ledger of its own, every line has the movement behind its cost."""
        if key in self.ledger:
            return self.ledger[key]
        if key != "stock_movements":
            return []
        return [{"StockDTLKey": n, "DocType": "OS" if r["DocType"] == "POS" else r["DocType"], "DocKey": r["DocKey"],
                 "DtlKey": n, "DocDate": r["DocDate"], "ItemCode": r["ItemCode"], "Location": r["Location"], "Qty": -r["Qty"],
                 "Cost": r["Cost"] / r["Qty"], "TotalCost": -r["Cost"], "DocNo": r["DocNo"], "OrderRef": r.get("MpOrderId")}
                for n, r in enumerate(self.rows, 1) if r["Qty"] and r["Cost"]]

    def open_session(self):
        self.opened += 1
        return FakeSession(self)


def settings_for(tmp, **output):
    raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    raw["output"]["archive_root"] = str(Path(tmp) / "archive")
    raw["output"].update(output)
    raw["extract"]["first_month"] = "2026-10"
    raw["build"]["settings_path"] = str(BUILDER_SETTINGS)
    raw["read"]["retry_backoff_seconds"] = 0
    return ext.validate_settings(raw)


def run(settings, source, clock=None, **kw):
    clock = clock or (lambda: source.now)
    return ext.run_once(settings, source=source, environ=ENV, clock=clock, sleep=lambda s: None, **kw)


def read_gz_csv(path):
    text = gzip.decompress(Path(path).read_bytes()).decode("utf-8")
    return list(csv.DictReader(io.StringIO(text, newline="")))


def tree(root):
    root = Path(root)
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()} if root.exists() else {}


class QueryContractTests(unittest.TestCase):
    def test_every_query_is_one_read_only_select(self):
        for name, text in ext.all_query_texts().items():
            ext.assert_read_only(text)
            self.assertTrue(text.startswith("SELECT"), name)

    def test_forbidden_words_are_refused(self):
        for bad in ("SELECT 1; DROP TABLE x", "SELECT * INTO t FROM x", "SELECT 1 -- c", "UPDATE x SET a = 1",
                    "SELECT * FROM x WITH (NOLOCK)", "EXEC sp_x", "SELECT 1 /* c */"):
            with self.assertRaises(ext.ConfigError, msg=bad):
                ext.assert_read_only(bad)

    def test_markers_match_the_bound_window_pairs(self):
        for name, (text, pairs) in ext.WINDOW_QUERIES.items():
            self.assertEqual(text.count("?"), 2 * pairs, name)
            # Every marker sits in a [start, end) date pair: ">= ?" then "< ?".
            self.assertEqual(re.findall(r"(>=|<) \?", text), [">=", "<"] * pairs, name)

    def test_credit_notes_are_signed_negative_and_invoices_positive(self):
        text = ext.INVOICE_LINES_QUERY
        self.assertIn("1 AS Sgn FROM dbo.IV AS x WHERE x.Cancelled = N'F'", text)
        self.assertIn("-1 AS Sgn FROM dbo.CN AS x WHERE x.Cancelled = N'F'", text)
        for column in ("l.Qty", "l.LocalSubTotalExTax", "l.LineCost"):
            self.assertIn("SUM(%s * h.Sgn)" % column, text)
        # D0: credit-note cost is Qty * UnitCost; invoice cost is the line's LocalTotalCost.
        self.assertIn("CAST(t.Qty * t.UnitCost AS decimal(25, 8)) AS LineCost FROM dbo.CNDTL", text)
        self.assertIn("t.LocalTotalCost AS LineCost FROM dbo.IVDTL", text)
        self.assertIn("i.Description AS ItemDescription", text)

    def test_till_receipts_skip_cancelled_and_take_outlet_from_the_terminal(self):
        text = ext.POS_LINES_QUERY
        self.assertIn("WHERE p.Cancelled = N'F'", text)
        self.assertIn("t.Outlet", text)
        self.assertIn("-SUM(s.Qty * s.Cost) AS Cost", text)
        self.assertIn("s.DocType = N'OS'", text)

    def test_connection_is_read_only_intent_and_never_sa(self):
        settings = settings_for(tempfile.mkdtemp())
        self.assertIn("ApplicationIntent=ReadOnly", ext.build_connection_string(settings))
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["identity"].update(auth_mode="sql_login", sql_login="SA", credential_target="x")
        raw["schedule"]["logon_type"] = "Password"
        raw["build"]["settings_path"] = str(BUILDER_SETTINGS)
        with self.assertRaisesRegex(ext.ConfigError, "sa login"):
            ext.validate_settings(raw)


class SettingsTests(unittest.TestCase):
    def base(self):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["build"]["settings_path"] = str(BUILDER_SETTINGS)
        return raw

    def test_example_is_valid_with_a_real_builder_settings_file(self):
        settings = ext.validate_settings(self.base())
        self.assertEqual(settings["schedule"]["run_time"], "02:40")
        self.assertFalse(settings["alert"]["webhook_enabled"])
        self.assertFalse(settings["extract"]["include_pos"])

    def test_bad_values_are_refused(self):
        cases = [
            (("extract", "first_month"), "2026-13"),
            (("extract", "first_month"), "2026-8"),
            (("schedule", "run_time"), "24:00"),
            (("schedule", "frequency"), "hourly"),
            (("build", "settings_path"), str(ROOT / "config" / "missing.json")),
            (("build", "settings_path"), str(EXAMPLE)),  # not builder settings
            (("output", "finance_delivery_root"), "C:\\EXAMPLE\\xb-sales\\archive\\finance"),
        ]
        for (section, key), value in cases:
            raw = self.base()
            raw[section][key] = value
            with self.assertRaises(ext.ConfigError, msg="%s.%s=%r" % (section, key, value)):
                ext.validate_settings(raw)
        raw = self.base()
        raw["extract"]["surprise"] = 1
        with self.assertRaisesRegex(ext.ConfigError, "extract.surprise"):
            ext.validate_settings(raw)

    def test_finance_and_sales_folders_must_differ(self):
        raw = self.base()
        raw["output"].update(finance_delivery_root="G:\\Example\\One", sales_delivery_root="G:\\Example\\One")
        with self.assertRaises(ext.ConfigError):
            ext.validate_settings(raw)

    def test_builder_time_limit_stays_well_under_the_task_limit(self):
        # G2 round 1, Low 4: the task stops a run after 60 minutes; the builder's own limit is at
        # most 30, so a slow build is a failed run with a status, not a silent kill.
        raw = self.base()
        raw["build"]["timeout_seconds"] = 1800
        self.assertEqual(ext.validate_settings(raw)["build"]["timeout_seconds"], 1800)
        for too_long in (1801, 3600):
            raw["build"]["timeout_seconds"] = too_long
            with self.assertRaisesRegex(ext.ConfigError, "build.timeout_seconds"):
                ext.validate_settings(raw)
        installer = INSTALLER.read_text(encoding="utf-8")
        self.assertIn("-ExecutionTimeLimit (New-TimeSpan -Minutes 60)", installer)
        self.assertLessEqual(ext.BUILD_TIMEOUT_MAX_SECONDS * 2, 60 * 60)

    def test_builder_settings_must_list_the_no_item_code_placeholder(self):
        # G2 round 1, Low 8: without it, lines with no item code would count as item sales.
        builder = json.loads(BUILDER_SETTINGS.read_text(encoding="utf-8"))
        builder["discount_item_codes"] = [c for c in builder["discount_item_codes"] if c != ext.NO_ITEM_CODE]
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = tmp / "builder.json"
        path.write_text(json.dumps(builder), encoding="utf-8")
        raw = self.base()
        raw["build"]["settings_path"] = str(path)
        with self.assertRaisesRegex(ext.ConfigError, "NO-ITEM-CODE"):
            ext.validate_settings(raw)


class MonthWindowTests(unittest.TestCase):
    def test_window_is_the_whole_month(self):
        self.assertEqual(ext.month_window("2026-11"), (datetime(2026, 11, 1), datetime(2026, 12, 1)))
        self.assertEqual(ext.month_window("2026-12"), (datetime(2026, 12, 1), datetime(2027, 1, 1)))
        self.assertEqual(ext.month_window("2027-02"), (datetime(2027, 2, 1), datetime(2027, 3, 1)))
        self.assertEqual(ext.previous_month("2027-01"), "2026-12")
        self.assertEqual(ext.next_month("2026-12"), "2027-01")

    def test_rows_on_the_edges_land_in_their_own_month(self):
        rows = fixture_rows()[:1]
        last_moment = dict(rows[0], DocDate=datetime(2026, 10, 31, 23, 59, 59))
        lines = ext.to_line_rows("2026-10", [last_moment], [])
        self.assertEqual(lines[0]["doc_date"], "2026-10-31")
        for outside in (datetime(2026, 11, 1), datetime(2026, 9, 30, 23, 59)):
            with self.assertRaises(ext.RunFailure):
                ext.to_line_rows("2026-10", [dict(rows[0], DocDate=outside)], [])


def feed_with(states):
    """A feed with one month per entry: {month: [platform states]}."""
    return {"schema": "xb.ac2.sales_margin_feed", "months": [
        {"month": m, "status": {"P%d" % i: {"state": s} for i, s in enumerate(v)}} for m, v in states.items()]}


class PlanMonthsTests(unittest.TestCase):
    """Closure matrix of the open-month rule: every (month position x archived x feed state)."""

    def test_matrix(self):
        current = "2026-12"
        feed = feed_with({
            "2026-08": ["final", "final"],
            "2026-09": ["final", "provisional"],
            "2026-10": ["final", "final"],
            "2026-11": ["final", "final"],
            "2026-12": ["provisional"],
        })
        archived = {"2026-08", "2026-09", "2026-10", "2026-11", "2026-07"}
        read, kept = ext.plan_months(current, "2026-07", archived, feed)
        # 07: archived, no feed entry, older than previous -> kept. 08: final -> kept. 09: one
        # platform provisional -> read. 10: final -> kept. 11: previous month -> read even if final.
        # 12: current, not archived -> read.
        self.assertEqual(read, ["2026-09", "2026-11", "2026-12"])
        self.assertEqual(kept, ["2026-07", "2026-08", "2026-10"])

    def test_first_run_reads_every_month_from_first_month(self):
        self.assertEqual(ext.plan_months("2026-12", "2026-08", set(), None),
                         (["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"], []))

    def test_missing_archive_file_is_read_even_when_final(self):
        feed = feed_with({"2026-08": ["final"]})
        self.assertEqual(ext.plan_months("2026-12", "2026-08", {"2026-09", "2026-10"}, feed)[0][0], "2026-08")

    def test_nothing_before_first_month_and_nothing_when_first_is_later(self):
        self.assertEqual(ext.plan_months("2026-12", "2027-01", set(), None), ([], []))
        read, kept = ext.plan_months("2026-12", "2026-11", {"2026-05"}, None)
        self.assertEqual((read, kept), (["2026-11", "2026-12"], []))

    def test_year_boundary(self):
        read, kept = ext.plan_months("2027-01", "2026-11", {"2026-11", "2026-12"}, feed_with({"2026-11": ["final"]}))
        self.assertEqual((read, kept), (["2026-12", "2027-01"], ["2026-11"]))

    def test_empty_status_is_not_final(self):
        self.assertEqual(ext.final_months({"months": [{"month": "2026-10", "status": {}}]}), set())
        self.assertEqual(ext.final_months(None), set())


class LineRowTests(unittest.TestCase):
    def test_two_documents_with_one_number_stop_the_run(self):
        rows = fixture_rows()[:2]
        rows[1] = dict(rows[1], DocKey=rows[0]["DocKey"] + 1)
        with self.assertRaises(ext.RunFailure) as cm:
            ext.to_line_rows("2026-10", rows, [])
        self.assertEqual(cm.exception.failure_class, ext.FAILURE_DUPLICATE_DOCUMENT)

    def test_line_without_item_code_keeps_its_amount(self):
        row = dict(fixture_rows()[0], ItemCode=None, ItemDescription=None)
        (line,) = ext.to_line_rows("2026-10", [row], [])
        self.assertEqual((line["item_code"], line["item_description"]), (ext.NO_ITEM_CODE, ext.NO_ITEM_DESCRIPTION))
        self.assertEqual(line["subtotal"], row["SubTotal"])
        self.assertEqual(ext.month_summary([line])["no_item_code_rows"], 1)

    def test_values_are_written_as_read(self):
        row = dict(fixture_rows()[0], SubTotal=Decimal("-12.50"), Cost=Decimal("3.12340000"), Qty=Decimal("-1.00000000"),
                   ItemDescription="+ Test Leading Plus")
        body = ext.render_lines(ext.to_line_rows("2026-10", [row], []))
        (out,) = list(csv.DictReader(io.StringIO(gzip.decompress(body).decode("utf-8"))))
        self.assertEqual((out["subtotal"], out["cost"], out["qty"]), ("-12.50", "3.1234", "-1.00"))
        self.assertEqual(out["item_description"], "+ Test Leading Plus")
        self.assertEqual(tuple(out), ext.EXTRACT_COLUMNS)
        self.assertEqual(ext.render_lines([]), ext.render_lines([]))  # deterministic bytes

    def test_non_numbers_fail_as_source_errors(self):
        with self.assertRaises(ext.RunFailure):
            ext.to_line_rows("2026-10", [dict(fixture_rows()[0], SubTotal="12.5")], [])


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "finance").mkdir()
        (self.tmp / "sales").mkdir()
        self.settings = settings_for(self.tmp, finance_delivery_root=str(self.tmp / "finance"),
                                     sales_delivery_root=str(self.tmp / "sales"))
        self.archive = Path(self.settings["output"]["archive_root"])

    def test_first_run_reads_open_months_builds_and_delivers(self):
        source = FakeSource()
        result = run(self.settings, source)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["months_read"], ["2026-10", "2026-11", "2026-12"])
        self.assertEqual(result["delivery"], {"finance": ext.DELIVERY_HANDED, "sales": ext.DELIVERY_HANDED})
        # Each month read twice on the same connection, POS off by default.
        keys = [c[0] for c in source.calls]
        self.assertEqual(keys.count("invoice_lines"), 6)
        self.assertEqual(keys.count("pos_lines"), 0)
        # Archive: one whole-month file each, values as the fixture holds them.
        oct_rows = read_gz_csv(self.archive / "lines" / "ac2_sales_lines_2026-10.csv.gz")
        with FIXTURE.open(encoding="utf-8", newline="") as fh:
            fixture = [r for r in csv.DictReader(fh) if r["doc_date"].startswith("2026-10") and r["doc_type"] != "POS"]
        self.assertEqual(len(oct_rows), len(fixture))
        self.assertEqual(sum(Decimal(r["subtotal"]) for r in oct_rows), sum(Decimal(r["subtotal"]) for r in fixture))
        manifest = json.loads((self.archive / "latest_manifest.json").read_text(encoding="utf-8"))
        oct_total = manifest["months"]["2026-10"]["total"]
        self.assertEqual(Decimal(oct_total["subtotal"]), sum(Decimal(r["subtotal"]) for r in fixture))
        self.assertEqual(Decimal(oct_total["cost"]), sum(Decimal(r["cost"]) for r in fixture))
        self.assertEqual(oct_total["rows"], len(fixture))
        self.assertEqual(oct_total["documents"], len({(r["doc_type"], r["doc_no"]) for r in fixture}))
        self.assertEqual(manifest["months"]["2026-12"]["total"]["rows"], 0)
        # Drive folders: finance gets feed, workbooks and the manifest; sales gets no cost.
        finance, sales = tree(self.tmp / "finance"), tree(self.tmp / "sales")
        self.assertIn("sales_margin_feed.json", finance)
        # The gzipped twin (#246 L8-B): finance folder only, the same bytes as the .json.
        self.assertEqual(gzip.decompress(finance["sales_margin_feed.json.gz"]), finance["sales_margin_feed.json"])
        self.assertNotIn("sales_margin_feed.json.gz", tree(self.tmp / "sales"))
        self.assertIn("2026-10/Mkp Margin Oct 26 - with totals.xlsx", finance)
        self.assertIn("latest_manifest.json", finance)
        self.assertIn("last_run_status.json", finance)
        # The per-item, per-day file holds cost: finance folder only (#246 S3b-1).
        self.assertIn("sales_item_days.json.gz", finance)
        self.assertNotIn("sales_item_days.json.gz", sales)
        # The documents behind it hold cost too (#520); the manifest lists them for the readers.
        self.assertIn("sales_order_lines.json.gz", finance)
        self.assertNotIn("sales_order_lines.json.gz", sales)
        self.assertIn("sales_order_lines.json.gz", json.loads(finance["latest_manifest.json"])["outputs"]["finance"])
        self.assertIn("sales_lines_2026-10.csv", sales)
        self.assertFalse(any("cost" in name for name in sales))
        self.assertNotIn(b",cost", sales["sales_lines_2026-10.csv"].split(b"\n")[0])
        self.assertEqual(finance["sales_margin_feed.json"], (self.archive / "sales_margin_feed.json").read_bytes())
        self.assertFalse((self.archive / "staging").exists() and any((self.archive / "staging").iterdir()))

    def test_sales_folder_gets_only_the_builders_no_cost_files(self):
        # G2 round 1, M1: the sales team's folder must hold exactly the builder's sales/ set (built
        # here independently from the archived month files), no finance-only file, and no cost or
        # margin in any CSV header or workbook text.
        settings = copy.deepcopy(self.settings)
        settings["extract"]["include_pos"] = True
        result = run(settings, FakeSource())
        self.assertEqual(result["status"], "success", result)
        sales = tree(self.tmp / "sales")
        out = self.tmp / "independent"
        lines = sorted((self.archive / "lines").glob("ac2_sales_lines_*.csv.gz"))
        cmd = [sys.executable, "-I", str(ROOT / "scripts" / "sales_margin_build.py"), "--settings", str(BUILDER_SETTINGS),
               "--out-dir", str(out), "--as-of", result["as_of_local"], "--data-from", "2026-10-01"]
        for path in lines:
            cmd += ["--lines", str(path)]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(set(sales), set(tree(out / "sales")))
        allowed = re.compile(r"\A(sales_lines_\d{4}-\d{2}\.csv|marketplace_deductions_\d{4}-\d{2}\.csv|"
                             r"marketplace_held_orders\.csv|store_sales_week_ending_\d{4}-\d{2}-\d{2}\.xlsx)\Z")
        self.assertTrue(sales)
        for name, data in sales.items():
            self.assertRegex(name, allowed)
            self.assertFalse(name.startswith("Mkp") or "/" in name, name)
            self.assertNotIn(name, ("sales_margin_feed.json", "latest_manifest.json", "last_run_status.json"))
            if name.endswith(".csv"):
                header = data.decode("utf-8").splitlines()[0].lower()
                self.assertNotIn("cost", header, name)
                self.assertNotIn("margin", header, name)
                self.assertNotIn("profit", header, name)
            else:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    text = " ".join(zf.read(n).decode("utf-8") for n in zf.namelist() if n.endswith(".xml")).lower()
                text = text.replace("no cost or margin", "")
                for word in ("cost", "margin", "profit"):
                    self.assertNotIn(word, text, name)

    def test_second_run_rewrites_only_changed_files(self):
        source = FakeSource()
        first = run(self.settings, source)
        self.assertEqual(first["status"], "success")
        before, finance_before = tree(self.tmp / "sales"), tree(self.tmp / "finance")
        second = run(self.settings, FakeSource())
        self.assertEqual(second["status"], "success")
        self.assertEqual(second["files_written"]["sales"], 0)
        self.assertEqual(tree(self.tmp / "sales"), before)
        # Only the manifest (new run id) and the feed (its build time, when the second changed)
        # are rewritten; the workbooks are byte-identical and left alone.
        finance_after = tree(self.tmp / "finance")
        changed = {k for k in finance_after if finance_after[k] != finance_before.get(k)} - {"last_run_status.json"}
        self.assertIn("latest_manifest.json", changed)
        self.assertLessEqual(changed, {"latest_manifest.json", "sales_margin_feed.json", "sales_margin_feed.json.gz"})
        self.assertEqual(second["files_written"]["finance"], len(changed))

    def test_final_month_is_kept_and_not_read_again(self):
        run(self.settings, FakeSource(now=datetime(2027, 1, 10, 2, 40, tzinfo=SGT)))
        feed = json.loads((self.archive / "sales_margin_feed.json").read_text(encoding="utf-8"))
        final = ext.final_months(feed)
        self.assertIn("2026-10", final)
        oct_file = self.archive / "lines" / "ac2_sales_lines_2026-10.csv.gz"
        oct_bytes = oct_file.read_bytes()
        changed = FakeSource(now=datetime(2027, 1, 11, 2, 40, tzinfo=SGT))
        for r in changed.rows:
            if r["DocDate"].month == 10:
                r["SubTotal"] += Decimal("1.00")
        result = run(self.settings, changed)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["months_kept"], sorted(final))
        self.assertNotIn("2026-10", result["months_read"])
        windows = {c[1] for c in changed.calls}
        self.assertNotIn(datetime(2026, 10, 1), windows)
        self.assertEqual(oct_file.read_bytes(), oct_bytes)

    def assert_nothing_published(self, result, archive_before, finance_before, sales_before):
        self.assertEqual(result["status"], "failed")
        after = tree(self.archive)
        for name in ("sales_margin_feed.json", "latest_manifest.json"):
            self.assertEqual(after.get(name), archive_before.get(name), name)
        self.assertEqual({k: v for k, v in after.items() if k.startswith("lines/")},
                         {k: v for k, v in archive_before.items() if k.startswith("lines/")})
        self.assertEqual({k: v for k, v in tree(self.tmp / "finance").items() if k != "last_run_status.json"},
                         {k: v for k, v in finance_before.items() if k != "last_run_status.json"})
        self.assertEqual(tree(self.tmp / "sales"), sales_before)
        self.assertEqual(result["delivery"], {"finance": ext.DELIVERY_SKIPPED, "sales": ext.DELIVERY_SKIPPED})

    def snapshot(self):
        return tree(self.archive), tree(self.tmp / "finance"), tree(self.tmp / "sales")

    def test_builder_failure_publishes_nothing_and_keeps_the_staging_copy(self):
        self.assertEqual(run(self.settings, FakeSource())["status"], "success")
        before = self.snapshot()
        source = FakeSource()
        # An item in the fee group that is not listed, alone on its own document (no product to
        # share it over): the builder stops (exit 2).
        source.rows.append(dict(source.rows[0], DocNo="IV-2610-0999", DocKey=999999, OrderId="5999",
                                MpOrderId="261001ZZTEST99", ItemCode="ZF999", ItemDescription="New Fee",
                                ItemGroup="FAKE-FEE-GROUP", SubTotal=Decimal("-1.00"), Cost=Decimal(0), Qty=Decimal(1)))
        result = run(self.settings, source)
        self.assertEqual((result["failure_class"], result["build_failure_class"]), (ext.FAILURE_BUILD, "unknown_fee_item"))
        self.assert_nothing_published(result, *before)
        self.assertTrue((self.archive / "staging" / "last_failed_run" / "lines").is_dir())
        status = json.loads((self.archive / "last_run_status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["failure_class"], ext.FAILURE_BUILD)
        self.assertEqual(ext.main_exit_code(result), ext.EXIT_FAILED)

    def test_unlisted_fee_group_item_with_products_passes_with_a_named_warning(self):
        # Controller ruling, 1 Dec 2026: a fee-group item nobody listed, on a document with product
        # lines, is shared over them as a discount; the run passes and names the code.
        source = FakeSource()
        source.rows.append(dict(source.rows[0], ItemCode="ZF999", ItemDescription="New Fee", ItemGroup="FAKE-FEE-GROUP",
                                SubTotal=Decimal("-1.00"), Cost=Decimal(0), Qty=Decimal(1)))
        result = run(self.settings, source)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(len(result["build_warnings"]), 1)
        self.assertIn("ZF999", result["build_warnings"][0])
        manifest = json.loads((self.archive / "latest_manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(any("ZF999" in w for w in manifest["warnings"]))
        self.assertEqual(result["warning_count"], len(manifest["warnings"]))

    def test_builder_crash_or_timeout_is_a_failure(self):
        for code, summary, expected in ((1, None, "crashed"), (None, {"failure_class": "timeout"}, "timeout"),
                                        (0, {"status": "failed"}, "crashed"), (0, None, "crashed"),
                                        (2, {"status": "success"}, "crashed"),
                                        (2, {"status": "failed", "failure_class": "line_value"}, "line_value")):
            before = self.snapshot()
            result = run(self.settings, FakeSource(), builder_runner=lambda *a, c=code, s=summary: (c, s))
            self.assertEqual((result["failure_class"], result["build_failure_class"]), (ext.FAILURE_BUILD, expected))
            self.assert_nothing_published(result, *before)

    def test_unstable_reads_retry_then_fail(self):
        before = self.snapshot()
        source = FakeSource()
        flip = {"n": 0}

        def wobble(key, start, end):
            if key == "invoice_lines":
                flip["n"] += 1
                source.rows[0]["SubTotal"] += Decimal("0.01")
        source.on_read = wobble
        result = run(self.settings, source)
        self.assertEqual(result["failure_class"], ext.FAILURE_UNSTABLE)
        self.assertEqual(source.opened, self.settings["read"]["max_attempts"])
        self.assert_nothing_published(result, *before)

    def test_lock_timeout_retries_then_fails(self):
        source = FakeSource()

        def stuck(key, start, end):
            raise ext.SourceLockTimeout("Lock timeout while reading")
        source.on_read = stuck
        result = run(self.settings, source)
        self.assertEqual(result["failure_class"], ext.FAILURE_LOCK_TIMEOUT)
        self.assertEqual(source.opened, self.settings["read"]["max_attempts"])

    def test_identity_is_checked_before_any_business_read(self):
        for identity, privileged in ((dict(IDENTITY, login="sa"), False), (dict(IDENTITY, database="OTHER"), False),
                                     (dict(IDENTITY, is_sysadmin=1), False)):
            source = FakeSource(identity=identity)
            before = self.snapshot()
            result = run(self.settings, source)
            self.assertEqual(result["failure_class"], ext.FAILURE_IDENTITY, identity)
            self.assertEqual(source.calls, [])
            self.assert_nothing_published(result, *before)
        allowed = copy.deepcopy(self.settings)
        allowed["identity"]["allow_privileged_identity"] = True
        result = run(allowed, FakeSource(identity=dict(IDENTITY, is_sysadmin=1)))
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["warning_count"], 1)

    def test_cash_sales_or_debit_notes_stop_the_run(self):
        for doc_type in ("CS", "DN"):
            source = FakeSource()
            source.other = {doc_type: 1}
            before = self.snapshot()
            result = run(self.settings, source)
            self.assertEqual(result["failure_class"], ext.FAILURE_UNSUPPORTED_DOCUMENTS)
            self.assert_nothing_published(result, *before)

    def test_unreadable_previous_feed_stops_the_run(self):
        self.archive.mkdir(parents=True)
        (self.archive / "sales_margin_feed.json").write_text("{not json", encoding="utf-8")
        result = run(self.settings, FakeSource())
        self.assertEqual(result["failure_class"], ext.FAILURE_PREVIOUS_FEED)

    def test_missing_drive_folder_is_a_delivery_failure_not_a_new_folder(self):
        settings = copy.deepcopy(self.settings)
        settings["output"]["sales_delivery_root"] = str(self.tmp / "not-mounted")
        result = run(settings, FakeSource())
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["delivery"]["sales"], ext.DELIVERY_FOLDER_MISSING)
        self.assertEqual(result["delivery_status"], ext.DELIVERY_FOLDER_MISSING)
        self.assertFalse((self.tmp / "not-mounted").exists())
        self.assertEqual(ext.main_exit_code(result), ext.EXIT_FAILED)

    def test_reruns_write_drive_files_in_place_never_renamed_over(self):
        # Drive for desktop keeps a renamed-over file as a stray "name (n)" copy in the My Drive
        # root (#117, Dec 2026), so each Drive file must stay the same file (same file ID).
        run(self.settings, FakeSource())
        finance = self.tmp / "finance"
        names = ["latest_manifest.json", "last_run_status.json"]
        before = {n: ((finance / n).stat().st_ino, (finance / n).read_bytes()) for n in names}
        result = run(self.settings, FakeSource())
        self.assertEqual(result["delivery"], {"finance": ext.DELIVERY_HANDED, "sales": ext.DELIVERY_HANDED})
        for name in names:
            self.assertEqual((finance / name).stat().st_ino, before[name][0], name)
            self.assertNotEqual((finance / name).read_bytes(), before[name][1], name + " was rewritten")
        self.assertEqual((finance / "latest_manifest.json").read_bytes(),
                         (self.archive / "latest_manifest.json").read_bytes())
        for folder in (finance, self.tmp / "sales"):
            self.assertFalse([p.name for p in folder.rglob("*.tmp")])

    def test_failed_archive_write_delivers_nothing(self):
        before = self.snapshot()
        original = stock.publish_verified_set
        calls = []

        def broken(entries, tag):
            if [Path(path).name for path, _ in entries] == [ext.LAST_RUN_STATUS_NAME]:
                return original(entries, tag)  # the status file goes through the same publish path
            calls.append(entries)
            raise OSError("disk full")
        stock.publish_verified_set = broken
        try:
            result = run(self.settings, FakeSource())
        finally:
            stock.publish_verified_set = original
        self.assertEqual(result["failure_class"], ext.FAILURE_LATEST)
        self.assertEqual(len(calls), 1)  # the archive set only; no Drive copy was tried
        self.assertEqual(tree(self.tmp / "sales"), before[2])

    def test_till_receipts_are_read_when_switched_on(self):
        settings = copy.deepcopy(self.settings)
        settings["extract"]["include_pos"] = True
        source = FakeSource()
        result = run(settings, source)
        self.assertEqual(result["status"], "success", result)
        nov = read_gz_csv(self.archive / "lines" / "ac2_sales_lines_2026-11.csv.gz")
        pos = [r for r in nov if r["doc_type"] == "POS"]
        self.assertEqual(len(pos), 5)
        self.assertTrue(all(r["outlet"] and not r["debtor_code"] for r in pos))

    def test_status_manifest_and_alert_carry_no_document_or_customer(self):
        settings = copy.deepcopy(self.settings)
        settings["alert"].update(webhook_enabled=True, webhook_url="https://alerts.example.com/hook",
                                 secret_env_var="XB_FAKE_ALERT_SECRET")
        sent = []
        env = dict(ENV, XB_FAKE_ALERT_SECRET="fake-secret")
        source = FakeSource()
        source.other = {"CS": 1}
        result = ext.run_once(settings, source=source, environ=env, clock=lambda: source.now, sleep=lambda s: None,
                              alert_transport=lambda url, headers, body, timeout: sent.append(body) or 200)
        self.assertEqual(result["alert_status"], ext.ALERT_SENT)
        ok = ext.run_once(settings, source=FakeSource(), environ=env, clock=lambda: source.now, sleep=lambda s: None,
                          alert_transport=lambda url, headers, body, timeout: sent.append(body) or 200)
        self.assertEqual(ok["alert_status"], ext.ALERT_NONE)
        texts = [b.decode() for b in sent]
        texts.append(json.dumps({k: v for k, v in ok.items() if not k.startswith("_")}, default=str))
        texts.append((self.archive / "latest_manifest.json").read_text(encoding="utf-8"))
        for text in texts:
            for needle in (CANARY_DOC, CANARY_COMPANY, "FAKE-DEBTOR", "ZZ_000001", "fake-secret"):
                self.assertNotIn(needle, text)
        payload = json.loads(texts[0])
        self.assertEqual(tuple(payload), ext.ALERT_PAYLOAD_KEYS)
        self.assertEqual(payload["failure_class"], ext.FAILURE_UNSUPPORTED_DOCUMENTS)


class ChangedSinceFinalTests(unittest.TestCase):
    """#246 L8-B: each night, count the documents of kept (Final) months that AutoCount changed
    after the month was last read, and the DO units not yet invoiced. Never re-read a month."""

    RUN1 = datetime(2027, 1, 10, 2, 40, tzinfo=SGT)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "finance").mkdir()
        self.settings = settings_for(self.tmp, finance_delivery_root=str(self.tmp / "finance"))
        self.archive = Path(self.settings["output"]["archive_root"])
        first = run(self.settings, FakeSource(now=self.RUN1))
        self.assertEqual(first["status"], "success", first)
        self.assertIn("2026-10", ext.final_months(self.feed()))
        self.oct_feed = next(m for m in self.feed()["months"] if m["month"] == "2026-10")
        self.oct_file = (self.archive / "lines" / "ac2_sales_lines_2026-10.csv.gz").read_bytes()

    def feed(self):
        return json.loads((self.archive / "sales_margin_feed.json").read_text(encoding="utf-8"))

    def manifest(self):
        return json.loads((self.archive / "latest_manifest.json").read_text(encoding="utf-8"))

    def edited_source(self, now):
        """67 October invoices and one cancelled October credit note edited after the first run
        read October (the shape the VM saw on 8 Dec 2026: 67 October invoices edited after 15 Nov)."""
        source = FakeSource(now=now)
        template = next(r for r in source.rows if r["DocType"] == "IV" and r["DocDate"].month == 10)
        for n in range(67):
            source.rows.append(dict(template, DocKey=900000 + n, DocNo="IV-2610-9%03d" % n,
                                    LastModified=datetime(2027, 1, 10, 15, 0) + timedelta(minutes=n)))
        source.cancelled.append(dict(template, DocType="CN", DocKey=990000, DocNo="CN-2610-9999",
                                     LastModified=datetime(2027, 1, 10, 9, 30)))
        source.delivered = [
            {"DocYear": 2026, "DocMonth": 11, "Location": "FAKE-LOC-WH", "DebtorCode": "FAKE-DEBTOR-WHOLESALE",
             "Documents": 1, "LineCount": 30, "Units": Decimal("100.00000000")},
            {"DocYear": 2026, "DocMonth": 11, "Location": "FAKE-LOC-WH", "DebtorCode": "FAKE-DEBTOR-KEY",
             "Documents": 1, "LineCount": 10, "Units": Decimal("88.00000000")},
            {"DocYear": 2026, "DocMonth": 8, "Location": "FAKE-LOC-WH", "DebtorCode": "FAKE-DEBTOR-KEY",
             "Documents": 1, "LineCount": 54, "Units": Decimal("226")},
        ]
        return source

    def test_edited_final_month_is_counted_shown_and_never_read_again(self):
        source = self.edited_source(datetime(2027, 1, 11, 2, 40, tzinfo=SGT))
        result = run(self.settings, source)
        self.assertEqual(result["status"], "success", result)
        # Never re-read: October stays kept, its window is not read and its file is unchanged.
        self.assertIn("2026-10", result["months_kept"])
        self.assertNotIn(datetime(2026, 10, 1), {c[1] for c in source.calls})
        self.assertEqual((self.archive / "lines" / "ac2_sales_lines_2026-10.csv.gz").read_bytes(), self.oct_file)
        # Counted against the time the first run read October.
        since = datetime(2027, 1, 10, 2, 40)
        self.assertIn(("changed_since_read", datetime(2026, 10, 1), datetime(2026, 11, 1), since), source.check_calls)
        self.assertEqual(result["changed_since_final"], {"2026-10": 68})
        manifest = self.manifest()
        entry = manifest["months"]["2026-10"]["changed_since_read"]
        self.assertEqual(entry, {"checked": True, "since": "2027-01-10T02:40:00", "basis": ext.READ_AT_RECORDED,
                                 "documents": 68, "by_doc_type": {"CN": 1, "IV": 67},
                                 "last_change": "2027-01-10T16:06:00", "cost": entry["cost"]})
        self.assertEqual(entry["cost"]["documents"], 67)  # the 67 invoices the kept file does not have
        self.assertEqual(manifest["changed_since_final"], {"2026-10": 68})
        self.assertTrue(any(w.startswith("2026-10: 68 document(s) changed") for w in manifest["warnings"]))
        # The feed marks the month and no figure moves.
        oct_feed = next(m for m in self.feed()["months"] if m["month"] == "2026-10")
        self.assertEqual(oct_feed["changed_since_final"], entry)
        # (issues carry each order's age in days, which moves with the date by design.)
        for key in ("status", "platforms", "whole", "items", "brands", "orders", "fee_items", "discount_items"):
            self.assertEqual(oct_feed[key], self.oct_feed[key], key)
        self.assertEqual(oct_feed["status"]["Shopee"]["state"], "final")
        # DO units not yet invoiced, counts only, sorted.
        self.assertEqual(manifest["data_checks"]["delivered_not_invoiced"], [
            {"month": "2026-08", "location": "FAKE-LOC-WH", "documents": 1, "lines": 54, "units": "226"},
            {"month": "2026-11", "location": "FAKE-LOC-WH", "documents": 2, "lines": 40, "units": "188.00"},
        ])
        self.assertNotIn("FAKE-DEBTOR", json.dumps(manifest), "the customer stays out of the manifest")
        self.assertEqual(manifest["data_checks"]["customer_group_unmatched"], 0)
        # The feed has them by channel and customer group (#292 row 139), and names no customer either.
        delivered = self.feed()["delivered_not_invoiced"]
        self.assertEqual((delivered["units"], delivered["months"]), (414.0, [
            {"month": "2026-08", "channel": "other", "customer_group": "key_account", "units": 226.0},
            {"month": "2026-11", "channel": "other", "customer_group": "key_account", "units": 88.0},
            {"month": "2026-11", "channel": "other", "customer_group": "wholesale", "units": 100.0}]))
        self.assertNotIn("FAKE-DEBTOR", json.dumps(delivered))
        # The next night: still kept, still counted from the same recorded read time.
        third = run(self.settings, self.edited_source(datetime(2027, 1, 12, 2, 40, tzinfo=SGT)))
        self.assertEqual(third["changed_since_final"], {"2026-10": 68})
        later = self.manifest()["months"]["2026-10"]
        self.assertEqual((later["source"], later["read_at_local"], later["changed_since_read"]["since"]),
                         ("kept", "2027-01-10T02:40:00", "2027-01-10T02:40:00"))

    def test_unchanged_final_month_counts_zero_and_raises_no_warning(self):
        result = run(self.settings, FakeSource(now=datetime(2027, 1, 11, 2, 40, tzinfo=SGT)))
        self.assertEqual((result["status"], result["changed_since_final"]), ("success", {}), result)
        manifest = self.manifest()
        self.assertEqual(manifest["months"]["2026-10"]["changed_since_read"]["documents"], 0)
        self.assertFalse(any("changed in AutoCount" in w for w in manifest["warnings"]))
        self.assertEqual(manifest["months"]["2026-12"]["read_at_local"], "2027-01-11T02:40:00")

    def test_first_run_after_the_change_falls_back_to_the_files_newest_change(self):
        # The manifest of a run before this change records no read time for a kept month.
        manifest = self.manifest()
        manifest["months"]["2026-10"] = {"source": "kept", "sha256": manifest["months"]["2026-10"]["sha256"]}
        (self.archive / "latest_manifest.json").write_bytes(stock.json_bytes(manifest))
        with FIXTURE.open(encoding="utf-8", newline="") as fh:
            newest = max(datetime.fromisoformat(r["last_modified"]) for r in csv.DictReader(fh)
                         if r["doc_date"].startswith("2026-10") and r["doc_type"] in ("IV", "CN") and r["last_modified"])
        result = run(self.settings, self.edited_source(datetime(2027, 1, 11, 2, 40, tzinfo=SGT)))
        self.assertEqual(result["status"], "success", result)
        entry = self.manifest()["months"]["2026-10"]
        self.assertEqual((entry["changed_since_read"]["basis"], entry["changed_since_read"]["since"]),
                         (ext.READ_AT_FROM_FILE, (newest + timedelta(seconds=1)).isoformat()))
        self.assertIsNone(entry["read_at_local"], "a fallback time is never recorded as a read time")
        self.assertEqual(result["changed_since_final"], {"2026-10": 68})

    def test_fallback_time_is_rounded_up_so_sub_second_saves_are_not_counted(self):
        # G2 M1: AutoCount keeps milliseconds (22:43:01.160) but the archived file keeps whole
        # seconds, so an unchanged month must not be counted against its own truncated time.
        root = self.tmp / "sub_second"
        (root / "finance").mkdir(parents=True)
        settings = settings_for(root, finance_delivery_root=str(root / "finance"))
        archive = Path(settings["output"]["archive_root"])

        def source(now):
            fake = FakeSource(now=now)
            for row in fake.rows:
                if row["LastModified"] is not None:
                    row["LastModified"] = row["LastModified"].replace(microsecond=160000)
            return fake

        self.assertEqual(run(settings, source(self.RUN1))["status"], "success")
        manifest = json.loads((archive / "latest_manifest.json").read_text(encoding="utf-8"))
        manifest["months"]["2026-10"] = {"source": "kept", "sha256": manifest["months"]["2026-10"]["sha256"]}
        (archive / "latest_manifest.json").write_bytes(stock.json_bytes(manifest))
        for day in (11, 12):
            result = run(settings, source(datetime(2027, 1, day, 2, 40, tzinfo=SGT)))
            self.assertEqual((result["status"], result["changed_since_final"]), ("success", {}), (day, result))
            entry = json.loads((archive / "latest_manifest.json").read_text(encoding="utf-8"))["months"]["2026-10"]
            self.assertEqual((entry["changed_since_read"]["basis"], entry["changed_since_read"]["documents"]),
                             (ext.READ_AT_FROM_FILE, 0), day)

    def test_month_read_at_rules(self):
        body = ext.render_lines(ext.to_line_rows("2026-10", fixture_rows()[:1], []))
        recorded = {"as_of_local": "2027-01-10T02:40:00", "months": {"2026-10": {"source": "kept",
                                                                             "read_at_local": "2026-12-01T02:40:00"}}}
        self.assertEqual(ext.month_read_at("2026-10", recorded, body),
                         (datetime(2026, 12, 1, 2, 40), ext.READ_AT_RECORDED))
        read_then = {"as_of_local": "2026-11-05T02:40:00", "months": {"2026-10": {"source": "read"}}}
        self.assertEqual(ext.month_read_at("2026-10", read_then, body),
                         (datetime(2026, 11, 5, 2, 40), ext.READ_AT_RECORDED))
        newest = fixture_rows()[0]["LastModified"]
        for manifest in (None, {"months": {"2026-10": {"source": "kept"}}}, {"months": {"2026-10": {"read_at_local": "x"}}},
                         {"months": "bad"}):
            self.assertEqual(ext.month_read_at("2026-10", manifest, body),
                             (newest + timedelta(seconds=1), ext.READ_AT_FROM_FILE), manifest)
        empty = ext.render_lines([])
        self.assertEqual(ext.month_read_at("2026-10", None, empty), (None, ext.READ_AT_UNKNOWN))
        self.assertEqual(ext.changed_summary(None, None, ext.READ_AT_UNKNOWN)["checked"], False)

    def test_check_queries_are_read_only_and_bind_their_markers(self):
        changed = ext.CHANGED_SINCE_READ_QUERY
        self.assertEqual(re.findall(r"(>=|<|>) \?", changed), [">=", "<", ">"] * 2)
        self.assertEqual(changed.count("?"), ext.CHECK_QUERIES["changed_since_read"][1])
        self.assertNotIn("Cancelled", changed, "a cancellation is a change too")
        self.assertIn("x.LastModified > ?", changed)
        delivered = ext.DELIVERED_NOT_INVOICED_QUERY
        self.assertEqual(delivered.count("?"), 0)
        self.assertIn("h.Cancelled = N'F'", delivered)
        self.assertIn("l.Qty - ISNULL(l.TransferedQty, 0) > 0", delivered)
        for text in (changed, delivered):
            ext.assert_read_only(text)
            self.assertIn(text, ext.all_query_texts().values())
        self.assertIn("changed_since_read", ext.queries_sha256())
        session = ext.SqlServerSession.__new__(ext.SqlServerSession)
        with self.assertRaises(ext.SourceReadError):
            session.read_check("changed_since_read", (1, 2, 3))


class CostMovedTests(unittest.TestCase):
    """#520 row 43: AutoCount works costs out again without saving the document. A kept (Final) month
    then says so and keeps its figures."""

    NOTE = "2026-10: AutoCount now has another cost for %d document(s) of this kept month"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "finance").mkdir()
        self.settings = settings_for(self.tmp, finance_delivery_root=str(self.tmp / "finance"))
        self.archive = Path(self.settings["output"]["archive_root"])

    def source(self, day):
        """The fixture with one till receipt moved into October, which has none."""
        source = FakeSource(now=datetime(2027, 1, day, 2, 40, tzinfo=SGT))
        receipt = next(r for r in source.rows if r["DocType"] == "POS")
        source.rows.append(dict(receipt, DocKey=880001, DocNo="POS-FAKE-OCT", DocDate=datetime(2026, 10, 9)))
        return source

    def first(self, include_pos=False):
        self.settings["extract"]["include_pos"] = include_pos
        self.assertEqual(run(self.settings, self.source(10))["status"], "success")
        self.before = self.october()

    def again(self, change=None, day=11):
        source = self.source(day)
        if change:
            change([r for r in source.rows if r["DocDate"].month == 10], source)
        result = run(self.settings, source)
        self.assertEqual((result["status"], "2026-10" in result["months_kept"]), ("success", True), result)
        self.manifest = json.loads((self.archive / "latest_manifest.json").read_text(encoding="utf-8"))
        return result

    def october(self):
        feed = json.loads((self.archive / "sales_margin_feed.json").read_text(encoding="utf-8"))
        return next(m for m in feed["months"] if m["month"] == "2026-10")

    def assert_nothing_moved(self, result):
        self.assertEqual(result["cost_moved_since_final"], {})
        self.assertFalse(any("another cost" in w for w in self.manifest["warnings"]))
        cost = self.october()["changed_since_final"]["cost"]
        self.assertEqual((cost["documents"], cost["change"], cost["then"]), (0, 0, cost["now"]))

    def test_a_cost_worked_out_again_is_reported_and_changes_no_figure(self):
        self.first()

        def dearer(october, _source):
            invoice = next(r for r in october if r["DocType"] == "IV" and r["Cost"] > 0)
            for r in october:
                if r["DocNo"] == invoice["DocNo"] and r["ItemCode"] == invoice["ItemCode"]:
                    r["Cost"] += Decimal("1.25")

        for day in (11, 12):  # said every night, not only the first
            result = self.again(dearer, day)
            self.assertEqual((result["cost_moved_since_final"], result["changed_since_final"]), ({"2026-10": 1}, {}))
            self.assertEqual(self.manifest["cost_moved_since_final"], {"2026-10": 1})
            self.assertTrue(any(w.startswith(self.NOTE % 1) for w in self.manifest["warnings"]))
            now = self.october()
            cost = now["changed_since_final"]["cost"]
            self.assertEqual((cost["documents"], cost["change"]), (1, 1.25))
            self.assertEqual(round(cost["now"] - cost["then"], 2), 1.25)
            for key in ("status", "platforms", "whole", "items", "brands", "orders"):
                self.assertEqual(now[key], self.before[key], key)

    def test_an_untouched_month_has_not_moved(self):
        self.first(include_pos=True)

        def noise(october, _source):
            october[0]["Cost"] += Decimal("0.00000004")  # less than AutoCount itself shows

        self.assert_nothing_moved(self.again())
        self.assert_nothing_moved(self.again(noise, 12))

    def test_moves_that_cancel_out_are_still_counted(self):
        self.first()

        def swap(october, _source):
            one, other = [next(r for r in october if r["DocNo"] == n) for n in sorted({r["DocNo"] for r in october if r["DocType"] == "IV"})[:2]]
            one["Cost"] += 2
            other["Cost"] -= 2

        self.assertEqual(self.again(swap)["cost_moved_since_final"], {"2026-10": 2})
        self.assertEqual(self.october()["changed_since_final"]["cost"]["change"], 0)

    def test_a_document_that_left_the_month_counts(self):
        self.first()

        def cancel(october, source):
            gone = next(r["DocNo"] for r in october if r["DocType"] == "IV" and r["Cost"] > 0)
            source.rows = [r for r in source.rows if r["DocNo"] != gone]

        self.assertEqual(self.again(cancel)["cost_moved_since_final"], {"2026-10": 1})

    def test_till_receipts_count_only_when_the_kept_file_has_them(self):
        def till(october, _source):
            receipt = next(r for r in october if r["DocType"] == "POS")
            receipt["Cost"] += 3

        for include_pos, moved in ((False, {}), (True, {"2026-10": 1})):
            with self.subTest(include_pos=include_pos):
                shutil.rmtree(self.archive, ignore_errors=True)
                self.first(include_pos)
                self.settings["extract"]["include_pos"] = True  # switched on later in the first case
                self.assertEqual(self.again(till)["cost_moved_since_final"], moved)

    def test_a_month_without_a_known_read_time_is_checked_too(self):
        body = ext.render_lines(ext.to_line_rows("2026-10", fixture_rows()[:1], []))
        self.assertEqual(ext.cost_moved(body, [])["documents"], 1)
        self.assertEqual(ext.cost_moved(ext.render_lines([]), []), {"documents": 0, "then": 0.0, "now": 0.0, "change": 0.0})
        session = FakeSession(FakeSource())
        checks = ext.SalesExtractRun._read_checks(session, lambda: {"2026-10": None})
        self.assertEqual((checks["changed"], list(checks["costs"])), ({}, ["2026-10"]))

    def test_the_queries_match_the_line_queries(self):
        for part in ("SUM(t.LocalTotalCost)", "CAST(t.Qty * t.UnitCost AS decimal(25, 8))"):
            self.assertIn(part, ext.COST_NOW_QUERY)
        for name in ("cost_now", "pos_cost_now"):
            text, markers = ext.CHECK_QUERIES[name]
            ext.assert_read_only(text)
            self.assertEqual((text.count("?"), text.count("Cancelled = N'F'")), (markers, markers // 2))
        self.assertIn("-SUM(s.Qty * s.Cost)", ext.POS_COST_NOW_QUERY)
        self.assertIn("s.DocType = N'OS'", ext.POS_COST_NOW_QUERY)

    TABLES = {
        "IV": ("DocKey DocNo DocDate Cancelled", [
            (1, "IV-1", "2026-10-01", "F"), (2, "IV-2", "2026-10-31", "F"), (3, "IV-NEXT", "2026-11-01", "F"), (4, "IV-BEFORE", "2026-09-30", "F"),
            (5, "IV-CANCELLED", "2026-10-15", "T")]),
        "IVDTL": ("DocKey ItemCode Qty LocalSubTotalExTax LocalTotalCost", [
            (1, "SKU-A", 2, 90, 40), (1, "SKU-B", 1, 50, 5), (2, "SKU-A", 1, 45, 21), (3, "SKU-A", 1, 45, 20), (4, "SKU-A", 1, 45, 20), (5, "SKU-A", 1, 45, 20)]),
        "CN": ("DocKey DocNo DocDate Cancelled", [
            (11, "CN-1", "2026-10-20", "F"), (12, "CN-NEXT", "2026-11-01", "F"), (13, "CN-CANCELLED", "2026-10-20", "T")]),
        "CNDTL": ("DocKey ItemCode Qty LocalSubTotalExTax UnitCost", [(11, "SKU-A", 2, 90, 20), (12, "SKU-A", 1, 45, 20), (13, "SKU-A", 1, 45, 20)]),
        "Pos": ("DocKey DocNo DocDate TerminalID Cancelled", [
            (21, "POS-1", "2026-10-31", 1, "F"), (22, "POS-NEXT", "2026-11-01", 1, "F"), (23, "POS-CANCELLED", "2026-10-31", 1, "T")]),
        "PosDtl": ("DocKey ItemCode Qty SubTotalExTax", [(21, "SKU-A", 1, 45), (22, "SKU-A", 1, 45), (23, "SKU-A", 1, 45)]),
        # The till's stock ledger also has an item that is not on the receipt, and a row of another kind of document.
        "StockDTL": ("DocKey DocType ItemCode Qty Cost", [
            (21, "OS", "SKU-A", -1, 20), (21, "OS", "SKU-NOT-ON-RECEIPT", -1, 7), (21, "XX", "SKU-A", -1, 100), (22, "OS", "SKU-A", -1, 20), (23, "OS", "SKU-A", -1, 20)]),
        "PosTerminal": ("TerminalID Outlet StockLocation", [(1, "FAKE-OUTLET", "FAKE-SHOP")]),
        "Debtor": ("AccNo CompanyName", []), "Item": ("ItemCode Description ItemGroup ItemCategory ItemBrand", []),
    }

    def test_the_queries_give_the_costs_of_the_line_queries(self):
        """Both pairs run on the same made-up tables: the sign of a credit note, the first and last day of the month,
        cancelled documents, and what a till receipt does not have."""
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for table, (columns, rows) in self.TABLES.items():
            more = " LastModified DebtorCode UDF_OrderId UDF_MpOrderId" if table in ("IV", "CN") else " Location" if table in ("IVDTL", "CNDTL") else ""
            db.execute(f"CREATE TABLE {table} ({', '.join((columns + more).split())})")
            for row in rows:
                db.execute(f"INSERT INTO {table} ({', '.join(columns.split())}) VALUES ({', '.join('?' * len(row))})", row)

        def costs(query):
            """{document: cost}. SQLite knows neither N'', dbo. nor COUNT_BIG."""
            text = query.replace("N'", "'").replace("dbo.", "").replace("COUNT_BIG", "COUNT")
            cursor = db.execute(text, ("2026-10-01", "2026-11-01") * (query.count("?") // 2))
            names, sums = [column[0] for column in cursor.description], {}
            for row in (dict(zip(names, values)) for values in cursor):
                sums[row["DocNo"]] = sums.get(row["DocNo"], 0) + row["Cost"]
            return sums

        for lines, now, wanted in ((ext.INVOICE_LINES_QUERY, ext.COST_NOW_QUERY, {"IV-1": 45, "IV-2": 21, "CN-1": -40}),
                                   (ext.POS_LINES_QUERY, ext.POS_COST_NOW_QUERY, {"POS-1": 20})):
            self.assertEqual((costs(lines), costs(now)), (wanted, wanted))


def cents(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def with_book(source, book, cancelled=()):
    """Put a made-up stock book beside the fixture's sales: its sales lines and its rows for the overseas queries.
    Invoice costs are whole cents a line, as in AutoCount; till costs are not. cancelled: invoices of delivery orders."""
    movements = source.stock_rows("stock_movements")
    template = next(r for r in source.rows if r["DocType"] == "IV")
    lines = [(m.doc_type, m.doc_key, m.item, m.location, m.day, -m.qty, -m.qty * m.cost, m.doc_no) for m in book.movements]
    orders = {m.dtl_key: m for m in book.movements if m.doc_type == "DO"}
    links = [link for link in book.links if link.doc_no not in cancelled]
    lines += [("IV", k.doc_key, k.item, k.location, book.invoiced[k.doc_key], k.units, k.units * orders[k.order_line].cost, k.doc_no)
              for k in links]
    for kind, doc, item, location, day, qty, cost, doc_no in lines:
        if kind in ("IV", "CN", "OS"):
            source.rows.append(dict(
                template, DocType="POS" if kind == "OS" else kind, DocKey=doc, DocNo=doc_no, DocDate=day.replace(hour=0, minute=0),
                LastModified=day, OrderId=None, MpOrderId=None, DebtorCode="FAKE-DEBTOR-WHOLESALE", CompanyName="Example Trading",
                ItemCode=item, ItemDescription=item, ItemGroup="FAKE-STOCK", Location=location, Outlet="FAKE-OUTLET-MG",
                Qty=qty, SubTotal=100 * qty, Cost=cost if kind == "OS" else cents(cost)))
    source.ledger = {
        "stock_movements": movements + [
            {"StockDTLKey": 10000 + m.key, "DocType": m.doc_type, "DocKey": m.doc_key, "DtlKey": m.dtl_key, "DocDate": m.day,
             "ItemCode": m.item, "Location": m.location, "Qty": m.qty, "Cost": m.cost, "TotalCost": m.value, "DocNo": m.doc_no,
             "OrderRef": m.order_ref} for m in book.movements],
        "overseas_receipts": [{"DocType": r.doc_type, "DocNo": r.doc_no, "DtlKey": r.dtl_key, "Amount": r.amount} for r in book.receipts],
        "item_costs": [{"ItemCode": item, "Cost": cost} for item, cost in book.item_costs.items()],
        "order_links": [{"DocKey": k.doc_key, "DocNo": k.doc_no, "ItemCode": k.item, "Location": k.location, "OrderLine": k.order_line,
                         "Units": k.units, "DocDate": k.day} for k in links]}
    return source


class OverseasCostTests(unittest.TestCase):
    """#520 row 66: whole nights with goods from overseas suppliers, through the real builder. October is kept from the
    second night on; December and January are open. All prices are made up."""

    OCTOBER, JANUARY = datetime(2026, 10, 5), datetime(2027, 1, 6)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.start()

    def start(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        (self.tmp / "finance").mkdir(parents=True)
        self.settings = settings_for(self.tmp, finance_delivery_root=str(self.tmp / "finance"))
        self.settings["extract"]["include_pos"] = True
        self.archive = Path(self.settings["output"]["archive_root"])

    def night(self, book, day=10, change=None, **kw):
        source = with_book(FakeSource(now=datetime(2027, 1, day, 2, 40, tzinfo=SGT)), book, **kw)
        if change:
            change(source)
        result = run(self.settings, source)
        self.assertEqual(result["status"], "success", result)
        self.manifest = json.loads((self.archive / "latest_manifest.json").read_text(encoding="utf-8"))
        self.feed = json.loads((self.archive / "sales_margin_feed.json").read_text(encoding="utf-8"))
        self.check = json.loads((self.archive / ext.OVERSEAS_CHECK_NAME).read_text(encoding="utf-8"))
        return result

    def path(self, month):
        return self.archive / "lines" / ("ac2_sales_lines_%s.csv.gz" % month)

    def lines(self, month):
        """{(doc no, item): (AutoCount's cost, what was added)} of the book's sales."""
        return {(r["doc_no"], r["item_code"]): (Decimal(r["cost"]), Decimal(r["cost_added"]))
                for r in read_gz_csv(self.path(month)) if r["item_code"].startswith("X")}

    def added(self, month):
        return {key[0]: added for key, (_, added) in self.lines(month).items()}

    def warned(self, text):
        return [w for w in self.manifest["warnings"] if w.startswith("overseas_cost: ") and text in w]

    # 9
    def test_a_delivery_orders_part_lands_in_the_invoices_month(self):
        book = Book()
        book.start = datetime(2026, 12, 30)
        book.overseas("X", 20, "50")  # 2.00 a unit short
        whole, pieces, _never = book.order("X", 2), book.order("X", 5), book.order("X", 1)
        book.start = datetime(2026, 12, 31)
        same_month, first = book.invoice(whole, "X", 2), book.invoice(pieces, "X", 1)
        book.start = self.JANUARY
        second, undone = book.invoice(pieces, "X", 4), book.invoice(pieces, "X", 4)
        self.night(book, cancelled=("FAKE-IV-%s" % undone,))
        self.assertEqual(self.added("2026-12"), {"FAKE-IV-%s" % same_month: 4, "FAKE-IV-%s" % first: 2})
        self.assertEqual(self.added("2027-01"), {"FAKE-IV-%s" % second: 8})
        self.assertEqual(self.warned(""), [])

    # 10
    def test_an_impossible_till_cost_shows_the_average_until_autocount_is_right(self):
        wild = Decimal("40000000000.12")

        def book(wrong):
            b, self.bad = Book(), []
            for start in (self.OCTOBER, self.JANUARY):
                b.start = start
                b.overseas("X", 10, "50")
                b.sale("X", 1)
                self.bad.append("FAKE-OS-%s" % b.sale("X", 2, kind="OS"))
                if wrong:
                    b.movements[-1] = b.movements[-1]._replace(cost=wild, value=-2 * wild)
                b.sale("X", 1)
            return b

        for nights in ((True, False), (False, True)):  # wrong, then put right; and the other way round
            with self.subTest(nights=nights):
                self.start()
                for n, wrong in enumerate(nights):
                    result = self.night(book(wrong), 10 + n)
                    self.assertEqual(result["cost_moved_since_final"], {})
                    named = {f["doc_no"] for f in self.check["findings"] if f["kind"] == "impossible_cost"}
                    self.assertEqual(named, set(self.bad) if wrong else set())
                    self.assertEqual(len(self.warned("impossible cost in AutoCount")), wrong)
                    self.assertEqual(self.manifest["data_checks"]["overseas_cost"]["impossible_costs"], 2 if wrong else 0)
                    for month in ("2026-10", "2027-01"):
                        for cost, more in self.lines(month).values():
                            self.assertIn(cents(cost + more), (50, 100), month)
                    # The note's amounts leave the replaced cost out.
                    self.assertTrue(all(0 <= m["all_channels"] <= 8 for m in self.feed["cost_added"]), self.feed["cost_added"])

    def test_an_impossible_cost_before_the_first_reported_month_is_not_said_every_night(self):
        book = Book()
        book.start = datetime(2026, 7, 1)
        book.opening("X", 5, "30")
        book.sale("X", 1, kind="OS")
        book.movements[-1] = book.movements[-1]._replace(cost=Decimal("900000"))
        self.night(book)
        self.assertEqual((self.warned(""), self.check["findings"]), ([], []))

    # 11
    ITEMS = ["X%d" % n for n in range(12)]

    def ledger(self, corrected=(), new_right=False, low=True):
        """October and January, each with a receipt of every item, one invoice of 12 lines, a till sale and a return.
        corrected: receipts already at the full price. new_right: those of January come in right."""
        book, right = Book(low), Book(False)
        for b in (book, right):
            for start in (self.OCTOBER, self.JANUARY):
                b.start = start
                for n, item in enumerate(self.ITEMS):
                    full = (start == self.JANUARY and new_right) or n in corrected
                    b.overseas(item, 7, "%d.37" % (31 + n), low=b.low and not full)
                invoice = b._doc()
                for n, item in enumerate(self.ITEMS):
                    b.sale(item, 1 + n % 3, doc=invoice)
                b.sale("X1", 1, kind="OS")
                b.sale("X2", 1, ref="ORDER-%s" % start.month)
                b.back("X2", 1, ref="ORDER-%s" % start.month)
        return book, {(m.doc_no, m.item): -m.qty * m.cost for m in right.movements if m.doc_type in ("IV", "CN", "OS")}

    def assert_right(self, month, wanted):
        lines = self.lines(month)
        self.assertEqual(len(lines), 15)
        for key, (cost, more) in lines.items():
            self.assertLessEqual(abs(cost + more - wanted[key]), Decimal("0.01"), key)

    def test_whatever_autocount_corrects_the_open_month_is_right_and_the_kept_one_is_left(self):
        cases = (("nothing", {}, True), ("the setting, for new receipts", {"new_right": True}, True),
                 ("everything, worked out again", {"low": False}, False), ("some receipts", {"corrected": (0, 3, 7)}, True))
        for name, change, still_added in cases:
            with self.subTest(name):
                self.start()
                before, wanted = self.ledger()
                self.night(before)
                self.assert_right("2026-10", wanted)
                kept = self.path("2026-10").read_bytes()
                october = next(m for m in self.feed["months"] if m["month"] == "2026-10")
                result = self.night(self.ledger(**change)[0], 11)
                self.assertIn("2026-10", result["months_kept"])
                self.assertEqual(self.path("2026-10").read_bytes(), kept)
                self.assertEqual(result["cost_moved_since_final"], {})
                self.assert_right("2027-01", wanted)
                self.assertEqual(any(more for _, more in self.lines("2027-01").values()), still_added)
                again = next(m for m in self.feed["months"] if m["month"] == "2026-10")
                self.assertEqual((again["whole"], again["status"]), (october["whole"], october["status"]))
                self.assertEqual(self.warned("are estimates"), [])

    def test_receipts_corrected_but_costs_not_worked_out_again_is_said(self):
        low, _ = self.ledger()
        right, _ = self.ledger(low=False)
        self.night(low)
        self.assertEqual(self.manifest["data_checks"]["overseas_cost"]["first_estimate_share"], 0)
        low.movements = [b if b.doc_type == "GR" else a for a, b in zip(low.movements, right.movements)]
        for day in (11, 12):  # every night, against the first night's share
            result = self.night(low, day)
            self.assertEqual(len(self.warned("are estimates")), 1)
            self.assertIn("being corrected", self.feed["cost_note"])
            self.assertIn("2026-10", result["cost_moved_since_final"])

    def test_a_correction_by_a_value_adjustment_is_named_and_not_added_on_top(self):
        def book(adjusted):
            b = Book()
            b.start = self.OCTOBER
            b.overseas("X", 10, "50")
            b.sale("X", 2)
            b.start = self.JANUARY
            if adjusted:
                b.value_only("X", "16")
                b.v[("X", "HQ")] += 16
            b.sale("X", 3)
            return b
        self.night(book(False))
        self.assertEqual(self.lines("2027-01"), {("FAKE-IV-3", "X"): (144, 6)})
        result = self.night(book(True), 11)
        self.assertEqual(self.lines("2027-01"), {("FAKE-IV-4", "X"): (150, 0)})
        self.assertEqual(result["cost_moved_since_final"], {})
        self.assertEqual(len(self.warned("change a value without a quantity (items X)")), 1)

    # 8, the third part
    def test_a_sale_the_stock_ledger_does_not_know_is_named(self):
        book = Book()
        book.start = self.JANUARY
        book.overseas("X", 10, "50")
        book.sale("X", 1)

        def forget(source):
            source.ledger["stock_movements"] = [m for m in source.ledger["stock_movements"] if m["DocNo"] != "FAKE-IV-2"]
        self.night(book, change=forget)
        self.assertEqual(self.lines("2027-01"), {("FAKE-IV-2", "X"): (48, 0)})
        self.assertEqual([r["doc_no"] for r in self.check["sales_without_movement"]], ["FAKE-IV-2"])
        self.assertEqual(len(self.warned("1 sale line(s) have a cost but no stock movement")), 1)

    def test_status_and_manifest_name_items_and_no_document(self):
        book = Book()
        book.start = self.JANUARY
        book.overseas("X", 10, "50")
        book.receipts[0] = book.receipts[0]._replace(amount=Decimal("900"))  # does not look right
        book.sale("X", 1)
        result = self.night(book)
        self.assertEqual(len(self.warned("1 overseas receipt line(s) do not look right")), 1)
        self.assertIn("FAKE-GR-1", json.dumps(self.check))
        for text in (json.dumps({k: v for k, v in result.items() if k != "_warnings"}, default=str), json.dumps(result["_warnings"]),
                     *(p.read_text(encoding="utf-8") for p in (self.tmp / "finance").glob("*.json") if p.name != "sales_margin_feed.json")):
            self.assertNotIn("FAKE-GR-", text)
            self.assertNotIn("FAKE-IV-", text)
        self.assertFalse(list((self.tmp / "finance").rglob(ext.OVERSEAS_CHECK_NAME)))

    # 13
    def test_a_kept_file_without_the_column_is_read_again_once(self):
        book, wanted = self.ledger()
        self.night(book, change=lambda source: source.ledger.update(overseas_receipts=[]))
        old = read_gz_csv(self.path("2026-10"))
        text = io.StringIO(newline="")
        writer = csv.DictWriter(text, [c for c in ext.EXTRACT_COLUMNS if c != "cost_added"], extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(old)
        self.path("2026-10").write_bytes(gzip.compress(text.getvalue().encode("utf-8"), mtime=0))
        before = {m["month"]: m for m in self.feed["months"]}
        result = self.night(book, 11)
        self.assertIn("2026-10", result["months_read"])
        self.assert_right("2026-10", wanted)
        after = {m["month"]: m for m in self.feed["months"]}
        self.assertEqual(after["2026-10"]["status"], before["2026-10"]["status"])  # still Final, not "restated"
        kept = self.path("2026-10").read_bytes()
        result = self.night(book, 12)
        self.assertIn("2026-10", result["months_kept"])
        self.assertEqual(self.path("2026-10").read_bytes(), kept)

    # 14
    def test_a_real_cost_change_without_overseas_goods_is_still_found_to_the_cent(self):
        book, _ = self.ledger()
        self.night(book)

        def dearer(source):
            row = next(r for r in source.rows if r["DocType"] == "IV" and r["DocDate"].month == 10 and r["DebtorCode"] != "FAKE-DEBTOR-WHOLESALE"
                       and r["Cost"])
            row["Cost"] += Decimal("0.01")
        self.assertEqual(self.night(book, 11, dearer)["cost_moved_since_final"], {"2026-10": 1})

    def test_a_real_cost_change_of_overseas_goods_is_found_past_the_rounding(self):
        book, _ = self.ledger()
        self.night(book)
        for more, moved in (("0.02", {}), ("0.03", {"2026-10": 1})):  # a document of one line: two cents may be rounding
            def dearer(source, more=more):
                row = next(r for r in source.rows if r["DocType"] == "POS" and r["ItemCode"] == "X1")
                row["Cost"] += Decimal(more)
            self.assertEqual(self.night(book, 11, dearer)["cost_moved_since_final"], moved)

    def test_goods_sold_before_their_receipt_was_keyed_get_no_wild_cost(self):
        """The receipt is keyed after nine sales, with the day the goods came, and those sales keep the item list's cost."""
        for listed in ("53", "54"):  # what is left in the book is close to nil, and below nil
            with self.subTest(listed=listed):
                self.start()
                book = Book(item_costs={"X": Decimal(listed)})
                book.start = self.JANUARY
                for _ in range(9):
                    book.sale("X", 1)
                book.overseas("X", 10, "50")  # 2.00 a unit short
                book.movements[-1] = book.movements[-1]._replace(day=datetime(2027, 1, 5))
                sale = book.sale("X", 1)
                self.night(book)
                cost, more = self.lines("2027-01")[("FAKE-IV-%s" % sale, "X")]
                self.assertEqual(cost, 48)
                self.assertTrue(0 <= more <= 2, more)
                january = next(m for m in self.feed["cost_added"] if m["month"] == "2027-01")
                self.assertTrue(0 <= january["all_channels"] <= 20, january)  # never more than the receipt lacked

    def test_what_the_limit_cuts_is_in_the_note_of_its_month(self):
        """98 of 100 units sell at the item list's cost, so nearly all that the receipt lacked is on the 2 units left. The
        limit gives the sale of one its normal share, and the note names December for the rest."""
        book = Book(item_costs={"X": Decimal("48.40")})
        book.start = datetime(2026, 12, 10)
        for _ in range(98):
            book.sale("X", 1)
            book.movements[-1] = book.movements[-1]._replace(cost=Decimal("48.40"))
        book.overseas("X", 100, "50")
        book.movements[-1] = book.movements[-1]._replace(day=datetime(2026, 12, 9))
        book.sale("X", 1)
        self.night(book)
        december = next(m for m in self.feed["cost_added"] if m["month"] == "2026-12")
        self.assertLessEqual(december["all_channels"], 2)
        self.assertGreater(december["points_at_most"], 0.05)
        self.assertRegex(self.feed["cost_note"], r" In December 2026, S\$\d+\.\d\d of cost could not be followed to a receipt, "
                                                 r"so its margin could be off by up to \d+\.\d\d points\.$")

    def test_an_order_counts_in_the_note_of_its_invoices_month_and_never_more_than_is_missing(self):
        """90 of 100 units left without a part, so 200.00 is on 10 units. 9 go on an order of 30 December that is invoiced
        in January, and the last one is sold in January (#520 row 82)."""
        book = Book(item_costs={"X": Decimal("48.40")})
        book.start = datetime(2026, 10, 5)
        book.overseas("X", 100, "50")

        def at(made, cost, day):
            book.movements[-1] = book.movements[-1]._replace(cost=Decimal(cost), day=day)
            return made
        for _ in range(90):
            at(book.sale("X", 1), "48.40", book.movements[-1].day)
        line = at(book.order("X", 9), "44.40", datetime(2026, 12, 30))
        book.invoice(line, "X", 9, day=self.JANUARY)
        at(book.sale("X", 1), "44.40", self.JANUARY)
        with mock.patch.object(ext.OverseasCosts, "for_builder", autospec=True, side_effect=ext.OverseasCosts.for_builder) as told:
            self.night(book)
        months = ext.OverseasCosts.for_builder(*told.call_args.args)["months"]
        off = {month: Decimal(c["could_be_off"]) for month, c in months.items()}
        self.assertEqual(off["2026-12"], 0)
        self.assertTrue(170 < off["2027-01"] <= 200, off)

    def test_a_damaged_file_of_an_open_month_is_read_again_and_of_a_kept_month_stops_the_night(self):
        book, wanted = self.ledger()
        self.night(book)
        whole = self.path("2026-10").read_bytes()
        for damage in (b"", bytes(200), whole[:10], whole[:100]):  # a stopped write or a power cut
            with self.subTest(damage=damage[:4], length=len(damage)):
                self.path("2027-01").write_bytes(damage)
                self.night(book, 11)
                self.assert_right("2027-01", wanted)
                self.path("2026-10").write_bytes(damage)
                feed = (self.archive / "sales_margin_feed.json").read_bytes()
                result = run(self.settings, with_book(FakeSource(now=datetime(2027, 1, 12, 2, 40, tzinfo=SGT)), book))
                self.assertEqual(result["status"], "failed")
                self.assertEqual((self.archive / "sales_margin_feed.json").read_bytes(), feed)
                self.path("2026-10").write_bytes(whole)

    def test_a_failed_stock_query_stops_the_night(self):
        """Without the stock movements every margin would quietly go back to reading too high."""
        class Broken(FakeSession):
            def read_check(self, key, params):
                if key == "stock_movements":
                    raise ext.SourceReadError("made-up failure")
                return super().read_check(key, params)
        source = FakeSource()
        source.open_session = lambda: Broken(source)
        result = run(self.settings, source)
        self.assertEqual((result["status"], result["failure_class"]), ("failed", ext.FAILURE_SOURCE))
        self.assertFalse(self.path("2026-10").exists())


class OverseasQueryTests(unittest.TestCase):
    """The four queries on made-up tables (SQLite)."""

    TABLES = {
        "StockDTL": ("StockDTLKey DocType DocKey DtlKey DocDate ItemCode Location Qty Cost TotalCost", [
            (1, "GR", 1, 11, "2026-10-01", "X", "HQ", 5, 48, 240), (2, "IV", 1, 21, "2026-10-02", "X", "HQ", -1, 48, -48),
            (3, "OS", 1, 31, "2026-10-02", "X", "SHOP", -1, 48, -48), (4, "CN", 1, 41, "2026-10-03", "X", "HQ", 1, 48, 48),
            (5, "SA", 1, 51, "2026-10-04", "X", "HQ", 0, 6, 6)]),
        "IV": ("DocKey DocNo DocDate UDF_MpOrderId Cancelled", [
            (1, "IV-1", "2026-10-02", "M-1", "F"), (2, "IV-2", "2026-10-05", None, "F"), (3, "IV-UNDONE", "2026-10-05", None, "T")]),
        "CN": ("DocKey DocNo UDF_MpOrderId", [(1, "CN-1", "M-1")]), "Pos": ("DocKey DocNo", [(1, "POS-1")]),
        "GR": ("DocKey DocNo CurrencyCode Cancelled", [(1, "GR-1", "USD", "F"), (2, "GR-LOCAL", "SGD", "F"), (3, "GR-CANCELLED", "USD", "T")]),
        "GRDTL": ("DocKey DtlKey LocalSubTotal", [(1, 11, 250), (2, 12, 10), (3, 13, 10)]),
        "PI": ("DocKey DocNo CurrencyCode Cancelled", [(1, "PI-1", "EUR", "F"), (2, "PI-LOCAL", "SGD", "F")]),
        "PIDTL": ("DocKey DtlKey LocalSubTotal", [(1, 61, 25), (2, 62, 10)]),
        "ItemUOM": ("ItemCode UOM Rate Cost", [("X", "UNIT", 1, 50), ("X", "BOX", 12, 600), ("Y", "UNIT", 1, 0)]),
        "IVDTL": ("DocKey DtlKey ItemCode Location", [(1, 21, "X", "HQ"), (2, 22, "X", "HQ"), (3, 23, "X", "HQ")]),
        "DocTransfer": ("ToDocType FromDocType ToDocDtlKey FromDocDtlKey Qty", [
            ("IV", "DO", 22, 71, 2), ("IV", "DO", 23, 71, 2), ("IV", "SO", 21, 81, 1), ("PI", "DO", 22, 82, 1)]),
    }

    def rows(self, name):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for table, (columns, rows) in self.TABLES.items():
            db.execute("CREATE TABLE %s (%s)" % (table, ", ".join(columns.split())))
            db.executemany("INSERT INTO %s VALUES (%s)" % (table, ", ".join("?" * len(columns.split()))), rows)
        text, markers = ext.CHECK_QUERIES[name]
        self.assertEqual((markers, text.count("?")), (0, 0))
        cursor = db.execute(re.sub(r"\bN'", "'", text).replace("dbo.", ""))
        return [dict(zip([c[0] for c in cursor.description], row)) for row in cursor]

    def test_every_movement_once_with_the_number_and_order_of_its_own_kind_of_document(self):
        rows = sorted(self.rows("stock_movements"), key=lambda r: r["StockDTLKey"])
        self.assertEqual([(r["DocType"], r["DocNo"], r["OrderRef"]) for r in rows],
                         [("GR", None, None), ("IV", "IV-1", "M-1"), ("OS", "POS-1", None), ("CN", "CN-1", "M-1"), ("SA", None, None)])
        self.assertEqual((rows[4]["Qty"], rows[4]["TotalCost"]), (0, 6))

    def test_only_standing_receipts_in_another_currency(self):
        self.assertEqual([(r["DocType"], r["DocNo"], r["DtlKey"], r["Amount"]) for r in self.rows("overseas_receipts")],
                         [("GR", "GR-1", 11, 250), ("PI", "PI-1", 61, 25)])

    def test_the_cost_of_one_stock_unit(self):
        self.assertEqual(self.rows("item_costs"), [{"ItemCode": "X", "Cost": 50}])

    def test_only_delivery_order_lines_on_invoices_that_stand(self):
        self.assertEqual(self.rows("order_links"), [
            {"DocKey": 2, "DocNo": "IV-2", "ItemCode": "X", "Location": "HQ", "OrderLine": 71, "Units": 2,
             "DocDate": "2026-10-05"}])


class ChannelArrivalTests(unittest.TestCase):
    """#520 row 11a: when SiteGiant last created an invoice per sales channel, in the manifest (times only)."""

    NOW = datetime(2026, 12, 1, 2, 40, tzinfo=SGT)
    CREATED = {
        "FAKE-DEBTOR-SHOPEE": [datetime(2026, 11, 29, 9, 0), datetime(2026, 11, 30, 21, 15, 7, 160000)],
        "FAKE-DEBTOR-LAZADA": [datetime(2026, 11, 28, 14, 5)],
        "FAKE-DEBTOR-SHOPIFY": [datetime(2026, 11, 30, 8, 30)],
        "FAKE-DEBTOR-WHOLESALE": [datetime(2026, 12, 1, 1, 0)],
    }

    def manifest(self, created):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "finance").mkdir()
        source = FakeSource(now=self.NOW)
        source.created = created
        result = run(settings_for(tmp, finance_delivery_root=str(tmp / "finance")), source)
        self.assertEqual(result["status"], "success", result)
        return json.loads((tmp / "finance" / "latest_manifest.json").read_text(encoding="utf-8")), source

    def test_the_manifest_carries_each_channels_newest_created_time_only(self):
        manifest, source = self.manifest(self.CREATED)
        # Whole seconds, SGT, and nothing but the three channel names and their times.
        self.assertEqual(manifest["data_checks"]["channel_last_invoice"], {
            "shopee": "2026-11-30T21:15:07", "lazada": "2026-11-28T14:05:00", "shopify": "2026-11-30T08:30:00"})
        asked = [c[1] for c in source.check_calls if c[0] == "newest_invoice_created"]
        self.assertEqual(sorted(asked), ["FAKE-DEBTOR-LAZADA", "FAKE-DEBTOR-SHOPEE", "FAKE-DEBTOR-SHOPIFY"])
        self.assertNotIn("FAKE-DEBTOR", json.dumps(manifest["data_checks"]))

    def test_a_channel_with_no_invoice_is_null_and_the_run_still_succeeds(self):
        created = dict(self.CREATED)
        del created["FAKE-DEBTOR-LAZADA"]
        manifest, _ = self.manifest(created)
        block = manifest["data_checks"]["channel_last_invoice"]
        self.assertIsNone(block["lazada"])
        self.assertEqual(block["shopee"], "2026-11-30T21:15:07")

    def test_a_channel_with_two_accounts_takes_the_newest_and_an_unset_channel_is_null(self):
        raw = json.loads(BUILDER_SETTINGS.read_text(encoding="utf-8"))
        raw["platforms"]["FAKE-DEBTOR-SHOPEE-2"] = "Shopee"
        raw["views"] = [v for v in raw["views"] if v["name"] != "shopify"]
        raw["weekly_report_views"] = [v for v in raw["weekly_report_views"] if v != "shopify"]
        raw["views"][0]["debtor_codes"].append("FAKE-DEBTOR-SHOPEE-2")
        accounts = ext.channel_accounts(ext.model.load_settings(raw))
        self.assertEqual(accounts, {"shopee": ("FAKE-DEBTOR-SHOPEE", "FAKE-DEBTOR-SHOPEE-2"),
                                    "lazada": ("FAKE-DEBTOR-LAZADA",), "shopify": ()})
        rows = {"shopee": [{"LastCreated": datetime(2026, 11, 30, 1, 0)}, {"LastCreated": datetime(2026, 11, 30, 2, 0)}],
                "lazada": [{"LastCreated": None}], "shopify": []}
        self.assertEqual(ext.arrival_summary(rows), {"shopee": "2026-11-30T02:00:00", "lazada": None, "shopify": None})

    def test_the_query_reads_the_created_time_of_live_invoices_only(self):
        text = ext.NEWEST_INVOICE_CREATED_QUERY
        ext.assert_read_only(text)
        self.assertIn("MAX(x.CreatedTimeStamp)", text)
        self.assertIn("FROM dbo.IV AS x", text)
        self.assertIn("x.Cancelled = N'F'", text)
        # #520 row 17: one channel's own customer account. Without it every channel shows the newest invoice of all.
        where = text.split(" WHERE ")[1]
        self.assertEqual(where.split(" AND "), ["x.Cancelled = N'F'", "x.DebtorCode = ?"])
        # Most invoices are changed again days later, so the last-change time never shows arrival.
        self.assertNotIn("LastModified", text)
        self.assertEqual(text.count("?"), ext.CHECK_QUERIES["newest_invoice_created"][1])
        self.assertIn("newest_invoice_created", ext.queries_sha256())


class ItemBrandTests(unittest.TestCase):
    """#292: a kept month's file keeps the brand each item had when the month was read. The job reads the item
    list every night, so an item whose brand was filled later moves to that brand in every month."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "finance").mkdir()
        self.settings = settings_for(self.tmp, finance_delivery_root=str(self.tmp / "finance"))

    def brands(self, month):
        feed = json.loads((self.tmp / "finance" / "sales_margin_feed.json").read_text(encoding="utf-8"))
        entry = next(m for m in feed["months"] if m["month"] == month)
        return {(i["item_code"], i["brand"], i["brand_source"]) for i in entry["items"] if i["item_code"] == "ZP003"}

    def test_a_kept_month_takes_a_brand_that_was_filled_after_it_was_read(self):
        source = FakeSource()
        for r in source.rows:
            if r["ItemCode"] == "ZP003":
                r["ItemBrand"] = None
        self.assertEqual(run(self.settings, source)["status"], "success")
        self.assertEqual(self.brands("2026-10"), {("ZP003", "Brand missing in AutoCount", "none")})
        # Weeks later this run makes October Final; the next night keeps it, and the brand is in AutoCount.
        later = FakeSource(rows=source.rows, now=datetime(2027, 1, 20, 2, 40, tzinfo=SGT))
        self.assertEqual(run(self.settings, later)["status"], "success")
        archived = (self.tmp / "archive" / "lines" / "ac2_sales_lines_2026-10.csv.gz").read_bytes()
        last = FakeSource(rows=source.rows, now=datetime(2027, 1, 21, 2, 40, tzinfo=SGT))
        last.item_brands = [("zp003 ", "Yonder"), ("ZP404", "FAKE-BRAND"), (None, "FAKE-BRAND")]
        result = run(self.settings, last)
        self.assertEqual((result["status"], "2026-10" in result["months_kept"]), ("success", True), result)
        self.assertEqual(self.brands("2026-10"), {("ZP003", "YONDER", "item_brand")})
        # The month itself was not read again and its file is the same.
        self.assertFalse([c for c in last.calls if c[1] < datetime(2026, 11, 1)])
        self.assertEqual((self.tmp / "archive" / "lines" / "ac2_sales_lines_2026-10.csv.gz").read_bytes(), archived)

    def test_a_night_without_the_item_list_still_delivers_and_says_so(self):
        # The item list only names brands. The sales are already read, so its failure never costs them.
        for day, (fault, why) in enumerate(((ext.SourceReadError("SQL read failed"), "could not be read"),
                           (ext.SourceLockTimeout("Lock timeout while reading"), "could not be read"),  # on every attempt
                           ([], "came back empty"), ([(None, "FAKE-BRAND")], "came back empty")), start=1):
            with self.subTest(fault=repr(fault)):
                source = FakeSource(now=datetime(2026, 12, day, 2, 40, tzinfo=SGT))
                source.item_brands, source.item_brands_error = ([], fault) if isinstance(fault, Exception) else (fault, None)
                calls = []
                result = run(self.settings, source, builder_runner=lambda *a, **kw: calls.append(a) or ext.run_builder(*a, **kw))
                self.assertEqual((result["status"], result["delivery"]["finance"]), ("success", ext.DELIVERY_HANDED), result)
                self.assertEqual(source.opened, 1)  # no month is read again for a brand
                self.assertIsNone(calls[0][9])  # the item brands file
                finance = self.tmp / "finance"
                feed = json.loads((finance / "sales_margin_feed.json").read_text(encoding="utf-8"))
                self.assertEqual(feed["as_of_local"], "2026-12-0%dT02:40:00" % day)  # tonight's file, not the last one
                self.assertIsNone(feed["inputs"]["item_brands"])
                self.assertEqual(self.brands("2026-10"), {("ZP003", "FAKE-BRAND", "item_brand")})  # from its sales lines
                manifest = json.loads((finance / "latest_manifest.json").read_text(encoding="utf-8"))
                told = [w for w in manifest["warnings"] if w.startswith("item_brands: the item list %s" % why)]
                self.assertTrue(told[0].endswith("No total is affected"), told[0])  # a brand's own figure can move
                self.assertEqual((len(told), result["warning_count"]), (1, len(manifest["warnings"])), manifest["warnings"])

    def test_a_good_item_list_is_used_and_raises_no_warning(self):
        self.assertEqual(run(self.settings, FakeSource())["status"], "success")
        finance = self.tmp / "finance"
        feed = json.loads((finance / "sales_margin_feed.json").read_text(encoding="utf-8"))
        self.assertEqual((feed["inputs"]["item_brands"]["name"], feed["inputs"]["item_brands"]["rows"]), ("item_brands.json", 1))
        manifest = json.loads((finance / "latest_manifest.json").read_text(encoding="utf-8"))
        self.assertFalse([w for w in manifest["warnings"] if "item list" in w])

    def test_a_failed_check_that_feeds_a_figure_still_stops_the_run(self):
        class Broken(FakeSession):
            def read_check(self, key, params):
                if key == "delivered_not_invoiced":
                    raise ext.SourceReadError("SQL read failed")
                return super().read_check(key, params)
        source = FakeSource()
        source.open_session = lambda: Broken(source)
        result = run(self.settings, source)
        self.assertEqual((result["status"], result["failure_class"]), ("failed", ext.FAILURE_SOURCE))
        self.assertEqual(list((self.tmp / "finance").glob("sales_margin_feed*")), [])

    def test_the_query_reads_two_columns_of_the_item_list_only(self):
        text, markers = ext.CHECK_QUERIES["item_brands"]
        ext.assert_read_only(text)
        self.assertEqual((markers, text.count("?")), (0, 0))
        self.assertEqual(text, "SELECT i.ItemCode, i.ItemBrand FROM dbo.Item AS i WHERE i.ItemBrand <> N''")


class TillTimesTests(unittest.TestCase):
    """#292 row 137: AutoCount dates a till receipt by the day the counter was opened. The job reads when each one was
    rung, for the builder; the line files and the months keep AutoCount's date."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "finance").mkdir()
        self.settings = settings_for(self.tmp, finance_delivery_root=str(self.tmp / "finance"))
        self.settings["extract"]["include_pos"] = True

    def finance(self, name):
        body = (self.tmp / "finance" / name).read_bytes()
        return json.loads(gzip.decompress(body) if name.endswith(".gz") else body)

    def till_days(self):
        data = self.finance("sales_order_lines.json.gz")
        day, number = data["document_fields"].index("day"), data["document_fields"].index("doc_no")
        return {d[number]: (datetime.fromisoformat(data["data_from"]) + timedelta(days=d[day])).day
                for d in data["documents"] if d[number].startswith("POS-")}

    def test_a_receipt_counts_on_the_day_it_was_rung_and_the_line_file_keeps_autocounts_date(self):
        source = FakeSource()
        source.rung = {"POS-0001": datetime(2026, 11, 27, 13, 5, 9, 120000), "POS-0002": datetime(2026, 12, 1, 9, 0),
                       "POS-0004": None}
        result = run(self.settings, source)
        self.assertEqual(result["status"], "success", result)
        # 0002 was rung in December: it stays on AutoCount's 29 November. 0004 has no time: 18 November.
        self.assertEqual(self.till_days(), {"POS-0001": 27, "POS-0002": 29, "POS-0003": 25, "POS-0004": 18})
        lines = read_gz_csv(self.tmp / "archive" / "lines" / "ac2_sales_lines_2026-11.csv.gz")
        self.assertEqual({r["doc_date"] for r in lines if r["doc_no"] == "POS-0001"}, {"2026-11-23"})
        self.assertEqual([c for c in source.check_calls if c[0] == "till_times"],
                         [("till_times", datetime(2026, 10, 1), datetime(2027, 1, 1))], "one read, every reported month")
        till = self.finance("sales_margin_feed.json")["till_days"]
        self.assertEqual((till["receipts"], till["moved"], till["without_time"], len(till["rung_in_another_month"])), (4, 1, 1, 1))
        manifest = json.dumps(self.finance("latest_manifest.json"))
        self.assertIn("rung in another month", manifest)
        self.assertNotIn("POS-0", manifest, "no document number in the manifest")

    def test_a_kept_month_gets_the_ring_days_too_and_is_not_read_again(self):
        source = FakeSource()
        self.assertEqual(run(self.settings, source)["status"], "success")
        for now in (datetime(2027, 1, 20, 2, 40, tzinfo=SGT), datetime(2027, 2, 20, 2, 40, tzinfo=SGT),
                    datetime(2027, 2, 21, 2, 40, tzinfo=SGT)):
            source = FakeSource(rows=source.rows, now=now)
            source.rung = {"POS-0001": datetime(2026, 11, 27, 13, 5)}
            result = run(self.settings, source)
        self.assertIn("2026-11", result["months_kept"], result)
        self.assertNotIn(datetime(2026, 11, 1), {c[1] for c in source.calls})
        self.assertEqual(self.till_days()["POS-0001"], 27)

    def test_a_number_two_receipts_share_and_a_missing_time_are_left_out(self):
        at = datetime(2026, 11, 27, 13, 5)
        rows = [{"DocNo": "POS-1", "CreatedTime": at}, {"DocNo": "POS-2", "CreatedTime": at}, {"DocNo": "POS-2", "CreatedTime": None},
                {"DocNo": "POS-3", "CreatedTime": None}]
        self.assertEqual(ext.till_times(rows), {"POS-1": "2026-11-27T13:05:00"})

    def test_tills_off_read_no_times(self):
        self.settings["extract"]["include_pos"] = False
        source = FakeSource()
        self.assertEqual(run(self.settings, source)["status"], "success")
        self.assertFalse([c for c in source.check_calls if c[0] == "till_times"])
        self.assertIsNone(self.finance("sales_margin_feed.json")["till_days"])

    def test_a_failed_read_stops_the_run(self):
        class Broken(FakeSession):
            def read_check(self, key, params):
                if key == "till_times":
                    raise ext.SourceReadError("SQL read failed")
                return super().read_check(key, params)
        source = FakeSource()
        source.open_session = lambda: Broken(source)
        result = run(self.settings, source)
        self.assertEqual((result["status"], result["failure_class"]), ("failed", ext.FAILURE_SOURCE))
        self.assertEqual(list((self.tmp / "finance").glob("sales_*")), [])

    def test_the_query_reads_the_number_and_ring_time_of_standing_receipts(self):
        text, markers = ext.CHECK_QUERIES["till_times"]
        ext.assert_read_only(text)
        self.assertEqual((markers, re.findall(r"(>=|<) \?", text)), (2, [">=", "<"]))
        self.assertTrue(text.startswith("SELECT p.DocNo, p.CreatedTime FROM dbo.Pos AS p WHERE p.Cancelled = N'F' AND p.DocDate"))


class AlertTests(unittest.TestCase):
    STARTED = datetime(2026, 12, 2, 2, 40, 5, tzinfo=SGT)

    def status(self, **kw):
        base = {"run_id": "0123456789abcdef0123456789abcdef", "status": "failed", "failure_class": ext.FAILURE_BUILD,
                "build_failure_class": "unknown_fee_item", "delivery_status": ext.DELIVERY_SKIPPED}
        base.update(kw)
        return base

    def test_build_failure_names_the_builder_class(self):
        status = self.status()
        active = ext.alert_conditions(status)
        self.assertEqual(active, ["run_failed:build_failed:unknown_fee_item"])
        payload = ext.build_alert_payload(status, active, "new", self.STARTED)
        self.assertEqual(payload["build_failure_class"], "unknown_fee_item")
        self.assertEqual(payload["conditions"], ["run_failed"])
        self.assertEqual(payload["run_day_local"], "2026-12-02")

    def test_unknown_values_are_closed(self):
        status = self.status(failure_class="weird", build_failure_class="also weird", run_id="x")
        payload = ext.build_alert_payload(status, ext.alert_conditions(status), "odd", self.STARTED)
        self.assertEqual((payload["failure_class"], payload["build_failure_class"], payload["run_id"],
                          payload["alert_kind"]), ("unknown", None, "unknown", "new"))
        status = self.status(build_failure_class="also weird")
        self.assertEqual(ext.build_alert_payload(status, [], "new", self.STARTED)["build_failure_class"], "crashed")

    def test_success_raises_only_delivery_failures(self):
        for delivery, expected in ((ext.DELIVERY_HANDED, []), (ext.DELIVERY_NOT_CONFIGURED, []),
                                   (ext.DELIVERY_FOLDER_MISSING, ["delivery_failed"]),
                                   (ext.DELIVERY_COPY_FAILED, ["delivery_failed"])):
            status = self.status(status="success", failure_class=None, build_failure_class=None, delivery_status=delivery)
            self.assertEqual(ext.alert_conditions(status), expected)

    def test_next_night_repeats_a_still_open_problem(self):
        night = self.STARTED.isoformat()
        kind, _ = stock.plan_alert({"run_failed:source_error": night}, ["run_failed:source_error"],
                                   self.STARTED + timedelta(hours=23, minutes=59), ext.DEFAULT_SETTINGS["alert"]["repeat_hours"])
        self.assertEqual(kind, "repeat")

    def test_combined_delivery(self):
        self.assertEqual(ext.combined_delivery({"finance": ext.DELIVERY_HANDED, "sales": ext.DELIVERY_NOT_CONFIGURED}),
                         ext.DELIVERY_HANDED)
        self.assertEqual(ext.combined_delivery({"finance": ext.DELIVERY_NOT_CONFIGURED, "sales": ext.DELIVERY_NOT_CONFIGURED}),
                         ext.DELIVERY_NOT_CONFIGURED)
        self.assertEqual(ext.combined_delivery({"finance": ext.DELIVERY_HANDED, "sales": ext.DELIVERY_VERIFY_FAILED}),
                         ext.DELIVERY_VERIFY_FAILED)


class CliTests(unittest.TestCase):
    def test_dry_run_config_reads_no_data(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["build"]["settings_path"] = str(BUILDER_SETTINGS)
        raw["output"]["archive_root"] = str(tmp / "archive")
        cfg = tmp / "settings.json"
        cfg.write_text(json.dumps(raw), encoding="utf-8")
        out = io.StringIO()
        real = sys.stdout
        sys.stdout = out
        try:
            code = ext.main(["--config", str(cfg), "--dry-run-config"], source=object())
        finally:
            sys.stdout = real
        self.assertEqual(code, ext.EXIT_OK)
        printed = json.loads(out.getvalue())
        self.assertEqual(printed["status"], "valid")
        self.assertEqual(set(printed["queries_sha256"]), set(ext.all_query_texts()))
        self.assertFalse((tmp / "archive").exists())

    def test_invalid_settings_leave_a_failed_status(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        cfg = tmp / "settings.json"
        cfg.write_text(json.dumps({"output": {"archive_root": str(tmp / "archive")}, "surprise": 1}), encoding="utf-8")
        real = sys.stdout
        sys.stdout = io.StringIO()
        try:
            code = ext.main(["--config", str(cfg)])
        finally:
            sys.stdout = real
        self.assertEqual(code, ext.EXIT_FAILED)
        status = json.loads((tmp / "archive" / "last_run_status.json").read_text(encoding="utf-8"))
        self.assertEqual((status["failure_class"], status["alert_status"]), (ext.FAILURE_CONFIG, ext.ALERT_SKIPPED_CONFIG))


class BuilderAcceptsCategoryTests(unittest.TestCase):
    def test_builder_reads_the_extract_columns(self):
        import sales_margin_model as model
        lines = model.parse_lines([{c: "" for c in ext.EXTRACT_COLUMNS} | {
            "doc_type": "IV", "doc_no": "IV-1", "doc_date": "2026-10-01", "item_code": "ZP001", "subtotal": "1.00",
            "item_category": "FAKE-CATEGORY", "item_brand": "FAKE-BRAND"}], list(ext.EXTRACT_COLUMNS), "t")
        self.assertEqual((lines[0].item_category, lines[0].item_brand), ("FAKE-CATEGORY", "FAKE-BRAND"))


def strip_ps_comments(text):
    code = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line for line in code.splitlines() if not line.lstrip().startswith("#"))


class InstallerStaticTests(unittest.TestCase):
    def setUp(self):
        self.text = INSTALLER.read_text(encoding="utf-8")
        self.code = strip_ps_comments(self.text)

    def test_ascii_name_and_script(self):
        INSTALLER.read_bytes().decode("ascii")
        self.assertRegex(self.text, r'\[string\]\$TaskName = "AC2 Sales Extract"\s*,')
        self.assertRegex(self.text, r'\[string\]\$TaskPath = "\\XB\\"\s*,')
        self.assertIn('Join-Path $RepoRoot "scripts\\autocount_sales_extract.py"', self.code)
        self.assertIn("separate owner OK", self.text)

    def test_created_disabled_daily_from_a_pinned_clone(self):
        self.assertIn("New-ScheduledTaskTrigger -Daily -At $startAt", self.code)
        self.assertIn("-Disable", self.code)
        self.assertIn("Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath", self.code)
        self.assertNotIn("Enable-ScheduledTask -TaskName", self.code)
        self.assertNotIn("Start-ScheduledTask -TaskName", self.code)
        self.assertIn("Assert-XbPinnedClone $pinProblem", self.code)
        self.assertIn("-MultipleInstances IgnoreNew", self.code)
        self.assertIn("--dry-run-config", self.code)
        self.assertNotIn("-Force", self.text)
        # The dry run exits before anything that registers or prompts.
        dry = self.code.index("if ($DryRun)")
        for later in ("Register-ScheduledTask", "Get-Credential", "Assert-XbPinnedClone"):
            self.assertGreater(self.code.index(later), dry, later)

    def test_powershell_parse_only(self):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            self.skipTest("Neither pwsh nor powershell is available for the parse-only check")
        command = (
            "$errs = $null; "
            "[System.Management.Automation.Language.Parser]::ParseFile('%s', [ref]$null, [ref]$errs) | Out-Null; "
            "if (@($errs).Count -gt 0) { $errs | ForEach-Object { Write-Output $_.Message }; exit 1 } else { exit 0 }"
        ) % str(INSTALLER).replace("'", "''")
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class InstallerPowerShell51Tests(unittest.TestCase):
    """The installer under Windows PowerShell 5.1 with -DryRun only (nothing is registered; the
    task name is a test-only name). A stub pyodbc module stands in for the driver."""

    TASK_NAME = "XB AC2 sales installer test (never registered)"

    def setUp(self):
        if sys.platform != "win32":
            self.skipTest("Windows PowerShell 5.1 runs only on Windows")
        self.shell = shutil.which("powershell")
        if self.shell is None:
            self.skipTest("Windows PowerShell is not installed")
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        stub = self.tmp / "stub"
        stub.mkdir()
        (stub / "pyodbc.py").write_text("# test stub: the installer only imports pyodbc\n", encoding="utf-8")
        import os
        self.env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in (str(stub), os.environ.get("PYTHONPATH")) if p))

    def write_config(self, **overrides):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["build"]["settings_path"] = str(BUILDER_SETTINGS)
        raw["output"]["archive_root"] = str(self.tmp / "archive")
        for key, value in overrides.items():
            raw[key].update(value)
        path = self.tmp / ("settings_%d.local.json" % len(list(self.tmp.glob("*.json"))))
        path.write_text(json.dumps(raw), encoding="utf-8")
        return path

    def run_installer(self, config, *extra):
        args = [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
                "-UserId", "EXAMPLE-PC\\example-user", "-ConfigPath", str(config), "-PythonExe", sys.executable,
                "-TaskName", self.TASK_NAME, "-DryRun", *extra]
        done = subprocess.run(args, capture_output=True, text=True, timeout=180, env=self.env, cwd=str(self.tmp))
        return done.returncode, done.stdout + done.stderr

    def test_dry_run_default_settings(self):
        code, out = self.run_installer(self.write_config())
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run: would register \\XB\\" + self.TASK_NAME + " (disabled)", out)
        self.assertIn("Runs daily at 02:40, IgnoreNew, 60 minute limit, RunLevel Limited, LogonType S4U (windows_integrated).", out)
        self.assertIn("Nothing was registered.", out)

    def test_dry_run_takes_the_time_from_the_settings_and_refuses_bad_ones(self):
        code, out = self.run_installer(self.write_config(schedule={"run_time": "03:15"}))
        self.assertEqual(code, 0, out)
        self.assertIn("Runs daily at 03:15,", out)
        code, out = self.run_installer(self.write_config(schedule={"run_time": "3:15"}))
        self.assertNotEqual(code, 0, out)
        self.assertIn("The settings are not valid for this python.exe", out)
        self.assertNotIn("Dry run:", out)


if __name__ == "__main__":
    unittest.main()
