"""Tests for scripts/sales_weekly.py (#246 slice SW1): weekly sales-by-channel reports.

The S2-shaped inputs are made the real way: fake extract line files go through the real S2 builder
(scripts/sales_margin_build.py with config/sales_margin.example.json), which writes the feed and the
sales CSVs exactly as the nightly job does; the test then writes the manifest and run status the way
scripts/autocount_sales_extract.py does (hashes, month totals, as_of_local). Everything is fake:
fake codes, fake order names (#8xxx, #9xxx), fake amounts, temp folders only. Nothing posts anywhere:
the poster and the credential reader are fakes. The installer runs only with -DryRun.
"""

import copy
import csv
import gzip
import hashlib
import io
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for folder in (ROOT, SCRIPTS):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_order_sales as mos  # noqa: E402
import sales_weekly as sw  # noqa: E402
from tests.test_hub_brands import MadeUp, ex_gst  # noqa: E402
from tests.test_marketplace_order_sales import hub  # noqa: E402

BUILDER = SCRIPTS / "sales_margin_build.py"
BUILDER_SETTINGS = ROOT / "config" / "sales_margin.example.json"
EXAMPLE = ROOT / "config" / "sales_weekly.example.json"
INSTALLER = SCRIPTS / "install_sales_weekly_task.ps1"
TARGET_ROWS = json.loads((ROOT / "tests" / "fixtures" / "sales_targets.fake.fixture").read_text(encoding="utf-8"))
TARGETS = {"webhook_url": "http://127.0.0.1:5678/webhook/sales-targets-test-0001", "auth_header_name": "X-Fake-Targets",
           "secret_credential_target": "xb-fake-targets", "timeout_seconds": 20}

AS_OF = "2026-12-07T02:40:00"
NOW = datetime(2026, 12, 7, 9, 0)
WEEK_END = date(2026, 12, 6)
WEEK_START = date(2026, 11, 30)
PRIOR_END = date(2026, 11, 29)
DATA_FROM = date(2026, 10, 1)
COST_CANARY = "987654.32"
ADJ = "ZA003"  # fake invoice-adjustment item code (listed as a discount code in the example settings)

HEADER = ("doc_type,doc_no,doc_date,order_id,mp_order_id,debtor_code,company_name,item_code,item_description,"
          "item_group,qty,subtotal,cost,location,outlet,last_modified,item_category,item_brand").split(",")
HOSTILE = [
    "ZZ_<script>alert(1)</script> Trail Jacket",
    "ZZ_" + "Very long description " * 14,
    "YY_Café Trail™ Jacket été",
    "YY_{{ $json.secret }} Pack",
]


class Fake:
    """Deterministic fake extract lines for 1 Oct - 6 Dec 2026, every channel."""

    def __init__(self):
        self.rows = []
        self.rng = random.Random(246)
        self.seq = defaultdict(int)
        self.shopify_order = 8000
        self.mkt_order = 0

    def doc(self, prefix):
        self.seq[prefix] += 1
        return "%s-%06d" % (prefix, self.seq[prefix])

    def add(self, doc_type, doc_no, day, debtor, item, desc, group, qty, subtotal, cost="0", location="FAKE-LOC-MG",
            outlet="", order_id="", mp_order_id=""):
        self.rows.append({
            "doc_type": doc_type, "doc_no": doc_no, "doc_date": day.isoformat(), "order_id": order_id,
            "mp_order_id": mp_order_id, "debtor_code": debtor, "company_name": "FAKE COMPANY", "item_code": item,
            "item_description": desc, "item_group": group, "qty": str(qty), "subtotal": str(subtotal), "cost": str(cost),
            "location": location, "outlet": outlet, "last_modified": day.isoformat() + "T20:00:00",
            "item_category": "FAKECAT", "item_brand": desc.partition("_")[0],
        })

    def product(self):
        n = self.rng.randint(1, 12)
        return "ZP%03d" % n, "ZZ_%06d_Fake Item %d" % (n, n), Decimal(self.rng.choice(["19.90", "35.00", "48.50", "89.00", "129.00"]))

    def pos(self, day, outlet, location, lines):
        doc = self.doc("POS")
        for item, desc, qty, subtotal in lines:
            self.add("POS", doc, day, "FAKE-CASH", item, desc, "FAKE-STOCK", qty, subtotal, cost="10.00",
                     location=location, outlet=outlet)
        return doc

    def build(self):
        day = DATA_FROM
        jbm_days = {date(2026, 10, 10), date(2026, 10, 24), date(2026, 11, 7), date(2026, 11, 21), date(2026, 11, 25)}
        mg_closed = {date(2026, 12, 1), date(2026, 12, 2), date(2026, 10, 13), date(2026, 11, 10)}
        while day <= WEEK_END:
            if day not in mg_closed:
                for _ in range(self.rng.randint(3, 6)):
                    lines = []
                    for _ in range(self.rng.randint(1, 3)):
                        item, desc, price = self.product()
                        qty = self.rng.randint(1, 2)
                        lines.append((item, desc, qty, price * qty))
                    self.pos(day, "FAKE-OUTLET-MG", "FAKE-LOC-MG", lines)
            if day in jbm_days:
                item, desc, price = self.product()
                self.pos(day, "FAKE-OUTLET-JBM", "FAKE-LOC-MKT", [(item, desc, 1, price)])
            for _ in range(self.rng.randint(1, 2)):
                self.shopify(day)
            for debtor, count in (("FAKE-DEBTOR-SHOPEE", 2), ("FAKE-DEBTOR-LAZADA", 1)):
                for _ in range(count):
                    self.marketplace(day, debtor)
            if day.toordinal() % 9 == 0 and not (date(2026, 11, 23) <= day <= PRIOR_END) and day < WEEK_START:
                self.other(day, Decimal("640.00"))
            day += timedelta(days=1)
        self.specials()
        return self.rows

    def shopify(self, day, name=None, lines=None, discount=None, adjustment=None, shipping=True):
        if name is None:
            self.shopify_order += 1
            name = "#%d" % self.shopify_order
        doc = self.doc("IV")
        if lines is None:
            item, desc, price = self.product()
            lines = [(item, desc, 1, price)]
        total = Decimal("0")
        for item, desc, qty, subtotal in lines:
            self.add("IV", doc, day, "FAKE-DEBTOR-SHOPIFY", item, desc, "FAKE-STOCK", qty, subtotal, cost="12.00",
                     location="FAKE-LOC-MG", mp_order_id=name)
            total += subtotal
        if discount is None and self.rng.random() < 0.3:
            discount = Decimal("-5.00")
        if discount:
            self.add("IV", doc, day, "FAKE-DEBTOR-SHOPIFY", "ZV003", "Discount", "FAKE-VOUCHER-GROUP", 1, discount,
                     location="FAKE-LOC-MG", mp_order_id=name)
        if adjustment:
            self.add("IV", doc, day, "FAKE-DEBTOR-SHOPIFY", ADJ, "Adjustment", "FAKE-OTHER", 1, adjustment,
                     location="FAKE-LOC-MG", mp_order_id=name)
        if shipping and total < 100:
            self.add("IV", doc, day, "FAKE-DEBTOR-SHOPIFY", "ZF005", "Shipping", "FAKE-FEE-GROUP", 1, "4.59",
                     location="FAKE-LOC-MG", mp_order_id=name)
        return name

    def shopify_cn(self, day, name, amount):
        doc = self.doc("CN")
        self.add("CN", doc, day, "FAKE-DEBTOR-SHOPIFY", "ZP001", "ZZ_000001_Fake Item 1", "FAKE-STOCK", -1, amount,
                 cost="-12.00", location="FAKE-LOC-MG", mp_order_id=name)

    def marketplace(self, day, debtor, cn=False):
        self.mkt_order += 1
        order_id, mp = str(70000 + self.mkt_order), "FAKEMP%06d" % self.mkt_order
        doc = self.doc("CN" if cn else "IV")
        item, desc, price = self.product()
        sign = -1 if cn else 1
        self.add("CN" if cn else "IV", doc, day, debtor, item, desc, "FAKE-STOCK", sign, sign * price, cost=sign * 11,
                 location="FAKE-LOC-MKT", order_id=order_id, mp_order_id=mp)
        if not cn:
            if self.rng.random() < 0.4:
                self.add("IV", doc, day, debtor, "ZV001", "Voucher From Seller", "FAKE-VOUCHER-GROUP", 1, "-2.00",
                         location="FAKE-LOC-MKT", order_id=order_id, mp_order_id=mp)
            self.add("IV", doc, day, debtor, "ZF001", "Commission Fee", "FAKE-FEE-GROUP", 1,
                     -(price * Decimal("0.08")).quantize(Decimal("0.01")), location="FAKE-LOC-MKT", order_id=order_id,
                     mp_order_id=mp)
            self.add("IV", doc, day, debtor, "ZF002", "Service Fee", "FAKE-FEE-GROUP", 1, "-1.00",
                     location="FAKE-LOC-MKT", order_id=order_id, mp_order_id=mp)

    def other(self, day, amount):
        doc = self.doc("IV")
        self.add("IV", doc, day, "FAKE-DEBTOR-TRADE", "ZP010", "ZZ_000010_Fake Item 10", "FAKE-STOCK", 10, amount,
                 cost="300.00", location="FAKE-LOC-WH")

    def specials(self):
        d = WEEK_START
        # MG: an exchange receipt, a return-only receipt, a qty-0 line, hostile item names, a cost canary.
        self.pos(d + timedelta(days=3), "FAKE-OUTLET-MG", "FAKE-LOC-MG",
                 [("ZP002", "ZZ_000002_Fake Item 2", 1, Decimal("80.00")), ("ZP003", "ZZ_000003_Fake Item 3", -1, Decimal("-50.00"))])
        self.pos(d + timedelta(days=3), "FAKE-OUTLET-MG", "FAKE-LOC-MG", [("ZP004", "ZZ_000004_Fake Item 4", -1, Decimal("-40.00"))])
        self.pos(d + timedelta(days=3), "FAKE-OUTLET-MG", "FAKE-LOC-MG",
                 [("ZP005", "ZZ_000005_Fake Item 5", 1, Decimal("35.00")), ("ZP006", "ZZ_000006_Fake Item 6", 0, Decimal("5.00"))])
        for i, desc in enumerate(HOSTILE):
            doc = self.doc("POS")
            self.add("POS", doc, d + timedelta(days=4), "FAKE-CASH", "ZH%03d" % i, desc, "FAKE-STOCK", 3,
                     Decimal("900.00") + i, cost=COST_CANARY, location="FAKE-LOC-MG", outlet="FAKE-OUTLET-MG")
        # Shopify: an order with an invoice adjustment and a credit note for the same amount (R1).
        self.shopify(d, name="#9101", lines=[("ZP007", "ZZ_000007_Fake Item 7", 1, Decimal("120.00"))],
                     discount=Decimal("-6.00"), adjustment=Decimal("-20.00"))
        self.shopify_cn(d + timedelta(days=1), "#9101", Decimal("-20.00"))
        # A credit note carrying a discount line (the D001-on-a-credit-note case): all of it is a refund.
        self.shopify(d, name="#9102", lines=[("ZP008", "ZZ_000008_Fake Item 8", 1, Decimal("60.00"))], discount=0)
        cn = self.doc("CN")
        self.add("CN", cn, d + timedelta(days=2), "FAKE-DEBTOR-SHOPIFY", "ZP008", "ZZ_000008_Fake Item 8", "FAKE-STOCK",
                 -1, Decimal("-30.00"), cost="-12.00", location="FAKE-LOC-MG", mp_order_id="#9102")
        self.add("CN", cn, d + timedelta(days=2), "FAKE-DEBTOR-SHOPIFY", "ZV003", "Discount", "FAKE-VOUCHER-GROUP",
                 1, Decimal("3.00"), location="FAKE-LOC-MG", mp_order_id="#9102")
        # An invoice adjustment and a credit note of different amounts: not a double count, never flagged.
        self.shopify(d, name="#9103", lines=[("ZP009", "ZZ_000009_Fake Item 9", 1, Decimal("90.00"))], discount=0,
                     adjustment=Decimal("-15.00"))
        self.shopify_cn(d + timedelta(days=3), "#9103", Decimal("-9.00"))
        # 30 small refunds this week on October orders (the refund table caps at 24 rows + "and N more").
        for i in range(30):
            self.shopify_cn(d + timedelta(days=2 + i % 5), "#%d" % (8001 + i), Decimal("-1.00"))
        # Marketplace: a credit note this week, and an order whose cost is the canary (the feed's cost and
        # margin figures cover marketplace orders).
        self.marketplace(d + timedelta(days=4), "FAKE-DEBTOR-SHOPEE", cn=True)
        self.add("IV", self.doc("IV"), d + timedelta(days=5), "FAKE-DEBTOR-LAZADA", "ZP011", "ZZ_000011_Fake Item 11",
                 "FAKE-STOCK", 1, Decimal("150.00"), cost=COST_CANARY, location="FAKE-LOC-MKT", order_id="79999",
                 mp_order_id="FAKEMP079999")
        # Other / wholesale: none last week, one this week ("new").
        self.other(d + timedelta(days=3), Decimal("1250.00"))


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=HEADER, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class S2Folders:
    """A copy of the built S2 delivery folders for one test, with helpers that edit them the way a
    broken or half-synced delivery would look."""

    def __init__(self, source, tmp):
        self.root = Path(tmp)
        shutil.copytree(source, self.root / "s2")
        self.finance = self.root / "s2" / "finance"
        self.sales = self.root / "s2" / "sales"
        self.record = self.root / "record"

    def settings(self, channel_emails=None, monthly_from_day=14, targets=None, sitegiant=None, hub_page=None, **send):
        """The parsed settings. None leaves an optional key out, as the live file does. The weekly tests run on
        Monday 7 Dec, so by default the monthly email waits for the 14th; MonthlyRunTests leave the key out."""
        s = {"enabled": True, "webhook_url": "http://127.0.0.1:5678/webhook/sales-weekly-test-0001",
             "auth_header_name": "X-Fake-Auth", "secret_credential_target": "xb-fake-target", "timeout_seconds": 10}
        s.update(send)
        raw = {
            "schema": sw.SETTINGS_SCHEMA, "finance_folder": str(self.finance), "sales_folder": str(self.sales),
            "record_dir": str(self.record), "max_data_age_hours": 30, "final_attempt_hour": 12,
            "shopify_adjustment_item_codes": [ADJ], "send": s,
        }
        if channel_emails is not None:
            raw["channel_emails"] = channel_emails
        if monthly_from_day is not None:
            raw["monthly_from_day"] = monthly_from_day
        if hub_page is not None:
            raw["hub_page"] = hub_page
        if targets is not None:
            raw["targets"] = targets
        if sitegiant is not None:
            raw["marketplace_from_sitegiant"] = sitegiant
        return sw.parse_settings(raw)

    def load(self, name):
        return json.loads((self.finance / name).read_text(encoding="utf-8"))

    def save(self, name, value):
        (self.finance / name).write_text(json.dumps(value, indent=1), encoding="utf-8")
        if name == sw.FEED_FILE:
            manifest = self.load(sw.MANIFEST_FILE)
            manifest["outputs"]["finance"][sw.FEED_FILE] = sha(self.finance / name)
            packed = self.finance / sw.FEED_GZ_FILE
            if packed.exists():  # the builder's gzipped twin holds the same bytes: keep it in step
                packed.write_bytes(gzip.compress((self.finance / name).read_bytes(), mtime=0))
                manifest["outputs"]["finance"][sw.FEED_GZ_FILE] = sha(packed)
            self.save(sw.MANIFEST_FILE, manifest)

    def drop_gz_feed(self):
        """The delivery of a run before the gzipped twin existed: the .json only."""
        (self.finance / sw.FEED_GZ_FILE).unlink()
        manifest = self.load(sw.MANIFEST_FILE)
        del manifest["outputs"]["finance"][sw.FEED_GZ_FILE]
        self.save(sw.MANIFEST_FILE, manifest)

    def set_as_of(self, value):
        for name in (sw.STATUS_FILE, sw.MANIFEST_FILE, sw.FEED_FILE):
            data = self.load(name)
            data["as_of_local"] = value
            self.save(name, data)

    def edit_item_days(self, edit, refresh_manifest=True):
        """Change the per-item file (gzip JSON) with edit(data), keeping its hash in the manifest in step."""
        path = self.finance / "sales_item_days.json.gz"
        data = json.loads(gzip.decompress(path.read_bytes()))
        edit(data)
        path.write_bytes(gzip.compress(json.dumps(data).encode("utf-8"), mtime=0))
        if refresh_manifest:
            manifest = self.load(sw.MANIFEST_FILE)
            manifest["outputs"]["finance"][path.name] = sha(path)
            self.save(sw.MANIFEST_FILE, manifest)

    def csv_rows(self, month):
        text = (self.sales / ("sales_lines_%s.csv" % month)).read_text(encoding="utf-8")
        return list(csv.DictReader(io.StringIO(text)))

    def rewrite_csv(self, month, rows, refresh_manifest=True):
        path = self.sales / ("sales_lines_%s.csv" % month)
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=sw.SALES_LINE_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        if refresh_manifest:
            manifest = self.load(sw.MANIFEST_FILE)
            manifest["outputs"]["sales"][path.name] = sha(path)
            total = manifest["months"][month].get("total")
            if total is not None:
                total["rows"] = len(rows)
                total["subtotal"] = str(sum(Decimal(r["subtotal"]) for r in rows))
            self.save(sw.MANIFEST_FILE, manifest)


class FakePoster:
    def __init__(self, statuses=None):
        self.calls = []
        self.statuses = list(statuses or [])

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "event": json.loads(body.decode("ascii"))})
        status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(status, Exception):
            raise status
        return status


def fake_cred(target):
    return "fake-secret-value"


class Base(unittest.TestCase):
    MADE_UP = Fake

    @classmethod
    def setUpClass(cls):
        cls.build_dir = Path(tempfile.mkdtemp())
        cls.rows = cls.MADE_UP().build()
        by_month = defaultdict(list)
        for r in cls.rows:
            by_month[r["doc_date"][:7]].append(r)
        line_files = []
        for month in sorted(by_month):
            path = cls.build_dir / ("lines_%s.csv" % month)
            write_csv(path, by_month[month])
            line_files += ["--lines", str(path)]
        out = cls.build_dir / "out"
        done = subprocess.run([sys.executable, str(BUILDER), "--settings", str(BUILDER_SETTINGS), *line_files,
                               "--out-dir", str(out), "--as-of", AS_OF, "--data-from", DATA_FROM.isoformat()],
                              capture_output=True, text=True, timeout=300)
        if done.returncode != 0:
            raise AssertionError("S2 builder failed: " + done.stdout[-2000:] + done.stderr[-2000:])
        months = {}
        for month, rows in sorted(by_month.items()):
            # October as a month the nightly job kept (not re-read); November and December read.
            months[month] = ({"source": "kept", "sha256": "0" * 64} if month == "2026-10" else
                             {"source": "read", "total": {"rows": len(rows),
                                                          "subtotal": str(sum(Decimal(r["subtotal"]) for r in rows))}})
        finance, sales = out / "finance", out / "sales"
        manifest = {
            "job": "ac2_sales_extract", "status": "success", "as_of_local": AS_OF, "months": months,
            "outputs": {"finance": {p.relative_to(finance).as_posix(): sha(p) for p in finance.rglob("*") if p.is_file()},
                        "sales": {p.name: sha(p) for p in sales.iterdir()}},
        }
        (finance / sw.MANIFEST_FILE).write_text(json.dumps(manifest), encoding="utf-8")
        (finance / sw.STATUS_FILE).write_text(json.dumps({"status": "success", "as_of_local": AS_OF,
                                                          "alert_status": "disabled"}), encoding="utf-8")
        cls.s2 = out

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build_dir, ignore_errors=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.f = S2Folders(self.s2, self.tmp)

    def snapshot(self, now=NOW):
        return sw.read_snapshot(self.f.settings(), now)

    def assert_hold(self, code, channel, now=NOW):
        with self.assertRaises(sw.Hold) as ctx:
            self.snapshot(now)
        self.assertEqual((ctx.exception.code, ctx.exception.channel), (code, channel))

    def notices(self, shown=None):
        """All five notices, the four channel ones included (the channel_emails setting on)."""
        return {k: n for k, n, _ in sw.build_notices(self.snapshot(), (ADJ,), shown or {}, sw.KINDS)}

    # Independent sums straight from the fake extract rows (not from the code under test).
    def expected(self, debtor=None, outlet=None, start=WEEK_START, end=WEEK_END, fee=False):
        total = Decimal("0")
        for r in self.rows:
            if not (start.isoformat() <= r["doc_date"] <= end.isoformat()):
                continue
            if debtor and r["debtor_code"] != debtor or outlet and r["outlet"] != outlet:
                continue
            is_fee = r["item_code"].startswith("ZF")
            if is_fee == fee:
                total += Decimal(r["subtotal"])
        return total


def whole(cell):
    """A money cell as the brand table shows it."""
    return "{:,.0f}".format(Decimal(cell.replace(",", "")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def section(report, heading):
    return next(s for s in report["sections"] if s["heading"].startswith(heading))


def row(sec, label):
    return next(r for r in sec["rows"] if r["cells"][0] == label)


def m(value):
    return "{:,.2f}".format(Decimal(value))


class FiguresTests(Base):
    """T1 / C1: every figure per the plan definitions, from the real S2 files."""

    def test_snapshot_passes_every_check_and_targets_last_sunday(self):
        snap = self.snapshot()
        self.assertEqual(snap.week_end, WEEK_END)
        self.assertEqual(snap.feed_weeks[0]["week_end"], WEEK_END.isoformat())

    def test_mg_store_week(self):
        report = self.notices()[sw.KIND_MG]["report"]
        table = section(report, "This week against last week")
        mg = [r for r in self.rows if r["outlet"] == "FAKE-OUTLET-MG" and WEEK_START.isoformat() <= r["doc_date"] <= WEEK_END.isoformat()]
        pos = sum(Decimal(r["subtotal"]) for r in mg if Decimal(r["qty"]) > 0)
        neg = sum(Decimal(r["subtotal"]) for r in mg if Decimal(r["qty"]) < 0)
        zero = sum(Decimal(r["subtotal"]) for r in mg if Decimal(r["qty"]) == 0)
        self.assertEqual(row(table, "Sales before returns")["cells"][1], m(pos))
        self.assertEqual(row(table, "Returns")["cells"][1], m(neg))
        self.assertEqual(row(table, "Other adjustments")["cells"][1], m(zero))
        self.assertEqual(row(table, "Net sales")["cells"][1], m(pos + neg + zero))
        self.assertEqual(row(table, "Net sales")["cells"][1], m(self.expected(outlet="FAKE-OUTLET-MG")))
        self.assertEqual(row(table, "Net sales")["style"], "total")
        self.assertEqual(row(table, "Days with no sale")["cells"][1], "2")
        receipts = defaultdict(Decimal)
        for r in mg:
            receipts[r["doc_no"]] += Decimal(r["subtotal"])
        positive = [v for v in receipts.values() if v > 0]
        self.assertEqual(row(table, "Receipts")["cells"][1], str(len(positive)))  # return-only receipt left out
        self.assertEqual(row(table, "Average sale")["cells"][1], m((sum(positive) / len(positive)).quantize(Decimal("0.01"))))
        # Feed equality: net sales = the S2 feed's mg_pos sales for the week.
        self.assertEqual(Decimal(repr(self.snapshot().feed_weeks[0]["views"]["mg_pos"]["sales"])), pos + neg + zero)

    def test_jbm_empty_week_against_a_prior_sale(self):
        report = self.notices()[sw.KIND_JBM]["report"]
        table = section(report, "This week against last week")
        self.assertEqual(row(table, "Net sales")["cells"][1], "0.00")
        self.assertNotEqual(row(table, "Net sales")["cells"][2], "0.00")
        self.assertEqual(row(table, "Net sales")["cells"][3], "-100.0%")
        self.assertEqual(section(report, "Top items")["rows"][0]["cells"][0], "No JBM store sales this week")
        self.assertTrue(report["headline"].startswith("No JBM store sales"))
        self.assertEqual(report["kpis"][3]["label"], "Days with a sale")
        trend = section(report, "Last 8 weeks")
        self.assertIn("-", [r["cells"][3] for r in trend["rows"]])  # a 0 week after a 0 week

    def test_shopify_rows_add_up_and_flag_the_double_count(self):
        report = self.notices()[sw.KIND_SHOPIFY]["report"]
        table = section(report, "This week against last week")
        parts = ["Gross sales", "Discounts", "Adjustments on invoices", "Refunds (credit notes)"]
        total = sum(Decimal(row(table, p)["cells"][1].replace(",", "")) for p in parts)
        net = Decimal(row(table, "Net sales")["cells"][1].replace(",", ""))
        self.assertEqual(total, net)
        self.assertEqual(net, self.expected(debtor="FAKE-DEBTOR-SHOPIFY"))
        self.assertEqual(row(table, "Shipping")["cells"][1], m(self.expected(debtor="FAKE-DEBTOR-SHOPIFY", fee=True)))
        # Each row from the fake rows (addendum 3.3): gross = invoice products qty > 0; discounts = invoice
        # discount lines other than the adjustment code; adjustments = that code; refunds = ALL credit-note
        # lines, including the discount line on #9102's credit note.
        week = [r for r in self.rows if r["debtor_code"] == "FAKE-DEBTOR-SHOPIFY"
                and WEEK_START.isoformat() <= r["doc_date"] <= WEEK_END.isoformat() and not r["item_code"].startswith("ZF")]
        iv = [r for r in week if r["doc_type"] == "IV"]
        cn = [r for r in week if r["doc_type"] == "CN"]
        self.assertIn(("ZV003", "3.00"), {(r["item_code"], r["subtotal"]) for r in cn})  # the case is in the data
        self.assertEqual(row(table, "Gross sales")["cells"][1],
                         m(sum(Decimal(r["subtotal"]) for r in iv if r["item_code"].startswith("ZP") and Decimal(r["qty"]) > 0)))
        self.assertEqual(row(table, "Discounts")["cells"][1],
                         m(sum(Decimal(r["subtotal"]) for r in iv if r["item_code"] == "ZV003")))
        self.assertEqual(row(table, "Adjustments on invoices")["cells"][1],
                         m(sum(Decimal(r["subtotal"]) for r in iv if r["item_code"] == ADJ)))
        self.assertEqual(row(table, "Refunds (credit notes)")["cells"][1], m(sum(Decimal(r["subtotal"]) for r in cn)))
        receipts = Decimal(row(table, "Net receipts")["cells"][1].replace(",", ""))
        self.assertEqual(receipts, net + self.expected(debtor="FAKE-DEBTOR-SHOPIFY", fee=True))
        # Orders = invoices with a non-fee total above 0; average order = net receipts / orders.
        docs = defaultdict(Decimal)
        for r in week:
            docs[(r["doc_type"], r["doc_no"])] += Decimal(r["subtotal"])
        orders = sum(1 for v in docs.values() if v > 0)
        self.assertEqual(row(table, "Orders")["cells"][1], str(orders))
        average = (receipts / orders).quantize(Decimal("0.01"))
        self.assertEqual(row(table, "Average order")["cells"][1], m(average))
        kpi = next(k for k in report["kpis"] if k["label"] == "Average order")
        self.assertEqual(kpi["value"], "S$%s" % "{:,.0f}".format(average.quantize(Decimal("1"))))
        refunds = section(report, "Refunds and adjustments")
        flagged = [r for r in refunds["rows"] if r.get("style") == "band_amber"]
        # Same amount (#9101) is flagged; different amounts (#9103: adjustment 15.00, credit note 9.00) are not.
        self.assertEqual({r["cells"][0] for r in flagged}, {"#9101"})
        self.assertIn("Refund (credit note) - also adjusted on invoice", [r["cells"][2] for r in flagged])
        plain = {(r["cells"][0], r["cells"][2]) for r in refunds["rows"] if r.get("style") != "band_amber"}
        for expected in (("#9103", "Adjustment on invoice"), ("#9103", "Refund (credit note)"),
                         ("#9102", "Refund (credit note)")):
            self.assertIn(expected, plain)
        self.assertEqual(len(refunds["rows"]), 25)
        self.assertEqual(refunds["rows"][-1]["cells"][0], "and 11 more")  # 35 rows: 30 + #9101 x2 + #9102 + #9103 x2
        bullets = [r["cells"][0] for r in section(report, sw.ALSO)["rows"]]
        self.assertEqual(bullets, ["1 order(s) have an invoice adjustment and a credit note for the same amount "
                                   "(possible double count, with finance)."])

    def test_unnamed_refund_lines_are_never_flagged_as_a_double_count(self):
        # G2 round 1 L7: an adjustment and a credit note with no order name used to share one key.
        lines = [sw.Line(WEEK_START, "IV", "IV-1", "", "shopify", "", ADJ, "discount", Decimal(1), Decimal("-10.00")),
                 sw.Line(WEEK_START, "CN", "CN-1", "", "shopify", "", "ZP001", "product", Decimal(-1), Decimal("-10.00"))]
        snap = sw.Snapshot(datetime(2026, 12, 7, 2, 40), WEEK_END, DATA_FROM, {"shopify": lines}, [], {})
        rows, flagged = sw.shopify_refund_rows(sw.ReportContext(snap, (ADJ,), {}))
        self.assertEqual(flagged, set())
        self.assertEqual({r["cells"][0] for r in rows}, {"(no order ref)"})

    def test_marketplace_platform_split_equals_the_channel(self):
        report = self.notices()[sw.KIND_MARKETPLACE]["report"]
        by = section(report, "By platform")
        net = row(by, "Net sales")["cells"]
        shopee, lazada, total = (Decimal(c.replace(",", "")) for c in net[1:])
        self.assertEqual(shopee + lazada, total)
        self.assertEqual(shopee, self.expected(debtor="FAKE-DEBTOR-SHOPEE"))
        self.assertEqual(lazada, self.expected(debtor="FAKE-DEBTOR-LAZADA"))
        table = section(report, "This week against last week")
        self.assertEqual(row(table, "Net sales")["cells"][1], m(total))
        fees = self.expected(debtor="FAKE-DEBTOR-SHOPEE", fee=True) + self.expected(debtor="FAKE-DEBTOR-LAZADA", fee=True)
        self.assertEqual(row(table, "Platform fees")["cells"][1], m(fees))
        self.assertNotEqual(row(table, "Returns (credit notes)")["cells"][1], "0.00")

    def test_provisional_month_bullet(self):
        # C6: as of 7 Dec, December is still provisional for both platforms.
        report = self.notices()[sw.KIND_MARKETPLACE]["report"]
        bullets = [r["cells"][0] for r in section(report, sw.ALSO)["rows"]]
        self.assertTrue(any(b.startswith("Still provisional") and "Dec 2026" in b for b in bullets), bullets)

    def test_all_channels_total_is_the_sum_of_channels(self):
        report = self.notices()[sw.KIND_ALL]["report"]
        table = section(report, "By channel")
        labels = ["MG POS", "JBM POS", "Shopify", "Shopee", "Lazada", "Other / wholesale"]
        parts = sum(Decimal(row(table, l)["cells"][1].replace(",", "")) for l in labels)
        self.assertEqual(row(table, "Total")["cells"][1], m(parts))
        everything = sum(Decimal(r["subtotal"]) for r in self.rows if WEEK_START.isoformat() <= r["doc_date"] <= WEEK_END.isoformat()
                         and not r["item_code"].startswith("ZF"))
        self.assertEqual(parts, everything)
        self.assertEqual(row(table, "Other / wholesale")["cells"][3], "new")
        self.assertEqual([s["heading"] for s in report["sections"]],
                         ["By channel", "Last 8 weeks", "Month by month since Oct 2026",
                          "Share of sales this week", sw.ALSO])

    def test_month_table_marks_the_part_month(self):
        report = self.notices()[sw.KIND_MG]["report"]
        months = section(report, "Month by month since Oct 2026")
        self.assertEqual([r["cells"][0] for r in months["rows"]], ["Dec (to 6th)", "Nov 2026", "Oct 2026"])
        self.assertEqual(months["rows"][0]["style"], "muted")
        self.assertEqual(months["rows"][0]["cells"][3], "part month")
        # A month is still compared with the one before it, now the row below.
        nov, octo = (Decimal(r["cells"][1].replace(",", "")) for r in months["rows"][1:])
        self.assertEqual([r["cells"][3] for r in months["rows"][1:]], [sw.change_cell(nov, octo), "-"])

    def test_every_week_and_month_table_has_the_newest_on_top(self):
        reports = {kind: notice["report"] for kind, notice in self.notices().items()}
        brands = sw.read_brand_months(self.f.settings(), self.snapshot(), ("2026-10", "2026-11"))
        reports[sw.KIND_MONTHLY] = sw.build_monthly_notice(self.snapshot(), "2026-11", brands, None)[0]["report"]
        self.assertEqual(len(reports), 6)
        for kind, report in reports.items():
            with self.subTest(kind=kind):
                tables = {s["columns"][0]["label"]: [r["cells"][0] for r in s["rows"]] for s in report["sections"] if s.get("columns")}
                months = ["Nov 2026", "Oct 2026"]
                self.assertEqual(tables["Month"], months if kind == sw.KIND_MONTHLY else ["Dec (to 6th)", *months])
                if kind != sw.KIND_MONTHLY:
                    self.assertEqual(tables["Week to"], ["6 Dec", "29 Nov", "22 Nov", "15 Nov", "8 Nov", "1 Nov", "25 Oct", "18 Oct"])

    def test_trend_is_eight_weeks_newest_first(self):
        trend = section(self.notices()[sw.KIND_MG]["report"], "Last 8 weeks")
        self.assertEqual(len(trend["rows"]), 8)
        self.assertEqual(trend["rows"][0]["cells"][0], "6 Dec")
        self.assertEqual(trend["rows"][0]["style"], "band_navy")
        self.assertTrue(all(0 <= r["bar"] <= 100 for r in trend["rows"]))
        self.assertIn(100, [r["bar"] for r in trend["rows"]])

    def test_amounts_are_written_with_s_dollar_and_the_sign_in_front(self):
        # Brand guide: "S$123.45", never "SGD" (email tables E5).
        D = Decimal
        self.assertEqual(sw.money_whole(D("12340.50")), "S$12,341")
        self.assertEqual(sw.money_whole(D("-419.50")), "-S$420")
        self.assertEqual(sw.money_whole(D("-0.40")), "S$0")
        self.assertEqual(sw.money_sgd(D("-12.5")), "-S$12.50")
        self.assertEqual(sw.money_sgd(D("1234")), "S$1,234.00")

    def test_change_and_delta_texts(self):
        D = Decimal
        self.assertEqual(sw.change_cell(D("110"), D("100")), "+10.0%")
        self.assertEqual(sw.change_cell(D("0"), D("0")), "-")
        self.assertEqual(sw.change_cell(D("5"), D("0")), "new")
        self.assertEqual(sw.change_delta(D("5"), D("0")), "+ new")
        self.assertEqual(sw.change_delta(D("100.5"), D("100")), "= flat")
        self.assertEqual(sw.change_delta(D("90"), D("100")), "-10.0%")
        self.assertEqual(sw.change_tone(D("90"), D("100")), "neg")
        self.assertEqual(sw.change_cell(D("5"), D("-3")), "-")
        self.assertEqual(sw.change_cell(D("-11"), D("-30")), "-63.3%")  # negatives compare by size
        self.assertEqual(sw.change_cell(D("-20"), D("0")), "-")

    def test_a_change_under_a_twentieth_of_a_percent_has_no_sign(self):
        # PR 555 G2 L3: a tiny fall printed as "+-0.0%" in the Change column, the headline and the subject.
        D = Decimal
        for this in ("66990", "67010", "67000", "66966.51", "67033.49"):  # -0.015%, +0.015%, equal, just under 0.05%
            with self.subTest(this=this):
                self.assertEqual(sw.change_cell(D(this), D("67000")), "0.0%")
        self.assertEqual(sw.change_cell(D("67034"), D("67000")), "+0.1%")
        self.assertEqual(sw.change_cell(D("66966"), D("67000")), "-0.1%")


class TieTests(Base):
    """T2 / C2: break each tie in turn: held with the right code and channel, no notice."""

    def _edit(self, month, fn):
        rows = self.f.csv_rows(month)
        fn(rows)
        self.f.rewrite_csv(month, rows)

    def test_one_cent_off_on_a_store_line(self):
        def bump(rows):
            r = next(r for r in rows if r["channel"] == "mg_pos" and r["doc_date"] == "2026-12-03")
            r["subtotal"] = str(Decimal(r["subtotal"]) + Decimal("0.01"))
        self._edit("2026-12", bump)
        self.assert_hold(sw.HOLD_TIE_OUT, "mg_pos")

    def test_a_dropped_receipt(self):
        def drop(rows):
            doc = next(r["doc_no"] for r in rows if r["channel"] == "shopify" and r["doc_type"] == "IV")
            rows[:] = [r for r in rows if r["doc_no"] != doc]
        self._edit("2026-12", drop)
        self.assert_hold(sw.HOLD_TIE_OUT, "shopify")

    def test_document_count_tie_with_net_unchanged(self):
        # G2 round 1 M2: one line of a two-line receipt moved to a new receipt number. Net sales stay equal;
        # only the document count differs from the feed, and that alone must hold.
        def split(rows):
            per_doc = defaultdict(list)
            for r in rows:
                if r["channel"] == "mg_pos" and r["doc_date"] == "2026-12-04" and Decimal(r["subtotal"]) > 0:
                    per_doc[r["doc_no"]].append(r)
            moved = next(lines for lines in per_doc.values() if len(lines) >= 2)[-1]
            moved["doc_no"] = "POS-999999"
        self._edit("2026-12", split)
        self.assert_hold(sw.HOLD_TIE_OUT, "mg_pos")

    def test_monthly_tie_outside_the_eight_weeks(self):
        # G2 round 1 L5 (M5): a 2 Oct line is in no feed week, only in the October month figure.
        def bump(rows):
            r = next(r for r in rows if r["channel"] == "mg_pos" and r["doc_date"] == "2026-10-02")
            r["subtotal"] = str(Decimal(r["subtotal"]) + Decimal("0.01"))
        self._edit("2026-10", bump)
        self.assert_hold(sw.HOLD_TIE_OUT, "mg_pos")

    def test_platform_missing_on_a_marketplace_line(self):
        def blank(rows):
            next(r for r in rows if r["channel"] == "marketplace")["platform"] = ""
        self._edit("2026-11", blank)
        self.assert_hold(sw.HOLD_TIE_OUT, "marketplace")

    def test_manifest_rows_and_subtotal(self):
        for key, value in (("rows", 1), ("subtotal", "1.00")):
            with self.subTest(key=key):
                manifest = self.f.load(sw.MANIFEST_FILE)
                good = copy.deepcopy(manifest)
                manifest["months"]["2026-11"]["total"][key] = value
                self.f.save(sw.MANIFEST_FILE, manifest)
                self.assert_hold(sw.HOLD_TIE_OUT, "files")
                self.f.save(sw.MANIFEST_FILE, good)

    def test_half_synced_csv_fails_its_hash(self):
        rows = self.f.csv_rows("2026-10")
        self.f.rewrite_csv("2026-10", rows[:-5], refresh_manifest=False)
        self.assert_hold(sw.HOLD_TIE_OUT, "files")

    def test_feed_hash(self):
        # The gzipped feed is the one read when the manifest lists it; else the .json, as before.
        target = self.f.finance / sw.FEED_GZ_FILE
        packed = target.read_bytes()
        target.write_bytes(gzip.compress(gzip.decompress(packed) + b"\n", mtime=0))
        self.assert_hold(sw.HOLD_TIE_OUT, "files")
        target.write_bytes(packed)
        self.f.drop_gz_feed()
        feed = (self.f.finance / sw.FEED_FILE).read_bytes()
        (self.f.finance / sw.FEED_FILE).write_bytes(feed + b"\n")
        self.assert_hold(sw.HOLD_TIE_OUT, "files")

    def test_gz_feed_is_read_first_and_the_json_alone_still_works(self):
        self.assertTrue((self.f.finance / sw.FEED_GZ_FILE).exists(), "the builder writes the gzipped twin")
        whole = self.snapshot()
        (self.f.finance / sw.FEED_FILE).unlink()  # the .gz alone is enough when the manifest lists it
        self.assertEqual(self.snapshot(), whole)
        f = S2Folders(self.s2, tempfile.mkdtemp(dir=self.tmp))
        f.drop_gz_feed()  # a run before the twin existed: the .json alone
        self.assertEqual(sw.read_snapshot(f.settings(), NOW), whole)

    def test_broken_gz_feed_holds_as_unreadable(self):
        target = self.f.finance / sw.FEED_GZ_FILE
        target.write_bytes(b"\x1f\x8bnot really gzip")
        manifest = self.f.load(sw.MANIFEST_FILE)
        manifest["outputs"]["finance"][sw.FEED_GZ_FILE] = sha(target)
        self.f.save(sw.MANIFEST_FILE, manifest)
        self.assert_hold(sw.HOLD_UNREADABLE, "files")

    def test_status_time_differs(self):
        status = self.f.load(sw.STATUS_FILE)
        status["as_of_local"] = "2026-12-07T02:41:00"
        self.f.save(sw.STATUS_FILE, status)
        self.assert_hold(sw.HOLD_STALE, "files")

    def test_month_listed_in_neither_source_nor_total(self):
        manifest = self.f.load(sw.MANIFEST_FILE)
        manifest["months"]["2026-10"] = {"source": "read"}
        self.f.save(sw.MANIFEST_FILE, manifest)
        self.assert_hold(sw.HOLD_TIE_OUT, "files")


class FreshnessTests(Base):
    """T3: the freshness matrix; all good gives a send."""

    def test_status_failed(self):
        for name in (sw.STATUS_FILE, sw.MANIFEST_FILE):
            with self.subTest(name=name):
                data = self.f.load(name)
                data["status"] = "failed"
                self.f.save(name, data)
                self.assert_hold(sw.HOLD_RUN_FAILED, "files")
                data["status"] = "success"
                self.f.save(name, data)

    def test_read_before_sunday_ended(self):
        self.f.set_as_of("2026-12-06T23:59:00")
        self.assert_hold(sw.HOLD_STALE, "files")

    def test_data_too_old(self):
        self.assert_hold(sw.HOLD_STALE, "files", now=datetime(2026, 12, 8, 9, 0))  # 30h20m after the read

    def test_data_from_the_future(self):
        self.assert_hold(sw.HOLD_STALE, "files", now=datetime(2026, 12, 7, 2, 0))

    def test_notes_name_the_real_read_time(self):
        # The S2 read time comes from the files, never a fixed "02:40 on Monday" (UAT 6 Dec: a Sunday read).
        self.f.set_as_of("2026-12-07T08:40:00")
        notices = self.notices()
        for kind in (sw.KIND_MG, sw.KIND_JBM, sw.KIND_ALL):
            with self.subTest(kind=kind):
                notes = " ".join(notices[kind]["report"]["notes"])
                self.assertIn("as read at 08:40 on Mon 7 Dec", notes)
                self.assertNotIn("02:40", notes)

    def test_newest_feed_week_is_not_last_sunday(self):
        feed = self.f.load(sw.FEED_FILE)
        feed["stores"]["weeks"] = feed["stores"]["weeks"][1:]
        self.f.save(sw.FEED_FILE, feed)
        self.assert_hold(sw.HOLD_STALE, "files")

    def test_missing_files(self):
        for path in ("finance/" + sw.STATUS_FILE, "finance/" + sw.MANIFEST_FILE, "finance/" + sw.FEED_GZ_FILE,
                     "sales/sales_lines_2026-11.csv"):
            with self.subTest(path=path):
                target = self.f.root / "s2" / path
                keep = target.read_bytes()
                target.unlink()
                self.assert_hold(sw.HOLD_FILES_MISSING, "files")
                target.write_bytes(keep)

    def test_a_month_missing_from_the_manifest(self):
        manifest = self.f.load(sw.MANIFEST_FILE)
        del manifest["outputs"]["sales"]["sales_lines_2026-11.csv"]
        self.f.save(sw.MANIFEST_FILE, manifest)
        self.assert_hold(sw.HOLD_FILES_MISSING, "files")

    def test_unreadable(self):
        cases = [
            (sw.STATUS_FILE, b"{not json"),
            (sw.MANIFEST_FILE, b"[]"),
        ]
        for name, data in cases:
            with self.subTest(name=name):
                target = self.f.finance / name
                keep = target.read_bytes()
                target.write_bytes(data)
                self.assert_hold(sw.HOLD_UNREADABLE, "files")
                target.write_bytes(keep)
        feed = self.f.load(sw.FEED_FILE)
        feed["stores"]["weeks"][0]["views"]["jbm_pos"]["documents"] = "3"
        self.f.save(sw.FEED_FILE, feed)
        self.assert_hold(sw.HOLD_UNREADABLE, "files")

    def test_unknown_channel_or_kind_in_a_csv(self):
        for field, value in (("channel", "pos_new"), ("kind", "tax"), ("qty", "x")):
            with self.subTest(field=field):
                f = S2Folders(self.s2, tempfile.mkdtemp(dir=self.tmp))
                rows = f.csv_rows("2026-12")
                rows[0][field] = value
                f.rewrite_csv("2026-12", rows)
                with self.assertRaises(sw.Hold) as ctx:
                    sw.read_snapshot(f.settings(), NOW)
                self.assertEqual(ctx.exception.code, sw.HOLD_UNREADABLE)

    def test_all_good_sends(self):
        for channel_emails, kinds in ((None, [sw.KIND_ALL]), (True, list(sw.KINDS))):
            with self.subTest(channel_emails=channel_emails):
                summary, event = sw.SalesWeeklyRun(self.f.settings(channel_emails), NOW).check()
                self.assertEqual(summary["outcome"], "send")
                self.assertEqual([n["kind"] for n in summary["notices"]], kinds)
                self.assertEqual([n["kind"] for n in event["notices"]], kinds)


class RendererContractTests(Base):
    """T4 / C3: every report passes the tier 2 renderer check; hostile names are folded and cut."""

    def test_every_notice_passes(self):
        for kind, notice in self.notices().items():
            with self.subTest(kind=kind):
                self.assertEqual(sw.notice_problem(notice), "")
                self.assertEqual(notice["ref"], "week:2026-12-06")
                self.assertLessEqual(len(notice["report"]["sections"]), 6)

    def test_hostile_item_names(self):
        report = self.notices()[sw.KIND_MG]["report"]
        names = [r["cells"][0] for r in section(report, "Top items")["rows"]]
        self.assertIn("ZZ_<script>alert(1)</script> Trail Jacket", names)  # escaped by the renderer, ASCII here
        self.assertIn("YY_Cafe TrailTM Jacket ete", names)
        self.assertIn("YY_{{ $json.secret }} Pack", names)
        long_name = next(n for n in names if n.startswith("ZZ_Very long"))
        self.assertLessEqual(len(long_name), 60)
        self.assertTrue(long_name.endswith("..."))
        for n in names:
            self.assertRegex(n, r"^[\x20-\x7E]{1,60}$")

    def test_titles_and_subject_tails_state_the_outcome_with_the_date(self):
        # Decision 1A and G2 L1: the subject ("[XB sales] Weekly sales <short>") states the outcome and the week.
        notices = self.notices()
        for kind, notice in notices.items():
            with self.subTest(kind=kind):
                self.assertEqual(notice["short"], notice["report"]["title"])
                self.assertLessEqual(len(notice["short"]), 100)
        mg = notices[sw.KIND_MG]["report"]
        net = row(section(mg, "This week against last week"), "Net sales")["cells"]
        whole = "{:,.0f}".format(Decimal(net[1].replace(",", "")).quantize(Decimal("1")))
        self.assertEqual(mg["title"], "MG store week to 6 Dec: S$%s net sales, %s" % (whole, net[3]))
        self.assertEqual(notices[sw.KIND_JBM]["report"]["title"], "JBM store week to 6 Dec: no sales")
        for kind, name in ((sw.KIND_SHOPIFY, "Shopify"), (sw.KIND_MARKETPLACE, "Shopee and Lazada"),
                           (sw.KIND_ALL, "All channels")):
            self.assertRegex(notices[kind]["report"]["title"],
                             r"^%s week to 6 Dec: S\$[0-9,]+ net sales(, ([+-][0-9.]+%%|0\.0%%|new))?$" % name)

    def test_reports_are_table_first_with_one_note_and_no_repeated_figures(self):
        # Decision 2A: no "What happened" list repeating the tiles, one note naming the definitions doc,
        # amounts in S$ (brand guide), an INFO status (G2 L2: at most one note).
        for kind, notice in self.notices().items():
            report = notice["report"]
            with self.subTest(kind=kind):
                self.assertEqual(report["status"], "INFO")
                (note,) = report["notes"]
                self.assertTrue(note.endswith(". Definitions: sales_weekly.md"), note)
                self.assertIn(", as read at 02:40 on Mon 7 Dec.", note)
                headings = [s["heading"] for s in report["sections"]]
                self.assertNotIn("What happened", headings)
                text = json.dumps(report) + json.dumps(notice["lines"])
                self.assertNotIn("SGD", text)
                self.assertTrue(report["kpis"][0]["value"].startswith(("S$", "-S$")), report["kpis"][0])
                self.assertIn("S$ ex-GST", report["period"])
        mg = json.dumps(self.notices()[sw.KIND_MG]["report"])
        for repeated in ("Returns this week", "day(s) this week with no sale", "average S"):
            self.assertNotIn(repeated, mg)
        self.assertNotIn("few receipts a week", json.dumps(self.notices()[sw.KIND_JBM]["report"]))
        self.assertNotIn("Shopee S$", json.dumps(self.notices()[sw.KIND_MARKETPLACE]["report"]))

    def test_lines_fallback_fits(self):
        for notice in self.notices().values():
            self.assertLessEqual(len(notice["lines"]), 40)
            self.assertLessEqual(len("\n".join(notice["lines"])), 6000)

    def test_python_copy_rejects_what_the_renderer_rejects(self):
        good = self.notices()[sw.KIND_MG]["report"]
        cases = [
            (lambda r: r.update(extra="x"), "NOTICE_REPORT_KEYS"),
            (lambda r: r.update(title="Café"), "NOTICE_REPORT_TEXT"),
            (lambda r: r["kpis"].append(dict(r["kpis"][0])), "NOTICE_REPORT_LIMIT"),
            (lambda r: r["kpis"][0].update(delta="up 3%"), "NOTICE_REPORT_VALUE"),
            (lambda r: r["sections"][0]["rows"][0].update(bar=101), "NOTICE_REPORT_VALUE"),
            (lambda r: r["sections"][0]["rows"][0]["cells"].append("x"), "NOTICE_REPORT_VALUE"),
            (lambda r: r["sections"][0]["rows"][0]["cells"].__setitem__(0, "x" * 121), "NOTICE_REPORT_TEXT"),
            (lambda r: r["sections"].extend([r["sections"][0]] * 2), "NOTICE_REPORT_LIMIT"),
            (lambda r: r["sections"][0]["columns"].extend([{"label": "x", "align": "right"}] * 3), "NOTICE_REPORT_LIMIT"),
            (lambda r: r["sections"][0].update(rows=r["sections"][0]["rows"] * 4), "NOTICE_REPORT_LIMIT"),
            (lambda r: r["sections"].append({"heading": "x", "kind": "bullets", "rows": [{"cells": ["x"]}],
                                             "columns": [{"label": "x", "align": "left"}]}), "NOTICE_REPORT_VALUE"),
            (lambda r: r["sections"][0]["rows"][0].update(style="bold"), "NOTICE_REPORT_VALUE"),
            (lambda r: r["notes"].append("x" * 201), "NOTICE_REPORT_TEXT"),
            # Table-first fields (email tables E1): a status allows two notes, words come from closed sets.
            (lambda r: r["notes"].extend(["x", "y"]), "NOTICE_REPORT_LIMIT"),
            (lambda r: r.update(status="DONE"), "NOTICE_REPORT_VALUE"),
            (lambda r: r.update(status=1), "NOTICE_REPORT_TYPE"),
            (lambda r: r.update(next=" "), "NOTICE_REPORT_TEXT"),
            (lambda r: r["sections"][0]["columns"][3].update(badge=True), "NOTICE_REPORT_VALUE"),
            (lambda r: r["sections"][0]["columns"][3].update(badge="yes"), "NOTICE_REPORT_TYPE"),
            (lambda r: r["sections"][0]["rows"][0].update(tones=["none", "none", "none", "amber"]),
             "NOTICE_REPORT_VALUE"),
        ]
        for mutate, code in cases:
            with self.subTest(code=code):
                report = copy.deepcopy(good)
                mutate(report)
                self.assertEqual(sw.report_problem(report), code)

    def test_a_report_that_fails_the_check_holds_the_week(self):
        poster = FakePoster()
        original = sw.report_lines
        try:
            sw.report_lines = lambda report: ["x" * 301]
            code, summary = sw.SalesWeeklyRun(self.f.settings(), datetime(2026, 12, 7, 12, 0), poster=poster,
                                              cred_reader=fake_cred).run()
        finally:
            sw.report_lines = original
        self.assertEqual(code, sw.EXIT_POST_FAILED)
        self.assertEqual((summary["outcome"], summary["hold_code"], summary["held_channel"]),
                         ("held", sw.HOLD_REPORT_INVALID, "report"))
        self.assertEqual([c["event"]["outcome"] for c in poster.calls], ["held"])


class PrivacyTests(Base):
    """T5: cost and margin canaries never reach any output; no document number, customer, outlet or
    location code either. Shopify order names only in the Shopify refund table."""

    FORBIDDEN = [COST_CANARY, "987,654", "FAKE-DEBTOR", "FAKE-OUTLET", "FAKE-LOC", "FAKE-CASH", "FAKE COMPANY",
                 "POS-0", "IV-0", "CN-0", "fake-secret-value"]
    PRIVATE_KEYS = re.compile(r"cost|margin|profit|debtor|customer|outlet|location|doc_no", re.I)

    def feed_costs(self):
        """Every canary-sized cost figure in the fake feed (the canary cost makes them unique), as printed."""
        found = set()

        def walk(x, key=""):
            if isinstance(x, dict):
                for k, v in x.items():
                    walk(v, k)
            elif isinstance(x, list):
                for v in x:
                    walk(v, key)
            elif isinstance(x, (int, float)) and not isinstance(x, bool) and self.PRIVATE_KEYS.search(key) and abs(x) >= 900000:
                found.add("{:,.2f}".format(Decimal(repr(x))))
                found.add("{:.2f}".format(Decimal(repr(x))))
        walk(self.f.load(sw.FEED_FILE))
        return found

    def private_keys(self, value):
        bad = []
        if isinstance(value, dict):
            bad += [k for k in value if self.PRIVATE_KEYS.search(k)]
            for v in value.values():
                bad += self.private_keys(v)
        elif isinstance(value, list):
            for v in value:
                bad += self.private_keys(v)
        return bad

    def test_outputs_carry_no_private_field(self):
        poster = FakePoster()
        job = sw.SalesWeeklyRun(self.f.settings(channel_emails=True), NOW, poster=poster, cred_reader=fake_cred)
        code, summary = job.run()
        self.assertEqual(code, 0)
        self.assertEqual(len(poster.calls), 5)
        texts = {"summary": json.dumps(summary), "events": json.dumps([c["event"] for c in poster.calls])}
        for path in self.f.record.iterdir():
            texts[path.name] = path.read_text(encoding="utf-8")
        costs = self.feed_costs()
        self.assertGreater(len(costs), 4)  # the feed really holds the canary-sized cost figures
        for name, text in texts.items():
            self.assertEqual(self.private_keys(json.loads(text)), [], name)
            for bad in self.FORBIDDEN + sorted(costs):
                with self.subTest(output=name, forbidden=bad):
                    self.assertNotIn(bad, text)
        for call in poster.calls:
            self.assertEqual(call["headers"]["X-Fake-Auth"], "fake-secret-value")  # header only, never the body

    def test_order_names_only_in_the_shopify_refund_table(self):
        notices = self.notices()
        for kind, notice in notices.items():
            report = copy.deepcopy(notice["report"])
            if kind == sw.KIND_SHOPIFY:
                report["sections"] = [s for s in report["sections"] if not s["heading"].startswith("Refunds and")]
            text = json.dumps(report) + json.dumps(notice["lines"])
            with self.subTest(kind=kind):
                self.assertIsNone(re.search(r"#[89]\d{3}", text))

    def test_check_command_prints_no_figures(self):
        out = io.StringIO()
        config = Path(self.tmp) / "settings.json"
        raw = {"schema": sw.SETTINGS_SCHEMA, "finance_folder": str(self.f.finance), "sales_folder": str(self.f.sales),
               "record_dir": str(self.f.record), "max_data_age_hours": 30, "final_attempt_hour": 12,
               "shopify_adjustment_item_codes": [ADJ],
               "send": {"enabled": True, "webhook_url": "http://127.0.0.1:5678/webhook/sales-weekly-test-0001",
                        "auth_header_name": "X-Fake-Auth", "secret_credential_target": "xb-fake-target",
                        "timeout_seconds": 10}}
        config.write_text(json.dumps(raw), encoding="utf-8")
        from contextlib import redirect_stdout
        with redirect_stdout(out):
            code = sw.main(["check", "--config", str(config)], now=NOW)
        self.assertEqual(code, 0)
        printed = json.loads(out.getvalue())
        self.assertEqual(printed["outcome"], "send")
        self.assertNotRegex(out.getvalue(), r"\d+\.\d\d")
        self.assertFalse(self.f.record.exists())  # check writes nothing


class OneEmailTests(Base):
    """INT-AUT292-010: only the All channels email goes out; one setting turns the four channel emails back on."""

    def job(self, channel_emails=None, now=NOW, poster=None):
        return sw.SalesWeeklyRun(self.f.settings(channel_emails), now, poster=poster or FakePoster(),
                                 cred_reader=fake_cred)

    def kinds(self, poster):
        return [n["kind"] for c in poster.calls for n in c["event"]["notices"]]

    def test_a_default_run_builds_and_posts_exactly_one_notice(self):
        for channel_emails in (None, False):  # the live settings file has no such key; the example says false
            with self.subTest(channel_emails=channel_emails):
                shutil.rmtree(self.f.record, ignore_errors=True)
                poster = FakePoster()
                code, summary = self.job(channel_emails, poster=poster).run()
                self.assertEqual((code, summary["outcome"], summary["sent"]), (0, "send", ["SALES_WEEKLY_ALL"]))
                self.assertEqual(self.kinds(poster), ["SALES_WEEKLY_ALL"])
                record = json.loads((self.f.record / "sales_weekly_2026-12-06.json").read_text(encoding="utf-8"))
                self.assertEqual([n["kind"] for n in record["notices"]], ["SALES_WEEKLY_ALL"])
                self.assertEqual(record["posts"], [{"post": "SALES_WEEKLY_ALL", "result": "posted"}])
                again = FakePoster()
                code, summary = self.job(channel_emails, datetime(2026, 12, 7, 10, 0), again).run()
                self.assertEqual((code, summary["outcome"], again.calls), (0, "already_sent", []))

    def test_the_setting_brings_the_four_channel_emails_back(self):
        poster = FakePoster()
        code, summary = self.job(True, poster=poster).run()
        five = ["SALES_WEEKLY_SHOPIFY", "SALES_WEEKLY_MG", "SALES_WEEKLY_JBM", "SALES_WEEKLY_MARKETPLACE",
                "SALES_WEEKLY_ALL"]
        self.assertEqual((code, summary["sent"], self.kinds(poster)), (0, five, five))

    def test_switched_on_after_the_all_email_went_sends_only_the_four(self):
        self.job().run()
        poster = FakePoster()
        self.job(True, datetime(2026, 12, 7, 10, 0), poster).run()
        self.assertEqual(self.kinds(poster), list(sw.KINDS[:4]))

    def test_a_channel_only_fault_in_the_feed_does_not_hold_the_all_email(self):
        # A top-item entry only the channel emails print: not read, so not a reason to hold, when they are off.
        feed = self.f.load(sw.FEED_FILE)
        feed["stores"]["weeks"][0]["views"]["mg_pos"]["top_items"][0]["units"] = "bad"
        self.f.save(sw.FEED_FILE, feed)
        self.assertEqual(self.job(True).check()[0]["hold_code"], sw.HOLD_UNREADABLE)
        self.assertEqual(self.job().check()[0]["outcome"], "send")


def answer_rows(rows):
    """The rows of a made-up Sheet as the n8n reader answers them: sheet row number, then the five columns read."""
    return [[n, *(cell or None for cell in (row + [""] * 5)[:5])] for n, row in enumerate(rows[1:], 2) if any(row[:5])]


class Sheet:
    """The n8n reader of the targets Sheet: answers with `rows` (made-up rows below the titles), or as `replies` say."""

    def __init__(self, rows=(), replies=()):
        self.rows, self.replies, self.calls = [TARGET_ROWS["rows"][0], *rows], list(replies), []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "body": json.loads(body), "timeout": timeout})
        reply = self.replies.pop(0) if self.replies else {}
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, tuple):
            return reply
        answer = {"ok": True, "schema": "xb.sales_targets.v1", "run_id": self.calls[-1]["body"]["run_id"],
                  "read_at": "2026-12-07T01:00:05.000Z", "rows": answer_rows(self.rows)}
        return 200, json.dumps(dict(answer, **reply)).encode("ascii")


def typed(month, **targets):
    """Sheet rows of one month; MG_store="100" is the channel "MG store"."""
    return [[month[:4], str(int(month[5:])), channel.replace("_plus_", " + ").replace("_", " "), value, "none", "u-one", "", ""]
            for channel, value in targets.items()]


class TargetRowsTests(unittest.TestCase):
    """The rows of the targets Sheet, read by the page's own rules (dashboards/hub/hub_targets.js)."""

    def test_the_shared_made_up_sheet(self):
        book = sw.TargetBook(answer_rows(TARGET_ROWS["rows"]))
        months = {key[:7] for key in TARGET_ROWS["targets_cents"]}
        got = {"%s|%s" % (month, c): int(book.of(month, c) * 100) for month in months for c in sw.TARGET_CHANNELS
               if book.of(month, c) is not None}
        self.assertEqual(got, TARGET_ROWS["targets_cents"])
        self.assertEqual(book.bad_rows, TARGET_ROWS["bad_rows"])
        totals = {month: book.total(month) for month in TARGET_ROWS["month_totals_cents"]}
        self.assertEqual({k: v if v is None else int(v * 100) for k, v in totals.items()}, TARGET_ROWS["month_totals_cents"])

    def test_odd_rows_mean_the_same_as_on_the_page(self):
        cells = ["", "none", "None", "0", "0.00", "250,000.50", " 1,200.00 ", "1,00", "1.234", "-5", "S$5", "5-", "1e3",
                 "10000000", "10000000.01", "007", "12 000", "#REF!", ".5"]
        rows = [["2027", "3", "Shopee", a, b, "", "", ""] for a in cells for b in ("none", "40000.00", "abc", "")]
        rows += [[y, m_, c, "7", "none", "", "", ""] for y in ("2025", "2026", "2099", "2100", "27", " 2027", "2027.0")
                 for m_ in ("0", "1", "01", "12", "13", "1 ") for c in ("Shopee", "shopee", "Other")]
        rows += [[], [""] * 8, ["2027"], ["2027", "4", "Lazada", "9"]]
        books = [[TARGET_ROWS["rows"][0], *rows[:n]] for n in range(1, len(rows) + 1)]
        code = ("const T = require(process.argv[1]); process.stdout.write(JSON.stringify(JSON.parse(require('fs').readFileSync(0, 'utf8'))"
                ".map((rows) => { const b = T.read(rows); return [Object.fromEntries(Object.keys(b.now).map((k) => [k, b.now[k].cents])), b.bad]; })));")
        done = subprocess.run(["node", "-e", code, str(ROOT / "dashboards" / "hub" / "hub_targets.js")], input=json.dumps(books),
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-1500:])
        for sheet, (now, bad) in zip(books, json.loads(done.stdout)):
            book = sw.TargetBook(answer_rows(sheet))
            keys = {k.partition("|")[::2] for k in now}
            self.assertEqual({k: None if book.of(*k) is None else int(book.of(*k) * 100) for k in keys},
                             {k.partition("|")[::2]: v for k, v in now.items()}, sheet[-1])
            self.assertEqual(book.bad_rows, bad, sheet[-1])


class ReadTargetsTests(unittest.TestCase):
    """The call to the n8n reader: a fault is a word in the answer, never an error and never a held email."""

    RUN_ID = "sw-20261207T090000-abcdef"

    def read(self, sheet, cred=fake_cred):
        return sw.read_targets(TARGETS, self.RUN_ID, NOW, fetcher=sheet, cred_reader=cred, wait=lambda s: None)

    def test_one_call_with_the_secret_and_a_closed_question(self):
        sheet = Sheet(typed("2026-12", Shopee="4000.00"))
        book = self.read(sheet)
        self.assertEqual((book.problem, book.of("2026-12", "Shopee"), book.of("2026-12", "Lazada")), (None, Decimal("4000.00"), None))
        (call,) = sheet.calls
        self.assertEqual((call["url"], call["timeout"]), (TARGETS["webhook_url"], 20))
        self.assertEqual(call["headers"]["X-Fake-Targets"], "fake-secret-value")
        self.assertEqual(call["body"], {"schema": "xb.sales_targets.request.v1", "run_id": self.RUN_ID})

    def test_a_second_try_and_no_third(self):
        rows = typed("2026-12", Shopee="1")
        for first in (OSError("refused"), (502, b'{"ok":false,"reason":"TARGETS_GOOGLE_REFUSED"}'), (200, b"not json")):
            sheet = Sheet(rows, [first])
            self.assertEqual((self.read(sheet).problem, len(sheet.calls)), (None, 2))
        sheet = Sheet(rows, [OSError("refused")] * 3)
        self.assertEqual((self.read(sheet).problem, len(sheet.calls)), ("no_answer", 2))

    def test_every_fault_is_a_closed_word_and_no_target(self):
        def no_secret(target):
            raise sw.CredentialUnavailable()

        good = typed("2026-12", Shopee="1")
        for reply, problem in (
                (OSError("refused"), "no_answer"), (ValueError("odd"), "unexpected"),
                ((404, b""), "status_404"), ((302, b""), "status_302"), ((500, b"<html>"), "status_500"),
                ((502, b'{"ok":false,"reason":"TARGETS_GOOGLE_REFUSED"}'), "TARGETS_GOOGLE_REFUSED"),
                ((422, b'{"ok":false,"reason":"TARGETS_HEADERS"}'), "TARGETS_HEADERS"),
                ((422, b'{"ok":false,"reason":"some private text"}'), "status_422"),
                ((200, b"[]"), "wrong_answer"), ((200, b"\xff"), "wrong_answer"),
                ({"schema": "xb.other"}, "wrong_answer"), ({"ok": False}, "wrong_answer"), ({"more": 1}, "wrong_answer"),
                ({"run_id": "sw-20261207T090000-000000"}, "wrong_answer"),
                ({"rows": None}, "wrong_answer"), ({"rows": [[2, "2026"]]}, "wrong_answer"),
                ({"rows": [[2, 2026, 12, "Shopee", 5, "none"]]}, "wrong_answer"),
                ({"rows": [[3, "2026", "12", "Shopee", "5", "none"]] * 2}, "wrong_answer"),
                ({"read_at": "2026-12-07T00:00:05.000Z"}, "old_answer"), ({"read_at": "soon"}, "old_answer"), ({"read_at": None}, "old_answer")):
            with self.subTest(reply=reply):
                book = self.read(Sheet(good, [reply, reply]))
                self.assertEqual((book.problem, book.of("2026-12", "Shopee"), book.total("2026-12")), (problem, None, None))
        sheet = Sheet(good)
        self.assertEqual((self.read(sheet, no_secret).problem, sheet.calls), ("secret_unavailable", []))

    def test_an_answer_that_is_no_http_is_a_fault_like_any_other(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def answer():
            for _ in range(sw.TARGET_TRIES):
                with listener.accept()[0] as call:
                    call.recv(65536)
                    call.sendall(b"not http at all\r\n\r\n")

        server = threading.Thread(target=answer, daemon=True)
        server.start()
        hook = dict(TARGETS, webhook_url="http://127.0.0.1:%d/webhook/fake" % listener.getsockname()[1], timeout_seconds=5)
        book = sw.read_targets(hook, self.RUN_ID, NOW, cred_reader=fake_cred, wait=lambda s: None)
        server.join(5)
        self.assertEqual((server.is_alive(), book.problem, book.total("2026-12")), (False, "no_answer", None))

    def test_an_empty_sheet_is_no_fault(self):
        book = self.read(Sheet())
        self.assertEqual((book.problem, book.total("2026-12")), (None, None))


class AllChannelsLayoutTests(Base):
    """INT-AUT292-009/050: the week columns show their dates; there is no month to date table."""

    CELLS = (("mg_pos", ""), ("jbm_pos", ""), ("shopify", ""), ("marketplace", "Shopee"), ("marketplace", "Lazada"),
             ("other", ""))
    LABELS = ["MG POS", "JBM POS", "Shopify", "Shopee", "Lazada", "Other / wholesale", "Total"]

    def report(self, week_end, days, month_status=None, extras=sw.NO_EXTRAS):
        """The All channels report for one sale of `amount` per channel on each day given as {day: amount}."""
        lines = {c: [] for c in sw.CHANNELS}
        for day, amount in days.items():
            for channel, platform in self.CELLS:
                lines[channel].append(sw.Line(day, "IV", "IV-%s-%s" % (day, platform), "", channel, platform, "ZP001",
                                              "product", Decimal(1), Decimal(amount)))
        snap = sw.Snapshot(datetime.combine(week_end + timedelta(days=1), datetime.min.time()).replace(hour=2, minute=40),
                           week_end, date(2026, 8, 1), lines, [], month_status or {})
        ((kind, notice, _),) = sw.build_notices(snap, (ADJ,), {}, extras=extras)
        self.assertEqual((kind, sw.notice_problem(notice)), (sw.KIND_ALL, ""))
        return notice["report"]

    def columns(self, report, heading):
        return [c["label"] for c in section(report, heading)["columns"]]

    def test_week_columns_show_their_real_dates(self):
        for week_end, this, prior in (
                (date(2026, 12, 20), "14 - 20 Dec", "7 - 13 Dec"),
                (date(2026, 12, 6), "30 Nov - 6 Dec", "23 - 29 Nov"),
                (date(2027, 1, 3), "28 Dec - 3 Jan", "21 - 27 Dec")):
            with self.subTest(week_end=week_end):
                report = self.report(week_end, {week_end: "10.00"})
                self.assertEqual(self.columns(report, "By channel"), ["Channel", this, prior, "Change"])

    def test_the_newest_month_counts_only_the_month_the_week_ends_in(self):
        cases = (
            # The week to 6 Dec starts on 30 Nov: that day is in the week, never in December.
            (date(2026, 12, 6), {date(2026, 11, 30): "1000.00", date(2026, 12, 1): "10.00", date(2026, 12, 6): "1.00"},
             "Dec (to 6th)", "1,011.00", "66.00"),
            # A week over the new year: only January's days.
            (date(2027, 1, 3), {date(2026, 12, 31): "1000.00", date(2027, 1, 1): "10.00", date(2027, 1, 3): "1.00"},
             "Jan (to 3rd)", "1,011.00", "66.00"),
            # A month's earlier weeks count; a day after the Sunday (in Monday's files) does not.
            (date(2026, 12, 20), {date(2026, 12, 1): "1000.00", date(2026, 12, 20): "11.00", date(2026, 12, 21): "5.00"},
             "Dec (to 20th)", "11.00", "6,066.00"),
            # The Sunday is the month's last day: the whole month, named as such.
            (date(2027, 1, 31), {date(2027, 1, 1): "1000.00", date(2027, 1, 31): "11.00"}, "Jan 2027", "11.00", "6,066.00"),
        )
        for week_end, days, label, week, month in cases:
            with self.subTest(week_end=week_end):
                report = self.report(week_end, days)
                self.assertEqual(row(section(report, "By channel"), "MG POS")["cells"][1], week)
                newest = section(report, "Month by month")["rows"][0]["cells"]
                self.assertEqual((newest[0], newest[3]), (label, month))

    def test_without_the_targets_setting_the_table_has_no_target_columns(self):
        # As live until the targets are switched on: no column that holds nothing but "-".
        report = self.notices()[sw.KIND_ALL]["report"]
        table = section(report, "By channel")
        self.assertEqual([r["cells"][0] for r in table["rows"]], self.LABELS)
        self.assertEqual(self.columns(report, "By channel"), ["Channel", "30 Nov - 6 Dec", "23 - 29 Nov", "Change"])
        self.assertEqual((table["rows"][-1]["style"], "intro" in table), ("total", False))
        self.assertEqual(table["rows"][-1]["cells"][1], m(self.expected()))
        self.assertNotIn("target", json.dumps(report).lower())
        # The month so far still has its row. From the fake extract rows, not the code under test: 30 Nov is left out.
        self.assertEqual(row(section(report, "Month by month"), "Dec (to 6th)")["cells"][3], m(self.expected(start=date(2026, 12, 1))))

    def test_also_list_carries_the_double_count_and_the_provisional_months(self):
        # Both facts used to be told only in the Shopify and Marketplace emails.
        bullets = [r["cells"][0] for r in section(self.notices()[sw.KIND_ALL]["report"], sw.ALSO)["rows"]]
        self.assertEqual(bullets, [
            "1 Shopify order(s) may have a refund counted twice (credit note and invoice adjustment, same amount).",
            "Not final yet and may change: Lazada Nov 2026, Shopee Nov 2026, Lazada Dec 2026, Shopee Dec 2026."])

    def test_five_provisional_months_fit_one_bullet_uncut(self):
        # The most the platforms' closing rules leave open at once: early January.
        both = {"Lazada": "provisional", "Shopee": "provisional"}
        status = {"2026-11": {"Lazada": "provisional", "Shopee": "final"}, "2026-12": both, "2027-01": both}
        report = self.report(date(2027, 1, 3), {date(2027, 1, 3): "1.00"}, status)
        ((bullet,),) = [r["cells"] for r in section(report, sw.ALSO)["rows"]]
        self.assertEqual(bullet, "Not final yet and may change: Lazada Nov 2026, Lazada Dec 2026, Shopee Dec 2026, "
                                 "Lazada Jan 2027, Shopee Jan 2027.")

    def test_a_tiny_change_has_no_sign_in_the_table_headline_and_subject(self):
        # PR 555 G2 L3, through the built email: 6 x 66,990 against 6 x 67,000.
        report = self.report(date(2026, 12, 20), {date(2026, 12, 20): "66990.00", date(2026, 12, 13): "67000.00"})
        self.assertEqual({r["cells"][3] for r in section(report, "By channel")["rows"]}, {"0.0%"})
        self.assertEqual(report["headline"], "All channels net sales S$401,940.00, 0.0% on the prior week.")
        self.assertEqual(report["title"], "All channels week to 20 Dec: S$401,940 net sales, 0.0%")

    def test_no_also_list_when_nothing_applies(self):
        report = self.report(date(2026, 12, 20), {date(2026, 12, 20): "1.00"})
        self.assertNotIn(sw.ALSO, [s["heading"] for s in report["sections"]])

    def test_the_note_does_not_point_to_emails_that_are_off(self):
        (note,) = self.notices()[sw.KIND_ALL]["report"]["notes"]
        self.assertTrue(note.startswith("Ex-GST, AutoCount, all channels, as read at"), note)


NOV = "2026-11"


class MonthlyDueTests(unittest.TestCase):
    """Issue 292 slice C: the monthly email goes with the weekly run of the first Monday from the 3rd."""

    def test_due_on_the_first_monday_from_the_third_for_the_month_before(self):
        for day, want in (
                (date(2027, 1, 4), "2026-12"),    # the first live email
                (date(2027, 1, 5), "2026-12"),    # that week's run, a day late (the PC was off on Monday)
                (date(2027, 1, 11), "2026-12"),   # the next Monday tries again while it is unsent
                (date(2026, 12, 28), None),       # past the 20th: a late December move of the task sends no November email
                (date(2027, 1, 2), None),         # Saturday: that week's Monday was in December
                (date(2027, 2, 1), None), (date(2027, 2, 6), None), (date(2027, 2, 8), "2027-01"),
                (date(2027, 5, 3), "2027-04"), (date(2027, 6, 21), None)):
            with self.subTest(day=day):
                self.assertEqual(sw.monthly_due(day, 3), want)
        self.assertIsNone(sw.monthly_due(date(2027, 1, 4), 5))
        self.assertEqual(sw.monthly_due(date(2027, 1, 11), 5), "2026-12")
        # The latest setting still leaves a Monday in every month.
        for month in range(1, 13):
            self.assertTrue(any(sw.monthly_due(date(2027, month, d), 14) for d in range(1, 29)), month)


class MonthlyReportTests(Base):
    """The monthly All channels email from the real S2 files (November against October) and from small made-up months."""

    LABELS = AllChannelsLayoutTests.LABELS
    CELLS = AllChannelsLayoutTests.CELLS

    def real(self, shown=None):
        snap = self.snapshot()
        brands = sw.read_brand_months(self.f.settings(), snap, ("2026-10", NOV))
        notice, net = sw.build_monthly_notice(snap, NOV, brands, shown)
        self.assertEqual(sw.notice_problem(notice), "")
        return notice, net

    def made_up(self, month, sales, brands=None, data_from=date(2026, 8, 1), status=None, changed=None, extras=sw.NO_EXTRAS):
        """The report for {YYYY-MM: amount per channel}, one sale on the month's last day."""
        lines = {c: [] for c in sw.CHANNELS}
        for m_, amount in sales.items():
            day = sw.month_bounds(m_)[1]
            for channel, platform in self.CELLS:
                lines[channel].append(sw.Line(day, "IV", "IV-%s-%s" % (m_, platform), "", channel, platform, "ZP001",
                                              "product", Decimal(1), Decimal(amount)))
        now = sw.month_bounds(month)[1] + timedelta(days=4)
        snap = sw.Snapshot(datetime(now.year, now.month, now.day, 2, 40), sw.last_sunday(now), data_from, lines, [],
                           status or {}, tuple(sales), changed or {})
        brands = brands or {m_: {"ZZ": Decimal(a) * 6} for m_, a in sales.items()}
        notice, _ = sw.build_monthly_notice(snap, month, brands, None, extras)
        self.assertEqual(sw.notice_problem(notice), "")
        return notice["report"]

    def by_channel(self, start, end):
        return {"MG POS": self.expected(outlet="FAKE-OUTLET-MG", start=start, end=end),
                "JBM POS": self.expected(outlet="FAKE-OUTLET-JBM", start=start, end=end),
                "Shopify": self.expected(debtor="FAKE-DEBTOR-SHOPIFY", start=start, end=end),
                "Shopee": self.expected(debtor="FAKE-DEBTOR-SHOPEE", start=start, end=end),
                "Lazada": self.expected(debtor="FAKE-DEBTOR-LAZADA", start=start, end=end),
                "Other / wholesale": self.expected(debtor="FAKE-DEBTOR-TRADE", start=start, end=end),
                "Total": self.expected(start=start, end=end)}

    def test_the_month_against_the_month_before_by_channel(self):
        notice, net = self.real()
        report = notice["report"]
        nov = self.by_channel(date(2026, 11, 1), date(2026, 11, 30))
        octo = self.by_channel(date(2026, 10, 1), date(2026, 10, 31))
        table = section(report, "By channel")
        self.assertEqual([c["label"] for c in table["columns"]], ["Channel", "Nov 2026", "Oct 2026", "Change"])
        self.assertEqual([r["cells"][:3] for r in table["rows"]], [[k, m(nov[k]), m(octo[k])] for k in self.LABELS])
        self.assertEqual((notice["kind"], notice["ref"], net), ("SALES_MONTHLY_ALL", "month:2026-11", nov["Total"]))
        change = table["rows"][-1]["cells"][3]
        whole = "{:,.0f}".format(nov["Total"].quantize(Decimal("1")))
        self.assertEqual(report["title"], "All channels Nov 2026: S$%s net sales, %s" % (whole, change))
        self.assertEqual(notice["short"], report["title"])
        self.assertEqual(report["headline"], "All channels net sales S$%s, %s on Oct 2026." % (m(nov["Total"]), change))
        self.assertEqual(report["period"], "Nov 2026 - S$ ex-GST - AutoCount - compared with Oct 2026")
        self.assertEqual([k["label"] for k in report["kpis"]],
                         ["All channels", "Stores (MG + JBM)", "Online (Shopify + marketplace)", "Online share"])
        # Each tile's change is against October.
        groups = (["Total"], ["MG POS", "JBM POS"], ["Shopify", "Shopee", "Lazada"])
        changes = [sum(nov[k] for k in g) * 100 / sum(octo[k] for k in g) - 100 for g in groups]
        self.assertGreater(min(changes), 1)  # so none is shown as "= flat"
        self.assertEqual([k.get("delta") for k in report["kpis"]], ["+%.1f%%" % c for c in changes] + [None])

    def test_without_the_targets_setting_there_is_no_word_on_targets(self):
        report = self.real()[0]["report"]
        self.assertNotIn("target", json.dumps(report).lower())
        self.assertEqual([s["heading"] for s in report["sections"]][:2], ["By channel", "Month by month since Oct 2026"])

    def test_months_are_newest_first_up_to_twelve_with_a_bar_and_a_summary(self):
        months = ["2026-%02d" % n for n in range(8, 13)] + ["2027-%02d" % n for n in range(1, 10)]  # Aug 2026-Sep 2027
        sales = {m_: "%d.00" % (100 + i) for i, m_ in enumerate(months)}
        sales["2027-10"] = "9000.00"  # the current month's days are in the files, never in the email
        table = section(self.made_up("2027-09", sales), "Last 12 months")
        self.assertEqual([c["label"] for c in table["columns"]], ["Month", "Stores", "Online", "All"])
        self.assertEqual(len(table["rows"]), 12)
        self.assertEqual(table["rows"][0]["cells"], ["Sep 2027", "226.00", "339.00", "678.00"])
        self.assertEqual(table["rows"][-1]["cells"][0], "Oct 2026")
        self.assertEqual(table["intro"], "Newest first. Sep 2027 ranks 1st of 12.")
        short = section(self.made_up("2026-12", {k: sales[k] for k in months[:6]}), "Month by month since Aug 2026")
        self.assertEqual([r["cells"][0] for r in short["rows"]], ["Dec 2026", "Nov 2026", "Oct 2026", "Sep 2026", "Aug 2026"])
        self.assertTrue(short["intro"].endswith("Dec 2026 ranks 1st of 5. 12 months from the Jul 2027 report."), short["intro"])

    def test_brands_from_the_real_files_add_up_to_all_channels(self):
        report = self.real()[0]["report"]
        table = section(report, "By brand")
        self.assertEqual([c["label"] for c in table["columns"]], ["Brand", "Nov 2026", "Oct 2026", "Change"])
        self.assertEqual({r["cells"][0] for r in table["rows"]}, {"ZZ", "Total"})
        label, this, prior, change = section(report, "By channel")["rows"][-1]["cells"]
        self.assertEqual(table["rows"][-1]["cells"], [label, whole(this), whole(prior), change])

    def test_a_discount_on_no_item_has_its_own_row_and_stays_in_the_total(self):
        def take_five_dollars_off_an_item(data):
            channel = [c["name"] for c in data["channels"]].index("shopify")
            day, at, net = (data["row_fields"].index(f) for f in ("day", "channel", "net_sale"))
            next(r for r in data["rows"] if r[day] == 40 and r[at] == channel)[net] += 500
            month, at, discounts = (data["unallocated_fields"].index(f) for f in ("month", "channel", "discounts"))
            next(r for r in data["unallocated"] if r[month] == NOV and r[at] == channel)[discounts] -= 500

        plain = section(self.real()[0]["report"], "By brand")["rows"]
        self.f.edit_item_days(take_five_dollars_off_an_item)
        rows = section(self.real()[0]["report"], "By brand")["rows"]
        self.assertEqual(rows[-2]["cells"], ["Not on an item (discounts)", "-5", "0", "-"])
        self.assertEqual(rows[-1]["cells"], plain[-1]["cells"])

    def test_items_with_no_brand_are_one_plainly_named_row(self):
        before = section(self.real()[0]["report"], "By brand")["rows"]

        def blank_every_brand(data):
            at = data["item_fields"].index("brand")
            for item in data["items"]:
                item[at] = ""
        self.f.edit_item_days(blank_every_brand)
        rows = section(self.real()[0]["report"], "By brand")["rows"]
        self.assertEqual([r["cells"][0] for r in rows], ["Brand missing in AutoCount", "Total"])
        self.assertEqual(rows[-1]["cells"], before[-1]["cells"])

    def test_the_brand_table_is_kept_narrow_for_a_phone(self):
        # Whole dollars, and a long all-capitals word in title case; a name that may be initials stays as it is.
        names = {"FAKEWOODLANDS GEAR": "Fakewoodlands Gear", "O'FAKELANDER-X": "O'Fakelander-X", "FAKE CO": "FAKE CO",
                 "XYZ": "XYZ", "FakeWoodlandsCo": "FakeWoodlandsCo"}
        brands = {k: {n: Decimal("123456.50") - i for i, n in enumerate(names)} for k in ("2026-12", "2026-11")}
        brands["2026-12"][None] = Decimal("-0.30")
        table = section(self.made_up("2026-12", {"2026-11": "1.00", "2026-12": "2.00"}, brands), "By brand")
        self.assertEqual([r["cells"][0] for r in table["rows"][:5]], list(names.values()))
        self.assertEqual(table["rows"][0]["cells"][1:], ["123,457", "123,457", "0.0%"])
        self.assertEqual(table["rows"][5]["cells"][1:], ["0", "0", "-"])  # never "-0"
        for this, prior, shown in (("150", "100", "+50.0%"), ("250.4", "100", "+150%"), ("5000", "1", ">999%"),
                                   ("-50", "100", "-150%"), ("-5000", "1", "<-999%"), ("100.01", "100", "0.0%"),
                                   ("5", "0", "new"), ("1099.4", "100", "+999%"), ("1099.6", "100", ">999%")):
            with self.subTest(this=this, prior=prior):
                self.assertEqual(sw.change_narrow(Decimal(this), Decimal(prior)), shown)
        self.assertEqual(table["intro"], "Whole dollars, so rows may not add up exactly to the Total.")

    def test_top_twenty_brands_then_the_rest_then_what_is_on_no_item(self):
        now = {"BRAND %02d" % i: Decimal(1000 - i) for i in range(23)}
        now.update({"GONE": Decimal(0), "BACK": Decimal("-5.00"), None: Decimal("-2.50")})
        before = {"BRAND 00": Decimal(2000), "BRAND 21": Decimal(10), "GONE": Decimal(300), "OLD AND QUIET": Decimal(0)}
        report = self.made_up("2026-12", {"2026-11": "1.00", "2026-12": "2.00"}, {"2026-12": now, "2026-11": before})
        rows = section(report, "By brand")["rows"]
        self.assertEqual([r["cells"][0] for r in rows[:20]], ["BRAND %02d" % i for i in range(20)])
        self.assertEqual(rows[0]["cells"], ["BRAND 00", "1,000", "2,000", "-50.0%"])
        self.assertEqual(rows[1]["cells"][3], "new")
        # BRAND 20-22, GONE and BACK; a brand with nothing in either month is not counted.
        self.assertEqual(rows[20]["cells"], ["Other brands (5)", "2,932", "310", "+846%"])
        self.assertEqual(rows[21]["cells"], ["Not on an item (discounts)", "-3", "0", "-"])
        self.assertEqual(rows[22]["cells"][:3], ["Total", whole(m(sum(now.values()))), whole(m(sum(before.values())))])
        self.assertEqual((len(rows), rows[22]["style"]), (23, "total"))

    def test_also_this_month_names_what_can_still_change_and_what_did(self):
        report = self.made_up(
            "2026-12", {"2026-10": "1.00", "2026-11": "1.00", "2026-12": "1.00", "2027-01": "1.00"},
            status={"2026-11": {"Lazada": "provisional", "Shopee": "final"},
                    "2026-12": {"Lazada": "provisional", "Shopee": "provisional"},
                    "2027-01": {"Lazada": "provisional", "Shopee": "provisional"}},
            changed={"2026-10": {"documents": 3}, "2026-11": {"documents": 0}, "2026-12": None})
        self.assertEqual([r["cells"][0] for r in section(report, "Also this month")["rows"]], [
            "Not final yet and may change: Lazada Nov 2026, Lazada Dec 2026, Shopee Dec 2026.",
            "Documents changed in AutoCount later and not in these figures: Oct 2026 (3)."])
        quiet = self.made_up("2026-12", {"2026-11": "1.00", "2026-12": "1.00"})
        self.assertEqual([s["heading"] for s in quiet["sections"]],
                         ["By channel", "Month by month since Aug 2026", "By brand"])

    def test_a_long_list_of_changed_months_says_how_many_more(self):
        # A bullet holds 120 characters: the list is never cut in the middle.
        months = ["2026-%02d" % n for n in range(8, 13)] + ["2027-01", "2027-02"]
        report = self.made_up("2027-02", {k: "1.00" for k in months}, changed={k: {"documents": 12} for k in months})
        (row,) = section(report, "Also this month")["rows"]
        self.assertEqual(row["cells"], ["Documents changed in AutoCount later and not in these figures: "
                                        "Aug 2026 (12), Sep 2026 (12), Oct 2026 (12) and 4 more."])

    def test_last_months_figure_revised_since_it_was_sent(self):
        october = self.expected(start=date(2026, 10, 1), end=date(2026, 10, 31))
        for shown, said in ((october - Decimal("12.50"), True), (october - Decimal("0.99"), False), (None, False)):
            with self.subTest(shown=shown):
                text = json.dumps(self.real(shown)[0]["report"])
                line = "Oct 2026 was revised from S$%s to S$%s since last month's email." % (m(shown or 0), m(october))
                self.assertEqual(line in text, said)
                self.assertEqual("revised" in text, said)

    def test_sales_only_and_no_private_field(self):
        text = json.dumps(self.real()[0])
        for bad in PrivacyTests.FORBIDDEN + ["cost", "margin", "profit", "SGD", "#8", "#9"]:
            with self.subTest(forbidden=bad):
                self.assertNotIn(bad, text)
        (note,) = self.real()[0]["report"]["notes"]
        self.assertEqual(note, "Ex-GST, AutoCount, all channels, as read at 02:40 on Mon 7 Dec. Definitions: sales_weekly.md")


class MonthlyRunTests(Base):
    """The monthly email's checks, sending, retries and holds, on Monday 7 Dec (due for November)."""

    def job(self, now=NOW, poster=None, month=None, monthly_from_day=None, **kw):
        return sw.SalesWeeklyRun(self.f.settings(monthly_from_day=monthly_from_day, **kw), now,
                                 poster=poster or FakePoster(), cred_reader=fake_cred, month=month)

    def state(self):
        return json.loads((self.f.record / sw.STATE_FILE).read_text(encoding="utf-8"))

    def test_one_read_sends_the_weekly_then_the_monthly_once(self):
        poster, reads = FakePoster(), []
        job = self.job(poster=poster)
        job.reader = lambda *a: reads.append(1) or sw.read_snapshot(*a)
        code, summary = job.run()
        self.assertEqual((code, summary["sent"], summary["monthly"]["sent"]), (0, ["SALES_WEEKLY_ALL"], ["SALES_MONTHLY_ALL"]))
        self.assertEqual(len(reads), 1)
        weekly, monthly = (c["event"] for c in poster.calls)
        self.assertEqual((weekly["schema"], weekly["notices"][0]["kind"]), ("xb.sales_weekly.v1", "SALES_WEEKLY_ALL"))
        self.assertEqual({k: v for k, v in monthly.items() if k not in ("notices", "run_id")},
                         {"schema": "xb.sales_monthly.v1", "event": "sales_monthly", "month": NOV, "outcome": "send",
                          "hold_code": None, "held_channel": None})
        self.assertRegex(monthly["run_id"], r"^sm-20261207T090000-[0-9a-f]{6}$")
        self.assertEqual([n["ref"] for n in monthly["notices"]], ["month:2026-11"])
        net = self.expected(start=date(2026, 11, 1), end=date(2026, 11, 30))
        self.assertEqual(Decimal(self.state()["months"][NOV]["sent"]["SALES_MONTHLY_ALL"]["net"]), net)
        record = json.loads((self.f.record / "sales_monthly_2026-11.json").read_text(encoding="utf-8"))
        self.assertEqual((record["month"], record["outcome"], record["posts"]),
                         (NOV, "send", [{"post": "SALES_MONTHLY_ALL", "result": "posted"}]))
        again = FakePoster()
        code, summary = self.job(datetime(2026, 12, 14, 9, 0), again, month=NOV).run()
        self.assertEqual((code, summary["outcome"], again.calls), (0, "already_sent", []))

    def test_a_failed_monthly_post_is_retried_alone(self):
        code, summary = self.job(poster=FakePoster([200, 400])).run()
        self.assertEqual((code, summary["sent"], summary["monthly"]["failed"]),
                         (sw.EXIT_POST_FAILED, ["SALES_WEEKLY_ALL"], ["SALES_MONTHLY_ALL"]))
        poster = FakePoster()
        code, summary = self.job(datetime(2026, 12, 7, 10, 0), poster).run()
        self.assertEqual((code, summary["outcome"], summary["monthly"]["sent"]), (0, "already_sent", ["SALES_MONTHLY_ALL"]))
        self.assertEqual([c["event"]["schema"] for c in poster.calls], ["xb.sales_monthly.v1"])

    def test_not_due_leaves_no_trace(self):
        code, summary = self.job(monthly_from_day=8).run()
        self.assertEqual((code, summary["sent"]), (0, ["SALES_WEEKLY_ALL"]))
        self.assertNotIn("monthly", summary)
        self.assertNotIn("months", self.state())

    def test_a_fault_in_the_item_file_holds_only_the_monthly(self):
        def cut_a_cent(data):
            first = data["row_fields"].index("day"), data["row_fields"].index("net_sale")
            target = next(r for r in data["rows"] if r[first[0]] == 40)  # 10 Nov
            target[first[1]] -= 1

        def move_between_channels(data):  # 5.00 on 10 Nov: the month's total is still right
            day, channel, net = (data["row_fields"].index(f) for f in ("day", "channel", "net_sale"))
            rows = {r[channel]: r for r in data["rows"] if r[day] == 40}
            a, b = sorted(rows)[:2]
            rows[a][net] -= 500
            rows[b][net] += 500

        def cut_a_cent_the_month_before(data):
            day, net = data["row_fields"].index("day"), data["row_fields"].index("net_sale")
            next(r for r in data["rows"] if r[day] == 9)[net] -= 1  # 10 Oct

        def not_in_the_manifest():
            manifest = self.f.load(sw.MANIFEST_FILE)
            del manifest["outputs"]["finance"]["sales_item_days.json.gz"]
            self.f.save(sw.MANIFEST_FILE, manifest)

        def odd_change_count():
            feed = self.f.load(sw.FEED_FILE)
            feed["months"][0]["changed_since_final"] = {"documents": "many"}
            self.f.save(sw.FEED_FILE, feed)

        def rename_channel(data):
            data["channels"][0]["name"] = "kiosk"

        cases = (
            (lambda: self.f.edit_item_days(cut_a_cent), sw.HOLD_TIE_OUT, "brands"),
            (lambda: self.f.edit_item_days(move_between_channels), sw.HOLD_TIE_OUT, "brands"),
            (lambda: self.f.edit_item_days(cut_a_cent_the_month_before), sw.HOLD_TIE_OUT, "brands"),
            (lambda: self.f.edit_item_days(lambda d: d.update(as_of_local="2026-12-06T02:40:00")), sw.HOLD_STALE, "files"),
            (lambda: self.f.edit_item_days(lambda d: None, refresh_manifest=False), sw.HOLD_TIE_OUT, "files"),
            (lambda: self.f.edit_item_days(lambda d: d.pop("items")), sw.HOLD_UNREADABLE, "files"),
            (lambda: self.f.edit_item_days(lambda d: d["rows"][0].__setitem__(2, -1)), sw.HOLD_UNREADABLE, "files"),
            (lambda: self.f.edit_item_days(lambda d: d.update(schema="other")), sw.HOLD_UNREADABLE, "files"),
            (lambda: self.f.edit_item_days(rename_channel), sw.HOLD_UNREADABLE, "files"),
            (lambda: (self.f.finance / "sales_item_days.json.gz").unlink(), sw.HOLD_FILES_MISSING, "files"),
            (not_in_the_manifest, sw.HOLD_FILES_MISSING, "files"),
            (odd_change_count, sw.HOLD_UNREADABLE, "files"),
        )
        for number, (break_it, code, part) in enumerate(cases):
            with self.subTest(case=number):
                self.f = S2Folders(self.s2, tempfile.mkdtemp(dir=self.tmp))
                break_it()
                early = FakePoster()
                exit_code, summary = self.job(datetime(2026, 12, 7, 11, 0), early).run()
                self.assertEqual((exit_code, summary["outcome"], summary["sent"]), (0, "send", ["SALES_WEEKLY_ALL"]))
                self.assertEqual((summary["monthly"]["outcome"], summary["monthly"]["hold_code"],
                                  summary["monthly"]["held_channel"]), ("held", code, part))
                self.assertEqual(len(early.calls), 1)
                final = FakePoster()
                self.job(datetime(2026, 12, 7, 12, 0), final).run()
                (held,) = [c["event"] for c in final.calls]
                self.assertEqual((held["schema"], held["month"], held["outcome"], held["hold_code"], held["held_channel"],
                                  held["notices"]), ("xb.sales_monthly.v1", NOV, "held", code, part, []))
                again = FakePoster()
                self.job(datetime(2026, 12, 14, 12, 0), again, month=NOV).run()
                self.assertNotIn(code, [c["event"]["hold_code"] for c in again.calls])  # alerted once per code

    def test_a_weekly_fault_holds_both(self):
        self.f.set_as_of("2026-12-06T23:00:00")
        poster = FakePoster()
        code, summary = self.job(datetime(2026, 12, 7, 12, 0), poster).run()
        self.assertEqual((code, summary["hold_code"], summary["monthly"]["hold_code"]), (0, sw.HOLD_STALE, sw.HOLD_STALE))
        self.assertEqual([(c["event"]["event"], c["event"]["outcome"]) for c in poster.calls],
                         [("sales_weekly", "held"), ("sales_monthly", "held")])

    def test_a_month_not_finished_when_the_files_were_read_is_held(self):
        # By hand on Tue 1 Dec 01:00 with files read on Mon 30 Nov: good for the week, not for November. The files
        # on disk carry the same read time, so only the check of the month's last day can hold it.
        self.f.set_as_of("2026-11-30T02:40:00")
        self.f.edit_item_days(lambda data: data.update(as_of_local="2026-11-30T02:40:00"))
        snap = sw.Snapshot(datetime(2026, 11, 30, 2, 40), date(2026, 11, 29), DATA_FROM, {c: [] for c in sw.CHANNELS}, [],
                           {}, ("2026-10", NOV), {})
        job = self.job(datetime(2026, 12, 1, 1, 0), month=NOV)
        job.reader = lambda *a: snap
        code, summary = job.run()
        self.assertEqual((summary["month"], summary["outcome"], summary["hold_code"], summary["held_channel"]),
                         (NOV, "held", sw.HOLD_STALE, "files"))

    def test_a_delivery_that_arrives_between_the_two_reads_is_held(self):
        # The manifest is read again with the per-item file: a newer one means the sales lines are now old.
        snap = self.snapshot()
        manifest = self.f.load(sw.MANIFEST_FILE)
        manifest["as_of_local"] = "2026-12-07T08:40:00"
        self.f.save(sw.MANIFEST_FILE, manifest)
        with self.assertRaises(sw.Hold) as caught:
            sw.read_brand_months(self.f.settings(), snap, ("2026-10", NOV))
        self.assertEqual((caught.exception.code, caught.exception.channel), (sw.HOLD_STALE, "files"))

    def test_a_month_the_feed_does_not_hold_is_held(self):
        # Without the feed's month row nothing tied the month's channels to it.
        for month in ("2026-10", NOV):
            with self.subTest(month=month):
                self.f = S2Folders(self.s2, tempfile.mkdtemp(dir=self.tmp))
                feed = self.f.load(sw.FEED_FILE)
                feed["stores"]["months"] = [r for r in feed["stores"]["months"] if r["month"] != month]
                self.f.save(sw.FEED_FILE, feed)
                _, summary = self.job().run()
                self.assertEqual((summary["outcome"], summary["monthly"]["hold_code"], summary["monthly"]["held_channel"]),
                                 ("send", sw.HOLD_FILES_MISSING, "files"))

    def test_the_revised_figure_comes_from_last_months_state(self):
        self.f.record.mkdir(parents=True)
        months = {"2026-10": {"sent": {"SALES_MONTHLY_ALL": {"at": "2026-11-09T09:00:00", "net": "1.00"}}, "held_posted": []}}
        (self.f.record / sw.STATE_FILE).write_text(json.dumps({"schema": sw.STATE_SCHEMA, "weeks": {}, "months": months}),
                                                   encoding="utf-8")
        poster = FakePoster()
        self.job(poster=poster).run()
        bullets = [r["cells"][0] for r in section(poster.calls[1]["event"]["notices"][0]["report"], "Also this month")["rows"]]
        self.assertTrue(any(b.startswith("Oct 2026 was revised from S$1.00 to S$") for b in bullets), bullets)

    def test_state_keeps_thirteen_months_and_a_damaged_one_is_never_overwritten(self):
        self.f.record.mkdir(parents=True)
        slot = {"sent": {}, "held_posted": []}
        months = {"20%02d-%02d" % (25 + n // 12, n % 12 + 1): slot for n in range(9, 22)}  # Oct 2025 - Oct 2026
        path = self.f.record / sw.STATE_FILE
        path.write_text(json.dumps({"schema": sw.STATE_SCHEMA, "weeks": {}, "months": months}), encoding="utf-8")
        self.job().run()
        kept = sorted(self.state()["months"])
        self.assertEqual((len(kept), kept[0], kept[-1]), (13, "2025-11", NOV))
        for bad in ([], {"2026-10": {"sent": []}}, {"2026-10": 1}):
            with self.subTest(bad=bad):
                text = json.dumps({"schema": sw.STATE_SCHEMA, "weeks": {}, "months": bad})
                path.write_text(text, encoding="utf-8")
                poster = FakePoster()
                _, summary = self.job(datetime(2026, 12, 7, 12, 0), poster).run()
                self.assertEqual((summary["hold_code"], summary["held_channel"]), (sw.HOLD_UNREADABLE, "state"))
                self.assertEqual([c["event"]["event"] for c in poster.calls], ["sales_weekly"])  # one alert, one cause
                self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_commands_by_hand(self):
        from contextlib import redirect_stdout
        config = Path(self.tmp) / "settings.json"
        raw = SettingsTests.raw(SettingsTests(), finance_folder=str(self.f.finance), sales_folder=str(self.f.sales),
                                record_dir=str(self.f.record))
        config.write_text(json.dumps(raw), encoding="utf-8")
        event = Path(self.tmp) / "event.json"
        poster = FakePoster()

        def main(*args, now=NOW):
            out = io.StringIO()
            with redirect_stdout(out):
                code = sw.main([args[0], "--config", str(config), *args[1:]], now=now, poster=poster, cred_reader=fake_cred)
            self.assertNotRegex(out.getvalue(), r"\d+\.\d\d")
            return code, json.loads(out.getvalue())

        code, both = main("check")
        self.assertEqual((code, both["outcome"], both["monthly"]["outcome"]), (0, "send", "send"))
        # By hand, any day of the next month, before or after the scheduled Monday.
        code, one = main("check", "--month", NOV, "--write-event", str(event), now=datetime(2026, 12, 7, 10, 0))
        self.assertEqual((code, one["month"], [n["kind"] for n in one["notices"]]), (0, NOV, ["SALES_MONTHLY_ALL"]))
        self.assertEqual(json.loads(event.read_text(encoding="utf-8"))["schema"], "xb.sales_monthly.v1")
        self.assertFalse(self.f.record.exists())
        self.assertEqual(poster.calls, [])
        for bad in ("2026-10", "2026-12", "2026-11-01", "11-2026", "x"):
            with self.subTest(bad=bad):
                self.assertEqual(main("run", "--month", bad), (sw.EXIT_SETTINGS, {"ok": False, "code": "month_not_last_month"}))
        self.assertEqual(poster.calls, [])
        code, sent = main("run", "--month", NOV)
        self.assertEqual((code, sent["sent"]), (0, ["SALES_MONTHLY_ALL"]))
        self.assertEqual([c["event"]["event"] for c in poster.calls], ["sales_monthly"])


class TargetColumnsTests(unittest.TestCase):
    """Target and Of target in the By channel table of the weekly and the monthly email (#292 rows 184 and 213)."""

    CELLS, report = AllChannelsLayoutTests.CELLS, AllChannelsLayoutTests.report
    HOW = "Week target: the month's target shared evenly over its days "

    def book(self, *months, **targets):
        """Extras with these targets typed for each of `months` (December without any)."""
        rows = [r for month in months or ("2026-12",) for r in typed(month, **targets)]
        return self.sheet(rows)

    @staticmethod
    def sheet(rows):
        return sw.Extras(targets=sw.TargetBook(answer_rows([TARGET_ROWS["rows"][0], *rows])))

    def weekly(self, extras, week_end=date(2026, 12, 20), sales="1000.00"):
        """The email of a week with `sales` per channel, and half of 1,000.00 the week before."""
        return self.report(week_end, {week_end: sales, week_end - timedelta(days=7): "500.00"}, extras=extras)

    def monthly(self, extras):
        return MonthlyReportTests.made_up(self, "2026-12", {"2026-11": "500.00", "2026-12": "1000.00"}, extras=extras)

    def target(self, extras, week_end, name="Shopee", sales="1000.00"):
        return row(section(self.weekly(extras, week_end, sales), "By channel"), name)["cells"][2:4]

    def under(self, report):
        """What stands right under the By channel table, when it is not the next table."""
        after = report["sections"][1]
        return after["rows"][0]["cells"][0] if after["kind"] == "bullets" else None

    def test_a_plain_week_has_each_channels_part_of_the_month(self):
        report = self.weekly(self.book(MG_store="4000.00", JBM_store="1500.50", Shopify="0", Shopee="333.00", Lazada="none",
                                       Wholesale_and_other="8000"))
        table = section(report, "By channel")
        self.assertEqual([c["label"] for c in table["columns"]],
                         ["Channel", "14 - 20 Dec", "Week target", "Of target", "7 - 13 Dec", "Change"])
        # 7 of December's 31 days: 4,000 is 903.23, and the share is of that, not of the 903 shown.
        self.assertEqual([r["cells"] for r in table["rows"]], [
            ["MG POS", "1,000", "903", "110.7%", "500", "+100%"], ["JBM POS", "1,000", "339", "295.1%", "500", "+100%"],
            ["Shopify", "1,000", "0", "-", "500", "+100%"], ["Shopee", "1,000", "75", "1329.9%", "500", "+100%"],
            ["Lazada", "1,000", "-", "-", "500", "+100%"], ["Other / wholesale", "1,000", "1,806", "55.4%", "500", "+100%"],
            ["Total", "6,000", "-", "-", "3,000", "+100%"]])   # Lazada has none: no total
        self.assertEqual(table["intro"], "Whole dollars, so rows may not add up exactly to the Total.")
        self.assertEqual(self.under(report), self.HOW + "(7 of 31 in Dec).")
        self.assertEqual(report["headline"], "All channels net sales S$6,000.00, +100.0% on the prior week.")

    def test_a_week_across_two_months_adds_a_part_of_each(self):
        extras = self.sheet(typed("2026-12", Shopee="3100") + typed("2027-01", Shopee="6200"))
        report = self.weekly(extras, date(2027, 1, 3))
        # 28-31 Dec at 100 a day, 1-3 Jan at 200 a day.
        self.assertEqual(row(section(report, "By channel"), "Shopee")["cells"][2:4], ["1,000", "100.0%"])
        self.assertEqual(self.under(report), self.HOW + "(4 of 31 in Dec, 3 of 31 in Jan).")

    def test_a_month_without_a_target_leaves_the_week_without_one(self):
        for month in ("2026-12", "2027-01"):
            with self.subTest(typed=month):
                report = self.weekly(self.book(month, Shopee="3100"), date(2027, 1, 3))
                self.assertEqual({tuple(r["cells"][2:4]) for r in section(report, "By channel")["rows"]}, {("-", "-")})
                # No target shown, so not a word on how it is worked out, but which month has none (row 216).
                self.assertEqual(self.under(report), "No week target where none is typed for %s: Shopee." % (
                    "Jan 2027" if month == "2026-12" else "Dec 2026"))

    def test_february_has_its_own_number_of_days(self):
        for year, day, target in ((2027, 14, "700"), (2028, 13, "676")):   # 7 of 28 days, 7 of 29
            with self.subTest(year=year):
                extras = self.book("%d-02" % year, Shopee="2800")
                report = self.weekly(extras, date(year, 2, day))
                self.assertEqual(row(section(report, "By channel"), "Shopee")["cells"][2], target)
                self.assertEqual(self.under(report), self.HOW + "(7 of %d in Feb)." % (28 if year == 2027 else 29))
        # 28 Feb-5 Mar 2028: the 29th counts too.
        self.assertEqual(self.target(self.sheet(typed("2028-02", Shopee="2900") + typed("2028-03", Shopee="6200")),
                                     date(2028, 3, 5)), ["1,200", "83.3%"])

    def test_the_target_is_rounded_once_at_the_end(self):
        # 4/31 of 3.10 is 0.40 and 3/31 of 1.03 is 0.0997: 0.4997 is 0. Rounding the parts to the cent first gives 0.50, so 1.
        extras = self.sheet(typed("2026-12", Shopee="3.10") + typed("2027-01", Shopee="1.03"))
        self.assertEqual(self.target(extras, date(2027, 1, 3))[0], "0")
        # Exactly half a dollar goes up: 8/31 and 7.5/31 have no end as decimals, their sum is 0.5.
        half = self.sheet(typed("2026-12", Shopee="2.00") + typed("2027-01", Shopee="2.50"))
        self.assertEqual(self.target(half, date(2027, 1, 3))[0], "1")
        # The share too: 256.20 of 1,200 x 7/31 is exactly 94.55%, which decimals cut off at some digit make 94.5%.
        self.assertEqual(self.target(self.book(Shopee="1200"), date(2026, 12, 20), sales="256.20"), ["271", "94.6%"])
        # A return in a quiet week: never "-0.0%".
        self.assertEqual(self.target(self.book(Shopee="100000"), date(2026, 12, 20), sales="-1.00")[1], "0.0%")

    def test_two_channels_with_one_target_have_a_row_of_their_own(self):
        targets = dict(MG_store_plus_Shopify="3100.00", JBM_store="620.00", Shopee="1.00", Lazada="1.00",
                       Shopee_plus_Lazada="6200.00", Wholesale_and_other="5580.00")
        last = lambda report: [(r["cells"], r.get("style")) for r in section(report, "By channel")["rows"][-3:]]
        self.assertEqual(last(self.weekly(self.book(**targets))), [
            (["MG POS + Shopify", "2,000", "700", "285.7%", "1,000", "+100%"], "muted"),
            (["Shopee + Lazada", "2,000", "1,400", "142.9%", "1,000", "+100%"], "muted"),
            (["Total", "6,000", "3,500", "171.4%", "3,000", "+100%"], "total")])   # 15,500 x 7/31: the parts are not added again
        self.assertEqual(last(self.monthly(self.book(**targets))), [
            (["MG POS + Shopify", "2,000", "3,100", "64.5%", "1,000", "+100%"], "muted"),
            (["Shopee + Lazada", "2,000", "6,200", "32.3%", "1,000", "+100%"], "muted"),
            (["Total", "6,000", "15,500", "38.7%", "3,000", "+100%"], "total")])

    def test_together_in_one_month_and_each_in_the_next(self):
        rest = dict(JBM_store="0", Shopee="0", Lazada="0", Wholesale_and_other="0")
        rows = (typed("2026-12", MG_store_plus_Shopify="3100", **rest) + typed("2027-01", MG_store="3100", Shopify="3100", **rest))
        table = section(self.weekly(self.sheet(rows), date(2027, 1, 3)), "By channel")
        # 4 days at 100 and 3 at 200. Alone, neither has a target for December.
        self.assertEqual(row(table, "MG POS")["cells"][2:4], ["-", "-"])
        self.assertEqual(row(table, "MG POS + Shopify")["cells"][2:4], ["1,000", "200.0%"])
        self.assertEqual(row(table, "Total")["cells"][2:4], ["1,000", "600.0%"])
        only_december = section(self.weekly(self.sheet(rows[:1]), date(2027, 1, 3)), "By channel")
        self.assertEqual(row(only_december, "MG POS + Shopify")["cells"][2:4], ["-", "-"])

    def test_the_total_has_a_target_when_every_channel_has_one(self):
        each = dict(MG_store="3100", JBM_store="310", Shopify="3100", Shopee="1550", Lazada="1550", Wholesale_and_other="6200")
        self.assertEqual(self.target(self.book(**each), date(2026, 12, 20), "Total"), ["3,570", "168.1%"])   # 15,810 x 7/31
        both = self.sheet(typed("2026-12", **each) + typed("2027-01", **each))
        self.assertEqual(self.target(both, date(2027, 1, 3), "Total")[0], "3,570")
        short = self.sheet(typed("2026-12", **each) + typed("2027-01", **{k: v for k, v in each.items() if k != "Lazada"}))
        self.assertEqual(self.target(short, date(2027, 1, 3), "Total"), ["-", "-"])

    def test_the_monthly_email_has_the_target_of_the_whole_month(self):
        report = self.monthly(self.book(Shopee="4000.50"))
        table = section(report, "By channel")
        self.assertEqual([c["label"] for c in table["columns"]],
                         ["Channel", "Dec", "Month target", "Of target", "Nov", "Change"])
        self.assertEqual(row(table, "Shopee")["cells"], ["Shopee", "1,000", "4,001", "25.0%", "500", "+100%"])
        self.assertEqual({tuple(r["cells"][2:4]) for r in table["rows"] if r["cells"][0] != "Shopee"}, {("-", "-")})
        self.assertEqual([s["heading"] for s in report["sections"]], ["By channel", "Month by month since Aug 2026", "By brand"])

    def test_the_text_only_email_has_the_target_columns_too(self):
        weekly = self.weekly(self.book(Shopee="3100"))
        lines = sw.report_lines(weekly)
        self.assertIn("- Shopee; 14 - 20 Dec 1,000; Week target 700; Of target 142.9%; 7 - 13 Dec 500; Change +100%", lines)
        self.assertIn("- " + self.HOW + "(7 of 31 in Dec).", lines)
        self.assertNotIn("##", [line.strip() for line in lines])   # the line under the table has no heading
        self.assertIn("- Shopee; Dec 1,000; Month target 3,100; Of target 32.3%; Nov 500; Change +100%",
                      sw.report_lines(self.monthly(self.book(Shopee="3100"))))

    def test_a_sheet_that_could_not_be_read_is_said_once_and_shows_no_target(self):
        extras = sw.Extras(targets=sw.TargetBook(problem="no_answer"))
        line = 'The sales targets could not be read this time, so the target columns show "-".'
        for report, also in ((self.weekly(extras), sw.ALSO), (self.monthly(extras), "Also this month")):
            table = section(report, "By channel")
            self.assertEqual({tuple(r["cells"][2:4]) for r in table["rows"]}, {("-", "-")})
            self.assertEqual([r["cells"][0] for r in section(report, also)["rows"]], [line])
            self.assertEqual(json.dumps(report).count("target columns"), 1)


class BoardTests(unittest.TestCase):
    """The drawing of the two All channels emails, the scoreboard (#292 rows 214 to 216): `board` in the report. Its figures
    are the ones of the tables, which the plain text version keeps."""

    CELLS, report = AllChannelsLayoutTests.CELLS, AllChannelsLayoutTests.report
    book, sheet, weekly, monthly = (TargetColumnsTests.book, staticmethod(TargetColumnsTests.sheet),
                                    TargetColumnsTests.weekly, TargetColumnsTests.monthly)
    EACH = dict(MG_store="3100", JBM_store="310", Shopify="3100", Shopee="1550", Lazada="1550", Wholesale_and_other="6200")

    @staticmethod
    def charts(report):
        return {c["kind"]: c for c in report["board"]["charts"]}

    def targets(self, report):
        return {r["name"]: r for r in self.charts(report)["targets"]["rows"]}

    def sales(self, week_end, extras=sw.NO_EXTRAS, status=None, **nets):
        """A weekly report with these nets {channel or platform: {day: amount}}; the others sold nothing."""
        lines = {c: [] for c in sw.CHANNELS}
        for name, days in nets.items():
            channel = "marketplace" if name in sw.PLATFORMS else name
            for day, amount in days.items():
                lines[channel].append(sw.Line(day, "IV", "IV-%s-%s" % (day, name), "", channel, name if channel == "marketplace" else "",
                                              "ZP001", "product", Decimal(1), Decimal(amount)))
        snap = sw.Snapshot(datetime.combine(week_end + timedelta(days=1), datetime.min.time()).replace(hour=2, minute=40), week_end,
                           date(2026, 8, 1), lines, [], status or {})
        ((_, notice, _),) = sw.build_notices(snap, (ADJ,), {}, extras=extras)
        self.assertEqual(sw.notice_problem(notice), "")
        return notice["report"]

    def test_every_figure_is_the_one_of_the_table(self):
        book = self.book(**dict(self.EACH, JBM_store="620"))
        weekly, monthly = self.weekly(book), self.monthly(book)
        for report in (weekly, monthly):
            table = {r["cells"][0]: r["cells"] for r in section(report, "By channel")["rows"]}
            total, drawn = report["board"]["total"], self.targets(report)
            self.assertEqual(list(drawn), AllChannelsLayoutTests.LABELS[:-1])
            for name, r in [*drawn.items(), ("Total", total)]:
                self.assertEqual([r["amount"], "S$" + table[name][2], r["target"]["share"], r["change"]],
                                 ["S$" + table[name][1], r["target"]["amount"], table[name][3], table[name][5]], name)
            self.assertEqual(total["amount"], report["kpis"][0]["value"])
        self.assertEqual((weekly["board"]["name"], weekly["board"]["total"]["against"]), ("Week to 20 Dec", "last week"))
        self.assertEqual((monthly["board"]["name"], monthly["board"]["total"]["against"]), ("December 2026", "November"))

    def test_a_share_is_rounded_before_it_is_capped(self):
        # 999.95% rounds to 1000.0%, which the email's own check refuses: that week had no email at all.
        for part, share in (("6999.60", "999.9%"), ("6999.64", "999.9%"), ("6999.65", ">999%"), ("6999.80", ">999%"), ("6999.99", ">999%"), ("7000", ">999%"),
                            ("-6999.60", "-999.9%"), ("-6999.64", "-999.9%"), ("-6999.65", "<-999%"), ("-6999.80", "<-999%"), ("-7000", "<-999%")):
            with self.subTest(part=part):
                report = self.sales(date(2026, 12, 20), sw.Extras(targets=self.book(MG_store="3100").targets), mg_pos={date(2026, 12, 16): part})
                self.assertEqual(self.targets(report)["MG POS"]["target"], {"amount": "S$700", "share": share})

    def test_the_weekly_and_the_monthly_have_their_own_charts(self):
        weekly, monthly = self.weekly(self.book(**self.EACH)), self.monthly(self.book(**self.EACH))
        self.assertEqual([(c["kind"], c["heading"]) for c in weekly["board"]["charts"]],
                         [("targets", "Channels against target"), ("split", "Where sales came from"), ("columns", "Last 8 weeks")])
        self.assertEqual([(c["kind"], c["heading"]) for c in monthly["board"]["charts"]],
                         [("targets", "Channels against target"), ("split", "Where sales came from"), ("bars", "Month by month"),
                          ("bars", "Top brands")])
        # Columns stand oldest first, as the table's weeks read from the bottom up.
        weeks = self.charts(weekly)["columns"]["rows"]
        table = section(weekly, "Last 8 weeks")["rows"][::-1]
        self.assertEqual([r["name"] for r in weeks], [r["cells"][0] for r in table])
        self.assertEqual([sum(r["parts"]) for r in weeks], [int(Decimal(r["cells"][3].replace(",", ""))) for r in table])
        self.assertEqual(weeks[-1], {"name": "20 Dec", "figure": "6k", "parts": [2000, 3000, 1000]})
        self.assertEqual([(k["name"], k["colour"]) for k in self.charts(weekly)["columns"]["key"]],
                         [("Stores", "mg"), ("Online", "shopify"), ("Wholesale", "other")])
        months = monthly["board"]["charts"][2]["rows"]
        self.assertEqual([(r["name"], r["figure"], r["value"], r["colour"]) for r in months[:2]],
                         [("Dec 2026", "6k", 6000, "all"), ("Nov 2026", "3k", 3000, "pale")])
        self.assertEqual(monthly["board"]["charts"][3]["rows"],
                         [{"name": "ZZ", "figure": "6k", "value": 6000, "colour": "all", "change": "+100%"}])

    def test_only_five_brands_that_sold_are_drawn(self):
        brands = {"2026-12": {"Brand %d" % n: Decimal(100 * n) for n in range(1, 8)}, "2026-11": {"Brand 1": Decimal("6000")}}
        brands["2026-12"]["Returned"] = Decimal("-10")
        report = MonthlyReportTests.made_up(self, "2026-12", {"2026-11": "1000.00", "2026-12": "465.00"}, brands=brands)
        self.assertEqual([r["name"] for r in report["board"]["charts"][-1]["rows"]], ["Brand %d" % n for n in (7, 6, 5, 4, 3)])

    def test_two_channels_with_one_target_are_one_bar_in_two_colours(self):
        targets = dict(MG_store_plus_Shopify="3100.00", JBM_store="620.00", Shopee="1.00", Lazada="1.00",
                       Shopee_plus_Lazada="6200.00", Wholesale_and_other="5580.00")
        drawn = self.targets(self.weekly(self.book(**targets)))
        self.assertEqual(list(drawn), ["MG POS + Shopify", "JBM POS", "Shopee + Lazada", "Other / wholesale"])
        self.assertEqual((drawn["Shopee + Lazada"]["parts"], drawn["Shopee + Lazada"]["target"]),
                         ([{"colour": "shopee", "value": 1000}, {"colour": "lazada", "value": 1000}], {"amount": "S$1,400", "share": "142.9%"}))
        # Where the sales came from keeps them apart.
        self.assertEqual([r["name"] for r in self.charts(self.weekly(self.book(**targets)))["split"]["rows"]],
                         AllChannelsLayoutTests.LABELS[:-1])

    def test_a_channel_without_a_target_says_so_and_has_no_share(self):
        report = self.weekly(self.book(**dict(self.EACH, Lazada="none", Shopify="0")))
        drawn = self.targets(report)
        self.assertEqual([(drawn[n].get("target"), drawn[n].get("missing")) for n in ("Lazada", "Shopify")],
                         [(None, "No target for Dec 2026"), (None, "Target is S$0")])
        self.assertEqual((report["board"]["total"].get("target"), report["board"]["total"]["missing"]),
                         (None, "No total target: not every channel has one for Dec 2026"))

    def test_a_week_with_a_target_in_only_one_of_its_months_names_the_other(self):
        # Row 216: the week showed "-" and nothing said why.
        for month, other in (("2026-12", "Jan 2027"), ("2027-01", "Dec 2026")):
            with self.subTest(typed=month):
                report = self.weekly(self.book(month, **self.EACH), date(2027, 1, 3))
                self.assertEqual(report["board"]["total"]["missing"], "No target typed for " + other)
                self.assertNotIn("targets", self.charts(report))   # none has one: no row of empty boxes
                line = "No week target where none is typed for %s: MG POS, JBM POS, Shopify, Shopee, Lazada, Other / wholesale." % other
                self.assertEqual([r["cells"][0] for r in report["sections"][1]["rows"]], [line])
                self.assertIn("- " + line, sw.report_lines(report))
        # One channel only: the others have their target and their bar.
        rows = typed("2026-12", **self.EACH) + typed("2027-01", **{k: v for k, v in self.EACH.items() if k != "Shopify"})
        report = self.weekly(self.sheet(rows), date(2027, 1, 3))
        self.assertEqual({n: r.get("missing") for n, r in self.targets(report).items()},
                         {**dict.fromkeys(AllChannelsLayoutTests.LABELS[:-1]), "Shopify": "No target for Jan 2027"})
        self.assertEqual(report["board"]["total"]["missing"], "No total target: not every channel has one for Jan 2027")
        self.assertEqual([r["cells"][0] for r in report["sections"][1]["rows"]],
                         [TargetColumnsTests.HOW + "(4 of 31 in Dec, 3 of 31 in Jan).",
                          "No week target where none is typed for Jan 2027: Shopify."])

    def test_together_in_one_month_and_each_in_the_next_is_no_missing_target(self):
        rest = dict(JBM_store="1", Shopee="1", Lazada="1", Wholesale_and_other="1")
        rows = typed("2026-12", MG_store_plus_Shopify="3100", **rest) + typed("2027-01", MG_store="3100", Shopify="3100", **rest)
        report = self.weekly(self.sheet(rows), date(2027, 1, 3))
        self.assertEqual(self.targets(report)["MG POS + Shopify"]["target"], {"amount": "S$1,000", "share": "200.0%"})
        self.assertNotIn("none is typed", json.dumps(report))

    def test_without_the_targets_setting_the_sales_are_one_chart_and_no_word_on_targets(self):
        report = self.sales(date(2026, 12, 20), mg_pos={date(2026, 12, 20): "10.00", date(2026, 12, 13): "20.00"},
                            shopify={date(2026, 12, 20): "30.00"})
        self.assertNotIn("target", json.dumps(report).lower())
        (first, *_) = report["board"]["charts"]
        self.assertEqual((first["kind"], first["heading"]), ("bars", "Where sales came from"))
        self.assertEqual(first["rows"][:3], [   # the largest first
            {"name": "Shopify", "figure": "S$30", "value": 30, "colour": "shopify", "change": "new"},
            {"name": "MG POS", "figure": "S$10", "value": 10, "colour": "mg", "change": "-50.0%"},
            {"name": "JBM POS", "figure": "S$0", "value": 0, "colour": "jbm", "change": "-"}])

    def test_a_sheet_that_could_not_be_read_is_said_and_never_looks_like_no_target(self):
        report = self.weekly(sw.Extras(targets=sw.TargetBook(problem="no_answer")))
        self.assertNotIn("targets", self.charts(report))
        self.assertNotIn("missing", report["board"]["total"])
        self.assertIn("The sales targets could not be read this time.", report["board"]["notes"])
        self.assertNotIn("No target", json.dumps(report))

    def test_returns_only_and_nothing_sold(self):
        day = date(2026, 12, 20)
        extras = self.book(**self.EACH)
        report = self.sales(day, extras, mg_pos={day: "700.00"}, jbm_pos={day: "-420.00"})
        drawn = self.targets(report)
        self.assertEqual((drawn["JBM POS"]["amount"], drawn["JBM POS"]["target"]["share"]), ("-S$420", "-600.0%"))
        self.assertEqual((drawn["Shopee"]["amount"], drawn["Shopee"]["target"]["share"], drawn["Shopee"]["change"]), ("S$0", "0.0%", "-"))
        # A share beside a channel below zero would add up to more than all: no shares then.
        self.assertEqual(self.charts(report)["split"]["rows"], [{"name": "MG POS", "colour": "mg", "value": 700}])
        # A week of nothing, or of returns only, has nothing to split.
        for nets in ({}, {"mg_pos": {day: "-5.00"}}):
            self.assertNotIn("split", self.charts(self.sales(day, extras, **nets)))

    def test_shares_are_those_of_the_table_in_whole_percent(self):
        day = date(2026, 12, 20)
        rows = self.charts(self.sales(day, self.book(**self.EACH), mg_pos={day: "995.00"}, jbm_pos={day: "3.00"}, shopify={day: "2.00"}))["split"]["rows"]
        self.assertEqual([(r["name"], r["share"]) for r in rows], [("MG POS", "100%"), ("JBM POS", "<1%"), ("Shopify", "<1%")])

    def test_wide_figures_stay_figures(self):
        # Row 215: a total of a million or more, and a target typed far too low.
        day = date(2026, 12, 20)
        report = self.sales(day, self.book(**dict(self.EACH, MG_store="31")), mg_pos={day: "1234567.00", date(2026, 12, 13): "1.00"},
                            other={day: "-1000000.00"})
        mg = self.targets(report)["MG POS"]
        self.assertEqual((mg["amount"], mg["target"]["share"], mg["change"]), ("S$1,234,567", ">999%", ">999%"))
        self.assertEqual(self.targets(report)["Other / wholesale"]["target"]["share"], "<-999%")
        self.assertEqual(row(section(report, "By channel"), "MG POS")["cells"][3], "17636671.4%")   # exact in the plain text

    def test_short_figures(self):
        for value, text in (("0", "0"), ("950.4", "950"), ("999.5", "1k"), ("3149", "3.1k"), ("9950", "10k"), ("65997", "66k"),
                            ("999499", "999k"), ("999500", "1.0m"), ("1249999", "1.2m"), ("-3149", "-3.1k"), ("-0.4", "0")):
            self.assertEqual(sw.money_short(Decimal(value)), text, value)

    def test_shopee_and_lazada_that_can_still_change_are_marked(self):
        day = date(2027, 1, 3)
        both, one = {"Shopee": "provisional", "Lazada": "provisional"}, {"Shopee": "final", "Lazada": "provisional"}
        extras = self.sheet(typed("2026-12", **self.EACH) + typed("2027-01", **self.EACH))
        for status, tags, words in (({"2027-01": both}, {"Shopee", "Lazada"}, "Shopee and Lazada can still change."),
                                    ({"2026-12": one}, {"Lazada"}, "Lazada can still change."), ({}, set(), None)):
            report = self.sales(day, extras, status, mg_pos={day: "10.00"})
            self.assertEqual({n for n, r in self.targets(report).items() if r.get("tag") == "not final"}, tags)
            self.assertEqual(report["board"]["notes"], ["Before GST, from AutoCount." + (" " + words if words else "")])

    def test_what_the_hub_does_not_show_stays_in_the_drawing(self):
        report = self.weekly(self.book(**self.EACH))
        self.assertEqual(report["board"]["notes"], ["Before GST, from AutoCount."])
        day = date(2026, 12, 20)
        lines = {c: [] for c in sw.CHANNELS}
        lines["mg_pos"] = [sw.Line(day, "POS", "P1", "", "mg_pos", "", "ZP001", "product", Decimal(1), Decimal("10"))]
        snap = sw.Snapshot(datetime(2026, 12, 21, 2, 40), day, date(2026, 8, 1), lines, [], {})
        ((_, notice, _),) = sw.build_notices(snap, (ADJ,), {sw.KIND_ALL: Decimal("500.00")})
        self.assertEqual(notice["report"]["board"]["notes"][1:],
                         ["Last week's figure was revised from S$500.00 to S$0.00 after later documents reached AutoCount."])

    def test_the_link_to_the_hub_comes_from_the_settings(self):
        page = "https://claude.ai/example/fake-page"
        report = self.weekly(sw.Extras(hub_page=page))
        self.assertEqual(report["board"]["link"], page)
        self.assertIn("- See the details in the Hub: " + page, sw.report_lines(report))
        self.assertNotIn("link", self.weekly(sw.NO_EXTRAS)["board"])


class SiteGiantTests(Base):
    """Shopee and Lazada from SiteGiant's per-order figures, as on the Hub (#292 row 197), through whole runs."""

    MARKET = {"Shopee": "FAKE-DEBTOR-SHOPEE", "Lazada": "FAKE-DEBTOR-LAZADA"}

    def orders(self):
        """AutoCount's marketplace orders: {(platform, number): [day of its first document, net sale, item code]}."""
        out = {}
        for r in self.rows:
            platform = next((p for p, debtor in self.MARKET.items() if debtor == r["debtor_code"]), None)
            if platform and not r["item_code"].startswith("ZF"):
                o = out.setdefault((platform, r["mp_order_id"]), [r["doc_date"], Decimal(0), r["item_code"]])
                o[1] += Decimal(r["subtotal"])
        return out

    def write_file(self, orders, read_on="2026-12-06", **over):
        """The weekly SiteGiant file with these orders {(platform, number): (day, cents with GST, item code)}."""
        listed = [(platform, number, day, [[code, 1, 0, 0, gst, 0, 0, 0, 0, 0, 0, 0, 0, None]])
                  for (platform, number), (day, gst, code) in orders.items()]
        maker = MadeUp.__new__(MadeUp)
        maker.lost = (None, "", "", 0)
        data = maker.file(listed)
        data["sitegiant"]["reports_read_on"] = read_on
        self.net = dict(data, **over)
        (self.f.finance / mos.FILE).write_text(json.dumps(self.net), encoding="utf-8")

    def held(self, until="2026-12-03"):
        """A file with every order from November to `until`, each about 10.00 more than in AutoCount and in whole dollars
        without GST, so that no cent is left over from rounding."""
        self.site = {k: (day, (int(net) + 10) * 109, code) for k, (day, net, code) in self.orders().items()
                     if "2026-11-01" <= day <= until}
        self.write_file(self.site)

    def expect(self, platform, first, last):
        """By hand: SiteGiant's order where the file has it, else AutoCount's, on the order's own day."""
        total = Decimal(0)
        for (p, number), (day, net, _) in self.orders().items():
            if p == platform and first.isoformat() <= day <= last.isoformat():
                total += Decimal(self.site[p, number][1]) / 109 if (p, number) in self.site else net
        return total

    def run_job(self, now=NOW, sheet=None, **kw):
        kw.setdefault("sitegiant", True)
        kw.setdefault("monthly_from_day", None)
        poster = FakePoster()
        job = sw.SalesWeeklyRun(self.f.settings(**kw), now, poster=poster, cred_reader=fake_cred, targets_fetcher=sheet or Sheet())
        self.code, self.summary = job.run()
        return [c["event"]["notices"][0]["report"] if c["event"]["notices"] else c["event"] for c in poster.calls]

    def test_both_emails_take_each_order_once_on_its_own_day(self):
        self.held()
        weekly, monthly = self.run_job()
        self.assertEqual(self.summary["sent"], ["SALES_WEEKLY_ALL"])
        by_channel, nov = section(weekly, "By channel"), section(monthly, "By channel")
        for p in self.MARKET:
            first, end = date(2026, 11, 1), date(2026, 11, 30)
            self.assertEqual(row(by_channel, p)["cells"][1:3], [m(self.expect(p, WEEK_START, WEEK_END)),
                                                               m(self.expect(p, WEEK_START - timedelta(days=7), PRIOR_END))])
            self.assertEqual(row(nov, p)["cells"][1:3], [m(self.expect(p, first, end)), m(self.expect(p, date(2026, 10, 1), date(2026, 10, 31)))])
        # The others are AutoCount's, and every table's total holds the same sales.
        shop = self.expected(debtor="FAKE-DEBTOR-SHOPIFY")
        self.assertEqual(row(by_channel, "Shopify")["cells"][1], m(shop))
        total = row(by_channel, "Total")["cells"][1]
        self.assertEqual(section(weekly, "Last 8 weeks")["rows"][0]["cells"][3], total)
        self.assertEqual(sum(Decimal(r["cells"][2].replace(",", "")) for r in section(weekly, "Share of sales")["rows"]),
                         Decimal(total.replace(",", "")))
        self.assertIn("S$" + total, weekly["headline"])
        self.assertEqual(row(section(weekly, "Month by month"), "Nov 2026")["cells"][3], row(nov, "Total")["cells"][1])
        brands = section(monthly, "By brand")["rows"][-1]["cells"]
        self.assertEqual(brands[1:3], [whole(c) for c in row(nov, "Total")["cells"][1:3]])

    def test_the_emails_say_where_the_figures_come_from(self):
        self.held()
        weekly, monthly = self.run_job()
        self.assertEqual(weekly["period"], "Week to Sun 6 Dec 2026 - S$ ex-GST - AutoCount, Shopee and Lazada from SiteGiant - "
                                           "compared with the week to 29 Nov")
        self.assertEqual(monthly["period"], "Nov 2026 - S$ ex-GST - AutoCount, Shopee and Lazada from SiteGiant - compared with Oct 2026")
        for report in (weekly, monthly):
            self.assertIn("Before GST. Shopee and Lazada from SiteGiant, the rest from AutoCount.", report["board"]["notes"][0])
            self.assertEqual(report["notes"], ["Ex-GST, all channels; Shopee and Lazada from SiteGiant, read on 6 Dec, the rest from "
                                               "AutoCount, as read at 02:40 on Mon 7 Dec. Definitions: sales_weekly.md"])
        late = sum(1 for (p, n), (day, _, _) in self.orders().items() if "2026-12-03" < day <= "2026-12-06")
        self.assertGreater(late, 1)
        bullets = [r["cells"][0] for r in section(weekly, sw.ALSO)["rows"]]
        self.assertEqual(bullets[1:], [
            "Not final yet and may change: Lazada Nov 2026, Shopee Nov 2026, Lazada Dec 2026, Shopee Dec 2026.",
            "Not in SiteGiant's file of 6 Dec yet, so from AutoCount: %d orders of Dec 2026, all of Oct 2026." % late])
        self.assertEqual([r["cells"][0] for r in section(monthly, "Also this month")["rows"]][-1],
                         "Not in SiteGiant's file of 6 Dec yet, so from AutoCount: all of Oct 2026.")

    def test_a_month_from_the_platforms_own_files_is_named_after_them(self):
        """#520 row 235: SiteGiant does not have the month, and it is not AutoCount's either."""
        self.held()
        self.site.update({k: (day, (int(net) + 10) * 109, code) for k, (day, net, code) in self.orders().items() if day[:7] == "2026-10"})
        self.write_file(self.site)
        for entry in self.net["months"]:
            if entry["month"] == "2026-10":
                entry["source"] = {"Shopee": "Shopee's income file", "Lazada": "Lazada's income report"}[entry["platform"]]
        (self.f.finance / mos.FILE).write_text(json.dumps(self.net), encoding="utf-8")
        weekly, monthly = self.run_job()
        for report, heading in ((weekly, sw.ALSO), (monthly, "Also this month")):
            said = [r["cells"][0] for r in section(report, heading)["rows"]]
            self.assertIn("Oct 2026 is from Shopee's income file and Lazada's income report, because SiteGiant does not have that month.", said)
            self.assertFalse([s for s in said if "all of Oct 2026" in s], said)
        first, end = date(2026, 10, 1), date(2026, 10, 31)
        for p in self.MARKET:
            self.assertEqual(row(section(monthly, "By channel"), p)["cells"][2], m(self.expect(p, first, end)))

    def test_a_month_is_final_once_sitegiant_says_so(self):
        self.held()
        month = next(x for x in self.net["months"] if (x["month"], x["platform"]) == ("2026-11", "Lazada"))
        month["open"], month["figure"][1], month["days"][0][2] = 0, "Confirmed", "Confirmed"
        for order in month["orders"]:
            order[3], order[5] = "Confirmed", ""
        (self.f.finance / mos.FILE).write_text(json.dumps(self.net), encoding="utf-8")
        weekly, monthly = self.run_job()   # in AutoCount's own word Lazada's November can still change
        self.assertIn("Not final yet and may change: Shopee Nov 2026, Lazada Dec 2026, Shopee Dec 2026.",
                      [r["cells"][0] for r in section(weekly, sw.ALSO)["rows"]])
        self.assertIn("Not final yet and may change: Shopee Nov 2026.", [r["cells"][0] for r in section(monthly, "Also this month")["rows"]])

    def test_no_line_when_the_file_holds_every_order(self):
        self.site = {k: (day, round(net * 109), code) for k, (day, net, code) in self.orders().items()}
        self.write_file(self.site)
        weekly, _ = self.run_job()
        self.assertNotIn("from AutoCount", json.dumps(section(weekly, sw.ALSO)))

    def test_an_old_file_is_used_and_named(self):
        self.held(until="2026-11-20")
        for read_on, late in (("2026-11-29", False), ("2026-11-28", True)):
            self.write_file(self.site, read_on=read_on)
            weekly, _ = self.run_job()
            shutil.rmtree(self.f.record)
            line = section(weekly, sw.ALSO)["rows"][-1]["cells"][0]
            text = ("SiteGiant's file of 28 Nov is late. Not in it, so from AutoCount: " if late else
                    "Not in SiteGiant's file of 29 Nov yet, so from AutoCount: ")
            self.assertTrue(line.startswith(text + "all of Dec 2026, "), line)
            self.assertEqual(row(section(weekly, "By channel"), "Shopee")["cells"][1], m(self.expect("Shopee", WEEK_START, WEEK_END)))

    def test_without_a_usable_file_the_emails_go_on_autocounts_figures_and_say_so(self):
        plain = self.run_job(sitegiant=None)
        shutil.rmtree(self.f.record)
        self.held()
        spoilt = copy.deepcopy(self.net)
        spoilt["sitegiant"]["months"][0]["totals"]["net_sale"] += 1
        before = {k: v for k, v in self.net.items() if k != "sitegiant"}
        for text, problem in ((None, "missing"), ("{", "refused"), ("[" * 100000, "refused"), ("[]", "refused"),
                              (json.dumps(spoilt), "refused"), (json.dumps(before), "absent")):
            with self.subTest(problem=problem, text=(text or "")[:30]):
                path = self.f.finance / mos.FILE
                path.unlink(missing_ok=True)
                if text is not None:
                    path.write_text(text, encoding="utf-8")
                reports = self.run_job()
                shutil.rmtree(self.f.record)
                self.assertEqual(self.summary["sources"], {"shopee_lazada": problem})
                for got, was in zip(reports, plain):
                    also = got["sections"][-1]["rows"].pop()["cells"][0]
                    self.assertEqual(also, "SiteGiant's figures could not be read this time, so Shopee and Lazada are from AutoCount.")
                    self.assertEqual(got["board"]["notes"].pop(), also)
                    self.assertEqual(got, was)

    def test_orders_in_the_feed_that_miss_the_sales_lines_are_not_used(self):
        plain = self.run_job(sitegiant=None)
        self.held()
        feed = self.f.load(sw.FEED_FILE)

        def less(orders):
            orders[0]["documents"][0]["products"][0][3] -= 1

        def odd(orders):
            orders[0]["documents"][0]["date"] = None
        for break_it in (less, odd, list.clear):
            with self.subTest(break_it.__name__):
                spoilt = copy.deepcopy(feed)
                break_it(spoilt["months"][1]["orders"])
                self.f.save(sw.FEED_FILE, spoilt)
                shutil.rmtree(self.f.record)
                reports = self.run_job()
                self.assertEqual(self.summary["sources"], {"shopee_lazada": "refused"})
                self.assertEqual([r["sections"][0] for r in reports], [r["sections"][0] for r in plain])

    def test_the_setting_off_never_opens_the_file(self):
        self.held()
        before = self.run_job(sitegiant=False)
        self.assertNotIn("sources", self.summary)
        shutil.rmtree(self.f.record)
        (self.f.finance / mos.FILE).unlink()
        self.assertEqual(self.run_job(sitegiant=None), before)

    def test_a_revised_week_does_not_blame_autocount_alone(self):
        self.held()
        self.f.record.mkdir(parents=True)
        state = {"schema": sw.STATE_SCHEMA, "weeks": {"2026-11-29": {"held_posted": [], "sent": {sw.KIND_ALL: {"at": "x", "net": "1.00"}}}}}
        (self.f.record / sw.STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
        weekly, _ = self.run_job()
        self.assertRegex(section(weekly, sw.ALSO)["rows"][0]["cells"][0],
                         r"^Last week's figure was revised from S\$1\.00 to S\$[\d,.]+ after newer AutoCount or SiteGiant figures\.$")

    def test_brands_follow_the_items_sold_on_shopee_and_lazada(self):
        def name_brands(data):
            code, brand = (data["item_fields"].index(f) for f in ("code", "brand"))
            for item in data["items"]:
                item[brand] = "BRAND " + item[code][-3:]
        self.f.edit_item_days(name_brands)
        plain = {r["cells"][0]: r["cells"][1] for r in section(self.run_job(sitegiant=None)[1], "By brand")["rows"]}
        shutil.rmtree(self.f.record)
        ((key, (_, net, code)),) = list({k: v for k, v in self.orders().items() if v[0][:7] == "2026-11" and v[1] > 0}.items())[:1]
        orders = {k: (day, round(n * 109), c) for k, (day, n, c) in self.orders().items() if day[:7] == "2026-11"}
        orders[key] = (orders[key][0], 500 * 109, " not in autocount yet ")
        self.site = orders
        self.write_file(orders)
        brands = {r["cells"][0]: r["cells"][1] for r in section(self.run_job()[1], "By brand")["rows"]}
        self.assertEqual(brands["Brand missing in AutoCount"], "500")
        name = "BRAND " + code[-3:]
        amount = {k: Decimal(v.replace(",", "")) for k, v in plain.items()}
        now = {k: Decimal(v.replace(",", "")) for k, v in brands.items()}
        # The other brands keep their sales, but for the vouchers SiteGiant takes off the item itself.
        self.assertLess(abs(now[name] - (amount[name] - net)), 60)
        self.assertLessEqual(abs(now["Total"] - amount["Total"] - 500 + net), 1)

    def test_the_target_share_uses_the_same_sales(self):
        self.held()
        sheet = Sheet(typed("2026-12", Shopee="1000.00") + typed("2026-11", Shopee="2000.00"))
        weekly, monthly = self.run_job(targets=TARGETS, sheet=sheet)
        self.assertEqual(len(sheet.calls), 1)   # one read for both emails
        # The week is 30 Nov to 6 Dec: 1 of November's 30 days and 6 of December's 31.
        for report, first, last, target in ((weekly, WEEK_START, WEEK_END, Decimal(2000) / 30 + Decimal(6000) / 31),
                                            (monthly, date(2026, 11, 1), date(2026, 11, 30), Decimal(2000))):
            net = self.expect("Shopee", first, last)
            self.assertEqual(row(section(report, "By channel"), "Shopee")["cells"][1:4],
                             [whole(m(net)), whole(m(target)), "%.1f%%" % (net * 100 / target)])
        self.assertEqual(self.summary["sources"], {"shopee_lazada": "sitegiant", "targets": "read"})
        record = json.loads((self.f.record / "sales_weekly_2026-12-06.json").read_text(encoding="utf-8"))
        self.assertEqual(record["sources"], self.summary["sources"])


class AwkwardOrders(Fake):
    """The made-up shop and orders with a document that lacks the marketplace number, comes early, comes late or has nothing
    but a voucher. A credit note's number (CN-) sorts before its invoice's (IV-), so on one day it is the first document."""

    ORDERS = (  # AutoCount's order number, marketplace number, day, amount; a fee has no goods
        ("900001", "IN-FILE", date(2026, 11, 10), 100), ("900001", "", date(2026, 11, 14), -40),
        ("900002", "NOT-IN-FILE", date(2026, 11, 10), 80), ("900002", "", date(2026, 11, 16), -30),
        ("900003", "FEE-FIRST", date(2026, 11, 11), "fee"), ("900003", "FEE-FIRST", date(2026, 11, 13), 50),
        ("900004", "", date(2026, 11, 17), 70), ("900004", "IN-FILE-TOO", date(2026, 11, 18), -20),
        ("900005", "NEXT-MONTH", date(2026, 11, 25), 90), ("900005", "", date(2026, 12, 3), -10),
        ("900006", "BACK-TODAY", date(2026, 12, 5), 60), ("900006", "BACK-TODAY", date(2026, 12, 7), -60),
        ("900007", "SOLD-TODAY", date(2026, 12, 7), 45),
        ("900009", "SAME-DAY", date(2026, 11, 12), 100), ("900009", "", date(2026, 11, 12), -40),
        ("900010", "SAME-DAY-TOO", date(2026, 11, 12), 80), ("900010", "", date(2026, 11, 12), -30))
    MKT, MG = "FAKE-LOC-MKT", "FAKE-LOC-MG"   # two stock locations; the nightly sales file lists the first one's lines first
    TENT, MAT = ("ZP101", "VV_Fake Tent", "FAKE-STOCK"), ("ZP102", "WW_Fake Mat", "FAKE-STOCK")
    VOUCHER = ("ZV001", "Voucher From Seller", "FAKE-VOUCHER-GROUP")
    SPLIT = (  # AutoCount's order number, marketplace number, day, [(item, amount, stock location)]
        ("900011", "TWO-PLACES", date(2026, 11, 13), [(TENT, 70, MG), (MAT, 50, MKT)]),
        ("900011", "", date(2026, 11, 13), [(MAT, -50, MKT)]),
        ("900012", "TWO-PLACES-TOO", date(2026, 11, 13), [(TENT, 30, MG), (MAT, 20, MKT)]),
        ("900012", "", date(2026, 11, 13), [(MAT, -20, MKT)]),
        ("900013", "VOUCHER-LATER", date(2026, 11, 10), [(TENT, 600, MKT), (MAT, 400, MG)]),
        ("900013", "VOUCHER-LATER", date(2026, 11, 14), [(VOUCHER, -50, MKT)]),
        ("900014", "VOUCHER-NEXT-MONTH", date(2026, 11, 28), [(TENT, 90, MKT)]),
        ("900014", "VOUCHER-NEXT-MONTH", date(2026, 12, 2), [(VOUCHER, -9, MKT)]),
        ("900015", "VOUCHER-TODAY", date(2026, 12, 5), [(TENT, 65, MKT)]),
        ("900015", "VOUCHER-TODAY", date(2026, 12, 7), [(VOUCHER, -4, MKT)]))

    def build(self):
        super().build()
        for order, number, day, amount in self.ORDERS:
            kind = "CN" if amount != "fee" and amount < 0 else "IV"
            at = {"location": "FAKE-LOC-MKT", "order_id": order, "mp_order_id": number}
            if amount == "fee":
                self.add(kind, self.doc(kind), day, "FAKE-DEBTOR-SHOPEE", "ZF001", "Commission Fee", "FAKE-FEE-GROUP", 1, "-3.00", **at)
            else:
                self.add(kind, self.doc(kind), day, "FAKE-DEBTOR-SHOPEE", "ZP001", "ZZ_000001_Fake Item 1", "FAKE-STOCK",
                         -1 if kind == "CN" else 1, "%d.00" % amount, cost="5.00", **at)
        for order, number, day, lines in self.SPLIT:
            goods = [amount for (_, _, group), amount, _ in lines if group == "FAKE-STOCK"]
            kind = "CN" if goods and sum(goods) < 0 else "IV"
            doc = self.doc(kind)
            for (item, desc, group), amount, place in lines:
                self.add(kind, doc, day, "FAKE-DEBTOR-SHOPEE", item, desc, group, -1 if kind == "CN" else 1, "%d.00" % amount,
                         location=place, order_id=order, mp_order_id=number)
        # A Lazada order with nothing but a fee: AutoCount knows an order of November that SiteGiant's file lacks.
        self.add("IV", self.doc("IV"), date(2026, 11, 20), "FAKE-DEBTOR-LAZADA", "ZF001", "Commission Fee", "FAKE-FEE-GROUP", 1,
                 "-1.00", location="FAKE-LOC-MKT", order_id="900008", mp_order_id="FEE-ONLY")
        return self.rows


class SameOrdersAsTheHubTests(Base):
    """The email counts AutoCount's documents as the Hub does: by order, by day and by item. The nightly builder makes the
    files; the Hub's own code reads the same ones (#292 rows 197, 211 and 212)."""

    MADE_UP = AwkwardOrders

    def setUp(self):
        super().setUp()
        maker = SiteGiantTests()
        maker.f, maker.rows = self.f, self.rows
        site = {k: (day, round(net * 109), code) for k, (day, net, code) in maker.orders().items()
                if day[:7] == "2026-11" and k[1][:6] == "FAKEMP"}
        site["Shopee", "IN-FILE"] = ("2026-11-10", 100 * 109, "ZP001")
        site["Shopee", "IN-FILE-TOO"] = ("2026-11-17", 70 * 109, "ZP001")
        site["Shopee", "SAME-DAY"] = ("2026-11-12", 100 * 109, "ZP001")
        site["Shopee", "TWO-PLACES"] = ("2026-11-13", 120 * 109, "ZP101")
        maker.write_file(site)
        self.net = maker.net
        for month in self.net["months"]:   # so that only an order from AutoCount can keep November open
            month["open"], month["figure"][1], month["days"][0][2] = 0, "Confirmed", "Confirmed"
            for order in month["orders"]:
                order[3], order[5] = "Confirmed", ""
        (self.f.finance / mos.FILE).write_text(json.dumps(self.net), encoding="utf-8")
        self.snap = self.snapshot()
        self.market, problem = sw.read_market(self.f.settings(sitegiant=True), self.snap)
        self.assertIsNone(problem)

    def test_each_awkward_order_counts_once_on_the_day_of_its_first_document(self):
        ours = {number for _, number, *_ in AwkwardOrders.ORDERS + AwkwardOrders.SPLIT}
        got = {(o.number, o.source, o.day.isoformat(), sum(cents for _, cents in o.items) // 100)
               for o in self.market.orders if o.number in ours or o.number.startswith("9000")}
        self.assertEqual(got, {
            ("IN-FILE", mos.SITEGIANT, "2026-11-10", 100),        # its credit note without the number is not taken off again
            ("NOT-IN-FILE", mos.AUTOCOUNT, "2026-11-10", 50),     # and here it comes off on the day of the order
            ("FEE-FIRST", mos.AUTOCOUNT, "2026-11-11", 50),
            ("IN-FILE-TOO", mos.SITEGIANT, "2026-11-17", 70),
            ("NEXT-MONTH", mos.AUTOCOUNT, "2026-11-25", 90),
            ("900005", mos.AUTOCOUNT, "2026-12-03", -10),         # without the number a later month's note counts on its own
            ("BACK-TODAY", mos.AUTOCOUNT, "2026-12-05", 60),      # 7 Dec is not over: its documents wait
            ("SAME-DAY", mos.SITEGIANT, "2026-11-12", 100),       # the credit note is the first document and has no number
            ("SAME-DAY-TOO", mos.AUTOCOUNT, "2026-11-12", 50),
            ("TWO-PLACES", mos.SITEGIANT, "2026-11-13", 120),
            ("TWO-PLACES-TOO", mos.AUTOCOUNT, "2026-11-13", 30),
            ("VOUCHER-LATER", mos.AUTOCOUNT, "2026-11-10", 950),
            ("VOUCHER-NEXT-MONTH", mos.AUTOCOUNT, "2026-11-28", 81),
            ("VOUCHER-TODAY", mos.AUTOCOUNT, "2026-12-05", 65)})

    def test_a_later_voucher_comes_off_the_orders_items(self):
        items = {o.number: sorted((code, cents) for code, cents in o.items if code) for o in self.market.orders if o.source == mos.AUTOCOUNT}
        self.assertEqual(items["VOUCHER-LATER"], [("ZP101", 57000), ("ZP102", 38000)])
        self.assertEqual(items["VOUCHER-NEXT-MONTH"], [("ZP101", 8100)])
        self.assertNotIn(None, self.market.by_item(*sw.month_bounds("2026-11")))

    def test_the_monthly_email_takes_a_later_voucher_off_the_brand(self):
        poster = FakePoster()
        settings = self.f.settings(sitegiant=True, monthly_from_day=None)
        sw.SalesWeeklyRun(settings, NOW, poster=poster, cred_reader=fake_cred, targets_fetcher=Sheet()).run()
        table = section(poster.calls[1]["event"]["notices"][0]["report"], "By brand")
        # Tents: 120 SiteGiant's, 30, 600 and 90 with 30 and 9 of vouchers off. Mats: 20 - 20, and 400 with 20 off.
        self.assertEqual([row(table, b)["cells"][1] for b in ("VV", "WW")], ["801", "380"])
        self.assertNotIn("Not on an item (discounts)", [r["cells"][0] for r in table["rows"]])

    def test_every_day_and_every_months_word_is_the_hubs(self):
        feed = json.loads((self.f.finance / "sales_margin_feed.json").read_text(encoding="utf-8"))
        days = json.loads(gzip.decompress((self.f.finance / "sales_item_days.json.gz").read_bytes()))
        (theirs,) = hub({"days": days, "feed": feed, "net": self.net, "states": True, "cut": True})
        self.assertEqual((theirs["on"], theirs["loose"]), (True, {"Shopee|2026-11": 0, "Lazada|2026-11": 0, "Shopee|2026-12": 400}))
        by_day, by_item = defaultdict(int), defaultdict(int)
        for key, cents in theirs["nets"].items():
            platform, day, code = key.split("|")
            by_day[platform, day] += cents
            by_item[day[:7], code] += cents
        # The voucher of 7 Dec is off the item already and its document waits, so the Hub has 4.00 on no item until then.
        by_day["Shopee", "2026-12-05"] += 400
        by_item["2026-12", None] = 400
        for month in ("2026-10", "2026-11", "2026-12"):
            self.assertEqual(self.market.by_item(*sw.month_bounds(month)), {code: v for (ym, code), v in by_item.items() if ym == month})
        for platform in mos.PLATFORMS:
            for n in range((WEEK_END - DATA_FROM).days + 1):
                day = DATA_FROM + timedelta(days=n)
                self.assertEqual(self.market.net(platform, day, day), by_day[platform, day.isoformat()], (platform, day))
        self.assertEqual({month: self.market.states(month, word) for month, word in self.snap.month_status.items()}, theirs["state"])


class TargetRunTests(Base):
    """The targets in a scheduled run: read once, only for an email that goes out, and never in its way."""

    def job(self, sheet, now=NOW, **kw):
        self.poster = FakePoster()
        return sw.SalesWeeklyRun(self.f.settings(targets=TARGETS, **kw), now, poster=self.poster, cred_reader=fake_cred, targets_fetcher=sheet)

    def test_a_sheet_that_cannot_be_read_never_holds_an_email(self):
        for replies, word in (([OSError("refused")] * 2, "no_answer"), ([(404, b"")] * 2, "status_404"), ([ValueError("odd")] * 2, "unexpected")):
            with self.subTest(word=word):
                sheet = Sheet(replies=replies)
                code, summary = self.job(sheet).run()
                self.assertEqual((code, summary["sent"], summary["sources"]), (0, ["SALES_WEEKLY_ALL"], {"targets": word}))
                (call,) = self.poster.calls
                self.assertIn("The sales targets could not be read", json.dumps(call["event"]))
                shutil.rmtree(self.f.record)

    def test_rows_that_are_no_target_are_named_in_the_record_only(self):
        sheet = Sheet(typed("2026-12", Shopee="5") + [["2026", "13", "Shopee", "5", "none", "", "", ""]])
        self.job(sheet).run()
        record = json.loads((self.f.record / "sales_weekly_2026-12-06.json").read_text(encoding="utf-8"))
        self.assertEqual(record["sources"], {"targets": "read", "targets_bad_rows": [3]})
        self.assertNotIn("bad_rows", json.dumps(self.poster.calls[0]["event"]))

    def test_the_sheet_is_not_read_when_no_email_is_due(self):
        sheet = Sheet()
        self.job(sheet).run()
        self.job(sheet, now=datetime(2026, 12, 7, 10, 0)).run()
        self.assertEqual(len(sheet.calls), 1)
        shutil.rmtree(self.f.record)
        (self.f.finance / sw.STATUS_FILE).unlink()
        self.assertEqual(self.job(sheet).run()[1]["outcome"], "held")
        self.assertEqual(len(sheet.calls), 1)

    def test_a_dry_run_reads_the_targets_too_and_says_so(self):
        summary, event = self.job(Sheet(typed("2026-12", Shopee="1550") + typed("2026-11", Shopee="300"))).check()
        self.assertEqual((summary["sources"], self.poster.calls), ({"targets": "read"}, []))
        self.assertEqual(row(section(event["notices"][0]["report"], "By channel"), "Shopee")["cells"][2], "310")

    def test_the_hub_page_of_the_settings_is_in_every_all_channels_email(self):
        page = "https://claude.ai/example/fake-page"
        for setting, link in (({"hub_page": page}, page), ({}, None)):
            with self.subTest(setting=setting):
                poster = FakePoster()
                job = sw.SalesWeeklyRun(self.f.settings(monthly_from_day=3, **setting), NOW, poster=poster, cred_reader=fake_cred)
                self.assertEqual(job.run()[0], sw.EXIT_OK)
                self.assertEqual([c["event"]["notices"][0]["report"]["board"].get("link") for c in poster.calls], [link, link])
                shutil.rmtree(self.f.record)


class RunTests(Base):
    """T6, T7, T8, C5: sending, retries, holds, restated weeks, a run by hand. With the channel emails on,
    so a run has several notices to order, retry and mark."""

    def job(self, now=NOW, poster=None, **kw):
        return sw.SalesWeeklyRun(self.f.settings(channel_emails=True, **kw), now, poster=poster or FakePoster(),
                                 cred_reader=fake_cred)

    def test_sends_five_notices_in_order_then_already_sent(self):
        poster = FakePoster()
        code, summary = self.job(poster=poster).run()
        self.assertEqual(code, 0)
        self.assertEqual(summary["sent"], list(sw.KINDS))
        kinds = [c["event"]["notices"][0]["kind"] for c in poster.calls]
        self.assertEqual(kinds, [sw.KIND_SHOPIFY, sw.KIND_MG, sw.KIND_JBM, sw.KIND_MARKETPLACE, sw.KIND_ALL])
        for c in poster.calls:
            e = c["event"]
            self.assertEqual(c["url"], "http://127.0.0.1:5678/webhook/sales-weekly-test-0001")
            self.assertEqual((e["schema"], e["event"], e["outcome"], e["week_end"], e["hold_code"], e["held_channel"]),
                             (sw.EVENT_SCHEMA, "sales_weekly", "send", "2026-12-06", None, None))
            self.assertEqual(len(e["notices"]), 1)
        poster2 = FakePoster()
        code, summary = self.job(now=datetime(2026, 12, 7, 10, 0), poster=poster2).run()
        self.assertEqual((code, summary["outcome"]), (0, "already_sent"))
        self.assertEqual(poster2.calls, [])

    def test_one_failed_post_is_retried_alone(self):
        poster = FakePoster([200, 500, 200, OSError("refused"), 200])
        code, summary = self.job(poster=poster).run()
        self.assertEqual(code, sw.EXIT_POST_FAILED)
        self.assertEqual(summary["failed"], [sw.KIND_MG, sw.KIND_MARKETPLACE])
        poster2 = FakePoster()
        code, summary = self.job(now=datetime(2026, 12, 7, 10, 0), poster=poster2).run()
        self.assertEqual(code, 0)
        self.assertEqual([c["event"]["notices"][0]["kind"] for c in poster2.calls], [sw.KIND_MG, sw.KIND_MARKETPLACE])

    def test_missing_secret_posts_nothing_and_marks_nothing(self):
        def no_secret(target):
            raise sw.CredentialUnavailable()
        poster = FakePoster()
        job = sw.SalesWeeklyRun(self.f.settings(channel_emails=True), NOW, poster=poster, cred_reader=no_secret)
        code, summary = job.run()
        self.assertEqual(code, sw.EXIT_POST_FAILED)
        self.assertEqual(poster.calls, [])
        self.assertEqual(summary["failed"], list(sw.KINDS))

    def test_send_disabled_records_but_marks_nothing(self):
        poster = FakePoster()
        code, summary = self.job(poster=poster, enabled=False).run()
        self.assertEqual((code, summary["sent"]), (0, []))
        self.assertEqual(poster.calls, [])
        record = json.loads((self.f.record / "sales_weekly_2026-12-06.json").read_text(encoding="utf-8"))
        self.assertEqual({p["result"] for p in record["posts"]}, {"send_disabled"})

    def test_held_is_posted_once_and_only_from_the_final_attempt(self):
        self.f.set_as_of("2026-12-06T23:00:00")  # stale
        early = FakePoster()
        code, summary = self.job(now=datetime(2026, 12, 7, 11, 0), poster=early).run()
        self.assertEqual((code, summary["outcome"], summary["hold_code"]), (0, "held", sw.HOLD_STALE))
        self.assertEqual(early.calls, [])
        final = FakePoster()
        code, summary = self.job(now=datetime(2026, 12, 7, 12, 0), poster=final).run()
        self.assertEqual(code, 0)
        self.assertEqual(len(final.calls), 1)
        e = final.calls[0]["event"]
        self.assertEqual((e["outcome"], e["hold_code"], e["held_channel"], e["notices"]), ("held", "stale_data", "files", []))
        again = FakePoster()
        self.job(now=datetime(2026, 12, 7, 15, 0), poster=again).run()
        self.assertEqual(again.calls, [])

    def test_a_failed_held_post_is_tried_again(self):
        self.f.set_as_of("2026-12-06T23:00:00")
        code, _ = self.job(now=datetime(2026, 12, 7, 12, 0), poster=FakePoster([503])).run()
        self.assertEqual(code, sw.EXIT_POST_FAILED)
        again = FakePoster()
        self.job(now=datetime(2026, 12, 7, 13, 0), poster=again).run()
        self.assertEqual(len(again.calls), 1)

    def test_tuesday_run_by_hand_after_a_held_monday(self):
        self.f.set_as_of("2026-12-06T23:00:00")
        self.job(now=datetime(2026, 12, 7, 12, 0)).run()
        self.f.set_as_of("2026-12-08T02:40:00")  # Tuesday's fresh read, same week
        poster = FakePoster()
        code, summary = self.job(now=datetime(2026, 12, 8, 10, 0), poster=poster).run()
        self.assertEqual((code, summary["outcome"], summary["week_end"]), (0, "send", "2026-12-06"))
        self.assertEqual(len(poster.calls), 5)

    def test_unreadable_state_is_never_overwritten(self):
        self.f.record.mkdir(parents=True)
        (self.f.record / sw.STATE_FILE).write_text("{broken", encoding="utf-8")
        poster = FakePoster()
        code, summary = self.job(now=datetime(2026, 12, 7, 12, 0), poster=poster).run()
        self.assertEqual((summary["hold_code"], summary["held_channel"]), (sw.HOLD_UNREADABLE, "state"))
        self.assertEqual([c["event"]["outcome"] for c in poster.calls], ["held"])
        self.assertEqual((self.f.record / sw.STATE_FILE).read_text(encoding="utf-8"), "{broken")

    def _state_with_last_week(self, mg_net):
        prior = sw.figures(self.snapshot().lines["mg_pos"], date(2026, 11, 23), PRIOR_END)["net"]
        state = {"schema": sw.STATE_SCHEMA, "weeks": {"2026-11-29": {
            "sent": {sw.KIND_MG: {"at": "2026-11-30T09:00:00", "net": str(prior + Decimal(mg_net))}},
            "held_posted": []}}}
        self.f.record.mkdir(parents=True, exist_ok=True)
        (self.f.record / sw.STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
        return prior

    def test_restated_prior_week(self):
        prior = self._state_with_last_week("-12.50")
        poster = FakePoster()
        self.job(poster=poster).run()
        mg = next(c["event"]["notices"][0] for c in poster.calls if c["event"]["notices"][0]["kind"] == sw.KIND_MG)
        bullets = [r["cells"][0] for r in section(mg["report"], sw.ALSO)["rows"]]
        expected = "Last week's figure was revised from S$%s to S$%s" % (m(prior - Decimal("12.50")), m(prior))
        self.assertTrue(any(b.startswith(expected) for b in bullets), bullets)

    def test_all_channels_keeps_the_read_time_when_restated(self):
        # G2 round 1 L6: the revised-figure note used to replace the read-time note.
        state = {"schema": sw.STATE_SCHEMA, "weeks": {"2026-11-29": {
            "sent": {sw.KIND_ALL: {"at": "2026-11-30T09:00:00", "net": "1.00"}}, "held_posted": []}}}
        self.f.record.mkdir(parents=True, exist_ok=True)
        (self.f.record / sw.STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
        poster = FakePoster()
        self.job(poster=poster).run()
        everything = next(c["event"]["notices"][0] for c in poster.calls
                          if c["event"]["notices"][0]["kind"] == sw.KIND_ALL)
        (note,) = everything["report"]["notes"]
        self.assertIn("as read at 02:40 on Mon 7 Dec", note)
        bullet = section(everything["report"], sw.ALSO)["rows"][0]["cells"][0]
        self.assertTrue(bullet.startswith("Last week's figure was revised from S$1.00 to S$"), bullet)
        self.assertEqual(sw.notice_report_problem(everything["report"]), "")

    def test_no_restated_bullet_under_one_dollar(self):
        self._state_with_last_week("0.99")
        poster = FakePoster()
        self.job(poster=poster).run()
        mg = next(c["event"]["notices"][0] for c in poster.calls if c["event"]["notices"][0]["kind"] == sw.KIND_MG)
        self.assertNotIn(sw.ALSO, [s["heading"] for s in mg["report"]["sections"]])
        self.assertNotIn("revised", json.dumps(mg["report"]))

    def test_state_records_the_shown_net(self):
        self.job().run()
        state = json.loads((self.f.record / sw.STATE_FILE).read_text(encoding="utf-8"))
        sent = state["weeks"]["2026-12-06"]["sent"]
        self.assertEqual(set(sent), set(sw.KINDS))
        self.assertEqual(Decimal(sent[sw.KIND_MG]["net"]), self.expected(outlet="FAKE-OUTLET-MG"))


class LockedReplace:
    """os.replace stand-in: the first `locked` calls fail as Windows does when another process (a sync
    client, a virus scanner, the search indexer) holds the target for a moment; later calls really replace."""

    def __init__(self, locked, error=None):
        self.locked, self.error, self.calls = locked, error, 0
        self.real = os.replace

    def __call__(self, src, dst):
        self.calls += 1
        if self.calls <= self.locked:
            raise self.error or PermissionError(13, "Access is denied")
        return self.real(src, dst)


class AtomicWriteTests(Base):
    """A file held open for a moment by another process must not lose the run (or its state)."""

    def setUp(self):
        super().setUp()
        self.folder = Path(self.tmp) / "record"
        self.folder.mkdir()
        self.sleeps = []

    def write(self, replace, value):
        # create=True: on code without the retry there is no _sleep, and the test should fail on the lock.
        lock = mock.patch.object(sw.os, "replace", replace)
        nap = mock.patch.object(sw, "_sleep", self.sleeps.append, create=True)
        with lock, nap:
            sw._write_json_atomic(self.folder / "state.json", value)

    def leftovers(self):
        return sorted(p.name for p in self.folder.iterdir() if p.name != "state.json")

    def test_a_briefly_locked_target_is_retried_then_written(self):
        replace = LockedReplace(2)
        self.write(replace, {"week": "2026-12-06", "sent": ["FAKE_KIND"]})
        self.assertEqual(json.loads((self.folder / "state.json").read_text(encoding="utf-8")),
                         {"week": "2026-12-06", "sent": ["FAKE_KIND"]})
        self.assertEqual(replace.calls, 3)
        self.assertEqual(len(self.sleeps), 2)
        self.assertEqual(self.leftovers(), [])

    def test_a_lock_that_never_clears_still_fails_loudly_and_keeps_the_old_file(self):
        (self.folder / "state.json").write_text('{"old": true}', encoding="utf-8")
        replace = LockedReplace(10 ** 6)
        with self.assertRaises(PermissionError):
            self.write(replace, {"new": True})
        self.assertGreater(replace.calls, 1, "a locked target must be retried before giving up")
        self.assertEqual(replace.calls, sw.REPLACE_TRIES)
        self.assertLess(sum(self.sleeps), 2.0)
        self.assertEqual((self.folder / "state.json").read_text(encoding="utf-8"), '{"old": true}')
        self.assertEqual(self.leftovers(), [])

    def test_other_errors_are_not_retried(self):
        replace = LockedReplace(1, error=OSError(18, "Invalid cross-device link"))
        with self.assertRaises(OSError):
            self.write(replace, {"new": True})
        self.assertEqual((replace.calls, self.sleeps), (1, []))
        self.assertEqual(self.leftovers(), [])

    def test_a_sending_run_survives_brief_locks_and_writes_its_record(self):
        # Replace attempts in a five-send run: 1-5 the state saves after each send, 6 the final state
        # save, 7 the record. Attempt 1 (first state save) and attempt 8 (the record, after the one
        # retry) meet a lock once each.
        locks = {1, 8}
        real = os.replace
        calls = []

        def flaky(src, dst):
            calls.append(dst)
            if len(calls) in locks:
                raise PermissionError(13, "Access is denied")
            return real(src, dst)

        poster = FakePoster()
        job = sw.SalesWeeklyRun(self.f.settings(channel_emails=True), NOW, poster=poster, cred_reader=fake_cred)
        lock = mock.patch.object(sw.os, "replace", flaky)
        nap = mock.patch.object(sw, "_sleep", self.sleeps.append, create=True)
        with lock, nap:
            code, summary = job.run()
        self.assertEqual((code, summary["sent"]), (0, list(sw.KINDS)))
        self.assertTrue(calls[0].endswith(sw.STATE_FILE) and calls[7].endswith("sales_weekly_2026-12-06.json"))
        self.assertEqual(len(poster.calls), 5)
        self.assertEqual(len(self.sleeps), 2)
        state = json.loads((self.f.record / sw.STATE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(set(state["weeks"]["2026-12-06"]["sent"]), set(sw.KINDS))
        record = json.loads((self.f.record / "sales_weekly_2026-12-06.json").read_text(encoding="utf-8"))
        self.assertEqual([p["result"] for p in record["posts"]], ["posted"] * 5)


class SettingsTests(unittest.TestCase):
    def raw(self, **over):
        tmp = tempfile.gettempdir()
        raw = {"schema": sw.SETTINGS_SCHEMA, "finance_folder": os.path.join(tmp, "f"), "sales_folder": os.path.join(tmp, "s"),
               "record_dir": os.path.join(tmp, "r"), "max_data_age_hours": 30, "final_attempt_hour": 12,
               "shopify_adjustment_item_codes": [ADJ],
               "send": {"enabled": True, "webhook_url": "http://127.0.0.1:5678/webhook/sales-weekly-test-0001",
                        "auth_header_name": "X-Fake-Auth", "secret_credential_target": "xb-fake-target",
                        "timeout_seconds": 10}}
        for k, v in over.items():
            if k.startswith("send_"):
                raw["send"][k[5:]] = v
            else:
                raw[k] = v
        return raw

    def code(self, raw):
        try:
            sw.parse_settings(raw)
        except sw.SettingsError as exc:
            return exc.code
        return "ok"

    def test_good(self):
        self.assertEqual(self.code(self.raw()), "ok")

    def test_example_file_is_refused_until_filled_in(self):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(self.code(raw), "settings_finance_folder_invalid")

    def test_example_file_ships_with_sending_off(self):
        # G2 recheck N3: a copied example must never post until someone turns sending on.
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertIs(raw["send"]["enabled"], False)

    def test_channel_emails_setting_is_optional_off_by_default_and_a_plain_switch(self):
        # Optional, so the live settings file (written before the key existed) stays valid after a repin.
        self.assertIs(json.loads(EXAMPLE.read_text(encoding="utf-8"))["channel_emails"], False)
        self.assertNotIn("channel_emails", self.raw())
        for over, kinds in (({}, (sw.KIND_ALL,)), ({"channel_emails": False}, (sw.KIND_ALL,)),
                            ({"channel_emails": True}, sw.KINDS)):
            with self.subTest(over=over):
                self.assertEqual(sw.parse_settings(self.raw(**over))["kinds"], kinds)
        for bad in ("true", 1, None):
            with self.subTest(bad=bad):
                self.assertEqual(self.code(self.raw(channel_emails=bad)), "settings_channel_emails_invalid")

    def test_monthly_from_day_is_optional_and_starts_on_the_third(self):
        self.assertEqual(json.loads(EXAMPLE.read_text(encoding="utf-8"))["monthly_from_day"], 3)
        self.assertEqual(sw.parse_settings(self.raw())["monthly_from_day"], 3)
        self.assertEqual(sw.parse_settings(self.raw(monthly_from_day=14))["monthly_from_day"], 14)
        for bad in (1, 15, "3", True, None):
            with self.subTest(bad=bad):
                self.assertEqual(self.code(self.raw(monthly_from_day=bad)), "settings_monthly_from_day_invalid")

    def test_targets_and_sitegiant_are_optional_and_off_until_they_are_set(self):
        plain = sw.parse_settings(self.raw())
        self.assertEqual((plain["targets"], plain["marketplace_from_sitegiant"]), (None, False))
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertIs(example["marketplace_from_sitegiant"], False)
        self.assertNotIn("targets", example)   # shown in docs/sales_weekly.md: a copied block would call a reader that is not there
        self.assertIsNone(plain["hub_page"])
        page = "https://claude.ai/example/fake-page"
        self.assertEqual(sw.parse_settings(self.raw(hub_page=page))["hub_page"], page)
        for bad in (None, "", 1, "http://claude.ai/x", "https://claude.ai.example.com/x", "https://example.com/x", page + "?a=1", page + "\n",
                    page + '"onclick="x', "https://claude.ai/REPLACE_WITH_THE_HUB_PAGE"):
            with self.subTest(hub_page=bad), self.assertRaises(sw.SettingsError) as caught:
                sw.parse_settings(self.raw(hub_page=bad))
            self.assertEqual(str(caught.exception), "settings_hub_page_invalid")
        both = sw.parse_settings(self.raw(targets=TARGETS, marketplace_from_sitegiant=True))
        self.assertEqual((both["targets"], both["marketplace_from_sitegiant"]), (TARGETS, True))
        for over, code in (({"targets": None}, "settings_targets_keys"), ({"targets": dict(TARGETS, enabled=True)}, "settings_targets_keys"),
                           ({"targets": dict(TARGETS, webhook_url="https://n8n.example.com/webhook/sales-targets-0001")}, "settings_send_url_invalid"),
                           ({"targets": dict(TARGETS, webhook_url="http://127.0.0.1:5678/webhook/REPLACE_WITH_PATH")}, "settings_send_url_invalid"),
                           ({"targets": dict(TARGETS, timeout_seconds=31)}, "settings_send_timeout_invalid"),
                           ({"marketplace_from_sitegiant": 1}, "settings_marketplace_from_sitegiant_invalid"),
                           ({"marketplace_from_sitegiant": True, "channel_emails": True}, "settings_marketplace_from_sitegiant_with_channel_emails")):
            with self.subTest(code=code):
                self.assertEqual(self.code(self.raw(**over)), code)

    def test_record_dir_inside_the_repository_is_refused(self):
        # G2 round 1 L4: the record holds the full reports.
        self.assertEqual(self.code(self.raw(record_dir=str(ROOT / ".tmp" / "sales-record"))),
                         "settings_record_dir_inside_repo")

    def test_parent_folder_steps_are_refused(self):
        # G2 round 1 L5 (M15).
        tmp = tempfile.gettempdir()
        for key in ("finance_folder", "sales_folder", "record_dir"):
            with self.subTest(key=key):
                self.assertEqual(self.code(self.raw(**{key: os.path.join(tmp, "x", "..", "y")})),
                                 "settings_%s_invalid" % key)

    def test_refusals(self):
        cases = [
            ({"extra": 1}, "settings_keys"),
            ({"schema": "other"}, "settings_schema"),
            ({"finance_folder": "relative\\path"}, "settings_finance_folder_invalid"),
            ({"sales_folder": "\\\\server\\share"}, "settings_sales_folder_invalid"),
            ({"max_data_age_hours": 100}, "settings_max_data_age_hours_invalid"),
            ({"final_attempt_hour": True}, "settings_final_attempt_hour_invalid"),
            ({"shopify_adjustment_item_codes": []}, "settings_shopify_adjustment_item_codes_invalid"),
            ({"send_webhook_url": "https://n8n.example.com/webhook/sales-weekly-test-0001"}, "settings_send_url_invalid"),
            ({"send_webhook_url": "http://192.0.2.10:5678/webhook/sales-weekly-test-0001"}, "settings_send_url_invalid"),
            ({"send_auth_header_name": "Content-Type"}, "settings_send_header_invalid"),
            ({"send_timeout_seconds": 1}, "settings_send_timeout_invalid"),
            ({"send_enabled": "yes"}, "settings_send_enabled"),
        ]
        for over, code in cases:
            with self.subTest(code=code):
                self.assertEqual(self.code(self.raw(**over)), code)


class ReconTests(unittest.TestCase):
    """C4: the offline Shopify reconciliation, case by case, on small fake line sets."""

    END = date(2026, 11, 29)

    def line(self, day, doc_type, doc_no, order, item, kind, subtotal, qty=1):
        return sw.Line(date.fromisoformat(day), doc_type, doc_no, order, "shopify", "", item, kind, Decimal(qty),
                       Decimal(subtotal))

    def order(self, name, day, subtotal, tax="9.00", shipping="0", refunds=(), **flags):
        o = {"name": name, "created_at_sgt": day + "T10:00:00", "subtotal": subtotal, "total_tax": tax,
             "shipping": shipping, "refunds": [{"created_at_sgt": d + "T12:00:00", "amount": a} for d, a in refunds]}
        o.update(flags)
        return o

    def run_recon(self, lines, orders, script=None):
        parsed = sw.parse_shopify_orders({"schema": sw.RECON_ORDERS_SCHEMA, "week_end": self.END.isoformat(),
                                          "orders": orders}, self.END)
        return sw.reconcile(lines, parsed, self.END, (ADJ,), script)

    def test_matching_week_passes(self):
        lines = [self.line("2026-11-24", "IV", "IV-1", "#9001", "ZP001", "product", "100.00"),
                 self.line("2026-11-24", "IV", "IV-1", "#9001", "ZF005", "fee", "4.59")]
        r = self.run_recon(lines, [self.order("#9001", "2026-11-24", "109.00", shipping="5.00")])
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["difference"], Decimal("0"))

    def test_each_bucket(self):
        lines = [
            # R1: adjustment on the invoice and a credit note for the same amount, both in the week.
            self.line("2026-11-24", "IV", "IV-1", "#9001", "ZP001", "product", "100.00"),
            self.line("2026-11-24", "IV", "IV-1", "#9001", ADJ, "discount", "-20.00"),
            self.line("2026-11-25", "CN", "CN-1", "#9001", "ZP001", "product", "-20.00", qty=-1),
            # R2: Shopify refund in the week, credit note the next week.
            self.line("2026-11-25", "IV", "IV-2", "#9002", "ZP001", "product", "50.00"),
            self.line("2026-12-01", "CN", "CN-2", "#9002", "ZP001", "product", "-10.00", qty=-1),
            # R3: order edited in Shopify after creation.
            self.line("2026-11-26", "IV", "IV-3", "#9003", "ZP001", "product", "80.00"),
            # R5: zero-rated order (Shopify tax 0, AutoCount still / 1.09).
            self.line("2026-11-26", "IV", "IV-5", "#9005", "ZP001", "product", "91.74"),
            # Unexplained: invoice differs from the Shopify order with no reason known.
            self.line("2026-11-27", "IV", "IV-7", "#9007", "ZP001", "product", "60.00"),
        ]
        orders = [
            self.order("#9001", "2026-11-24", "109.00", refunds=[("2026-11-25", "21.80")]),
            self.order("#9002", "2026-11-25", "54.50", refunds=[("2026-11-28", "10.90")]),
            self.order("#9003", "2026-11-26", "98.10", edited=True),
            self.order("#9005", "2026-11-26", "100.00", tax="0"),
            self.order("#9006", "2026-11-27", "30.00", cancelled=True),  # R6: never in AutoCount
            self.order("#9007", "2026-11-27", "54.50"),
        ]
        r = self.run_recon(lines, orders)
        buckets = {(c["order"], c["bucket"]) for c in r["components"]}
        for expected in (("#9001", "R1"), ("#9002", "R2"), ("#9003", "R3"), ("#9005", "R5"), ("#9007", "U")):
            self.assertIn(expected, buckets)
        self.assertNotIn("#9006", {c["order"] for c in r["components"]})
        self.assertEqual(sum(r["buckets"].values(), Decimal("0")), r["difference"])
        self.assertEqual(r["unexplained"], Decimal("10.00"))
        self.assertTrue(r["unexplained_ok"])  # 10.00 is within max(10, 0.5%)
        self.assertTrue(r["orders"]["ok"])

    def test_paid_then_cancelled_and_refunded_order_still_counts(self):
        # UAT 6 Dec (real week): a paid order cancelled with a full refund in the same week was dropped as
        # "cancelled" while its refund was still subtracted, leaving its whole value unexplained.
        lines = [self.line("2026-11-23", "IV", "IV-1", "#9010", "ZP001", "product", "100.00"),
                 self.line("2026-11-24", "CN", "CN-1", "#9010", "ZP001", "product", "-100.00", qty=-1)]
        orders = [self.order("#9010", "2026-11-23", "109.00", refunds=[("2026-11-24", "109.00")], cancelled=True)]
        r = self.run_recon(lines, orders)
        self.assertEqual((r["difference"], r["unexplained"]), (Decimal("0"), Decimal("0")))
        self.assertTrue(r["orders"]["ok"])
        self.assertEqual(r["verdict"], "PASS")

    def test_paid_order_cancelled_before_invoicing_is_r6_not_missing(self):
        # G2 round 1 M1: cancelled before AutoCount invoiced it, refunded the same week: net zero, bucket R6
        # (addendum 4.4), not "missing in AutoCount" or unexplained.
        lines = [self.line("2026-11-24", "IV", "IV-1", "#9001", "ZP001", "product", "100.00")]
        orders = [self.order("#9001", "2026-11-24", "109.00"),
                  self.order("#9020", "2026-11-25", "218.00", tax="18.00", refunds=[("2026-11-25", "218.00")],
                             cancelled=True)]
        r = self.run_recon(lines, orders)
        self.assertEqual((r["difference"], r["unexplained"]), (Decimal("0"), Decimal("0")))
        self.assertEqual(r["orders"]["missing_in_autocount"], [])
        self.assertEqual(r["orders"]["cancelled_before_invoicing"], ["#9020"])
        self.assertEqual({(c["order"], c["part"], c["bucket"]) for c in r["components"] if c["order"] == "#9020"},
                         {("#9020", "invoice", "R6"), ("#9020", "refund", "R6")})
        self.assertEqual(r["verdict"], "PASS")
        text = sw.recon_markdown(r)
        self.assertIn("| R6 | Cancelled before invoicing", text)
        self.assertIn("Cancelled before invoicing (R6): #9020.", text)

    def test_cancelled_before_invoicing_with_the_refund_in_a_later_week(self):
        orders = [self.order("#9021", "2026-11-26", "218.00", tax="18.00", refunds=[("2026-12-02", "218.00")],
                             cancelled=True)]
        r = self.run_recon([], orders)  # week of the order: Shopify counts the sale, AutoCount never will
        self.assertEqual(r["buckets"], {"R6": Decimal("-200.00")})
        self.assertEqual((r["unexplained"], r["orders"]["missing_in_autocount"], r["verdict"]), (Decimal("0"), [], "PASS"))
        parsed = sw.parse_shopify_orders({"schema": sw.RECON_ORDERS_SCHEMA, "week_end": "2026-12-06",
                                          "orders": orders}, date(2026, 12, 6))
        later = sw.reconcile([], parsed, date(2026, 12, 6), (ADJ,))  # week of the refund
        self.assertEqual(later["buckets"], {"R6": Decimal("200.00")})
        self.assertEqual((later["unexplained"], later["verdict"]), (Decimal("0"), "PASS"))

    def test_cancelled_before_invoicing_with_a_partial_refund_flags_the_kept_part(self):
        # G2 recheck N1: Shopify kept 50.00 of a cancelled order (for example a fee) that AutoCount never
        # invoiced. Only the refunded part pairs off as R6; the kept part is unexplained, so recon flags it.
        orders = [self.order("#9020", "2026-11-25", "218.00", tax="18.00", refunds=[("2026-11-25", "163.50")],
                             cancelled=True)]
        r = self.run_recon([], orders)
        self.assertEqual(r["difference"], Decimal("-50.00"))
        self.assertEqual(r["buckets"], {"R6": Decimal("0.00"), "U": Decimal("-50.00")})  # R6 parts net off
        self.assertEqual({(c["part"], c["bucket"], c["amount"]) for c in r["components"]},
                         {("invoice", "R6", Decimal("-150.00")), ("invoice", "U", Decimal("-50.00")),
                          ("refund", "R6", Decimal("150.00"))})
        self.assertEqual(r["unexplained"], Decimal("-50.00"))
        self.assertFalse(r["unexplained_ok"])
        self.assertEqual(r["verdict"], "FLAG")

    def test_cancelled_order_refunded_in_full_in_pieces_that_round_differently_stays_r6(self):
        # G2 round 1 L4: three refunds that add up to the whole order, but whose ex-GST cents round to
        # 199.99, not 200.00. Within the cent tolerance it is still the whole order: all R6, no U, PASS.
        orders = [self.order("#9024", "2026-11-25", "218.00", tax="18.00", cancelled=True,
                             refunds=[("2026-11-25", "0.55"), ("2026-11-26", "0.55"), ("2026-11-27", "216.90")])]
        r = self.run_recon([], orders)
        self.assertEqual({(c["part"], c["bucket"], c["amount"]) for c in r["components"]},
                         {("invoice", "R6", Decimal("-200.00")), ("refund", "R6", Decimal("199.99"))})
        self.assertEqual(r["unexplained"], Decimal("0"))
        self.assertEqual(r["verdict"], "PASS")

    def test_cancelled_before_invoicing_with_a_partial_refund_in_a_later_week(self):
        # N1 across weeks: the order's week already counts the whole kept part, whatever week the refund lands.
        orders = [self.order("#9023", "2026-11-26", "218.00", tax="18.00", refunds=[("2026-12-02", "163.50")],
                             cancelled=True)]
        r = self.run_recon([], orders)
        self.assertEqual(r["buckets"], {"R6": Decimal("-150.00"), "U": Decimal("-50.00")})
        self.assertEqual(r["verdict"], "FLAG")
        parsed = sw.parse_shopify_orders({"schema": sw.RECON_ORDERS_SCHEMA, "week_end": "2026-12-06",
                                          "orders": orders}, date(2026, 12, 6))
        later = sw.reconcile([], parsed, date(2026, 12, 6), (ADJ,))
        self.assertEqual(later["buckets"], {"R6": Decimal("150.00")})
        self.assertEqual(later["verdict"], "PASS")

    def test_a_cancelled_order_autocount_invoiced_in_another_week_is_not_r6(self):
        # G2 recheck N4: R6 is only for orders never invoiced in any month read. This one was invoiced the
        # week before (no credit note yet), so it is missing from this week's invoices, not explained.
        lines = [self.line("2026-11-20", "IV", "IV-9", "#9022", "ZP001", "product", "200.00")]
        orders = [self.order("#9022", "2026-11-24", "218.00", tax="18.00", refunds=[("2026-11-25", "218.00")],
                             cancelled=True)]
        r = self.run_recon(lines, orders)
        self.assertEqual(r["orders"]["cancelled_before_invoicing"], [])
        self.assertEqual(r["orders"]["missing_in_autocount"], ["#9022"])
        self.assertNotIn("R6", r["buckets"])
        self.assertIn(("#9022", "invoice", "U", "invoiced in another week"),
                      {(c["order"], c["part"], c["bucket"], c["note"]) for c in r["components"]})
        self.assertEqual(r["verdict"], "FLAG")

    def test_missing_invoice_flags(self):
        r = self.run_recon([], [self.order("#9008", "2026-11-27", "500.00")])
        self.assertEqual(r["orders"]["missing_in_autocount"], ["#9008"])
        self.assertEqual(r["verdict"], "FLAG")
        self.assertFalse(r["unexplained_ok"])

    def test_adjustment_without_a_matching_credit_note_is_r3(self):
        # G2 round 1 L5 (M13): different amounts are not a double count.
        lines = [self.line("2026-11-24", "IV", "IV-1", "#9001", "ZP001", "product", "100.00"),
                 self.line("2026-11-24", "IV", "IV-1", "#9001", ADJ, "discount", "-20.00"),
                 self.line("2026-11-25", "CN", "CN-1", "#9001", "ZP001", "product", "-5.00", qty=-1)]
        r = self.run_recon(lines, [self.order("#9001", "2026-11-24", "109.00", refunds=[("2026-11-25", "5.45")])])
        adjustment = next(c for c in r["components"] if c["part"] == "adjustment")
        self.assertEqual((adjustment["bucket"], adjustment["amount"]), ("R3", Decimal("-20.00")))

    def test_unexplained_limit_edge(self):
        # G2 round 1 L5 (M19): max(10, 0.5% of Shopify net receipts); 10.00 passes, 10.01 flags.
        for invoice, ok in (("60.00", True), ("60.01", False)):
            with self.subTest(invoice=invoice):
                r = self.run_recon([self.line("2026-11-27", "IV", "IV-7", "#9007", "ZP001", "product", invoice)],
                                   [self.order("#9007", "2026-11-27", "54.50")])
                self.assertEqual((r["unexplained_limit"], r["unexplained_ok"]), (Decimal("10"), ok))

    def test_apps_script_limit_edge(self):
        # G2 round 1 L5 (M20): max(25, 1% of the script's net receipts); remainder 25.00 passes, 25.01 flags.
        lines = [self.line("2026-11-24", "IV", "IV-1", "#9001", "ZP001", "product", "100.00"),
                 self.line("2026-11-24", "IV", "IV-1", "#9001", "ZF005", "fee", "4.59")]
        for receipts, remainder, ok in (("80.00", "25.00", True), ("79.99", "25.01", False)):
            with self.subTest(receipts=receipts):
                script = sw.parse_apps_script({"schema": sw.RECON_SCRIPT_SCHEMA, "week_end": "2026-11-29",
                                               "shipping": "5.00", "net_receipts": receipts}, self.END)
                r = self.run_recon(lines, [self.order("#9001", "2026-11-24", "109.00", shipping="5.00")], script)
                self.assertEqual((r["apps_script"]["remainder"], r["apps_script"]["ok"]), (Decimal(remainder), ok))

    def test_apps_script_week_level(self):
        lines = [self.line("2026-11-24", "IV", "IV-1", "#9001", "ZP001", "product", "100.00"),
                 self.line("2026-11-24", "IV", "IV-1", "#9001", "ZF005", "fee", "4.59")]
        script = sw.parse_apps_script({"schema": sw.RECON_SCRIPT_SCHEMA, "week_end": "2026-11-29", "orders": 1,
                                       "net_sales": "100.00", "shipping": "5.00", "net_receipts": "105.00"}, self.END)
        r = self.run_recon(lines, [self.order("#9001", "2026-11-24", "109.00", shipping="5.00")], script)
        b = r["apps_script"]
        self.assertEqual(b["r4_shipping_basis"], Decimal("-0.41"))
        self.assertEqual(b["remainder"], Decimal("0.00"))
        self.assertTrue(b["ok"])
        self.assertIn("Against the Apps Script email", sw.recon_markdown(r))

    def test_unknown_keys_refused_everywhere(self):
        base = self.order("#9001", "2026-11-24", "109.00")
        cases = [
            {"schema": sw.RECON_ORDERS_SCHEMA, "week_end": "2026-11-29", "orders": [], "customers": []},
            {"schema": sw.RECON_ORDERS_SCHEMA, "week_end": "2026-11-29", "orders": [dict(base, email="a@example.com")]},
            {"schema": sw.RECON_ORDERS_SCHEMA, "week_end": "2026-11-29",
             "orders": [dict(base, refunds=[{"created_at_sgt": "2026-11-25T10:00:00", "amount": "1.00", "note": "x"}])]},
        ]
        for raw in cases:
            with self.assertRaises(sw.ReconInputError) as ctx:
                sw.parse_shopify_orders(raw, self.END)
            self.assertEqual(ctx.exception.code, "recon_input_keys")
        bad_money = {"schema": sw.RECON_ORDERS_SCHEMA, "week_end": "2026-11-29", "orders": [dict(base, subtotal="1e5")]}
        with self.assertRaises(sw.ReconInputError):
            sw.parse_shopify_orders(bad_money, self.END)
        with self.assertRaises(sw.ReconInputError):
            sw.parse_apps_script({"schema": sw.RECON_SCRIPT_SCHEMA, "week_end": "2026-11-29", "customer": "x"}, self.END)


RENDERER = ROOT / "n8n-workflows" / "shared" / "xb_email_render.js"
PROBLEM_HARNESS = r"""
const r = require(process.argv[2]);
const reports = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
process.stdout.write(JSON.stringify(reports.map((report) => r.xbNoticeReportProblem(report))));
"""


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to load the shared renderer")
class RendererParityTests(Base):
    """The weekly task checks each report in Python at run time (the server task has no Node). This pins
    that check to the merged shared renderer: the real xbReportProblem must accept every built report and
    refuse every broken one the Python copy refuses."""

    def js_problems(self, reports):
        harness = Path(self.tmp) / "problem.js"
        harness.write_text(PROBLEM_HARNESS, encoding="utf-8")
        data = Path(self.tmp) / "reports.json"
        data.write_text(json.dumps(reports), encoding="utf-8")
        done = subprocess.run([shutil.which("node"), str(harness), str(RENDERER), str(data)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_every_built_report_passes_the_real_renderer(self):
        reports = [n["report"] for n in self.notices().values()]
        self.assertEqual(len(reports), 5)
        self.assertEqual(self.js_problems(reports), [""] * 5)
        self.assertEqual([sw.notice_report_problem(r) for r in reports], [""] * 5)

    def test_the_monthly_report_passes_the_real_renderer(self):
        snap = self.snapshot()
        brands = sw.read_brand_months(self.f.settings(), snap, ("2026-10", NOV))
        notice, _ = sw.build_monthly_notice(snap, NOV, brands, Decimal("1.00"))
        self.assertEqual(self.js_problems([notice["report"]]), [""])

    def test_both_emails_with_targets_and_sitegiant_pass_the_real_renderer(self):
        case = SiteGiantTests()
        case.f, case.rows = self.f, self.rows
        case.held()
        sheet = Sheet(typed("2026-12", MG_store_plus_Shopify="99,999.50", Shopee="1") + typed("2026-11", Shopee_plus_Lazada="99999"))
        reports = case.run_job(targets=TARGETS, sheet=sheet)
        self.assertEqual((len(reports), self.js_problems(reports)), (2, ["", ""]))

    def test_broken_reports_are_refused_by_both(self):
        base = self.notices()[sw.KIND_SHOPIFY]["report"]
        broken = []

        def variant(fn):
            r = copy.deepcopy(base)
            fn(r)
            broken.append(r)

        variant(lambda r: r["kpis"].append(dict(r["kpis"][0])))  # 5 KPIs
        variant(lambda r: r.update(sections=r["sections"] * 2))  # 12 sections
        variant(lambda r: r["sections"][0]["columns"].extend([{"label": "x", "align": "right"}] * 3))  # 7 columns
        variant(lambda r: r["sections"][0]["rows"][0]["cells"].__setitem__(0, "x" * 121))  # cell over 120
        variant(lambda r: r["sections"][0]["rows"][0].update(style="band_green"))  # unknown style
        variant(lambda r: r["kpis"][0].update(delta="13%"))  # delta without a sign
        variant(lambda r: r.update(extra="x"))  # unknown key
        variant(lambda r: r["notes"].append("x" * 201))  # note over 200
        variant(lambda r: r["sections"][0].update(rows=[]))  # a section with no rows
        variant(lambda r: r.update(status="DONE"))  # status outside the closed set
        variant(lambda r: r["notes"].extend(["x", "y"]))  # 3 notes in a table-first report
        variant(lambda r: r["sections"][0]["columns"][3].update(badge=True))  # free text in a badge column
        js = self.js_problems(broken)
        py = [sw.report_problem(r) for r in broken]
        for i, (a, b) in enumerate(zip(js, py)):
            with self.subTest(case=i):
                self.assertNotEqual(a, "")
                self.assertNotEqual(b, "")


    def test_the_drawing_has_one_shape_in_both(self):
        done = subprocess.run([shutil.which("node"), "-e", "const b = require(process.argv[1]).XB_BOARD; process.stdout.write(JSON.stringify("
                               "{ ...b, percent: b.percent.source, link: b.link.source }))", str(RENDERER)], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(done.stdout), {
            "shapes": sw.BOARD_SHAPES, "text": sw.BOARD_TEXT, "colours": list(sw.BOARD_COLOURS), "most": sw.BOARD_MAX_WHOLE,
            "percent": "^(" + sw.BOARD_PERCENT_RE.pattern + ")$", "link": "^" + sw.HUB_PAGE_RE.pattern.replace("/", "\\/").replace("9\\/_", "9/_") + "$"}, done.stderr)

    def test_a_broken_drawing_gets_the_same_code_from_both(self):
        case = BoardTests()
        base = case.weekly(sw.Extras(targets=case.book(**case.EACH).targets, hub_page="https://claude.ai/example/fake"))
        cases = []

        def broken(code, fn):
            r = copy.deepcopy(base)
            fn(r["board"], r)
            cases.append((code, r))

        def chart(n):
            return lambda b: b["charts"][n]

        targets, split, columns = chart(0), chart(1), chart(2)
        broken("", lambda b, r: None)
        broken("", lambda b, r: b.pop("link"))
        broken("NOTICE_REPORT_TYPE", lambda b, r: r.update(board=None))
        broken("NOTICE_REPORT_TYPE", lambda b, r: r.update(board=[b]))
        broken("NOTICE_REPORT_KEYS", lambda b, r: b.update(html="x"))
        broken("NOTICE_REPORT_KEYS", lambda b, r: b.pop("total"))
        broken("NOTICE_REPORT_KEYS", lambda b, r: targets(b).pop("kind"))
        broken("NOTICE_REPORT_KEYS", lambda b, r: targets(b)["rows"][0].update(style="x"))
        broken("NOTICE_REPORT_TYPE", lambda b, r: targets(b).update(kind=1))
        broken("NOTICE_REPORT_VALUE", lambda b, r: targets(b).update(kind="pie"))
        broken("NOTICE_REPORT_LIMIT", lambda b, r: b.update(charts=[]))
        broken("NOTICE_REPORT_LIMIT", lambda b, r: targets(b).update(rows=targets(b)["rows"] * 2))
        broken("NOTICE_REPORT_TEXT", lambda b, r: b.update(name="x" * 61))
        broken("NOTICE_REPORT_TEXT", lambda b, r: b.update(name="caf\u00e9"))
        broken("NOTICE_REPORT_TEXT", lambda b, r: b["notes"].append(" "))
        broken("NOTICE_REPORT_VALUE", lambda b, r: split(b)["rows"][0].update(colour="#ff0000"))
        broken("NOTICE_REPORT_VALUE", lambda b, r: split(b)["rows"][0].update(value=1.5))
        broken("NOTICE_REPORT_VALUE", lambda b, r: split(b)["rows"][0].update(value=10 ** 10))
        broken("NOTICE_REPORT_TYPE", lambda b, r: split(b)["rows"][0].update(value="1"))
        broken("NOTICE_REPORT_TYPE", lambda b, r: split(b)["rows"][0].update(value=True))
        broken("NOTICE_REPORT_VALUE", lambda b, r: b["total"]["target"].update(share="lots"))
        broken("NOTICE_REPORT_VALUE", lambda b, r: b["total"]["target"].update(share="1234.5%"))
        broken("NOTICE_REPORT_VALUE", lambda b, r: b["total"].update(missing="No target"))
        broken("NOTICE_REPORT_VALUE", lambda b, r: columns(b)["rows"][0]["parts"].pop())
        for link in ("https://example.com/x", "javascript:alert(1)", "https://claude.ai/x y", "https://claude.ai/a\n"):
            broken("NOTICE_REPORT_VALUE", lambda b, r, link=link: b.update(link=link))
        broken("NOTICE_REPORT_KEYS", lambda b, r: r.update(extra="x"))   # the rest of the report is checked as before
        self.assertEqual(self.js_problems([r for _, r in cases]), [code for code, _ in cases])
        self.assertEqual([sw.notice_report_problem(r) for _, r in cases], [code for code, _ in cases])
        # A sender without the drawing knows no `board`: it refuses the email whole, and the task alerts on the refused post.
        self.assertEqual(sw.report_problem(base), "NOTICE_REPORT_KEYS")

    def test_table_first_fields_are_accepted_by_both(self):
        # The Python copy follows the renderer's table-first fields (email tables E1): next, badge, warn,
        # a blank heading. Before E5 the copy refused any key beyond the six it knew.
        report = copy.deepcopy(self.notices()[sw.KIND_SHOPIFY]["report"])
        report["next"] = "Check order #9101 with finance."
        report["sections"][0]["heading"] = ""
        report["sections"][0]["columns"][3]["badge"] = True
        for r in report["sections"][0]["rows"]:
            r["cells"][3] = "CHECK"
            r["tones"] = ["none", "warn", "none", "none"]
        self.assertEqual(self.js_problems([report]), [""])
        self.assertEqual(sw.report_problem(report), "")


class GuardTests(Base):
    """G2 round 1 L5: the guards that had no test."""

    def test_write_event_inside_the_repository_is_refused(self):  # M14
        config = Path(self.tmp) / "settings.json"
        config.write_text(json.dumps({
            "schema": sw.SETTINGS_SCHEMA, "finance_folder": str(self.f.finance), "sales_folder": str(self.f.sales),
            "record_dir": str(self.f.record), "max_data_age_hours": 30, "final_attempt_hour": 12,
            "shopify_adjustment_item_codes": [ADJ],
            "send": {"enabled": False, "webhook_url": "http://127.0.0.1:5678/webhook/sales-weekly-test-0001",
                     "auth_header_name": "X-Fake-Auth", "secret_credential_target": "xb-fake-target",
                     "timeout_seconds": 10}}), encoding="utf-8")
        target = ROOT / ".tmp" / "sales-weekly-event.json"
        target.unlink(missing_ok=True)  # only this call's effect is checked
        printed = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(printed):
            code = sw.main(["check", "--config", str(config), "--write-event", str(target)], now=NOW)
        self.assertEqual(code, sw.EXIT_SETTINGS)
        self.assertIn("event_out_inside_repo", printed.getvalue())
        self.assertFalse(target.exists())


class PostEventTests(unittest.TestCase):
    """G2 round 1 L5 (M16, M17): one POST, never through a proxy, never following a redirect."""

    def setUp(self):
        import http.server
        import threading
        hits = self.hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append(self.path)
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/moved":
                    self.send_response(302)
                    self.send_header("Location", "/elsewhere")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):  # where a followed 302 would land (urllib turns the POST into a GET)
                hits.append("GET " + self.path)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def test_a_redirect_is_returned_not_followed(self):
        # G2 recheck N2: a 302, which stock urllib would follow as a GET and report 200 (the kind marked sent).
        self.assertEqual(sw.post_event(self.base + "/moved", {}, b"{}", 5), 302)
        self.assertEqual(self.hits, ["/moved"])

    def test_proxy_settings_in_the_environment_are_ignored(self):
        import socket
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()  # nothing listens here: a request sent through this "proxy" would fail
        saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")}
        try:
            for k in ("HTTP_PROXY", "http_proxy"):
                os.environ[k] = "http://127.0.0.1:%d" % port
            for k in ("NO_PROXY", "no_proxy"):
                os.environ.pop(k, None)
            self.assertEqual(sw.post_event(self.base + "/ok", {}, b"{}", 5), 200)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(self.hits, ["/ok"])


class ReconCommandTests(Base):
    def test_end_to_end_on_the_s2_sales_folder(self):
        orders = Path(self.tmp) / "orders.json"
        orders.write_text(json.dumps({"schema": sw.RECON_ORDERS_SCHEMA, "week_end": "2026-12-06", "orders": [
            {"name": "#9101", "created_at_sgt": "2026-11-30T10:00:00", "subtotal": "124.26", "total_tax": "10.26",
             "shipping": "0", "refunds": [{"created_at_sgt": "2026-12-01T10:00:00", "amount": "21.80"}]}]}), encoding="utf-8")
        out = Path(self.tmp) / "private" / "recon.md"
        printed = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(printed):
            code = sw.main(["recon", "--sales-folder", str(self.f.sales), "--week-end", "2026-12-06",
                            "--shopify-orders", str(orders), "--adjustment-code", ADJ, "--out", str(out)])
        self.assertEqual(code, 0, printed.getvalue())
        summary = json.loads(printed.getvalue())
        self.assertEqual(summary["verdict"], "FLAG")  # the fake week has many orders not in the small file
        text = out.read_text(encoding="utf-8")
        self.assertIn("| #9101 | adjustment | R1 | -20.00 |", text)
        self.assertNotIn("FAKE-DEBTOR", text)

    def test_report_never_written_inside_the_repository(self):
        orders = Path(self.tmp) / "orders.json"
        orders.write_text(json.dumps({"schema": sw.RECON_ORDERS_SCHEMA, "week_end": "2026-12-06", "orders": []}),
                          encoding="utf-8")
        printed = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(printed):
            code = sw.main(["recon", "--sales-folder", str(self.f.sales), "--week-end", "2026-12-06",
                            "--shopify-orders", str(orders), "--adjustment-code", ADJ,
                            "--out", str(ROOT / ".tmp" / "recon.md")])
        self.assertEqual(code, sw.EXIT_SETTINGS)
        self.assertIn("recon_out_inside_repo", printed.getvalue())
        self.assertFalse((ROOT / ".tmp" / "recon.md").exists())


def strip_ps_comments(text):
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


class InstallerStaticTests(unittest.TestCase):
    def setUp(self):
        self.text = INSTALLER.read_text(encoding="utf-8")
        self.code = strip_ps_comments(self.text)

    def test_ascii_names_and_script(self):
        INSTALLER.read_bytes().decode("ascii")
        self.assertRegex(self.text, r'\[string\]\$TaskName = "XB-SalesWeekly"')
        self.assertRegex(self.text, r'\[string\]\$TaskPath = "\\XB\\"')
        self.assertIn('Join-Path $RepoRoot "scripts\\sales_weekly.py"', self.code)
        self.assertIn("separate owner OK", self.text)

    def test_the_task_description_says_what_a_run_sends(self):
        # PR 555 G2 L2: it still said the task posts five reports.
        (description,) = re.findall(r'^\$description = "(.*)"$', self.text, re.MULTILINE)
        self.assertNotIn("five", description)
        for words in ("weekly All channels report", "monthly one", "Created disabled; see docs/sales_weekly.md."):
            self.assertIn(words, description)

    def test_monday_hourly_to_noon_disabled_from_a_pinned_clone(self):
        self.assertIn("New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At $startAt", self.code)
        self.assertIn("(Get-Date).Date.AddHours(9)", self.code)
        self.assertIn("-RepetitionInterval (New-TimeSpan -Hours 1)", self.code)
        self.assertIn("-RepetitionDuration (New-TimeSpan -Hours 3 -Minutes 5)", self.code)
        self.assertIn("-Disable", self.code)
        self.assertIn("Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath", self.code)
        self.assertNotIn("Enable-ScheduledTask -TaskName", self.code)
        self.assertNotIn("Start-ScheduledTask", self.code)
        self.assertIn("Assert-XbPinnedClone $pinProblem", self.code)
        self.assertIn("-MultipleInstances IgnoreNew", self.code)
        self.assertIn("-LogonType Interactive", self.code)
        self.assertIn("-RunLevel Limited", self.code)
        self.assertIn("check-settings", self.code)
        self.assertNotIn("-Force", self.text)
        dry = self.code.index("if ($DryRun)")
        for later in ("Register-ScheduledTask", "Assert-XbPinnedClone"):
            self.assertGreater(self.code.index(later), dry, later)
        param_block = self.code[self.code.index("param("):self.code.index("$ErrorActionPreference")]
        self.assertNotIn("$PSScriptRoot", param_block)


class InstallerPowerShell51Tests(unittest.TestCase):
    """The installer under Windows PowerShell 5.1 with -DryRun only: nothing is registered (the task
    name is test-only and -DryRun stops before Register-ScheduledTask). Fake user, temp settings."""

    TASK_NAME = "XB sales weekly installer test (never registered)"

    def setUp(self):
        if sys.platform != "win32":
            self.skipTest("Windows PowerShell 5.1 runs only on Windows")
        self.shell = shutil.which("powershell")
        if self.shell is None:
            self.skipTest("Windows PowerShell is not installed")
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        raw = SettingsTests.raw(SettingsTests())
        self.config = self.tmp / "sales_weekly.local.json"
        self.config.write_text(json.dumps(raw), encoding="utf-8")

    def run_installer(self, *extra, config=None):
        args = [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
                "-PythonExe", sys.executable, "-UserId", "EXAMPLE-PC\\example-user", "-TaskName", self.TASK_NAME,
                "-ConfigPath", str(config or self.config), "-DryRun", *extra]
        done = subprocess.run(args, capture_output=True, text=True, timeout=180, cwd=str(self.tmp))
        return done.returncode, done.stdout + done.stderr

    def test_runs_under_windows_powershell_5_1(self):
        done = subprocess.run([self.shell, "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.Major"],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.stdout.strip(), "5", done.stdout + done.stderr)

    def test_dry_run(self):
        code, out = self.run_installer()
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run: would register \\XB\\" + self.TASK_NAME + " (disabled)", out)
        self.assertIn("Mondays at 09:00, again every hour until 12:00", out)
        self.assertIn('Settings check: {"ok":true}', out)
        self.assertIn("Pinned clone: NO", out)  # a worktree or CI checkout is not a pinned clone
        self.assertIn("Nothing was registered.", out)

    def test_example_settings_are_refused_first(self):
        code, out = self.run_installer(config=EXAMPLE)
        self.assertNotEqual(code, 0, out)
        self.assertIn("Settings check failed", out)
        self.assertIn("settings_finance_folder_invalid", out)
        self.assertNotIn("Dry run:", out)

    def test_bad_task_path(self):
        code, out = self.run_installer("-TaskPath", "XB")
        self.assertNotEqual(code, 0, out)
        self.assertIn("TaskPath must look like", out)


if __name__ == "__main__":
    unittest.main()
