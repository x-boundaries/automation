"""Offline tests for monthly marketplace sales from SiteGiant (marketplace_sales.py, marketplace_sitegiant.py).

Every order number, item code and price here is made up. The files have the columns of SiteGiant's real
exports, and every test runs the real command over them unless it says otherwise.
"""

import contextlib
import csv
import io
import json
import sys
import unittest
import zipfile
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_match as mm  # noqa: E402
import marketplace_sales as sales  # noqa: E402
import marketplace_sitegiant as sg  # noqa: E402
import marketplace_statements as ms  # noqa: E402
import test_marketplace_match as base  # noqa: E402

SHOPEE_HEADER = [
    "Order ID", "Shopee Order No", "Order Date", "SiteGiant Order Status", "Shopee Order Status", "Courier Company",
    "Tracking No", "Total Order Weight (KG)", "Total Order Amount (SGD)", "Customer Paid Shipping (SGD)",
    "Shopee Shipping Rebate (SGD)", "Shopee Shipping Charge (SGD)", "Shipping Fee SST (SGD)",
    "Different Amount Shipping Fee (SGD)", "Service Fee (SGD)", "Seller Coin Cash Back (SGD)", "Transaction Fee (SGD)",
    "Commission Fee (SGD)", "Platform Infrastructure Fee (SGD)", "Seller Return Refund (SGD)", "Reverse Shipping Fee (SGD)",
    "Reverse Shipping Fee SST (SGD)", "Shopee Voucher (SGD)", "Voucher From Seller (SGD)", "Seller Voucher Code",
    "Vouchers & Rebates (SGD)", "Shipping Seller Proctection Fee (SGD)", "AMS Commission Fee (SGD)",
    "Ads Escrow Top Up Fee (SGD)", "Product Goods & Services Tax (SGD)", "Value Added Tax (SGD)", "Import Duty (SGD)",
    "Order Adjustment Amount (SGD)", "Shopee Payout Amount (SGD)",
]
LAZADA_TEXT = [
    "Order ID", "Lazada Order No", "Order Date", "Sitegiant Order Status", "Lazada Order Status", "Courier Company",
    "Tracking No", "Total Order Weight (KG)", "Transaction Date",
]
LAZADA_FEES = [
    "Shipping Fee Paid by Seller", "Seller Virtual Credit-LazCoins Discount Rebate", "Seller Virtual Credit - Co-fund Voucher ",
    "Commission", "Payment Fee", "Item Price Credit", "Promotional Charges Vouchers", "Sponsored Affiliates",
    "Reversal of Seller Virtual Credit-LazCoins Discount Rebate", "Reversal Commission", "Reversal Item Price",
    "Reversal Promotional Charges Vouchers", "Lost Claim",
]
RETURN_HEADER = [
    "No.", "Return SN", "Order ID", "COID", "Channel", "Return Tracking No", "Total Refund Amount", "Order Date", "Create Time",
    "Due Time", "Received", "Draft", "Restored", "Date Restored", "Parcel Received Date", "Remark", "Return Reason",
    "Return Reason Description", "Return Order Status", "Product Name", "iSKU", "SKU", "Parent SKU", "Variant SKU",
    "Returned Quantity", "Restored Quantity",
]
SHOPEE_NAMES = {
    "refund": "Seller Return Refund (SGD)", "rebate": "Vouchers & Rebates (SGD)", "commission": "Commission Fee (SGD)",
    "service": "Service Fee (SGD)", "ams": "AMS Commission Fee (SGD)", "charge": "Shopee Shipping Charge (SGD)",
    "paid_shipping": "Customer Paid Shipping (SGD)", "reverse": "Reverse Shipping Fee (SGD)", "adjustment": "Order Adjustment Amount (SGD)",
}


class SalesCase(base.Case):
    def setUp(self):
        super().setUp()
        self.payments = {"Shopee": [], "Lazada": []}
        self.returns = []
        self.headers = {"Shopee": list(SHOPEE_HEADER), "Lazada": LAZADA_TEXT + LAZADA_FEES, "returns": list(RETURN_HEADER)}
        self.months = ["2026-11"]
        self.extra = []

    # --- SiteGiant's files. Amounts in cents with GST, signed as in the export.
    def shopee_row(self, order, sale, day="2026-11-10", status="Completed", **amounts):
        """`sale` is the net sale before any refund. The payout is worked out from the parts, as Shopee does."""
        payout = (sale + amounts.get("refund", 0) + amounts.get("charge", 0) + amounts.get("paid_shipping", 0) + amounts.get("adjustment", 0)
                  - sum(amounts.get(k, 0) for k in ("commission", "service", "ams", "reverse")))
        cells = {name: "0" for name in SHOPEE_HEADER[8:]}
        cells.update({
            "Order ID": "1", "Shopee Order No": order, "Order Date": f"{day} 10:00:00", "SiteGiant Order Status": status,
            "Shopee Order Status": status, "Total Order Weight (KG)": "1.00", "Seller Voucher Code": "FAKECODE",
            "Shopee Payout Amount (SGD)": base.money(payout), **{SHOPEE_NAMES[k]: base.money(v) for k, v in amounts.items()}})
        self.payments["Shopee"].append(cells)
        return cells

    def lazada_row(self, order, day="2026-11-10", status="Completed", **amounts):
        names = {
            "price": "Item Price Credit", "voucher": "Promotional Charges Vouchers", "commission": "Commission",
            "rebate": "Seller Virtual Credit-LazCoins Discount Rebate", "cofund": "Seller Virtual Credit - Co-fund Voucher ",
            "back": "Reversal Item Price", "voucher_back": "Reversal Promotional Charges Vouchers", "claim": "Lost Claim",
            "rebate_back": "Reversal of Seller Virtual Credit-LazCoins Discount Rebate", "affiliate": "Sponsored Affiliates",
            "shipping": "Shipping Fee Paid by Seller",
        }
        cells = {name: "0" for name in LAZADA_FEES}
        cells.update({
            "Order ID": "#1", "Lazada Order No": f"#{order}", "Order Date": f"{day} 10:00:00", "Sitegiant Order Status": status,
            "Lazada Order Status": status, "Total Order Weight (KG)": "1.00", "Transaction Date": "12 Nov 2026, 13 Dec 2026",
            **{names[k]: base.money(v) for k, v in amounts.items()}})
        self.payments["Lazada"].append(cells)
        return cells

    def came_back(self, order, item, units=1, status="ACCEPTED", platform="Shopee", number="R1", day="2026-12-28"):
        self.returns.append({
            "Return SN": number, "Order ID": "1", "COID": order, "Channel": f"{platform}SG - Fake shop", "Total Refund Amount": "SGD 1.00",
            "Order Date": "2026-11-10 10:00:00", "Create Time": f"{day} 11:00:00", "Return Order Status": status, "iSKU": item,
            "Returned Quantity": str(units)})
        return self.returns[-1]

    def shopee_sold(self, order, cents, day="2026-11-10", items=None, fees=(("ZF005", -300),), **amounts):
        """An order on both sides: in SiteGiant's report and on an AutoCount invoice of the same sale."""
        self.shopee_row(order, cents + amounts.get("rebate", 0), day, **amounts)
        self.invoice("Shopee", order, f"IV-{order[-4:]}", day, items or [("SKU-A", 1, cents)], fees)
        if amounts.get("refund"):  # the return list has every Shopee refund
            self.came_back(order, "SKU-A")

    def every_day(self):
        """A shop sells almost every day; one equal order every third day and channel, 10.90 with GST each."""
        for month in self.months:
            day = date.fromisoformat(f"{month}-01")
            while day.isoformat()[:7] == month:
                text = day.isoformat()
                for platform, order in (("Shopee", f"FAKES{day:%m%d}"), ("Lazada", f"FAKEL{day:%m%d}")):
                    if any(order in row.values() or f"#{order}" in row.values() for row in self.payments[platform]):
                        continue
                    if platform == "Shopee":
                        self.shopee_row(order, 1090, text)
                    else:
                        self.lazada_row(order, text, price=1090)
                    self.invoice(platform, order, f"IV-{order}", text, [("SKU-F", 1, 1090)])
                day += timedelta(days=3)

    # --- running
    def export(self, name, header, rows, folder="exports", zipped=False):
        (self.dir / folder).mkdir(exist_ok=True)
        path = self.dir / folder / f"{name}.xlsx"
        base.write_xlsx(path, {"Worksheet": [header, *([row.get(c, "") for c in header] for row in rows)]}, shared=True)
        if zipped:
            with zipfile.ZipFile(path.with_suffix(".zip"), "w") as archive:
                archive.write(path, f"{name}_1.xlsx")
            return path.with_suffix(".zip")
        return path

    def run_sales(self, out="out", expect=0, previous=None, month=None, fill=True, more=()):
        if fill:
            self.every_day()
        _, _, books, settings = self.files()
        argv = ["--settings", str(settings), "--out", str(self.dir / out), "--autocount-read-on", self.read_on,
                "--month", month or self.months[-1], "--sales-lines", *map(str, books), "--sitegiant-payments",
                str(self.export("shopee", self.headers["Shopee"], self.payments["Shopee"], zipped=True)),
                str(self.export("lazada", self.headers["Lazada"], self.payments["Lazada"])), *map(str, self.extra),
                "--sitegiant-returns", str(self.export("returns", self.headers["returns"], self.returns)),
                *(["--previous", str(self.dir / previous)] if previous else ["--first-run"]), *more]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = mm.main(argv)
        self.stdout, self.stderr = stdout.getvalue(), stderr.getvalue()
        self.assertEqual(code, expect, self.stdout + self.stderr)
        self.out = self.dir / out

    def stops(self, text, **options):
        self.run_sales(expect=2, **options)
        self.assertIn(text, self.stderr)
        self.assertFalse((self.dir / options.get("out", "out")).exists())

    def sale(self, order):
        return self.table("sitegiant_orders.csv")[order]

    def month_row(self, channel, month="2026-11"):
        return next(r for r in self.table("monthly_sales.csv", None) if (r["Month"], r["Channel"]) == (month, channel))

    def why(self, channel, month="2026-11"):
        return {r["Reason"]: (int(r["Orders"]), r["SiteGiant minus AutoCount ex GST"])
                for r in self.table("why_different.csv", None) if (r["Month"], r["Channel"]) == (month, channel)}

    def result(self, order):
        row = self.sale(order)
        return row["Reason"], row["SiteGiant net sale ex GST"], row["Difference"]


class NetSaleTest(SalesCase):
    def test_shopee_net_sale_leaves_out_fees_commission_and_shipping(self):
        self.shopee_sold("2611FAKE000001", 10900, commission=981, service=327, ams=218, charge=-429, paid_shipping=199, adjustment=-447)
        self.run_sales()
        row = self.sale("2611FAKE000001")
        self.assertEqual(self.result("2611FAKE000001"), ("equal", "100.00", "0.00"))
        self.assertEqual(
            [row[c] for c in ("Fees incl GST", "Affiliate commission incl GST", "Shipping incl GST", "Other charges incl GST", "Payout incl GST")],
            ["13.08", "2.18", "2.30", "4.47", "86.97"])

    def test_lazada_net_sale_has_vouchers_and_what_lazada_pays_towards_them(self):
        self.lazada_row("900000000001", price=10900, voucher=-2180, cofund=1090, commission=-545, affiliate=-109, shipping=-486)
        self.invoice("Lazada", "900000000001", "IV-1", "2026-11-10", [("SKU-A", 1, 10900)], [("ZF003", -545)])
        self.sale_row("Lazada", "900000000001", "IV-1", "2026-11-10", "discount", "ZD003", 1, "-10.00")
        self.run_sales()
        row = self.sale("900000000001")
        self.assertEqual(self.result("900000000001"), ("equal", "90.00", "0.00"))
        self.assertEqual([row[c] for c in ("Fees incl GST", "Affiliate commission incl GST", "Shipping incl GST", "Payout incl GST")],
                         ["5.45", "1.09", "4.86", "86.70"])

    def test_every_lazada_fee_name_lands_in_exactly_one_place(self):
        """A fee that is neither sale nor charge would silently change the figure. Read one report per fee name."""
        places = {}
        for fee in ms.LAZADA_FEES:
            header = [*LAZADA_TEXT, *dict.fromkeys(["Item Price Credit", fee])]
            row = {**dict.fromkeys(header, "0"), "Lazada Order No": "#1", "Order Date": "2026-11-10 10:00:00", fee: "-7.00"}
            path = self.export("one", header, [row])
            order = next(iter(sg.SiteGiantFiles([path], [self.export("none", RETURN_HEADER, [])]).read().orders.values()))
            self.assertEqual(order.payout, -700, fee)
            parts = {"net_sale": -order.net_sale, "fees": order.fees, "affiliate": order.affiliate, "shipping": order.shipping, "other": order.other}
            self.assertEqual({v for v in parts.values()}, {0, 700}, fee)
            places.setdefault(next(k for k, v in parts.items() if v), set()).add(fee)
        self.assertEqual(places["net_sale"], {
            "Item Price Credit", "Reversal Item Price", "LazCoins Discount", "Reversal of LazCoins Discount", "Price Cut Discount",
            "Reversal Price Cut Discount", "Promotional Charges Flexi-Combo", "Reversal Promotional Charges Flexi-Combo",
            "Promotional Charges Vouchers", "Reversal Promotional Charges Vouchers", "Seller Virtual Credit - Co-fund Voucher",
            "Reverse - Seller Virtual Credit - Co-fund Voucher", "Seller Virtual Credit - Co-fund Price Cut",
            "Reverse - Seller Virtual Credit - Co-fund Price Cut", "Seller Virtual Credit-LazCoins Discount Rebate",
            "Reversal of Seller Virtual Credit-LazCoins Discount Rebate"})
        self.assertEqual(places["affiliate"], {f for f, kind in ms.LAZADA_FEES.items() if kind == ms.AFFILIATE})
        self.assertIn("Shipping Fee Voucher (by Lazada)", places["shipping"])
        self.assertIn("LazCoins Discount Promotion Fee", places["fees"])
        self.assertIn("Lost Claim", places["other"])

    def test_the_month_is_rounded_once_and_its_reasons_add_up(self):
        for n in range(4):  # 10.00 is 9.1743 without GST: four times 9.17 would be 36.68, the sum is 36.70
            self.shopee_sold(f"2611FAKE00000{n}", 1000)
        self.shopee_sold("2611FAKE000009", 5450, refund=-5450, fees=())
        self.run_sales()
        row = self.month_row("Shopee")  # ten equal orders of 10.00 come on top
        self.assertEqual((row["SiteGiant net sales ex GST"], row["AutoCount net sales ex GST"], row["Difference"]), ("136.70", "186.68", "-49.98"))
        self.assertEqual(self.why("Shopee"), {"return not booked": (1, "-50.00"), "equal": (14, "0.02")})
        self.assertEqual((row["Orders"], row["Orders that differ"]), ("15", "1"))


class ReasonTest(SalesCase):
    ORDER = "2611FAKE000001"
    LAZADA = "900000000001"

    def lazada_sold(self, price=10900, cents=None, **amounts):
        self.lazada_row(self.LAZADA, price=price, **amounts)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, cents or price)], [("ZF003", -545)])

    def test_shopee_refund_with_nothing_in_autocount(self):
        self.shopee_sold(self.ORDER, 10900, refund=-10900, reverse=299, fees=())
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("return not booked", "0.00", "-100.00"))
        self.assertEqual(self.sale(self.ORDER)["Returns ex GST"], "100.00")
        self.assertEqual(self.sale(self.ORDER)["Payout incl GST"], "-2.99")

    def test_refund_booked_as_an_expense_line_is_named(self):
        self.shopee_sold(self.ORDER, 10900, refund=-2180, items=[("SKU-A", 5, 10900)], fees=[("ZF005", -300), ("ZF008", -2180)])
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("return booked as an expense line, not taken off sales", "80.00", "-20.00"))
        self.assertEqual(self.sale(self.ORDER)["Note"], "refund -20.00")

    def test_an_expense_line_for_another_amount_is_shown(self):
        self.shopee_sold(self.ORDER, 10900, refund=-2180, items=[("SKU-A", 5, 10900)], fees=[("ZF008", -1090)])
        self.run_sales()
        self.assertEqual(self.sale(self.ORDER)["Note"], "refund -20.00; the expense line is -10.00")

    def test_refund_after_the_payout_is_valued_at_the_invoice_price_after_discounts(self):
        # Items 60.00 and 40.00, a discount of 10.00: the item of 40.00 is 40% of the 90.00 that is left.
        self.shopee_row(self.ORDER, 9810)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 6540), ("SKU-B", 2, 4360)])
        self.sale_row("Shopee", self.ORDER, "IV-1", "2026-11-10", "discount", "ZD001", 1, "-10.00")
        self.came_back(self.ORDER, "SKU-B", 1)
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("return not booked", "72.00", "-18.00"))
        self.assertEqual(self.sale(self.ORDER)["Note"], "refund only on the return list -18.00")

    def test_a_return_that_did_not_happen_changes_nothing(self):
        self.shopee_sold(self.ORDER, 10900)
        self.came_back(self.ORDER, "SKU-A", status="REQUEST_CANCEL")
        self.came_back(self.ORDER, "SKU-A", status="CANCELLED", number="R2")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("equal", "100.00", "0.00"))

    def test_refunds_with_their_credit_note_are_equal(self):
        self.shopee_sold(self.ORDER, 10900, refund=-10900)
        self.shopee_sold("2611FAKE000002", 10900)
        self.came_back("2611FAKE000002", "SKU-A")
        for order in (self.ORDER, "2611FAKE000002"):  # a credit note counts in the month of its order
            self.invoice("Shopee", order, "CN-" + order[-1], "2026-12-15", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_sales()
        for order in (self.ORDER, "2611FAKE000002"):
            self.assertEqual(self.result(order), ("equal", "0.00", "0.00"))

    def test_rebate_alone_and_together_with_a_return(self):
        self.shopee_sold(self.ORDER, 10900, rebate=684)
        self.lazada_sold(price=10900, back=-5450, rebate=218, rebate_back=-109)
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("platform rebate not in AutoCount", "106.28", "6.28"))
        self.assertEqual(self.result(self.LAZADA), ("return not booked", "51.00", "-49.00"))
        self.assertEqual(self.sale(self.LAZADA)["Note"], "refund -50.00; rebate 1.00")

    def test_lazada_refund_in_the_report_is_not_taken_off_again_for_the_return_list(self):
        self.lazada_sold(price=10900, back=-5450)
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")
        self.run_sales()
        self.assertEqual(self.result(self.LAZADA), ("return not booked", "50.00", "-50.00"))

    def test_an_item_cancelled_before_delivery_leaves_only_the_rebate(self):
        self.lazada_sold(price=5450, cents=10900, rebate=109)
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-11-12", [("SKU-A", 1, 5450)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.result(self.LAZADA), ("platform rebate not in AutoCount", "51.00", "1.00"))

    def test_credit_note_ahead_of_the_report(self):
        self.lazada_sold(status="Returned", rebate=109)
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-02", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.result(self.LAZADA), ("credit note, return not in SiteGiant's report yet", "101.00", "101.00"))

    def test_cancelled_orders(self):
        self.shopee_sold(self.ORDER, 0, items=[("SKU-A", 1, 10900)], fees=())
        self.payments["Shopee"][-1]["SiteGiant Order Status"] = "Cancelled"
        self.shopee_row("2611FAKE000002", 0, status="Cancelled")  # never invoiced
        self.came_back("2611FAKE000002", "SKU-A")
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])  # Lazada's report leaves them out
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-11-11", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("cancelled or lost, invoice not credited", "0.00", "-100.00"))
        self.assertEqual(self.result("2611FAKE000002"), ("equal", "0.00", "0.00"))
        self.assertEqual(self.result(self.LAZADA), ("equal", "", "0.00"))

    def test_an_order_whose_amounts_are_still_to_come(self):
        self.shopee_sold(self.ORDER, 0, items=[("SKU-A", 1, 10900)])
        self.payments["Shopee"][-1]["SiteGiant Order Status"] = "Shipped"
        self.run_sales()
        self.assertEqual(self.result(self.ORDER)[0], "no amounts in SiteGiant's report yet")
        self.assertEqual(self.sale(self.ORDER)["Note"], "SiteGiant status: Shipped")

    def test_orders_without_an_invoice(self):
        self.shopee_row(self.ORDER, 10900)
        self.lazada_row(self.LAZADA, status="Lost Or Damaged", claim=8891)
        self.invoice("Shopee", "2611FAKE000003", "CN-1", "2026-11-12", [("SKU-A", 1, 1090)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("no invoice in AutoCount", "100.00", "100.00"))
        self.assertEqual(self.result(self.LAZADA), ("equal", "0.00", "0.00"))
        self.assertEqual(self.sale(self.LAZADA)["Note"], "no invoice, but the platform paid 88.91 with GST")
        self.assertEqual(self.sale("2611FAKE000003")["Reason"], "credit note without an invoice")

    def test_an_invoice_the_report_does_not_have_fails_the_run(self):
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "not in SiteGiant's report")
        self.assertIn("Not in SiteGiant's report: Shopee ..0001 (IV-1)", self.stdout)

    def test_a_difference_no_rule_explains_fails_the_run(self):
        self.shopee_sold(self.ORDER, 10900, items=[("SKU-A", 1, 10904)])  # 0.04 is more than rounding
        self.shopee_sold("2611FAKE000002", 10900, items=[("SKU-A", 1, 10903)])
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")
        self.assertEqual(self.result("2611FAKE000002")[0], "equal")
        self.assertIn("No reason found: Shopee ..0001 (IV-0001)", self.stdout)

    def test_a_credit_note_for_another_amount_than_the_refund_fails_the_run(self):
        self.shopee_sold(self.ORDER, 10900, refund=-5450, items=[("SKU-A", 2, 10900)])
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-11-12", [("SKU-A", 1, 4360)], doc_type="CN")
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")

    def test_a_credit_note_is_not_called_early_when_the_report_already_has_a_refund(self):
        # The invoice equals the net sale by chance only: the report has a sale of 150.00 and a refund of 50.00.
        self.lazada_sold(price=16350, cents=10900, back=-5450)
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-11-12", [("SKU-A", 1, 5450)], doc_type="CN")
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.LAZADA), ("no reason found", "100.00", "50.00"))

    def test_a_returned_item_that_cannot_be_valued_fails_the_run(self):
        self.shopee_sold(self.ORDER, 10900)
        self.came_back(self.ORDER, "SKU-OTHER")
        self.shopee_sold("2611FAKE000002", 10900)
        self.came_back("2611FAKE000002", "SKU-A", units=2)
        self.run_sales(expect=1)
        self.assertIn("returned item SKU-OTHER is not on the invoice", self.sale(self.ORDER)["Note"])
        self.assertEqual(self.result("2611FAKE000002")[0], "no reason found")

    def test_a_second_refund_after_the_one_in_the_report_fails_the_run(self):
        items = [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)]
        self.shopee_sold(self.ORDER, 10900, refund=-5450, items=items)
        self.run_sales("one")
        self.assertEqual(self.result(self.ORDER)[0], "return not booked")
        self.came_back(self.ORDER, "SKU-B", number="R2")
        self.run_sales("two", expect=1)
        self.assertIn("a second refund may be missing", self.sale(self.ORDER)["Note"])


class ReaderTest(SalesCase):
    def test_an_unknown_or_missing_column_stops_the_run(self):
        for name in ("Shopee", "Lazada", "returns"):
            for change, text in ((lambda h: h + ["New Charge"], "unknown columns ['New Charge']"), (lambda h: [c for c in h if c != h[2]], "missing columns")):
                with self.subTest(file=name, text=text):
                    kept = self.headers[name]
                    self.headers[name] = change(kept)
                    self.stops(text)
                    self.headers[name] = kept

    def test_an_amount_nobody_has_seen_before_stops_the_run(self):
        self.shopee_sold("2611FAKE000001", 10900)
        for column, value in (("Platform Infrastructure Fee (SGD)", "0.50"), ("Commission Fee (SGD)", "-1.00"),
                              ("Seller Return Refund (SGD)", "1.00"), ("Shopee Payout Amount (SGD)", "")):
            with self.subTest(column=column):
                kept = self.payments["Shopee"][0][column]
                self.payments["Shopee"][0][column] = value
                self.stops(column)
                self.payments["Shopee"][0][column] = kept

    def test_an_unknown_return_status_channel_or_number_of_units_stops_the_run(self):
        self.shopee_sold("2611FAKE000001", 10900)
        row = self.came_back("2611FAKE000001", "SKU-A")
        for column, value, text in (("Return Order Status", "JUDGING", "unknown return status 'JUDGING'"), ("Channel", "Elsewhere", "unknown channel"),
                                    ("Returned Quantity", "1.5", "not a number of units"), ("iSKU", "", "iSKU is empty")):
            with self.subTest(column=column):
                kept, row[column] = row[column], value
                self.stops(text)
                row[column] = kept

    def test_the_same_order_in_two_files(self):
        self.shopee_sold("2611FAKE000001", 10900)
        cells = dict(self.payments["Shopee"][0])
        self.extra = [self.export("again", SHOPEE_HEADER, [cells])]
        self.run_sales()
        self.assertEqual(self.month_row("Shopee")["SiteGiant net sales ex GST"], "200.00")
        cells["Shopee Payout Amount (SGD)"] = "100.00"
        self.extra = [self.export("again", SHOPEE_HEADER, [cells])]
        self.stops("in two files with different amounts", out="two")

    def test_the_same_return_in_two_lists_counts_once(self):
        self.shopee_sold("2611FAKE000001", 10900, items=[("SKU-A", 3, 10900)])
        row = self.came_back("2611FAKE000001", "SKU-A")
        again = self.export("again", RETURN_HEADER, [row])
        self.run_sales(more=["--sitegiant-returns", str(again), str(self.dir / "exports" / "returns.xlsx")])
        self.assertEqual(self.result("2611FAKE000001"), ("return not booked", "66.67", "-33.33"))
        changed = self.export("changed", RETURN_HEADER, [{**row, "Return Order Status": "CANCELLED"}])
        self.stops("a return is in two files with a different status", out="two", more=["--sitegiant-returns", str(again), str(changed)])

    def test_every_workbook_in_a_zip_is_read(self):
        self.shopee_sold("2611FAKE000001", 10900)
        self.every_day()
        first, second = (self.export(n, SHOPEE_HEADER, rows) for n, rows in (("p1", self.payments["Shopee"][:1]), ("p2", self.payments["Shopee"][1:])))
        both = self.dir / "both.zip"
        with zipfile.ZipFile(both, "w") as archive:
            archive.write(first, "a_1.xlsx")
            archive.write(second, "a_2.xlsx")
        orders = sg.SiteGiantFiles([both], [self.export("none", RETURN_HEADER, [])]).read().orders
        self.assertEqual(len(orders), 11)

    def test_a_file_that_is_not_an_export_stops_the_run(self):
        junk = self.dir / "junk.zip"
        junk.write_bytes(b"not a zip")
        self.extra = [junk]
        self.stops("junk.zip: not a readable workbook or zip file")
        self.extra = [self.export("other", ["Something"], [])]
        self.stops("not a SiteGiant payment report")


class AnotherSourceTest(SalesCase):
    def test_the_rules_take_any_source_that_returns_the_same_data(self):
        """The seam for a later API reader: no file, no path, the same figures."""
        self.shopee_sold("2611FAKE000001", 10900)
        self.came_back("2611FAKE000001", "SKU-A")
        self.run_sales()
        read = sg.SiteGiantFiles([self.dir / "exports" / "shopee.zip", self.dir / "exports" / "lazada.xlsx"], [self.dir / "exports" / "returns.xlsx"]).read()

        class Elsewhere(sg.SalesSource):
            def read(self):
                return sg.SalesData({key: sg.SiteGiantOrder(**vars(order)) for key, order in read.orders.items()}, read.newest_return)

        books = mm.read_sales_files(self.files()[2], {"Shopee", "Lazada"}, date(2026, 8, 1), date(2026, 12, 29)).orders
        result = sales.MonthlySales(Elsewhere().read(), books, mm.Booked(), sales.Comparer(9, "ZF008"), sales.Month(2026, 11), sales.Reported(), ("Shopee", "Lazada"))
        for name, rows in sales.tables(result).items():
            self.assertEqual(mm._csv(rows[0], rows[1:]), (self.out / name).read_bytes(), name)


class LateChangeTest(SalesCase):
    ORDER = "2610FAKE000001"

    def setUp(self):
        super().setUp()
        self.months = ["2026-10"]
        self.shopee_sold(self.ORDER, 10900, "2026-10-10")
        self.run_sales("october")
        self.assertIn("not reported before, so no late change can be shown", self.stdout)
        self.months = ["2026-10", "2026-11"]

    def test_a_late_return_shows_in_its_own_month(self):
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales("november", previous="october")
        row = self.month_row("Shopee", "2026-10")
        self.assertEqual([row[c] for c in ("SiteGiant net sales ex GST", "Reported last time", "Change since then", "Difference", "Difference last time")],
                         ["110.00", "210.00", "-100.00", "-100.00", "0.00"])
        self.assertEqual(self.month_row("Shopee")["Reported last time"], "not reported before")
        self.assertEqual([list(r.values()) for r in self.table("late_changes.csv", None)],
                         [["2026-10", "Shopee", self.ORDER, "100.00", "0.00", "-100.00", "return added"]])
        self.assertIn("Changed since the last run: 1 Shopee order of 2026-10", self.stdout)

    def test_a_second_run_with_nothing_new_changes_nothing(self):
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales("november", previous="october")
        self.run_sales("again", previous="november")
        rows = self.table("monthly_sales.csv", None)
        self.assertEqual([(r["Month"], r["Channel"], r["Change since then"]) for r in rows], [
            ("2026-10", "Shopee", "0.00"), ("2026-10", "Lazada", "0.00"), ("2026-11", "Shopee", "0.00"), ("2026-11", "Lazada", "0.00")])
        self.assertEqual(self.table("late_changes.csv", None), [])
        self.assertIn("Changed since the last run: nothing", self.stdout)
        self.assertEqual((self.dir / "again" / "reported.json").read_bytes(), (self.dir / "november" / "reported.json").read_bytes())

    def test_a_late_credit_note_changes_the_difference_and_not_the_sales(self):
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales("november", previous="october")
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-12-15", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_sales("again", previous="november")
        row = self.month_row("Shopee", "2026-10")
        self.assertEqual((row["Change since then"], row["Difference"], row["Difference last time"]), ("0.00", "0.00", "-100.00"))

    def test_what_else_can_change(self):
        self.payments["Shopee"][0]["Shopee Payout Amount (SGD)"] = "119.90"  # the same order, sold for 10.90 more
        self.sales = [r for r in self.sales if r[4] != self.ORDER]
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-10-10", [("SKU-A", 1, 11990)])
        self.shopee_sold("2610FAKE000002", 1090, "2026-10-11")
        gone = self.payments["Lazada"][0]["Lazada Order No"].lstrip("#")
        self.payments["Lazada"][0]["Lazada Order No"] = "#900000000002"
        for row in self.sales:
            row[4] = "900000000002" if row[4] == gone else row[4]
        self.every_day()
        for platform, rows in self.payments.items():  # every_day() put the lost order back
            self.payments[platform] = [r for r in rows if f"#{gone}" not in r.values()]
        self.sales = [r for r in self.sales if r[4] != gone]
        self.run_sales("november", previous="october", fill=False)
        self.assertEqual({r["Order number"]: (r["Change"], r["What changed"]) for r in self.table("late_changes.csv", None)}, {
            self.ORDER: ("10.00", "sale or rebate changed"), "2610FAKE000002": ("10.00", "new in the report"),
            "900000000002": ("10.00", "new in the report"), gone: ("-10.00", "no longer in the report")})

    def test_a_smaller_return_is_named(self):
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales("one", previous="october", month="2026-10")
        self.returns.clear()
        self.run_sales("two", previous="one", month="2026-10")
        self.assertEqual([r["What changed"] for r in self.table("late_changes.csv", None)], ["return taken back or smaller"])

    def test_a_month_that_was_reported_must_be_read_again(self):
        for platform in self.payments:
            self.payments[platform] = []
        self.months = ["2026-11"]
        self.stops("no SiteGiant orders for 2026-10", previous="october")

    def test_months_this_run_does_not_read_are_carried_over(self):
        reported = json.loads((self.dir / "october" / "reported.json").read_text(encoding="utf-8"))
        reported["months"]["2026-08"] = {"Shopee": {"net_sales": 100, "autocount": 100, "orders": {"X": [100, 0]}}}
        (self.dir / "october" / "reported.json").write_text(json.dumps(reported), encoding="utf-8")
        self.run_sales("november", previous="october")
        now = json.loads((self.out / "reported.json").read_text(encoding="utf-8"))["months"]
        self.assertEqual((sorted(now), now["2026-08"]), (["2026-08", "2026-10", "2026-11"], reported["months"]["2026-08"]))

    def test_the_last_run_must_be_usable_and_stays_untouched(self):
        self.run_sales("october", expect=2, previous="october")
        self.assertIn("folder of the last run", self.stderr)
        self.stops("last run cannot be read", out="new", previous="nowhere")
        for text in ("{", "[]", '{"format": 2, "months": {}}', '{"format": 1, "months": {"2026-10": {"Shopee": {"net_sales": 1}}}}',
                     '{"format": 1, "months": {"2026-13": {}}}',
                     '{"format": 1, "months": {"2026-10": {"Shopee": {"net_sales": 1.5, "autocount": 1, "orders": {}}}}}'):
            with self.subTest(text=text):
                (self.dir / "october" / "reported.json").write_text(text, encoding="utf-8")
                self.stops("cannot be read", out="new", previous="october")


class CompleteTest(SalesCase):
    def test_a_part_of_the_month_that_is_missing_stops_the_run(self):
        self.every_day()
        whole_month = self.payments["Lazada"]
        self.payments["Lazada"] = [r for r in whole_month if not "2026-11-10" <= r["Order Date"][:10] <= "2026-11-13"]
        self.stops("Lazada: the payment report has no order for 2026-11-08 to 2026-11-15", fill=False)
        self.payments["Lazada"] = [r for r in whole_month if r["Order Date"][:10] <= "2026-11-22"]
        self.stops("no order for 2026-11-23 to 2026-11-30", fill=False)
        self.payments["Lazada"] = []
        self.stops("no order for 2026-11-01 to 2026-11-30", fill=False)

    def test_three_days_without_an_order_are_allowed_and_four_are_not(self):
        self.every_day()  # an order on 7, 10 and 13 November
        for row in self.payments["Lazada"]:
            if row["Order Date"].startswith("2026-11-10"):
                row["Order Date"] = "2026-11-09 10:00:00"
        self.run_sales("one", fill=False)
        for row in self.payments["Lazada"]:
            if row["Order Date"].startswith("2026-11-09"):
                row["Order Date"] = "2026-11-08 10:00:00"
        self.stops("no order for 2026-11-09 to 2026-11-12", out="two", fill=False)

    def test_a_return_list_that_was_left_out_stops_the_run(self):
        self.shopee_sold("2611FAKE000001", 10900, refund=-10900, fees=())
        self.run_sales("one")
        self.returns.clear()
        self.came_back("2610FAKE000009", "SKU-A")
        # The refund is known here, but a later one on another order of the month would be missed.
        self.stops("the return list has no Shopee return for 2026-11", out="two")

    def test_an_old_return_list_is_pointed_out(self):
        self.shopee_sold("2611FAKE000001", 10900)
        self.came_back("2611FAKE000001", "SKU-A", day="2026-11-30")
        self.run_sales()
        self.assertIn("Newest return on SiteGiant's list: 2026-11-30\n  CHECK: that is old", self.stdout)
        self.came_back("2611FAKE000001", "SKU-A", day="2026-12-27", status="CANCELLED", number="R2")
        self.run_sales()
        self.assertNotIn("CHECK", self.stdout)

    def test_a_month_that_cannot_be_reported_stops_the_run(self):
        self.stops("before 2026-12 had ended", month="2026-12")
        self.stops("not written as YYYY-MM", month="Nov 2026")
        self.stops("no SiteGiant orders for 2026-10", month="2026-10")
        self.settings["created_from"] = "2026-11-02"
        self.stops("AutoCount holds full orders from 2026-11-02 only")

    def test_orders_of_other_months_are_counted_and_not_used(self):
        self.shopee_row("2607FAKE000001", 10900, "2026-07-31")
        self.run_sales()
        self.assertIn("Orders of other months in the payment reports, not used: 1", self.stdout)
        self.assertNotIn("2607FAKE000001", self.table("sitegiant_orders.csv"))

    def test_the_screen_shows_no_order_number_and_no_amount(self):
        self.shopee_sold("2611FAKE000001", 10900, refund=-10900, fees=())
        self.run_sales()
        for text in ("2611FAKE000001", "100.00", "110.00"):
            self.assertNotIn(text, self.stdout)
        self.assertIn("2026-09: not checked, no payment reports for it", self.stdout)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),
                         ["late_changes.csv", "monthly_sales.csv", "reported.json", "sitegiant_orders.csv", "why_different.csv"])

    def test_text_that_looks_like_a_formula_is_made_harmless(self):
        self.shopee_row("=1+1", 10900)
        self.run_sales()
        self.assertIn("'=1+1", self.table("sitegiant_orders.csv"))

    def test_options_that_do_not_fit_together_are_refused(self):
        for options, text in (
                (["--month", "2026-11"], "together"),
                (["--month", "2026-11", "--sitegiant-payments", "a", "--sitegiant-returns", "b"], "--first-run when there is none"),
                (["--month", "2026-11", "--sitegiant-payments", "a", "--sitegiant-returns", "b", "--first-run", "--previous", "c"], "--first-run when there is none"),
                (["--first-run", "--shopee", "a"], "two different checks"),
                (["--sitegiant-returns", "b", "--statements-to", "2026-11-30"], "two different checks")):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stop:
                mm.main(["--settings", "s", "--out", "o", "--sales-lines", "x", "--autocount-read-on", "2026-12-29", *options])
            self.assertEqual(stop.exception.code, 2)
            self.assertIn(text, err.getvalue())

    def test_refuses_to_write_inside_a_git_checkout(self):
        (self.dir / "clone" / ".git").mkdir(parents=True)
        self.run_sales("clone/out", expect=2)
        self.assertIn("Git checkout", self.stderr)


class HelperTest(unittest.TestCase):
    def test_whole_rounds_half_away_from_zero(self):
        self.assertEqual([sales.whole(ms.Decimal(x)) for x in ("0.5", "-0.5", "1.49", "-1.49", "0")], [1, -1, 1, -1, 0])

    def test_months(self):
        january = sales.Month.parse("2027-01")
        self.assertEqual((str(january.before), january.last, sales.Month(2028, 2).last), ("2026-12", date(2027, 1, 31), date(2028, 2, 29)))


if __name__ == "__main__":
    unittest.main()
