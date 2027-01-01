"""Offline tests for monthly marketplace sales from SiteGiant (marketplace_sales.py, marketplace_sitegiant.py).

Every order number, item code and price here is made up. The files have the columns of SiteGiant's real
exports, and every test runs the real command over them unless it says otherwise.
"""

import contextlib
import copy
import csv
import io
import json
import shutil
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
    "Reverse - Seller Virtual Credit - Co-fund Voucher", "Seller Virtual Credit - Co-fund Price Cut",
]
RETURN_HEADER = [
    "No.", "Return SN", "Order ID", "COID", "Channel", "Return Tracking No", "Total Refund Amount", "Order Date", "Create Time",
    "Due Time", "Received", "Draft", "Restored", "Date Restored", "Parcel Received Date", "Remark", "Return Reason",
    "Return Reason Description", "Return Order Status", "Product Name", "iSKU", "SKU", "Parent SKU", "Variant SKU",
    "Returned Quantity", "Restored Quantity",
]
SHOPEE_NAMES = {
    "refund": "Seller Return Refund (SGD)", "rebate": "Vouchers & Rebates (SGD)", "commission": "Commission Fee (SGD)",
    "service": "Service Fee (SGD)", "transaction": "Transaction Fee (SGD)", "ams": "AMS Commission Fee (SGD)", "charge": "Shopee Shipping Charge (SGD)",
    "paid_shipping": "Customer Paid Shipping (SGD)", "voucher": "Voucher From Seller (SGD)", "reverse": "Reverse Shipping Fee (SGD)", "adjustment": "Order Adjustment Amount (SGD)",
    "shopee_voucher": "Shopee Voucher (SGD)",
}


class SalesCase(base.Case):
    def setUp(self):
        super().setUp()
        self.payments = {"Shopee": [], "Lazada": []}
        self.returns = []
        self.headers = {"Shopee": list(SHOPEE_HEADER), "Lazada": LAZADA_TEXT + LAZADA_FEES, "returns": list(RETURN_HEADER)}
        self.months = ["2026-11"]
        self.extra = []
        self.export_time = "T10:00:00+08:00"
        self.export_number = 2  # every export of one run. The next number is a new export: another file, also with the same rows

    # --- SiteGiant's files. Amounts in cents with GST, signed as in the export.
    def shopee_row(self, order, sale, day="2026-11-10", status="Completed", **amounts):
        """`sale` is the net sale before any refund. The payout is worked out from the parts, as Shopee does."""
        payout = (sale + amounts.get("refund", 0) + amounts.get("charge", 0) + amounts.get("paid_shipping", 0) + amounts.get("adjustment", 0)
                  - sum(amounts.get(k, 0) for k in ("commission", "service", "transaction", "ams", "reverse")))
        cells = {name: "0" for name in SHOPEE_HEADER[8:]}
        cells.update({
            "Order ID": "1", "Shopee Order No": order, "Order Date": f"{day} 10:00:00", "SiteGiant Order Status": status,
            "Shopee Order Status": status, "Total Order Weight (KG)": "1.00", "Seller Voucher Code": "FAKECODE",
            "Total Order Amount (SGD)": base.money(sale - amounts.get("rebate", 0) + amounts.get("paid_shipping", 0)),
            "Shopee Payout Amount (SGD)": base.money(payout), **{SHOPEE_NAMES[k]: base.money(v) for k, v in amounts.items()}})
        self.payments["Shopee"].append(cells)
        return cells

    def lazada_row(self, order, day="2026-11-10", status="Completed", **amounts):
        names = {
            "price": "Item Price Credit", "voucher": "Promotional Charges Vouchers", "commission": "Commission",
            "rebate": "Seller Virtual Credit-LazCoins Discount Rebate", "cofund": "Seller Virtual Credit - Co-fund Voucher ",
            "back": "Reversal Item Price", "voucher_back": "Reversal Promotional Charges Vouchers", "claim": "Lost Claim",
            "rebate_back": "Reversal of Seller Virtual Credit-LazCoins Discount Rebate", "affiliate": "Sponsored Affiliates",
            "shipping": "Shipping Fee Paid by Seller", "commission_back": "Reversal Commission",
            "cofund_back": "Reverse - Seller Virtual Credit - Co-fund Voucher",
        }
        cells = {name: "0" for name in LAZADA_FEES}
        cells.update({
            "Order ID": "#1", "Lazada Order No": f"#{order}", "Order Date": f"{day} 10:00:00", "Sitegiant Order Status": status,
            "Lazada Order Status": status, "Total Order Weight (KG)": "1.00", "Transaction Date": "12 Nov 2026, 13 Dec 2026",
            **{names[k]: base.money(v) for k, v in amounts.items()}})
        self.payments["Lazada"].append(cells)
        return cells

    def came_back(self, order, item, units=1, status=None, platform="Shopee", number="R1", day="2026-12-28"):
        status = status or {"Shopee": "ACCEPTED", "Lazada": "REFUND_SUCCESS"}[platform]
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

    @staticmethod
    def everyday_order(platform, day):
        return f"FAKE{platform[0]}{day:%m%d}"

    def every_day(self):
        """A shop sells almost every day; one equal order every third day and channel, 10.90 with GST each."""
        for month in self.months:
            day = date.fromisoformat(f"{month}-01")
            while day.isoformat()[:7] == month:
                text = day.isoformat()
                for platform, order in ((name, self.everyday_order(name, day)) for name in ("Shopee", "Lazada")):
                    if any(order in row.values() or f"#{order}" in row.values() for row in self.payments[platform]):
                        continue
                    if platform == "Shopee":
                        self.shopee_row(order, 1090, text)
                    else:
                        self.lazada_row(order, text, price=1090)
                    self.invoice(platform, order, f"IV-{order}", text, [("SKU-F", 1, 1090)])
                day += timedelta(days=3)

    # --- running
    def export(self, name, header, rows, folder="exports", zipped=False, made=None):
        """`made` is the day of the export; without one it is the day AutoCount was read."""
        made = f"{self.read_on}{self.export_time}" if made is None else made and f"{made}{self.export_time}"
        (self.dir / folder).mkdir(exist_ok=True)
        path = self.dir / folder / f"{name}.xlsx"
        base.write_xlsx(path, {"Worksheet": [header, *([row.get(c, "") for c in header] for row in rows)]}, shared=True, export=self.export_number, made=made)
        if zipped:
            with zipfile.ZipFile(path.with_suffix(".zip"), "w") as archive:
                archive.writestr(zipfile.ZipInfo(f"{name}_1.xlsx"), path.read_bytes())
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
            code = mm.main(argv, date.fromisoformat(self.read_on))
        self.stdout, self.stderr = stdout.getvalue(), stderr.getvalue()
        self.assertEqual(code, expect, self.stdout + self.stderr)
        self.out = self.dir / out
        if code != 2:
            self.check_payment_reports()

    # --- the payment reports in the file for the Hub
    def net_sales_file(self):
        return json.loads((self.out / sales.NET_SALES_FILE).read_text(encoding="utf-8"))

    def report(self, channel="Shopee", month="2026-11"):
        """One month: {"steps": [(step, says, cents, orders)], "orders": {number: {column: value}}, ...}. The amounts of an order are by column."""
        key = self.net_sales_file()["payment_reports"]
        found = dict(next(m for m in key["months"] if (m["month"], m["platform"]) == (month, channel)))
        columns = [name for name, *_ in found["columns"]]
        for rows in ("orders", "twice"):
            found[rows] = [dict(zip(key["order_columns"], row, strict=True)) for row in found[rows]]
            for order in found[rows]:
                order["amounts"] = dict(zip(columns, order["amounts"], strict=True))
        found["totals"] = {**dict(zip(columns, found["totals"], strict=True)), **dict.fromkeys(found["without_amounts"], 0)}
        return {**found, "orders": {order["number"]: order for order in found["orders"]}}

    def steps(self, channel="Shopee", month="2026-11"):
        return [(s["step"], s["cents"], s["orders"]) for s in self.report(channel, month)["steps"]]

    def check_payment_reports(self):
        """What the Hub page can check before it uses the key. Every run of these tests must pass it."""
        data = self.net_sales_file()
        now = {(m["month"], m["platform"]): m["figure"][0] + m["figure"][2] for m in data["months"]}
        listed = [(m["month"], m["platform"]) for m in data["payment_reports"]["months"]]
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual({*listed, *((m["month"], m["platform"]) for m in data["payment_reports"]["months_missing"])}, set(now))
        self.assertEqual(len(listed) + len(data["payment_reports"]["months_missing"]), len(now))
        for month, channel in listed:
            report = self.report(channel, month)
            rows = [*report["orders"].values(), *report["twice"]]
            adds = {name: (counts_as, sign) for name, counts_as, sign in report["columns"]}
            for column, total in report["totals"].items():
                self.assertEqual(sum(row["amounts"].get(column, 0) for row in rows), total, column)
            for row in report["orders"].values():
                self.assertEqual(row["day"][:7], month)
                for step in ("fees", "affiliate", "shipping", "other"):
                    self.assertEqual(-sum(cents * adds[c][1] for c, cents in row["amounts"].items() if adds[c][0] == step), row[step], step)
                self.assertEqual(sum(row[step] for step in ("payout", "fees", "affiliate", "shipping", "other", "unpaid_shipping")), row["sale"])
                self.assertEqual(row["sale"] + row["difference"], row["net_sale"])
                self.assertEqual(bool(row["why"]), bool(row["difference"]))
                self.assertTrue(row["note"] or channel != "Shopee" or not row["other"], row)
            so_far = 0
            for step in report["steps"]:
                if step["total"]:
                    self.assertEqual(so_far, step["cents"], step)
                else:
                    so_far += step["cents"]
                if step["step"] in ("payout", "twice", "gst", "net_sales"):
                    continue
                behind = [row[step["step"]] for row in report["orders"].values() if row[step["step"]] and (step["step"] != "difference" or row["why"] == step["says"])]
                self.assertEqual((sum(behind), len(behind)), (step["cents"], step["orders"]), step)
            self.assertEqual(report["steps"][-1]["cents"], now[(month, channel)])
            if channel == "Shopee":
                self.assertEqual(report["totals"]["Shopee Payout Amount (SGD)"], report["steps"][0]["cents"])
            else:
                self.assertEqual(sum(report["totals"].values()), report["steps"][0]["cents"])

    def keep_payment_reports(self):
        """Copies of the payment reports of the last run, for a later run as `extra`. The reports themselves are new exports then."""
        self.export_number += 1
        kept = []
        for name in ("shopee.zip", "lazada.xlsx"):
            kept.append(self.dir / f"old_{name}")
            kept[-1].write_bytes((self.dir / "exports" / name).read_bytes())
        return kept

    def stops(self, text, **options):
        self.run_sales(expect=2, **options)
        self.assertIn(text, self.stderr)
        self.assertFalse((self.dir / options.get("out", "out")).exists())

    def sale(self, order):
        return self.table("sitegiant_orders.csv")[order]

    def not_final(self, channel, month="2026-11"):
        return {r["What"]: (r["Net sales"], int(r["Orders"]), r["Amount ex GST"])
                for r in self.table("not_final.csv", None) if (r["Month"], r["Channel"]) == (month, channel)}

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
        self.assertLessEqual({"Lost Claim", "Product 360 Boost"}, places["other"])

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
        self.assertEqual(self.sale(self.ORDER)["Note"], "refund only on the return list -18.00; the return is an estimate")

    def test_a_return_that_did_not_happen_changes_nothing(self):
        self.shopee_sold(self.ORDER, 10900)
        self.came_back(self.ORDER, "SKU-A", status="CLOSED")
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
        self.assertEqual(self.sale(self.LAZADA)["Note"], "refund -50.00; rebate 1.00; this refund has no return on the return list")

    def test_lazada_refund_in_the_report_is_not_taken_off_again_for_the_return_list(self):
        self.lazada_row(self.LAZADA, price=10900, back=-5450)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 2, 10900)], [("ZF003", -545)])
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")
        self.run_sales()
        self.assertEqual(self.result(self.LAZADA), ("return not booked", "50.00", "-50.00"))

    def test_an_item_cancelled_before_delivery_leaves_only_the_rebate(self):
        self.lazada_sold(price=5450, cents=10900, rebate=109)
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-11-12", [("SKU-A", 1, 5450)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.result(self.LAZADA), ("platform rebate not in AutoCount", "51.00", "1.00"))

    def test_credit_note_ahead_of_the_report(self):
        self.lazada_sold(rebate=109)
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

    def test_an_open_order_without_an_invoice_is_not_called_equal(self):
        self.shopee_row(self.ORDER, 0, status="Shipped")
        self.lazada_row(self.LAZADA, status="Shipped")
        self.shopee_row("2611FAKE000002", 0, status="Cancelled")
        self.run_sales()
        for order in (self.ORDER, self.LAZADA):
            self.assertEqual(self.result(order), ("no amounts in SiteGiant's report and no invoice yet", "0.00", "0.00"))
            self.assertEqual(self.sale(order)["Note"], "SiteGiant status: Shipped")
        self.assertEqual(self.result("2611FAKE000002")[0], "equal")

    def test_the_same_item_returned_twice_counts_twice(self):
        for order, numbers in ((self.ORDER, ("R1", "R1")), ("2611FAKE000002", ("R1", "R2"))):  # two rows of one return, and two returns
            self.shopee_sold(order, 10900, items=[("SKU-A", 4, 10900)])
            for number in numbers:
                self.came_back(order, "SKU-A", number=number)
        self.run_sales()
        for order in (self.ORDER, "2611FAKE000002"):
            self.assertEqual(self.result(order), ("return not booked", "50.00", "-50.00"))

    def test_a_small_invoice_the_report_does_not_have_fails_the_run_too(self):
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 5)])  # 0.05 without GST: more than rounding
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "not in SiteGiant's report")

    def test_a_lost_order_that_was_invoiced(self):
        self.lazada_row(self.LAZADA, status="Lost Or Damaged")
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_sales()
        self.assertEqual(self.result(self.LAZADA), ("cancelled or lost, invoice not credited", "0.00", "-100.00"))

    def test_an_expense_line_is_not_compared_with_the_rebate(self):
        self.shopee_sold(self.ORDER, 10900, refund=-2180, rebate=109, items=[("SKU-A", 5, 10900)], fees=[("ZF008", -2180)])
        self.run_sales()
        self.assertEqual(self.sale(self.ORDER)["Note"], "refund -20.00; rebate 1.00")

    def test_an_order_only_in_autocount_belongs_to_the_month_of_its_invoice(self):
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-28", [("SKU-A", 1, 10900)])
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-02", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.sale(self.LAZADA)["Month"], "2026-11")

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


class ReturnAfterCancelledItemTest(SalesCase):
    """Items A and B, 50.00 each without GST. A was cancelled before delivery and credited, so the report only has B."""

    ORDERS = {"Shopee": "2611FAKE000001", "Lazada": "900000000001"}

    def sold(self, platform, sale=5450):
        order = self.ORDERS[platform]
        (self.shopee_row(order, sale) if platform == "Shopee" else self.lazada_row(order, price=sale))
        self.invoice(platform, order, f"IV-{platform}", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
        self.invoice(platform, order, f"CN-{platform}", "2026-11-12", [("SKU-A", 1, 5450)], doc_type="CN")
        return order

    def test_the_other_item_is_valued_on_what_is_left_of_the_invoice(self):
        for platform in self.ORDERS:
            self.came_back(self.sold(platform), "SKU-B", platform=platform)
        self.run_sales()
        self.assertEqual(self.result(self.ORDERS["Shopee"]), ("return not booked", "0.00", "-50.00"))
        self.assertEqual(self.not_final("Shopee"), {})  # all that was left came back: exact
        self.assertEqual(self.result(self.ORDERS["Lazada"]), (HalfShownReturnTest.MORE, "50.00", "0.00"))  # Lazada's report decides
        self.assertEqual(self.not_final("Lazada"), {HalfShownReturnTest.MORE: ("still in", 1, "50.00")})

    def test_it_stays_right_once_that_return_is_credited_too(self):
        order = self.sold("Shopee")
        self.came_back(order, "SKU-B")
        self.invoice("Shopee", order, "CN-2", "2026-12-15", [("SKU-B", 1, 5450)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.result(order), ("equal", "0.00", "0.00"))

    def test_the_cancelled_item_cannot_come_back(self):
        order = self.sold("Shopee")
        self.came_back(order, "SKU-A")
        self.run_sales(expect=1)
        self.assertEqual(self.result(order)[0], "no reason found")

    def test_a_sale_that_is_neither_gives_no_reason(self):
        order = self.sold("Shopee", sale=7630)  # 70.00: not the invoice (100.00), and not what is left of it (50.00)
        self.came_back(order, "SKU-B")
        self.run_sales(expect=1)
        self.assertEqual(self.result(order), ("no reason found", "70.00", "20.00"))
        self.assertIn("neither the invoice nor what a credit note leaves of it", self.sale(order)["Note"])

    def test_two_credit_notes_that_both_fit_with_another_result_give_no_reason(self):
        order = "2611FAKE000009"  # A 60.00 less 10.00, B 50.00, C 40.00. The report has 90.00: A or B was cancelled
        self.shopee_sold(order, 9810, items=[("SKU-A", 1, 6540), ("SKU-B", 1, 5450), ("SKU-C", 1, 4360)])
        self.sale_row("Shopee", order, "IV-0009", "2026-11-10", "discount", "ZD001", 1, "-10.00")
        self.invoice("Shopee", order, "CN-1", "2026-11-12", [("SKU-A", 1, 6540)], doc_type="CN")
        self.sale_row("Shopee", order, "CN-1", "2026-11-12", "discount", "ZD001", -1, "10.00", "CN")
        self.invoice("Shopee", order, "CN-2", "2026-12-15", [("SKU-B", 1, 5450)], doc_type="CN")
        self.came_back(order, "SKU-C")
        self.run_sales(expect=1)
        self.assertIn("not clear which credit note", self.sale(order)["Note"])

    def test_the_rebate_goes_with_a_return_after_the_payout(self):
        order = "2611FAKE000009"
        self.shopee_sold(order, 10900, rebate=684)
        self.came_back(order, "SKU-A")
        self.run_sales()
        self.assertEqual(self.result(order), ("return not booked", "0.00", "-100.00"))

    def test_a_credit_note_for_the_returned_item_itself_changes_no_price(self):
        order = "2611FAKE000009"  # 60.00 and 40.00; the item of 40.00 came back after the payout and is credited
        self.shopee_sold(order, 10900, items=[("SKU-A", 1, 6540), ("SKU-B", 1, 4360)])
        self.came_back(order, "SKU-B")
        self.invoice("Shopee", order, "CN-9", "2026-12-15", [("SKU-B", 1, 4360)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.result(order), ("equal", "60.00", "0.00"))


class HalfShownReturnTest(SalesCase):
    """Lazada's report takes a return back in steps. An order that was returned is not a sale, whatever is left of it."""

    ORDER = "900000000001"
    LEFT_OUT = "returned, not all taken back in SiteGiant's report yet: taken out of net sales"
    STARTED = "return started in SiteGiant's report, sale not taken back yet: still in net sales"
    MORE = "more came back on the return list than SiteGiant's report shows: still in net sales"
    SHARE = "Lazada has not taken back its share of a refund yet: still in net sales"

    def sold(self, items=(("SKU-A", 1, 10900),), **amounts):
        self.lazada_row(self.ORDER, **{"price": 10900, **amounts})
        self.invoice("Lazada", self.ORDER, "IV-1", "2026-11-10", list(items))

    def credited(self, items=(("SKU-A", 1, 10900),)):
        self.invoice("Lazada", self.ORDER, "CN-1", "2026-12-02", list(items), doc_type="CN")

    def test_returned_with_the_sale_left_counts_the_same_with_and_without_a_credit_note(self):
        self.sold(status="Returned", rebate=218, rebate_back=-218)
        self.run_sales("one")
        self.assertEqual(self.result(self.ORDER), (self.LEFT_OUT, "0.00", "-100.00"))
        self.assertEqual(self.sale(self.ORDER)["Returns ex GST"], "100.00")
        self.assertEqual(self.sale(self.ORDER)["Note"], "taken out of net sales 100.00; no credit note yet")
        self.credited()
        self.run_sales("two")
        self.assertEqual(self.result(self.ORDER), (self.LEFT_OUT, "0.00", "0.00"))
        self.assertEqual(self.sale(self.ORDER)["Note"], "taken out of net sales 100.00; credit note booked")
        for out in ("one", "two"):
            self.out = self.dir / out
            self.assertEqual(self.month_row("Lazada")["SiteGiant net sales ex GST"], "100.00")  # the ten other orders
            self.assertEqual(self.month_row("Lazada")["Orders not final"], "1")
            self.assertEqual(self.not_final("Lazada"), {self.LEFT_OUT: ("taken out", 1, "100.00")})

    def test_the_item_price_is_taken_back_but_not_what_lazada_paid_towards_it(self):
        self.sold([("SKU-A", 1, 11990)], cofund=1090, rebate=218, back=-10900)
        self.came_back(self.ORDER, "SKU-A", platform="Lazada")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), (self.LEFT_OUT, "0.00", "-110.00"))
        self.assertEqual(self.not_final("Lazada"), {self.LEFT_OUT: ("taken out", 1, "12.00")})

    def test_when_the_report_catches_up_nothing_changes(self):
        self.sold(status="Returned")
        self.run_sales("one")
        self.payments["Lazada"][0]["Reversal Item Price"] = "-109.00"
        self.run_sales("two", previous="one")
        self.assertEqual(self.result(self.ORDER), ("return not booked", "0.00", "-100.00"))
        self.assertEqual((self.table("late_changes.csv", None), self.not_final("Lazada")), ([], {}))

    def test_a_returned_order_that_autocount_holds_for_another_amount_fails_the_run(self):
        self.sold([("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], status="Returned")
        self.credited([("SKU-A", 1, 5450)])
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.ORDER), ("no reason found", "0.00", "-50.00"))

    def test_a_returned_order_without_an_invoice(self):
        self.lazada_row(self.ORDER, price=10900, status="Returned")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), (self.LEFT_OUT, "0.00", "0.00"))
        self.assertIn("no invoice", self.sale(self.ORDER)["Note"])

    def test_a_returned_order_with_only_a_credit_note(self):
        self.lazada_row(self.ORDER, price=10900, status="Returned")
        self.credited()
        self.run_sales()
        self.assertEqual(self.result(self.ORDER)[:2], ("credit note without an invoice", "0.00"))
        self.assertEqual(self.not_final("Lazada"), {self.LEFT_OUT: ("taken out", 1, "100.00")})

    def test_only_the_small_amounts_are_taken_back(self):
        """Nothing says yet that the order was returned, so it stays in the figure, with its amount shown."""
        cases = (
            ({"rebate": 218, "rebate_back": -218}, "100.00"), ({"commission": -545, "commission_back": 545}, "100.00"),
            ({"price": 9810, "cofund": 1090, "cofund_back": -1090}, "90.00"), ({"price": 11990, "voucher": -1090, "voucher_back": 1090}, "110.00"))
        for n, (amounts, left) in enumerate(cases):
            with self.subTest(amounts=amounts):
                self.payments["Lazada"], self.sales = [], []
                self.sold(**amounts)
                self.run_sales(f"a{n}")
                self.assertEqual(self.result(self.ORDER)[:2], (self.STARTED, left))
                self.assertEqual(self.sale(self.ORDER)["Note"], f"still in net sales {left}; no credit note yet")
                self.assertEqual(self.not_final("Lazada"), {self.STARTED: ("still in", 1, left)})
                self.credited()
                self.run_sales(f"b{n}")
                self.assertEqual(self.result(self.ORDER), (self.STARTED, left, left))

    def test_a_started_return_does_not_hide_another_difference(self):
        self.sold([("SKU-A", 1, 9810)], rebate=218, rebate_back=-218)
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")

    def test_a_started_return_of_a_part_shows_the_price_of_that_part(self):
        self.sold([("SKU-A", 1, 6540), ("SKU-B", 1, 5450)], cofund=1090, cofund_back=-1090)  # the price of B is not taken back yet
        self.came_back(self.ORDER, "SKU-B", platform="Lazada")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), (self.MORE, "100.00", "-10.00"))
        self.assertEqual(self.not_final("Lazada"), {self.MORE: ("still in", 1, "45.45")})
        self.assertNotIn("not on the return list", self.stdout)

    def test_a_started_return_that_is_on_the_list_stays_in_until_the_report_has_it(self):
        self.sold(voucher=-1090, voucher_back=1090)
        self.sale_row("Lazada", self.ORDER, "IV-1", "2026-11-10", "discount", "ZD003", 1, "-10.00")
        self.came_back(self.ORDER, "SKU-A", platform="Lazada")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), (self.MORE, "100.00", "10.00"))
        self.assertEqual(self.not_final("Lazada"), {self.MORE: ("still in", 1, "100.00")})

    def test_a_second_return_the_report_does_not_show_is_named(self):
        self.sold([("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], back=-5450)
        self.came_back(self.ORDER, "SKU-A", platform="Lazada")
        self.run_sales("one")
        self.assertEqual(self.result(self.ORDER)[0], "return not booked")
        self.came_back(self.ORDER, "SKU-B", platform="Lazada", number="R2")
        self.run_sales("two")
        self.assertEqual(self.result(self.ORDER), (self.MORE, "50.00", "-50.00"))
        self.assertEqual(self.sale(self.ORDER)["Note"], "still in net sales 50.00; return not booked; refund -50.00")
        self.assertEqual(self.not_final("Lazada"), {self.MORE: ("still in", 1, "50.00")})

    def test_a_return_on_the_list_does_not_hide_what_cannot_be_explained(self):
        self.sold(commission=-545, commission_back=545)  # started, and the list names an item that was never invoiced
        self.came_back(self.ORDER, "SKU-OTHER", platform="Lazada")
        self.run_sales("one", expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")
        self.payments["Lazada"], self.sales, self.returns = [], [], []
        self.sold([("SKU-A", 1, 5450), ("SKU-B", 1, 5450), ("SKU-C", 1, 1090)], back=-5450)  # C was never sold on Lazada
        for item in ("SKU-A", "SKU-B"):
            self.came_back(self.ORDER, item, platform="Lazada")
        self.run_sales("two", expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")

    def test_a_cheap_second_return_is_named_too(self):
        self.sold([("SKU-A", 1, 10791), ("SKU-B", 1, 109)], back=-10791)
        for item in ("SKU-A", "SKU-B"):
            self.came_back(self.ORDER, item, platform="Lazada")
        self.run_sales()
        self.assertEqual(self.not_final("Lazada"), {self.MORE: ("still in", 1, "1.00")})

    def test_the_rebate_does_not_look_like_a_second_return(self):
        """Lazada takes the item price back first and its rebate later: that is open, but it is not another return."""
        self.sold([("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], back=-5450, rebate=218)
        self.came_back(self.ORDER, "SKU-A", platform="Lazada")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER)[0], "return not booked")
        self.assertEqual(self.not_final("Lazada"), {self.SHARE: ("still in", 1, "1.00")})


class EstimateTest(SalesCase):
    WHAT = "part of an order returned after the payout, valued by estimate: taken out of net sales"

    def test_part_returns_after_the_payout_are_counted_and_added_up(self):
        items = [("SKU-A", 1, 6540), ("SKU-B", 1, 4360)]
        for n, item in ((1, "SKU-A"), (2, "SKU-B")):
            self.shopee_sold(f"2611FAKE00000{n}", 10900, items=items)
            self.came_back(f"2611FAKE00000{n}", item)
        self.shopee_sold("2611FAKE000003", 10900, items=items)  # the whole order came back: exact
        for number, item in (("R1", "SKU-A"), ("R2", "SKU-B")):
            self.came_back("2611FAKE000003", item, number=number)
        self.shopee_sold("2611FAKE000004", 10900, items=[("SKU-A", 2, 10900)], refund=-5450)  # in the report: exact
        self.run_sales()
        self.assertEqual(self.not_final("Shopee"), {self.WHAT: ("taken out", 2, "100.00")})
        self.assertEqual(self.month_row("Shopee")["Orders not final"], "2")
        self.assertIn("2611FAKE000003", self.table("sitegiant_orders.csv"))
        self.assertEqual({o: "estimate" in r["Note"] for o, r in self.table("sitegiant_orders.csv").items() if o.startswith("2611")},
                         {"2611FAKE000001": True, "2611FAKE000002": True, "2611FAKE000003": False, "2611FAKE000004": False})
        self.assertIn(f"2 orders not final: {self.WHAT}", self.stdout)

    def test_a_credit_note_that_differs_from_the_estimate_fails_the_run(self):
        self.shopee_sold("2611FAKE000001", 10900, items=[("SKU-A", 1, 6540), ("SKU-B", 1, 4360)])
        self.came_back("2611FAKE000001", "SKU-B")
        self.invoice("Shopee", "2611FAKE000001", "CN-1", "2026-12-15", [("SKU-B", 1, 4142)], doc_type="CN")
        self.run_sales(expect=1)
        self.assertEqual(self.result("2611FAKE000001"), ("no reason found", "60.00", "-2.00"))
        self.assertIn("the return is an estimate", self.sale("2611FAKE000001")["Note"])

    def test_a_credited_estimate_is_still_marked(self):
        self.shopee_sold("2611FAKE000001", 10900, items=[("SKU-A", 1, 6540), ("SKU-B", 1, 4360)])
        self.came_back("2611FAKE000001", "SKU-B")
        self.invoice("Shopee", "2611FAKE000001", "CN-1", "2026-12-15", [("SKU-B", 1, 4360)], doc_type="CN")
        self.run_sales()
        self.assertEqual(self.result("2611FAKE000001"), ("equal", "60.00", "0.00"))
        self.assertEqual(self.sale("2611FAKE000001")["Note"], "the return is an estimate")


class ReturnStatusTest(SalesCase):
    """What each word on the return list means for the sale. Two items of 50.00 without GST; one is returned."""

    SHOPEE, LAZADA = "2611FAKE000001", "900000000001"
    UNDECIDED = "return not decided yet: still in net sales"

    def sold(self, platform, status, item="SKU-B", **amounts):
        order = getattr(self, platform.upper())
        items = [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)]
        if platform == "Shopee":
            self.shopee_row(order, 10900, **amounts)
        else:
            self.lazada_row(order, price=10900, **amounts)
        self.invoice(platform, order, "IV-1", "2026-11-10", items)
        self.came_back(order, item, platform=platform, status=status)
        return order

    def check(self, platform, status, result, not_final, **amounts):
        with self.subTest(status=status, **amounts):
            self.payments, self.sales, self.returns = {"Shopee": [], "Lazada": []}, [], []
            order = self.sold(platform, status, **amounts)
            self.run_sales(f"{status}{len(amounts)}")
            self.assertEqual(self.result(order), result)
            self.assertEqual(self.not_final(platform), not_final)
            self.assertEqual(self.month_row(platform)["Orders not final"], str(len(not_final)))

    def test_a_closed_rejected_or_cancelled_return_leaves_the_sale(self):
        for platform, status in (("Shopee", "CANCELLED"), ("Lazada", "REFUND_REJECT"), ("Lazada", "RETURN_REJECT"), ("Lazada", "REQUEST_CANCEL")):
            self.check(platform, status, ("equal", "100.00", "0.00"), {})
        self.check("Shopee", "CLOSED", ("equal", "100.00", "0.00"), {ClosedReturnTest.CLOSED: ("still in", 1, "100.00")})

    def test_an_undecided_return_leaves_the_sale_and_keeps_the_order_open(self):
        still_in = {self.UNDECIDED: ("still in", 1, "50.00")}
        for platform, status in (("Shopee", "REQUESTED"), ("Shopee", "PROCESSING"), ("Shopee", "JUDGING"), ("Shopee", "SELLER_DISPUTE"),
                                 ("Lazada", "REQUEST_INITIATE"), ("Lazada", "SELLER_AGREE_RETURN"), ("Lazada", "SELLER_AGREE_REFUND"),
                                 ("Lazada", "SELLER_REJECT_RETURN"), ("Lazada", "SELLER_REJECT_REFUND"), ("Lazada", "BUYER_RETURN_ITEM")):
            self.check(platform, status, ("equal", "100.00", "0.00"), still_in)
            self.assertIn("a return is not decided yet, still in net sales 50.00", self.sale(getattr(self, platform.upper()))["Note"])
            self.assertIn(f"1 order not final: {self.UNDECIDED}", self.stdout)

    def test_lazadas_report_settles_a_return_whatever_the_list_says(self):
        for status in ("REFUND_PENDING", "REFUND_SUCCESS", "BUYER_RETURN_ITEM", "SELLER_AGREE_RETURN", "SELLER_AGREE_REFUND", "SELLER_REJECT_RETURN",
                       "SELLER_REJECT_REFUND", "REQUEST_INITIATE"):
            self.check("Lazada", status, ("return not booked", "50.00", "-50.00"), {}, back=-5450)

    def test_lazadas_list_alone_takes_nothing_off(self):
        for status in ("REFUND_PENDING", "REFUND_SUCCESS"):
            self.check("Lazada", status, (HalfShownReturnTest.MORE, "100.00", "0.00"), {HalfShownReturnTest.MORE: ("still in", 1, "50.00")})

    def test_an_accepted_shopee_return_counts_although_the_report_shows_no_refund(self):
        self.check("Shopee", "ACCEPTED", ("return not booked", "50.00", "-50.00"), {EstimateTest.WHAT: ("taken out", 1, "50.00")})

    def test_a_shopee_refund_does_not_say_which_return_it_was_for(self):
        self.check("Shopee", "PROCESSING", ("return not booked", "50.00", "-50.00"), {self.UNDECIDED: ("still in", 1, "50.00")}, refund=-5450)

    def test_when_nothing_is_left_of_the_sale_nothing_is_undecided(self):
        self.check("Shopee", "PROCESSING", ("return not booked", "0.00", "-100.00"), {}, refund=-10900)
        self.check("Lazada", "BUYER_RETURN_ITEM", ("return not booked", "0.00", "-100.00"), {}, back=-10900)

    def test_a_rejected_return_does_not_cancel_the_next_one(self):
        """The same item: rejected first, asked again, and the other item is given back."""
        order = self.sold("Lazada", "REFUND_REJECT", back=-5450)
        self.came_back(order, "SKU-B", platform="Lazada", status="BUYER_RETURN_ITEM", number="R2")
        self.came_back(order, "SKU-A", platform="Lazada", number="R3")
        self.run_sales()
        self.assertEqual(self.result(order), ("return not booked", "50.00", "-50.00"))
        self.assertEqual(self.not_final("Lazada"), {self.UNDECIDED: ("still in", 1, "50.00")})

    def test_a_return_is_settled_while_lazadas_share_of_the_voucher_is_still_in(self):
        """The item price is taken back, so the return is decided. What Lazada paid towards it can follow later."""
        order = self.sold("Lazada", "BUYER_RETURN_ITEM", back=-5450, cofund=1090)
        self.sale_row("Lazada", order, "IV-1", "2026-11-10", "discount", "ZD013", 1, "10.00")
        self.run_sales()
        self.assertEqual(self.result(order), ("return not booked", "60.00", "-50.00"))
        self.assertEqual(self.not_final("Lazada"), {HalfShownReturnTest.SHARE: ("still in", 1, "5.00")})

    def test_one_of_several_undecided_returns_is_settled(self):
        order = self.LAZADA
        self.lazada_row(order, price=10900, back=-3270)
        self.invoice("Lazada", order, "IV-1", "2026-11-10", [("SKU-A", 1, 4360), ("SKU-B", 2, 6540)])
        for number, item in (("R1", "SKU-A"), ("R2", "SKU-B"), ("R3", "SKU-B")):
            self.came_back(order, item, platform="Lazada", status="BUYER_RETURN_ITEM", number=number)
        self.run_sales()
        self.assertEqual(self.result(order), ("return not booked", "70.00", "-30.00"))
        self.assertEqual(self.not_final("Lazada"), {self.UNDECIDED: ("still in", 1, "70.00")})  # A and one B

    def test_a_refund_of_another_item_does_not_settle_an_undecided_return(self):
        order = self.LAZADA
        self.lazada_row(order, price=10900, back=-7630)  # 70.00 went back, and the list only has the return of 30.00
        self.invoice("Lazada", order, "IV-1", "2026-11-10", [("SKU-A", 1, 7630), ("SKU-B", 1, 3270)])
        self.came_back(order, "SKU-B", platform="Lazada", status="BUYER_RETURN_ITEM")
        self.run_sales()
        self.assertEqual(self.not_final("Lazada"), {self.UNDECIDED: ("still in", 1, "30.00")})

    def test_an_undecided_return_that_cannot_be_valued_holds_the_whole_sale(self):
        order = self.sold("Lazada", "SELLER_AGREE_RETURN", item="SKU-OTHER")
        self.run_sales()
        self.assertEqual(self.result(order), ("equal", "100.00", "0.00"))
        self.assertEqual(self.not_final("Lazada"), {self.UNDECIDED: ("still in", 1, "100.00")})

    def test_an_undecided_return_beside_an_accepted_one_on_shopee(self):
        order = self.sold("Shopee", "ACCEPTED", item="SKU-A")
        self.came_back(order, "SKU-B", status="PROCESSING", number="R2")
        self.run_sales()
        self.assertEqual(self.result(order), ("return not booked", "50.00", "-50.00"))
        self.assertEqual(self.not_final("Shopee"), {
            EstimateTest.WHAT: ("taken out", 1, "50.00"), self.UNDECIDED: ("still in", 1, "50.00")})
        self.assertEqual(self.month_row("Shopee")["Orders not final"], "1")

    def test_no_more_is_undecided_than_what_is_left_of_the_sale(self):
        for refund, left in ((-7630, "30.00"), (-10898, None)):  # A was refunded for more than its share; 0.02 is only rounding
            with self.subTest(refund=refund):
                self.payments["Shopee"], self.sales, self.returns = [], [], []
                order = self.sold("Shopee", "ACCEPTED", item="SKU-A", refund=refund)
                self.came_back(order, "SKU-B", status="PROCESSING", number="R2")
                self.run_sales(f"o{refund}")
                self.assertEqual(self.not_final("Shopee"), {self.UNDECIDED: ("still in", 1, left)} if left else {})

    def test_what_is_listed_as_returned_is_not_listed_as_undecided_too(self):
        """The same item is on the list twice, but it was sold once: together they cannot be more than the sale."""
        order = self.sold("Lazada", "REFUND_SUCCESS")
        self.came_back(order, "SKU-B", platform="Lazada", status="SELLER_AGREE_RETURN", number="R2")
        self.run_sales()
        self.assertEqual(self.not_final("Lazada"), {
            HalfShownReturnTest.MORE: ("still in", 1, "50.00"), self.UNDECIDED: ("still in", 1, "50.00")})

    def test_an_undecided_return_of_an_order_without_amounts(self):
        self.shopee_row(self.SHOPEE, 0, status="To Return")
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
        self.came_back(self.SHOPEE, "SKU-A", status="PROCESSING")
        self.run_sales()
        self.assertEqual(self.sale(self.SHOPEE)["Note"], "SiteGiant status: To Return; a return is not decided yet")

    def test_a_refund_whose_return_is_undecided_is_on_the_list(self):
        """The list has it, so it is complete: the run neither stops nor names the refund as missing there."""
        self.sold("Shopee", "PROCESSING", refund=-5450)
        self.sold("Lazada", "BUYER_RETURN_ITEM", back=-5450)
        self.run_sales()
        self.assertNotIn("on the return list", self.stdout)

    def test_a_lazada_refund_without_a_return_is_named(self):
        self.lazada_row(self.LAZADA, price=10900, back=-5450)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 2, 10900)])
        self.sold("Shopee", "ACCEPTED", refund=-5450)
        for out, rejected in (("one", False), ("two", True)):  # a rejected return is not the reason for a refund
            if rejected:
                self.came_back(self.LAZADA, "SKU-A", platform="Lazada", status="REFUND_REJECT")
            self.run_sales(out)
            self.assertEqual(self.result(self.LAZADA), ("return not booked", "50.00", "-50.00"))
            self.assertIn("this refund has no return on the return list", self.sale(self.LAZADA)["Note"])
            self.assertIn("  CHECK: 1 Lazada refund in the payment report is not on the return list: ..0001", self.stdout)
            self.assertNotIn("return list", self.sale(self.SHOPEE)["Note"])


class LazadaRefundTest(SalesCase):
    """What a refund in Lazada's report was for, and what of it Lazada still has to take back."""

    ORDER = "900000000001"
    MORE, SHARE = HalfShownReturnTest.MORE, HalfShownReturnTest.SHARE

    def sold(self, items=(("SKU-A", 1, 5450), ("SKU-B", 1, 5450)), **amounts):
        self.lazada_row(self.ORDER, price=sum(cents for _, _, cents in items), **amounts)
        self.invoice("Lazada", self.ORDER, "IV-1", "2026-11-10", list(items))
        for name, code in (("voucher", "ZD003"), ("cofund", "ZD013")):
            if amounts.get(name):
                self.sale_row("Lazada", self.ORDER, "IV-1", "2026-11-10", "discount", code, 1, base.money(round(amounts[name] / 1.09)))

    def listed(self, *returns):
        for n, (item, status) in enumerate(returns):
            self.came_back(self.ORDER, item, platform="Lazada", status=status, number=f"R{n}")

    def open(self, out="out", **options):
        self.run_sales(out, **options)
        return {what: amount for what, (_, _, amount) in self.not_final("Lazada").items()}

    def test_lazadas_share_is_open_until_it_is_taken_back(self):
        """Half of the order came back. Lazada paid 10.00 towards the voucher and a rebate of 10.00, so half of each follows."""
        self.sold(voucher=-2180, voucher_back=1090, cofund=1090, rebate=1090, back=-5450)
        self.listed(("SKU-B", "REFUND_PENDING"))
        self.assertEqual(self.open("one"), {self.SHARE: "10.00"})
        self.assertEqual(self.result(self.ORDER), ("return not booked", "60.00", "-30.00"))
        self.assertIn("Lazada still has to take back 10.00 of what it paid", self.sale(self.ORDER)["Note"])
        self.payments["Lazada"][0]["Reverse - Seller Virtual Credit - Co-fund Voucher"] = "-5.45"
        self.assertEqual(self.open("two", previous="one"), {self.SHARE: "5.00"})
        self.payments["Lazada"][0]["Reversal of Seller Virtual Credit-LazCoins Discount Rebate"] = "-5.45"
        self.assertEqual(self.open("three", previous="two"), {})
        self.assertEqual((self.sale(self.ORDER)["SiteGiant net sale ex GST"], self.month_row("Lazada")["Orders not final"]), ("50.00", "0"))

    def test_the_share_of_a_refund_that_is_not_on_the_list_is_open_too(self):
        self.sold(cofund=1090, back=-5450)
        self.assertEqual(self.open(), {self.SHARE: "5.00"})
        self.assertIn("this refund has no return on the return list", self.sale(self.ORDER)["Note"])

    def test_a_discount_that_belongs_to_the_returned_item_leaves_nothing_open(self):
        """The seller's discount can go back whole with one item. Lazada has nothing left to take back then."""
        self.sold(voucher=-1090, voucher_back=1090, back=-5450)
        self.listed(("SKU-B", "REFUND_SUCCESS"))
        self.assertEqual(self.open(), {})

    def test_a_refund_without_a_return_does_not_hide_a_listed_return(self):
        """A of 70.00 was refunded without a return. B of 30.00 is on the list, and its refund is not in the report yet."""
        for status, what in (("REFUND_SUCCESS", self.MORE), ("BUYER_RETURN_ITEM", ReturnStatusTest.UNDECIDED)):
            with self.subTest(status=status):
                self.payments["Lazada"], self.sales, self.returns = [], [], []
                self.sold((("SKU-A", 1, 7630), ("SKU-B", 1, 3270)), back=-7630)
                self.listed(("SKU-B", status))
                self.assertEqual(self.open(status), {what: "30.00"})
                self.assertIn("this refund has no return on the return list", self.sale(self.ORDER)["Note"])
                self.assertIn("CHECK: 1 Lazada refund in the payment report is not on the return list: ..0001", self.stdout)

    def test_a_refund_for_a_listed_and_an_unlisted_item_is_named_and_nothing_is_open(self):
        self.sold((("SKU-A", 1, 7630), ("SKU-B", 1, 3270), ("SKU-C", 1, 5450)), back=-10900)
        self.listed(("SKU-B", "REFUND_SUCCESS"))
        self.assertEqual(self.open(), {})
        self.assertIn("is not on the return list: ..0001", self.stdout)

    def test_a_refund_of_another_item_with_nearly_the_same_price_settles_nothing(self):
        self.sold((("SKU-A", 1, 5341), ("SKU-B", 1, 5559)), back=-5559)
        self.listed(("SKU-A", "BUYER_RETURN_ITEM"))
        self.assertEqual(self.open(), {ReturnStatusTest.UNDECIDED: "49.00"})

    def test_a_refund_that_fits_no_goods_settles_nothing(self):
        self.sold(back=-3000)
        self.listed(("SKU-B", "REFUND_SUCCESS"))
        self.assertEqual(self.open(), {self.MORE: "36.24"})  # half of what is left
        self.assertIn("this refund has no return on the return list", self.sale(self.ORDER)["Note"])

    def test_a_return_under_another_item_code(self):
        self.sold(back=-5450)
        self.listed(("SKU-OTHER", "REFUND_SUCCESS"))  # one refund, one return: the same goods
        self.assertEqual(self.open("one"), {})
        self.assertNotIn("return list", self.sale(self.ORDER)["Note"])
        self.returns.clear()
        self.listed(("SKU-B", "REFUND_SUCCESS"), ("SKU-OTHER", "REFUND_PENDING"))  # the refund is for B, so what is the other one?
        self.open("two", expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")
        self.assertIn("returned item SKU-OTHER is not on the invoice in that number", self.sale(self.ORDER)["Note"])

    def test_an_undecided_return_under_another_item_code(self):
        self.sold(back=-5450)
        self.listed(("SKU-OTHER", "BUYER_RETURN_ITEM"))
        self.assertEqual(self.open("one"), {})
        self.returns.clear()
        self.listed(("SKU-B", "REFUND_SUCCESS"), ("SKU-OTHER", "BUYER_RETURN_ITEM"))
        self.assertEqual(self.open("two"), {ReturnStatusTest.UNDECIDED: "50.00"})

    def test_an_undecided_return_of_an_unknown_item_beside_another_refund(self):
        """A was refunded. Is that the other return? Nobody can tell, so all that is left of the sale is open, once."""
        self.sold((("SKU-A", 1, 7630), ("SKU-B", 1, 3270)), back=-7630)
        self.listed(("SKU-B", "REFUND_SUCCESS"), ("SKU-OTHER", "BUYER_RETURN_ITEM"))
        self.assertEqual(self.open(), {self.MORE: "30.00"})
        self.assertNotIn("not on the return list", self.stdout)

    def test_all_came_back_in_two_returns_with_an_unknown_item(self):
        self.sold(back=-10900)
        self.listed(("SKU-B", "REFUND_SUCCESS"), ("SKU-OTHER", "REFUND_SUCCESS"))
        self.assertEqual(self.open(), {})
        self.assertEqual(self.result(self.ORDER), ("return not booked", "0.00", "-100.00"))

    def test_an_open_return_beside_an_open_share_adds_up_to_what_is_left(self):
        """A was refunded and Lazada still has to take back 5.00 for it. The rest of the 60.00 is B with its own 5.00."""
        self.sold(cofund=1090, back=-5450)
        self.listed(("SKU-A", "REFUND_SUCCESS"), ("SKU-B", "BUYER_RETURN_ITEM"))
        self.assertEqual(self.open(), {self.SHARE: "5.00", ReturnStatusTest.UNDECIDED: "55.00"})

    def test_each_part_of_lazadas_share_counts_by_itself(self):
        """Too much of one part taken back does not hide that another part is still open."""
        self.sold(rebate=1090, cofund=1090, cofund_back=-1090, back=-5450)
        self.listed(("SKU-B", "REFUND_SUCCESS"))
        self.assertEqual(self.open("one"), {self.SHARE: "5.00"})
        self.payments["Lazada"][0]["Reversal of Seller Virtual Credit-LazCoins Discount Rebate"] = "-5.45"
        self.payments["Lazada"][0]["Seller Virtual Credit - Co-fund Price Cut"] = "10.90"
        self.sale_row("Lazada", self.ORDER, "IV-1", "2026-11-10", "discount", "ZD013", 1, "10.00")
        self.assertEqual(self.open("two", previous="one"), {self.SHARE: "5.00"})

    def test_autocounts_rounding_does_not_hide_the_refunded_item(self):
        self.sold((("SKU-A", 1, 3333), ("SKU-B", 1, 5450)), back=-3333)  # 30.578 on Lazada, 30.58 on the invoice
        self.listed(("SKU-A", "REFUND_SUCCESS"))
        self.assertEqual(self.open(), {})
        self.assertNotIn("not on the return list", self.stdout)

    def test_a_listed_item_counts_before_one_that_is_not_listed(self):
        """The refund is A and X, or Y alone. A is on the list, so it is A and X."""
        self.sold((("SKU-A", 1, 5450), ("SKU-X", 1, 5450), ("SKU-Y", 1, 10900)), back=-10900)
        self.listed(("SKU-A", "REFUND_SUCCESS"))
        self.assertEqual(self.open(), {})
        self.assertIn("is not on the return list: ..0001", self.stdout)

    def test_goods_on_the_list_alone_count_before_goods_that_are_not_on_it(self):
        """The refund is Y, which the buyer sent back, or A and X. Only Y needs nothing the list does not have."""
        self.sold((("SKU-A", 1, 5450), ("SKU-X", 1, 5450), ("SKU-Y", 1, 10900)), back=-10900)
        self.listed(("SKU-A", "REFUND_SUCCESS"), ("SKU-Y", "BUYER_RETURN_ITEM"))
        self.assertEqual(self.open(), {self.MORE: "50.00"})
        self.assertNotIn("not on the return list", self.stdout)

    def test_a_refund_after_an_item_was_cancelled_before_delivery(self):
        self.lazada_row(self.ORDER, price=10900, back=-5450)
        self.invoice("Lazada", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450), ("SKU-C", 1, 2180)])
        self.invoice("Lazada", self.ORDER, "CN-1", "2026-11-11", [("SKU-C", 1, 2180)], doc_type="CN")
        self.listed(("SKU-A", "REFUND_SUCCESS"), ("SKU-B", "BUYER_RETURN_ITEM"))
        self.assertEqual(self.open(), {ReturnStatusTest.UNDECIDED: "50.00"})

    def test_two_credit_notes_of_one_amount(self):
        """One is for B, cancelled before delivery, and one for C, credited before its return is decided."""
        self.lazada_row(self.ORDER, price=10900, back=-5450)
        self.invoice("Lazada", self.ORDER, "IV-1", "2026-11-10", [(f"SKU-{x}", 1, 5450) for x in "ABC"])
        self.invoice("Lazada", self.ORDER, "CN-1", "2026-11-20", [("SKU-C", 1, 5450)], doc_type="CN")
        self.invoice("Lazada", self.ORDER, "CN-2", "2026-11-11", [("SKU-B", 1, 5450)], doc_type="CN")
        self.listed(("SKU-A", "REFUND_SUCCESS"), ("SKU-C", "BUYER_RETURN_ITEM"))
        self.assertEqual(self.open(), {ReturnStatusTest.UNDECIDED: "50.00"})

    def test_a_refunded_order_without_an_invoice(self):
        self.lazada_row(self.ORDER, price=10900, back=-5450)
        self.listed(("SKU-B", "REFUND_SUCCESS"))
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("no invoice in AutoCount", "50.00", "50.00"))


class ShopeeOddAmountsTest(SalesCase):
    ORDER = "2611FAKE000001"
    ADJUSTED = "unknown adjustment in SiteGiant's report, counted as a charge: still in net sales"

    def test_an_adjustment_that_is_not_the_handling_fee_is_named(self):
        cases = ((-5897, "50.00 may be a refund", "-58.97", "54.10"), (-668, "an unusual size", "-6.68", "6.13"), (-894, "twice the fee", "-8.94", "8.20"),
                 (1090, "money paid to us", "10.90", "-10.00"))
        for n, (cents, why, shown, amount) in enumerate(cases):
            with self.subTest(why):
                self.payments["Shopee"], self.sales = [], []
                self.shopee_sold(self.ORDER, 10900, adjustment=cents)
                self.run_sales(f"o{n}")
                self.assertEqual(self.result(self.ORDER), (self.ADJUSTED, "100.00", "0.00"))
                self.assertIn(f"adjustment {shown} with GST is not the return handling fee; find out if it is a refund", self.sale(self.ORDER)["Note"])
                self.assertEqual(self.not_final("Shopee"), {self.ADJUSTED: ("still in", 1, amount)})

    def test_a_second_return_of_an_unknown_item_beside_a_refund_fails_the_run(self):
        items = [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)]
        self.shopee_sold(self.ORDER, 10900, refund=-5450, items=items)  # its return of SKU-A is on the list
        self.came_back(self.ORDER, "SKU-OTHER", number="R2")
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")
        self.assertIn("returned item SKU-OTHER is not on the invoice in that number", self.sale(self.ORDER)["Note"])

    def test_one_refunded_return_under_another_item_code_is_fine(self):
        items = [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)]
        self.shopee_row(self.ORDER, 10900, refund=-5450)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", items)
        for item in ("SKU-OTHER", "SKU-MORE"):  # two items of one return
            self.came_back(self.ORDER, item)
        self.shopee_sold("2611FAKE000002", 10900, refund=-10900, items=items)  # all of it came back, in two returns
        self.came_back("2611FAKE000002", "SKU-OTHER", number="R2")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("return not booked", "50.00", "-50.00"))
        self.assertEqual(self.result("2611FAKE000002"), ("return not booked", "0.00", "-100.00"))

    def test_an_adjustment_that_is_the_refund_of_a_listed_return_is_not_listed_twice(self):
        """B of 50.00 came back after the payout. It is taken out already, so only what the adjustment has on top can still move."""
        for n, (cents, extra) in enumerate(((-5897, None), (-5000, None), (-6987, "10.00"), (1090, "-10.00"))):  # 58.97 is 54.50 and the handling fee
            with self.subTest(adjustment=cents):
                self.payments["Shopee"], self.sales, self.returns = [], [], []
                self.shopee_sold(self.ORDER, 10900, items=[("SKU-A", 1, 5450), ("SKU-B", 1, 5450)], adjustment=cents, commission=1962)
                self.came_back(self.ORDER, "SKU-B")
                self.run_sales(f"o{n}")
                self.assertEqual(self.result(self.ORDER), ("return not booked", "50.00", "-50.00"))
                self.assertEqual(self.not_final("Shopee"), {
                    EstimateTest.WHAT: ("taken out", 1, "50.00"), **({self.ADJUSTED: ("still in", 1, extra)} if extra else {})})
                self.assertIn(f"adjustment {base.money(cents)} with GST is not the return handling fee", self.sale(self.ORDER)["Note"])
                self.assertEqual("it may be the refund of this return" in self.sale(self.ORDER)["Note"], cents < 0)

    def test_an_adjustment_cannot_take_more_than_what_is_left_of_the_sale(self):
        self.shopee_sold(self.ORDER, 10900, adjustment=-12000)
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales()
        self.assertEqual((self.result(self.ORDER)[1], self.not_final("Shopee")), ("0.00", {}))

    def test_a_minus_sale_that_is_not_the_buyers_shipping_stays_a_minus(self):
        self.shopee_row(self.ORDER, 0, paid_shipping=199)["Shopee Payout Amount (SGD)"] = "-5.00"
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("no invoice in AutoCount", "-6.41", "-6.41"))

    def test_the_handling_fee_is_not_named(self):
        self.shopee_sold(self.ORDER, 10900, refund=-10900, adjustment=-447)
        self.run_sales()
        self.assertEqual(self.sale(self.ORDER)["Note"], "refund -100.00")
        self.assertEqual(self.not_final("Shopee"), {})

    def test_an_unknown_adjustment_does_not_replace_another_reason(self):
        self.shopee_sold(self.ORDER, 10900, refund=-10900, adjustment=-668)
        self.run_sales()
        self.assertEqual(self.result(self.ORDER)[0], "return not booked")
        self.assertIn("adjustment -6.68", self.sale(self.ORDER)["Note"])
        self.assertEqual(self.month_row("Shopee")["Orders not final"], "1")

    def test_an_order_twice_in_one_file_counts_once_and_is_named(self):
        self.shopee_sold(self.ORDER, 10900)
        self.payments["Shopee"].append(dict(self.payments["Shopee"][0]))
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("equal", "100.00", "0.00"))
        self.assertEqual(self.sale(self.ORDER)["Note"], "twice in one payment file, counted once")
        self.assertIn("CHECK: 1 order is twice in one payment file and counts once: Shopee ..0001", self.stdout)

    def test_an_order_in_two_files_is_not_called_repeated(self):
        self.shopee_sold(self.ORDER, 10900)
        self.extra = [self.export("again", SHOPEE_HEADER, [dict(self.payments["Shopee"][0])])]
        self.run_sales()
        self.assertEqual(self.sale(self.ORDER)["Note"], "")
        self.assertNotIn("twice in one payment file", self.stdout)

    def test_an_order_twice_in_the_parts_of_one_zip_is_named(self):
        self.shopee_sold(self.ORDER, 10900)
        self.every_day()
        part = self.export("part", SHOPEE_HEADER, self.payments["Shopee"])
        both = self.dir / "both.zip"
        with zipfile.ZipFile(both, "w") as archive:
            archive.write(part, "a_1.xlsx")
            archive.write(self.export("rest", SHOPEE_HEADER, self.payments["Shopee"][:1]), "a_2.xlsx")
        read = sg.SiteGiantFiles([both], [self.export("none", RETURN_HEADER, [])]).read()
        self.assertEqual(set(read.repeated), {("Shopee", self.ORDER)})

    def test_an_order_twice_in_one_file_with_different_amounts_stops_the_run(self):
        self.shopee_sold(self.ORDER, 10900)
        self.payments["Shopee"].append({**self.payments["Shopee"][0], "Shopee Payout Amount (SGD)": "1.00"})
        self.stops("order ..0001 is there twice with different amounts")

    def test_buyer_shipping_of_an_order_without_a_sale_is_not_a_minus(self):
        """The report shows the shipping that the buyer was asked for, but nothing was ever paid out."""
        nothing_yet = "no amounts in SiteGiant's report and no invoice yet"
        for n, (status, booked, result) in enumerate((
                ("Cancelled", (), ("equal", "0.00", "0.00")), ("Cancelled", ("IV", "CN"), ("equal", "0.00", "0.00")),
                ("Shipped", (), (nothing_yet, "0.00", "0.00")), ("Shipped", ("IV",), ("no amounts in SiteGiant's report yet", "0.00", "-100.00")))):
            with self.subTest(status=status, booked=booked):
                self.payments["Shopee"], self.sales = [], []
                self.shopee_row(self.ORDER, 0, status=status, paid_shipping=199)["Shopee Payout Amount (SGD)"] = "0"
                for doc_type in booked:
                    self.invoice("Shopee", self.ORDER, f"{doc_type}-1", "2026-11-10", [("SKU-A", 1, 10900)], doc_type=doc_type)
                self.run_sales(f"o{n}")
                self.assertEqual(self.result(self.ORDER), result)
                self.assertEqual((self.sale(self.ORDER)["Payout incl GST"], self.sale(self.ORDER)["Shipping incl GST"]), ("0.00", "0.00"))

    def test_buyer_shipping_of_an_order_refunded_in_full(self):
        """Shopee's refund can include that shipping or leave it out. The courier's charge is all that is left to pay."""
        for n, refund in enumerate((-10900, -11099)):
            with self.subTest(refund=refund):
                self.payments["Shopee"], self.sales, self.returns = [], [], []
                self.shopee_row(self.ORDER, 10900, paid_shipping=199, charge=-520, refund=refund)["Shopee Payout Amount (SGD)"] = "-5.20"
                self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
                self.came_back(self.ORDER, "SKU-A")
                self.run_sales(f"o{n}")
                self.assertEqual(self.result(self.ORDER), ("return not booked", "0.00", "-100.00"))
                self.assertEqual((self.sale(self.ORDER)["Returns ex GST"], self.sale(self.ORDER)["Payout incl GST"]), ("100.00", "-5.20"))

    def refund_before_the_voucher(self, left=1090, refund=-6540, sale=9810 + 1090):
        """A 60.00 and B 60.00, a bundle discount of 10.00 and a seller voucher of 20.00: the sale is 90.00.

        A came back. The refund column has its 60.00 before the voucher, so 10.00 of the voucher is still in the report.
        """
        self.shopee_row(self.ORDER, sale, refund=refund, voucher=left)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 6540), ("SKU-B", 1, 6540)])
        self.sale_row("Shopee", self.ORDER, "IV-1", "2026-11-10", "discount", "ZB002", 1, "-10.00")
        self.sale_row("Shopee", self.ORDER, "IV-1", "2026-11-10", "discount", "ZD001", 1, "-20.00")
        self.came_back(self.ORDER, "SKU-A")

    def test_a_refund_shown_before_the_seller_voucher_matches_its_credit_note(self):
        self.refund_before_the_voucher()
        self.run_sales("one")
        self.assertEqual(self.result(self.ORDER), ("return not booked", "40.00", "-50.00"))
        self.assertEqual(self.sale(self.ORDER)["Returns ex GST"], "50.00")
        self.assertEqual(self.sale(self.ORDER)["Note"], "refund -50.00; SiteGiant shows the refund before the seller voucher of 10.00")
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-12-15", [("SKU-A", 1, 5450)], doc_type="CN")
        self.run_sales("two")
        self.assertEqual(self.result(self.ORDER), ("equal", "40.00", "0.00"))

    def test_a_whole_refund_before_the_voucher_and_buyer_shipping_together(self):
        self.shopee_row(self.ORDER, 13080, refund=-13080, paid_shipping=199)["Shopee Payout Amount (SGD)"] = "0"
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 13080)])
        self.sale_row("Shopee", self.ORDER, "IV-1", "2026-11-10", "discount", "ZD001", 1, "-20.00")
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), ("return not booked", "0.00", "-100.00"))

    def test_a_surplus_that_is_not_the_voucher_still_has_no_reason(self):
        self.refund_before_the_voucher(left=545)  # 15.00 of the voucher is gone, but the refund is only 10.00 too high
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")


class StillToComeTest(SalesCase):
    """No line in not_final.csv means that nothing is open."""

    SHOPEE, LAZADA = "2611FAKE000001", "900000000001"
    NO_AMOUNTS = "no amounts in SiteGiant's report yet"

    def test_a_sale_that_is_still_to_come_is_listed(self):
        for n, status in enumerate(("Shipped", "Completed")):
            self.shopee_row(f"2611FAKE00000{n}", 0, status=status)
            self.invoice("Shopee", f"2611FAKE00000{n}", f"IV-{n}", "2026-11-10", [("SKU-A", 1, 10900)])
        self.lazada_row(self.LAZADA, status="Shipped")  # not invoiced, so nobody knows how much
        self.run_sales()
        self.assertEqual(self.not_final("Shopee"), {self.NO_AMOUNTS: ("not in it yet", 2, "200.00")})
        self.assertEqual(self.not_final("Lazada"), {"no amounts in SiteGiant's report and no invoice yet": ("not in it yet", 1, "")})
        self.assertEqual([self.month_row(p)["Orders not final"] for p in ("Shopee", "Lazada")], ["2", "1"])

    def test_a_cancelled_order_is_not_open(self):
        self.shopee_row(self.SHOPEE, 0, status="Cancelled")
        self.lazada_row(self.LAZADA, status="Lost Or Damaged")
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_sales()
        self.assertEqual((self.not_final("Shopee"), self.not_final("Lazada")), ({}, {}))

    def test_a_credit_note_ahead_of_the_report_is_listed(self):
        self.lazada_row(self.LAZADA, price=10900, rebate=109)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-02", [("SKU-B", 1, 5450)], doc_type="CN")
        early = "credit note, return not in SiteGiant's report yet"
        self.run_sales("one")
        self.assertEqual(self.not_final("Lazada"), {early: ("still in", 1, "50.00")})
        self.came_back(self.LAZADA, "SKU-B", platform="Lazada", status="SELLER_AGREE_RETURN")
        self.run_sales("two")
        self.assertEqual(self.result(self.LAZADA)[0], early)
        self.assertEqual(self.not_final("Lazada"), {ReturnStatusTest.UNDECIDED: ("still in", 1, "50.50")})  # the same item, listed once


class SmallCasesTest(SalesCase):
    """Rare cases found in review: each says what is open or what to check, and changes no net sale."""

    SHOPEE, LAZADA = "2611FAKE000001", "900000000001"
    THREE = (("SKU-A", 1, 3270), ("SKU-B", 1, 9810), ("SKU-C", 1, 2180))  # 30.00, 90.00 and 20.00 without GST
    TWO = (("SKU-A", 1, 5450), ("SKU-B", 1, 5450))
    SHARE = "Lazada has not taken back its share of a refund yet: still in net sales"
    SECOND = "several returns beside one refund, which may not be for all of them: still in net sales"
    EARLY = "credit note, return not in SiteGiant's report yet"

    def on_lazada(self, items=THREE, **amounts):
        self.lazada_row(self.LAZADA, price=sum(cents for *_, cents in items), **amounts)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", list(items))

    def listed(self, item, status="REFUND_SUCCESS", number="R1", units=1):
        self.came_back(self.LAZADA, item, units, platform="Lazada", status=status, number=number)

    # A closed or cancelled Shopee return with a refund in the report
    def test_a_refund_of_a_closed_return_says_what_to_check(self):
        self.shopee_row(self.SHOPEE, 10900, refund=-5450)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-11-10", list(self.TWO))
        for status in ("CLOSED", "CANCELLED"):
            with self.subTest(status=status):
                self.returns.clear()
                self.came_back(self.SHOPEE, "SKU-A", status=status)
                self.stops("a Shopee order whose return is closed or cancelled on the return list (..0001); look at the order in Shopee")
                self.assertNotIn("press Sync", self.stderr)

    def test_a_list_that_lacks_another_refund_must_be_exported_again_first(self):
        for order, status in ((self.SHOPEE, "CLOSED"), ("2611FAKE000002", None)):
            self.shopee_row(order, 10900, refund=-5450)
            self.invoice("Shopee", order, f"IV-{order[-1]}", "2026-11-10", list(self.TWO))
            if status:
                self.came_back(order, "SKU-A", status=status)
        self.stops("the return list lacks 1 Shopee refund of 2026-11 that the payment report has (..0002)")

    # A credit note for more than the undecided return
    def test_all_of_a_credit_note_for_more_than_the_return_is_open(self):
        self.on_lazada(self.TWO)
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-02", list(self.TWO), doc_type="CN")
        self.listed("SKU-B", "SELLER_AGREE_RETURN")
        self.run_sales()
        self.assertEqual(self.not_final("Lazada"), {ReturnStatusTest.UNDECIDED: ("still in", 1, "50.00"), self.EARLY: ("still in", 1, "50.00")})

    # One return number with several items
    def test_a_return_with_an_item_that_is_still_open_stays_open(self):
        """30.00 was refunded. B of 90.00 is under the same return number, and one item has a code the invoice does not have."""
        for items in ((("SKU-A", "REFUND_SUCCESS"), ("SKU-OTHER", "BUYER_RETURN_ITEM")), (("SKU-OTHER", "REFUND_SUCCESS"), ("SKU-B", "REFUND_SUCCESS"))):
            with self.subTest(items=items):
                self.payments["Lazada"].clear(), self.returns.clear(), self.sales.clear(), self.payments["Shopee"].clear()
                self.on_lazada(back=-3270)
                for item, status in items:
                    self.listed(item, status)
                self.run_sales()
                self.assertEqual(self.sale(self.LAZADA)["SiteGiant net sale ex GST"], "110.00")
                self.assertEqual([amount for _, _, amount in self.not_final("Lazada").values()], ["110.00"])

    def test_it_asks_for_the_item_code_when_that_is_not_known(self):
        self.on_lazada(back=-3270)
        self.listed("SKU-OTHER")
        self.listed("SKU-B")
        self.run_sales()
        self.assertIn("returned item SKU-OTHER is not on the invoice in that number", self.sale(self.LAZADA)["Note"])

    def test_a_refund_for_all_items_of_the_return_settles_it(self):
        self.on_lazada(back=-3270 - 9810)
        self.listed("SKU-OTHER")
        self.listed("SKU-B")
        self.run_sales()
        self.assertEqual(self.not_final("Lazada"), {})

    def test_the_price_of_more_or_fewer_units_does_not_settle_it(self):
        self.on_lazada((("SKU-A", 1, 5450), ("SKU-B", 2, 5450), ("SKU-C", 1, 5450)), back=-5450)
        self.listed("SKU-OTHER", units=3)  # 50.00 is A, C or both units of B, never three units
        self.run_sales()
        self.assertEqual(self.not_final("Lazada"), {HalfShownReturnTest.MORE: ("still in", 1, "100.00")})

    # No invoice
    def test_a_lazada_order_without_an_invoice_says_so(self):
        for name, back, returns, open_amount in (
                ("a refund and two returns", -5450, ("SKU-A", "SKU-B"), "50.00"), ("a refund and one return", -5450, ("SKU-A",), None),
                ("a return and no refund yet", 0, ("SKU-A",), "100.00")):
            with self.subTest(name):
                self.payments["Lazada"].clear(), self.returns.clear(), self.payments["Shopee"].clear(), self.sales.clear()
                self.invoice("Shopee", "2612FAKENEWEST", "IV-LAST", "2026-12-20", [("SKU-Z", 1, 1090)])
                self.lazada_row(self.LAZADA, price=10900, back=back)
                for n, item in enumerate(returns):
                    self.listed(item, number=f"R{n}")
                self.run_sales()
                self.assertEqual(self.result(self.LAZADA)[0], "no invoice in AutoCount")
                self.assertEqual([amount for _, _, amount in self.not_final("Lazada").values()], [open_amount] if open_amount else [])

    # Several Shopee returns beside one refund
    def shopee_returns(self, refund, *items):
        self.shopee_row(self.SHOPEE, 10900, refund=refund)
        self.invoice("Shopee", self.SHOPEE, "IV-1", "2026-11-10", [("SKU-A", 1, 8720), ("SKU-B", 1, 1635), ("SKU-C", 1, 545)])
        for n, item in enumerate(items):
            self.came_back(self.SHOPEE, item, number=f"R{n}")

    def test_a_small_second_return_behind_a_larger_refund_is_named(self):
        self.shopee_returns(-9265, "SKU-A", "SKU-C")  # 85.00 for A of 80.00, and C of 5.00
        self.run_sales()
        self.assertEqual(self.not_final("Shopee"), {self.SECOND: ("still in", 1, "5.00")})
        self.assertEqual(self.result(self.SHOPEE), ("return not booked", "15.00", "-85.00"))
        self.assertIn("2 returns beside one refund; find out in Shopee if 5.00 was refunded too", self.sale(self.SHOPEE)["Note"])

    def test_one_return_or_a_whole_refund_is_not_named(self):
        for refund, items in ((-9265, ("SKU-A",)), (-10900, ("SKU-A", "SKU-B", "SKU-C"))):
            with self.subTest(refund=refund):
                self.payments["Shopee"].clear(), self.returns.clear(), self.sales.clear(), self.payments["Lazada"].clear()
                self.shopee_returns(refund, *items)
                self.run_sales()
                self.assertEqual(self.not_final("Shopee"), {})

    # A credit note that has Lazada's share already
    def credited_with_the_share(self, share="-5.00", **amounts):
        self.on_lazada(self.TWO, cofund=1090, back=-5450, **amounts)
        self.sale_row("Lazada", self.LAZADA, "IV-1", "2026-11-10", "discount", "ZD013", 1, "10.00")
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-02", [("SKU-B", 1, 5450)], doc_type="CN")
        self.sale_row("Lazada", self.LAZADA, "CN-1", "2026-12-02", "discount", "ZD013", 1, share, doc_type="CN")
        self.listed("SKU-B")

    def test_a_credit_note_ahead_of_lazadas_share_is_explained_by_it(self):
        for rebate, difference in ((0, "5.00"), (218, "7.00")):
            with self.subTest(rebate=rebate):
                self.payments["Lazada"].clear(), self.returns.clear(), self.sales.clear(), self.payments["Shopee"].clear()
                self.credited_with_the_share(**({"rebate": rebate} if rebate else {}))
                self.run_sales()
                self.assertEqual((self.result(self.LAZADA)[0], self.result(self.LAZADA)[2]), (self.SHARE, difference))

    def test_another_difference_is_not_explained_by_the_share(self):
        self.credited_with_the_share(share="-4.00")
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.LAZADA)[0], "no reason found")

    # An invoice without the discounts
    def test_an_invoice_that_lacks_all_discounts_is_named(self):
        self.on_lazada(self.TWO, voucher=-2180)
        self.run_sales()
        self.assertEqual(self.result(self.LAZADA), ("discounts missing on the AutoCount invoice", "80.00", "-20.00"))

    def test_a_return_on_such_an_invoice_is_named_after_the_return(self):
        self.on_lazada(self.TWO, voucher=-2180, back=-5450, voucher_back=1090)
        self.listed("SKU-B")
        self.run_sales()
        self.assertEqual(self.result(self.LAZADA), ("return not booked", "40.00", "-60.00"))
        self.assertEqual(self.sale(self.LAZADA)["Note"], "refund -40.00; discounts -20.00")

    def test_an_invoice_with_another_discount_still_has_no_reason(self):
        self.on_lazada(self.TWO, voucher=-2180)
        self.sale_row("Lazada", self.LAZADA, "IV-1", "2026-11-10", "discount", "ZD003", 1, "-0.10")
        self.run_sales(expect=1)
        self.assertEqual(self.result(self.LAZADA)[0], "no reason found")


class ConfirmedCase(SalesCase):
    """November, read at the end of January, so the return time of every order is over."""

    ORDER, LAZADA = "2611FAKE000001", "900000000001"

    def setUp(self):
        super().setUp()
        self.read_on, self.month_end = "2027-01-31", "30"
        self.invoice("Shopee", "2701FAKENEWEST", "IV-J", "2027-01-05", [("SKU-Z", 1, 1090)])
        self.list_goes_to("2027-01-30")

    def list_goes_to(self, day, platforms=("Shopee", "Lazada")):
        """A return of an order nobody sold here, so that the list reaches that day for the channel."""
        for platform in platforms:
            order = {"Shopee": "2608FAKE000009", "Lazada": "800000000009"}[platform]
            self.returns = [r for r in self.returns if r["COID"] != order]
            self.came_back(order, "SKU-Z", number="R9", platform=platform, day=day)

    def mark(self, order=None):
        row = self.sale(order or self.ORDER)
        return row["Status"], row["Still open"]

    def changed(self, order):
        """What the order was Confirmed at, what it is now, and the change."""
        return next(tuple(r.values())[4:] for r in self.table("changed_after_confirmed.csv", None) if r["Order number"] == order)

    def lines(self, file="net_sales.csv", channel="Shopee", key="Month", value="2026-11"):
        return [(r["Line"], r["Amount ex GST"], r["Status"]) for r in self.table(file, None) if (r["Channel"], r[key]) == (channel, value)]


class ConfirmedTest(ConfirmedCase):
    """Provisional or Confirmed, for an order, a day and a month. The filler orders of every_day() are equal."""

    WAIT = "a return is still usual until 2026-12-15"

    def test_a_month_is_confirmed_when_all_its_orders_are(self):
        self.shopee_sold(self.ORDER, 10900)
        self.run_sales()
        self.assertEqual(self.mark(), ("Confirmed", ""))
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed")])
        self.assertEqual(self.lines("net_sales_by_day.csv", key="Day", value="2026-11-10"), [("Net sales", "110.00", "Confirmed")])
        self.assertEqual((self.month_row("Shopee")["Status"], self.month_row("Shopee")["Orders still open"]), ("Confirmed", "0"))
        self.assertIn("2026-11 Shopee: Confirmed\n", self.stdout)

    def test_one_open_order_keeps_its_day_and_month_provisional_and_no_other_day(self):
        self.shopee_sold(self.ORDER, 0, items=[("SKU-A", 1, 10900)])
        self.payments["Shopee"][-1]["SiteGiant Order Status"] = "Shipped"
        self.run_sales()
        self.assertEqual(self.mark(), ("Provisional", "not paid out yet; no amounts in SiteGiant's report yet"))
        self.assertEqual(self.lines(), [("Net sales", "100.00", "Provisional")])
        self.assertEqual(self.lines(channel="Lazada")[0][2], "Confirmed")
        days = {r["Day"]: r["Status"] for r in self.table("net_sales_by_day.csv", None) if r["Channel"] == "Shopee"}
        self.assertEqual([day for day, status in days.items() if status == "Provisional"], ["2026-11-10"])

    def test_each_condition_alone_keeps_an_order_provisional(self):
        def undecided():
            self.came_back(self.LAZADA, "SKU-A", platform="Lazada", status="SELLER_AGREE_RETURN")

        def not_paid_out():
            self.payments["Lazada"][0]["Sitegiant Order Status"] = "Shipped"

        def no_reason():
            self.sale_row("Lazada", self.LAZADA, "IV-1", "2026-11-10", "discount", "ZD003", 1, "-1.23")

        def half_shown():
            self.payments["Lazada"][0]["Sitegiant Order Status"] = "Returned"

        for change, why, code in (
                (undecided, "return not decided yet: still in net sales", 0), (not_paid_out, "not paid out yet", 0), (no_reason, "no reason found", 1),
                (half_shown, HalfShownReturnTest.LEFT_OUT, 0)):
            with self.subTest(change.__name__):
                self.payments, self.sales = {"Shopee": [], "Lazada": []}, []
                self.invoice("Shopee", "2701FAKENEWEST", "IV-J", "2027-01-05", [("SKU-Z", 1, 1090)])
                self.returns.clear()
                self.list_goes_to("2027-01-30")
                self.lazada_row(self.LAZADA, price=10900)
                self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
                change()
                self.run_sales(expect=code)
                self.assertEqual(self.mark(self.LAZADA), ("Provisional", why))
                self.assertEqual(self.lines(channel="Lazada")[0][2], "Provisional")

    def test_a_difference_with_a_reason_can_be_confirmed(self):
        self.shopee_sold(self.ORDER, 10900, refund=-10900, fees=())
        self.run_sales()
        self.assertEqual((self.result(self.ORDER)[0], self.mark()), ("return not booked", ("Confirmed", "")))

    def test_a_cancelled_order_waits_for_nothing_but_the_return_time(self):
        self.shopee_row(self.ORDER, 0, status="Cancelled")
        self.run_sales()
        self.assertEqual(self.mark(), ("Confirmed", ""))

    def test_a_cancelled_order_that_still_has_a_sale_is_not_settled(self):
        self.shopee_sold(self.ORDER, 10900)
        self.payments["Shopee"][-1]["SiteGiant Order Status"] = "Cancelled"
        self.run_sales()
        self.assertEqual((self.mark(), self.lines()[0][2]), (("Provisional", "not paid out yet"), "Provisional"))

    def test_the_return_time_is_counted_to_the_end_of_the_return_list(self):
        """A list that ends early cannot show a later return, however new the AutoCount files are."""
        self.shopee_sold(self.ORDER, 10900)
        for day, status in (("2026-12-15", "Provisional"), ("2026-12-16", "Confirmed")):  # 35 and 36 days after the order
            with self.subTest(day=day):
                self.list_goes_to(day)
                self.run_sales()
                self.assertEqual(self.mark(), (status, self.WAIT if status == "Provisional" else ""))
        self.returns.clear()
        self.run_sales()
        self.assertEqual(self.mark()[0], "Provisional")

    def test_how_far_the_return_list_goes_counts_for_each_channel(self):
        self.shopee_sold(self.ORDER, 10900)
        self.lazada_row(self.LAZADA, price=10900)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
        of = {"Shopee": self.ORDER, "Lazada": self.LAZADA}
        for early, other in (("Lazada", "Shopee"), ("Shopee", "Lazada")):
            for day in ("2026-12-15", None):  # it ends early, or has no return of that channel at all
                with self.subTest(early=early, day=day):
                    self.returns.clear()
                    self.list_goes_to("2027-01-30", [other])
                    if day:
                        self.list_goes_to(day, [early])
                    self.run_sales()
                    self.assertEqual((self.mark(of[early]), self.lines(channel=early)[0][2]), (("Provisional", self.WAIT), "Provisional"))
                    self.assertEqual((self.mark(of[other]), self.lines(channel=other)[0][2]), (("Confirmed", ""), "Confirmed"))
                    self.assertIn(f"Newest {early} return on SiteGiant's list: {day or 'none'}\n  CHECK: that is old", self.stdout)
                    self.assertIn(f"Newest {other} return on SiteGiant's list: 2027-01-30\n", self.stdout)
                    self.assertEqual(self.stdout.count("CHECK: that is old"), 1)
                    data = json.loads((self.out / "marketplace_net_sales.json").read_text(encoding="utf-8"))
                    self.assertEqual(data["returns_to"], day)  # the Hub has one date, so it is the one that holds for both

    def test_the_return_time_is_one_setting(self):
        self.shopee_sold(self.ORDER, 10900)
        self.list_goes_to("2026-12-15")
        self.settings["return_days"] = 34
        self.run_sales()
        self.assertEqual(self.mark()[0], "Confirmed")
        for bad in (0, "35", None, 1.5):
            with self.subTest(bad=bad):
                self.settings["return_days"] = bad
                self.stops("settings file is incomplete", out="new")

    def test_autocount_read_early_counts_too(self):
        self.shopee_sold(self.ORDER, 10900)
        self.read_on, self.month_end = "2026-12-15", "15"
        self.sales = [r for r in self.sales if r[0] < "2026-12"]
        self.run_sales()
        self.assertEqual(self.mark(), ("Provisional", self.WAIT))

    def test_a_month_that_still_runs_is_provisional(self):
        """Every order so far is Confirmed, but the rest of the month is still to come."""
        self.settings["return_days"] = 1
        self.sales = [r for r in self.sales if r[0] < "2026-11"]
        self.every_day()
        for platform, rows in self.payments.items():
            self.payments[platform] = [r for r in rows if r["Order Date"] < "2026-11-26"]
        self.sales = [r for r in self.sales if r[0] < "2026-11-26"]
        self.read_on = "2026-11-28"
        self.list_goes_to("2026-11-28")
        every_file = self.files

        def files_so_far():
            shopee, lazada, books, settings = every_file()
            november = next(p for p in books if p.stem.endswith("2026-11"))
            november.write_text(november.read_text(encoding="utf-8-sig").replace("2026-11-30,IV", "2026-11-28,IV"), encoding="utf-8")
            return shopee, lazada, [p for p in books if "2026-12" not in p.stem], settings

        self.files = files_so_far
        self.run_sales(fill=False)
        self.assertEqual({r["Status"] for r in self.table("net_sales_by_day.csv", None)}, {"Confirmed"})
        self.assertEqual(self.lines(), [("Net sales", "90.00", "Provisional")])
        self.assertIn("2026-11 Shopee: Provisional, the month is not over", self.stdout)
        self.assertEqual(self.waits_for(), {"Shopee": None, "Lazada": None})  # the rest of the month, no export

    # --- after Confirmed
    def confirmed_first(self):
        self.shopee_sold(self.ORDER, 10900)
        self.run_sales("one")
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed")])

    def test_a_change_after_confirmed_is_a_line_of_its_own(self):
        self.confirmed_first()
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales("two", previous="one")
        wanted = [("Net sales", "200.00", "Confirmed"), ("Changed after Confirmed", "-100.00", "Confirmed")]
        self.assertEqual(self.lines(), wanted)
        self.assertEqual(self.lines("net_sales_by_day.csv", key="Day", value="2026-11-10"),
                         [("Net sales", "110.00", "Confirmed"), ("Changed after Confirmed", "-100.00", "Confirmed")])
        changed = [["2026-11", "Shopee", self.ORDER, "2026-11-10", "100.00", "0.00", "-100.00"]]
        self.assertEqual([list(r.values()) for r in self.table("changed_after_confirmed.csv", None)], changed)
        self.assertEqual(self.month_row("Shopee")["SiteGiant net sales ex GST"], "100.00")  # this table compares today with AutoCount
        self.assertIn("CHECK: 1 order changed after Confirmed", self.stdout)
        self.assertIn("CHECK: the month and 1 day changed after Confirmed; see net_sales.csv and net_sales_by_day.csv", self.stdout)
        self.assertNotIn("new return on the list", self.stdout)  # that is for months this run does not read
        self.run_sales("three", previous="two")  # it stays, although nothing changed since the last run
        self.assertEqual((self.lines(), self.table("late_changes.csv", None)), (wanted, []))
        self.assertEqual([list(r.values()) for r in self.table("changed_after_confirmed.csv", None)], changed)

    def test_a_new_order_in_a_confirmed_month_is_a_change_too(self):
        self.confirmed_first()
        self.shopee_sold("2611FAKE000002", 1090, "2026-11-11")
        self.run_sales("two", previous="one")
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed"), ("Changed after Confirmed", "10.00", "Confirmed")])
        self.assertEqual(self.mark("2611FAKE000002")[0], "Confirmed")
        # The day had no order when the month was Confirmed, so all of it is a change there too, and for the order.
        self.assertEqual(self.lines("net_sales_by_day.csv", key="Day", value="2026-11-11"),
                         [("Net sales", "0.00", "Confirmed"), ("Changed after Confirmed", "10.00", "Confirmed")])
        self.assertEqual(self.changed("2611FAKE000002"), ("0.00", "10.00", "10.00"))

    def provisional_first(self):
        """The month waits for an order that is not paid out."""
        self.shopee_sold(self.ORDER, 0, "2026-11-20", items=[("SKU-A", 1, 10900)])
        self.payments["Shopee"][-1]["SiteGiant Order Status"] = "Shipped"
        self.run_sales("one")
        self.assertEqual((self.lines(), self.mark()[0]), ([("Net sales", "100.00", "Provisional")], "Provisional"))
        self.export_number += 1

    def test_a_new_order_on_an_empty_day_of_a_provisional_month_is_no_change(self):
        """Nothing was Confirmed for that day or month, so nothing changed after it."""
        self.provisional_first()
        self.shopee_sold("2611FAKE000002", 1090, "2026-11-11")
        self.run_sales("two", previous="one")
        self.assertEqual(self.lines(), [("Net sales", "110.00", "Provisional")])
        self.assertEqual(self.lines("net_sales_by_day.csv", key="Day", value="2026-11-11"), [("Net sales", "10.00", "Confirmed")])
        self.assertEqual((self.mark("2611FAKE000002"), self.table("changed_after_confirmed.csv", None)), (("Confirmed", ""), []))

    def test_a_confirmed_day_that_moves_in_a_provisional_month_is_told(self):
        self.provisional_first()
        self.shopee_sold("2611FAKE000002", 1090, "2026-11-01")
        self.run_sales("two", previous="one")
        self.assertEqual(self.lines(), [("Net sales", "110.00", "Provisional")])
        self.assertIn("  CHECK: 1 day changed after Confirmed; see net_sales.csv and net_sales_by_day.csv", self.stdout)

    def test_a_provisional_order_that_is_gone_is_not_in_the_hubs_file(self):
        self.provisional_first()
        self.payments["Shopee"] = [r for r in self.payments["Shopee"] if r["Shopee Order No"] != self.ORDER]
        self.sales = [r for r in self.sales if r[4] != self.ORDER]
        self.run_sales("two", previous="one")
        data = json.loads((self.out / "marketplace_net_sales.json").read_text(encoding="utf-8"))
        shopee = next(m for m in data["months"] if m["platform"] == "Shopee")
        self.assertNotIn(self.ORDER, [order[0] for order in shopee["orders"]])
        self.assertEqual((len(shopee["orders"]), shopee["orders_count"], shopee["open"], shopee["figure"]), (10, 10, 0, [10000, "Confirmed", 0]))

    def test_a_new_unpaid_order_in_a_confirmed_month_is_named_as_open(self):
        self.confirmed_first()
        self.shopee_sold("2611FAKE000002", 0, "2026-11-11", items=[("SKU-A", 1, 1090)])
        self.payments["Shopee"][-1]["SiteGiant Order Status"] = "Shipped"
        self.run_sales("two", previous="one")
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed")])
        self.assertEqual((self.month_row("Shopee")["Orders still open"], self.mark("2611FAKE000002")),
                         ("1", ("Confirmed", "not paid out yet; no amounts in SiteGiant's report yet")))
        self.assertIn("1 order still open: not paid out yet", self.stdout)

    def test_an_order_that_is_gone_after_confirmed_is_a_change_too(self):
        self.confirmed_first()
        self.payments["Shopee"] = [r for r in self.payments["Shopee"] if r["Shopee Order No"] != self.ORDER]
        self.sales = [r for r in self.sales if r[4] != self.ORDER]
        for out, before in (("two", "one"), ("three", "two")):
            self.run_sales(out, previous=before)
            self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed"), ("Changed after Confirmed", "-100.00", "Confirmed")])
            self.assertEqual([r["Now ex GST"] for r in self.table("changed_after_confirmed.csv", None)], [""])
        self.assertEqual(self.table("late_changes.csv", None), [])  # said once, in the run that saw it

    def test_a_confirmed_day_stays_when_its_only_order_is_gone(self):
        """The month is still Provisional here, so only the day was Confirmed."""
        self.shopee_sold(self.ORDER, 10900, "2026-11-11")
        self.shopee_sold("2611FAKE000002", 0, "2026-11-20", items=[("SKU-A", 1, 10900)])
        self.payments["Shopee"][-1]["SiteGiant Order Status"] = "Shipped"
        self.run_sales("one")
        self.payments["Shopee"] = [r for r in self.payments["Shopee"] if r["Shopee Order No"] != self.ORDER]
        self.sales = [r for r in self.sales if r[4] != self.ORDER]
        self.run_sales("two", previous="one")
        self.assertEqual(self.lines("net_sales_by_day.csv", key="Day", value="2026-11-11"),
                         [("Net sales", "100.00", "Confirmed"), ("Changed after Confirmed", "-100.00", "Confirmed")])
        self.assertEqual(self.lines(), [("Net sales", "100.00", "Provisional")])

    def test_confirmed_stays_when_a_new_return_is_only_open(self):
        self.lazada_row(self.LAZADA, price=10900)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_sales("one")
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada", status="BUYER_RETURN_ITEM")
        self.run_sales("two", previous="one")
        self.assertEqual(self.lines(channel="Lazada"), [("Net sales", "200.00", "Confirmed")])
        self.assertEqual(self.mark(self.LAZADA), ("Confirmed", "return not decided yet: still in net sales"))  # said before any money moves
        self.assertEqual([self.month_row("Lazada")[c] for c in ("Orders not final", "Orders still open")], ["1", "1"])

    def opened_again(self):
        """An order of a month that waits for another one was Confirmed, and has a return on its way now."""
        self.lazada_row(self.LAZADA, price=10900)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
        waits = self.lazada_row("900000000002", price=5450, day="2026-11-11")
        waits["Sitegiant Order Status"] = "Shipped"
        self.invoice("Lazada", "900000000002", "IV-2", "2026-11-11", [("SKU-A", 1, 5450)])
        self.run_sales("one")
        self.assertEqual(self.mark(self.LAZADA)[0], "Confirmed")
        waits["Sitegiant Order Status"] = "Completed"
        self.shopee_sold("2611FAKE000077", 1090, "2026-11-15")  # both payment reports are new exports
        self.returning = self.came_back(self.LAZADA, "SKU-A", platform="Lazada", status="BUYER_RETURN_ITEM", day="2027-01-29")
        self.run_sales("two", previous="one")

    def test_a_month_is_not_confirmed_while_an_order_is_open_again(self):
        self.opened_again()
        self.assertEqual(self.not_final("Lazada"), {"return not decided yet: still in net sales": ("still in", 1, "100.00")})
        self.assertEqual(self.lines(channel="Lazada"), [("Net sales", "250.00", "Provisional")])
        self.assertEqual(self.mark(self.LAZADA), ("Confirmed", "return not decided yet: still in net sales"))  # the order keeps its amount
        self.assertEqual({r["Orders still open"] for r in self.table("net_sales.csv", None) if r["Channel"] == "Lazada"}, {"1"})
        self.assertIn("1 order not final: return not decided yet", self.stdout)

    def test_the_month_is_confirmed_once_that_order_is_settled(self):
        """The money went back: the order shows its change, and the month was never Confirmed at the higher figure."""
        self.opened_again()
        self.returning["Return Order Status"] = "REFUND_SUCCESS"
        self.payments["Lazada"][0]["Reversal Item Price"] = "-109.00"
        self.shopee_sold("2611FAKE000078", 1090, "2026-11-15")
        self.run_sales("three", previous="two")
        self.assertEqual(self.lines(channel="Lazada"), [("Net sales", "150.00", "Confirmed")])
        self.assertEqual(self.changed(self.LAZADA), ("100.00", "0.00", "-100.00"))
        self.assertEqual(self.month_row("Lazada")["Orders still open"], "0")

    def test_a_month_that_moves_is_told_when_its_order_is_back_at_its_own_amount(self):
        """An order is Confirmed and refunded, then its month is Confirmed without it. Then the refund is taken back."""
        for day, moved in (("2026-11-11", "the month"), ("2026-11-10", "the month and 1 day")):  # of the order the month waits for
            with self.subTest(day=day):
                shutil.rmtree(self.dir / "exports", ignore_errors=True)
                self.payments, self.sales = {"Shopee": [], "Lazada": []}, self.sales[:1]
                self.returns = [r for r in self.returns if r["COID"] != self.LAZADA]
                out = [f"{day}-{n}" for n in range(4)]
                self.invoice("Shopee", "2701FAKENEWEST", "IV-J", "2027-01-05", [("SKU-Z", 1, 1090)])
                order, waits = self.lazada_row(self.LAZADA, price=10900), self.lazada_row("900000000002", price=5450, day=day, status="Shipped")
                self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
                self.invoice("Lazada", "900000000002", "IV-2", day, [("SKU-A", 1, 5450)])
                self.run_sales(out[0])
                self.export_number += 1
                waits["Sitegiant Order Status"], order["Reversal Item Price"] = "Completed", "-109.00"
                returned = self.came_back(self.LAZADA, "SKU-A", platform="Lazada", day="2027-01-29")
                self.run_sales(out[1], previous=out[0])
                confirmed = self.lines(channel="Lazada")
                self.assertEqual([status for _, _, status in confirmed], ["Confirmed"])
                self.export_number += 1
                order["Reversal Item Price"], returned["Return Order Status"] = "0", "REFUND_REJECT"
                self.run_sales(out[2], previous=out[1])
                self.assertEqual(self.lines(channel="Lazada"), [*confirmed, ("Changed after Confirmed", "100.00", "Confirmed")])
                self.assertEqual(self.table("changed_after_confirmed.csv", None), [])
                self.assertIn(f"CHECK: {moved} changed after Confirmed; see", self.stdout.split("2026-11 Lazada")[1])
                self.assertEqual(self.stdout.count("changed after Confirmed"), 1)

    def test_an_old_payment_report_does_not_confirm_the_month_either(self):
        self.opened_again()
        self.returning["Return Order Status"] = "REFUND_REJECT"
        self.extra = self.keep_payment_reports()
        self.run_sales("three", previous="two")
        self.assertEqual((self.lines(channel="Lazada"), self.mark(self.LAZADA)), ([("Net sales", "250.00", "Provisional")], ("Confirmed", "")))
        self.assertIn("CHECK: old_shopee.zip, old_lazada.xlsx are the same files as in an earlier run", self.stdout)
        self.extra = []
        self.export_number += 1
        self.run_sales("four", previous="three")  # new exports with the same rows
        self.assertEqual(self.lines(channel="Lazada"), [("Net sales", "250.00", "Confirmed")])

    def test_a_confirmed_order_that_was_open_and_is_gone_is_not_open(self):
        self.opened_again()
        self.payments["Lazada"] = self.payments["Lazada"][1:]
        self.sales = [r for r in self.sales if r[4] != self.LAZADA]
        self.shopee_sold("2611FAKE000078", 1090, "2026-11-15")
        self.run_sales("three", previous="two")
        self.assertEqual((self.changed(self.LAZADA), self.month_row("Lazada")["Orders still open"]), (("100.00", "", "-100.00"), "0"))

    def test_an_order_that_only_autocount_had_is_new_when_the_report_has_it(self):
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-11-12", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_sales("one")
        self.shopee_row(self.ORDER, 10900)
        self.run_sales("two", previous="one")
        change = next(r for r in self.table("late_changes.csv", None) if r["Order number"] == self.ORDER)
        self.assertEqual((change["Reported last time ex GST"], change["Now ex GST"], change["What changed"]), ("", "100.00", "new in the report"))

    def test_a_day_is_not_confirmed_while_an_order_is_open_again(self):
        """Two orders of one day: the first was Confirmed and is open again when the second is paid out."""
        for order, status in ((self.LAZADA, "Completed"), ("900000000002", "Shipped")):
            row = self.lazada_row(order, price=10900, day="2026-11-11")
            row["Sitegiant Order Status"] = status
            self.invoice("Lazada", order, f"IV-{order[-1]}", "2026-11-11", [("SKU-A", 1, 10900)])
        self.run_sales("one")
        row["Sitegiant Order Status"] = "Completed"
        self.shopee_sold("2611FAKE000077", 1090, "2026-11-15")
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada", status="BUYER_RETURN_ITEM", day="2027-01-29")
        self.run_sales("two", previous="one")
        self.assertEqual(self.lines("net_sales_by_day.csv", "Lazada", "Day", "2026-11-11"), [("Net sales", "200.00", "Provisional")])

    def test_an_unpaid_order_that_turns_up_on_a_confirmed_day_keeps_the_month_open(self):
        self.shopee_sold(self.ORDER, 10900)
        self.shopee_sold("2611FAKE000003", 0, "2026-11-20", items=[("SKU-A", 1, 5450)])
        waits = self.payments["Shopee"][-1]
        waits["SiteGiant Order Status"] = "Shipped"
        self.run_sales("one")
        self.payments["Shopee"].remove(waits)
        self.shopee_row("2611FAKE000003", 5450, "2026-11-20")
        self.shopee_sold("2611FAKE000004", 0, items=[("SKU-A", 1, 3270)])
        late = self.payments["Shopee"][-1]
        late["SiteGiant Order Status"] = "Shipped"
        self.lazada_row("900000000077", price=1090, day="2026-11-15")
        self.invoice("Lazada", "900000000077", "IV-77", "2026-11-15", [("SKU-A", 1, 1090)])
        self.run_sales("two", previous="one")
        self.assertEqual(self.lines(), [("Net sales", "250.00", "Provisional")])
        self.assertEqual(self.mark("2611FAKE000004")[0], "Confirmed")  # its day was Confirmed without it, so it counts there as 0
        # Paid out: the day was Confirmed without it and shows a change, the month was not Confirmed yet.
        self.payments["Shopee"].remove(late)
        self.shopee_row("2611FAKE000004", 3270)
        self.lazada_row("900000000078", price=1090, day="2026-11-15")
        self.invoice("Lazada", "900000000078", "IV-78", "2026-11-15", [("SKU-A", 1, 1090)])
        self.run_sales("three", previous="two")
        self.assertEqual(self.lines("net_sales_by_day.csv", key="Day", value="2026-11-10"),
                         [("Net sales", "110.00", "Confirmed"), ("Changed after Confirmed", "30.00", "Confirmed")])
        self.assertEqual(self.changed("2611FAKE000004"), ("0.00", "30.00", "30.00"))
        self.assertEqual(self.lines(), [("Net sales", "280.00", "Confirmed")])

    def test_an_old_payment_report_confirms_nothing_new(self):
        self.shopee_sold(self.ORDER, 10900)
        self.list_goes_to("2026-12-15")
        self.run_sales("one")
        self.list_goes_to("2027-01-30")
        self.extra = self.keep_payment_reports()[:1]
        self.run_sales("two", previous="one")
        self.assertEqual(self.mark(), ("Provisional", "a payment report of an earlier run was given again"))
        self.assertEqual(self.mark("FAKES1101")[0], "Confirmed")  # it was before

    def test_the_file_for_the_hub_says_when_a_month_only_waits_for_a_new_export(self):
        """Every order of November is settled, but the last run got the payment reports of an earlier one, so it cannot be Confirmed."""
        self.sold_on_lazada("900000000001", 10900)
        row = self.sold_on_lazada("900000000002", 5450)
        row["Sitegiant Order Status"] = "Shipped"
        self.run_sales("one")
        self.assertEqual(self.waits_for(), {"Shopee": None, "Lazada": None})  # one is Confirmed, one has an open order
        row["Sitegiant Order Status"] = "Completed"
        self.export_number += 1
        self.came_back("900000000001", "SKU-A", platform="Lazada", status="BUYER_RETURN_ITEM", day="2027-01-29")
        self.run_sales("two", previous="one")
        self.assertEqual(self.waits_for(), {"Shopee": None, "Lazada": None})
        self.returns[-1]["Return Order Status"] = "REFUND_REJECT"
        self.extra = self.keep_payment_reports()
        self.run_sales("three", previous="two")
        self.assertEqual(self.lines(channel="Lazada")[0][2], "Provisional")
        self.assertEqual(self.waits_for(), {"Shopee": None, "Lazada": "a new export of SiteGiant's payment report"})
        self.extra = []
        self.export_number += 1
        self.run_sales("four", previous="three")
        self.assertEqual((self.lines(channel="Lazada")[0][2], self.waits_for()), ("Confirmed", {"Shopee": None, "Lazada": None}))

    def sold_on_lazada(self, order, cents):
        row = self.lazada_row(order, price=cents)
        self.invoice("Lazada", order, f"IV-{order[-4:]}", "2026-11-10", [("SKU-A", 1, cents)])
        return row

    def waits_for(self):
        data = json.loads((self.out / "marketplace_net_sales.json").read_text(encoding="utf-8"))
        return {m["platform"]: m.get("waits_for") for m in data["months"] if m["month"] == "2026-11"}

    def test_the_file_for_the_hub_has_the_same_figures(self):
        self.confirmed_first()
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales("two", previous="one")
        data = json.loads((self.out / "marketplace_net_sales.json").read_text(encoding="utf-8"))
        self.assertEqual({k: data[k] for k in ("schema", "version", "autocount_read_on", "returns_to", "return_days")}, {
            "schema": "xb.marketplace.net_sales", "version": 1, "autocount_read_on": "2027-01-31", "returns_to": "2027-01-30", "return_days": 35})
        shopee = next(m for m in data["months"] if m["platform"] == "Shopee")
        self.assertEqual(shopee["figure"], [20000, "Confirmed", -10000])
        self.assertIn(["2026-11-10", 11000, "Confirmed", -10000], shopee["days"])
        self.assertIn([self.ORDER, "2026-11-10", 10000, "Confirmed", -10000, ""], shopee["orders"])
        self.assertEqual((shopee["orders_count"], shopee["open"], shopee["no_reason"]), (11, 0, 0))
        self.assertEqual((data["shopee_checked_from"], data["shopee_checked_to"]), (None, None))  # no files of Shopee's own were given

    # --- a return of a month that is not read again
    def february(self, first=None, **returned):
        """November is Confirmed. The run for February reads December to February, with a return list to the end of March."""
        (first or self.confirmed_first)()
        self.november = self.payments
        self.months, self.payments = ["2026-12", "2027-01", "2027-02"], {"Shopee": [], "Lazada": []}
        self.sales = [r for r in self.sales if not r[4].endswith("NEWEST")]  # the report has no row for these
        self.read_on, self.month_end = "2027-03-31", "28"
        self.invoice("Shopee", "2703FAKENEWEST", "IV-K", "2027-03-05", [("SKU-Z", 1, 1090)])
        self.list_goes_to("2027-03-30")
        if returned:
            self.came_back(self.ORDER, "SKU-A", day="2027-03-29", **returned)
        self.run_sales("february", previous="one")

    TOLD = "CHECK: 1 Shopee order of 2026-11 has a new return on the list, but this run does not read that month"

    def test_a_new_return_of_an_order_in_a_month_not_read_again_is_told(self):
        self.february(status="ACCEPTED")
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed")])
        self.assertIn(self.TOLD, self.stdout)
        self.assertNotIn(self.ORDER, self.stdout)
        # It is said until that month is read again. Then the change shows, and the next run is quiet.
        self.run_sales("again", previous="february")
        self.assertIn(self.TOLD, self.stdout)
        later, self.payments = self.payments, self.november
        self.run_sales("november", previous="again", month="2026-11", fill=False)
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed"), ("Changed after Confirmed", "-100.00", "Confirmed")])
        self.payments = later
        self.run_sales("last", previous="november")
        self.assertEqual((self.lines()[1][1], "new return on the list" in self.stdout), ("-100.00", False))

    def test_a_payment_report_of_any_earlier_run_is_old(self):
        """November waits for the return time of its last order. The run for February does not read November."""
        def november_waits():
            self.shopee_sold(self.ORDER, 10900, "2026-11-30")
            self.list_goes_to("2027-01-03")
            self.run_sales("one")
            self.assertEqual(self.lines(), [("Net sales", "200.00", "Provisional")])
            self.january = self.keep_payment_reports()

        self.february(first=november_waits)
        self.payments, self.extra = self.november, self.january
        self.run_sales("old", previous="february", month="2026-11", fill=False)
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Provisional")])
        self.assertEqual(self.mark(), ("Provisional", "a payment report of an earlier run was given again"))
        self.assertIn("CHECK: old_shopee.zip, old_lazada.xlsx, returns.xlsx are the same files as in an earlier run", self.stdout)
        self.extra = []
        self.export_number += 1
        self.run_sales("new", previous="old", month="2026-11", fill=False)
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed")])
        self.assertNotIn("as in an earlier run", self.stdout)

    def test_what_is_no_new_return_is_not_told(self):
        for returned in ({}, {"status": "PROCESSING"}, {"status": "CLOSED"}):
            with self.subTest(returned):
                shutil.rmtree(self.dir / "one", ignore_errors=True)
                shutil.rmtree(self.dir / "february", ignore_errors=True)
                self.months, self.payments, self.sales = ["2026-11"], {"Shopee": [], "Lazada": []}, []
                self.returns.clear()
                self.read_on, self.month_end = "2027-01-31", "30"
                self.invoice("Shopee", "2701FAKENEWEST", "IV-J", "2027-01-05", [("SKU-Z", 1, 1090)])
                self.list_goes_to("2027-01-30")
                self.february(**returned)
                self.assertNotIn("new return on the list", self.stdout)

    def test_a_return_that_was_already_known_is_not_told_again(self):
        self.shopee_sold("2611FAKE000005", 10900, refund=-10900, fees=())
        self.february()
        self.assertNotIn("new return on the list", self.stdout)
        self.came_back("2611FAKE000005", "SKU-B", number="R1")  # another item of the return that is known
        self.run_sales("item", previous="february")
        self.assertNotIn("new return on the list", self.stdout)
        self.came_back("2611FAKE000005", "SKU-B", number="R2", day="2027-03-29")
        self.run_sales("second", previous="item")
        self.assertIn(self.TOLD, self.stdout)

    TAKEN_BACK = "CHECK: 1 Shopee order of 2026-11 has a return that no longer counts on the list, but this run does not read that month. Run 2026-11 again"

    def given_back_first(self, *returned):
        """The whole order came back before its month was Confirmed. `returned`: what the list says of its returns when February is run; None: nothing."""
        def first():
            self.shopee_sold(self.ORDER, 10900, items=[("SKU-A", len(returned), 10900)])
            rows = [self.came_back(self.ORDER, "SKU-A", number=f"R{n}") for n, _ in enumerate(returned, 1)]
            self.run_sales("one")
            self.assertEqual(self.lines(), [("Net sales", "100.00", "Confirmed")])
            for row, status in zip(rows, returned):
                row["Return Order Status"] = status
            self.returns[:] = [row for row in self.returns if row["Return Order Status"] is not None]
        self.february(first)

    def test_an_accepted_return_that_is_taken_back_in_a_month_not_read_again_is_told(self):
        for status in ("CANCELLED", "CLOSED", "PROCESSING"):
            with self.subTest(status):
                self.setUp()
                self.given_back_first(status)
                self.assertIn(self.TAKEN_BACK, self.stdout)
                self.assertEqual(self.stdout.count("Run 2026-11 again"), 1)
                self.assertNotIn(self.ORDER, self.stdout)
        # It is said until that month is read again. Then the sale is back, and the next run is quiet.
        self.setUp()
        self.given_back_first("CANCELLED")
        self.run_sales("again", previous="february")
        self.assertIn(self.TAKEN_BACK, self.stdout)
        later, self.payments = self.payments, self.november
        self.run_sales("november", previous="again", month="2026-11", fill=False)
        self.assertEqual(self.lines(), [("Net sales", "100.00", "Confirmed"), ("Changed after Confirmed", "100.00", "Confirmed")])
        self.payments = later
        self.run_sales("last", previous="november")
        self.assertNotIn("Run 2026-11 again", self.stdout)

    def test_a_return_that_is_not_on_the_list_at_all_was_not_taken_back(self):
        """A list that lacks a return is not the whole list. A new run with it would bring the sale back for nothing."""
        for statuses in ((None,), ("ACCEPTED", None), ("ACCEPTED",), ("ACCEPTED", "ACCEPTED")):
            with self.subTest(statuses):
                self.setUp()
                self.given_back_first(*statuses)
                self.assertNotIn("Run 2026-11 again", self.stdout)

    def test_an_order_that_left_the_payment_report_asks_for_no_new_run(self):
        """A new run finds nothing of it to put right, so it would be asked for again and again."""
        def first():
            self.shopee_sold(self.ORDER, 10900)
            row = self.came_back(self.ORDER, "SKU-A")
            self.run_sales("zero")
            self.payments["Shopee"] = [r for r in self.payments["Shopee"] if self.ORDER not in r.values()]
            self.sales = [r for r in self.sales if r[4] != self.ORDER]
            self.export_number += 1
            self.run_sales("one", previous="zero")
            row["Return Order Status"] = "CANCELLED"
        self.february(first)
        kept = json.loads((self.dir / "february" / "reported.json").read_text(encoding="utf-8"))
        order = kept["months"]["2026-11"]["Shopee"]["orders"][self.ORDER]
        self.assertEqual((order["net"], order["returns"]), (None, 1))
        self.assertNotIn("Run 2026-11 again", self.stdout)

    def test_an_order_that_was_still_open_is_not_told_twice_when_its_return_is_taken_back(self):
        """Its month is named for the open order already."""
        def first():
            self.shopee_sold(self.ORDER, 10900, items=[("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
            self.came_back(self.ORDER, "SKU-A", number="R1")["Total Refund Amount"] = "SGD 54.50"
            self.came_back(self.ORDER, "SKU-B", number="R2", status="PROCESSING")
            self.run_sales("one")
            self.returns[-2]["Return Order Status"] = "CANCELLED"
        self.february(first)
        self.assertIn("CHECK: 1 Shopee order of 2026-11 is still open, but this run does not read that month. Run 2026-11 again", self.stdout)
        self.assertEqual(self.stdout.count("Run 2026-11 again"), 1)

    def test_one_table_has_every_month_reported_so_far(self):
        self.months = ["2026-08"]
        self.settings["created_from"] = "2026-08-01"
        self.run_sales("august")
        self.months = ["2026-09", "2026-10", "2026-11"]
        self.payments = {"Shopee": [], "Lazada": []}
        self.run_sales("november", previous="august")
        self.assertEqual([(r["Month"], r["Channel"]) for r in self.table("net_sales.csv", None)],
                         [(f"2026-{m}", p) for m in ("08", "09", "10", "11") for p in ("Shopee", "Lazada")])


class NeverLoadedTest(ConfirmedCase):
    """Shopee finished the order, and SiteGiant's report never got its amounts: AutoCount's net sale counts."""

    USED = "no amounts in SiteGiant's report after the return time: AutoCount's net sale is used"
    WAITING = "no amounts in SiteGiant's report yet"

    def sold(self, status="Completed", invoice=True, **amounts):
        self.shopee_row(self.ORDER, 0, status=status, **amounts)
        if invoice:
            self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)], [("ZF005", -300)])

    def test_the_sale_of_autocount_counts_and_the_order_is_confirmed(self):
        self.sold()
        self.run_sales()
        self.assertEqual(self.result(self.ORDER), (self.USED, "100.00", "0.00"))
        self.assertEqual((self.mark(), self.not_final("Shopee")), (("Confirmed", ""), {}))
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed")])
        self.assertEqual(self.why("Shopee")[self.USED], (1, "0.00"))

    def test_each_condition_alone_keeps_it_open_and_out_of_net_sales(self):
        def listed(status):
            return lambda: self.came_back(self.ORDER, "SKU-A", status=status)

        def credited():
            self.invoice("Shopee", self.ORDER, "CN-1", "2026-12-01", [("SKU-A", 1, 5450)], doc_type="CN")

        def refund_line():
            self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [], [("ZF008", -5450)])

        for name, sold, change, why in (
                ("return time", {}, lambda: self.list_goes_to("2026-12-15"), f"not paid out yet; {self.WAITING}; {ConfirmedTest.WAIT}"),
                ("not completed", {"status": "Shipped"}, None, None), ("adjustment", {"adjustment": -447}, None, None),
                ("seller voucher", {"voucher": 500}, None, None), ("fee", {"commission": 300}, None, None), ("affiliate commission", {"ams": 300}, None, None),
                ("shipping", {"charge": -300}, None, None), ("rebate", {"rebate": 300}, None, None),
                ("closed return", {}, listed("CLOSED"), None), ("cancelled return", {}, listed("CANCELLED"), None),
                ("undecided return", {}, listed("PROCESSING"), None), ("accepted return", {}, listed("ACCEPTED"), None),
                ("credit note", {}, credited, None), ("refund booked as a line", {}, refund_line, None),
                ("no invoice", {"invoice": False}, None, "not paid out yet; no amounts in SiteGiant's report and no invoice yet")):
            with self.subTest(name):
                self.payments["Shopee"], self.returns = [r for r in self.payments["Shopee"] if r["Shopee Order No"] != self.ORDER], []
                self.sales = [r for r in self.sales if r[4] != self.ORDER]
                self.list_goes_to("2027-01-30")
                self.sold(**sold)
                if change:
                    change()
                self.run_sales(name)
                self.assertEqual(self.mark(), ("Provisional", why or f"not paid out yet; {self.WAITING}"))
                self.assertEqual(self.sale(self.ORDER)["SiteGiant net sale ex GST"], "0.00")

    def test_the_buyers_shipping_and_shopees_voucher_say_nothing_about_a_payout(self):
        """SiteGiant shows them before Shopee pays anything."""
        self.sold(paid_shipping=199, shopee_voucher=500)
        self.payments["Shopee"][-1]["Shopee Payout Amount (SGD)"] = "0"
        self.run_sales()
        self.assertEqual((self.result(self.ORDER), self.mark()), ((self.USED, "100.00", "0.00"), ("Confirmed", "")))

    def test_amounts_that_come_after_all_are_a_change_after_confirmed(self):
        """SiteGiant's figure has a rebate of 5.00 that AutoCount does not book."""
        self.sold()
        self.run_sales("one")
        self.payments["Shopee"] = [r for r in self.payments["Shopee"] if r["Shopee Order No"] != self.ORDER]
        self.shopee_row(self.ORDER, 11445, rebate=545)
        self.run_sales("two", previous="one")
        self.assertEqual(self.changed(self.ORDER), ("100.00", "105.00", "5.00"))
        self.assertEqual(self.result(self.ORDER)[0], "platform rebate not in AutoCount")


class KeptShareTest(ConfirmedCase):
    """Lazada paid 10.00 towards a voucher. Half of the order came back, and Lazada never took its half of that back."""

    SHARE = HalfShownReturnTest.SHARE
    KEPT = "Lazada never took back its share of a refund: it stays in net sales"
    LAST = "13 Dec 2026"  # the order's last entry in Lazada's report
    TAKEN = "Reverse - Seller Virtual Credit - Co-fund Voucher"
    NEWEST = "Lazada's reports do not reach the day its share is final: give its newest payment report too"

    def sold(self, back=-5450, **amounts):
        row = self.lazada_row(self.LAZADA, price=10900, back=back, **{"voucher": -2180, "voucher_back": 1090, "cofund": 1090, **amounts})
        row["Transaction Date"] = f"12 Nov 2026, {self.LAST}"
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
        self.sale_row("Lazada", self.LAZADA, "IV-1", "2026-11-10", "discount", "ZD003", 1, "-10.00")
        self.came_back(self.LAZADA, "SKU-B", platform="Lazada")
        return row

    def report_goes_to(self, day):
        """Another order's entry of that day, so that Lazada's report reaches it."""
        self.payments["Lazada"] = [r for r in self.payments["Lazada"] if r["Lazada Order No"] != "#900000000008"]
        self.lazada_row("900000000008", price=1090)["Transaction Date"] = day
        if not any(r[4] == "900000000008" for r in self.sales):
            self.invoice("Lazada", "900000000008", "IV-8", "2026-11-10", [("SKU-F", 1, 1090)])

    def test_the_share_is_final_after_more_than_35_days_without_an_entry(self):
        self.sold()
        for day, mark, not_final in (
                ("17 Jan 2027", ("Provisional", f"{self.SHARE}; {self.NEWEST}"), {self.SHARE: ("still in", 1, "5.00")}), ("18 Jan 2027", ("Confirmed", ""), {})):
            with self.subTest(day):
                self.report_goes_to(day)
                self.run_sales(day)
                self.assertEqual((self.mark(self.LAZADA), self.not_final("Lazada")), (mark, not_final))
                self.assertEqual(self.result(self.LAZADA), ("return not booked", "50.00", "-40.00"))  # the share is in it either way
        self.assertIn("Lazada never took back 5.00 of what it paid, so it stays in net sales", self.sale(self.LAZADA)["Note"])
        self.assertEqual(self.lines(channel="Lazada")[0][2], "Confirmed")

    def test_the_days_are_counted_to_what_lazadas_report_reaches(self):
        """AutoCount was read on 31 January, but the report is older: its last entry of any order is of 13 December."""
        self.sold()
        self.run_sales()
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", f"{self.SHARE}; {self.NEWEST}"))
        self.assertIn(f"1 order still open: {self.NEWEST}", self.stdout)

    def test_the_share_of_a_whole_return_says_too_that_it_waits_for_the_newest_report(self):
        self.sold(back=-10900, voucher_back=2180)
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")
        self.run_sales("share only")
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", f"{HalfShownReturnTest.LEFT_OUT}; {self.NEWEST}"))
        self.payments["Lazada"][0]["Reversal Promotional Charges Vouchers"] = "27.25"  # more is left than the share: no report settles that
        self.run_sales("more left")
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", HalfShownReturnTest.LEFT_OUT))

    def february(self, out, previous):
        """The run for February. It reads December to February."""
        self.months, self.payments = ["2026-12", "2027-01", "2027-02"], {"Shopee": [], "Lazada": []}
        self.sales = [r for r in self.sales if not r[4].endswith("NEWEST")]
        self.read_on, self.month_end = "2027-03-31", "28"
        self.invoice("Shopee", "2703FAKENEWEST", "IV-K", "2027-03-05", [("SKU-Z", 1, 1090)])
        self.list_goes_to("2027-03-30")
        self.export_number += 1
        self.run_sales(out, previous=previous)

    def test_an_open_order_of_a_month_not_read_again_is_told_until_it_is_settled(self):
        """The last entry is of 10 January, so the share is final from 15 February: after the last run that reads November."""
        told = "CHECK: 1 Lazada order of 2026-11 is still open, but this run does not read that month. Run 2026-11 again"
        self.sold()["Transaction Date"] = "12 Nov 2026, 10 Jan 2027"
        self.run_sales("january")
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", self.SHARE))
        self.assertNotIn("does not read that month", self.stdout)
        november = self.payments
        self.february("february", "january")
        self.assertIn(f"{told}\n         1 order waits for: {self.SHARE}\n", self.stdout)
        self.assertNotIn("Shopee order of 2026-11", self.stdout)
        self.assertNotIn(self.LAZADA, self.stdout)
        # November again with new exports of its own months: nothing in them is newer than January.
        later, self.payments = self.payments, november
        self.export_number += 1
        self.run_sales("own files", previous="february", month="2026-11", fill=False)
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", f"{self.SHARE}; {self.NEWEST}"))
        self.assertNotIn("does not read that month", self.stdout)  # the later months are not older ones
        # With the newest Lazada report too.
        later["Lazada"][-1]["Transaction Date"] = "28 Mar 2027"
        self.extra = [self.export("newest", self.headers["Lazada"], later["Lazada"])]
        self.export_number += 1
        self.run_sales("newest too", previous="own files", month="2026-11", fill=False)
        self.assertEqual((self.mark(self.LAZADA), self.lines(channel="Lazada")[0][2]), (("Confirmed", ""), "Confirmed"))
        self.extra, self.payments = [], later
        self.run_sales("last", previous="newest too", month="2027-02", fill=False)
        self.assertNotIn("does not read that month", self.stdout)

    def closed(self, order, status="CLOSED"):
        self.shopee_sold(order, 10900)
        self.came_back(order, "SKU-A", status=status)

    def test_no_new_run_is_asked_for_when_only_closed_returns_are_left(self):
        """Only Shopee's own deductions settle them, and no export shows those (#520 row 67)."""
        left = "still open, but this run does not read that month."
        waits = f"for: {ClosedReturnTest.CLOSED}"
        self.closed(self.ORDER)
        self.run_sales("january")
        self.february("february", "january")
        self.assertIn(f"CHECK: 1 Shopee order of 2026-11 is {left} A new run cannot settle it yet\n         1 order waits {waits}\n", self.stdout)
        self.assertNotIn("Run 2026-11 again", self.stdout)

    def test_a_refused_return_beside_the_closed_one_asks_for_no_new_run(self):
        """A return that never was given back changes nothing for the closed one (#520 row 92)."""
        self.closed(self.ORDER)
        self.came_back(self.ORDER, "SKU-A", status="CANCELLED", number="R2")
        self.run_sales("january")
        self.assertEqual(self.mark(), ("Provisional", ClosedReturnTest.CLOSED))
        self.february("february", "january")
        self.assertIn("A new run cannot settle it yet\n", self.stdout)
        self.assertNotIn("Run 2026-11 again", self.stdout)

    def test_a_new_run_is_asked_for_when_the_order_waits_for_something_else_too(self):
        """Its coins are not known, and a new run with them settles that part. The list has not changed (#520 row 92)."""
        self.shopee_sold(self.ORDER, 21800, items=[("SKU-A", 2, 21800)])
        self.came_back(self.ORDER, "SKU-A", status="CLOSED")
        self.came_back(self.ORDER, "SKU-A", number="R2")["Total Refund Amount"] = "SGD 109.00"
        self.run_sales("january")
        waits = self.mark()[1]
        self.assertIn(ClosedReturnTest.CLOSED, waits)
        self.assertIn(CoinsCase.COINS, waits)
        self.february("february", "january")
        self.assertIn("1 Shopee order of 2026-11 is still open, but this run does not read that month. Run 2026-11 again\n", self.stdout)
        self.assertNotIn("cannot settle", self.stdout)

    def test_two_closed_returns_ask_for_no_new_run_either(self):
        self.closed(self.ORDER)
        self.closed("2611FAKE000002")
        self.run_sales("january")
        self.february("february", "january")
        self.assertIn("CHECK: 2 Shopee orders of 2026-11 are still open, but this run does not read that month. A new run cannot settle them yet\n"
                      f"         2 orders wait for: {ClosedReturnTest.CLOSED}\n", self.stdout)

    def status_is_now(self, status):
        next(r for r in self.returns if r["COID"] == self.ORDER)["Return Order Status"] = status

    def test_a_new_run_is_asked_for_when_the_list_no_longer_calls_the_return_closed(self):
        """The new run settles it: the return was accepted after all, refused, or is not on the list any more (#520 row 87)."""
        def gone():
            self.returns = [r for r in self.returns if r["COID"] != self.ORDER]
        for name, change, net in (("accepted", lambda: self.status_is_now("ACCEPTED"), "0.00"),
                                  ("refused", lambda: self.status_is_now("CANCELLED"), "100.00"), ("gone", gone, "100.00")):
            with self.subTest(name):
                self.setUp()
                self.closed(self.ORDER)
                self.run_sales("january")
                november = copy.deepcopy(self.payments)
                change()
                self.february("february", "january")
                self.assertIn("CHECK: 1 Shopee order of 2026-11 is still open, but this run does not read that month. Run 2026-11 again\n", self.stdout)
                self.assertNotIn("cannot settle", self.stdout)
                self.payments = november
                self.export_number += 1
                self.run_sales("november", previous="february", month="2026-11", fill=False)
                self.assertEqual((self.result(self.ORDER)[1], self.mark()), (net, ("Confirmed", "")))

    def test_a_new_run_is_asked_for_when_the_order_has_a_new_return_beside_the_closed_one(self):
        """The first return is still closed, and the new one can change the order (#520 row 87)."""
        for status in ("ACCEPTED", "PROCESSING"):
            with self.subTest(status):
                self.setUp()
                self.closed(self.ORDER)
                self.run_sales("january")
                self.came_back(self.ORDER, "SKU-A", status=status, number="R2", day="2027-02-10")
                self.february("february", "january")
                self.assertIn("1 Shopee order of 2026-11 is still open, but this run does not read that month. Run 2026-11 again\n", self.stdout)
                self.assertNotIn("cannot settle", self.stdout)

    def test_a_return_that_the_month_already_had_is_not_a_new_one(self):
        """One of two units came back before the month was last read. Only the closed return is left."""
        self.shopee_sold(self.ORDER, 21800, items=[("SKU-A", 2, 21800)])
        self.came_back(self.ORDER, "SKU-A", status="CLOSED")
        self.came_back(self.ORDER, "SKU-A", number="R2")["Total Refund Amount"] = "SGD 109.00"
        self.run_sales("january", more=CoinsCase.coins(self, f"{self.ORDER},0"))
        self.assertEqual(self.mark(), ("Provisional", ClosedReturnTest.CLOSED))
        self.february("february", "january")
        self.assertIn("A new run cannot settle it yet\n", self.stdout)
        self.assertNotIn("Run 2026-11 again", self.stdout)

    def test_a_new_run_is_asked_for_when_an_accepted_return_is_taken_back(self):
        """Beside a closed one. The sale of its unit stands again, which only a new run shows (#520 row 93)."""
        self.shopee_sold(self.ORDER, 21800, items=[("SKU-A", 2, 21800)])
        self.came_back(self.ORDER, "SKU-A", status="CLOSED")
        self.came_back(self.ORDER, "SKU-A", number="R2")["Total Refund Amount"] = "SGD 109.00"
        coins = CoinsCase.coins(self, f"{self.ORDER},0")
        self.run_sales("january", more=coins)
        before, november = self.result(self.ORDER)[1], copy.deepcopy(self.payments)
        next(r for r in self.returns if r["Return SN"] == "R2")["Return Order Status"] = "CANCELLED"
        self.february("february", "january")
        self.assertIn("1 Shopee order of 2026-11 is still open, but this run does not read that month. Run 2026-11 again\n", self.stdout)
        self.assertNotIn("cannot settle", self.stdout)
        self.payments = november
        self.export_number += 1
        self.run_sales("november", previous="february", month="2026-11", fill=False)
        self.assertEqual((before, self.result(self.ORDER)[1]), ("100.00", "200.00"))

    def test_a_new_run_is_asked_for_when_it_can_settle_one_of_the_orders_or_a_part_of_it(self):
        """Another order that waits, and a closed return whose order waits for something else too."""
        def other_order():
            self.closed("2611FAKE000002", status="PROCESSING")

        def same_order():
            self.came_back(self.ORDER, "SKU-A", status="PROCESSING", number="R2")
        for more, told in ((other_order, "2 Shopee orders of 2026-11 are"), (same_order, "1 Shopee order of 2026-11 is")):
            with self.subTest(more.__name__):
                self.setUp()
                self.shopee_sold(self.ORDER, 10900, items=[("SKU-A", 2, 10900)])
                self.came_back(self.ORDER, "SKU-A", status="CLOSED")
                more()
                self.run_sales("january")
                self.february("february", "january")
                self.assertIn(f"CHECK: {told} still open, but this run does not read that month. Run 2026-11 again\n", self.stdout)
                self.assertNotIn("cannot settle", self.stdout)

    def test_a_confirmed_older_month_with_an_open_order_is_named_and_says_no_day(self):
        self.shopee_sold(self.ORDER, 10900)
        self.run_sales("january")
        path = self.dir / "january" / "reported.json"  # as a later run leaves it when a return starts after the month was Confirmed
        kept = json.loads(path.read_text(encoding="utf-8"))
        entry = kept["months"]["2026-11"]["Shopee"]
        entry["open"], entry["orders"][self.ORDER]["why"] = 1, "a return is still usual until 2026-12-15"
        path.write_text(json.dumps(kept), encoding="utf-8")
        self.assertIsNotNone(entry["confirmed"])
        self.february("february", "january")
        self.assertIn("CHECK: 1 Shopee order of 2026-11 is still open, but this run does not read that month. Run 2026-11 again\n"
                      "         1 order waits for: a return is still usual\n", self.stdout)

    def test_an_entry_after_the_day_autocount_was_read_does_not_help(self):
        self.sold()["Transaction Date"] = "28 Dec 2026"  # 34 days before 31 January
        self.report_goes_to("28 Feb 2027")
        self.run_sales()
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", self.SHARE))

    def test_a_take_back_after_all_is_a_change_after_confirmed(self):
        row = self.sold()
        self.report_goes_to("18 Jan 2027")
        self.run_sales("one")
        self.assertEqual(self.mark(self.LAZADA), ("Confirmed", ""))
        row[self.TAKEN], row["Transaction Date"] = "-5.45", f"12 Nov 2026, {self.LAST}, 25 Jan 2027"
        self.run_sales("two", previous="one")
        self.assertEqual(self.changed(self.LAZADA), ("50.00", "45.00", "-5.00"))
        self.assertIn("CHECK: 1 order changed after Confirmed", self.stdout)

    def test_a_credit_note_that_has_the_share_already_is_explained(self):
        self.sold()
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-15", [("SKU-B", 1, 5450)], doc_type="CN")
        self.sale_row("Lazada", self.LAZADA, "CN-1", "2026-12-15", "discount", "ZD003", 1, "5.00", "CN")
        self.report_goes_to("18 Jan 2027")
        self.run_sales()
        self.assertEqual((self.result(self.LAZADA), self.mark(self.LAZADA)), ((self.KEPT, "50.00", "5.00"), ("Confirmed", "")))

    def test_the_share_of_a_whole_return_counts_once_it_is_final(self):
        """Until then the order is no sale. Money that Lazada paid and left with us is, as for a part return."""
        self.sold(back=-10900, voucher_back=2180)
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")
        for day, result, status in (("17 Jan 2027", (HalfShownReturnTest.LEFT_OUT, "0.00", "-90.00"), "Provisional"),
                                    ("18 Jan 2027", ("return not booked", "10.00", "-80.00"), "Confirmed")):
            with self.subTest(day):
                self.report_goes_to(day)
                self.run_sales(day)
                self.assertEqual((self.result(self.LAZADA), self.mark(self.LAZADA)[0]), (result, status))

    def test_a_whole_return_with_more_left_than_the_share_stays_open(self):
        self.sold(back=-10900, voucher_back=2725)
        self.report_goes_to("18 Jan 2027")
        self.run_sales("more left")
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", HalfShownReturnTest.LEFT_OUT))
        row = next(r for r in self.payments["Lazada"] if r["Lazada Order No"] == f"#{self.LAZADA}")
        row.update({"Sitegiant Order Status": "Returned", "Reversal Item Price": "0", "Reversal Promotional Charges Vouchers": "0"})
        self.run_sales("all left")
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", HalfShownReturnTest.LEFT_OUT))

    def test_a_cent_that_is_left_without_a_share_is_not_settled_by_its_size(self):
        self.sold(back=-10900, voucher=-1090, voucher_back=1091, cofund=0)
        self.report_goes_to("18 Jan 2027")
        self.run_sales()
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", HalfShownReturnTest.LEFT_OUT))

    def test_another_open_point_stays_open(self):
        self.sold()
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada", status="BUYER_RETURN_ITEM", number="R2")
        self.report_goes_to("18 Jan 2027")
        self.run_sales()
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", ReturnStatusTest.UNDECIDED))

    def test_without_an_entry_nobody_knows_how_long_it_is(self):
        self.sold()["Transaction Date"] = ""
        self.report_goes_to("18 Jan 2027")
        self.run_sales()
        self.assertEqual(self.mark(self.LAZADA), ("Provisional", self.SHARE))

    def test_a_date_that_cannot_be_read_stops_the_run(self):
        self.sold()["Transaction Date"] = "12 Nov 2026, soon"
        self.stops("Transaction Date: 'soon' is not a date")


class OldReportTest(ConfirmedCase):
    """An old payment report beside newer files. Nothing it leaves out can be a reason to settle an order.

    The return list and AutoCount go to the end of January, and so do the other payment reports.
    """

    OLD = "the payment report with this order was exported before the return time was over"
    SHARE, LAST = HalfShownReturnTest.SHARE, KeptShareTest.LAST

    def settle(self, platform, row, made, mark):
        """Run with the order alone in a report exported on that day, and all others in one of 31 January."""
        self.payments[platform].remove(row)
        self.extra = [self.export("old", self.headers[platform], [row], made=made)]
        self.run_sales(made)
        self.payments[platform].append(row)
        self.assertEqual(self.mark(row[f"{platform} Order No"].lstrip("#")), mark)

    def test_lazadas_share_waits_for_its_own_report(self):
        """Its last entry is of 13 December. Another report reaches 28 January, and this one may lack a take-back."""
        KeptShareTest.sold(self)
        row = self.payments["Lazada"][-1]
        KeptShareTest.report_goes_to(self, "28 Jan 2027")
        for made, mark in (("2026-12-15", ("Provisional", f"{self.SHARE}; {self.OLD}")), ("2027-01-17", ("Provisional", f"{self.SHARE}; {self.OLD}")),
                           ("2027-01-18", ("Confirmed", ""))):
            with self.subTest(made=made):
                self.settle("Lazada", row, made, mark)

    def test_every_rule_that_waits_goes_by_the_orders_own_report(self):
        """The orders are of 10 November, so 35 days are over after 15 December."""
        coins = CoinsCase.coins(self, f"{self.ORDER},28.00")
        adjusted, waiting = LateCommissionTest.ADJUSTED, NeverLoadedTest.WAITING
        cases = {
            "paid out": (lambda: self.shopee_sold(self.ORDER, 10900), self.OLD),
            "no amounts": (lambda: NeverLoadedTest.sold(self), f"not paid out yet; {waiting}; {self.OLD}"),
            "part return": (lambda: PartReturnTest.sold(self), self.OLD),
            "late commission": (lambda: self.shopee_sold(self.ORDER, 10900, adjustment=-706), f"{adjusted}; {self.OLD}"),  # 8% of 81.00, plus GST
        }
        for name, (sold, open_) in cases.items():
            for made, mark in (("2026-12-15", ("Provisional", open_)), ("2026-12-16", ("Confirmed", ""))):
                with self.subTest(name, made=made):
                    PartReturnTest.again(self)
                    sold()
                    row = self.payments["Shopee"].pop()
                    self.extra = [self.export("old", self.headers["Shopee"], [row], made=made)]
                    self.run_sales(f"{name} {made}", more=coins)
                    self.assertEqual(self.mark(), mark)

    def test_an_order_in_two_reports_goes_by_the_newer_one(self):
        self.shopee_sold(self.ORDER, 10900)
        old = self.export("old", self.headers["Shopee"], [self.payments["Shopee"][-1]], made="2026-12-01")
        for where in ("after", "before"):
            with self.subTest(where):
                self.extra = [old] if where == "after" else []
                more = [] if where == "after" else ["--sitegiant-payments", str(old), str(self.dir / "exports" / "shopee.zip"), str(self.dir / "exports" / "lazada.xlsx")]
                self.run_sales(where, more=more)
                self.assertEqual(self.mark(), ("Confirmed", ""))

    def test_a_report_that_does_not_say_when_it_was_exported_stops_the_run(self):
        self.shopee_sold(self.ORDER, 10900)
        self.extra = [self.export("undated", self.headers["Shopee"], [self.payments["Shopee"][-1]], made="")]
        self.stops("undated.xlsx: the workbook does not say when it was exported")
        self.extra = [self.export("strange", self.headers["Shopee"], [self.payments["Shopee"][-1]], made="soon")]
        self.stops("strange.xlsx, day of the export: 'soonT10:00:00+08:00' is not a date")


class CoinsCase(ConfirmedCase):
    COINS = "the Shopee coins the buyer used are not known"

    def coins(self, *rows, header="Shopee Order No,Platform Coins (SGD)"):
        path = self.dir / "coins.csv"
        path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8-sig")
        return ["--shopee-coins", str(path)]


class PartReturnTest(CoinsCase):
    """B of 150.00 without GST came back after the payout, of an order of 200.00.

    With GST the order is 218.00. The buyer had a Shopee voucher of 40.00 and coins of 28.00, so paid 150.00, and got 75.00
    back: half of the order. The price on the invoice alone would say three quarters.
    """

    def sold(self, refund="SGD 75.00", **amounts):
        self.shopee_row(self.ORDER, 21800 + amounts.get("rebate", 0), **{"shopee_voucher": 4000, **amounts})
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 1, 16350)])
        self.came_back(self.ORDER, "SKU-B")["Total Refund Amount"] = refund

    def again(self):
        self.payments["Shopee"], self.returns = [r for r in self.payments["Shopee"] if r["Shopee Order No"] != self.ORDER], []
        self.sales = [r for r in self.sales if r[4] != self.ORDER]
        self.list_goes_to("2027-01-30")

    def test_the_buyers_refund_is_turned_into_ours(self):
        self.sold()
        self.run_sales(more=self.coins(f"{self.ORDER},28.00"))
        self.assertEqual(self.result(self.ORDER), ("return not booked", "100.00", "-100.00"))
        self.assertEqual((self.mark(), self.not_final("Shopee")), (("Confirmed", ""), {}))
        self.assertIn("worked out from the buyer's refund", self.sale(self.ORDER)["Note"])
        self.assertNotIn("estimate", self.sale(self.ORDER)["Note"])

    def test_no_coins_is_an_answer_too(self):
        self.sold()  # 218.00 x 75.00 / 178.00 = 91.85 with GST
        self.run_sales(more=self.coins(f"{self.ORDER},0"))
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("115.73", ("Confirmed", "")))

    def test_without_the_coins_it_stays_provisional_and_says_so(self):
        self.sold()
        for name, more in (("no file", ()), ("another order", self.coins("2611FAKE000077,1.00"))):
            with self.subTest(name):
                self.run_sales(name, more=more)
                self.assertEqual(self.result(self.ORDER), ("return not booked", "50.00", "-150.00"))  # the estimate, as before
                self.assertEqual(self.mark(), ("Provisional", f"{EstimateTest.WHAT}; {self.COINS}"))
                self.assertIn(f"1 order still open: {self.COINS}", self.stdout)

    def test_the_refund_of_one_return_counts_once_and_of_two_returns_twice(self):
        """The list repeats the refund of the whole return on each of its items."""
        for name, number, refund in (("one return", "R1", "SGD 75.00"), ("two returns", "R2", "SGD 37.50")):
            with self.subTest(name):
                self.again()
                self.shopee_row(self.ORDER, 21800, shopee_voucher=4000)
                self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 2, 16350)])
                for n in ("R1", number):
                    self.came_back(self.ORDER, "SKU-B", number=n)["Total Refund Amount"] = refund
                self.returns[-1]["iSKU"] = "SKU-A"
                self.run_sales(name, more=self.coins(f"{self.ORDER},28.00"))
                self.assertEqual((self.result(self.ORDER)[1], self.mark()[0]), ("100.00", "Confirmed"))

    def test_an_item_of_the_same_return_that_was_refused_adds_nothing(self):
        self.sold()
        self.came_back(self.ORDER, "SKU-A", status="CANCELLED")["Total Refund Amount"] = "SGD 75.00"
        self.run_sales(more=self.coins(f"{self.ORDER},28.00"))
        self.assertEqual((self.result(self.ORDER)[1], self.mark()[0]), ("100.00", "Confirmed"))

    def test_a_refused_return_beside_it_adds_nothing(self):
        self.sold()
        self.came_back(self.ORDER, "SKU-A", status="CANCELLED", number="R2")["Total Refund Amount"] = "SGD 60.00"
        self.run_sales(more=self.coins(f"{self.ORDER},28.00"))
        self.assertEqual(self.result(self.ORDER)[1], "100.00")

    def test_a_whole_return_needs_no_coins(self):
        self.sold(refund="SGD 150.00")
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 150.00"
        self.run_sales()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("0.00", ("Confirmed", "")))

    def test_an_adjustment_beside_a_whole_return_has_nothing_left_to_take(self):
        self.sold(refund="SGD 150.00", adjustment=-500)
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 150.00"
        self.run_sales()
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.not_final("Shopee")), ("0.00", ("Confirmed", ""), {}))
        self.assertIn("find out if it is a refund", self.sale(self.ORDER)["Note"])

    def test_an_adjustment_that_is_this_refund_does_not_hold_it(self):
        self.sold(adjustment=-9000, commission=5000)  # 85.53 and the handling fee: 109.00 less the fees of that half would be 84.00
        self.run_sales(more=self.coins(f"{self.ORDER},28.00"))
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))

    def test_a_refund_without_the_handling_fee_does_not_hold_it_either(self):
        self.sold(adjustment=-8400, commission=5000)  # 109.00 less the fees of that half
        self.run_sales(more=self.coins(f"{self.ORDER},28.00"))
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.not_final("Shopee")), ("100.00", ("Confirmed", ""), {}))

    def test_an_adjustment_that_is_not_this_refund_stays_unknown(self):
        """Our refund is 109.00, and half of the fees are 5.00. Shopee takes back 104.00 or more for it, and mostly 4.47 on top."""
        unknown = LateCommissionTest.ADJUSTED
        for adjustment, amount in ((-500, "4.59"), (-6000, "55.05"), (-10399, "95.40"), (-10400, None), (-10847, None), (-11347, None), (-11456, "1.00"), (-30000, "100.00")):
            with self.subTest(adjustment=adjustment):
                self.again()
                self.sold(adjustment=adjustment, commission=600, ams=400)
                self.run_sales(str(adjustment), more=self.coins(f"{self.ORDER},28.00"))
                self.assertEqual(self.result(self.ORDER)[1], "100.00")
                self.assertEqual(self.not_final("Shopee"), {unknown: ("still in", 1, amount)} if amount else {})
                self.assertEqual(self.mark(), ("Provisional", unknown) if amount else ("Confirmed", ""))
                may_be = "it may be the refund of this return" if adjustment <= -10400 else "find out if it is a refund"
                self.assertIn(f"is not the return handling fee; {may_be}", self.sale(self.ORDER)["Note"])

    def test_what_the_rule_was_not_proven_for_stays_provisional(self):
        for name, sold, coins, why in (
                ("rebate", {"rebate": 545}, "28.00", "the order has a platform rebate too, and no rule is proven for that"),
                ("more than was paid", {"refund": "SGD 150.01"}, "28.00", "the buyer's refund does not fit what the buyer paid"),
                ("more coins than the price", {}, "178.00", "the buyer's refund does not fit what the buyer paid"),
                ("nothing refunded", {"refund": "SGD 0.00"}, "28.00", "the buyer's refund does not fit what the buyer paid")):
            with self.subTest(name):
                self.again()
                self.sold(**sold)
                self.run_sales(name, more=self.coins(f"{self.ORDER},{coins}"))
                self.assertEqual(self.mark(), ("Provisional", f"{EstimateTest.WHAT}; {why}"))
                self.assertEqual(self.not_final("Shopee")[EstimateTest.WHAT][:2], ("taken out", 1))

    def test_coins_that_cannot_settle_it_are_not_asked_for(self):
        for name, sold, why in (
                ("rebate", {"rebate": 545}, "the order has a platform rebate too, and no rule is proven for that"),
                ("more than was paid", {"refund": "SGD 178.01"}, "the buyer's refund does not fit what the buyer paid"),
                ("nothing refunded", {"refund": "SGD 0.00"}, "the buyer's refund does not fit what the buyer paid"),
                ("all that can be paid", {"refund": "SGD 178.00"}, self.COINS)):
            with self.subTest(name):
                self.again()
                self.sold(**sold)
                self.run_sales(name)
                self.assertEqual(self.mark(), ("Provisional", f"{EstimateTest.WHAT}; {why}"))

    def test_the_next_run_knows_the_coins(self):
        """Otherwise a file with only the new orders would turn a Confirmed figure back into the estimate."""
        self.sold()
        self.run_sales("one", more=self.coins(f"{self.ORDER},28.00"))
        self.run_sales("two", previous="one")
        self.run_sales("three", previous="two", more=self.coins("2611FAKE000077,1.00"))
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.table("changed_after_confirmed.csv", None)), ("100.00", ("Confirmed", ""), []))
        self.run_sales("four", previous="three", more=self.coins(f"{self.ORDER},0.00"))  # typed wrong the first time
        self.assertEqual(self.changed(self.ORDER), ("100.00", "115.73", "15.73"))
        self.again()  # a run that does not read the order keeps its coins, for a later run of that month
        self.run_sales("five", previous="four")
        self.assertEqual(json.loads((self.out / "reported.json").read_text(encoding="utf-8"))["coins"], {self.ORDER: 0})

    def test_coins_of_the_last_run_that_cannot_be_read_stop_the_run(self):
        self.sold()
        self.run_sales("one", more=self.coins(f"{self.ORDER},28.00"))
        kept = self.dir / "one" / "reported.json"
        good = json.loads(kept.read_text(encoding="utf-8"))
        self.assertEqual(good["coins"], {self.ORDER: 2800})
        for bad in ([], {self.ORDER: "28.00"}, {self.ORDER: -1}, {self.ORDER: True}, {self.ORDER: 1.5}):
            with self.subTest(bad=bad):
                kept.write_text(json.dumps({**good, "coins": bad}), encoding="utf-8")
                self.stops("last run cannot be read", out="new", previous="one")

    def test_a_coins_file_that_is_not_clear_stops_the_run(self):
        self.sold()
        for name, rows, options, text in (
                ("header", [], {"header": "Order,Coins"}, "coins.csv: the first line must be"),
                ("blank", [f"{self.ORDER},"], {}, "coins.csv row 2: '' is not an amount"),
                ("minus", [f"{self.ORDER},-28.00"], {}, "coins.csv row 2: write the coins without a minus"),
                ("no order", [",28.00"], {}, "coins.csv row 2: no order number"),
                ("more cells", [f"{self.ORDER},1,028.00"], {}, "coins.csv row 2: not an order number and an amount"),
                ("twice", [f"{self.ORDER},28.00", "", f"{self.ORDER},2.80"], {}, "coins.csv row 4: order ..0001 is there twice with different coins")):
            with self.subTest(name):
                self.stops(text, more=self.coins(*rows, **options))
        self.stops("nowhere.csv: not a readable CSV file", more=["--shopee-coins", str(self.dir / "nowhere.csv")])

    def test_a_refund_on_the_list_that_is_not_clear_stops_the_run(self):
        for refund in ("", "75.00", "MYR 75.00", "SGD 7,5.0"):
            with self.subTest(refund=refund):
                self.again()
                self.sold(refund=refund)
                self.stops("Total Refund Amount")
        self.again()
        self.sold(refund="SGD 1,075.00")
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 75.00"
        self.stops("a return has two different refunds")


class LateCommissionTest(CoinsCase):
    """An affiliate commission Shopee booked late, as an adjustment. The buyer paid 100.00: 109.00 less coins of 9.00."""

    ADJUSTED = "unknown adjustment in SiteGiant's report, counted as a charge: still in net sales"
    FEE = -872  # 8% of 100.00, plus GST

    def sold(self, adjustment=FEE, **amounts):
        self.payments["Shopee"], self.returns = [r for r in self.payments["Shopee"] if r["Shopee Order No"] != self.ORDER], []
        self.sales = [r for r in self.sales if r[4] != self.ORDER]
        self.list_goes_to("2027-01-30")
        self.shopee_row(self.ORDER, 10900, adjustment=adjustment, **amounts)
        self.invoice("Shopee", self.ORDER, "IV-1", "2026-11-10", [("SKU-A", 1, 10900)])

    def test_it_is_a_fee_and_the_sale_stands(self):
        self.sold()
        self.run_sales(more=self.coins(f"{self.ORDER},9.00"))
        row = self.sale(self.ORDER)
        self.assertEqual((self.result(self.ORDER), self.mark(), self.not_final("Shopee")), (("equal", "100.00", "0.00"), ("Confirmed", ""), {}))
        self.assertEqual([row[c] for c in ("Affiliate commission incl GST", "Other charges incl GST", "Payout incl GST")], ["8.72", "0.00", "100.28"])
        self.assertIn("adjustment -8.72 with GST is an affiliate commission booked late: 8% of what the buyer paid, plus GST", row["Note"])
        lines = self.report()["orders"][self.ORDER]  # SiteGiant's line stays an adjustment there, with the same words
        self.assertEqual((lines["other"], lines["affiliate"], lines["note"]), (872, 0, row["Note"]))

    def test_the_shopee_voucher_is_not_paid_by_the_buyer(self):
        self.sold(shopee_voucher=900)
        self.run_sales(more=self.coins(f"{self.ORDER},0"))
        self.assertEqual(self.mark(), ("Confirmed", ""))

    def test_a_platform_rebate_is_not_paid_by_the_buyer(self):
        self.sold()
        self.payments["Shopee"].pop()
        self.shopee_row(self.ORDER, 11445, rebate=545, adjustment=self.FEE)
        self.run_sales(more=self.coins(f"{self.ORDER},9.00"))
        self.assertEqual((self.result(self.ORDER)[0], self.mark()), ("platform rebate not in AutoCount", ("Confirmed", "")))

    def test_each_condition_alone_leaves_it_unknown(self):
        def listed(status):
            return lambda: self.came_back(self.ORDER, "SKU-A", status=status)

        wait = f"{self.ADJUSTED}; {ConfirmedTest.WAIT}"
        for name, sold, change, why in (
                ("one cent more", {"adjustment": -873}, None, self.ADJUSTED), ("one cent less", {"adjustment": -871}, None, self.ADJUSTED),
                ("money paid to us", {"adjustment": 872}, None, self.ADJUSTED), ("a commission is there", {"ams": 218}, None, self.ADJUSTED),
                ("half is more likely a refund", {"adjustment": -5450}, None, self.ADJUSTED),
                ("cancelled return", {}, listed("CANCELLED"), self.ADJUSTED),
                ("closed return", {}, listed("CLOSED"), f"{ClosedReturnTest.CLOSED}; {self.ADJUSTED}"),
                ("return time", {}, lambda: self.list_goes_to("2026-12-15"), wait)):
            with self.subTest(name):
                self.sold(**sold)
                if change:
                    change()
                self.run_sales(name, more=self.coins(f"{self.ORDER},9.00"))
                self.assertEqual(self.mark(), ("Provisional", why))

    def test_without_the_coins_it_stays_unknown_and_says_so(self):
        self.sold()
        self.run_sales()
        self.assertEqual(self.mark(), ("Provisional", f"{self.ADJUSTED}; {self.COINS}"))
        self.sold(ams=218)  # then the coins would not settle it, so nobody has to look them up
        self.run_sales("two")
        self.assertEqual(self.mark(), ("Provisional", self.ADJUSTED))
        self.sold()  # nor when there is no sale it could be a commission on
        self.payments["Shopee"].pop()
        self.shopee_row(self.ORDER, 0, adjustment=self.FEE)
        self.run_sales("three")
        self.assertNotIn(self.COINS, self.stdout)
        for adjustment, why in ((-2376, f"{self.ADJUSTED}; {self.COINS}"), (-2377, self.ADJUSTED)):  # 20% of 109.00, plus GST, is 23.76
            with self.subTest(adjustment=adjustment):
                self.sold(adjustment)
                self.run_sales(str(adjustment))
                self.assertEqual(self.mark(), ("Provisional", why))


class ClosedReturnTest(ConfirmedCase):
    """Shopee can take money back for a return that SiteGiant's list calls closed, and SiteGiant does not show it."""

    CLOSED = "return closed on the list, which does not prove that Shopee took nothing back: still in net sales"

    def test_a_closed_return_keeps_the_order_and_its_month_provisional(self):
        self.shopee_sold(self.ORDER, 10900)
        for status, mark in (("CLOSED", ("Provisional", self.CLOSED)), ("CANCELLED", ("Confirmed", ""))):
            with self.subTest(status):
                self.returns = [r for r in self.returns if r["COID"] != self.ORDER]
                self.came_back(self.ORDER, "SKU-A", status=status)
                self.run_sales(status)
                self.assertEqual((self.result(self.ORDER), self.mark()), (("equal", "100.00", "0.00"), mark))
                self.assertEqual(self.lines(), [("Net sales", "200.00", mark[0])])

    def test_all_that_is_left_of_the_sale_can_still_move(self):
        self.shopee_sold(self.ORDER, 10900, items=[("SKU-A", 1, 3270), ("SKU-B", 1, 7630)])
        self.came_back(self.ORDER, "SKU-A", status="CLOSED")
        self.came_back(self.ORDER, "SKU-B", status="PROCESSING", number="R2")
        self.run_sales()
        self.assertEqual(self.not_final("Shopee"), {ReturnStatusTest.UNDECIDED: ("still in", 1, "70.00"), self.CLOSED: ("still in", 1, "30.00")})

    def test_nothing_is_open_when_no_sale_is_left(self):
        self.shopee_sold(self.ORDER, 10900)
        self.came_back(self.ORDER, "SKU-A", status="CLOSED")
        self.came_back(self.ORDER, "SKU-A", number="R2")
        self.run_sales()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("0.00", ("Confirmed", "")))

    def test_a_confirmed_order_is_open_again_and_keeps_its_amount(self):
        self.shopee_sold(self.ORDER, 10900)
        self.run_sales("one")
        self.came_back(self.ORDER, "SKU-A", status="CLOSED")
        self.run_sales("two", previous="one")
        self.assertEqual((self.mark(), self.lines()), (("Confirmed", self.CLOSED), [("Net sales", "200.00", "Confirmed")]))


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
                              ("Seller Return Refund (SGD)", "1.00"), ("Shopee Payout Amount (SGD)", ""), ("Total Order Amount (SGD)", "")):
            with self.subTest(column=column):
                kept = self.payments["Shopee"][0][column]
                self.payments["Shopee"][0][column] = value
                self.stops(column)
                self.payments["Shopee"][0][column] = kept

    def test_an_unknown_return_status_channel_or_number_of_units_stops_the_run(self):
        self.shopee_sold("2611FAKE000001", 10900)
        row = self.came_back("2611FAKE000001", "SKU-A")
        for column, value, text in (("Return Order Status", "NEVER_SEEN", "unknown return status 'NEVER_SEEN' on Shopee; find out if the sale is given back"),
                                    ("Return Order Status", "REFUND_SUCCESS", "unknown return status 'REFUND_SUCCESS' on Shopee"),
                                    ("Return Order Status", "REQUEST_INITIATE", "unknown return status 'REQUEST_INITIATE' on Shopee"), ("Channel", "Elsewhere", "unknown channel"),
                                    ("Returned Quantity", "1.5", "not a number of units"), ("iSKU", "", "iSKU is empty")):
            with self.subTest(column=column):
                kept, row[column] = row[column], value
                self.stops(text)
                row[column] = kept

    def test_a_return_without_a_number_stops_the_run(self):
        self.lazada_row("900000000001", price=10900)
        self.came_back("900000000001", "SKU-A", platform="Lazada", number="")
        self.stops("Return SN is empty")

    def test_a_status_of_the_other_platform_stops_the_run(self):
        self.lazada_row("900000000001", price=10900)
        row = self.came_back("900000000001", "SKU-A", platform="Lazada")
        for status in ("ACCEPTED", "JUDGING", "NEVER_SEEN"):
            with self.subTest(status=status):
                row["Return Order Status"] = status
                self.stops(f"unknown return status '{status}' on Lazada")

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
        with zipfile.ZipFile(junk, "w") as archive:
            archive.writestr("inside.xlsx", b"not a workbook")
        self.stops("junk.zip, inside.xlsx: not a readable workbook")
        self.extra = [self.export("other", ["Something"], [])]
        self.stops("not a SiteGiant payment report")


class PaymentReportTest(ConfirmedCase):
    """The key `payment_reports`: every money line of SiteGiant's two reports, and the steps from its payout to our net sales (row 96)."""

    ROW = {"payout": 0, "fees": 0, "affiliate": 0, "shipping": 0, "other": 0, "unpaid_shipping": 0, "sale": 0, "difference": 0, "net_sale": 0, "why": "", "note": ""}

    def order(self, number, channel="Shopee"):
        """The order without what it always has: only what is not 0 or empty."""
        row = self.report(channel)["orders"][number]
        return {name: row[name] for name, nothing in self.ROW.items() if row[name] != nothing}

    def test_shopee_from_the_payout_to_net_sales(self):
        self.shopee_sold(self.ORDER, 10900, commission=981, service=327, transaction=218, ams=218, charge=-429, paid_shipping=199, reverse=299, adjustment=-447)
        self.shopee_sold("2611FAKE000002", 5450, refund=-2725, items=[("SKU-A", 2, 5450)])
        self.shopee_sold("2611FAKE000003", 10900, commission=981)
        self.came_back("2611FAKE000003", "SKU-A")
        self.run_sales()
        self.assertEqual(self.steps(), [  # ten equal orders of 10.90 come on top
            ("payout", 10900 + 8180 + 2725 + 9919, 13), ("fees", 1526 + 981, 2), ("affiliate", 218, 1), ("shipping", 529, 1), ("other", 447, 1),
            ("sale", 35425, 13), ("difference", -10900, 1), ("net_sale", 24525, 12), ("gst", -2025, None), ("net_sales", 22500, None)])
        report = self.report()
        self.assertEqual([s["says"] for s in report["steps"] if s["step"] == "difference"], ["refund only on the return list"])
        self.assertEqual({name: cents for name, cents in report["totals"].items() if cents}, {
            "Total Order Amount (SGD)": 11099 + 5450 + 10900 + 10900, "Customer Paid Shipping (SGD)": 199, "Shopee Shipping Charge (SGD)": -429, "Service Fee (SGD)": 327, "Transaction Fee (SGD)": 218,
            "Commission Fee (SGD)": 1962, "Seller Return Refund (SGD)": -2725, "Reverse Shipping Fee (SGD)": 299, "AMS Commission Fee (SGD)": 218,
            "Order Adjustment Amount (SGD)": -447, "Shopee Payout Amount (SGD)": 31724})
        self.assertEqual(self.order(self.ORDER), {"payout": 8180, "fees": 1526, "affiliate": 218, "shipping": 529, "other": 447, "sale": 10900, "net_sale": 10900,
                                                  "note": "adjustment -4.47 with GST is the return handling fee"})
        self.assertEqual(self.order("2611FAKE000003"), {
            "payout": 9919, "fees": 981, "sale": 10900, "difference": -10900, "why": "refund only on the return list", "note": "refund only on the return list -100.00"})
        self.assertEqual((report["orders"][self.ORDER]["day"], report["orders"][self.ORDER]["status"], report["read_on"]), ("2026-11-10", "Completed", "2027-01-31"))

    def test_lazada_from_the_payout_to_net_sales(self):
        """The first order came back whole, and Lazada still has its own share of it in the report."""
        self.lazada_row(self.LAZADA, status="Returned", price=10900, back=-10900, cofund=545, commission=-981, commission_back=981, shipping=-327)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 11445)])
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")
        self.lazada_row("900000000002", price=10900, voucher=-1090, rebate=109, commission=-545, affiliate=-218, claim=300)
        self.invoice("Lazada", "900000000002", "IV-2", "2026-11-10", [("SKU-A", 1, 9810)])
        self.run_sales()
        self.assertEqual(self.steps("Lazada"), [
            ("payout", 10900 + 218 + 9456, 12), ("fees", 545, 1), ("affiliate", 218, 1), ("shipping", 327, 1), ("other", -300, 1),
            ("sale", 21364, 12), ("difference", -545, 1), ("net_sale", 20819, 11), ("gst", -1719, None), ("net_sales", 19100, None)])
        self.assertEqual(self.order(self.LAZADA, "Lazada")["why"], "the order came back whole, and Lazada's report still holds a part of it")
        self.assertIn("taken out of net sales 5.00", self.order(self.LAZADA, "Lazada")["note"])
        kinds = {name: (counts_as, sign) for name, counts_as, sign in self.report("Lazada")["columns"]}
        self.assertEqual(kinds, {
            "Item Price Credit": ("sale", 1), "Promotional Charges Vouchers": ("sale", 1), "Seller Virtual Credit - Co-fund Voucher": ("sale", 1),
            "Reversal Item Price": ("refund", 1), "Seller Virtual Credit-LazCoins Discount Rebate": ("rebate", 1), "Commission": ("fees", 1),
            "Reversal Commission": ("fees", 1), "Sponsored Affiliates": ("affiliate", 1), "Shipping Fee Paid by Seller": ("shipping", 1), "Lost Claim": ("other", 1)})

    def test_every_money_column_of_the_reports_is_there(self):
        """With its amounts, or named as one without. Nobody has to guess whether a line was forgotten."""
        self.shopee_row(self.ORDER, 10900, shopee_voucher=500, voucher=300)
        self.payments["Shopee"][0].update({"Total Order Amount (SGD)": "118.99", "Different Amount Shipping Fee (SGD)": "-2.30"})
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_sales()
        for channel, columns in (("Shopee", [c for c in SHOPEE_HEADER if c.endswith("(SGD)")]), ("Lazada", [c.strip() for c in LAZADA_FEES])):
            report = self.report(channel)
            self.assertEqual(sorted([*(name for name, *_ in report["columns"]), *report["without_amounts"]]), sorted(columns))
        amounts = self.report()["orders"][self.ORDER]["amounts"]
        self.assertEqual(amounts, {"Total Order Amount (SGD)": 11899, "Different Amount Shipping Fee (SGD)": -230, "Shopee Voucher (SGD)": 500,
                                   "Voucher From Seller (SGD)": 300, "Shopee Payout Amount (SGD)": 10900})
        kinds = {name: (counts_as, sign) for name, counts_as, sign in self.report()["columns"]}
        self.assertEqual(kinds, {**dict.fromkeys(amounts, ("information", 0)), "Shopee Payout Amount (SGD)": ("payout", 0)})

    def test_each_lazada_fee_counts_in_one_step(self):
        """The groups of the lines and the figures of the order come from the same place."""
        for fee in ms.LAZADA_FEES:
            header = [*LAZADA_TEXT, *dict.fromkeys(["Item Price Credit", fee])]
            row = {**dict.fromkeys(header, "0"), "Lazada Order No": "#1", "Order Date": "2026-11-10 10:00:00", fee: "-7.00"}
            order = next(iter(sg.SiteGiantFiles([self.export("one", header, [row])], [self.export("none", RETURN_HEADER, [])]).read().orders.values()))
            counts_as = {"fees": order.fees, "affiliate": order.affiliate, "shipping": order.shipping, "other": order.other}
            group, sign = sg.counts_as(sg.LAZADA, fee)
            self.assertEqual((counts_as.get(group, -order.net_sale), sign), (700, 1), fee)

    def shipping_in_no_payout(self, status, payout=0, sale=0, **amounts):
        """The reason must be true for every order behind the step, so it names no status."""
        self.shopee_row(self.ORDER, sale, status=status, paid_shipping=199, **amounts)["Shopee Payout Amount (SGD)"] = base.money(payout)
        self.run_sales()
        self.assertEqual([(name, cents, n) for name, cents, n in self.steps() if name in ("unpaid_shipping", "sale")], [("unpaid_shipping", 199, 1), ("sale", 10900, 10)])
        says = next(s["says"] for s in self.report()["steps"] if s["step"] == "unpaid_shipping")
        self.assertEqual(says, "Buyer's shipping that the report shows and no payout has: no sale is left, or the amounts are not there yet")

    def test_shipping_of_a_cancelled_order(self):
        self.shipping_in_no_payout("Cancelled")
        self.assertEqual(self.steps()[3], ("shipping", -199, 1))

    def test_shipping_of_an_order_that_is_shipped(self):
        self.shipping_in_no_payout("Shipped")

    def test_shipping_of_an_order_that_waits_to_be_packed(self):
        self.shipping_in_no_payout("Pending Process")

    def test_shipping_of_a_completed_order_without_its_amounts(self):
        self.shipping_in_no_payout("Completed")

    def test_shipping_of_an_order_that_was_refunded_in_full(self):
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900)])
        self.came_back(self.ORDER, "SKU-A")
        self.shipping_in_no_payout("Completed", payout=-520, sale=10900, charge=-520, refund=-11099)

    def test_shopees_refund_and_rebate_have_their_own_names(self):
        """They are parts of the sale, in no step, and the page names them by this."""
        self.shopee_sold(self.ORDER, 10900, refund=-10900, rebate=500)
        self.run_sales()
        kinds = {name: (counts_as, sign) for name, counts_as, sign in self.report()["columns"]}
        self.assertEqual((kinds["Seller Return Refund (SGD)"], kinds["Vouchers & Rebates (SGD)"]), (("refund", 1), ("rebate", 1)))

    def test_amounts_that_sitegiant_never_got(self):
        self.shopee_row(self.ORDER, 0)
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_sales()
        self.assertEqual(self.order(self.ORDER), {"difference": 10900, "net_sale": 10900, "why": sales.FROM_AUTOCOUNT})

    def test_a_refund_that_sitegiant_has_as_an_adjustment(self):
        """It is out of the payout already, and in the other charges. So the difference is not money that SiteGiant does not know."""
        self.shopee_sold(self.ORDER, 10900, commission=981, adjustment=-9919 - 447)
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales()
        row = self.order(self.ORDER)
        self.assertEqual((row["other"], row["sale"], row["difference"], row["why"]), (10366, 10900, -10900, sg.SHOWN_AS_ADJUSTMENT))

    def test_an_order_that_the_report_has_twice(self):
        """SiteGiant's own column totals count both rows. Our net sales count the order once, and the step says so."""
        self.shopee_sold(self.ORDER, 10900, commission=981)
        self.payments["Shopee"].append(dict(self.payments["Shopee"][0]))
        self.run_sales()
        self.assertEqual(self.steps()[:3], [("payout", 10900 + 2 * 9919, 12), ("twice", -9919, 1), ("fees", 981, 1)])
        report = self.report()
        self.assertEqual((report["totals"]["Commission Fee (SGD)"], [row["number"] for row in report["twice"]]), (1962, [self.ORDER]))

    def test_two_rows_that_differ_where_no_figure_looks(self):
        """The first is the order and the second is the other one. Each is in SiteGiant's total once."""
        self.shopee_sold(self.ORDER, 10900)
        self.payments["Shopee"].append(dict(self.payments["Shopee"][0]))
        for row, amount in zip(self.payments["Shopee"], ("118.99", "50.00")):
            row["Total Order Amount (SGD)"] = amount
        old = self.export("again", SHOPEE_HEADER, [{**row, "Total Order Amount (SGD)": "1.00"} for row in self.payments["Shopee"]], made="2027-01-20")
        name = "Total Order Amount (SGD)"
        for out, more in (("one", []), ("two", [old])):  # also beside an older export that has it twice
            with self.subTest(out):
                self.extra = more
                self.run_sales(out)
                report = self.report()
                self.assertEqual((report["orders"][self.ORDER]["amounts"][name], [row["amounts"][name] for row in report["twice"]], report["totals"][name]), (11899, [5000], 16899 + 10 * 1090))  # and the ten equal orders
        self.extra = [self.export("again", SHOPEE_HEADER, [{**row, "Total Order Amount (SGD)": "1.00"} for row in self.payments["Shopee"][:2]], made="2027-02-01")]
        self.run_sales("three")
        self.assertEqual(self.report()["totals"][name], 200 + 10 * 1090)

    def test_an_adjustment_has_its_note(self):
        """Also when the net sale is SiteGiant's own: one that nobody knows, and the handling fee that the tool knows."""
        self.shopee_sold(self.ORDER, 10900, adjustment=-1000)
        self.shopee_sold("2611FAKE000002", 10900, refund=-10900, adjustment=-447)
        self.run_sales()
        self.assertEqual((self.order(self.ORDER)["other"], self.order(self.ORDER).get("why")), (1000, None))
        self.assertIn("adjustment -10.00 with GST is not the return handling fee", self.order(self.ORDER)["note"])
        self.assertEqual(self.order("2611FAKE000002")["note"], "refund -100.00; adjustment -4.47 with GST is the return handling fee")

    def test_an_order_in_two_files_counts_once_and_the_newest_export_counts(self):
        """Two reports with the same order are no second row of SiteGiant. A column that no figure needs may have changed since."""
        self.shopee_sold(self.ORDER, 10900)
        for made, amount, where in (("2027-01-20", "1.00", "after"), ("2027-02-01", "2.00", "before"), ("2027-02-01", "2.00", "after")):
            with self.subTest(made=made, where=where):
                old = self.export("again", SHOPEE_HEADER, [{**self.payments["Shopee"][0], "Total Order Amount (SGD)": amount}], made=made)
                self.payments["Shopee"][0]["Total Order Amount (SGD)"] = "3.00"
                self.every_day()
                now = [str(self.export("shopee", self.headers["Shopee"], self.payments["Shopee"])), str(self.export("lazada", self.headers["Lazada"], self.payments["Lazada"]))]
                self.run_sales(f"{made}-{where}", more=["--sitegiant-payments", *([str(old), *now] if where == "before" else [*now, str(old)])])
                self.assertEqual(self.report()["orders"][self.ORDER]["amounts"]["Total Order Amount (SGD)"], 300 if made == "2027-01-20" else 200)
                self.assertEqual((self.report()["twice"], self.report()["read_on"]), ([], "2027-01-31"))

    def test_orders_that_are_rounded_may_add_up_to_some_cents(self):
        """One of three pieces came back from each of nine orders: 72.67 with GST is a third of a cent too much each time."""
        for n in range(1, 10):
            number = f"2611FAKE00000{n}"
            self.shopee_sold(number, 10900, items=[("SKU-A", 3, 10900)])
            self.came_back(number, "SKU-A", number=f"R{n}")
        self.run_sales()
        figure = {name: cents for name, cents, _ in self.steps()}
        self.assertEqual(figure["net_sale"], 9 * 7267 + 10900)
        self.assertEqual(figure["net_sales"], 9 * 10000 * 2 // 3 + 10000)
        self.assertGreater(figure["net_sale"] / 1.09 - figure["net_sales"], 1)

    def test_what_sitegiant_does_not_have_is_named(self):
        self.run_sales()
        said = " ".join(self.net_sales_file()["payment_reports"]["not_included"])
        for cost in ("ads", "campaign", "Lazada's programme fee"):
            self.assertIn(cost, said)

    def test_the_rest_of_the_file_is_what_it_was(self):
        """Byte for byte: this key and the one of finance's two exports are a line each, the last ones."""
        self.shopee_sold(self.ORDER, 10900, refund=-10900)
        self.run_sales()
        text = (self.out / sales.NET_SALES_FILE).read_bytes().decode("utf-8")
        before, _, line = text.partition(',\n "payment_reports": ')
        self.assertEqual(line.count("\n"), 3)
        raw = json.loads(text)
        self.assertEqual(list(raw)[-2:], ["payment_reports", "finance_exports"])
        del raw["payment_reports"], raw["finance_exports"]
        self.assertEqual(before + "\n}\n", json.dumps(raw, indent=1) + "\n")

    def test_the_screen_has_counts_only(self):
        self.shopee_sold(self.ORDER, 10900)
        self.came_back(self.ORDER, "SKU-A")
        self.run_sales()
        self.assertIn("SiteGiant's payment reports line by line: 2026-11 Shopee, 2026-11 Lazada", self.stdout)
        self.assertIn("2026-11 Shopee, not as in SiteGiant's payment report: refund only on the return list (1 order)", self.stdout)
        self.assertNotIn(self.ORDER[-4:], self.stdout)


class EarlierPaymentReportTest(ConfirmedCase):
    """A run reads three months. The ones before stay in the key as the run that read them last found them."""

    def setUp(self):
        super().setUp()
        self.months, self.read_on = ["2026-09", "2026-10", "2026-11"], "2027-01-30"
        self.shopee_sold("2609FAKE000001", 10900, day="2026-09-10", commission=981)
        self.came_back("2609FAKE000001", "SKU-A", day="2026-10-01")
        self.payments["Shopee"].append(dict(self.payments["Shopee"][0]))
        self.run_sales()

    def later_run(self, **options):
        self.months, self.export_number = ["2026-10", "2026-11", "2026-12"], 3
        for platform, rows in self.payments.items():
            self.payments[platform] = [row for row in rows if row["Order Date"][:7] != "2026-09"]
        self.shopee_row("2612FAKENEWEST", 1090, day="2026-12-20")
        self.run_sales("december", previous="out", **options)

    def kept(self, change):
        path = self.dir / "out" / "reported.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        change(raw)
        path.write_text(json.dumps(raw), encoding="utf-8")

    def test_september_stays_after_a_december_run(self):
        before = self.report(month="2026-09")
        self.assertEqual((len(before["twice"]), before["orders"]["2609FAKE000001"]["difference"]), (1, -10900))
        self.assertEqual([self.report(month=m)["twice"] for m in ("2026-10", "2026-11")], [[], []])  # a second row counts in its own month only
        self.read_on = "2027-01-31"
        self.later_run()
        self.assertEqual(self.report(month="2026-09"), before)
        self.assertEqual([(m, self.report(month=m)["read_on"]) for m in ("2026-09", "2026-10")], [("2026-09", "2027-01-30"), ("2026-10", "2027-01-31")])
        self.assertEqual([m["month"] for m in self.net_sales_file()["payment_reports"]["months"]], ["2026-09"] * 2 + ["2026-10"] * 2 + ["2026-11"] * 2 + ["2026-12"] * 2)

    def test_a_month_that_an_older_tool_read_is_not_there(self):
        self.kept(lambda raw: raw.pop("payment_reports"))
        self.later_run()
        reports = self.net_sales_file()["payment_reports"]
        self.assertEqual({m["month"] for m in reports["months"]}, {"2026-10", "2026-11", "2026-12"})
        self.assertEqual(reports["months_missing"], [{"month": "2026-09", "platform": "Shopee"}, {"month": "2026-09", "platform": "Lazada"}])
        self.assertIn("CHECK: the payment report lines of 2026-09 Shopee, 2026-09 Lazada are not in the file", self.stdout)

    def test_nothing_is_said_when_no_month_is_missing(self):
        self.later_run()
        self.assertEqual(self.net_sales_file()["payment_reports"]["months_missing"], [])
        self.assertNotIn("payment report lines of", self.stdout)

    def test_a_figure_that_is_some_cents_off_is_no_rounding(self):
        """Eleven orders have SiteGiant's own net sale, so nothing is rounded for them. It would stand under GST."""
        path = self.dir / "out" / "reported.json"
        good = path.read_bytes()
        for channel, cents in (("Lazada", 2), ("Lazada", -2), ("Shopee", 3)):  # one Shopee order has another net sale
            with self.subTest(channel=channel, cents=cents):
                path.write_bytes(good)
                self.kept(lambda raw: raw["months"]["2026-09"][channel].update(net_sales=raw["months"]["2026-09"][channel]["net_sales"] + cents))
                self.later_run(expect=2)
                self.assertIn(f"the orders of 2026-09 {channel} are not the month's net sales", self.stderr)

    def test_what_was_kept_is_checked(self):
        path = self.dir / "out" / "reported.json"
        good = path.read_bytes()
        month = lambda raw: raw["payment_reports"]["2026-09"]["Shopee"]  # noqa: E731
        for name, change in (("text", lambda raw: month(raw)["orders"][0].__setitem__(3, "1")), ("short", lambda raw: month(raw)["orders"][0].pop()),
                             ("day", lambda raw: month(raw)["orders"][0].__setitem__(1, "soon")), ("an amount too few", lambda raw: month(raw)["orders"][0][-1].pop()),
                             ("an amount that is text", lambda raw: month(raw)["orders"][0][-1].__setitem__(0, "1")),
                             ("column", lambda raw: month(raw)["columns"].__setitem__(0, "Something (SGD)")), ("read on", lambda raw: month(raw).update(read_on="soon")),
                             ("part", lambda raw: month(raw).pop("twice")), ("no such month", lambda raw: raw["payment_reports"].update({"2026-08": raw["payment_reports"]["2026-09"]})),
                             ("list", lambda raw: raw.update(payment_reports=[]))):
            with self.subTest(name):
                path.write_bytes(good)
                self.kept(change)
                self.later_run(expect=2)
                self.assertIn("reported.json of the last run cannot be read", self.stderr)
                self.assertFalse((self.dir / "december").exists())

    def test_a_month_that_does_not_add_up_is_never_written(self):
        path = self.dir / "out" / "reported.json"
        good = path.read_bytes()
        month = lambda raw: raw["payment_reports"]["2026-09"]["Shopee"]  # noqa: E731
        for name, change in (("net sales", lambda raw: raw["months"]["2026-09"]["Shopee"].__setitem__("net_sales", 9)), ("a line", lambda raw: month(raw)["orders"][-1][-1].__setitem__(-1, 9)),
                             ("a difference without a reason", lambda raw: next(o for o in month(raw)["orders"] if o[5]).__setitem__(5, ""))):
            with self.subTest(name):
                path.write_bytes(good)
                self.kept(change)
                self.later_run(expect=2)
                self.assertIn("2026-09 Shopee", self.stderr)
                self.assertFalse((self.dir / "december").exists())


class AnotherSourceTest(SalesCase):
    def test_the_rules_take_any_source_that_returns_the_same_data(self):
        """The seam for a later API reader: no file, no path, the same figures."""
        self.shopee_sold("2611FAKE000001", 10900)
        self.came_back("2611FAKE000001", "SKU-A")
        self.run_sales()
        read = sg.SiteGiantFiles([self.dir / "exports" / "shopee.zip", self.dir / "exports" / "lazada.xlsx"], [self.dir / "exports" / "returns.xlsx"]).read()

        class Elsewhere(sg.SalesSource):
            def read(self):
                return sg.SalesData({key: sg.SiteGiantOrder(**vars(order)) for key, order in read.orders.items()}, read.newest_returns, accepted=read.accepted)

        books = mm.read_sales_files(self.files()[2], {"Shopee", "Lazada"}, date(2026, 8, 1), date(2026, 12, 29)).orders
        result = sales.MonthlySales(Elsewhere().read(), books, mm.Booked(), sales.Comparer(9, "ZF008", "ZB002"), sales.Month(2026, 11), sales.Reported(), ("Shopee", "Lazada"),
                                    sales.ConfirmRule(35, read.newest_returns, date(2026, 12, 29)))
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
        months = [json.loads((self.dir / out / "reported.json").read_text(encoding="utf-8"))["months"] for out in ("november", "again")]
        self.assertEqual(*months)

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

    def test_the_smallest_late_change_shows(self):
        self.payments["Shopee"][0]["Shopee Payout Amount (SGD)"] = "109.02"
        self.run_sales("november", previous="october")
        self.assertEqual([(r["Order number"], r["Change"]) for r in self.table("late_changes.csv", None)], [(self.ORDER, "0.02")])

    def test_files_of_the_last_run_that_are_given_again_are_pointed_out(self):
        """Old files cannot show a late change, so `nothing changed` would say too much."""
        kept = {name: (self.dir / "exports" / name).read_bytes() for name in ("shopee.zip", "returns.xlsx")}
        for name, data in kept.items():
            (self.dir / f"old_{name}").write_bytes(data)
        self.extra = [self.dir / "old_shopee.zip"]
        self.came_back(self.ORDER, "SKU-A", status="CANCELLED")
        again = [str(self.dir / "exports" / "returns.xlsx"), str(self.dir / "old_returns.xlsx")]
        self.run_sales("november", previous="october", more=["--sitegiant-returns", *again])
        self.assertIn("Changed since the last run: nothing\n  CHECK: old_shopee.zip, old_returns.xlsx are the same files as in an earlier run",
                      self.stdout)
        self.extra = []
        self.run_sales("fresh", previous="october")
        self.assertNotIn("as in an earlier run", self.stdout)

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
        reported["months"]["2026-08"] = {"Shopee": json.loads(json.dumps(reported["months"]["2026-10"]["Shopee"]))}
        (self.dir / "october" / "reported.json").write_text(json.dumps(reported), encoding="utf-8")
        self.run_sales("november", previous="october")
        now = json.loads((self.out / "reported.json").read_text(encoding="utf-8"))["months"]
        self.assertEqual((sorted(now), now["2026-08"]), (["2026-08", "2026-10", "2026-11"], reported["months"]["2026-08"]))

    def test_the_last_run_must_be_usable_and_stays_untouched(self):
        self.run_sales("october", expect=2, previous="october")
        self.assertIn("folder of the last run", self.stderr)
        self.stops("last run cannot be read", out="new", previous="nowhere")
        good = json.loads((self.dir / "october" / "reported.json").read_text(encoding="utf-8"))

        def broken(**change):
            text = json.loads(json.dumps(good))
            text["months"]["2026-10"]["Shopee"].update(change)
            return json.dumps(text)

        order = {"day": "2026-10-10", "net": 1, "refund": 0, "confirmed": None, "why": "", "returns": 0}
        (self.dir / "october" / "reported.json").write_text(broken(orders={"X": order}), encoding="utf-8")
        self.run_sales("usable", previous="october")  # so each file below is refused for the one thing that is wrong in it
        for text in ("{", "[]", '{"format": 1, "months": {}, "files": []}', '{"format": 2, "months": {"2026-10": {"Shopee": {"net_sales": 1}}}, "files": []}',
                     '{"format": 2, "months": {"2026-13": {}}, "files": []}', '{"format": 2, "months": {}}', '{"format": 2, "months": {}, "files": [1]}',
                     broken(net_sales=1.5), broken(confirmed="1"), broken(extra=1), broken(days={"2026-10-10": [1]}), broken(days={"day": [1, None]}),
                     *(broken(open=bad) for bad in ("0", None, 1.0, True)), *(broken(orders={"X": {**order, "returns": bad}}) for bad in ("0", None, 1.0, True)),
                     broken(orders={"X": {**order, "net": 1.5}}), broken(orders={"X": {**order, "day": "soon"}}), broken(orders={"X": {"net": 1}})):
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

    def test_a_return_list_that_lacks_a_refund_of_the_report_stops_the_run(self):
        """The refund itself is known, but the list also lacks the later ones that only it can show."""
        for order, day in (("2611FAKE000001", "2026-11-05"), ("2611FAKE000002", "2026-11-25")):
            self.shopee_sold(order, 10900, day, refund=-10900, fees=())
        self.run_sales("one")
        whole_list = self.returns
        self.returns = whole_list[:1]  # it stops in the middle of the month
        self.stops("the return list lacks 1 Shopee refund of 2026-11 that the payment report has (..0002)", out="two")
        self.returns = []
        self.stops("lacks 2 Shopee refunds of 2026-11 that the payment report has (..0001, ..0002)", out="two")
        self.returns, self.months = whole_list, ["2026-10", "2026-11"]
        self.shopee_sold("2610FAKE000003", 10900, "2026-10-05", refund=-10900, fees=())
        self.returns.pop()
        self.stops("lacks 1 Shopee refund of 2026-10", out="two")

    def test_lazada_refunds_that_are_not_on_the_return_list_are_counted(self):
        for n, listed in ((1, True), (2, False), (3, False)):
            order = f"90000000000{n}"
            self.lazada_row(order, price=10900, back=-5450)
            self.invoice("Lazada", order, f"IV-{n}", "2026-11-10", [("SKU-A", 2, 10900)])
            if listed:
                self.came_back(order, "SKU-A", platform="Lazada")
        self.run_sales()
        self.assertIn("  CHECK: 2 Lazada refunds in the payment report are not on the return list: ..0002, ..0003", self.stdout)
        self.returns += [{**self.returns[0], "COID": f"90000000000{n}"} for n in (2, 3)]
        self.run_sales("two")
        self.assertNotIn("not on the return list", self.stdout)

    def test_an_old_return_list_is_pointed_out(self):
        self.shopee_sold("2611FAKE000001", 10900)
        self.came_back("800000000009", "SKU-Z", platform="Lazada")
        self.came_back("2611FAKE000001", "SKU-A", day="2026-11-30")
        self.run_sales()
        self.assertIn("Newest Shopee return on SiteGiant's list: 2026-11-30\n  CHECK: that is old", self.stdout)
        self.came_back("2611FAKE000001", "SKU-A", day="2026-12-27", status="CANCELLED", number="R2")
        self.run_sales()
        self.assertNotIn("CHECK", self.stdout)
        self.returns.clear()
        self.run_sales()
        for platform in ("Shopee", "Lazada"):
            self.assertIn(f"Newest {platform} return on SiteGiant's list: none\n  CHECK: that is old", self.stdout)

    def test_a_month_that_cannot_be_reported_stops_the_run(self):
        self.stops("not written as YYYY-MM", month="Nov 2026")
        self.stops("no SiteGiant orders for 2026-10", month="2026-10")
        self.settings["created_from"] = "2026-11-02"
        self.stops("AutoCount holds full orders from 2026-11-02 only")
        self.months, self.settings["created_from"] = ["2026-10", "2026-11"], "2026-10-02"  # an earlier month counts too
        self.stops("AutoCount holds full orders from 2026-10-02 only, so 2026-10 cannot be compared")
        self.read_on = "2026-10-31"
        self.stops("before 2026-11 had started")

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
                         ["changed_after_confirmed.csv", "late_changes.csv", "marketplace_net_sales.json", "monthly_sales.csv", "net_sales.csv",
                          "net_sales_by_day.csv", "not_final.csv", "reported.json", "shopee_own_files.csv", "sitegiant_orders.csv", "why_different.csv"])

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
                (["--shopee-coins", "c", "--statements-to", "2026-11-30"], "two different checks"),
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
