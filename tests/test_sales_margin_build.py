"""Offline tests for the sales margin builder (#246 S1).

Fake data only: tests/fixtures/sales_margin_lines.fake.fixture and config/sales_margin.example.json.
Every expected figure below was worked out by hand from the fixture, not copied from a run.
"""

import csv
import gzip
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import sales_margin_model as model  # noqa: E402
import sales_margin_xlsx as xlsx  # noqa: E402

SCRIPT = ROOT / "scripts" / "sales_margin_build.py"
SETTINGS = ROOT / "config" / "sales_margin.example.json"
LINES = ROOT / "tests" / "fixtures" / "sales_margin_lines.fake.fixture"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
AS_OF = "2026-12-01T09:00:00"


def read_xlsx(path):
    """Tiny reader for the tests: {sheet: {"A1": value or ("=formula", cached)}}."""
    out = {}
    with zipfile.ZipFile(path) as zf:
        wb = ElementTree.fromstring(zf.read("xl/workbook.xml"))
        names = [s.get("name") for s in wb.find("m:sheets", NS)]
        for i, name in enumerate(names, 1):
            root = ElementTree.fromstring(zf.read(f"xl/worksheets/sheet{i}.xml"))
            cells = {}
            for c in root.iter(f"{{{NS['m']}}}c"):
                f = c.find("m:f", NS)
                v = c.find("m:v", NS)
                t = c.get("t")
                if t == "inlineStr":
                    value = c.find("m:is/m:t", NS).text or ""
                elif v is None:
                    value = None
                elif t == "str":
                    value = v.text
                else:
                    value = float(v.text)
                cells[c.get("r")] = ("=" + f.text, value) if f is not None else value
            out[name] = cells
    return out


def sheet_rows(cells, width=12):
    rows = {}
    for ref, value in cells.items():
        col = "".join(ch for ch in ref if ch.isalpha())
        row = int("".join(ch for ch in ref if ch.isdigit()))
        rows.setdefault(row, [None] * width)
        rows[row][ord(col) - 65] = value
    return [rows[r] for r in sorted(rows)]


class BuildRun:
    def __init__(self, tmp, *extra, lines=(LINES,), settings=SETTINGS, as_of=AS_OF):
        self.out = Path(tmp) / "out"
        cmd = [sys.executable, "-I", str(SCRIPT), "--settings", str(settings), "--out-dir", str(self.out)]
        for path in lines:
            cmd += ["--lines", str(path)]
        if as_of:
            cmd += ["--as-of", as_of]
        cmd += [str(e) for e in extra]
        self.proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        self.result = json.loads(self.proc.stdout) if self.proc.stdout.strip() else None

    @property
    def feed(self):
        return json.loads((self.out / "finance" / "sales_margin_feed.json").read_text(encoding="utf-8"))

    def month(self, month):
        return next(m for m in self.feed["months"] if m["month"] == month)


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sales_margin_test_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def build(self, *extra, **kw):
        run = BuildRun(self.tmp, *extra, **kw)
        return run

    def ok(self, *extra, **kw):
        run = self.build(*extra, **kw)
        self.assertEqual(run.proc.returncode, 0, run.proc.stdout + run.proc.stderr)
        return run

    def write(self, name, text):
        path = Path(self.tmp) / name
        path.write_text(text, encoding="utf-8")
        return path

    def fixture_rows(self):
        with open(LINES, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            return reader.fieldnames, list(reader)

    def write_lines(self, name, header, rows):
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=header)
        w.writeheader()
        w.writerows(rows)
        return self.write(name, buf.getvalue())

    def settings_with(self, change):
        raw = json.loads(SETTINGS.read_text(encoding="utf-8"))
        change(raw)
        return self.write("settings.json", json.dumps(raw))


class SplitCentsTest(unittest.TestCase):
    def test_largest_remainder_keeps_the_total_exact(self):
        # -20.01 over 100/20/80: exact 10.005, 2.001, 8.004 -> the spare cent goes to the largest remainder.
        self.assertEqual(model.split_cents(Decimal("-20.01"), [100, 20, 80]),
                         [Decimal("-10.01"), Decimal("-2.00"), Decimal("-8.00")])
        self.assertEqual(model.split_cents(Decimal("0.03"), [1, 1, 1]), [Decimal("0.01")] * 3)
        # Ties go to the earlier line, so the result never depends on dict order.
        self.assertEqual(model.split_cents(Decimal("0.02"), [1, 1, 1]),
                         [Decimal("0.01"), Decimal("0.01"), Decimal("0.00")])
        shares = model.split_cents(Decimal("67.23"), [Decimal("81.07"), Decimal("39.20"), Decimal("139.15")])
        self.assertEqual(sum(shares), Decimal("67.23"))

    def test_zero_weights_and_part_cents_are_refused(self):
        with self.assertRaises(ValueError):
            model.split_cents(Decimal("1.00"), [0, 0])
        with self.assertRaises(ValueError):
            model.split_cents(Decimal("1.005"), [1])


class AllocationTest(TempDirCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="sales_margin_alloc_")
        cls.run_ = BuildRun(cls._tmp)
        cls.oct = cls.run_.month("2026-10")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def doc(self, doc_no):
        for order in self.oct["orders"]:
            for d in order["documents"]:
                if d["doc_no"] == doc_no:
                    return d
        raise AssertionError(doc_no)

    def products(self, doc_no):
        return {p[0]: p for p in self.doc(doc_no)["products"]}

    def test_build_succeeds(self):
        self.assertEqual(self.run_.proc.returncode, 0, self.run_.proc.stdout + self.run_.proc.stderr)

    def test_three_item_order_shares_deductions_in_equal_percentage(self):
        p = self.products("IV-2610-0001")
        # [code, description, qty, gross, cost, discount share, fee share, late fee share]
        self.assertEqual(p["ZP001"][3:7], [100.0, 40.0, -25.0, -10.01])
        self.assertEqual(p["ZP002"][3:7], [20.0, 5.0, -5.0, -2.0])
        self.assertEqual(p["ZP003"][3:7], [80.0, 30.5, -20.0, -8.0])
        # Every item gives up the same 25% of its price; only its cost differs.
        for code in p:
            self.assertAlmostEqual(-p[code][5] / p[code][3], 0.25)

    def test_item_margins_use_net_sale_as_denominator(self):
        item = next(i for i in self.oct["items"] if i["platform"] == "Shopee" and i["item_code"] == "ZP003")
        # gross 80, discount -20 -> net 60; cost 30.5 -> net profit 29.5; fee -8 -> 21.5
        self.assertEqual((item["net_sale"], item["net_profit"], item["profit_after_fees"]), (60.0, 29.5, 21.5))
        self.assertEqual(item["net_margin"], round(29.5 / 60, 6))
        self.assertEqual(item["margin_after_fees"], round(21.5 / 60, 6))

    def test_credit_note_allocates_inside_itself(self):
        p = self.products("CN-2610-0101")
        # Return of 120.00: the reversed voucher (+12) and fees (+12) go back to the returned item.
        self.assertEqual(p["ZP001"][3:7], [-120.0, -48.0, 12.0, 12.0])

    def test_giveaway_keeps_its_cost_and_takes_no_share(self):
        p = self.products("IV-2610-0101")
        self.assertEqual(p["ZP004"][3:7], [0.0, 3.0, 0.0, 0.0])
        self.assertEqual(p["ZP001"][3:7], [120.0, 48.0, -12.0, -12.0])
        self.assertEqual([g["item_code"] for g in self.oct["issues"]["giveaways"]], ["ZP004"])

    def test_fee_only_document_goes_to_the_earlier_invoice(self):
        p = self.products("IV-2610-0104")
        self.assertEqual(p["ZP001"][5:8], [0.0, -11.0, -3.0])
        self.assertEqual(self.doc("IV-2610-0105")["note"], "deductions shared over IV-2610-0104")
        self.assertEqual(self.oct["issues"]["late_deductions"][0]["doc_no"], "IV-2610-0105")

    def test_an_order_takes_its_marketplace_number_from_any_of_its_documents(self):
        header, rows = self.fixture_rows()
        invoice = [r for r in rows if r["doc_no"] == "IV-2610-0001"]
        socks = next(r for r in invoice if r["item_code"] == "ZP002")
        # A credit note of the same day, from another stock location, typed without the number. CN- sorts before IV-.
        note = dict(socks, doc_type="CN", doc_no="CN-2610-0099", mp_order_id="", qty="-1", subtotal="-10.00", cost="-2.50",
                    location="FAKE-LOC-MG")
        run = self.ok(lines=(self.write_lines("lines.csv", header, [note] + rows),))
        (order,) = [o for o in run.month("2026-10")["orders"] if o["order_id"] == "5001"]
        self.assertEqual([d["doc_no"] for d in order["documents"]], ["CN-2610-0099", "IV-2610-0001"])
        self.assertEqual(order["mp_order_id"], "261001ZZTEST01")

    def test_fee_only_document_without_invoice_is_unallocated(self):
        self.assertEqual(self.oct["unallocated"], {"Lazada": {"discounts": 0.0, "fees": -1.5, "documents": 1}})
        self.assertEqual(self.oct["issues"]["unallocated"][0]["doc_no"], "IV-2610-0106")

    def test_mixed_sign_document_uses_absolute_weights(self):
        p = self.products("IV-2610-0107")
        self.assertEqual(p["ZP001"][5:7], [-4.0, -2.4])
        self.assertEqual(p["ZP002"][5:7], [-1.0, -0.6])
        self.assertEqual([m["doc_no"] for m in self.oct["issues"]["mixed_sign"]], ["IV-2610-0107"])

    def test_items_plus_unallocated_add_up_to_the_platform(self):
        for platform in ("Shopee", "Lazada"):
            items = [i for i in self.oct["items"] if i["platform"] == platform]
            fig = self.oct["platforms"][platform]
            un = self.oct["unallocated"].get(platform, {"discounts": 0, "fees": 0})
            self.assertAlmostEqual(sum(i["net_sale"] for i in items) + un["discounts"], fig["sales"], places=2)
            self.assertAlmostEqual(sum(i["cost"] for i in items), fig["cost"], places=2)
            self.assertAlmostEqual(sum(i["fees"] for i in items) + un["fees"], fig["fees"], places=2)

    def test_every_margin_row_carries_its_channel(self):
        # Later views (Shopify, MG, JBM, mixes) are filters on this field, not rebuilds.
        for rows in (self.oct["items"], self.oct["brands"], self.oct["orders"]):
            self.assertEqual({r["channel"] for r in rows}, {"marketplace"})

    def test_brands_come_from_the_items_autocount_brand(self):
        brands = {(b["platform"], b["brand"], b["brand_source"]) for b in self.oct["brands"]}
        self.assertIn(("Shopee", "ZZ", "item_brand"), brands)
        self.assertIn(("Shopee", "YY", "item_brand"), brands)


class PlatformFiguresTest(TempDirCase):
    def test_october_platform_figures(self):
        run = self.ok()
        oct_ = run.month("2026-10")
        shopee, lazada = oct_["platforms"]["Shopee"], oct_["platforms"]["Lazada"]
        self.assertEqual((shopee["orders"], shopee["sales"], shopee["cost"], shopee["fees"],
                          shopee["profit_after_fees"]), (3, 150.0, 75.5, -20.01, 54.49))
        self.assertEqual((lazada["orders"], lazada["sales"], lazada["cost"], lazada["fees"],
                          lazada["profit_after_fees"]), (5, 215.0, 89.5, -20.3, 105.2))
        self.assertEqual(shopee["no_fee_orders"], {"count": 1, "value": 50.0, "pct_of_sales": 0.333333})
        self.assertEqual(oct_["whole"]["sales"], 365.0)
        self.assertEqual(oct_["whole"]["margin_after_fees"], round(159.69 / 365, 6))
        fees = {f["name"]: f for f in oct_["fee_items"]}
        self.assertEqual(fees["Commission Fee"]["by_platform"], {"Shopee": -12.34, "Lazada": -17.3})
        self.assertEqual(fees["Payment Fee"]["total"], -3.02)

    def test_month_comes_from_the_data(self):
        run = self.ok()
        self.assertEqual(run.result["months"], ["2026-10", "2026-11"])
        self.assertEqual([m["label"] for m in run.feed["months"]], ["Oct 2026", "Nov 2026"])


class WorkbookTest(TempDirCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="sales_margin_wb_")
        cls.run_ = BuildRun(cls._tmp)
        base = cls.run_.out / "finance" / "2026-10"
        cls.expenses = read_xlsx(base / "Mkp Expenses Oct 26 - with platform.xlsx")
        cls.margin = read_xlsx(base / "Mkp Margin Oct 26 - with totals.xlsx")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_tabs_and_headers(self):
        self.assertEqual(list(self.expenses), ["Expense Summary", "Sheet"])
        self.assertEqual(list(self.margin), ["Summary", "Sheet"])
        header = sheet_rows(self.expenses["Sheet"])[0]
        self.assertEqual(header, ["Order ID", "Item Description", "Date", "Doc. No.", "UDF_Master_Mp Order Id",
                                  "Company Name", "Local SubTotal", "Local Profit", "Profit Margin (%)",
                                  "Local Total Cost", "Platform", "Expense Type"])

    def test_report_layout_rebuilds_group_blanks_and_sub_totals(self):
        rows = sheet_rows(self.expenses["Sheet"])
        labels = [(r[0], r[1], r[2]) for r in rows]
        # Same item on two documents of one date: a date total in column C, no item total.
        self.assertIn((None, None, "2/10/2026 Total"), labels)
        self.assertNotIn((None, "ZZ_000001_Test Jacket Total", None), labels[:20])
        # Same item on two dates: an item total in column B.
        self.assertIn((None, "ZZ_000002_Test Socks Total", None), labels)
        self.assertIn((None, "Commission Fee Total", None), labels)
        # Every order closes with "<id> Total" in A and B, Grand Total last.
        for oid in ("5001", "5002", "5003", "6001", "6002", "6003", "6004", "6005", "6006"):
            self.assertIn((f"{oid} Total", f"{oid} Total", None), labels)
        self.assertEqual(rows[-1][0], "Grand Total")
        self.assertEqual(rows[-1][10], "Shopee & Lazada")
        # Order ID only on the order's first row; items in case-insensitive order.
        first = [r for r in rows if r[3] == "IV-2610-0001"]
        self.assertEqual(first[0][0], "5001")
        self.assertTrue(all(r[0] is None for r in first[1:]))
        self.assertEqual([r[1] for r in first][:2], ["Bundle", "Commission Fee"])

    def test_grand_total_ties_and_fee_lines_marked(self):
        rows = sheet_rows(self.expenses["Sheet"])
        detail = [r for r in rows[1:] if r[11] not in ("Total row",)]
        self.assertAlmostEqual(sum(r[6] for r in detail), rows[-1][6], places=6)
        self.assertAlmostEqual(rows[-1][6], 365.0 - 40.31, places=6)
        fee_types = {r[11] for r in detail} - {"Sales (in margin file)"}
        self.assertEqual(fee_types, {"Commission Fee", "Service Fee", "Transaction Fee", "Shipping Fee Rebate",
                                     "Payment Fee"})
        margin_rows = sheet_rows(self.margin["Sheet"])
        self.assertFalse({r[1] for r in margin_rows} & fee_types, "the margin view has no fee lines")

    def test_expense_summary_is_the_finance_formula_version(self):
        s = self.expenses["Expense Summary"]
        self.assertEqual(s["A1"], "Marketplace expenses summary - Oct 2026")
        names = [s[f"A{r}"] for r in range(5, 10)]
        self.assertEqual(names, ["Commission Fee", "Service Fee", "Transaction Fee", "Payment Fee",
                                 "Shipping Fee Rebate"], "sorted by total, most negative first")
        last = len(sheet_rows(self.expenses["Sheet"]))
        self.assertEqual(s["B5"], (f'=SUMIFS(Sheet!$G$2:$G${last},Sheet!$L$2:$L${last},$A5,'
                                   f'Sheet!$K$2:$K${last},"Shopee")', -12.34))
        self.assertEqual(s["A10"], "Total expenses (net)")
        self.assertEqual(s["B10"][1], -20.01)
        self.assertEqual(s["A14"], "Sales - Local SubTotal (from Mkp Margin Oct 26)")
        self.assertEqual((s["B14"], s["C14"]), (150.0, 215.0))
        self.assertEqual((s["B15"], s["C15"]), (74.5, 125.5))
        # Profit after fees is an independent sum of the order Total rows (cross-check).
        self.assertEqual(s["B19"][0], f'=SUMIFS(Sheet!$H$2:$H${last},Sheet!$A$2:$A${last},"* Total",'
                                      f'Sheet!$K$2:$K${last},"Shopee")')
        self.assertEqual((s["B19"][1], s["C19"][1]), (54.49, 105.2))
        self.assertEqual(s["A21"], "Check: profit before fees + expenses - profit after fees (should be 0)")
        self.assertEqual((s["B21"][1], s["C21"][1], s["D21"][1]), (0.0, 0.0, 0.0))
        self.assertAlmostEqual(s["D20"][1], 159.69 / 365)

    def test_margin_summary_counts_orders_and_checks_grand_total(self):
        s = self.margin["Summary"]
        self.assertEqual(s["A1"], "Marketplace margin summary - Oct 2026")
        self.assertEqual((s["B4"][1], s["B5"][1], s["B6"][1]), (3, 5, 8))
        self.assertEqual((s["C4"][1], s["C5"][1], s["E6"][1]), (150.0, 215.0, 200.0))
        self.assertEqual([s["C7"][1], s["D7"][1], s["E7"][1]], [0, 0, 0])

    def test_workbooks_are_byte_stable(self):
        other = BuildRun(Path(self._tmp) / "again")
        a = (self.run_.out / "finance" / "2026-10" / "Mkp Expenses Oct 26 - with platform.xlsx").read_bytes()
        b = (other.out / "finance" / "2026-10" / "Mkp Expenses Oct 26 - with platform.xlsx").read_bytes()
        self.assertEqual(a, b)


class HardErrorTest(TempDirCase):
    def assert_fails(self, run, failure_class):
        self.assertEqual(run.proc.returncode, 2, run.proc.stdout + run.proc.stderr)
        self.assertEqual(run.result["status"], "failed")
        self.assertEqual(run.result["failure_class"], failure_class, run.result)

    def test_renamed_column_stops(self):
        header, rows = self.fixture_rows()
        header = ["SubTotal" if h == "subtotal" else h for h in header]
        rows = [{("SubTotal" if k == "subtotal" else k): v for k, v in r.items()} for r in rows]
        self.assert_fails(self.build(lines=[self.write_lines("renamed.csv", header, rows)]), "line_columns")

    def test_unknown_fee_item_on_a_document_without_products_stops(self):
        # A fee-group item that is not a listed fee and has no product line to share over (a new
        # charge on its own document) must never pass as a product or a deduction: stop.
        header, rows = self.fixture_rows()
        rows.append(dict(rows[0], doc_no="IV-2610-0999", order_id="5999", mp_order_id="261001ZZTEST99",
                         item_code="ZF099", item_description="New Platform Levy", item_group="FAKE-FEE-GROUP",
                         subtotal="-1.00", cost="0"))
        self.assert_fails(self.build(lines=[self.write_lines("newfee.csv", header, rows)]), "unknown_fee_item")

    def test_fee_with_cost_stops(self):
        header, rows = self.fixture_rows()
        rows = [dict(r, cost="1.00") if r["item_code"] == "ZF002" else r for r in rows]
        self.assert_fails(self.build(lines=[self.write_lines("feecost.csv", header, rows)]), "fee_with_cost")

    def test_document_header_mismatch_stops(self):
        header, rows = self.fixture_rows()
        rows[1] = dict(rows[1], order_id="9999")
        self.assert_fails(self.build(lines=[self.write_lines("mismatch.csv", header, rows)]),
                          "document_header_mismatch")

    def test_bad_number_stops(self):
        header, rows = self.fixture_rows()
        rows[0] = dict(rows[0], subtotal="12,00")
        self.assert_fails(self.build(lines=[self.write_lines("bad.csv", header, rows)]), "line_value")

    def test_double_counted_store_receipt_stops(self):
        header, rows = self.fixture_rows()
        header = header + ["source_ref"]
        rows = [dict(r, source_ref="") for r in rows]
        rows.append(dict(rows[-1], doc_type="CS", doc_no="CS-0001", source_ref="POS-0001", location="FAKE-LOC-MG"))
        self.assert_fails(self.build(lines=[self.write_lines("dup.csv", header, rows)]), "double_count")

    def test_line_without_a_channel_stops_when_there_is_no_rest_view(self):
        def no_rest(raw):
            raw.update(views=[v for v in raw["views"] if v.get("match") != "rest"])
            raw.pop("customer_groups")  # it splits the rest view, which is gone here
        self.assert_fails(self.build(settings=self.settings_with(no_rest)), "view_unmatched")

    def test_view_with_no_source_cannot_carry_a_filter(self):
        def bad(raw):
            jbm = next(v for v in raw["views"] if v["name"] == "jbm_pos")
            jbm.clear()
            jbm.update(name="jbm_pos", label="JBM store (till)", match="none", locations=["FAKE-LOC-JBM"])
            raw["weekly_report_views"].remove("jbm_pos")
        self.assert_fails(self.build(settings=self.settings_with(bad)), "settings")

    def test_part_cent_subtotal_stops(self):
        header, rows = self.fixture_rows()
        rows[0] = dict(rows[0], subtotal="100.005")
        self.assert_fails(self.build(lines=[self.write_lines("cents.csv", header, rows)]), "line_value")

    def test_last_modified_with_a_time_zone_stops(self):
        header, rows = self.fixture_rows()
        rows[0] = dict(rows[0], last_modified="2026-10-05T10:00:00+08:00")
        self.assert_fails(self.build(lines=[self.write_lines("tz.csv", header, rows)]), "line_value")

    def test_previous_feed_that_is_not_an_object_stops(self):
        self.assert_fails(self.build("--previous-feed", self.write("prev.json", "[]")), "previous_feed")

    def test_credit_note_with_positive_products_stops(self):
        # The extract must store credit notes negative; a positive one means the sign was missed.
        header, rows = self.fixture_rows()
        rows = [dict(r, subtotal=r["subtotal"].lstrip("-"), cost=r["cost"].lstrip("-"))
                if r["doc_no"] == "CN-2610-0101" and r["item_code"] == "ZP001" else r for r in rows]
        self.assert_fails(self.build(lines=[self.write_lines("cn.csv", header, rows)]), "credit_note_sign")

    def test_unknown_settings_key_stops(self):
        path = self.settings_with(lambda raw: raw.update(fee_codes=["typo"]))
        self.assert_fails(self.build(settings=path), "settings")

    def test_marketplace_document_without_order_id_stops(self):
        header, rows = self.fixture_rows()
        rows = [dict(r, order_id="") if r["doc_no"] == "IV-2610-0102" else r for r in rows]
        self.assert_fails(self.build(lines=[self.write_lines("noorder.csv", header, rows)]), "missing_order_id")


class FinalRuleTest(TempDirCase):
    PENDING_HEADER = "OrderNo,OrderDate,Status,PostedAt,Remark,Amount\n"

    def status(self, run, month, platform):
        return run.month(month)["status"][platform]

    def test_without_unicart_status_lazada_waits_for_the_resave_window(self):
        run = self.ok()
        st = self.status(run, "2026-10", "Lazada")
        self.assertEqual((st["state"], st["reason"]), ("provisional", "Provisional: Lazada re-save window until 5 Dec"))
        held = run.month("2026-10")["held_orders"]["Lazada"]
        self.assertFalse(held["stored"])
        self.assertEqual(held["text"], "Lazada reconciliation status not available; month final by re-save "
                                       "window (5 Dec)")
        # The old invoice with no fees (47 days) is an accepted exception, not a blocker.
        self.assertEqual(st["checks"]["accepted_exceptions"], 1)
        self.assertEqual(st["checks"]["no_fee_orders_waiting"], 0)

    def test_lazada_turns_final_after_the_window(self):
        run = self.ok(as_of="2026-12-06T09:00:00")
        st = self.status(run, "2026-10", "Lazada")
        self.assertEqual(st["state"], "final", st)
        self.assertEqual(st["final_since"], "2026-12-06")

    def test_unicart_pending_order_holds_the_month(self):
        pending = self.write("p.csv", self.PENDING_HEADER
                             + "17ZZTEST6999,2026-10-30,,,Lazada payment reconciliation data (fees and charg,25.00\n"
                             + "17ZZTEST6003,2026-10-28,Posted,2026-11-27T10:00:00,,60.00\n")
        run = self.ok("--pending-orders", pending)
        st = self.status(run, "2026-10", "Lazada")
        self.assertEqual(st["reasons"], ["Provisional: 1 Lazada orders awaiting reconciliation"])
        held = run.month("2026-10")["held_orders"]["Lazada"]
        self.assertEqual((held["stored"], held["count"], held["value"]), (True, 1, None))
        self.assertEqual(held["text"], "1 Lazada orders awaiting reconciliation (value not available)")
        self.assertEqual(held["orders"][0]["days_pending"], 32)
        held_csv = (run.out / "sales" / "marketplace_held_orders.csv").read_text(encoding="utf-8")
        self.assertIn("17ZZTEST6999,2026-10-30,32,", held_csv)

    def test_unicart_all_posted_makes_the_month_final_early(self):
        # Stored status and nothing pending: Final on 1 Dec, before the 5 Dec fallback window.
        # IV-2610-0103 is young (re-save due 2 Dec) but Unicart+ posted it before AutoCount's last save.
        pending = self.write("p.csv", self.PENDING_HEADER + "17ZZTEST6003,2026-10-28,Posted,2026-11-27T10:00:00,,\n")
        run = self.ok("--pending-orders", pending)
        self.assertEqual(self.status(run, "2026-10", "Lazada")["state"], "final")

    def test_young_invoice_not_yet_posted_holds_the_month(self):
        pending = self.write("p.csv", self.PENDING_HEADER + "17ZZTEST6003,2026-10-28,Posted,2026-11-28T10:00:00,,\n")
        run = self.ok("--pending-orders", pending)
        self.assertEqual(self.status(run, "2026-10", "Lazada")["reasons"],
                         ["Provisional: Lazada re-save window until 2 Dec"])

    def test_pending_order_is_never_an_accepted_exception(self):
        pending = self.write("p.csv", self.PENDING_HEADER
                             + "17ZZTEST6002,2026-10-15,,,Lazada payment reconciliation data (fees,30.00\n")
        run = self.ok("--pending-orders", pending, as_of="2026-12-06T09:00:00")
        st = self.status(run, "2026-10", "Lazada")
        self.assertIn("Provisional: 1 Lazada orders (S$30.00) have no fees yet", st["reasons"])

    def test_held_order_value_needs_a_known_tax_basis(self):
        path = self.settings_with(lambda raw: raw["pending_orders"].update(amount_basis="ex-GST"))
        pending = self.write("p.csv", self.PENDING_HEADER
                             + "17ZZTEST6999,2026-10-30,,,Lazada payment reconciliation data,25.00\n")
        run = self.ok("--pending-orders", pending, settings=path)
        held = run.month("2026-10")["held_orders"]["Lazada"]
        self.assertEqual(held["text"], "1 Lazada orders awaiting reconciliation (S$25.00 ex-GST)")

    def test_shopee_waits_for_the_tenth_and_for_stable_documents(self):
        run = self.ok()
        self.assertEqual(self.status(run, "2026-10", "Shopee")["state"], "final")
        st = self.status(run, "2026-11", "Shopee")
        self.assertEqual(st["reasons"], ["Provisional: Shopee final from 10 Dec",
                                         "Provisional: 1 Shopee documents changed in the last 3 days"])

    def test_final_month_stays_final_and_a_change_shows_as_restated(self):
        first = self.ok(as_of="2026-12-06T09:00:00")
        feed_copy = self.write("prev.json", (first.out / "finance" / "sales_margin_feed.json").read_text(encoding="utf-8"))
        header, rows = self.fixture_rows()
        # AutoCount re-costs an October invoice on 6 Dec: on its own data the month would now be
        # Provisional (a document changed in the last 3 days), so only the previous feed keeps it Final.
        rows = [dict(r, cost="41.00", last_modified="2026-12-06T12:00:00")
                if r["doc_no"] == "IV-2610-0104" and r["item_code"] == "ZP001"
                else dict(r, last_modified="2026-12-06T12:00:00") if r["doc_no"] == "IV-2610-0104" else r
                for r in rows]
        changed = self.write_lines("restated.csv", header, rows)
        shutil.rmtree(first.out)
        alone = self.ok(lines=[changed], as_of="2026-12-07T09:00:00")
        self.assertEqual(alone.month("2026-10")["status"]["Lazada"]["state"], "provisional",
                         "without the previous feed the changed month is provisional")
        shutil.rmtree(alone.out)
        second = self.ok("--previous-feed", feed_copy, lines=[changed], as_of="2026-12-07T09:00:00")
        st = second.month("2026-10")["status"]["Lazada"]
        self.assertEqual((st["state"], st["final_since"]), ("final", "2026-12-06"))
        self.assertEqual((st["reason"], st["reasons"]), ("Final", []), "no provisional text under Final")
        self.assertEqual(len(st["restated"]), 1)
        self.assertEqual(st["restated"][0]["detected_at"], "2026-12-07T09:00:00")
        feed_copy2 = self.write("prev2.json", (second.out / "finance" / "sales_margin_feed.json").read_text(encoding="utf-8"))
        third = self.ok("--previous-feed", feed_copy2, lines=[changed], as_of="2026-12-08T09:00:00")
        self.assertEqual(len(third.month("2026-10")["status"]["Lazada"]["restated"]), 1, "no new change, no new entry")


class ReReadWindowTest(TempDirCase):
    def october(self, change):
        header, rows = self.fixture_rows()
        return self.write_lines("reread.csv", header, change([r for r in rows if r["doc_date"].startswith("2026-10")]))

    def test_newest_file_holds_the_whole_month(self):
        def add_fee(rows):
            first = next(r for r in rows if r["doc_no"] == "IV-2610-0102")
            return rows + [dict(first, item_code="ZF001", item_description="Commission Fee",
                                item_group="FAKE-FEE-GROUP", qty="1", subtotal="-2.40", cost="0")]
        run = self.ok(lines=[LINES, self.october(add_fee)])
        lazada = run.month("2026-10")["platforms"]["Lazada"]
        self.assertEqual((lazada["fees"], lazada["no_fee_orders"]["count"], lazada["sales"]), (-22.7, 0, 215.0))
        self.assertEqual(run.month("2026-11")["platforms"]["Lazada"]["sales"], 20.0, "November from the older file")

    def test_document_cancelled_after_an_earlier_read_drops_out(self):
        # The extract reads Cancelled = 'F' only: a cancelled invoice is simply absent from the re-read.
        run = self.ok(lines=[LINES, self.october(lambda rows: [r for r in rows if r["doc_no"] != "IV-2610-0102"])])
        lazada = run.month("2026-10")["platforms"]["Lazada"]
        self.assertEqual((lazada["sales"], lazada["documents"]), (185.0, 7))


class SalesFilesTest(TempDirCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="sales_margin_sales_")
        cls.run_ = BuildRun(cls._tmp)
        cls.sales = cls.run_.out / "sales"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_weekly_store_figures(self):
        week = self.run_.feed["stores"]["weeks"][0]
        self.assertEqual((week["week_start"], week["week_end"]), ("2026-11-23", "2026-11-29"))
        mg = week["views"]["mg_pos"]
        # 90 + 18 + 70 - 9 (return); two sale receipts (108 and 70), one return receipt.
        self.assertEqual((mg["sales"], mg["documents"], mg["returns_documents"], mg["units"], mg["average_basket"]),
                         (169.0, 2, 1, 3.0, 89.0))
        self.assertEqual(week["views"]["jbm_pos"]["sales"], 0.0, "no JBM till receipt in the fixture")
        self.assertEqual(week["views"]["shopify"]["sales"], 95.0)
        self.assertEqual(self.run_.feed["stores"]["weeks"][1]["views"]["mg_pos"]["sales"], 90.0)

    def test_marketplace_store_sales_match_the_finance_sales(self):
        # Fees are deductions, not sales: the Stores figures equal the workbook sales (net of vouchers).
        months = {m["month"]: m["views"]["marketplace"] for m in self.run_.feed["stores"]["months"]}
        self.assertEqual(months["2026-10"]["sales"], self.run_.month("2026-10")["whole"]["sales"])
        self.assertEqual(months["2026-10"]["sales"], 365.0)
        self.assertEqual(months["2026-11"]["sales"], 120.0)

    def test_weekly_workbook_has_no_cost(self):
        name = self.run_.feed["stores"]["weekly_file"]
        self.assertEqual(name, "store_sales_week_ending_2026-11-29.xlsx")
        cells = read_xlsx(self.sales / name)["Summary"]
        texts = " ".join(str(v) for v in cells.values()).lower()
        self.assertNotIn("cost", texts.replace("no cost", ""))
        rows = sheet_rows(cells, width=10)
        mg = next(r for r in rows if r[0] == "MG store (till)")
        self.assertEqual(mg[1:8], [169.0, 2.0, 1.0, 3.0, 89.0, 90.0, ((169 - 90) / 90)])
        self.assertEqual(mg[8:], ["n/a", "n/a"], "no data a year back")

    def test_sales_csvs_carry_no_cost_and_list_the_priority_location_first(self):
        files = sorted(p.name for p in self.sales.iterdir())
        self.assertIn("sales_lines_2026-11.csv", files)
        for name in files:
            if name.endswith(".csv"):
                header = (self.sales / name).read_text(encoding="utf-8").splitlines()[0]
                self.assertNotIn("cost", header)
        with open(self.sales / "sales_lines_2026-11.csv", newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(rows[0]["location"], "FAKE-LOC-MKT")
        views = {r["doc_no"]: r["channel"] for r in rows}
        self.assertEqual((views["POS-0001"], views["IV-2611-0201"], views["IV-2611-0301"], views["IV-2611-0401"]),
                         ("mg_pos", "other", "shopify", "other"))
        with open(self.sales / "marketplace_deductions_2026-10.csv", newline="", encoding="utf-8") as fh:
            ded = list(csv.DictReader(fh))
        self.assertEqual({r["kind"] for r in ded}, {"discount", "fee"})
        self.assertEqual({r["channel"] for r in ded}, {"marketplace"})
        self.assertAlmostEqual(sum(float(r["amount"]) for r in ded if r["kind"] == "fee"), -40.31)

    def test_jbm_till_receipts_on_the_marketplace_location(self):
        # The JBM till posts as its own outlet and sells from the marketplace stock location (owner,
        # 1 Dec 2026). Its receipt lands in jbm_pos only: not in the marketplace view (invoices and
        # credit notes only), and the marketplace-location overlay shows it as its own channel.
        tmp = tempfile.mkdtemp(prefix="sales_margin_jbm_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        with LINES.open(encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            header, rows = reader.fieldnames, list(reader)
        till = next(r for r in rows if r["doc_type"] == "POS")
        rows.append(dict(till, doc_no="POS-JBM-0001", doc_date="2026-11-27", location="FAKE-LOC-MKT",
                         outlet="FAKE-OUTLET-JBM", qty="1", subtotal="55.00", cost="20.00",
                         last_modified="2026-11-27T15:00:00"))
        path = Path(tmp) / "lines.csv"
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=header)
            writer.writeheader()
            writer.writerows(rows)
        run = BuildRun(tmp, lines=(path,))
        self.assertEqual(run.proc.returncode, 0, run.proc.stdout)
        week = run.feed["stores"]["weeks"][0]["views"]
        self.assertEqual((week["jbm_pos"]["sales"], week["jbm_pos"]["documents"]), (55.0, 1))
        self.assertEqual(week["mg_pos"]["sales"], self.run_.feed["stores"]["weeks"][0]["views"]["mg_pos"]["sales"])
        self.assertEqual(week["marketplace"], self.run_.feed["stores"]["weeks"][0]["views"]["marketplace"])
        nov = next(m for m in run.feed["months"] if m["month"] == "2026-11")
        self.assertEqual(nov["whole"], self.run_.month("2026-11")["whole"], "marketplace figures unchanged")
        with open(run.out / "sales" / "sales_lines_2026-11.csv", newline="", encoding="utf-8") as fh:
            channels = {r["doc_no"]: r["channel"] for r in csv.DictReader(fh)}
        self.assertEqual(channels["POS-JBM-0001"], "jbm_pos")
        overlay = next(m for m in run.feed["location_views"][0]["months"] if m["month"] == "2026-11")
        self.assertEqual(overlay["by_channel"]["jbm_pos"]["sales"], 55.0)
        cells = read_xlsx(run.out / "sales" / run.feed["stores"]["weekly_file"])["Summary"]
        self.assertIn("JBM store (till)", cells.values())

    def test_location_overlay_view(self):
        view = self.run_.feed["location_views"][0]
        self.assertEqual(view["name"], "marketplace_location")
        oct_ = next(m for m in view["months"] if m["month"] == "2026-10")
        self.assertEqual(oct_["by_channel"]["marketplace"]["sales"], 365.0)
        self.assertEqual(oct_["by_channel"]["marketplace"]["fees"], -40.31)


class AdjustmentLinesTest(TempDirCase):
    """Discount and adjustment lines outside the marketplace (VM dry run, 1 Dec 2026; Controller ruling).

    A discount or adjustment line, on any channel, is a non-product line of its own document: it is
    shared pro rata over that document's product lines and never counts as an item sale. Named
    codes come from settings (`discount_item_codes`); a fee-group item that is not listed is
    treated the same way, with a warning naming it, when its document has product lines.
    """

    def extended(self):
        header, rows = self.fixture_rows()
        shopify = next(r for r in rows if r["doc_no"] == "IV-2611-0301")
        wholesale = next(r for r in rows if r["doc_no"] == "IV-2611-0401")
        market = next(r for r in rows if r["doc_no"] == "IV-2610-0001")
        rows += [
            # Shopify invoice: a second product and a named adjustment code in the fee group.
            dict(shopify, item_code="ZP002", item_description="ZZ_000002_Test Socks", qty="1", subtotal="25.00",
                 cost="5.00"),
            dict(shopify, item_code="ZA003", item_description="Adjustment", item_group="FAKE-FEE-GROUP", qty="1",
                 subtotal="-12.00", cost="0"),
            # Wholesale invoice: a trade discount line with no item code (the extract's placeholder).
            dict(wholesale, item_code="NO-ITEM-CODE", item_description="Line without an item code", item_group="",
                 qty="0", subtotal="-24.00", cost="0"),
            # Marketplace invoice: a fee-group item nobody listed, on a document with products.
            dict(market, item_code="ZF099", item_description="New Platform Levy", item_group="FAKE-FEE-GROUP",
                 qty="1", subtotal="-1.00", cost="0"),
        ]
        return self.write_lines("adjust.csv", header, rows)

    def sales_rows(self, run, month):
        with open(run.out / "sales" / f"sales_lines_{month}.csv", newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def test_adjustments_are_shared_over_their_document_on_any_channel(self):
        run = self.ok(lines=[self.extended()])
        rows = {(r["doc_no"], r["item_code"]): r for r in self.sales_rows(run, "2026-11")}
        # Shopify: -12.00 over 95.00 and 25.00 -> -9.50 and -2.50; the adjustment line itself nets to 0.
        expect = {("IV-2611-0301", "ZP001"): ("product", "-9.50", "85.50"),
                  ("IV-2611-0301", "ZP002"): ("product", "-2.50", "22.50"),
                  ("IV-2611-0301", "ZA003"): ("discount", "12.00", "0.00"),
                  ("IV-2611-0401", "ZP001"): ("product", "-24.00", "36.00"),
                  ("IV-2611-0401", "NO-ITEM-CODE"): ("discount", "24.00", "0.00")}
        for key, (kind, allocated, net) in expect.items():
            row = rows[key]
            self.assertEqual((row["kind"], row["allocated_discount"], row["net_subtotal"]), (kind, allocated, net), key)
        for doc in ("IV-2611-0301", "IV-2611-0401"):
            doc_rows = [r for r in rows.values() if r["doc_no"] == doc]
            self.assertEqual(sum(Decimal(r["allocated_discount"]) for r in doc_rows), 0, doc)
            self.assertEqual(sum(Decimal(r["net_subtotal"]) for r in doc_rows),
                             sum(Decimal(r["subtotal"]) for r in doc_rows), doc)
        # Store figures: the channel total keeps the adjustment; items show their net sales and
        # the adjustment is never an item.
        week = run.feed["stores"]["weeks"][0]["views"]["shopify"]
        self.assertEqual(week["sales"], 108.0)
        self.assertEqual([(i["item_code"], i["sales"]) for i in week["top_items"]], [("ZP001", 85.5), ("ZP002", 22.5)])
        self.assertEqual(week["units"], 2.0)

    def test_unlisted_fee_group_item_with_products_is_shared_and_named_in_the_warnings(self):
        run = self.ok(lines=[self.extended()])
        self.assertTrue(any("ZF099" in w for w in run.result["warnings"]), run.result["warnings"])
        self.assertFalse(any("ZA003" in w for w in run.result["warnings"]), "a listed code is not a warning")
        oct_ = run.month("2026-10")
        base = BuildRun(Path(self.tmp) / "base").month("2026-10")
        self.assertEqual(oct_["platforms"]["Shopee"]["discounts"], base["platforms"]["Shopee"]["discounts"] - 1.0)
        self.assertEqual(oct_["platforms"]["Shopee"]["fees"], base["platforms"]["Shopee"]["fees"])
        rows = {(r["doc_no"], r["item_code"]): r for r in self.sales_rows(run, "2026-10")}
        self.assertEqual(rows[("IV-2610-0001", "ZF099")]["kind"], "discount")

    def test_fee_lines_carry_no_net_sale(self):
        run = self.ok(lines=[self.extended()])
        fees = [r for r in self.sales_rows(run, "2026-10") if r["kind"] == "fee"]
        self.assertTrue(fees)
        self.assertTrue(all((r["allocated_discount"], r["net_subtotal"]) == ("", "") for r in fees))

    def test_share_discounts_edge_cases(self):
        def line(seq, doc, code, subtotal):
            row = {c: "" for c in model.LINE_COLUMNS}
            row.update(doc_type="IV", doc_no=doc, doc_date="2026-11-02", item_code=code, subtotal=subtotal)
            (parsed,) = model.parse_lines([row], list(model.LINE_COLUMNS), "t", start_seq=seq)
            return parsed
        lines = [line(0, "D1", "P", "0.00"), line(1, "D1", "V", "-5.00"),            # only a zero product
                 line(2, "D2", "P1", "30.00"), line(3, "D2", "P2", "-10.00"),        # mixed signs: abs weights
                 line(4, "D2", "V", "-8.00"), line(5, "D2", "F", "-3.00"),
                 line(6, "D3", "V", "-2.00")]                                         # no product at all
        kinds = {0: "product", 1: "discount", 2: "product", 3: "product", 4: "discount", 5: "fee", 6: "discount"}
        shares = model.share_discounts(lines, kinds)
        self.assertEqual(shares, {0: 0, 1: 0, 2: Decimal("-6.00"), 3: Decimal("-2.00"), 4: Decimal("8.00"), 6: 0})

    def test_discount_codes_must_not_also_be_fee_codes(self):
        path = self.settings_with(lambda raw: raw.update(discount_item_codes=["ZF001"]))
        run = self.build(settings=path)
        self.assertEqual((run.proc.returncode, run.result["failure_class"]), (2, "settings"), run.proc.stdout)


class MoneyRoundingTest(unittest.TestCase):
    def test_half_cents_round_up(self):
        import sales_margin_build as build
        self.assertEqual((build.money(Decimal("0.125")), build.money(Decimal("-0.125")), build.money(Decimal("2.675"))),
                         (0.13, -0.13, 2.68))


class XlsxWriterTest(TempDirCase):
    def test_round_trip_of_values_formulas_and_dates(self):
        wb = xlsx.Workbook()
        ws = wb.add_sheet("Data")
        ws.set(1, 1, "=not a formula")
        ws.set(1, 2, Decimal("1.50"))
        ws.set(1, 3, date(2026, 10, 1))
        ws.set(1, 4, xlsx.Formula("B1*2", 3.0), xlsx.Style(bold=True, number_format="0.00%"))
        ws.set(1, 5, "<&>")
        path = Path(self.tmp) / "t.xlsx"
        wb.save(path)
        cells = read_xlsx(path)["Data"]
        self.assertEqual(cells["A1"], "=not a formula", "text stays text")
        self.assertEqual(cells["B1"], 1.5)
        self.assertEqual(cells["C1"], 46296.0)
        self.assertEqual(cells["D1"], ("=B1*2", 3.0))
        self.assertEqual(cells["E1"], "<&>")

    def test_bad_values_are_refused(self):
        ws = xlsx.Workbook().add_sheet("S")
        with self.assertRaises(ValueError):
            xlsx.Sheet("bad/name")
        ws.set(1, 1, float("nan"))
        with self.assertRaises(ValueError):
            ws._xml(lambda style: 0)


class FeedShapeTest(TempDirCase):
    def test_feed_header_and_inputs(self):
        run = self.ok()
        feed = run.feed
        self.assertEqual((feed["schema"], feed["version"]), ("xb.ac2.sales_margin_feed", 1))
        self.assertEqual(feed["platforms"], ["Shopee", "Lazada"])
        self.assertEqual(feed["inputs"]["lines"][0]["name"], "sales_margin_lines.fake.fixture")
        self.assertEqual(feed["inputs"]["lines"][0]["rows"], 47)
        self.assertIsNone(feed["inputs"]["pending_orders"])
        self.assertIsNone(feed["inputs"]["item_brands"])
        self.assertEqual(feed["data_from"], "2026-10-01")
        text = (run.out / "finance" / "sales_margin_feed.json").read_text(encoding="utf-8")
        self.assertNotIn("NaN", text)
        self.assertEqual(run.result["previous_feed"], "not given")


class OverseasCostTest(TempDirCase):
    """#520 row 66: goods from overseas suppliers at the supplier's full price. Made-up amounts."""

    ADDED = {("IV-2610-0001", "ZP001"): "3.10", ("IV-2610-0104", "ZP001"): "2.25"}  # one Shopee, one Lazada

    def lines(self, name="added.csv", added=None, change=None):
        header, rows = self.fixture_rows()
        added = self.ADDED if added is None else added
        for r in rows:
            r["cost_added"] = added.get((r["doc_no"], r["item_code"]), "0.00")
            if change:
                change(r)
        return self.write_lines(name, header + ["cost_added"], rows)

    def plain(self):
        return self.settings_with(lambda raw: raw.pop("cost_note"))

    def loose(self, months, jumped=False):
        return self.write("loose.json", json.dumps({"estimates_jumped": jumped, "months": {
            m: {"not_followed": cost, "could_be_off": off} for m, (cost, off) in months.items()}}))

    def again(self, *extra, **kw):
        shutil.rmtree(Path(self.tmp) / "out", ignore_errors=True)
        return self.ok(*extra, **kw)

    def workbook_text(self, run, month):
        out = []
        for book in sorted((run.out / "finance" / month).glob("*.xlsx")):
            with zipfile.ZipFile(book) as parts:
                out.append("".join(parts.read(n).decode("utf-8") for n in parts.namelist()))
        return out

    # 16
    def test_the_first_night_moves_the_cost_everywhere_alike_and_restates_nothing(self):
        as_of = "2027-01-10T09:00:00"
        before = self.ok(as_of=as_of).feed
        previous = self.write("prev.json", json.dumps(before))
        run = self.again("--previous-feed", previous, lines=[self.lines()], as_of=as_of)
        month, old = run.month("2026-10"), next(m for m in before["months"] if m["month"] == "2026-10")

        def apart_from_cost(figures):
            return {k: v for k, v in figures.items() if not any(word in k for word in ("cost", "profit", "margin"))}
        for platform, more in (("Shopee", 3.10), ("Lazada", 2.25)):
            self.assertEqual(old["status"][platform]["state"], "final")
            self.assertEqual(month["status"][platform], old["status"][platform])  # no "restated"
            now, then = month["platforms"][platform], old["platforms"][platform]
            self.assertAlmostEqual(now["cost"] - then["cost"], more, places=6)
            self.assertAlmostEqual(then["profit_after_fees"] - now["profit_after_fees"], more, places=6)
            self.assertEqual(apart_from_cost(now), apart_from_cost(then))
            for table in ("items", "brands"):
                self.assertAlmostEqual(sum(i["cost"] for i in month[table] if i["platform"] == platform), now["cost"], places=2)
        cells = read_xlsx(run.out / "finance" / "2026-10" / month["workbooks"]["margin"])["Summary"]
        self.assertAlmostEqual(cells["D6"][1], month["whole"]["cost"], places=2)
        self.assertEqual(run.feed["cost_added"][0], {
            "month": "2026-10", "all_channels": 5.35, "platforms": {"Shopee": 3.1, "Lazada": 2.25}, "not_followed": 0.0,
            "points_at_most": 0.0})

    def test_a_change_in_autocounts_own_cost_of_a_final_month_still_shows_as_restated(self):
        as_of = "2027-01-10T09:00:00"
        previous = self.write("prev.json", json.dumps(self.ok(lines=[self.lines()], as_of=as_of).feed))

        def dearer(r):
            if (r["doc_no"], r["item_code"]) == ("IV-2610-0104", "ZP001"):
                r["cost"], r["cost_added"] = str(Decimal(r["cost"]) + 2), "0.25"
        run = self.again("--previous-feed", previous, lines=[self.lines(change=dearer)], as_of=as_of)
        self.assertEqual(len(run.month("2026-10")["status"]["Lazada"]["restated"]), 1)

    def test_customer_groups_carry_the_added_cost(self):
        rows = self.fixture_rows()[1]
        row = next(r for r in rows if r["doc_type"] == "IV" and Decimal(r["cost"])
                   and r["debtor_code"] not in ("FAKE-DEBTOR-SHOPEE", "FAKE-DEBTOR-LAZADA", "FAKE-DEBTOR-SHOPIFY"))

        def cost(run):
            entry = next(m for m in run.feed["customer_groups"]["months"] if m["month"] == row["doc_date"][:7])
            return sum(group["cost"] for group in entry["by_group"].values())
        before = cost(self.ok())
        after = cost(self.again(lines=[self.lines(added={(row["doc_no"], row["item_code"]): "1.75"})]))
        self.assertAlmostEqual(after - before, 1.75, places=6)

    # 17
    def test_the_note_gives_the_amounts_and_goes_when_nothing_is_added(self):
        settings = self.plain()
        november = next(r for r in self.fixture_rows()[1] if r["doc_date"].startswith("2026-11") and Decimal(r["cost"]) > 0)
        added = dict(self.ADDED)
        added[(november["doc_no"], november["item_code"])] = "1234.50"
        run = self.ok(lines=[self.lines(added=added)], settings=settings)
        self.assertEqual(run.feed["cost_note"], (
            "Goods from overseas suppliers are at the supplier's full price. AutoCount's own stock cost is lower, by S$1,234.50 in "
            "November 2026 and S$1,239.85 since October 2026, all channels."))
        texts = self.workbook_text(run, "2026-10")
        self.assertEqual(len(texts), 2)
        for text in texts:
            self.assertEqual(text.count("Local Total Cost is S$3.10 (Shopee) and S$2.25 (Lazada) above AutoCount's own, for goods "
                                        "from overseas suppliers."), 1)
        run = self.again(lines=[self.lines(added={})], settings=settings)
        self.assertNotIn("cost_note", run.feed)
        self.assertFalse(any("overseas suppliers" in t for m in ("2026-10", "2026-11") for t in self.workbook_text(run, m)))

    def sales(self, month):
        fees = set(json.loads(SETTINGS.read_text(encoding="utf-8"))["fee_item_codes"])
        return sum(Decimal(r["subtotal"]) for r in self.fixture_rows()[1]
                   if r["doc_date"].startswith(month) and r["item_code"] not in fees)

    def test_the_extra_sentence_comes_only_past_the_limit(self):
        settings, sales = self.plain(), self.sales("2026-11")
        for points, said in (("0.04", False), ("0.06", True)):
            off = str(sales * Decimal(points) / 100)
            run = self.again("--cost-not-followed", self.loose({"2026-10": ("9.99", "0"), "2026-11": ("88.80", off)}),
                             lines=[self.lines()], settings=settings)
            sentence = (" In November 2026, S$88.80 of cost could not be followed to a receipt, so its margin could be off by up to "
                        "0.06 points.")
            self.assertEqual(run.feed["cost_note"].endswith(sentence), said, points)
            self.assertEqual("could not be followed" in run.feed["cost_note"], said, points)
            self.assertAlmostEqual(run.feed["cost_added"][1]["points_at_most"], float(points), places=6)

    def test_two_months_past_the_limit_share_one_sentence(self):
        loose = self.loose({m: ("70.00", str(self.sales(m) / 100)) for m in ("2026-10", "2026-11")})
        run = self.ok("--cost-not-followed", loose, lines=[self.lines()], settings=self.plain())
        self.assertTrue(run.feed["cost_note"].endswith(
            " Some cost could not be followed to a receipt, so margins could be off by up to: Oct 2026 1.00 points (S$70.00), "
            "Nov 2026 1.00 points (S$70.00)."))
        self.assertLessEqual(len(run.feed["cost_note"]), 400)

    def test_a_long_run_of_months_past_the_limit_keeps_to_the_newest_that_fit(self):
        header, rows = self.fixture_rows()
        months = ["2026-%02d" % n for n in range(3, 12)]
        shop = next(r for r in rows if r["doc_type"] == "POS" and Decimal(r["subtotal"]) > 0)
        rows += [dict(shop, doc_no="POS-T-%s" % m, doc_date=m + "-05", last_modified="") for m in months]
        for r in rows:
            r["cost_added"] = "1000.00" if r["doc_no"].startswith("POS-T-") else "0"
        loose = self.loose({m: ("1234.56", "5000") for m in months})
        lines = self.write_lines("long.csv", header + ["cost_added"], rows)
        note = self.ok("--cost-not-followed", loose, lines=[lines], settings=self.plain()).feed["cost_note"]
        self.assertLessEqual(len(note), 400)
        self.assertRegex(note, r"Nov 2026 \d+\.\d\d points \(S\$1,234\.56\)\.$")
        self.assertNotIn("Mar 2026", note.split("could not be followed")[1])

    def test_when_autocount_is_being_corrected_the_note_says_so(self):
        for added in (self.ADDED, {}):
            run = self.again("--cost-not-followed", self.loose({}, jumped=True), lines=[self.lines(added=added)], settings=self.plain())
            self.assertIn("costs are being corrected, so margins can read too high.", run.feed["cost_note"])

    def test_the_settings_note_stays_and_gives_way_only_when_there_is_no_room(self):
        own = json.loads(SETTINGS.read_text(encoding="utf-8"))["cost_note"]
        run = self.ok(lines=[self.lines()])
        self.assertTrue(run.feed["cost_note"].startswith(own + " Goods from overseas suppliers"))
        self.assertFalse(any("cost_note" in w for w in run.result["warnings"]))
        run = self.again(lines=[self.lines()], settings=self.settings_with(lambda raw: raw.update(cost_note="x" * 390)))
        self.assertTrue(run.feed["cost_note"].startswith("Goods from overseas suppliers"))
        self.assertEqual(sum("cost_note in the settings" in w for w in run.result["warnings"]), 1)

    def test_a_replaced_impossible_cost_is_not_counted_as_added(self):
        def wild(r):
            if (r["doc_no"], r["item_code"]) == ("IV-2610-0104", "ZP001"):
                r["cost"], r["cost_added"] = "9000000.00", "-8999960.00"
        run = self.ok(lines=[self.lines(change=wild)], settings=self.plain())
        self.assertEqual(run.feed["cost_added"][0]["platforms"], {"Shopee": 3.1, "Lazada": 0.0})
        self.assertLess(run.month("2026-10")["platforms"]["Lazada"]["cost"], 1000)

    def test_a_broken_cost_file_stops_the_run(self):
        for bad in ("[1]", "{}", '{"estimates_jumped": false, "months": {"2026-10": {"not_followed": "x", "could_be_off": "0"}}}'):
            run = self.build("--cost-not-followed", self.write("bad.json", bad))
            self.assertEqual((run.proc.returncode, run.result["failure_class"]), (2, "arguments"), bad)


# ---------------------------------------------------------------------------------------------
# #520 S3b: margin by channel. The settings guard (L8), Shopify by customer account (L5), fee lines
# off the marketplace (L1), the zero-value return (X10), and the channel, allocation and boundary-day
# rules (L11). Fake codes only.

def example_raw():
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def fake_line(seq, **kw):
    """One parsed line through the real reader (blank cells unless given)."""
    row = {c: "" for c in model.LINE_COLUMNS}
    row.update(doc_type="IV", doc_no="IV-T-0001", doc_date="2026-11-02", item_code="ZP001", qty="1",
               subtotal="0.00", cost="0", last_modified="2026-11-02T10:00:00")
    row.update(kw)
    (parsed,) = model.parse_lines([row], list(model.LINE_COLUMNS), "t", start_seq=seq)
    return parsed


def lines_of(*rows):
    return [fake_line(i, **r) for i, r in enumerate(rows)]


SHOPEE = dict(debtor_code="FAKE-DEBTOR-SHOPEE", company_name="SHOPEE SG", location="FAKE-LOC-MKT")
LAZADA = dict(debtor_code="FAKE-DEBTOR-LAZADA", company_name="Lazada", location="FAKE-LOC-MKT")
SHOPIFY = dict(debtor_code="FAKE-DEBTOR-SHOPIFY", company_name="Example Shopify")


class SettingsGuardTest(TempDirCase):
    """L8: a channel or overlay view with no filter would take every line; a filtered channel view
    before the marketplace view would take marketplace lines out of the allocation. Both stop the run."""

    def assert_settings_error(self, change, words):
        run = self.build(settings=self.settings_with(change))
        self.assertEqual(run.proc.returncode, 2, run.proc.stdout + run.proc.stderr)
        self.assertEqual(run.result["failure_class"], "settings", run.result)
        for word in words:
            self.assertIn(word, run.result["message"])

    def test_t1_channel_view_with_no_filter_stops(self):
        self.assert_settings_error(lambda raw: raw["views"].insert(1, {"name": "everything"}),
                                   ["everything", "no filter"])

    def test_t1_filterless_view_first_stops_too(self):
        self.assert_settings_error(lambda raw: raw["views"].insert(0, {"name": "everything"}),
                                   ["everything", "no filter"])

    def test_t2_overlay_view_with_no_filter_stops(self):
        self.assert_settings_error(lambda raw: raw["views"].append({"name": "all_overlay", "group": "overlay"}),
                                   ["all_overlay", "no filter"])

    def test_t3_filtered_channel_view_before_the_marketplace_view_stops(self):
        self.assert_settings_error(lambda raw: raw["views"].insert(0, {"name": "invoices", "doc_types": ["IV"]}),
                                   ["marketplace", "first"])

    def test_t4_valid_settings_still_load(self):
        # Positive controls: the example; a match none view (no filter) before the marketplace; the rest
        # view last; an overlay with a location filter.
        settings = model.load_settings(example_raw())
        self.assertEqual([v.name for v in settings.views][:2], ["marketplace", "shopify"])
        self.assertEqual(settings.views[-1].group, "overlay")
        raw = example_raw()
        raw["views"].insert(0, {"name": "future_shop", "label": "Future shop", "match": "none"})
        self.assertEqual(model.load_settings(raw).views[0].name, "future_shop")
        self.assertEqual(example_raw()["views"][-2]["match"], "rest")
        self.ok(settings=self.settings_with(lambda raw: raw["views"].insert(0, {"name": "future_shop", "match": "none"})))


    def test_t4_outlet_only_filter_view_loads(self):
        # #520 PR 524 G2 L2 (reviewer mutant R1): a view filtered by till outlet alone is a real filter.
        raw = example_raw()
        raw["views"].insert(2, {"name": "popup_pos", "label": "Pop-up store", "outlets": ["FAKE-OUTLET-POPUP"]})
        view = next(v for v in model.load_settings(raw).views if v.name == "popup_pos")
        self.assertEqual((view.group, view.match, view.outlets, view.doc_types), ("channel", "filter",
                                                                                   ("FAKE-OUTLET-POPUP",), ()))
        self.ok(settings=self.settings_with(lambda raw: raw["views"].insert(
            2, {"name": "popup_pos", "outlets": ["FAKE-OUTLET-POPUP"]})))

    def test_t4_overlay_view_before_the_marketplace_view_loads(self):
        # #520 PR 524 G2 L2 (reviewer mutant R3): an overlay takes no line from a channel, so it may come
        # before the marketplace view; the marketplace stays the first channel view with a filter.
        raw = example_raw()
        overlay = raw["views"].pop()
        raw["views"].insert(0, overlay)
        settings = model.load_settings(raw)
        self.assertEqual([(v.name, v.group) for v in settings.views[:2]],
                         [("marketplace_location", "overlay"), ("marketplace", "channel")])
        run = self.ok(settings=self.settings_with(lambda raw: raw["views"].insert(0, raw["views"].pop())))
        self.assertEqual(run.feed["location_views"][0]["name"], "marketplace_location")

    def test_t4_rest_view_before_the_marketplace_view_loads(self):
        # #520 PR 524 G2 L2 (reviewer mutant R6): the rest view takes only what no channel view matched, so
        # its place in the list does not matter; it is not a filtered view.
        def rest_first(raw):
            rest = next(v for v in raw["views"] if v.get("match") == "rest")
            raw["views"].remove(rest)
            raw["views"].insert(0, rest)
        raw = example_raw()
        rest_first(raw)
        settings = model.load_settings(raw)
        self.assertEqual([(v.name, v.match) for v in settings.views[:2]], [("other", "rest"), ("marketplace", "filter")])
        run = self.ok(settings=self.settings_with(rest_first))
        base = BuildRun(Path(self.tmp) / "base")
        self.assertEqual(run.month("2026-11")["whole"], base.month("2026-11")["whole"])
        self.assertEqual(run.feed["stores"], base.feed["stores"])


class ChannelRulesTest(TempDirCase):
    """How lines land in channels (L5, L11), checked on the example settings with the real model."""

    @classmethod
    def setUpClass(cls):
        cls.settings = model.load_settings(example_raw())

    def channels(self, lines, settings=None):
        channel, members = model.assign_views(lines, settings or self.settings)
        return [channel[l.seq] for l in lines], members

    def test_t12_shopify_counts_by_customer_account_at_any_location(self):
        # INT-AUT520-001 (owner, 18 Dec 2026): the Shopify account at any stock location, HQ-booked orders
        # included; never a location rule.
        lines = lines_of(dict(SHOPIFY, doc_no="IV-T-0001", location="FAKE-LOC-HQ", subtotal="50.00"),
                         dict(SHOPIFY, doc_type="CN", doc_no="CN-T-0001", location="FAKE-LOC-MKT", qty="-1",
                              subtotal="-50.00"),
                         dict(debtor_code="FAKE-DEBTOR-WALKIN", doc_no="IV-T-0002", location="FAKE-LOC-SHOPIFY",
                              subtotal="30.00"))
        self.assertEqual(self.channels(lines)[0], ["shopify", "shopify", "other"])
        shopify = next(v for v in example_raw()["views"] if v["name"] == "shopify")
        self.assertEqual(shopify["debtor_codes"], ["FAKE-DEBTOR-SHOPIFY"])
        self.assertEqual(set(shopify["doc_types"]), {"IV", "CN"})
        self.assertFalse({"locations", "outlets", "match", "group"} & set(shopify))

    def test_t14_receipt_on_another_till_outlet_is_not_a_store_sale(self):
        lines = lines_of(dict(doc_type="POS", doc_no="POS-T-1", outlet="FAKE-OUTLET-MG", location="FAKE-LOC-MG"),
                         dict(doc_type="POS", doc_no="POS-T-2", outlet="FAKE-OUTLET-JBM", location="FAKE-LOC-MKT"),
                         dict(doc_type="POS", doc_no="POS-T-3", outlet="FAKE-OUTLET-POPUP", location="FAKE-LOC-MG"))
        self.assertEqual(self.channels(lines)[0], ["mg_pos", "jbm_pos", "other"])

    def test_t15_the_first_matching_channel_view_wins(self):
        raw = example_raw()
        # A store view whose filter overlaps the MG till view, and a location view after the marketplace.
        raw["views"].insert(3, {"name": "mg_location", "doc_types": ["POS"], "locations": ["FAKE-LOC-MG"]})
        raw["views"].insert(1, {"name": "mkt_location", "locations": ["FAKE-LOC-MKT"]})
        names = [v["name"] for v in raw["views"]]
        self.assertEqual(names[:5], ["marketplace", "mkt_location", "shopify", "mg_pos", "mg_location"])
        lines = lines_of(dict(SHOPEE, doc_no="IV-T-0001", order_id="1", subtotal="10.00"),
                         dict(doc_type="POS", doc_no="POS-T-1", outlet="FAKE-OUTLET-MG", location="FAKE-LOC-MG"),
                         dict(doc_type="POS", doc_no="POS-T-2", outlet="FAKE-OUTLET-POPUP", location="FAKE-LOC-MG"),
                         dict(SHOPIFY, doc_no="IV-T-0002", location="FAKE-LOC-MKT"))
        self.assertEqual(self.channels(lines, model.load_settings(raw))[0],
                         ["marketplace", "mg_pos", "mg_location", "mkt_location"])
        # The two store views the other way round: the earlier one still wins.
        raw["views"][3], raw["views"][4] = raw["views"][4], raw["views"][3]
        self.assertEqual(self.channels(lines, model.load_settings(raw))[0][1], "mg_location")

    def test_t16_cash_sales_and_debit_notes_on_the_shopify_account_are_not_shopify(self):
        lines = lines_of(dict(SHOPIFY, doc_type="CS", doc_no="CS-T-1"), dict(SHOPIFY, doc_type="DN", doc_no="DN-T-1"),
                         dict(SHOPIFY, doc_type="IV", doc_no="IV-T-1"))
        self.assertEqual(self.channels(lines)[0], ["other", "other", "shopify"])

    def test_t17_location_overlay_takes_only_its_location(self):
        lines = lines_of(dict(SHOPEE, doc_no="IV-T-1", order_id="1", location="FAKE-LOC-MKT"),
                         dict(SHOPEE, doc_no="IV-T-2", order_id="2", location="FAKE-LOC-HQ"))
        chans, members = self.channels(lines)
        self.assertEqual(chans, ["marketplace", "marketplace"])
        self.assertEqual([l.doc_no for l in members["marketplace_location"]], ["IV-T-1"])


class FeeLinesOffTheMarketplaceTest(TempDirCase):
    """L1: fee classification and the unknown-fee stop apply on every channel. The S2 dry run (VM, 1 Dec
    2026) found fee-coded lines off the marketplace only on the Shopify account; its shipping line stays a
    fee-coded line: never a sale, never an item, and (S3b) not a marketplace fee either."""

    def with_shopify_shipping(self, *extra):
        header, rows = self.fixture_rows()
        shopify = next(r for r in rows if r["doc_no"] == "IV-2611-0301")
        rows.append(dict(shopify, item_code="ZF004", item_description="Shipping", item_group="FAKE-FEE-GROUP",
                         qty="1", subtotal="9.17", cost="0", item_category="", item_brand=""))
        rows += [dict(shopify, **e) for e in extra]
        return self.write_lines("shipping.csv", header, rows)

    def test_t10_shopify_shipping_line_is_a_fee_coded_line_not_a_sale(self):
        run = self.ok(lines=[self.with_shopify_shipping()])
        with open(run.out / "sales" / "sales_lines_2026-11.csv", newline="", encoding="utf-8") as fh:
            rows = {(r["doc_no"], r["item_code"]): r for r in csv.DictReader(fh)}
        ship = rows[("IV-2611-0301", "ZF004")]
        self.assertEqual((ship["channel"], ship["kind"], ship["allocated_discount"], ship["net_subtotal"]),
                         ("shopify", "fee", "", ""))
        # Store figures (M1): the Shopify week is the product only, never the shipping line.
        week = run.feed["stores"]["weeks"][0]["views"]["shopify"]
        self.assertEqual((week["sales"], [i["item_code"] for i in week["top_items"]]), (95.0, ["ZP001"]))
        month = next(m for m in run.feed["stores"]["months"] if m["month"] == "2026-11")
        self.assertEqual(month["views"]["shopify"]["sales"], 95.0)
        # The marketplace figures do not move.
        base = BuildRun(Path(self.tmp) / "base")
        self.assertEqual(run.month("2026-11")["whole"], base.month("2026-11")["whole"])
        # Item days: other charges for Shopify, no marketplace fee, no item.
        import gzip
        data = json.loads(gzip.decompress((run.out / "finance" / "sales_item_days.json.gz").read_bytes()))
        unalloc = [dict(zip(data["unallocated_fields"], u)) for u in data["unallocated"]]
        shop = [u for u in unalloc if data["channels"][u["channel"]]["name"] == "shopify"]
        self.assertEqual([(u["month"], u["discounts"], u["fees"], u.get("other_charges")) for u in shop],
                         [("2026-11", 0, 0, 917)])
        self.assertNotIn("ZF004", [i[0] for i in data["items"]])

    def test_location_overlay_counts_shipping_as_other_charges_not_fees(self):
        # #520 PR 524 G2 L4: a Shopify order shipped from the marketplace stock location. Its shipping line is
        # in the location overlay as Shopify other charges: never Shopify fees, never sales. The overlay's
        # marketplace fees do not move.
        path = self.with_shopify_shipping()
        header, rows = self.fixture_rows()
        with open(path, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        for r in rows:
            if r["doc_no"] == "IV-2611-0301":
                r["location"] = "FAKE-LOC-MKT"
        run = self.ok(lines=[self.write_lines("shipping_mkt.csv", header, rows)])
        base = BuildRun(Path(self.tmp) / "base")
        nov = next(m for m in run.feed["location_views"][0]["months"] if m["month"] == "2026-11")
        base_nov = next(m for m in base.feed["location_views"][0]["months"] if m["month"] == "2026-11")
        shop = nov["by_channel"]["shopify"]
        self.assertEqual((shop["sales"], shop["fees"], shop["documents"]), (95.0, 0.0, 1), "shipping is not a fee")
        self.assertEqual(shop["other_charges"], 9.17)
        self.assertEqual(nov["by_channel"]["marketplace"], base_nov["by_channel"]["marketplace"])
        self.assertEqual(nov["by_channel"]["marketplace"]["other_charges"], 0.0)
        self.assertNotIn("shopify", base_nov["by_channel"])

    def test_t11_unknown_fee_item_alone_on_a_shopify_document_stops(self):
        path = self.with_shopify_shipping(dict(doc_no="IV-2611-0302", item_code="ZF099", item_description="New charge",
                                               item_group="FAKE-FEE-GROUP", qty="1", subtotal="-3.00", cost="0",
                                               item_category="", item_brand=""))
        run = self.build(lines=[path])
        self.assertEqual(run.proc.returncode, 2, run.proc.stdout)
        self.assertEqual(run.result["failure_class"], "unknown_fee_item")
        self.assertIn("IV-2611-0302", run.result["message"])


class CreditNoteBoundaryTest(TempDirCase):
    def test_t13_zero_value_return_as_the_only_product_passes(self):
        # X10: a credit note whose only product is a zero-value return (a free gift sent back) adds up to 0,
        # not above it: no sign error.
        header, rows = self.fixture_rows()
        shopify = next(r for r in rows if r["doc_no"] == "IV-2611-0301")
        rows.append(dict(shopify, doc_type="CN", doc_no="CN-2611-0301", item_code="ZP004",
                         item_description="ZZ_000004_Test Cap", qty="-1", subtotal="0.00", cost="-3.00"))
        run = self.ok(lines=[self.write_lines("cn0.csv", header, rows)])
        self.assertEqual(run.result["status"], "success")
        kinds = {0: "product"}
        model.check_credit_note_signs(lines_of(dict(doc_type="CN", doc_no="CN-T-1", qty="-1", subtotal="0.00")), kinds)
        with self.assertRaises(model.BuildError):
            model.check_credit_note_signs(lines_of(dict(doc_type="CN", doc_no="CN-T-1", qty="-1", subtotal="0.01")),
                                          kinds)


class AllocationTargetTest(unittest.TestCase):
    """L11: where marketplace deductions go when products are all zero, and which documents a late fee
    may land on."""

    @classmethod
    def setUpClass(cls):
        cls.settings = model.load_settings(example_raw())

    def allocate(self, lines):
        kinds, _ = model.classify_lines(lines, self.settings)
        return model.allocate(model.build_documents(lines, self.settings, kinds))

    def test_t18_all_zero_products_leave_the_deductions_unallocated(self):
        o1 = dict(SHOPEE, doc_no="IV-T-1", order_id="1", mp_order_id="M1")
        o2 = dict(SHOPEE, doc_no="IV-T-2", order_id="2", mp_order_id="M2")
        alloc = self.allocate(lines_of(
            dict(o1, item_code="ZP004", subtotal="0.00", cost="3"),
            dict(o1, item_code="ZP002", subtotal="0.00", cost="2"),
            dict(o1, item_code="ZF001", subtotal="-1.00"),
            # One zero product beside a priced one: the fee goes to the priced product.
            dict(o2, item_code="ZP004", subtotal="0.00", cost="3"),
            dict(o2, item_code="ZP001", subtotal="50.00"),
            dict(o2, item_code="ZF001", subtotal="-2.00")))
        self.assertEqual([(u["doc"].doc_no, u["fees"], u["reason"]) for u in alloc.unallocated],
                         [("IV-T-1", Decimal("-1.00"), "all products are zero")])
        got = {(p.doc.doc_no, p.line.item_code): (p.fee_share, p.flags) for p in alloc.products}
        self.assertEqual(got, {("IV-T-1", "ZP004"): (0, ["giveaway"]), ("IV-T-1", "ZP002"): (0, ["giveaway"]),
                               ("IV-T-2", "ZP004"): (0, ["giveaway"]), ("IV-T-2", "ZP001"): (Decimal("-2.00"), [])})

    def test_t19_late_fees_go_to_invoices_never_to_credit_notes(self):
        o = dict(LAZADA, order_id="9", mp_order_id="M9")
        alloc = self.allocate(lines_of(
            dict(o, doc_no="IV-T-1", doc_date="2026-11-01", item_code="ZP001", subtotal="100.00"),
            dict(o, doc_type="CN", doc_no="CN-T-1", doc_date="2026-11-03", item_code="ZP002", qty="-1",
                 subtotal="-20.00"),
            dict(o, doc_no="IV-T-2", doc_date="2026-11-10", item_code="ZF001", subtotal="-3.00"),
            # A fee-only credit note (a fee refund) after the invoice: on the invoice too.
            dict(o, doc_type="CN", doc_no="CN-T-2", doc_date="2026-11-12", item_code="ZF001", subtotal="1.00")))
        got = {p.doc.doc_no: (p.fee_share, p.late_fee_share) for p in alloc.products}
        self.assertEqual(got, {"IV-T-1": (Decimal("-2.00"), Decimal("-2.00")), "CN-T-1": (0, 0)})
        self.assertEqual(alloc.unallocated, [])

    def test_t20_fee_only_document_on_the_same_day_as_its_invoice_is_shared(self):
        o = dict(LAZADA, order_id="9", mp_order_id="M9", doc_date="2026-11-05")
        alloc = self.allocate(lines_of(dict(o, doc_no="IV-T-1", item_code="ZP001", subtotal="100.00"),
                                       dict(o, doc_no="IV-T-2", item_code="ZF005", subtotal="-3.00")))
        self.assertEqual([(p.fee_share, p.late_fee_share) for p in alloc.products],
                         [(Decimal("-3.00"), Decimal("-3.00"))])
        self.assertEqual(alloc.unallocated, [])


class BoundaryDayTest(unittest.TestCase):
    """L11 boundary days: each rule's first day it applies and the moment before (example settings)."""

    @classmethod
    def setUpClass(cls):
        cls.settings = model.load_settings(example_raw())

    def status(self, rows, platform, month, as_of, pending=None):
        lines = lines_of(*rows)
        kinds, _ = model.classify_lines(lines, self.settings)
        docs = model.build_documents(lines, self.settings, kinds)
        return model.month_status(docs, platform, month, datetime.fromisoformat(as_of),
                                  self.settings.final_rules[platform], pending)

    def sale(self, base, doc_no, doc_date, last_modified, fee=True):
        rows = [dict(base, doc_no=doc_no, order_id=doc_no, mp_order_id=doc_no, doc_date=doc_date,
                     last_modified=last_modified, item_code="ZP001", subtotal="100.00")]
        if fee:
            rows.append(dict(rows[0], item_code="ZF001", subtotal="-5.00"))
        return rows

    def test_shopee_is_final_on_the_tenth_not_the_ninth(self):
        rows = self.sale(SHOPEE, "IV-T-1", "2026-11-20", "2026-11-20T10:00:00")
        self.assertEqual(self.status(rows, "Shopee", "2026-11", "2026-12-10T00:00:00")["state"], "final")
        self.assertEqual(self.status(rows, "Shopee", "2026-11", "2026-12-09T23:59:00")["reasons"],
                         ["Provisional: Shopee final from 10 Dec"])

    def test_lazada_resave_window_ends_on_day_35(self):
        rows = self.sale(LAZADA, "IV-T-1", "2026-10-28", "2026-10-28T10:00:00")
        # Unicart+ status stored, nothing pending: only the invoice's own re-save window (28 Oct + 35 = 2 Dec).
        self.assertEqual(self.status(rows, "Lazada", "2026-10", "2026-12-02T00:00:00", pending=[])["state"], "final")
        self.assertEqual(self.status(rows, "Lazada", "2026-10", "2026-12-01T23:59:00", pending=[])["reasons"],
                         ["Provisional: Lazada re-save window until 2 Dec"])

    def test_invoice_without_fees_is_an_accepted_exception_from_day_45(self):
        rows = self.sale(LAZADA, "IV-T-1", "2026-10-01", "2026-10-01T10:00:00", fee=False)
        at45 = self.status(rows, "Lazada", "2026-10", "2026-11-15T09:00:00", pending=[])
        self.assertEqual((at45["checks"]["accepted_exceptions"], at45["checks"]["no_fee_orders_waiting"]), (1, 0))
        at44 = self.status(rows, "Lazada", "2026-10", "2026-11-14T09:00:00", pending=[])
        self.assertEqual((at44["checks"]["accepted_exceptions"], at44["checks"]["no_fee_orders_waiting"]), (0, 1))

    def test_a_change_exactly_stable_days_ago_is_settled(self):
        rows = self.sale(SHOPEE, "IV-T-1", "2026-10-20", "2026-12-08T09:00:00")
        self.assertEqual(self.status(rows, "Shopee", "2026-10", "2026-12-11T09:00:00")["state"], "final")
        self.assertEqual(self.status(rows, "Shopee", "2026-10", "2026-12-11T08:59:59")["reasons"],
                         ["Provisional: 1 Shopee documents changed in the last 3 days"])

    def test_missing_last_modified_holds_the_month(self):
        rows = self.sale(SHOPEE, "IV-T-1", "2026-10-20", "")
        self.assertEqual(self.status(rows, "Shopee", "2026-10", "2026-12-11T09:00:00")["reasons"],
                         ["Provisional: 1 Shopee documents have no last-modified time"])

    def test_unicart_status_wins_over_error_text_and_only_this_month_is_held(self):
        cfg = self.settings.pending_orders
        header = [cfg["columns"][c] for c in model.PENDING_COLUMNS]
        rows = [dict(zip(header, r)) for r in (
            ["M-POSTED", "2026-10-03", "Posted", "2026-10-30T10:00:00", "Lazada payment reconciliation data (old)", ""],
            ["M-NEXT", "2026-11-03", "", "", "lazada payment reconciliation data (fees", ""],
            ["M-OTHER", "2026-10-04", "", "", "Some other error", ""])]
        pending = model.parse_pending_orders(rows, header, self.settings, "p.csv")
        self.assertEqual([p.state for p in pending], ["posted", "pending", "other"])
        sale = self.sale(LAZADA, "IV-T-1", "2026-10-01", "2026-10-01T10:00:00")
        st = self.status(sale, "Lazada", "2026-10", "2026-12-06T09:00:00", pending=pending)
        self.assertEqual((st["state"], st["checks"]["pending_orders"]), ("final", 0), "the November order holds November")
        nov = self.status(self.sale(LAZADA, "IV-T-2", "2026-11-01", "2026-11-01T10:00:00"), "Lazada", "2026-11",
                          "2027-01-06T09:00:00", pending=pending)
        self.assertEqual(nov["reasons"], ["Provisional: 1 Lazada orders awaiting reconciliation"])

    def test_store_week_runs_monday_to_sunday(self):
        from sales_margin_outputs import store_week_figures
        lines = lines_of(dict(doc_type="POS", doc_no="POS-T-1", doc_date="2026-11-29", subtotal="10.00"),
                         dict(doc_type="POS", doc_no="POS-T-2", doc_date="2026-11-30", subtotal="20.00"),
                         dict(doc_type="POS", doc_no="POS-T-3", doc_date="2026-11-23", subtotal="40.00"),
                         dict(doc_type="POS", doc_no="POS-T-4", doc_date="2026-11-22", subtotal="80.00"))
        kinds = {l.seq: "product" for l in lines}
        shares = {l.seq: model.ZERO for l in lines}
        week = store_week_figures(lines, kinds, shares, date(2026, 11, 23), date(2026, 11, 29), 10)
        self.assertEqual(week["sales"], Decimal("50.00"), "Sunday 29 Nov and Monday 23 Nov in; 30 Nov and 22 Nov out")


class TillDayTest(TempDirCase):
    """#292 row 137: day and week figures use the day a till receipt was rung; months stay on AutoCount's date."""

    TIMES = {"POS-0001": "2026-11-27T13:05:00",  # AutoCount says 23 Nov
             "POS-0002": "2026-12-01T08:30:00",  # rung in December: stays on 29 Nov
             "POS-0004": "2026-11-24T19:00:00"}  # AutoCount says 18 Nov: moves into the last week. 0003 has no time

    def runs(self, times=None):
        before = BuildRun(Path(self.tmp) / "before")
        after = BuildRun(Path(self.tmp) / "after", "--till-times",
                         self.write("till.json", json.dumps(self.TIMES if times is None else times)))
        for run in (before, after):
            self.assertEqual(run.proc.returncode, 0, run.proc.stdout + run.proc.stderr)
        return before, after

    @staticmethod
    def day_file(run, name):
        return json.loads(gzip.decompress((run.out / "finance" / name).read_bytes()))

    def till_rows(self, run):
        data = self.day_file(run, "sales_item_days.json.gz")
        channel = next(n for n, c in enumerate(data["channels"]) if c["name"] == "mg_pos")
        f = {name: n for n, name in enumerate(data["row_fields"])}
        return sorted((str(date.fromisoformat(data["data_from"]) + timedelta(days=r[f["day"]])),
                       data["items"][r[f["item"]]][0], r[f["net_sale"]]) for r in data["rows"] if r[f["channel"]] == channel)

    def test_day_and_week_figures_move_together_and_every_month_stays(self):
        before, after = self.runs()
        self.assertEqual(self.till_rows(before), [("2026-11-18", "ZP001", 9000), ("2026-11-23", "ZP001", 9000),
                                                  ("2026-11-23", "ZP002", 1800), ("2026-11-25", "ZP002", -900),
                                                  ("2026-11-29", "ZP003", 7000)])
        self.assertEqual(self.till_rows(after), [("2026-11-24", "ZP001", 9000), ("2026-11-25", "ZP002", -900),
                                                 ("2026-11-27", "ZP001", 9000), ("2026-11-27", "ZP002", 1800),
                                                 ("2026-11-29", "ZP003", 7000)])
        week = lambda run: run.feed["stores"]["weeks"][0]["views"]["mg_pos"]["sales"]  # noqa: E731
        self.assertEqual((week(before), week(after)), (169.0, 259.0))
        self.assertEqual(after.feed["stores"]["months"], before.feed["stores"]["months"])
        for key in ("months", "customer_groups", "location_views", "cost_added"):
            self.assertEqual(after.feed[key], before.feed[key], key)
        # The files behind the weekly email and the Hub's document lists say the same day.
        with open(after.out / "sales" / "sales_lines_2026-11.csv", newline="", encoding="utf-8") as fh:
            days = {r["doc_no"]: r["doc_date"] for r in csv.DictReader(fh) if r["doc_type"] == "POS"}
        self.assertEqual(days, {"POS-0001": "2026-11-27", "POS-0002": "2026-11-29", "POS-0003": "2026-11-25",
                                "POS-0004": "2026-11-24"})
        docs = self.day_file(after, "sales_order_lines.json.gz")
        day, number = docs["document_fields"].index("day"), docs["document_fields"].index("doc_no")
        self.assertEqual({d[number]: str(date.fromisoformat(docs["data_from"]) + timedelta(days=d[day]))
                          for d in docs["documents"] if d[number] in days}, days)

    def test_the_check_names_empty_days_and_receipts_rung_in_another_month(self):
        _before, after = self.runs()
        till = after.feed["till_days"]
        self.assertEqual((till["receipts"], till["moved"], till["without_time"]), (4, 2, 1))
        self.assertEqual(till["days_without_receipts"], [
            {"channel": "mg_pos", "days": ["2026-11-26", "2026-11-28", "2026-11-29", "2026-11-30"]}])
        self.assertEqual(till["rung_in_another_month"], [
            {"doc_no": "POS-0002", "channel": "mg_pos", "counted_on": "2026-11-29", "rung_on": "2026-12-01"}])
        warnings = "\n".join(after.result["warnings"])
        self.assertIn("till mg_pos: no receipt rung on 2026-11-26, 2026-11-28, 2026-11-29, 2026-11-30.", warnings)
        self.assertIn("1 till receipt(s) of the last month were rung in another month", warnings)
        self.assertIn("1 till receipt(s) have no ring time", warnings)
        self.assertNotIn("POS-", warnings)

    def test_without_ring_times_nothing_changes(self):
        run = self.ok()
        self.assertIsNone(run.feed["till_days"])
        self.assertFalse([w for w in run.result["warnings"] if "till" in w])

    def test_a_broken_file_stops_the_run(self):
        for text in ("[1]", '{"POS-0001": "yesterday"}', '{"POS-0001": 5}', "{"):
            with self.subTest(text):
                run = self.build("--till-times", self.write("till.json", text))
                self.assertEqual((run.proc.returncode, run.result["failure_class"]), (2, "arguments"))


class DeliveredNotInvoicedTest(TempDirCase):
    """#292 row 139: units delivered and not invoiced, in the channel and customer group their invoice will count in."""

    def feed_with(self, *rows):
        body = [dict(zip(("month", "location", "debtor_code", "units"), r)) for r in rows]
        return self.ok("--delivered", self.write("delivered.json", json.dumps(body))).feed["delivered_not_invoiced"]

    def test_units_by_month_channel_and_customer_group(self):
        got = self.feed_with(("2026-11", "FAKE-LOC-WH", "FAKE-DEBTOR-WHOLESALE", "100"),
                             ("2026-11", "FAKE-LOC-WH", "FAKE-DEBTOR-NEW", "10"),  # not in the list: the default group
                             ("2026-11", "FAKE-LOC-WH", "FAKE-DEBTOR-SHOPIFY", "5"),
                             ("2026-08", "FAKE-LOC-WH", "FAKE-DEBTOR-KEY", "200.5"))
        self.assertEqual(got["units"], 315.5)
        self.assertEqual(got["months"], [
            {"month": "2026-08", "channel": "other", "customer_group": "key_account", "units": 200.5},
            {"month": "2026-11", "channel": "other", "customer_group": "wholesale", "units": 110.0},
            {"month": "2026-11", "channel": "shopify", "customer_group": None, "units": 5.0}])
        self.assertNotIn("FAKE-DEBTOR", json.dumps(got))

    def test_none_when_not_given_and_zero_when_all_is_invoiced(self):
        self.assertIsNone(self.ok().feed["delivered_not_invoiced"])
        self.assertEqual((lambda d: (d["units"], d["months"]))(self.feed_with()), (0.0, []))

    def test_a_broken_file_stops_the_run(self):
        run = self.build("--delivered", self.write("delivered.json", '[{"month": "2026-11"}]'))
        self.assertEqual((run.proc.returncode, run.result["failure_class"]), (2, "arguments"))


class StoreWeekAsOfTest(TempDirCase):
    def test_last_complete_week_ends_on_the_sunday_before_the_run(self):
        monday = self.ok(as_of="2026-11-30T09:00:00").feed["stores"]["weeks"][0]
        self.assertEqual((monday["week_start"], monday["week_end"]), ("2026-11-23", "2026-11-29"))
        sunday = BuildRun(Path(self.tmp) / "sun", as_of="2026-11-29T23:00:00")
        self.assertEqual(sunday.proc.returncode, 0, sunday.proc.stdout)
        week = sunday.feed["stores"]["weeks"][0]
        self.assertEqual((week["week_start"], week["week_end"]), ("2026-11-16", "2026-11-22"), "Sunday's week is not over")


class ReportOrderTest(unittest.TestCase):
    def test_workbook_items_sort_without_regard_to_case(self):
        import sales_margin_outputs as outputs
        settings = model.load_settings(example_raw())
        o = dict(SHOPEE, doc_no="IV-T-1", order_id="1", mp_order_id="M1", doc_date="2026-10-05")
        lines = lines_of(dict(o, item_code="ZP001", item_description="beta socks", subtotal="10.00"),
                         dict(o, item_code="ZP002", item_description="Alpha cap", subtotal="10.00"),
                         dict(o, item_code="ZP003", item_description="Charlie top", subtotal="10.00"))
        kinds, _ = model.classify_lines(lines, settings)
        docs = model.build_documents(lines, settings, kinds)
        rows = outputs.report_rows(docs, "2026-10", True, ["Shopee", "Lazada"])
        self.assertEqual([r["cells"][1] for r in rows if r["kind"] == "detail"], ["Alpha cap", "beta socks", "Charlie top"])


if __name__ == "__main__":
    unittest.main()
