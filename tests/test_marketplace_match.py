"""Offline tests for the marketplace match (scripts/marketplace_match.py) and its statement reader.

Every order number, item code, fee code and price here is made up. The files are built in the same
shape as the real exports: Shopee's income workbook, Lazada's income report (CSV and workbook) and
the nightly AutoCount sales files.
"""

import calendar
import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
import zipfile
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import marketplace_match as mm  # noqa: E402
import marketplace_statements as ms  # noqa: E402

SALES_HEADER = [
    "doc_date", "doc_type", "doc_no", "order_id", "mp_order_id", "channel", "platform", "location", "outlet",
    "item_code", "item_description", "kind", "qty", "subtotal", "allocated_discount", "net_subtotal",
]
SHOPEE_AMOUNTS = [
    "Total Released Amount (S$)", "Product Price", "Beverage Container Return Scheme (BCRS) Deposit",
    "Refund Amount", "Shipping Fee Paid by Buyer", "Shipping Fee Charged by Logistic Provider",
    "Shipping Rebate From Shopee", "Reverse Shipping Fee", "Shipping Fee Saver Program Savings",
    "Return to Seller Fee", "Rebate Provided by Shopee", "Voucher Sponsored by Seller",
    "Cofund Voucher Sponsored by Seller", "Coin Cashback Sponsored by Seller",
    "Cofund Coin Cashback Sponsored by Seller", "Commission fee (Incl. GST)", "Service Fee (incl. GST)",
    "Transaction Fee (Incl. Gst)", "AMS Commission Fee", "Shipping Fee Saver Program Fee",
    "Ads Escrow Top Up Fee",
]
SHOPEE_HEADER = (
    ["Sequence No.", "View By", "Order ID", "refund id", "Product ID", "Product Name", "Order Creation Date",
     "Payout Completed Date", "Release Channel", "Order Type"] + SHOPEE_AMOUNTS + ["Username (Buyer)", "Lost Compensation"]
)
ADJUSTMENT_HEADER = [
    "Sequence No.", "Adjustment Complete Date", "Adjustment Type | Description", "Adjustment Reason", "Adjustment Amount",
    "Linked Order No.", "Payout Completed Date",
]
REFUND_AFTER = "Return Refund Adjustment After Order Completed"
COMPENSATION = "Return Refund Adjustment/Compensation"
DEDUCTION = "(MP) Deduction (Return Refund) for order {} : Partial Quantity Return Refund Faulty item"
HANDLING = "(MP) Returns Quality Check Handling Fee for order {}"
LAZADA_HEADER = [
    "Statement Period", "Statement Number", "Transaction Date", "Fee Name", "Amount(Include Tax)", "VAT Amount",
    "Release Status", "Release Date", "Comment", "Order Creation Date", "Order Number", "Order Line ID",
    "Seller SKU", "Lazada SKU", "WHT Amount", "WHT included in Amount", "Order Status", "Product Name", "Short Code",
]
SETTINGS = {
    "created_from": "2026-08-01",
    "gst_percent": 9, "return_days": 35,
    "platforms": {
        "Shopee": {"refund_line_code": "ZF008", "affiliate_code": "ZF001", "bundle_code": "ZB002"},
        "Lazada": {"affiliate_code": "ZF011", "customer_shipping_code": "ZF021", "lump_fee_code": "ZA003", "lump_fee_until": "2026-08-10"},
    },
}

RETURN_LINES = {
    "Item Price Credit": "Reversal Item Price",
    "Commission": "Reversal Commission",
    "Payment Fee": "Payment Fee Credit",
    "Promotional Charges Vouchers": "Reversal Promotional Charges Vouchers",
}


def ex(cents):
    """Ex-GST cents as text, the way AutoCount books an amount."""
    value = ms.ex_gst(cents, 9)
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value) // 100}.{abs(value) % 100:02d}"


def money(cents):
    return f"{cents / 100:.2f}"


def column(index):
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def write_xlsx(path, sheets, shared=False, export=1, made=None):
    """A small workbook. Text is inline (as Shopee writes it) or in the shared table (as Excel does).

    The same rows give the same bytes, whatever the clock says. A real export has the time in it, so another
    number for `export` makes it another file. `made` is the day SiteGiant writes into its exports.
    """
    texts = []
    part = lambda name: zipfile.ZipInfo(name, (2000, 1, 1, 0, export, 0))  # noqa: E731
    with zipfile.ZipFile(path, "w") as z:
        names = "".join(
            f'<sheet name="{escape(n)}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(sheets, 1))
        z.writestr(part("xl/workbook.xml"), (
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{names}</sheets></workbook>"))
        rels = "".join(f'<Relationship Id="rId{i}" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1))
        z.writestr(part("xl/_rels/workbook.xml.rels"), (
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>'))
        for i, rows in enumerate(sheets.values(), 1):
            out = []
            for r, row in enumerate(rows, 1):
                cells = []
                for c, value in enumerate(row, 1):
                    ref = f"{column(c)}{r}"
                    if value is None:
                        continue
                    if isinstance(value, (int, float)):
                        cells.append(f'<c r="{ref}"><v>{value}</v></c>')
                    elif shared:
                        if value not in texts:
                            texts.append(value)
                        cells.append(f'<c r="{ref}" t="s"><v>{texts.index(value)}</v></c>')
                    else:
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
                out.append(f'<row r="{r}">{"".join(cells)}</row>')
            z.writestr(part(f"xl/worksheets/sheet{i}.xml"), (
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{"".join(out)}</sheetData></worksheet>'))
        if made:
            z.writestr(part("docProps/core.xml"), (
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                f'<dcterms:created xsi:type="dcterms:W3CDTF">{made}</dcterms:created></cp:coreProperties>'))
        if shared:
            items = "".join(f"<si><t>{escape(t)}</t></si>" for t in texts)
            z.writestr(part("xl/sharedStrings.xml"), (
                f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{items}</sst>'))


class Case(unittest.TestCase):
    """Builds statement and AutoCount files in a temp folder and runs the real command over them."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.shopee, self.adjustments, self.lazada, self.sales, self.more_shopee = [], [], [], [], []
        self.read_on, self.month_end = "2026-12-29", "28"
        self.texts = {}  # AutoCount's name of an item, where it is not its code
        self.period, self.statements_to = ("2026-07-16", "2026-12-28"), "2026-09-20"
        self.settings = json.loads(json.dumps(SETTINGS))
        # A plain Shopee sale in December keeps the extract newer than every statement line.
        self.invoice("Shopee", "2612FAKENEWEST", "IV-LAST", "2026-12-20", [("SKU-Z", 1, 1090)], [("ZF004", -109)])

    # --- building blocks
    def sale_row(self, platform, order, doc, day, kind, code, qty, subtotal, doc_type="IV"):
        self.sales.append([
            day, doc_type, doc, "1", order, "marketplace", platform, "FAKE-LOC", "", code, self.texts.get(code, code), kind,
            f"{qty:.2f}", subtotal, "0.00", subtotal])

    def invoice(self, platform, order, doc, day, products, fees=(), doc_type="IV"):
        sign = -1 if doc_type == "CN" else 1
        for code, qty, cents in products:
            self.sale_row(platform, order, doc, day, "product", code, sign * qty, ex(sign * cents), doc_type)
        for code, cents in fees:
            self.sale_row(platform, order, doc, day, "fee", code, sign, ex(sign * cents), doc_type)

    def shopee_order(self, order, created="2026-09-01", paid="2026-09-05", refund_id="", **amounts):
        """amounts in cents by short name: price, refund, ship, rsf, commission, ams, voucher."""
        names = {
            "price": "Product Price", "refund": "Refund Amount", "rsf": "Reverse Shipping Fee",
            "ship": "Shipping Fee Charged by Logistic Provider", "commission": "Commission fee (Incl. GST)",
            "ams": "AMS Commission Fee", "voucher": "Voucher Sponsored by Seller", "rebate": "Rebate Provided by Shopee",
            "service": "Service Fee (incl. GST)", "transaction": "Transaction Fee (Incl. Gst)",
        }
        cells = {names[k]: v for k, v in amounts.items()}
        cells["Total Released Amount (S$)"] = sum(cells.values())
        row = [len(self.shopee) + 1, "Order", order, refund_id, "-", "-", created, paid, "Bank", "Normal"]
        row += [cells.get(n, 0) / 100 for n in SHOPEE_AMOUNTS] + ["fake-buyer", "0.00"]
        row[10 + SHOPEE_AMOUNTS.index("Shipping Fee Saver Program Fee")] = "0.00"  # text in the real file
        self.shopee.append(row)
        return row

    def adjust(self, order, cents, kind=REFUND_AFTER, reason="", day="2026-09-19"):
        """One row of the Adjustment sheet, where Shopee puts what it takes back after the payout."""
        self.adjustments.append([str(len(self.adjustments) + 1), day, kind, reason.format(order), money(cents), order, "2026-09-05"])

    def income_workbook(self, path, adjustments=None, total=None, sheets=(), income=None, period=None, total_row=True, first_cell="From", programmes=()):
        """Shopee's income workbook with the sheets and the summary rows it really has. `programmes`: rows of the sheet that splits the service fee."""
        first, last = period or self.period
        rows = self.adjustments if adjustments is None else adjustments
        total = sum(ms.to_cents(r[4], "") for r in rows) if total is None else total
        book = {
            "Summary": [["Income Report"]], "Service Fee Details": [*programmes] or [["Sequence No."]],
            "Adjustment": [
                ["Note"], ["Username (Seller)", "fake"], [first_cell, first, "to", last], ["Summary of Order Adjustment"],
                ["Total Adjustment Amount", None, None, None, money(total)], [""],
                ["Details of Adjustment Transaction List"], ADJUSTMENT_HEADER, *rows, [""],
                *([["Total Amount", None, None, None, money(total)]] if total_row else []), [""]],
            "Income": [["Order Info"], [""], *(income or [SHOPEE_HEADER, *self.shopee])],
        }
        write_xlsx(path, {**{k: v for k, v in book.items() if k not in sheets}, **{k: [["x"]] for k in sheets if k not in book}})

    def lazada_line(self, order, fee, cents, line="1", sku="SKU-A", day="05 Sep 2026", created="01 Sep 2026"):
        self.lazada.append([
            f"{day} - {day}", "FAKE-2026", day, fee, money(cents), "0", "Released to My Balance", day, "", created,
            order, line, sku, "1_SGAMZ-1", "0", "NO", "Confirmed", "Fake jacket", "FAKE"])

    def lazada_sale(self, order, units, created="01 Sep 2026"):
        """units: (order line, sku, price in cents). Each unit pays commission, payment fee and a voucher."""
        for line, sku, price in units:
            for fee, cents in self.unit_lines(price).items():
                self.lazada_line(order, fee, cents, line, sku, created=created)

    @staticmethod
    def unit_lines(price):
        return {
            "Item Price Credit": price, "Commission": -(price // 20), "Payment Fee": -(price // 50),
            "Promotional Charges Vouchers": -(price // 10),
        }

    def lazada_return(self, order, line, sku, price, day="20 Sep 2026"):
        for fee, cents in self.unit_lines(price).items():
            self.lazada_line(order, RETURN_LINES[fee], -cents, line, sku, day=day)

    def lazada_invoice(self, order, doc, units, day="2026-09-01", extra=()):
        """One product line per SKU and one line per fee code, exact at document level."""
        products, fees = {}, {"ZF003": 0, "ZF002": 0, "ZD003": 0}
        for sku, price in units:
            qty, cents = products.get(sku, (0, 0))
            products[sku] = (qty + 1, cents + price)
            lines = self.unit_lines(price)
            fees["ZF003"] += lines["Commission"]
            fees["ZF002"] += lines["Payment Fee"]
            fees["ZD003"] += lines["Promotional Charges Vouchers"]
        self.invoice("Lazada", order, doc, day, [(s, q, c) for s, (q, c) in products.items()],
                     [*fees.items(), *extra])

    def lazada_days(self, first="2026-08-01", last="2026-09-20"):
        """A shop-wide charge every second day, as a real statement always has something."""
        day, last = date.fromisoformat(first), date.fromisoformat(last)
        while day <= last:
            text = day.strftime("%d %b %Y")
            self.lazada_line("", "Strategic Seller Program Participation Fee", -100, line="", sku="", day=text, created="")
            day += timedelta(days=2)

    # --- running
    def files(self):
        shopee = self.dir / "shopee.xlsx"
        self.income_workbook(shopee)
        lazada = self.dir / "lazada.csv"
        if self.lazada and not any(r[10] == "" for r in self.lazada):
            self.lazada_days()
        with open(lazada, "w", newline="", encoding="utf-8-sig") as fh:
            csv.writer(fh, delimiter=";").writerows([LAZADA_HEADER, *self.lazada])
        paths = []
        months = sorted({r[0][:7] for r in self.sales} | {"2026-08", "2026-09", "2026-10", "2026-11", "2026-12"})
        for month in months:
            path = self.dir / f"sales_lines_{month}.csv"
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(SALES_HEADER)
                w.writerows(r for r in self.sales if r[0][:7] == month)
                end = self.month_end if month == months[-1] else calendar.monthrange(int(month[:4]), int(month[5:]))[1]
                w.writerow([f"{month}-{end}", "IV", f"IV-S{month}", "1", "S1", "shopify", "", "FAKE-LOC", "", "SKU-S", "x",
                            "product", "1.00", "1.00", "0.00", "1.00"])
            paths.append(path)
        settings = self.dir / "settings.json"
        settings.write_text(json.dumps(self.settings), encoding="utf-8")
        return shopee, lazada, paths, settings

    def run_match(self, out="out", expect=0, drop_months=(), more=()):
        shopee, lazada, sales, settings = self.files()
        sales = [p for p in sales if p.stem[-7:] not in drop_months]
        argv = ["--settings", str(settings), "--out", str(self.dir / out), "--autocount-read-on", self.read_on,
                "--statements-to", self.statements_to, *more, "--sales-lines", *map(str, sales)]
        if self.shopee:
            argv += ["--shopee", str(shopee), *map(str, self.more_shopee)]
        if self.lazada:
            argv += ["--lazada", str(lazada)]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = mm.main(argv)
        self.stdout, self.stderr = stdout.getvalue(), stderr.getvalue()
        self.assertEqual(code, expect, self.stdout + self.stderr)
        self.out = self.dir / out

    def table(self, name, key="Order number"):
        with open(self.out / name, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        return {r[key]: r for r in rows} if key else rows

    def order(self, number):
        return self.table("orders.csv")[number]

    def listed(self, number):
        return self.table("returns_not_credited.csv").get(number)


class ShopeeTest(Case):
    def full_refund(self, order="2609FAKE000001", doc="IV-1", price=10900):
        self.shopee_order(order, refund_id="R1", price=price, refund=-price, ship=-250, rsf=-300)
        self.invoice("Shopee", order, doc, "2026-09-01", [("SKU-A", 1, price)])

    def test_clean_order_matches(self):
        self.shopee_order("2609FAKE000009", price=5450, ship=-218, commission=-327, voucher=-545)
        self.invoice("Shopee", "2609FAKE000009", "IV-9", "2026-09-01", [("SKU-A", 1, 5450)],
                     [("ZF010", -218), ("ZF005", -327), ("ZD001", -545)])
        self.run_match()
        row = self.order("2609FAKE000009")
        self.assertEqual((row["Result"], row["AutoCount minus statement"], row["Missing in AutoCount"]), ("matches", "0.00", ""))
        self.assertIsNone(self.listed("2609FAKE000009"))

    def test_full_refund_with_a_bare_invoice_is_an_exact_match(self):
        self.full_refund()
        self.run_match()
        row = self.order("2609FAKE000001")
        self.assertEqual(row["Result"], "return not booked")
        self.assertEqual(row["AutoCount minus statement"], "105.05")  # 100.00 on the invoice, payout -5.05 ex GST
        listed = self.listed("2609FAKE000001")
        self.assertEqual(listed["Decision"], "Exact match")
        self.assertEqual(listed["Why held"], "")
        self.assertEqual(listed["Group"], "A. Shopee full refund, nothing booked")
        self.assertEqual((listed["Refund incl GST"], listed["Refund ex GST"]), ("109.00", "100.00"))
        self.assertEqual(listed["Fees kept by the platform incl GST"], "5.50")

    def test_one_cent_off_is_held_and_never_exact(self):
        self.full_refund()
        self.sales[-1][13] = "100.01"
        self.run_match(expect=1)
        self.assertEqual(self.order("2609FAKE000001")["Result"], "no reason found")
        listed = self.listed("2609FAKE000001")
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("does not equal the refund to the cent", listed["Why held"])

    def test_refund_already_booked_as_a_line_is_never_listed_for_a_credit_note(self):
        self.shopee_order("2609FAKE000002", refund_id="R", price=10900, refund=-2180, ship=-218, rsf=-109)
        self.invoice("Shopee", "2609FAKE000002", "IV-2", "2026-09-01", [("SKU-A", 5, 10900)],
                     [("ZF008", -2180), ("ZF010", -218)])
        self.run_match()
        row = self.order("2609FAKE000002")
        self.assertEqual(row["Result"], "refund already booked as a line")
        self.assertEqual(row["AutoCount minus statement"], "1.00")
        self.assertEqual(row["Missing in AutoCount"], "return shipping -1.09")
        self.assertIsNone(self.listed("2609FAKE000002"))

    def test_refund_line_on_a_full_refund_is_still_never_listed(self):
        self.shopee_order("2609FAKE000003", refund_id="R", price=10900, refund=-10900, ship=-218)
        self.invoice("Shopee", "2609FAKE000003", "IV-3", "2026-09-01", [("SKU-A", 1, 10900)],
                     [("ZF008", -10900), ("ZF010", -218)])
        self.run_match()
        self.assertEqual(self.order("2609FAKE000003")["Result"], "refund already booked as a line")
        self.assertIsNone(self.listed("2609FAKE000003"))

    def test_part_refund_is_held_because_the_statement_names_no_item(self):
        self.shopee_order("2609FAKE000004", refund_id="R", price=10900, refund=-5450, ship=-218)
        self.invoice("Shopee", "2609FAKE000004", "IV-4", "2026-09-01", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)],
                     [("ZF010", -218)])
        self.run_match()
        self.assertEqual(self.order("2609FAKE000004")["Result"], "return not booked")
        listed = self.listed("2609FAKE000004")
        self.assertEqual((listed["Decision"], listed["Group"]), ("Held", "C. Shopee part refund, nothing booked"))
        self.assertIn("does not say which item", listed["Why held"])

    def test_part_refund_names_the_fees_shopee_worked_out_again(self):
        # After a part refund the statement shows smaller fees; the invoice still has the first ones.
        self.shopee_order("2609FAKE000004", refund_id="R", price=10900, refund=-5450, ship=-218, voucher=-545)
        self.invoice("Shopee", "2609FAKE000004", "IV-4", "2026-09-01", [("SKU-A", 1, 5450), ("SKU-B", 1, 6540)],
                     [("ZF010", -218), ("ZD001", -1090)])
        self.sale_row("Shopee", "2609FAKE000004", "IV-4", "2026-09-01", "discount", "ZB002", 1, ex(-1090))
        self.run_match()
        row = self.order("2609FAKE000004")
        self.assertEqual((row["Result"], row["AutoCount minus statement"]), ("return not booked", "45.00"))
        self.assertIn("worked out its fees and voucher again after the refund (-5.00 ex GST)", row["Note"])
        self.assertEqual(self.listed("2609FAKE000004")["Decision"], "Held")

    def test_part_refund_whose_sale_price_differs_has_no_reason(self):
        self.shopee_order("2609FAKE000004", refund_id="R", price=10900, refund=-5450, ship=-218)
        self.invoice("Shopee", "2609FAKE000004", "IV-4", "2026-09-01", [("SKU-A", 1, 10791)], [("ZF010", -218)])
        self.run_match(expect=1)
        self.assertEqual(self.order("2609FAKE000004")["Result"], "no reason found")

    def test_full_refund_on_an_invoice_that_still_has_its_fees_is_held(self):
        self.shopee_order("2609FAKE000005", refund_id="R", price=10900, refund=-10900, ship=-218)
        self.invoice("Shopee", "2609FAKE000005", "IV-5", "2026-09-01", [("SKU-A", 1, 10900)], [("ZF010", -218)])
        self.run_match()
        listed = self.listed("2609FAKE000005")
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("still has its fee lines", listed["Why held"])

    def test_two_invoices_for_one_order_are_held(self):
        self.shopee_order("2609FAKE000006", refund_id="R", price=10900, refund=-10900, ship=-218)
        self.invoice("Shopee", "2609FAKE000006", "IV-6", "2026-09-01", [("SKU-A", 1, 5450)])
        self.invoice("Shopee", "2609FAKE000006", "IV-6B", "2026-09-02", [("SKU-B", 1, 5450)])
        self.run_match()
        listed = self.listed("2609FAKE000006")
        self.assertEqual((listed["Decision"], listed["Invoice"]), ("Held", "IV-6, IV-6B"))
        self.assertIn("more than one invoice", listed["Why held"])

    def test_refund_with_its_credit_note_is_not_listed(self):
        self.full_refund()
        self.invoice("Shopee", "2609FAKE000001", "CN-1", "2026-09-20", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_match()
        row = self.order("2609FAKE000001")
        self.assertEqual((row["Result"], row["Credit note"]), ("return credited, fees kept by the platform", "CN-1"))
        self.assertIsNone(self.listed("2609FAKE000001"))

    def test_late_affiliate_fee_is_the_reason(self):
        self.shopee_order("2609FAKE000007", price=10900, ship=-218, ams=-545)
        self.invoice("Shopee", "2609FAKE000007", "IV-7", "2026-09-01", [("SKU-A", 1, 10900)], [("ZF010", -218)])
        self.run_match()
        row = self.order("2609FAKE000007")
        self.assertEqual((row["Result"], row["AutoCount minus statement"]), ("affiliate fee not booked", "5.00"))

    def any_statement(self):
        """One clean order, so the run has a Shopee statement."""
        self.shopee_order("2609FAKE000011", price=1090)
        self.invoice("Shopee", "2609FAKE000011", "IV-11", "2026-09-01", [("SKU-A", 1, 1090)], [("ZF010", 0)])

    def test_cancelled_order_with_its_credit_note_matches_without_a_statement(self):
        self.any_statement()
        self.invoice("Shopee", "2609FAKE000008", "IV-8", "2026-09-01", [("SKU-A", 1, 10900)])
        self.invoice("Shopee", "2609FAKE000008", "CN-8", "2026-09-02", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_match()
        self.assertEqual(self.order("2609FAKE000008")["Result"], "matches")

    def test_order_without_a_statement_that_lost_its_fees_is_listed_and_held(self):
        self.any_statement()
        self.invoice("Shopee", "2612FAKE000001", "IV-N", "2026-12-01", [("SKU-A", 1, 10900)])
        self.run_match()
        self.assertEqual(self.order("2612FAKE000001")["Result"], "not on a statement yet")
        listed = self.listed("2612FAKE000001")
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("looks like a full refund", listed["Why held"])
        self.assertIsNone(self.listed("2612FAKENEWEST"))


class ShopeeAdjustmentTest(Case):
    """What Shopee takes back after the payout is on the workbook's Adjustment sheet, not on the Income sheet."""

    ORDER = "2609FAKE000001"
    AFTER = "Shopee refund after the payout, nothing booked"

    def paid_order(self, extra=()):
        self.shopee_order(self.ORDER, price=10900, commission=-1090)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-09-01", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], [("ZF004", -1090), *extra])

    def test_refund_after_the_payout_is_listed_and_held(self):
        for kind, reason in ((REFUND_AFTER, ""), (COMPENSATION, DEDUCTION)):
            with self.subTest(kind=kind):
                self.setUp()
                self.paid_order()
                self.adjust(self.ORDER, -5450, kind, reason)
                self.run_match()
                row = self.order(self.ORDER)
                self.assertEqual((row["Result"], row["AutoCount minus statement"]), ("return not booked", "50.00"))
                listed = self.listed(self.ORDER)
                self.assertEqual((listed["Group"], listed["Decision"]), (self.AFTER, "Held"))
                self.assertIn("does not name the item", listed["Why held"])
                self.assertEqual((listed["Refund incl GST"], listed["Refund ex GST"], listed["Refund date"], listed["Returned items"]),
                                 ("54.50", "50.00", "2026-09-19", ""))

    def test_handling_fee_has_its_own_reason_and_is_no_return(self):
        self.paid_order()
        self.adjust(self.ORDER, -447, COMPENSATION, HANDLING)
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual((row["Result"], row["Missing in AutoCount"]), ("return handling fee not booked", "return handling fee -4.47"))
        self.assertIsNone(self.listed(self.ORDER))

    def test_handling_fee_counts_as_kept_on_an_exact_match(self):
        ShopeeTest.full_refund(self)
        self.adjust(self.ORDER, -447, COMPENSATION, HANDLING)
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Decision"], listed["Fees kept by the platform incl GST"]), ("Exact match", "9.97"))
        self.assertIn("return handling fee -4.47", self.order(self.ORDER)["Missing in AutoCount"])

    def test_later_refund_is_not_hidden_by_the_line_of_an_earlier_one(self):
        self.shopee_order(self.ORDER, refund_id="R1", price=10900, refund=-2180, commission=-1090)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-09-01", [("SKU-A", 2, 10900)], [("ZF004", -1090), ("ZF008", -2180)])
        self.adjust(self.ORDER, -3270, COMPENSATION, DEDUCTION)
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "refund booked as a line, a later refund is not")
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Decision"], listed["Refund incl GST"]), ("Held", "32.70"))
        self.assertIn("earlier refund is already on the invoice", listed["Why held"])

    def test_later_refund_the_plugin_added_to_its_line_is_not_listed(self):
        for first in (2180, 0):
            with self.subTest(first=first):
                self.setUp()
                self.shopee_order(self.ORDER, refund_id="R1" if first else "", price=10900, refund=-first, commission=-1090)
                self.invoice("Shopee", self.ORDER, "IV-1", "2026-09-01", [("SKU-A", 2, 10900)],
                             [("ZF004", -1090), ("ZF008", -first - 3270)])
                self.adjust(self.ORDER, -3270)
                self.run_match()
                self.assertEqual(self.order(self.ORDER)["Result"], "refund already booked as a line")
                self.assertIsNone(self.listed(self.ORDER))

    def test_refund_after_the_payout_with_its_credit_note_matches(self):
        self.paid_order()
        self.adjust(self.ORDER, -5450)
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-09-25", [("SKU-B", 1, 5450)], doc_type="CN")
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "matches")
        self.assertIsNone(self.listed(self.ORDER))

    def test_credited_refund_after_the_payout_is_not_listed_while_another_charge_is_missing(self):
        self.shopee_order(self.ORDER, price=10900, commission=-1090, ams=-327)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-09-01", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], [("ZF004", -1090)])
        self.adjust(self.ORDER, -5450)
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-09-25", [("SKU-B", 1, 5450)], doc_type="CN")
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "affiliate fee not booked")
        self.assertIsNone(self.listed(self.ORDER))

    def test_whole_credit_note_covers_a_full_refund_after_the_payout(self):
        self.paid_order()
        self.adjust(self.ORDER, -10900)
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-09-25", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], [("ZF004", -1090)], doc_type="CN")
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "return credited, fees kept by the platform")
        self.assertIsNone(self.listed(self.ORDER))

    def test_refund_taken_off_the_invoice_under_an_unknown_code_is_shown_to_a_person(self):
        # No credit note and no refund line the tool knows, yet the totals agree: never decide that by itself.
        self.paid_order(extra=[("ZF099", -5450)])
        self.adjust(self.ORDER, -5450)
        self.run_match(expect=1)
        self.assertEqual(self.order(self.ORDER)["Result"], "no reason found")
        self.assertEqual(self.listed(self.ORDER)["Decision"], "Held")
        self.assertIn("does not match the statement", self.listed(self.ORDER)["Why held"])

    def test_second_refund_stays_listed_when_only_the_first_is_credited(self):
        self.shopee_order(self.ORDER, refund_id="R1", price=10900, refund=-2180, commission=-1090)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-09-01", [("SKU-A", 1, 8720), ("SKU-B", 1, 2180)], [("ZF004", -1090)])
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-09-10", [("SKU-B", 1, 2180)], doc_type="CN")
        self.adjust(self.ORDER, -3270)
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "return not booked")
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Decision"], listed["Refund incl GST"], listed["Group"]), ("Held", "32.70", self.AFTER))

    def test_unknown_adjustment_stops_the_run(self):
        for kind, reason in (("Brand New Adjustment", ""), (COMPENSATION, "(MP) Something new for order {}"), (COMPENSATION, "")):
            with self.subTest(kind=kind, reason=reason):
                self.setUp()
                self.paid_order()
                self.adjust(self.ORDER, -100, kind, reason)
                self.run_match(expect=2)
                self.assertIn("unknown adjustment", self.stderr)
                self.assertNotIn(self.ORDER, self.stderr)

    def test_refund_before_the_sale_is_paid_out_is_listed_and_held(self):
        ShopeeTest.full_refund(self)  # any paid order, so that the workbook has a sale
        number, before_start = "260901FAKE0003", "260715FAKE0004"
        self.invoice("Shopee", number, "IV-3", "2026-09-01", [("SKU-B", 1, 10900)], [("ZF004", -1090)])
        self.adjust(number, -5450)
        self.adjust(before_start, -447, COMPENSATION, HANDLING)
        self.run_match()
        self.assertEqual(self.order(number)["Result"], "not on a statement yet")
        listed = self.listed(number)
        self.assertEqual((listed["Decision"], listed["Refund incl GST"]), ("Held", "54.50"))
        self.assertIn("sale is not on a statement yet", listed["Why held"])
        self.assertNotIn(before_start, self.table("orders.csv"))
        self.invoice("Shopee", number, "CN-3", "2026-09-25", [("SKU-B", 1, 10900)], [("ZF004", -1090)], doc_type="CN")
        self.run_match()
        self.assertIsNone(self.listed(number))
        self.adjust("NODATE00000001", -100)
        self.run_match(expect=2)
        self.assertIn("no date in its number", self.stderr)

    def read(self, *books):
        paths = []
        for n, options in enumerate(books):
            paths.append(self.dir / f"income{n}.xlsx")
            self.income_workbook(paths[-1], **options)
        return ms.read_shopee(paths)

    def test_overlapping_workbooks_count_an_adjustment_once_and_keep_true_repeats(self):
        self.paid_order()
        self.adjust(self.ORDER, -447, COMPENSATION, HANDLING)
        self.adjust(self.ORDER, -447, COMPENSATION, HANDLING)
        one = self.adjustments[:1]
        for books, cents in ((({"adjustments": one}, {"adjustments": one}), -447), (({}, {"adjustments": one}), -894)):
            with self.subTest(cents=cents):
                lines = self.read(*books).orders[self.ORDER].lines
                self.assertEqual(sum(l.cents for l in lines if l.kind == ms.HANDLING), cents)

    def test_a_workbook_that_could_hide_money_stops(self):
        self.paid_order()
        self.adjust(self.ORDER, -5450)
        for options, text in (({"sheets": ("Adjustment",)}, "Adjustment"), ({"sheets": ("New money",)}, "New money"),
                              ({"total": -9999}, "add up")):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ms.StatementError, text):
                    self.read(options)


class CreditedReturnTest(Case):
    """A second run, after credit notes were made: what is credited is not listed again."""

    ORDER = "900000000000001"
    SHOPEE = "2609FAKE000001"

    def credit(self, units, fees=True):
        """A Lazada credit note for (sku, price) units, with the fees given back or for the items only."""
        products, back = [], Counter()
        for sku, price in units:
            products.append((sku, 1, price))
            for fee, code in (("Commission", "ZF003"), ("Payment Fee", "ZF002"), ("Promotional Charges Vouchers", "ZD003")):
                back[code] += self.unit_lines(price)[fee]
        self.invoice("Lazada", self.ORDER, "CN-L1", "2026-09-21", products, back.items() if fees else (), doc_type="CN")

    def assert_done(self, number, result="matches"):
        self.assertEqual(self.order(number)["Result"], result)
        self.assertIsNone(self.listed(number))

    def test_lazada_part_return_credited_with_its_fees(self):
        LazadaTest.one_of_two(self)
        self.credit([("SKU-B", 21800)])
        self.run_match()
        self.assert_done(self.ORDER)

    def test_lazada_part_return_credited_with_another_amount_still_missing(self):
        LazadaTest.one_of_two(self)
        self.lazada_line(self.ORDER, "Sponsored Affiliates", -1090)
        self.credit([("SKU-B", 21800)])
        self.run_match()
        self.assert_done(self.ORDER, "affiliate fee not booked")

    def test_lazada_credit_note_that_names_no_item_but_ties_is_not_listed_again(self):
        LazadaTest.one_of_two(self)
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-21", "fee", "ZF099", -1, "-166.00", "CN")
        self.run_match()
        self.assert_done(self.ORDER)
        self.assertIn("names no returned item", self.order(self.ORDER)["Note"])

    def test_shopee_refunds_credited_down_to_the_payout(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=10900, refund=-10900, ship=-545)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01", [("SKU-A", 1, 10900)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-20", [("SKU-A", 1, 10900)], [("ZF010", 545)], doc_type="CN")
        part = "2609FAKE000002"
        self.shopee_order(part, refund_id="R2", price=10900, refund=-5450, ship=-218)
        self.invoice("Shopee", part, "IV-2", "2026-09-01", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], [("ZF010", -218)])
        self.invoice("Shopee", part, "CN-2", "2026-09-20", [("SKU-B", 1, 5450)], doc_type="CN")
        self.run_match()
        self.assert_done(self.SHOPEE)
        self.assert_done(part)

    def test_shopee_part_refund_credited_with_an_affiliate_fee_still_missing(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=10900, refund=-5450, ams=-327)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], [("ZF004", 0)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-20", [("SKU-B", 1, 5450)], doc_type="CN")
        self.run_match()
        self.assert_done(self.SHOPEE, "affiliate fee not booked")

    def test_credit_note_that_brings_back_the_lost_fee_lines_leaves_only_the_later_charge(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=10900, refund=-10900, ship=-545)
        self.adjust(self.SHOPEE, -447, COMPENSATION, HANDLING)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01", [("SKU-A", 1, 10900)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-20", [("SKU-A", 1, 10900)], [("ZF010", 545)], doc_type="CN")
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900), ("2", "SKU-B", 21800)])
        self.lazada_return(self.ORDER, "2", "SKU-B", 21800)
        self.lazada_line(self.ORDER, "Customer Return Delivery Fee", -327)
        self.invoice("Lazada", self.ORDER, "IV-L1", "2026-09-01", [("SKU-A", 1, 10900), ("SKU-B", 1, 21800)])
        # Item B less the fees given back, plus the fees kept on item A and the ones charged first on B.
        self.invoice("Lazada", self.ORDER, "CN-L1", "2026-09-21", [("SKU-B", 1, 21800)],
                     [("ZF003", 545), ("ZF002", 218), ("ZD003", 1090)], doc_type="CN")
        self.run_match()
        self.assert_done(self.SHOPEE, "return handling fee not booked")
        self.assert_done(self.ORDER, "return shipping not booked")

    def test_second_lazada_return_after_the_first_was_credited(self):
        for fees in (True, False):
            with self.subTest(fees=fees):
                self.setUp()
                units = [("1", "SKU-A", 10900), ("2", "SKU-B", 21800), ("3", "SKU-C", 5450)]
                self.lazada_sale(self.ORDER, units)
                self.lazada_return(self.ORDER, "2", "SKU-B", 21800)
                self.lazada_return(self.ORDER, "1", "SKU-A", 10900, day="20 Oct 2026")
                self.lazada_invoice(self.ORDER, "IV-L1", [u[1:] for u in units])
                self.credit([("SKU-B", 21800)], fees)
                self.run_match()
                row = self.order(self.ORDER)
                self.assertEqual(row["Result"], "return not booked")
                self.assertEqual("fee refund" in row["Missing in AutoCount"], not fees)
                listed = self.listed(self.ORDER)
                self.assertEqual((listed["Decision"], listed["Returned items"], listed["Refund incl GST"], listed["Refund date"]),
                                 ("Exact match", "SKU-A x1", "109.00", "2026-10-20"))
                self.assertEqual(listed["Group"], "D. Lazada part return, no credit note")

    def two_equal_units(self, second):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900), ("2", "SKU-A", second), ("3", "SKU-A", 10900)])
        self.lazada_return(self.ORDER, "1", "SKU-A", 10900)
        self.lazada_return(self.ORDER, "2", "SKU-A", second, day="20 Oct 2026")
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900), ("SKU-A", second), ("SKU-A", 10900)])
        self.credit([("SKU-A", 10900)], fees=False)
        self.run_match()
        return self.listed(self.ORDER)

    def test_only_the_unit_that_is_not_credited_is_listed(self):
        listed = self.two_equal_units(10900)
        self.assertEqual((listed["Decision"], listed["Returned items"], listed["Refund incl GST"]), ("Exact match", "SKU-A x1", "109.00"))

    def test_units_sold_at_different_prices_are_held_when_one_is_credited(self):
        listed = self.two_equal_units(8720)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("different prices", listed["Why held"])

    def test_whole_credit_note_against_a_part_return_has_no_reason(self):
        LazadaTest.one_of_two(self)
        self.credit([("SKU-A", 10900), ("SKU-B", 21800)])
        self.run_match(expect=1)
        self.assertEqual(self.order(self.ORDER)["Result"], "no reason found")

    def test_shopee_item_credited_before_the_refund_is_never_an_exact_match(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=10900, refund=-10900, ship=-250)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01", [("SKU-A", 1, 10900), ("SKU-C", 1, 5450)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-02", [("SKU-C", 1, 5450)], doc_type="CN")
        self.run_match()
        listed = self.listed(self.SHOPEE)
        self.assertEqual((listed["Decision"], listed["Returned items"]), ("Held", "SKU-A x1"))
        self.assertIn("already has a credit note", listed["Why held"])

    def test_credit_note_without_an_invoice_is_named_and_holds_the_same_item(self):
        # A mistyped order number: the real order must not stay an exact match.
        ShopeeTest.full_refund(self)
        ShopeeTest.full_refund(self, order="2609FAKE000005", doc="IV-5")
        next(r for r in self.sales if r[2] == "IV-5")[9] = "SKU-OTHER"
        wrong = "2609FAKE00000I"
        self.invoice("Shopee", wrong, "CN-1", "2026-09-20", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_match()
        self.assertEqual(self.order(wrong)["Result"], "credit note without an invoice")
        listed = self.listed(self.SHOPEE)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("..000I", listed["Why held"])
        self.assertEqual(self.listed("2609FAKE000005")["Decision"], "Exact match")

    def test_credit_note_without_an_invoice_that_names_no_item_holds_the_platform(self):
        ShopeeTest.full_refund(self)
        LazadaTest.one_of_two(self)
        self.sale_row("Shopee", "2609FAKE00000I", "CN-1", "2026-09-20", "fee", "ZF099", -1, "-100.00", "CN")
        self.run_match()
        self.assertEqual(self.listed(self.SHOPEE)["Decision"], "Held")
        self.assertEqual(self.listed(self.ORDER)["Decision"], "Exact match")


class LazadaTest(Case):
    ORDER = "900000000000001"

    def one_of_two(self, returned="B", **invoice):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900), ("2", "SKU-B", 21800)])
        self.lazada_return(self.ORDER, "2", "SKU-" + returned, 21800)
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900), ("SKU-B", 21800)], **invoice)

    def test_part_return_is_an_exact_match_for_the_returned_item_only(self):
        self.one_of_two()
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual(row["Result"], "return not booked")
        self.assertEqual(row["AutoCount minus statement"], "166.00")  # 200.00 less the 17% fees given back
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Decision"], listed["Why held"]), ("Exact match", ""))
        self.assertEqual(listed["Group"], "D. Lazada part return, no credit note")
        self.assertEqual((listed["Returned items"], listed["Refund incl GST"]), ("SKU-B x1", "218.00"))
        self.assertEqual(listed["Refund date"], "2026-09-20")

    def test_one_of_three_equal_units(self):
        self.lazada_sale(self.ORDER, [(str(n), "SKU-A", 10900) for n in (1, 2, 3)])
        self.lazada_return(self.ORDER, "2", "SKU-A", 10900)
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)] * 3)
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Decision"], listed["Returned items"]), ("Exact match", "SKU-A x1"))

    def test_credit_note_for_another_item_does_not_cover_the_return(self):
        self.one_of_two()
        # SKU-C was cancelled before delivery: invoiced and credited, never on the statement.
        self.sale_row("Lazada", self.ORDER, "IV-L1", "2026-09-01", "product", "SKU-C", 1, "50.00")
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-02", "product", "SKU-C", -1, "-50.00", "CN")
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Group"], "E. Lazada part return, credit note is for another item")
        self.assertEqual((listed["Decision"], listed["Returned items"]), ("Exact match", "SKU-B x1"))

    def test_credit_note_for_a_cancelled_unit_of_the_same_item_does_not_cover_the_return(self):
        # Two SKU-B were invoiced: one was cancelled and credited, the other was delivered and came back.
        self.one_of_two()
        self.sale_row("Lazada", self.ORDER, "IV-L1", "2026-09-01", "product", "SKU-B", 1, ex(21800))
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-02", "product", "SKU-B", -1, ex(-21800), "CN")
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "return not booked")
        self.assertEqual(self.listed(self.ORDER)["Returned items"], "SKU-B x1")

    def test_part_return_with_its_own_credit_note_is_not_listed(self):
        self.one_of_two()
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-21", "product", "SKU-B", -1, ex(-21800), "CN")
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual(row["Result"], "return credited, fee refunds not booked")
        self.assertIsNone(self.listed(self.ORDER))

    def test_full_return_with_its_credit_note(self):
        units = [("SKU-A", 10900)]
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_return(self.ORDER, "1", "SKU-A", 10900)
        self.lazada_line(self.ORDER, "Customer Return Delivery Fee", -327)
        self.lazada_invoice(self.ORDER, "IV-L1", units)
        for row in [r for r in self.sales if r[2] == "IV-L1"]:
            self.sales.append([*row[:1], "CN", "CN-L1", *row[3:12], "-1.00", *[self.negate(v) for v in row[13:]]])
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual(row["Result"], "return credited, fees kept by the platform")
        self.assertEqual(row["Missing in AutoCount"], "return shipping -3.27")
        self.assertIsNone(self.listed(self.ORDER))

    @staticmethod
    def negate(text):
        return text[1:] if text.startswith("-") else text if text == "0.00" else "-" + text

    def test_credit_note_before_the_statement_shows_the_return(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)])
        for row in [r for r in self.sales if r[2] == "IV-L1"]:
            self.sales.append([*row[:1], "CN", "CN-L1", *row[3:12], "-1.00", *[self.negate(v) for v in row[13:]]])
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "credit note, return not on a statement yet")

    def test_early_credit_note_whose_invoice_does_not_match_has_no_reason(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        for doc_type, sign in (("IV", 1), ("CN", -1)):
            self.invoice("Lazada", self.ORDER, doc_type + "-L1", "2026-09-01", [("SKU-A", 1, 10900)], [("ZF003", -109)], doc_type)
        self.run_match(expect=1)
        self.assertEqual(self.order(self.ORDER)["Result"], "no reason found")

    def test_credit_note_for_an_item_the_statement_still_shows_as_sold_has_no_reason(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900), ("2", "SKU-B", 21800)])
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900), ("SKU-B", 21800)])
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-21", "product", "SKU-B", -1, ex(-21800), "CN")
        self.run_match(expect=1)
        self.assertEqual(self.order(self.ORDER)["Result"], "no reason found")

    def test_units_on_the_invoice_that_differ_from_the_statement_are_held(self):
        self.one_of_two()
        next(r for r in self.sales if r[2] == "IV-L1" and r[9] == "SKU-B")[12] = "2.00"
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("the units of SKU-B on the invoice and the statement differ", listed["Why held"])

    def test_rebate_with_no_mapping_is_the_reason_and_its_reversal_counts(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_line(self.ORDER, "Seller Virtual Credit-LazCoins Discount Rebate", 218)
        self.lazada_line(self.ORDER, "Reversal of Seller Virtual Credit-LazCoins Discount Rebate", -109)
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)])
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual((row["Result"], row["AutoCount minus statement"]), ("LazCoins rebate not booked", "-1.00"))
        self.assertEqual(row["Missing in AutoCount"], "LazCoins rebate +1.09")

    REBATE = "Seller Virtual Credit-LazCoins Discount Rebate"

    def test_rebate_the_plugin_books_itself_is_never_reported_as_missing(self):
        # On its own line, or added to a fee code already in use: only the total can tell.
        own, shared = self.ORDER, "900000000000002"
        for number in (own, shared):
            self.lazada_sale(number, [("1", "SKU-A", 10900)])
            self.lazada_line(number, self.REBATE, 218)
            self.lazada_line(number, "Product 360 Boost", -109)
        self.lazada_invoice(own, "IV-L1", [("SKU-A", 10900)], extra=[("ZF030", 218), ("ZF031", -109)])
        self.lazada_invoice(shared, "IV-L2", [("SKU-A", 10900)])
        fee = next(r for r in self.sales if r[2] == "IV-L2" and r[9] == "ZF003")
        fee[13] = ex(-545 + 218 - 109)
        self.run_match()
        for number in (own, shared):
            row = self.order(number)
            self.assertEqual((row["Result"], row["Missing in AutoCount"]), ("matches", ""))

    def test_only_the_part_the_plugin_did_not_book_is_missing(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_line(self.ORDER, self.REBATE, 218)
        self.lazada_line(self.ORDER, "Product 360 Boost", -109)
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)], extra=[("ZF030", 218)])
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual((row["Result"], row["Missing in AutoCount"]), ("Product 360 Boost not booked", "Product 360 Boost -1.09"))

    def test_return_on_an_order_whose_rebate_the_plugin_booked_misses_only_the_reversal(self):
        self.one_of_two(extra=[("ZF030", 436)])
        self.lazada_line(self.ORDER, self.REBATE, 436)
        self.lazada_line(self.ORDER, "Reversal of " + self.REBATE, -218, "2", "SKU-B", day="20 Sep 2026")
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual(row["Result"], "return not booked")
        self.assertIn("LazCoins rebate reversal -2.18", row["Missing in AutoCount"])
        self.assertNotIn("LazCoins rebate +", row["Missing in AutoCount"])
        self.assertEqual(self.listed(self.ORDER)["Decision"], "Exact match")

    def test_booked_rebate_is_seen_through_the_rounding_of_a_credit_note(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_line(self.ORDER, self.REBATE, 218)
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)], extra=[("ZF030", 218)])
        self.sale_row("Lazada", self.ORDER, "IV-L1", "2026-09-01", "product", "SKU-C", 1, "50.01")
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-02", "product", "SKU-C", -1, "-50.00", "CN")
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "rounding between the invoice and its credit note")

    def test_early_credit_note_on_an_order_whose_rebate_the_plugin_booked(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_line(self.ORDER, self.REBATE, 218)
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)], extra=[("ZF030", 218)])
        for row in [r for r in self.sales if r[2] == "IV-L1"]:
            self.sales.append([*row[:1], "CN", "CN-L1", *row[3:12], "-1.00", *[self.negate(v) for v in row[13:]]])
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "credit note, return not on a statement yet")

    def test_late_affiliate_fee_and_booked_affiliate_fee(self):
        for order, doc, extra in ((self.ORDER, "IV-L1", ()), ("900000000000002", "IV-L2", [("ZF011", -981)])):
            self.lazada_sale(order, [("1", "SKU-A", 10900)])
            self.lazada_line(order, "Sponsored Affiliates", -1090)
            self.lazada_line(order, "SVC-Sponsored Affiliate Rebate", 109)
            self.lazada_invoice(order, doc, [("SKU-A", 10900)], extra=extra)
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "affiliate fee not booked")
        self.assertEqual(self.order(self.ORDER)["AutoCount minus statement"], "9.00")
        self.assertEqual(self.order("900000000000002")["Result"], "matches")

    def test_affiliate_fee_given_back_after_it_was_booked(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_line(self.ORDER, "Sponsored Affiliates", -1090)
        self.lazada_line(self.ORDER, "Sponsored Affiliates Refund", 1090)
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)], extra=[("ZF011", -1090)])
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual((row["Result"], row["AutoCount minus statement"]), ("affiliate fee refund not booked", "-10.00"))

    def test_one_cent_between_an_invoice_and_its_part_credit_note_is_rounding_and_is_held(self):
        # AutoCount rounds each document by itself, so two documents can be one cent off together.
        self.one_of_two()
        self.sale_row("Lazada", self.ORDER, "IV-L1", "2026-09-01", "product", "SKU-C", 1, "50.01")
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-02", "product", "SKU-C", -1, "-50.00", "CN")
        self.run_match()
        self.assertIn("0.01 ex GST of rounding", self.order(self.ORDER)["Note"])
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("rounding", listed["Why held"])

    def test_one_cent_of_rounding_without_a_return_is_its_own_reason(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)])
        self.sale_row("Lazada", self.ORDER, "IV-L1", "2026-09-01", "product", "SKU-C", 1, "50.01")
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-02", "product", "SKU-C", -1, "-50.00", "CN")
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "rounding between the invoice and its credit note")

    def test_customer_shipping_left_from_a_cancelled_item_is_named_and_held(self):
        # The credit note for a cancelled item takes back the item but not the shipping the customer paid for it.
        self.one_of_two(extra=[("ZF021", 218)])
        self.lazada_line(self.ORDER, "Shipping Fee (Paid By Customer)", 109)
        self.sale_row("Lazada", self.ORDER, "IV-L1", "2026-09-01", "product", "SKU-C", 1, "50.00")
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-02", "product", "SKU-C", -1, "-50.00", "CN")
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual(row["Result"], "return not booked")
        self.assertIn("1.00 ex GST of shipping paid by the customer for a cancelled item", row["Note"])
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("cancelled item", listed["Why held"])

    def test_two_cents_between_an_invoice_and_its_part_credit_note_is_not_rounding(self):
        self.one_of_two()
        self.sale_row("Lazada", self.ORDER, "IV-L1", "2026-09-01", "product", "SKU-C", 1, "50.02")
        self.sale_row("Lazada", self.ORDER, "CN-L1", "2026-09-02", "product", "SKU-C", -1, "-50.00", "CN")
        self.run_match(expect=1)
        self.assertEqual(self.order(self.ORDER)["Result"], "no reason found")

    def test_gap_that_fits_no_rule_fails_the_run_and_names_the_order(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)], extra=[("ZF099", -777)])
        self.run_match(expect=1)
        self.assertEqual(self.order(self.ORDER)["Result"], "no reason found")
        self.assertIn("Lazada ..0001", self.stdout)
        self.assertNotIn(self.ORDER, self.stdout)
        self.assertEqual(json.loads((self.out / "summary.json").read_text())["status"], "unexplained")

    def test_unexplained_gap_on_a_returned_order_is_held(self):
        self.one_of_two(extra=[("ZF099", -777)])
        self.run_match(expect=1)
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("rest of the invoice does not match", listed["Why held"])

    def test_returned_item_not_on_the_invoice_is_held(self):
        self.one_of_two(returned="X")
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("not on the invoice", listed["Why held"])

    def test_refund_amount_that_differs_from_the_sale_is_held(self):
        self.one_of_two()
        row = next(r for r in self.lazada if r[3] == "Reversal Item Price")
        row[4] = "-217.99"
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("refund is not the price the item was sold at", listed["Why held"])

    def test_full_return_without_its_credit_note_waits_for_the_plugin(self):
        # Full Lazada returns are credited by the plugin some days later; ours would be the second one.
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.lazada_return(self.ORDER, "1", "SKU-A", 10900)
        self.lazada_invoice(self.ORDER, "IV-L1", [("SKU-A", 10900)])
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "return not booked")
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Decision"], listed["Group"]), ("Held", "Lazada full return, no credit note"))
        self.assertIn("credits full Lazada returns itself", listed["Why held"])

    def test_an_item_refunded_twice_on_the_statement_is_held(self):
        self.one_of_two()
        self.lazada_return(self.ORDER, "2", "SKU-B", 21800, day="21 Sep 2026")
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("refund is not the price the item was sold at", listed["Why held"])

    def test_invoice_line_one_cent_off_is_held(self):
        self.one_of_two()
        for row in self.sales:
            if row[2] == "IV-L1" and row[9] in ("SKU-A", "SKU-B"):  # total unchanged, a cent moved between lines
                row[13] = {"SKU-A": "100.01", "SKU-B": "199.99"}[row[9]]
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("0.01 away", listed["Why held"])

    def test_part_return_on_an_invoice_without_fees_is_held(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 1090), ("2", "SKU-B", 21800)])
        self.lazada_return(self.ORDER, "2", "SKU-B", 21800)
        self.invoice("Lazada", self.ORDER, "IV-L1", "2026-09-01", [("SKU-A", 1, 1090), ("SKU-B", 1, 21800)])
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "return not booked")
        listed = self.listed(self.ORDER)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("no fee lines", listed["Why held"])

    def august_order(self, number, doc, line):
        """Two items, vouchers and LazCoins booked as one line (`line` cents, GST included), other fees as usual."""
        self.lazada_sale(number, [("1", "SKU-A", 10900), ("2", "SKU-B", 21800)], created="05 Aug 2026")
        self.lazada_line(number, "LazCoins Discount", -500, created="05 Aug 2026")
        self.invoice("Lazada", number, doc, "2026-08-05", [("SKU-A", 1, 10900), ("SKU-B", 1, 21800)],
                     [("ZF003", -545 - 1090), ("ZF002", -218 - 436), ("ZA003", line)])

    def test_august_line_is_filled_in_from_the_statement_and_its_return_is_held(self):
        order, plain = self.ORDER, "900000000000002"
        for number, doc in ((order, "IV-L1"), (plain, "IV-L2")):
            self.august_order(number, doc, -1090 - 2180 - 500)
        self.lazada_return(order, "2", "SKU-B", 21800)
        self.run_match()
        self.assertEqual(self.order(plain)["Result"], "matches")
        self.assertIn("fill-in", self.order(plain)["Note"])
        split = [r for r in self.table("fee_split.csv", key=None) if r["Order number"] == plain]
        # Only what the one line replaced: commission and payment fee have their own lines. The parts
        # without GST (-30.00, -4.59) add up to the booked -34.59.
        self.assertEqual([(r["Fee"], r["Amount incl GST"], r["Amount ex GST"]) for r in split],
                         [("LazCoins Discount", "-5.00", "-4.59"), ("Promotional Charges Vouchers", "-32.70", "-30.00")])
        listed = self.listed(order)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("August", listed["Why held"])

    def test_august_split_takes_up_the_cent_of_rounding(self):
        self.august_order(self.ORDER, "IV-L1", -1090 - 2180 - 500)
        line = next(r for r in self.sales if r[9] == "ZA003")
        other = next(r for r in self.sales if r[9] == "ZF003" and r[2] == "IV-L1")
        line[13], other[13] = "-34.58", "-15.01"  # AutoCount spreads the cent; the document still ties
        self.run_match()
        split = self.table("fee_split.csv", key=None)
        self.assertEqual([r["Amount ex GST"] for r in split], ["-4.59", "-29.99"])

    def test_august_line_the_statement_cannot_split_is_left_empty(self):
        self.august_order(self.ORDER, "IV-L1", -1090 - 2180 - 500)
        line = next(r for r in self.sales if r[9] == "ZA003")
        other = next(r for r in self.sales if r[9] == "ZF003" and r[2] == "IV-L1")
        line[13], other[13] = "-30.00", "-19.59"
        self.run_match()
        self.assertEqual(self.table("fee_split.csv", key=None), [])
        self.assertIn("does not add up", self.order(self.ORDER)["Note"])

    def test_that_code_after_its_last_day_is_not_split(self):
        self.august_order(self.ORDER, "IV-L1", -1090 - 2180 - 500)
        for row in [r for r in self.sales if r[2] == "IV-L1"]:
            row[0] = "2026-08-11"
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Note"], "")
        self.assertEqual(self.table("fee_split.csv", key=None), [])
        for row in [r for r in self.sales if r[2] == "IV-L1"]:
            row[0] = "2026-08-10"  # the last day itself is split
        self.run_match()
        self.assertEqual(len(self.table("fee_split.csv", key=None)), 2)

    def test_august_line_with_nothing_on_the_statement_to_split(self):
        self.lazada_line(self.ORDER, "Item Price Credit", 10900, created="05 Aug 2026")
        self.invoice("Lazada", self.ORDER, "IV-L1", "2026-08-05", [("SKU-A", 1, 10900)], [("ZA003", 0)])
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "matches")
        self.assertEqual(self.table("fee_split.csv", key=None), [])

    def test_orders_created_before_the_start_date_are_left_out(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)], created="31 Jul 2026")
        self.run_match()
        self.assertNotIn(self.ORDER, self.table("orders.csv"))
        self.assertEqual(json.loads((self.out / "summary.json").read_text())["created_before_start"], 1)

    def test_statement_order_missing_from_autocount_is_named(self):
        self.lazada_sale(self.ORDER, [("1", "SKU-A", 10900)])
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "not in AutoCount")


class OutputTest(Case):
    def fill(self):
        ShopeeTest.full_refund(self)
        LazadaTest.one_of_two(self)

    ORDER = LazadaTest.ORDER

    def test_same_files_twice_give_the_same_bytes(self):
        self.fill()
        self.run_match("one")
        first = {p.name: p.read_bytes() for p in self.out.iterdir()}
        self.shopee.reverse()
        self.lazada.reverse()
        self.sales.reverse()
        self.run_match("two")
        self.assertEqual(first, {p.name: p.read_bytes() for p in self.out.iterdir()})
        self.assertEqual(sorted(first), ["fee_split.csv", "orders.csv", "returns_not_credited.csv", "summary.json"])

    def test_summary_holds_counts_only(self):
        self.fill()
        self.run_match()
        summary = json.loads((self.out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["returns_not_credited"], {"Exact match": 2, "Held": 0})
        self.assertEqual(summary["results"]["return not booked"], 2)
        self.assertEqual(summary["statement_ends"], {"Lazada": "2026-09-20", "Shopee": "2026-09-05"})
        for text in ((self.out / "summary.json").read_text(encoding="utf-8"), self.stdout):
            self.assertNotIn("2609FAKE000001", text)
            self.assertNotIn(self.ORDER, text)

    def test_refuses_to_write_inside_any_git_checkout(self):
        # Another clone of this public repository, a worktree (.git is a file there) or any other project.
        self.fill()
        (self.dir / "clone" / ".git").mkdir(parents=True)
        (self.dir / "worktree").mkdir()
        (self.dir / "worktree" / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        for target in ("clone", "clone/deep/out", "worktree/out"):
            with self.subTest(target=target):
                self.run_match(out=target, expect=2)
                self.assertIn("Git checkout", self.stderr)
                self.assertFalse((self.dir / target / "orders.csv").exists())

    def test_missing_month_of_autocount_data_stops_the_run(self):
        self.fill()
        self.run_match(expect=2, drop_months=("2026-10",))
        self.assertIn("2026-10", self.stderr)
        self.assertFalse(self.out.exists())

    def test_newest_month_left_out_stops_the_run(self):
        # The credit note is in December. Without that file the refund would look open and be credited twice.
        self.fill()
        self.invoice("Shopee", "2609FAKE000001", "CN-1", "2026-12-05", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_match(expect=2, drop_months=("2026-12",))
        self.assertIn("no AutoCount sales file for 2026-12", self.stderr)
        self.assertFalse(self.out.exists())
        self.read_on = "2026-12-02"  # early in the month the files do not look old
        self.run_match(expect=2, drop_months=("2026-12",))
        self.assertIn("no AutoCount sales file for 2026-12", self.stderr)

    def test_read_day_that_does_not_fit_the_files_stops_the_run(self):
        self.fill()  # the newest line is dated 28 December
        for day, text in (("2026-12-27", "after the day"), ("2027-01-02", "2027-01"), ("2026-12-32", "not readable")):
            with self.subTest(day=day):
                self.read_on = day
                self.run_match(expect=2)
                self.assertIn(text, self.stderr)
        self.sales = [r for r in self.sales if r[0] < "2026-12"]
        self.month_end = "05"
        self.read_on = "2026-12-29"  # an old copy given with today's date
        self.run_match(expect=2)
        self.assertIn("older copy", self.stderr)

    def test_no_sale_yet_excuses_the_newest_month_only(self):
        """The weekly job says so on the first of a month. The month before must still be whole."""
        self.fill()  # the newest line is dated 28 December
        self.read_on = "2027-01-01"
        self.run_match(expect=2, more=["--no-sale-yet"])
        self.assertIn("2026-12 ends on 2026-12-28", self.stderr)
        self.run_match(expect=2, more=["--no-sale-yet"], drop_months=("2026-12",))
        self.assertIn("no AutoCount sales file for 2026-12", self.stderr)

    def test_both_end_dates_are_on_the_screen(self):
        self.fill()
        self.run_match()
        self.assertIn("Shopee statement to 2026-09-05", self.stdout)
        self.assertIn("AutoCount read on 2026-12-29", self.stdout)
        self.assertIn("newest line 2026-12-28", self.stdout)

    def test_the_same_month_in_two_files_stops_the_run(self):
        self.fill()
        shopee, _, sales, settings = self.files()
        copy = self.dir / "sales_lines_copy.csv"
        copy.write_bytes(sales[1].read_bytes())
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = mm.main(["--settings", str(settings), "--out", str(self.dir / "out"), "--shopee", str(shopee), "--autocount-read-on", self.read_on,
                            "--statements-to", self.statements_to, "--sales-lines", *map(str, sales), str(copy)])
        self.assertEqual(code, 2)
        self.assertIn("two sales files", err.getvalue())

    def test_blank_order_number_or_unknown_document_type_stops_the_run(self):
        for cell, value in ((4, ""), (1, "DN"), (11, "gift"), (6, "Elsewhere")):
            with self.subTest(value=value):
                self.sales = self.sales[:1]
                self.fill()
                self.sales[-1][cell] = value
                self.run_match(expect=2)
                self.assertIn("unexpected platform, document type, line kind or blank order number", self.stderr)

    def test_part_of_a_unit_or_cent_in_autocount_stops_the_run(self):
        for cell, value in ((12, "0.50"), (13, "100.005")):
            with self.subTest(value=value):
                self.sales = self.sales[:1]
                self.fill()
                self.sales[-1][cell] = value
                self.run_match(expect=2)
                self.assertIn("part of a cent", self.stderr)

    def test_autocount_data_older_than_the_statement_stops_the_run(self):
        # A credit note made after the last extract would be missed and credited twice.
        self.fill()
        self.shopee_order("2609FAKE000010", paid="2026-12-30", price=1090)
        self.run_match(expect=2)
        self.assertIn("older than the statement", self.stderr)

    def test_settings_must_be_complete_and_known(self):
        self.fill()
        for change in (lambda s: s.pop("gst_percent"), lambda s: s.update(extra=1),
                       lambda s: s["platforms"]["Shopee"].update(refund_line_code=""),
                       lambda s: s["platforms"].pop("Lazada")):
            with self.subTest(change=change):
                self.settings = json.loads(json.dumps(SETTINGS))
                change(self.settings)
                self.run_match(expect=2)

    def test_example_settings_load(self):
        raw = json.loads((REPO / "config" / "marketplace_match.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(mm.load_settings(raw).platforms), {"Shopee", "Lazada"})


class StatementReaderTest(Case):
    def test_overlapping_files_count_each_line_once_and_keep_true_repeats(self):
        order = "900000000000001"
        self.lazada_line(order, "Commission", -100, line="1")
        self.lazada_line(order, "Commission", -100, line="1")  # the platform charged it twice
        self.lazada_line(order, "Item Price Credit", 1090, line="1")
        _, csv_path, _, _ = self.files()
        book = self.dir / "overview.xlsx"
        as_numbers = [[*r[:4], float(r[4]), *r[5:]] for r in self.lazada[:3]]
        write_xlsx(book, {"Income Overview": [LAZADA_HEADER, *as_numbers]}, shared=True)
        got = ms.read_lazada([csv_path, book])
        self.assertEqual(sorted((l.name, l.cents) for l in got.orders[order].lines),
                         [("Commission", -100), ("Commission", -100), ("Item Price Credit", 1090)])

    def test_finance_consolidated_layout_reads_the_same(self):
        book = self.dir / "consolidated.xlsx"
        header = ["Month", "Transaction Date", "Fee Name", "Amount incl GST (S$)", "Order Number", "Order Line ID",
                  "Order Creation Date", "Seller SKU", "Statement Number"]
        write_xlsx(book, {"Summary": [["x"]], "Transactions": [
            header, ["09.2026", 46270, "Item Price Credit", 10.9, "900000000000001", "1", 46266, "SKU-A", "S1"]]}, shared=True)
        order = ms.read_lazada([book]).orders["900000000000001"]
        self.assertEqual((order.created.isoformat(), order.last.isoformat()), ("2026-09-01", "2026-09-05"))
        self.assertEqual(order.lines[0].cents, 1090)

    def test_unknown_fee_name_stops(self):
        self.lazada_line("900000000000001", "Brand New Fee", -100)
        self.run_match(expect=2)
        self.assertIn("Brand New Fee", self.stderr)

    def test_fee_line_without_an_order_is_counted_not_dropped_silently(self):
        self.lazada_line("", "Strategic Seller Program Participation Fee", -5000, line="", sku="", created="")
        self.lazada_days()
        self.lazada_sale("900000000000001", [("1", "SKU-A", 10900)])
        self.lazada_invoice("900000000000001", "IV-L1", [("SKU-A", 10900)])
        self.run_match()
        summary = json.loads((self.out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["statement_lines_without_an_order"], 1 + 26)

    def test_unknown_shopee_amount_column_stops(self):
        path = self.dir / "s.xlsx"
        self.shopee_order("2609FAKE000001", price=1090)
        header = ["Mystery Fee" if h == "Ads Escrow Top Up Fee" else h for h in SHOPEE_HEADER]
        self.income_workbook(path, income=[header, *self.shopee])
        with self.assertRaisesRegex(ms.StatementError, "Mystery Fee"):
            ms.read_shopee([path])

    def test_shopee_columns_must_add_up_to_the_payout(self):
        row = self.shopee_order("2609FAKE000001", price=1090)
        row[10] = 10.91
        self.run_match(expect=2)
        self.assertIn("do not add up", self.stderr)

    def test_shopee_overlap_is_read_once_and_a_changed_payout_stops(self):
        first, second = self.dir / "a.xlsx", self.dir / "b.xlsx"
        row = self.shopee_order("2609FAKE000001", price=1090)
        sku_row = [2, "Sku", *row[2:]]  # the same money again, split per product
        sku_row[10] = sku_row[11] = 5.45
        self.income_workbook(first, income=[SHOPEE_HEADER, row, sku_row, sku_row])
        self.income_workbook(second, income=[SHOPEE_HEADER, [7, *row[1:]]])
        lines = ms.read_shopee([first, second]).orders["2609FAKE000001"].lines
        self.assertEqual([(l.name, l.cents) for l in lines], [("Product Price", 1090)])
        changed = list(row)
        changed[10] = changed[11] = 21.8
        self.income_workbook(second, income=[SHOPEE_HEADER, changed])
        with self.assertRaisesRegex(ms.StatementError, "two different payouts"):
            ms.read_shopee([first, second])

    def test_amount_with_part_of_a_cent_stops(self):
        self.lazada_line("900000000000001", "Commission", -100)
        self.lazada[-1][4] = "-1.005"
        self.run_match(expect=2)
        self.assertIn("whole cents", self.stderr)

    def test_a_file_that_is_not_an_export_stops(self):
        path = self.dir / "junk.xlsx"
        path.write_text("not a workbook", encoding="utf-8")
        for reader in (ms.read_shopee, ms.read_lazada):
            with self.assertRaises(ms.StatementError):
                reader([path])


class MissingStatementTest(Case):
    """A statement that is left out must stop the run, or its refunds vanish from the list without a word."""

    def fill(self):
        ShopeeTest.full_refund(self)
        LazadaTest.one_of_two(self)

    ORDER = LazadaTest.ORDER

    def test_shopee_workbook_left_out_stops_and_names_the_days(self):
        self.fill()
        for period, days in ((("2026-08-25", "2026-11-25"), "2026-08-01 to 2026-08-24"),
                             (("2026-07-16", "2026-09-10"), "2026-09-11 to 2026-09-20")):
            with self.subTest(days=days):
                self.period = period
                self.run_match(expect=2)
                self.assertIn(f"Shopee: no statement for {days}", self.stderr)
                self.assertFalse(self.out.exists())

    def second_workbook(self, first, last):
        path = self.dir / "second.xlsx"
        self.income_workbook(path, adjustments=[], income=[SHOPEE_HEADER, *self.shopee], period=(first, last))
        self.more_shopee = [path]

    def test_shopee_workbook_left_out_of_the_middle_stops_and_names_the_days(self):
        self.fill()
        self.period = ("2026-07-16", "2026-08-31")
        self.second_workbook("2026-09-03", "2026-12-28")
        self.run_match(expect=2)
        self.assertIn("Shopee: no statement for 2026-09-01 to 2026-09-02", self.stderr)

    def test_shopee_workbooks_that_touch_or_overlap_are_complete(self):
        self.fill()
        for first in ("2026-09-01", "2026-08-15"):
            with self.subTest(first=first):
                self.period = ("2026-08-01", "2026-08-31")
                self.second_workbook(first, "2026-09-20")
                self.run_match()
                self.assertIn("Statements complete from 2026-08-01 to 2026-09-20", self.stdout)

    def test_a_short_shopee_workbook_inside_a_longer_one_makes_no_gap(self):
        self.fill()
        self.second_workbook("2026-09-02", "2026-09-05")
        self.run_match()

    def test_shopee_workbook_without_its_period_stops(self):
        self.fill()
        for period, text in ((("", ""), "is not a date"), (("2026-09-02", "2026-09-01"), "From and To")):
            with self.subTest(period=period):
                self.period = period
                self.run_match(expect=2)
                self.assertIn(text, self.stderr)
        path = self.dir / "undated.xlsx"
        self.income_workbook(path, first_cell="Since")
        with self.assertRaisesRegex(ms.StatementError, "From and To"):
            ms.read_shopee([path])

    def test_lazada_days_without_a_line_stop_and_are_named(self):
        # A Lazada report states no period, but the shop has a line almost every day.
        for first, last, days in (("2026-08-08", "2026-09-20", "2026-08-01 to 2026-08-07"), ("2026-08-01", "2026-09-04", "2026-09-06 to 2026-09-19")):
            with self.subTest(days=days):
                self.setUp()
                self.fill()
                self.lazada_days(first, last)
                self.run_match(expect=2)
                self.assertIn(f"Lazada: no statement for {days}", self.stderr)
        self.setUp()
        self.fill()
        self.lazada_days()
        self.statements_to = "2026-09-24"
        self.run_match(expect=2)
        self.assertIn("Lazada: no statement for 2026-09-21 to 2026-09-24", self.stderr)
        self.statements_to = "2026-09-23"  # three quiet days can be real
        self.run_match()

    def test_a_day_before_the_start_date_stops(self):
        # A wrong year would otherwise look for no missing statement at all.
        self.fill()
        self.period = ("2026-07-16", "2026-09-10")
        for day in ("2025-09-20", "2026-07-31"):
            with self.subTest(day=day):
                self.statements_to = day
                self.run_match(expect=2)
                self.assertIn(f"--statements-to {day} is before the start date 2026-08-01", self.stderr)
                self.assertFalse(self.out.exists())
        self.statements_to = "2026-08-01"
        self.run_match()

    def test_one_missing_shopee_day_stops_and_every_gap_is_named(self):
        self.fill()
        self.period = ("2026-08-02", "2026-08-31")
        self.second_workbook("2026-09-02", "2026-12-28")
        self.run_match(expect=2)
        self.assertIn("Shopee: no statement for 2026-08-01 to 2026-08-01, 2026-09-01 to 2026-09-01;", self.stderr)

    def test_the_two_days_a_person_must_give_are_required(self):
        self.fill()
        shopee, _, sales, settings = self.files()
        days = {"--autocount-read-on": self.read_on, "--statements-to": self.statements_to}
        for left_out in days:
            argv = ["--settings", str(settings), "--out", str(self.dir / "out"), "--shopee", str(shopee), "--sales-lines", *map(str, sales)]
            for option, value in days.items():
                argv += [option, value] if option != left_out else []
            with self.subTest(left_out=left_out), contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as stop:
                    mm.main(argv)
                self.assertEqual(stop.exception.code, 2)
                self.assertIn(left_out, err.getvalue())
                self.assertFalse((self.dir / "out").exists())

    def test_old_copy_of_an_earlier_month_stops_the_run(self):
        # The file was made a day before the month ended; a credit note of the last day is not in it.
        self.fill()
        whole = self.files
        for month, last, before in (("2026-08", "2026-08-31", "2026-08-30"), ("2026-11", "2026-11-30", "2026-11-29")):
            def old_copy():
                files = whole()
                path = self.dir / f"sales_lines_{month}.csv"  # noqa: B023
                path.write_text(path.read_text(encoding="utf-8-sig").replace(last, before), encoding="utf-8")  # noqa: B023
                return files
            with self.subTest(month=month):
                self.files = old_copy
                self.run_match(expect=2)
                self.assertIn(f"sales file for {month} ends on {before}", self.stderr)
                self.assertIn("older copy", self.stderr)


class PartCreditTest(Case):
    """A credit note for a part of a refund: only the rest is listed."""

    SHOPEE, LAZADA = CreditedReturnTest.SHOPEE, CreditedReturnTest.ORDER
    PART = "Shopee refund, credit note for a part only"

    def rest(self, refund, items):
        self.run_match()
        self.assertEqual(self.order(self.SHOPEE)["Result"], "return not booked")
        listed = self.listed(self.SHOPEE)
        self.assertEqual((listed["Decision"], listed["Group"]), ("Held", self.PART))
        self.assertEqual((listed["Refund incl GST"], listed["Returned items"]), (refund, items))
        self.assertIn("already has a credit note", listed["Why held"])

    def test_shopee_full_refund_of_two_units_with_one_credited(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=10900, refund=-10900, ship=-300)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01", [("SKU-A", 2, 10900)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-A", 1, 5450)], doc_type="CN")
        self.rest("54.50", "SKU-A x1")

    def test_the_cent_of_rounding_of_the_credit_note_is_allowed(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=10910, refund=-10910, ship=-300)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01", [("SKU-A", 2, 10910)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-A", 1, 5455)], doc_type="CN")  # 50.05 of 100.09
        self.rest("54.55", "SKU-A x1")

    def test_part_credit_note_that_also_books_the_lost_fees(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=10900, refund=-10900, ship=-300)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01", [("SKU-A", 2, 10900)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-A", 1, 5450)], [("ZF010", 300)], doc_type="CN")
        self.rest("54.50", "SKU-A x1")
        self.assertEqual(self.order(self.SHOPEE)["Missing in AutoCount"], "refund -54.50")

    def test_a_credit_note_covers_the_earlier_refund_first(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=16350, refund=-4360, ship=-300)
        self.adjust(self.SHOPEE, -6540)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01",
                     [("SKU-A", 1, 4360), ("SKU-B", 2, 6540), ("SKU-C", 1, 5450)], [("ZF010", -300)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-A", 1, 4360), ("SKU-B", 1, 3270)], doc_type="CN")
        self.rest("32.70", "")
        self.assertEqual(self.order(self.SHOPEE)["Missing in AutoCount"], "refund after the payout -32.70")

    def test_a_part_credit_note_with_a_discount_line(self):
        """Two units of 109.00 less a bundle discount of 21.80. The credit note for one unit takes half of the discount off again."""
        self.shopee_order(self.SHOPEE, refund_id="R1", price=19620, refund=-19620, ship=-300)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01", [("SKU-A", 2, 21800)])
        self.sale_row("Shopee", self.SHOPEE, "IV-1", "2026-09-01", "discount", "ZB002", 1, "-20.00")
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-A", 1, 10900)], doc_type="CN")
        self.sale_row("Shopee", self.SHOPEE, "CN-1", "2026-09-25", "discount", "ZB002", -1, "10.00", "CN")
        self.rest("98.10", "SKU-A x1")
        self.assertEqual(self.order(self.SHOPEE)["Missing in AutoCount"], "fees no longer on the invoice -3.00; refund -98.10")

    def test_no_item_is_named_when_a_refund_line_covers_another_part(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=10900, refund=-2180, ship=-300)
        self.adjust(self.SHOPEE, -8720)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01",
                     [("SKU-A", 1, 2180), ("SKU-B", 2, 8720)], [("ZF010", -300), ("ZF008", -2180)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-B", 1, 4360)], doc_type="CN")
        self.run_match()
        listed = self.listed(self.SHOPEE)
        self.assertEqual((listed["Refund incl GST"], listed["Returned items"], listed["Decision"]), ("43.60", "", "Held"))

    def test_shopee_part_refund_of_two_items_with_one_credited(self):
        self.shopee_order(self.SHOPEE, refund_id="R1", price=16350, refund=-10900, ship=-300)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01",
                     [("SKU-A", 1, 4360), ("SKU-B", 1, 6540), ("SKU-C", 1, 5450)], [("ZF010", -300)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-A", 1, 4360)], doc_type="CN")
        self.rest("65.40", "")

    def test_shopee_refund_after_the_payout_with_a_part_credited(self):
        self.shopee_order(self.SHOPEE, price=16350, commission=-1090)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01",
                     [("SKU-A", 1, 4360), ("SKU-B", 1, 6540), ("SKU-C", 1, 5450)], [("ZF004", -1090)])
        self.adjust(self.SHOPEE, -10900)
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-A", 1, 4360)], doc_type="CN")
        self.rest("65.40", "")

    def test_a_credit_note_that_fits_two_ways_has_no_reason(self):
        # The gap can be item A credited, with a cent of rounding, or item B with a cent the other way.
        self.shopee_order(self.SHOPEE, refund_id="R1", price=16350, refund=-10900, ship=-300)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-09-01",
                     [("SKU-A", 1, 5450), ("SKU-B", 1, 5452), ("SKU-C", 1, 5448)], [("ZF010", -300)])
        self.invoice("Shopee", self.SHOPEE, "CN-1", "2026-09-25", [("SKU-A", 1, 5450)], doc_type="CN")
        self.invoice("Shopee", self.SHOPEE, "CN-2", "2026-09-25", [("SKU-B", 1, 5452)], doc_type="CN")
        row = next(r for r in self.sales if r[2] == "IV-1" and r[9] == "SKU-C")
        row[13] = ex(5448 + 5451)  # as if one of the two had been invoiced twice and cancelled
        self.run_match(expect=1)
        self.assertEqual(self.order(self.SHOPEE)["Result"], "no reason found")

    def test_two_lazada_returns_credited_and_one_without_its_fee_refunds(self):
        units = [("1", "SKU-A", 10900), ("2", "SKU-B", 21800), ("3", "SKU-C", 5450)]
        self.lazada_sale(self.LAZADA, units)
        self.lazada_return(self.LAZADA, "2", "SKU-B", 21800)
        self.lazada_return(self.LAZADA, "1", "SKU-A", 10900)
        self.lazada_invoice(self.LAZADA, "IV-L1", [u[1:] for u in units])
        self.ORDER = self.LAZADA
        CreditedReturnTest.credit(self, [("SKU-B", 21800)])
        self.invoice("Lazada", self.LAZADA, "CN-L2", "2026-09-25", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_match()
        row = self.order(self.LAZADA)
        self.assertEqual((row["Result"], row["Missing in AutoCount"]), ("return credited, fee refunds not booked", "fee refund +18.53"))
        self.assertIsNone(self.listed(self.LAZADA))


class MisplacedCreditNoteTest(Case):
    """A credit note typed on the wrong order: the real order must not stay an exact match."""

    REAL, OTHER = "2609FAKE000001", "2609FAKE000009"

    def held(self, number, tail):
        listed = self.listed(number)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn(f"..{tail}", listed["Why held"])

    def test_on_an_order_with_no_statement_yet(self):
        ShopeeTest.full_refund(self)
        ShopeeTest.full_refund(self, order="2609FAKE000005", doc="IV-5")
        next(r for r in self.sales if r[2] == "IV-5")[9] = "SKU-OTHER"
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-12-01", [("SKU-A", 1, 21800)], [("ZF004", -2180)])
        self.invoice("Shopee", self.OTHER, "CN-1", "2026-12-20", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_match()
        self.held(self.REAL, "0009")
        self.assertEqual(self.listed("2609FAKE000005")["Decision"], "Exact match")

    def test_on_a_paid_order_that_shows_no_refund(self):
        ShopeeTest.full_refund(self)
        self.shopee_order(self.OTHER, price=10900)
        for doc_type, day in (("IV", "2026-09-01"), ("CN", "2026-12-20")):
            self.invoice("Shopee", self.OTHER, doc_type + "-9", day, [("SKU-A", 1, 10900)], doc_type=doc_type)
        self.run_match()
        self.assertEqual(self.order(self.OTHER)["Result"], "credit note, return not on a statement yet")
        self.held(self.REAL, "0009")

    def test_on_a_paid_order_that_then_has_no_reason(self):
        ShopeeTest.full_refund(self)
        self.shopee_order(self.OTHER, price=21800, commission=-2180)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-09-01", [("SKU-A", 1, 21800)], [("ZF004", -2180)])
        self.invoice("Shopee", self.OTHER, "CN-1", "2026-12-20", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_match(expect=1)
        self.assertEqual(self.order(self.OTHER)["Result"], "no reason found")
        self.held(self.REAL, "0009")

    def test_on_the_other_platforms_account(self):
        LazadaTest.one_of_two(self)
        # Held by its order number, whatever item the credit note names.
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-09-25", [("SKU-X", 1, 21800)], doc_type="CN")
        self.run_match()  # no Shopee statement is given
        self.assertNotIn("2612FAKENEWEST", self.table("orders.csv"))
        self.held(self.ORDER, "0001")
        ShopeeTest.full_refund(self)
        next(r for r in self.sales if r[2] == "IV-1")[9] = "SKU-B"
        self.run_match()
        self.held(self.ORDER, "0001")

    ORDER = LazadaTest.ORDER

    def test_a_cancelled_order_holds_nothing(self):
        ShopeeTest.full_refund(self)
        for doc_type, day in (("IV", "2026-12-01"), ("CN", "2026-12-02")):
            self.invoice("Shopee", self.OTHER, doc_type + "-9", day, [("SKU-A", 1, 21800)], [("ZF004", -2180)], doc_type)
        self.run_match()
        self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")

    # A credit note for an item its order never had explains nothing there, whatever the amounts say.

    def not_its_own(self, number, item, refund=None):
        """The order is named, its own refund is listed in full, and the real order is held."""
        self.run_match(expect=1)
        row = self.order(number)
        self.assertEqual(row["Result"], "no reason found")
        self.assertIn(f"a credit note here names {item}, which does not fit this order", row["Note"])
        self.assertIn(f"..{number[-4:]}", self.stdout)
        listed = self.listed(number)
        if refund:
            self.assertEqual((listed["Decision"], listed["Refund incl GST"]), ("Held", refund))
            self.assertIn(f"names {item}", listed["Why held"])
        else:
            self.assertIsNone(listed)

    def refunded_order(self, note, refund=13080):
        ShopeeTest.full_refund(self)
        self.shopee_order(self.OTHER, price=16350, commission=-1635)
        self.adjust(self.OTHER, -refund)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-09-01", [("SKU-B", 1, 10900), ("SKU-C", 1, 5450)], [("ZF004", -1635)])
        self.invoice("Shopee", self.OTHER, "CN-9", "2026-10-02", note, doc_type="CN")

    def test_on_an_order_with_its_own_larger_refund(self):
        self.refunded_order([("SKU-A", 1, 10900)])
        self.not_its_own(self.OTHER, "SKU-A", "130.80")
        self.held(self.REAL, "0009")
        # 135.00 invoiced less the credit note of 100.00, against a payout of 15.00: what AutoCount really holds.
        self.assertEqual(self.order(self.OTHER)["AutoCount minus statement"], "20.00")

    def test_beside_a_credit_note_that_is_its_own(self):
        self.refunded_order([("SKU-A", 1, 10900)], refund=16350)
        self.invoice("Shopee", self.OTHER, "CN-8", "2026-10-01", [("SKU-B", 1, 10900)], doc_type="CN")
        self.not_its_own(self.OTHER, "SKU-A", "54.50")  # only the wrong one is left out
        self.held(self.REAL, "0009")

    def test_on_an_order_whose_own_refund_is_the_same_amount(self):
        self.refunded_order([("SKU-A", 1, 10900)], refund=10900)
        self.not_its_own(self.OTHER, "SKU-A", "109.00")
        self.held(self.REAL, "0009")

    def test_on_an_order_that_is_not_paid_out_yet(self):
        ShopeeTest.full_refund(self)
        number = "260901FAKE0003"
        self.invoice("Shopee", number, "IV-3", "2026-09-01", [("SKU-B", 1, 10900), ("SKU-C", 1, 5450)], [("ZF004", -1635)])
        self.invoice("Shopee", number, "CN-3", "2026-10-02", [("SKU-A", 1, 10900)], doc_type="CN")
        self.adjust(number, -10900)
        self.not_its_own(number, "SKU-A", "109.00")
        self.held(self.REAL, "0003")

    def test_on_an_order_it_cancels_out_by_chance(self):
        ShopeeTest.full_refund(self)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-12-01", [("SKU-B", 1, 10900)], [("ZF004", 0)])
        self.invoice("Shopee", self.OTHER, "CN-9", "2026-12-20", [("SKU-A", 1, 10900)], doc_type="CN")
        self.not_its_own(self.OTHER, "SKU-A")
        self.held(self.REAL, "0009")

    def test_for_more_units_than_the_order_has(self):
        ShopeeTest.full_refund(self)
        self.shopee_order(self.OTHER, price=32700, commission=-3270)
        self.adjust(self.OTHER, -21800)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-09-01", [("SKU-A", 1, 10900), ("SKU-B", 1, 21800)], [("ZF004", -3270)])
        self.invoice("Shopee", self.OTHER, "CN-8", "2026-10-02", [("SKU-A", 1, 10900)], doc_type="CN")
        self.invoice("Shopee", self.OTHER, "CN-9", "2026-10-03", [("SKU-A", 1, 10900)], doc_type="CN")
        self.not_its_own(self.OTHER, "SKU-A", "218.00")
        self.held(self.REAL, "0009")

    def test_for_an_item_the_order_also_has_but_not_its_whole_refund(self):
        # It can be a part credit of this order or a misplaced one. Nobody can tell, so both orders are held.
        self.refunded_order([("SKU-B", 1, 10900)])
        next(r for r in self.sales if r[2] == "IV-1")[9] = "SKU-B"
        self.run_match()
        self.assertEqual(self.listed(self.OTHER)["Refund incl GST"], "21.80")
        self.held(self.REAL, "0009")

    def fully_returned(self, credited=(("SKU-B", 1, 10900),), discount=None):
        """Another order needs SKU-B credited. This one came back whole, and a part of it has a credit note."""
        ShopeeTest.full_refund(self)
        next(r for r in self.sales if r[2] == "IV-1")[9] = "SKU-B"
        self.shopee_order(self.OTHER, refund_id="R9", price=16350, refund=-16350, ship=-300)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-09-01", [("SKU-B", 1, 10900), ("SKU-C", 1, 5450)])
        self.invoice("Shopee", self.OTHER, "CN-9", "2026-10-02", credited, doc_type="CN")
        if discount:
            self.sale_row("Shopee", self.OTHER, "CN-9", "2026-10-02", "discount", "ZB002", -1, discount, "CN")

    def refund_on_income(self, cents):
        """Change the refund that the Income sheet shows for the last order."""
        self.shopee[-1][10 + SHOPEE_AMOUNTS.index("Refund Amount")] = -cents / 100
        self.shopee[-1][10 + SHOPEE_AMOUNTS.index("Total Released Amount (S$)")] = (16350 - 300 - cents) / 100

    def test_a_part_credit_of_an_order_that_came_back_whole_holds_no_other(self):
        """Every item there needs a credit note of its own, so this one is not free for another order."""
        self.fully_returned()
        self.run_match()
        self.assertEqual((self.listed(self.OTHER)["Refund incl GST"], self.listed(self.OTHER)["Decision"]), ("54.50", "Held"))
        self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")
        self.adjust(self.OTHER, -545)  # Shopee took a little more back later
        self.run_match()
        self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")
        self.adjustments.clear()
        self.refund_on_income(0)  # the same when Shopee took all of it back after the payout
        self.adjust(self.OTHER, -16350)
        self.run_match()
        self.assertEqual(self.listed(self.OTHER)["Refund incl GST"], "54.50")
        self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")

    def test_a_cent_of_rounding_in_the_unit_price_is_still_its_own_price(self):
        ShopeeTest.full_refund(self)
        self.shopee_order(self.OTHER, refund_id="R9", price=10910, refund=-10910, ship=-300)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-09-01", [("SKU-A", 2, 10910)])
        self.invoice("Shopee", self.OTHER, "CN-9", "2026-10-02", [("SKU-A", 1, 5455)], doc_type="CN")  # 50.05 of 100.09
        self.run_match()
        self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")

    def test_a_part_refund_without_a_credit_note_holds_nothing(self):
        ShopeeTest.full_refund(self)
        self.shopee_order(self.OTHER, refund_id="R9", price=16350, refund=-5450, ship=-300)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-09-01", [("SKU-A", 1, 10900), ("SKU-C", 1, 5450)], [("ZF010", -300)])
        self.run_match()
        self.assertEqual([self.listed(n)["Decision"] for n in (self.OTHER, self.REAL)], ["Held", "Exact match"])

    def test_a_part_credit_that_may_not_be_its_own_still_holds(self):
        """The order came back whole, but the credit note has another price or a discount that the invoice does not have."""
        for case in ({"credited": [("SKU-B", 1, 7630)]}, {"discount": "10.00"}):
            with self.subTest(case):
                self.setUp()
                self.fully_returned(**case)
                self.run_match()
                self.held(self.REAL, "0009")

    def test_a_part_credit_when_shopee_paid_the_money_back_still_holds(self):
        """The sale may stand after all, so the order may not need the credit note itself."""
        for paid_back in ({"cents": 16350}, {"cents": 10900}, {"cents": 1090}, {"cents": 16350, "kind": "Compensation as Parcel was Lost"}):
            with self.subTest(paid_back):
                self.setUp()
                self.fully_returned()
                self.run_match()
                self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")
                self.adjust(self.OTHER, **paid_back)
                self.run_match()
                self.held(self.REAL, "0009")
                self.assertIn("Shopee paid us compensation", self.listed(self.OTHER)["Why held"])

    def test_a_whole_credit_when_shopee_gave_the_refund_back_holds(self):
        """Nothing is open there any more, but the sale may stand after all, so the credit note may be the other order's."""
        whole = (("SKU-B", 1, 10900), ("SKU-C", 1, 5450))
        for given_back in ({"cents": 16350}, {"cents": 1090}, {"cents": 16350, "kind": COMPENSATION, "reason": "(MP) Refund (Return & Refund) for order {}"}):
            with self.subTest(given_back):
                self.setUp()
                self.fully_returned(whole)
                self.run_match()
                self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")
                self.adjust(self.OTHER, **given_back)
                self.run_match()
                self.held(self.REAL, "0009")
                self.assertIsNone(self.listed(self.OTHER))
                self.assertIn("Shopee gave a refund back, or a part of one, so a credit note here may belong to another order", self.order(self.OTHER)["Note"])

    def test_a_whole_credit_of_a_lost_parcel_that_shopee_paid_for_holds_no_other(self):
        """The goods are gone and the buyer has the money, so the sale does not stand and the credit note is right."""
        for paid in ("Compensation as Parcel was Lost", "Logistics Related Compensation"):
            for kind, reason in ((paid, ""), (COMPENSATION, paid)):
                with self.subTest(kind=kind, reason=reason):
                    self.setUp()
                    self.fully_returned((("SKU-B", 1, 10900), ("SKU-C", 1, 5450)))
                    self.adjust(self.OTHER, 16350, kind, reason)
                    self.run_match()
                    self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")
                    self.assertNotIn("may belong to another order", self.order(self.OTHER)["Note"])

    TWO_ITEMS = (("SKU-B", 1, 10900), ("SKU-C", 1, 5450))
    PAID_TO_US = {"kind": COMPENSATION, "reason": "(MP) Refund (Return & Refund) for order {}"}

    def credited_in_part(self, bought, credited=(("SKU-B", 1, 10900),), refund=0, later=(), paid_out=True):
        """Another order needs SKU-B credited. This one has a credit note for all that was refunded. Returns its number."""
        number = self.OTHER if paid_out else "260901FAKE0009"  # without a statement the day is in the number
        ShopeeTest.full_refund(self)
        next(r for r in self.sales if r[2] == "IV-1")[9] = "SKU-B"
        if paid_out:
            self.shopee_order(number, price=sum(cents for *_, cents in bought), refund=-refund, commission=-500)
        self.invoice("Shopee", number, "IV-9", "2026-09-01", bought, [("ZF010", -500)])
        self.invoice("Shopee", number, "CN-9", "2026-09-15", credited, doc_type="CN")
        for cents in later:
            self.adjust(number, -cents)
        self.run_match()
        self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")
        return number

    def test_one_of_two_refunds_given_back_holds(self):
        """Shopee took 109.00 back twice and gave one of them back under the same name, so the sum is still a refund (#520 row 86)."""
        for paid_out in (True, False):
            with self.subTest(paid_out=paid_out):
                self.setUp()
                number = self.credited_in_part((("SKU-B", 2, 21800), ("SKU-C", 1, 5450)), (("SKU-B", 2, 21800),), later=(10900, 10900), paid_out=paid_out)
                self.sales = [r for r in self.sales if r[2] != "CN-9"]  # AutoCount has one unit credited, as the sum says
                self.invoice("Shopee", number, "CN-9", "2026-09-15", [("SKU-B", 1, 10900)], doc_type="CN")
                self.adjust(number, 10900)
                self.run_match()
                self.held(self.REAL, "0009")
                self.assertIn("Shopee gave a refund back, or a part of one, so a credit note here may belong to another order", self.order(number)["Note"])

    def test_a_refund_given_back_before_a_later_one_holds(self):
        """Shopee took 109.00 back, gave it back, and took it again some days later. The credit note can be of either (#520 row 92)."""
        number = self.credited_in_part((("SKU-B", 2, 21800), ("SKU-C", 1, 5450)), later=(10900,))
        self.adjust(number, 10900, day="2026-09-20")
        self.adjust(number, -10900, day="2026-09-25")
        self.run_match()
        self.held(self.REAL, "0009")
        self.assertIn("Shopee gave a refund back, or a part of one, so a credit note here may belong to another order", self.order(number)["Note"])

    def test_a_part_refund_that_is_credited_in_full_and_given_back_holds(self):
        """The credit note does not cancel the invoice, and it may still be the other order's (#520 row 88)."""
        for given_back in ({"cents": 10900}, {"cents": 10900, **self.PAID_TO_US}):
            with self.subTest(given_back):
                self.setUp()
                number = self.credited_in_part(self.TWO_ITEMS, refund=10900)
                self.adjust(number, **given_back)
                self.run_match()
                self.held(self.REAL, "0009")

    def test_a_refund_given_back_before_the_payout_holds(self):
        """The credit note covers the refund to the cent, on an order that is on no statement yet (#520 row 88)."""
        for given_back in ({"cents": 10900}, {"cents": 10900, **self.PAID_TO_US}):
            with self.subTest(given_back):
                self.setUp()
                number = self.credited_in_part(self.TWO_ITEMS, later=(10900,), paid_out=False)
                self.adjust(number, **given_back)
                self.run_match()
                self.assertEqual(self.order(number)["Result"], "not on a statement yet")
                self.held(self.REAL, "0009")

    def test_a_refund_given_back_without_a_credit_note_holds_no_other(self):
        self.fully_returned()
        self.sales = [r for r in self.sales if r[2] != "CN-9"]
        self.adjust(self.OTHER, 16350)
        self.run_match()
        self.assertEqual(self.listed(self.REAL)["Decision"], "Exact match")
        self.assertNotIn("a credit note here", self.order(self.OTHER)["Note"])

    def test_a_part_credit_with_the_discount_of_the_invoice_is_its_own(self):
        """The invoice has the same discount, to the cent."""
        for discount, decision in (("10.00", "Exact match"), ("10.01", "Held")):
            with self.subTest(discount=discount):
                self.setUp()
                ShopeeTest.full_refund(self)
                next(r for r in self.sales if r[2] == "IV-1")[9] = "SKU-B"
                self.shopee_order(self.OTHER, refund_id="R9", price=15260, refund=-15260, ship=-300)
                self.invoice("Shopee", self.OTHER, "IV-9", "2026-09-01", [("SKU-B", 1, 10900), ("SKU-C", 1, 5450)])
                self.sale_row("Shopee", self.OTHER, "IV-9", "2026-09-01", "discount", "ZB002", 1, "-10.00")
                self.invoice("Shopee", self.OTHER, "CN-9", "2026-10-02", [("SKU-B", 1, 10900)], doc_type="CN")
                self.sale_row("Shopee", self.OTHER, "CN-9", "2026-10-02", "discount", "ZB002", -1, discount, "CN")
                self.run_match()
                self.assertIsNotNone(self.listed(self.OTHER))
                self.assertEqual(self.listed(self.REAL)["Decision"], decision)

    def test_a_credit_note_line_without_units_names_no_item(self):
        """Alone, or beside a credit note for an item that the other order does not have."""
        for credited in ([], [("SKU-C", 1, 5450)]):
            with self.subTest(credited=credited):
                self.setUp()
                self.fully_returned(credited=credited)
                self.sale_row("Shopee", self.OTHER, "CN-10", "2026-10-02", "product", "SKU-MISC", 0, ex(-5450), "CN")
                self.run_match()
                self.assertIsNotNone(self.listed(self.OTHER))
                self.held(self.REAL, "0009")

    def test_a_credit_note_without_an_item_beside_a_part_credit_still_holds(self):
        """Beside one for the same item, and beside one for an item that the other order does not have."""
        for credited in ([("SKU-B", 1, 10900)], [("SKU-C", 1, 5450)]):
            with self.subTest(credited=credited):
                self.setUp()
                self.fully_returned(credited)
                self.sale_row("Shopee", self.OTHER, "CN-10", "2026-10-02", "fee", "ZF010", -1, ex(-300), "CN")
                self.run_match()
                self.held(self.REAL, "0009")

    def test_a_part_credit_beside_a_refund_line_still_holds(self):
        """The line on the invoice covers a part of the refunds, and nobody can tell for which item."""
        ShopeeTest.full_refund(self)
        next(r for r in self.sales if r[2] == "IV-1")[9] = "SKU-B"
        self.shopee_order(self.OTHER, refund_id="R9", price=21800, refund=-10900, ship=-300)
        self.adjust(self.OTHER, -10900)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-09-01", [("SKU-A", 1, 10900), ("SKU-B", 2, 10900)], [("ZF010", -300), ("ZF008", -10900)])
        self.invoice("Shopee", self.OTHER, "CN-9", "2026-10-02", [("SKU-B", 1, 5450)], doc_type="CN")
        self.run_match()
        self.held(self.REAL, "0009")

    def test_a_part_credit_of_a_refund_on_the_income_sheet_holds(self):
        """Only a part came back, so the credit note may belong to the other order."""
        self.fully_returned()
        self.refund_on_income(13080)
        self.sale_row("Shopee", self.OTHER, "IV-9", "2026-09-01", "fee", "ZF010", 1, ex(-300))
        self.run_match()
        self.assertEqual(self.listed(self.OTHER)["Refund incl GST"], "21.80")
        self.held(self.REAL, "0009")

    def test_too_many_units_cancel_the_invoice_by_chance(self):
        """The order has the item, but only once. Two units at half the price add up to the invoice all the same."""
        ShopeeTest.full_refund(self)
        self.invoice("Shopee", self.OTHER, "IV-9", "2026-12-01", [("SKU-A", 1, 10900)], [("ZF004", 0)])
        self.invoice("Shopee", self.OTHER, "CN-9", "2026-12-20", [("SKU-A", 2, 10900)], doc_type="CN")
        self.not_its_own(self.OTHER, "SKU-A")
        self.held(self.REAL, "0009")

    def test_two_wrong_items_are_both_named_and_left_out(self):
        self.refunded_order([("SKU-A", 1, 5450)])
        self.invoice("Shopee", self.OTHER, "CN-8", "2026-10-02", [("SKU-X", 1, 2180)], doc_type="CN")
        self.not_its_own(self.OTHER, "SKU-A, SKU-X", "130.80")
        self.held(self.REAL, "0009")

    def test_a_credit_note_with_one_wrong_item_is_left_out_whole(self):
        """Its other line has an item of this order, but the document was typed for another one."""
        self.refunded_order([("SKU-A", 1, 5450), ("SKU-C", 1, 5450)])
        self.not_its_own(self.OTHER, "SKU-A", "130.80")
        self.held(self.REAL, "0009")

    def two_lazada_orders(self, credited):
        LazadaTest.one_of_two(self)  # SKU-B at 218.00 came back
        number = "900000000000002"
        self.lazada_sale(number, [("1", "SKU-B", 21800), ("2", "SKU-C", 21800)])
        self.lazada_return(number, "2", "SKU-C", 21800)
        self.lazada_invoice(number, "IV-L2", [("SKU-B", 21800), ("SKU-C", 21800)])
        fees = [(code, -2 * cents) for code, cents in (("ZF003", 545), ("ZF002", 218), ("ZD003", 1090))]
        self.invoice("Lazada", number, "CN-L2", "2026-10-02", [(credited, 1, 21800)], fees, doc_type="CN")
        return number

    def test_on_a_lazada_order_where_another_item_came_back(self):
        # Lazada names the returned item, so the same amount for another item of the order is not its credit note.
        number = self.two_lazada_orders("SKU-B")
        self.not_its_own(number, "SKU-B", "218.00")
        self.held(self.ORDER, "0002")

    def test_on_a_lazada_order_that_never_had_the_item(self):
        number = self.two_lazada_orders("SKU-X")
        self.not_its_own(number, "SKU-X", "218.00")
        self.assertEqual(self.listed(self.ORDER)["Decision"], "Exact match")

    def test_on_a_lazada_order_it_cancels_out_by_chance(self):
        LazadaTest.one_of_two(self)
        number = "900000000000002"
        self.lazada_sale(number, [("1", "SKU-C", 21800)])
        self.lazada_invoice(number, "IV-L2", [("SKU-C", 21800)])
        fees = [(code, -2 * cents) for code, cents in (("ZF003", 545), ("ZF002", 218), ("ZD003", 1090))]
        self.invoice("Lazada", number, "CN-L2", "2026-10-02", [("SKU-B", 1, 21800)], fees, doc_type="CN")
        self.not_its_own(number, "SKU-B")
        self.held(self.ORDER, "0002")

    def cancelled_out(self, invoiced, credited):
        """A Lazada order of one SKU-C whose invoice and credit note cancel out, before its return is on a statement."""
        number, fees = "900000000000002", [("ZF003", -1090), ("ZF002", -436), ("ZD003", -2180)]
        self.lazada_sale(number, [("1", "SKU-C", 21800)])
        self.invoice("Lazada", number, "IV-L2", "2026-09-01", [invoiced], fees)
        self.invoice("Lazada", number, "CN-L2", "2026-10-02", [credited], fees, doc_type="CN")
        return number

    def test_a_cancelled_order_whose_invoice_has_another_code_for_the_item(self):
        number = self.cancelled_out(("SKU-OLD", 1, 21800), ("SKU-C", 1, 21800))
        self.run_match()
        self.assertEqual(self.order(number)["Result"], "credit note, return not on a statement yet")

    def test_a_unit_on_the_invoice_and_the_statement_is_one_unit(self):
        number = self.cancelled_out(("SKU-C", 1, 21800), ("SKU-C", 2, 21800))
        self.not_its_own(number, "SKU-C")


class AdjustmentTypeTest(Case):
    """What each kind of row on Shopee's Adjustment sheet counts as."""

    ORDER = ShopeeAdjustmentTest.ORDER
    paid_order = ShopeeAdjustmentTest.paid_order
    LOST = "Compensation as Parcel was Lost"

    def test_marketing_commission_is_an_affiliate_fee(self):
        self.paid_order()
        self.adjust(self.ORDER, -668, "BD Marketing")
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual((row["Result"], row["Missing in AutoCount"]), ("affiliate fee not booked", "affiliate fee -6.68"))

    def test_marketing_commission_the_plugin_booked_matches(self):
        self.paid_order(extra=[("ZF001", -668)])
        self.adjust(self.ORDER, -668, "BD Marketing")
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "matches")

    def test_marketing_commission_after_a_booked_affiliate_fee_is_still_missing(self):
        self.shopee_order(self.ORDER, price=10900, ams=-327)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-09-01", [("SKU-A", 1, 10900)], [("ZF001", -327)])
        self.adjust(self.ORDER, -668, "BD Marketing")
        self.run_match()
        row = self.order(self.ORDER)
        self.assertEqual((row["Result"], row["Missing in AutoCount"]), ("affiliate fee not booked", "affiliate fee -6.68"))

    def test_compensation_paid_to_us_has_its_own_reason_and_is_no_return(self):
        for kind, reason in ((self.LOST, ""), ("Logistics Related Compensation", ""), (COMPENSATION, self.LOST),
                             (COMPENSATION, "Logistics Related Compensation"),
                             (COMPENSATION, "(MP) Refund (Return & Refund) for order {} ; Wrong item")):
            with self.subTest(kind=kind, reason=reason):
                self.setUp()
                self.paid_order()
                self.adjust(self.ORDER, 2180, kind, reason)
                self.run_match()
                row = self.order(self.ORDER)
                self.assertEqual((row["Result"], row["Missing in AutoCount"]),
                                 ("compensation paid to us not booked", "compensation paid to us +21.80"))
                self.assertIsNone(self.listed(self.ORDER))

    def test_compensation_that_is_not_a_plus_amount_stops(self):
        # Money taken back under one of these names is not compensation. It may be a refund, so a person looks first.
        for kind, reason in ((self.LOST, ""), (COMPENSATION, "(MP) Refund (Return & Refund) for order {} ; Wrong item")):
            for cents in (-2180, 0):
                with self.subTest(kind=kind, cents=cents):
                    self.setUp()
                    self.paid_order()
                    self.adjust(self.ORDER, cents, kind, reason)
                    self.run_match(expect=2)
                    self.assertIn("is not a plus amount", self.stderr)
                    self.assertNotIn(self.ORDER, self.stderr)

    def test_marketing_commission_on_an_invoice_without_fees_is_no_lost_fee(self):
        ShopeeTest.full_refund(self)
        self.adjust(self.ORDER, -668, "BD Marketing")
        self.run_match()
        missing = self.order(self.ORDER)["Missing in AutoCount"]
        self.assertIn("affiliate fee -6.68", missing)
        self.assertIn("fees no longer on the invoice -5.50", missing)

    def test_compensation_on_a_refunded_order_is_held_and_is_no_fee(self):
        ShopeeTest.full_refund(self)
        self.adjust(self.ORDER, 2180, COMPENSATION, self.LOST)
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Decision"], listed["Refund incl GST"], listed["Fees kept by the platform incl GST"]),
                         ("Held", "109.00", "5.50"))
        self.assertIn("paid us compensation", listed["Why held"])
        self.assertIn("compensation paid to us +21.80", self.order(self.ORDER)["Missing in AutoCount"])
        self.adjustments.clear()
        self.adjust(self.ORDER, 2180)  # under the refund type
        self.run_match()
        self.assertEqual(self.listed(self.ORDER)["Fees kept by the platform incl GST"], "5.50")
        self.assertIn("compensation paid to us +21.80", self.order(self.ORDER)["Missing in AutoCount"])

    def test_money_given_back_under_a_refund_type_is_never_a_refund(self):
        self.paid_order()
        self.adjust(self.ORDER, 2180)
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "compensation paid to us not booked")
        self.assertIsNone(self.listed(self.ORDER))
        self.adjust(self.ORDER, -2180, day="2026-09-18")  # a refund Shopee gave back
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "matches")


class BeforeThePayoutTest(Case):
    """A refund on the Adjustment sheet for a sale that is on no statement yet."""

    ORDER, PAID = "260901FAKE0003", "2609FAKE000008"

    def order_with(self, *fees, credit=None):
        ShopeeTest.full_refund(self, order=self.PAID, doc="IV-8")  # its SKU-A is an exact match
        self.invoice("Shopee", self.ORDER, "IV-3", "2026-09-01", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], [("ZF004", -1090), *fees])
        if credit:
            self.invoice("Shopee", self.ORDER, "CN-3", "2026-09-25", [("SKU-A", 1, credit)], doc_type="CN")
        self.adjust(self.ORDER, -5450)
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "not on a statement yet")
        return self.listed(self.ORDER)

    def test_refund_already_a_line_on_the_invoice_is_not_listed(self):
        self.assertIsNone(self.order_with(("ZF008", -5450)))
        self.assertEqual(self.order(self.ORDER)["Note"], "The refund line on the invoice covers the refund")

    def test_refund_already_credited_is_not_listed_and_holds_no_other_order(self):
        self.assertIsNone(self.order_with(credit=5450))
        self.assertIn("covers the refund", self.order(self.ORDER)["Note"])
        self.assertEqual(self.listed(self.PAID)["Decision"], "Exact match")

    def surplus(self, expected, *fees, credit=None):
        """A credit note for SKU-B is here too. The other order needs one for SKU-B, so it must not stay an exact match."""
        self.order_with(*fees, credit=credit)
        next(r for r in self.sales if r[2] == "IV-8")[9] = "SKU-B"
        self.run_match()
        self.assertEqual(self.listed(self.PAID)["Decision"], "Exact match")  # so far nothing for SKU-B is credited here
        self.invoice("Shopee", self.ORDER, "CN-4", "2026-09-26", [("SKU-B", 1, 2180)], doc_type="CN")
        self.run_match()
        self.assertEqual((self.order(self.ORDER)["Result"], self.listed(self.ORDER)), ("not on a statement yet", None))
        self.assertIn(expected, self.order(self.ORDER)["Note"])
        listed = self.listed(self.PAID)
        self.assertEqual(listed["Decision"], "Held")
        self.assertIn("..0003", listed["Why held"])

    def test_more_credited_than_the_refund_holds_the_other_order(self):
        self.surplus("The credit note covers the refund. More than that is credited", credit=5450)

    def test_a_credit_note_beside_the_refund_line_holds_the_other_order(self):
        self.surplus("The refund line on the invoice covers the refund. More than that is credited", ("ZF008", -5450))

    def test_a_credit_note_with_a_discount_covers_the_refund(self):
        self.order_with(credit=6540)
        self.sale_row("Shopee", self.ORDER, "CN-3", "2026-09-25", "discount", "ZB002", -1, "10.00", "CN")
        self.run_match()
        self.assertIsNone(self.listed(self.ORDER))
        self.assertEqual(self.order(self.ORDER)["Note"], "The credit note covers the refund")
        self.assertEqual(self.listed(self.PAID)["Decision"], "Exact match")

    def test_a_credit_note_is_short_of_the_refund_by_its_discount(self):
        """54.50 less 10.90 gives back 43.60, so 10.90 of the refund has no credit note."""
        self.order_with(credit=5450)
        self.assertIsNone(self.listed(self.ORDER))
        self.sale_row("Shopee", self.ORDER, "CN-3", "2026-09-25", "discount", "ZB002", -1, "10.00", "CN")
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Decision"], listed["Refund incl GST"]), ("Held", "54.50"))
        self.assertIn("credit note for another amount", listed["Why held"])
        self.assertEqual(self.listed(self.PAID)["Decision"], "Held")

    def test_a_discount_counts_for_its_own_credit_note_only(self):
        """SKU-A for 54.50 is the refund. The other credit note has the discount."""
        self.order_with(credit=5450)
        self.invoice("Shopee", self.ORDER, "CN-4", "2026-09-26", [("SKU-B", 1, 3270)], doc_type="CN")
        self.sale_row("Shopee", self.ORDER, "CN-4", "2026-09-26", "discount", "ZB002", -1, "10.00", "CN")
        self.run_match()
        self.assertIsNone(self.listed(self.ORDER))
        self.assertIn("The credit note covers the refund. More than that is credited", self.order(self.ORDER)["Note"])

    def test_two_credit_notes_or_one_item_of_a_credit_note_cover_the_refund(self):
        a, b = ("SKU-A", 1, 3270), ("SKU-B", 1, 2180)
        for notes, more in (([[a], [b]], False), ([[("SKU-A", 1, 5450), b]], True)):
            with self.subTest(notes=notes):
                self.setUp()
                for n, items in enumerate(notes):
                    self.invoice("Shopee", self.ORDER, f"CN-{n}", "2026-09-25", items, doc_type="CN")
                self.assertIsNone(self.order_with())
                self.assertIn("The credit note covers the refund", self.order(self.ORDER)["Note"])
                self.assertEqual("More than that is credited" in self.order(self.ORDER)["Note"], more)

    def test_the_discount_of_one_credit_note_is_not_taken_off_the_items_of_another(self):
        """54.50, and on another credit note 32.70 less 10.90. A refund of 43.60 is none of 54.50, 21.80 and 76.30."""
        ShopeeTest.full_refund(self, order=self.PAID, doc="IV-8")
        self.invoice("Shopee", self.ORDER, "IV-3", "2026-09-01", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], [("ZF004", -1090)])
        self.invoice("Shopee", self.ORDER, "CN-3", "2026-09-25", [("SKU-A", 1, 5450)], doc_type="CN")
        self.invoice("Shopee", self.ORDER, "CN-4", "2026-09-26", [("SKU-B", 1, 3270)], doc_type="CN")
        self.sale_row("Shopee", self.ORDER, "CN-4", "2026-09-26", "discount", "ZB002", -1, "10.00", "CN")
        self.adjust(self.ORDER, -4360)
        self.run_match()
        self.assertEqual(self.listed(self.ORDER)["Refund incl GST"], "43.60")

    def test_a_second_credit_note_without_an_item_amount_holds_the_other_order(self):
        """The first one covers the refund. The second names no item, so nobody can tell which order it belongs to."""
        for kind, code, qty, cents in (("fee", "ZF010", -1, -10900), ("fee", "ZF010", 1, 300), ("discount", "ZB002", -1, -1090),
                                       ("discount", "ZB002", -1, 1090), ("product", "SKU-MISC", 0, 0)):
            with self.subTest(kind=kind, cents=cents):
                self.setUp()
                self.order_with(credit=5450)
                self.assertEqual(self.listed(self.PAID)["Decision"], "Exact match")
                self.sale_row("Shopee", self.ORDER, "CN-4", "2026-09-26", kind, code, qty, ex(cents), "CN")
                self.run_match()
                self.assertIsNone(self.listed(self.ORDER))
                self.assertRegex(self.order(self.ORDER)["Note"], r"^The credit note covers the refund\. .* may belong to another order$")
                self.assertEqual(self.listed(self.PAID)["Decision"], "Held")

    def test_a_fee_line_on_the_credit_note_that_covers_the_refund_holds_nothing(self):
        """Also when the note's item has no units: its amount is the refund."""
        for units in (1, 0):
            with self.subTest(units=units):
                self.setUp()
                self.order_with()
                self.sale_row("Shopee", self.ORDER, "CN-3", "2026-09-25", "product", "SKU-A", units, ex(-5450), "CN")
                self.sale_row("Shopee", self.ORDER, "CN-3", "2026-09-25", "fee", "ZF004", 1, "5.00", "CN")
                self.run_match()
                self.assertIsNone(self.listed(self.ORDER))
                self.assertEqual(self.order(self.ORDER)["Note"], "The credit note covers the refund")
                self.assertEqual(self.listed(self.PAID)["Decision"], "Exact match")

    def nothing_left(self, refund, *notes, line=0):
        """Credit notes and invoice cancel out. PAID needs a credit note for SKU-B."""
        self.setUp()
        ShopeeTest.full_refund(self, order=self.PAID, doc="IV-8")
        next(r for r in self.sales if r[2] == "IV-8")[9] = "SKU-B"
        self.invoice("Shopee", self.ORDER, "IV-3", "2026-09-01", [("SKU-B", 1, 10900), ("SKU-C", 1, 5450)], [("ZF008", line)] if line else ())
        for n, items in enumerate(notes):
            self.invoice("Shopee", self.ORDER, f"CN-{n}", "2026-09-25", items, doc_type="CN")
        self.adjust(self.ORDER, *((-refund,) if refund else (-447, COMPENSATION, HANDLING)))
        self.run_match()
        self.assertEqual((self.order(self.ORDER)["Result"], self.listed(self.ORDER)), ("not on a statement yet", None))
        return self.listed(self.PAID)["Decision"], self.order(self.ORDER)["Note"]

    def test_credit_notes_for_the_whole_invoice_and_a_smaller_refund(self):
        """Shopee gave back a part only, so the order was not cancelled and one credit note is too many."""
        b, c = ("SKU-B", 1, 10900), ("SKU-C", 1, 5450)
        for refund, notes, line in ((5450, [[c], [b]], 0), (5450, [[b, c]], 0), (10900, [[("SKU-B", 1, 5450)]], -10900)):
            with self.subTest(refund=refund, notes=notes, line=line):
                decision, note = self.nothing_left(refund, *notes, line=line)
                self.assertEqual(decision, "Held")
                self.assertIn("More is credited than Shopee gave back", note)

    def test_credit_notes_for_the_whole_invoice_that_hold_no_other_order(self):
        """Cancelled, or all of it came back. AutoCount rounds each line, so the lines can add up to a few cents more."""
        b, c = ("SKU-B", 1, 10900), ("SKU-C", 1, 5450)
        for refund, notes in ((0, [[b, c]]), (16350, [[c], [b]]), (16348, [[c], [b]])):
            with self.subTest(refund=refund):
                self.assertEqual(self.nothing_left(refund, *notes), ("Exact match", ""))

    def test_one_cent_of_rounding_still_covers_the_refund(self):
        self.assertIsNone(self.order_with(("ZF008", -5451)))  # 50.01 where the refund is 50.00
        self.assertIn("refund line on the invoice covers", self.order(self.ORDER)["Note"])
        self.setUp()
        self.assertIsNotNone(self.order_with(("ZF008", -5452)))  # 50.02
        for cents, listed in ((1, False), (2, True)):
            with self.subTest(cents=cents):
                self.setUp()
                self.assertEqual(bool(self.order_with(credit=5450 + cents)), listed)
                self.assertEqual(self.listed(self.PAID)["Decision"], "Held" if listed else "Exact match")

    def test_another_amount_does_not_cover_the_refund(self):
        for fees, credit, why in (((("ZF008", -1090),), None, "refund line for another amount"), ((), 1090, "credit note for another amount")):
            with self.subTest(why=why):
                self.setUp()
                listed = self.order_with(*fees, credit=credit)
                self.assertEqual((listed["Decision"], listed["Refund incl GST"]), ("Held", "54.50"))
                self.assertIn(why, listed["Why held"])
                self.assertEqual(self.listed(self.PAID)["Decision"], "Held" if credit else "Exact match")

    def test_order_that_lost_its_fees_stays_listed_when_only_a_handling_fee_is_known(self):
        ShopeeTest.full_refund(self)
        self.invoice("Shopee", self.ORDER, "IV-3", "2026-09-01", [("SKU-A", 1, 10900)])
        self.adjust(self.ORDER, -447, COMPENSATION, HANDLING)
        self.run_match()
        self.assertIn("looks like a full refund", self.listed(self.ORDER)["Why held"])
        self.invoice("Shopee", self.ORDER, "CN-3", "2026-09-25", [("SKU-A", 1, 1090)], doc_type="CN")
        self.run_match()
        self.assertIsNone(self.listed(self.ORDER))
        self.assertIn("..0003", self.listed("2609FAKE000001")["Why held"])  # the credit note may belong there


class RulesOfTheAdjustmentSheetTest(Case):
    """Rules that already held but had no test that fails when they are broken."""

    ORDER = ShopeeAdjustmentTest.ORDER
    paid_order = ShopeeAdjustmentTest.paid_order

    def test_a_sheet_without_its_total_row_stops(self):
        self.paid_order()
        self.adjust(self.ORDER, -5450)
        path = self.dir / "cut.xlsx"
        for rows in ([], None):  # no rows at all, which would otherwise look like a sheet with no adjustments, and one row
            self.income_workbook(path, adjustments=rows, total_row=False)
            with self.assertRaisesRegex(ms.StatementError, "own total"):
                ms.read_shopee([path])

    def test_an_adjustment_without_an_order_number_stops(self):
        self.paid_order()
        self.adjust("", -668, "BD Marketing")
        self.run_match(expect=2)
        self.assertIn("unknown adjustment", self.stderr)

    def test_later_refund_on_an_invoice_without_fees(self):
        # The plugin took the fee lines off for a full refund, and Shopee took a little more back later.
        ShopeeTest.full_refund(self)
        self.adjust(self.ORDER, -545)
        self.run_match()
        self.assertEqual(self.order(self.ORDER)["Result"], "return not booked")
        missing = self.order(self.ORDER)["Missing in AutoCount"]
        self.assertIn("refund after the payout -5.45", missing)
        self.assertIn("fees no longer on the invoice -5.50", missing)
        listed = self.listed(self.ORDER)  # the later refund is a refund, so it is not also a fee Shopee kept
        self.assertEqual((listed["Refund incl GST"], listed["Fees kept by the platform incl GST"]), ("114.45", "5.50"))

    def test_refund_date_is_the_day_of_the_refund_not_of_a_fee(self):
        self.paid_order()
        self.adjust(self.ORDER, -447, COMPENSATION, HANDLING, day="2026-09-10")
        self.adjust(self.ORDER, -5450, day="2026-09-19")
        self.adjust(self.ORDER, -447, COMPENSATION, HANDLING, day="2026-09-27")
        self.run_match()
        self.assertEqual(self.listed(self.ORDER)["Refund date"], "2026-09-19")

    def test_refund_date_is_the_first_of_two_refunds(self):
        self.paid_order()
        self.adjust(self.ORDER, -2180, day="2026-09-19")
        self.adjust(self.ORDER, -1090, day="2026-09-12")
        self.run_match()
        listed = self.listed(self.ORDER)
        self.assertEqual((listed["Refund date"], listed["Refund incl GST"]), ("2026-09-12", "32.70"))

    def test_lazada_refund_without_a_credit_note_is_never_taken_as_booked(self):
        # Another unknown line happens to equal the refund. Without a credit note it stays open.
        number = LazadaTest.ORDER
        self.lazada_sale(number, [("1", "SKU-A", 10900), ("2", "SKU-B", 21800)])
        self.lazada_return(number, "2", "SKU-B", 21800)
        back = -sum(self.unit_lines(21800).values())
        self.lazada_invoice(number, "IV-L1", [("SKU-A", 10900), ("SKU-B", 21800)], extra=[("ZF099", back)])
        self.run_match(expect=1)
        self.assertEqual(self.order(number)["Result"], "no reason found")
        self.assertEqual(self.listed(number)["Decision"], "Held")


class CompareLazadaTest(Case):
    """The raw Lazada export against finance's joined file, before the tool relies on the raw one."""

    HEADER = ["Month", "Transaction Date", "Fee Name", "Amount incl GST (S$)", "Order Number", "Order Line ID",
              "Order Creation Date", "Seller SKU", "Statement Number"]

    def compare(self, change=lambda rows: None, expect=0):
        self.lazada.clear()
        self.lazada_sale("900000000000001", [("1", "SKU-A", 10900), ("2", "SKU-B", 21800)])
        _, raw, _, _ = self.files()
        joined = [["x", r[2], r[3], r[4], r[10], r[11], r[9], r[12], r[1]] for r in self.lazada]
        before = ["x", "31 Jul 2026", "Commission", "-1.00", "900000000000007", "1", "30 Jul 2026", "SKU-A", "S"]
        change(joined)
        book = self.dir / "joined.xlsx"
        write_xlsx(book, {"Transactions": [self.HEADER, before, *joined]})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ms.main(["--raw-lazada", str(raw), "--joined-lazada", str(book)])
        self.assertEqual(code, expect, out.getvalue() + err.getvalue())
        self.assertNotIn("900000000000001", out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def test_equal_files_pass_and_lines_outside_the_raw_period_do_not_count(self):
        self.assertIn("The two sources are equal", self.compare())

    def test_a_missing_line_and_a_changed_amount_are_shown(self):
        def change(rows):
            rows.pop(0)
            rows[0][3] = "-5.46"
        text = self.compare(change, expect=1)
        self.assertIn("2 lines only in the raw export", text)
        self.assertIn("1 line only in the joined file", text)
        self.assertIn("1 line only in the joined file", self.compare(lambda rows: rows.append(rows[0]), expect=1))

    def test_the_same_money_with_another_detail_names_the_column(self):
        def change(rows):
            rows[0][8] = "OTHER"
        text = self.compare(change, expect=1)
        self.assertIn("1 of them has the same day, fee, amount and order, but another Statement Number", text)

    def test_an_unknown_fee_stops_the_comparison(self):
        def change(rows):
            rows[0][2] = "Brand New Fee"
        self.assertIn("Brand New Fee", self.compare(change, expect=2))


class ExGstTest(unittest.TestCase):
    def test_rounds_to_the_nearest_cent_on_both_signs(self):
        self.assertEqual([ms.ex_gst(c, 9) for c in (10900, -10900, 100, -100, 6, 0)], [10000, -10000, 92, -92, 6, 0])


if __name__ == "__main__":
    unittest.main()
