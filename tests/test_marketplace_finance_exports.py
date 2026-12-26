"""Offline tests for the way from finance's two SiteGiant exports to our net sales (marketplace_finance_exports.py).

Every order number, name, phone and price here is made up. The tests run the real command over files with the columns
of the real exports.
"""

import csv
import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_finance_exports as fe  # noqa: E402
import marketplace_sales as sales  # noqa: E402
import test_marketplace_match as base  # noqa: E402
import test_marketplace_sales as sales_tests  # noqa: E402
import test_marketplace_shopee_files as own_tests  # noqa: E402

SLIM = [
    "order_id", "order_status", "payment_status", "payment_date", "currency", "marketplace", "marketplace_order_id", "order_creation_date", "product_sku",
    "isku", "product_price", "product_quantity", "product_total", "product_status", "shipping_fee", "total", "coupon_amount", "bundle_amount",
    "discount_amount", "voucher_amount", "shipping_voucher_amount", "tax_total", "product_include_tax", "other_adjustment_total", "affiliate_commission_amount",
]
TOTAL = "Total Order Amount (SGD)"
NAME, PHONE, STREET = "Example Buyer", "Example phone", "1 Example Street"
SECOND, THIRD = "261110FAKE0002", "261110FAKE0003"


class FinanceMixin:
    """For a case of test_marketplace_sales.py: the order export, and what every result must be like."""

    ORDER, LAZADA = "261110FAKE0001", "900000000000001"  # Shopee's number starts with the day of the order

    @staticmethod
    def everyday_order(platform, day):
        """With the shape of a real number: the order export is read by it."""
        return f"{day:%y%m%d}FAKEDAY0" if platform == "Shopee" else f"9000000{day:%Y%m%d}"

    def setUp(self):
        super().setUp()
        self.export_rows = []

    def list_goes_to(self, *args, **options):
        """That return is of an order of August, so it is in no month here."""
        super().list_goes_to(*args, **options)
        for row in self.returns:
            if row["Return SN"] == "R9":
                row["Order Date"] = "2026-08-10 10:00:00"

    # --- the files
    def bought(self, order, cents, total=None, invoice=True, items=None, **amounts):
        """`total` is what the buyer's order came to: the sale and the shipping, unless it is given."""
        self.shopee_row(order, cents + amounts.get("rebate", 0), **amounts)
        row = self.payments["Shopee"][-1]
        if total is not None:
            row[TOTAL] = base.money(total)
        if invoice:
            self.invoice("Shopee", order, f"IV-{order[-4:]}", "2026-11-10", items or [("SKU-A", 1, cents)])
        return row

    def exported(self, order, total, platform="Lazada", status="Completed", day="2026-11-10", items=((None, ""),), **cells):
        """One order of the order export. `items`: (price or None for all of the total, product status)."""
        for price, item_status in items:
            self.export_rows.append({
                "order_id": "1", "order_status": status, "payment_status": "Paid", "currency": "SGD", "marketplace": f"X-Boundaries {platform}",
                "marketplace_order_id": f"'{order}", "order_creation_date": f"{day} 10:00", "product_sku": "SKU-A", "isku": "SKU-A",
                "product_total": base.money(total if price is None else price), "product_status": item_status, "shipping_fee": "0.00", "total": base.money(total), **cells})

    def fillers(self, platforms=("Shopee", "Lazada"), days=range(1, 31, 3), month="2026-11"):
        for platform in platforms:
            for day in days:
                self.exported(self.everyday_order(platform, date.fromisoformat(f"{month}-{day:02d}")), 1090, platform, day=f"{month}-{day:02d}")

    def slim(self, name="orders-slim.csv", header=SLIM, rows=None):
        path = self.dir / name
        with open(path, "w", encoding="utf-8", newline="") as handle:
            out = csv.writer(handle)
            out.writerow(header)
            out.writerows([row.get(c, "") for c in header] for row in (self.export_rows if rows is None else rows))
        return path

    def run_with_orders(self, *paths, **options):
        self.run_sales(more=["--sitegiant-orders", *map(str, paths or [self.slim()])], **options)

    def run_sales(self, *args, **options):
        super().run_sales(*args, **options)
        if options.get("expect", 0) != 2:
            self.check_finance()

    # --- the result
    def key(self):
        return self.net_sales_file()["finance_exports"]

    def finance(self, channel="Lazada", month="2026-11"):
        key = self.key()
        found = dict(next(m for m in key["months"] if (m["month"], m["platform"]) == (month, channel)))
        found["orders"] = {row[0]: dict(zip(key["order_columns"], row, strict=True)) for row in found["orders"]}
        return found

    def bridge(self, channel="Lazada", month="2026-11"):
        """The steps up to our net sales with GST: {step: (cents, orders)}."""
        steps = {s["step"]: (s["cents"], s["orders"]) for s in self.finance(channel, month)["steps"]}
        return {name: value for name, value in steps.items() if name not in ("gst", "net_sales")}

    def step(self, name, channel="Lazada"):
        return next(s for s in self.finance(channel)["steps"] if s["step"] == name)

    def parts(self, order, channel="Lazada"):
        return self.finance(channel)["orders"][order]["parts"]

    def check_finance(self):
        """What the page can check before it shows a month. Every run of these tests must pass it."""
        data = self.net_sales_file()
        key, now = data["finance_exports"], {(m["month"], m["platform"]): m["figure"][0] + m["figure"][2] for m in data["months"]}
        there, missing = [[(m["month"], m["platform"]) for m in key[name]] for name in ("months", "months_missing")]
        self.assertEqual(sorted(there + missing), sorted(now))
        self.assertTrue(all(m["why"] for m in key["months_missing"]))
        for month, channel in there:
            block = self.finance(channel, month)
            self.assertEqual([s["step"] for s in block["steps"]][0], "orders")
            self.assertEqual([s["step"] for s in block["steps"]][-3:], ["net_sale", "gst", "net_sales"])
            so_far = 0
            for s in block["steps"]:
                self.assertTrue(s["says"])
                self.assertTrue(s["cents"] is not None or s["unknown"], s)  # not known has its reason
                if s["total"] and s["step"] != "orders":
                    self.assertEqual(so_far, s["cents"], s)
                else:
                    so_far += s["cents"] or 0
                if s["step"] not in ("orders", "net_sale", "gst", "net_sales") and s["cents"] is not None:
                    behind = [o["parts"][s["step"]] for o in block["orders"].values() if s["step"] in o["parts"]]
                    self.assertEqual((sum(behind), len(behind)), (s["cents"], s["orders"]), s)
            self.assertEqual(block["steps"][-1]["cents"], now[(month, channel)])
            self.assertEqual(sum(o["total"] for o in block["orders"].values()), block["steps"][0]["cents"])
            self.assertLessEqual({part for o in block["orders"].values() for part in o["parts"]}, {s["step"] for s in block["steps"]})
            for o in block["orders"].values():
                self.assertEqual(o["total"] + sum(o["parts"].values()), o["net_sale"], o)
                self.assertNotIn(0, o["parts"].values())
            given_back = block["return_list"]["given_back"]
            self.assertEqual(-given_back["each_once"], next((s["cents"] for s in block["steps"] if s["step"] == "returns"), 0))


class FinanceCase(FinanceMixin, sales_tests.ConfirmedCase):
    """November, read at the end of January."""


class ShopeeTest(FinanceCase):
    """Without the order export, the order totals of the payment report are the same."""

    def test_from_the_order_totals_to_net_sales(self):
        self.bought(self.ORDER, 10900, commission=981, paid_shipping=199, rebate=300)
        self.bought(SECOND, 0, total=5649, invoice=False, status="Cancelled")
        self.bought(THIRD, 10900, commission=981)
        self.came_back(THIRD, "SKU-A")["Total Refund Amount"] = "SGD 100.00"  # the buyer had a voucher of 9.00 from Shopee
        self.run_sales()
        self.assertEqual(self.bridge("Shopee"), {
            "orders": (10900 + 11099 + 5649 + 10900, 13), "returns": (-10000, 1), "cancelled": (-5649, 1), "shipping": (-199, 1), "rebate": (300, 1),
            "more_taken": (-900, 1), "net_sale": (10900 + 11200, 11)})
        block = self.finance("Shopee")
        self.assertEqual((block["starts_from"], block["order_export"]["read"], block["order_export"]["cents"]), ("payment report", False, None))
        self.assertTrue(block["order_export"]["why"])
        self.assertEqual(self.parts(THIRD, "Shopee"), {"returns": -10000, "more_taken": -900})
        self.assertEqual([s["unknown"] for s in block["steps"]], [""] * len(block["steps"]))  # nothing is unknown on Shopee

    def test_the_order_export_gives_the_same(self):
        self.bought(self.ORDER, 10900, paid_shipping=199)
        self.bought(SECOND, 0, total=5649, invoice=False, status="Cancelled")
        self.fillers()
        self.exported(self.ORDER, 11099, "Shopee")
        self.exported(SECOND, 5649, "Shopee", status="Cancelled")
        self.run_sales("without")
        without = self.bridge("Shopee")
        self.run_with_orders()
        self.assertEqual(self.bridge("Shopee"), without)
        self.assertEqual(self.finance("Shopee")["starts_from"], "order export")
        self.assertEqual(self.finance("Shopee")["order_export"], {"read": True, "why": "", "cents": 27648, "orders": 12, "first_day": "2026-11-01", "last_day": "2026-11-28"})

    def test_a_voucher_that_shopee_paid_and_the_total_leaves_out(self):
        self.bought(self.ORDER, 10900, total=10000, shopee_voucher=1500)
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"platform_voucher": 900})

    def test_more_than_that_voucher_is_not_explained(self):
        """An amount without a reason is a line of its own, with its order. Nothing is made to fit."""
        self.bought(self.ORDER, 10900, total=10000, shopee_voucher=899)
        self.bought(SECOND, 10900, total=11000)
        self.run_sales()
        self.assertEqual((self.parts(self.ORDER, "Shopee"), self.parts(SECOND, "Shopee")), ({"not_explained": 900}, {"not_explained": -100}))
        self.assertEqual(self.bridge("Shopee")["not_explained"], (800, 2))
        self.assertIn("CHECK: 2026-11 Shopee: 2 orders are not explained", self.stdout)

    def test_a_refund_in_the_report(self):
        """The report shows the refund before the seller's voucher (21.80 here), so its amount is not used.

        Shopee's voucher is large enough for those 21.80 too. It is not the reason, because what is left covers what the buyer got.
        """
        self.bought(self.ORDER, 13080, refund=-13080, total=10900, shopee_voucher=2500)
        self.sale_row("Shopee", self.ORDER, "IV-0001", "2026-11-10", "discount", "ZD001", 1, "-20.00")
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 100.00"
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"returns": -10000, "more_taken": -900})

    def refund_and_voucher(self, voucher, listed="SGD 5.00"):
        """The report shows a refund of 5.00, and 9.00 of the sale is not in the order total."""
        self.bought(self.ORDER, 10900, total=10000, shopee_voucher=voucher, refund=-500)
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = listed
        self.run_sales(expect=1)
        return self.parts(self.ORDER, "Shopee")

    def test_a_refund_in_the_report_beside_a_voucher_that_the_total_leaves_out(self):
        """Together they give the exact amount, so the voucher is the voucher and the refund was taken back."""
        self.assertEqual(self.refund_and_voucher(1500), {"returns": -500, "platform_voucher": 900})

    def test_of_a_larger_refund_on_the_list_only_the_rest_is_still_to_take(self):
        self.assertEqual(self.refund_and_voucher(1500, "SGD 8.00"), {"returns": -800, "platform_voucher": 900, "less_taken": 300})

    def test_a_refund_that_the_report_shows_is_never_still_to_take(self):
        """The voucher is smaller than what the total leaves out, so nobody knows what the 9.00 are."""
        self.assertEqual(self.refund_and_voucher(899), {"returns": -500, "not_explained": 900})

    def test_more_taken_back_than_the_listed_goods_cost_is_not_explained(self):
        """One of two items came back, and the whole order was taken back. A voucher can make up the price of that item, never of the other one."""
        for name, status, refund, parts in (
                ("the list gave back 5.00", None, "SGD 5.00", {"returns": -500, "more_taken": -4950, "not_explained": -5450}),
                ("the other return is not decided", "PROCESSING", "SGD 54.50", {"returns": -5450, "not_explained": -5450})):
            with self.subTest(name):
                self.setUp()
                self.bought(self.ORDER, 10900, refund=-10900, items=[("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
                self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = refund
                if status:
                    self.came_back(self.ORDER, "SKU-B", number="R2", status=status)["Total Refund Amount"] = refund
                self.run_sales()
                self.assertEqual(self.parts(self.ORDER, "Shopee"), parts)
                self.assertIn("CHECK: 2026-11 Shopee: 1 order is not explained", self.stdout)

    def test_a_listed_item_that_the_invoice_does_not_have_counts_as_its_dearest_one(self):
        self.bought(self.ORDER, 10900, refund=-9000, items=[("SKU-A", 1, 2900), ("SKU-B", 1, 8000)])
        self.came_back(self.ORDER, "SKU-X")["Total Refund Amount"] = "SGD 70.00"
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"returns": -7000, "more_taken": -1000, "not_explained": -1000})

    def test_without_an_invoice_nothing_shows_what_the_goods_cost(self):
        self.bought(self.ORDER, 10900, refund=-10900, invoice=False)
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 100.00"
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"returns": -10000, "not_explained": -900})

    def test_a_cent_of_rounding_is_no_line_of_its_own(self):
        """AutoCount has the price without GST in whole cents, so with GST it can be a few cents off."""
        for taken, parts in ((-5453, {"returns": -5000, "more_taken": -453}), (-5454, {"returns": -5000, "more_taken": -450, "not_explained": -4})):
            with self.subTest(taken):
                self.setUp()
                self.bought(self.ORDER, 10900, refund=taken, items=[("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
                self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 50.00"
                self.run_sales()
                self.assertEqual(self.parts(self.ORDER, "Shopee"), parts)

    def test_a_refund_that_only_the_list_has_is_said_to_be_our_own_value(self):
        """Shopee's report does not show it yet, so our rule values it: a part of the step is no amount of Shopee's."""
        for order in (self.ORDER, THIRD):
            self.bought(order, 10900, **({"refund": -10900} if order == THIRD else {}))
            self.came_back(order, "SKU-A")["Total Refund Amount"] = "SGD 100.00"
        self.run_sales()
        step = self.step("more_taken", "Shopee")
        self.assertEqual((step["cents"], step["orders"]), (-1800, 2))
        self.assertIn("Mostly what the platform's voucher or coins had paid. The files do not prove that for every order", step["says"])
        self.assertIn("For 1 of these orders the payment report does not have all of the refund yet, and the amount is our own value until it does", step["says"])
        self.payments["Shopee"] = [row for row in self.payments["Shopee"] if row["Order ID"] != f"#{self.ORDER}" and row["Order ID"] != self.ORDER]
        self.returns = [row for row in self.returns if row["COID"] != self.ORDER]
        self.run_sales("shown")
        self.assertNotIn("our own value", self.step("more_taken", "Shopee")["says"])

    def test_a_refund_of_an_undecided_return(self):
        self.bought(self.ORDER, 10900, refund=-10900)
        self.came_back(self.ORDER, "SKU-A", status="PROCESSING")
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"report_refund": -10900})

    def test_amounts_that_sitegiant_never_got(self):
        self.bought(self.ORDER, 0, total=10199, invoice=False, paid_shipping=199)["Shopee Payout Amount (SGD)"] = "0"
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"shipping": -199, "never_loaded": 900})

    def test_amounts_that_are_still_to_come(self):
        self.bought(self.ORDER, 0, total=10900, invoice=False, status="Shipped")
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"no_amounts": -10900})

    def test_a_cancelled_order_with_a_return_counts_once(self):
        self.bought(self.ORDER, 0, total=10900, invoice=False, status="Cancelled")
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 9.00"
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"returns": -900, "cancelled": -10000})

    def test_a_cancelled_order_that_still_has_a_sale_is_not_taken_out(self):
        self.bought(self.ORDER, 10900, status="Cancelled")
        self.run_sales()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {})

    def test_an_order_that_the_report_has_twice_counts_once(self):
        self.bought(self.ORDER, 10900)
        self.payments["Shopee"].append(dict(self.payments["Shopee"][0]))
        self.run_sales()
        self.assertEqual(self.bridge("Shopee")["orders"], (21800, 11))


class OwnFilesTest(FinanceMixin, own_tests.OwnFilesCase):
    def test_what_shopee_took_back_and_sitegiant_does_not_show(self):
        self.bought(self.ORDER, 10900, commission=1000)
        self.released(self.ORDER, 9900)
        self.adjusted(self.ORDER, -9900)
        self.run_own()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"shopee_took": -10900})

    def test_beside_a_listed_return_what_only_shopee_shows_has_its_own_step(self):
        """The list gave back 50.00 of 163.50. Shopee's own files show that the whole order was taken back, so nothing of it is a voucher."""
        self.bought(self.ORDER, 16350, commission=1500, items=[("SKU-A", 1, 5450), ("SKU-B", 1, 5450), ("SKU-C", 1, 5450)])
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 50.00"
        self.released(self.ORDER, 14850)
        self.adjusted(self.ORDER, -14850)
        self.run_own()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"returns": -5000, "shopee_took": -11350})

    def test_a_refund_that_the_report_shows_and_one_that_only_shopee_shows_are_both_taken(self):
        """Two of three items came back, and both refunds were taken back, so nothing is still to come. What the total leaves out is another matter."""
        self.bought(self.ORDER, 16350, total=15450, shopee_voucher=899, refund=-5450, items=[("SKU-A", 1, 5450), ("SKU-B", 1, 5450), ("SKU-C", 1, 5450)])
        for number, item in (("R1", "SKU-A"), ("R2", "SKU-B")):
            self.came_back(self.ORDER, item, number=number)["Total Refund Amount"] = "SGD 54.50"
        self.released(self.ORDER, 10900)
        self.adjusted(self.ORDER, -5450)
        self.run_own()
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"returns": -10900, "not_explained": 900})


class LazadaTest(FinanceCase):
    LOST, ITEM_GONE, GONE = "900000000000002", "900000000000003", "900000000000004"

    def sold(self, order=None, cents=10900, **amounts):
        order = order or self.LAZADA
        self.lazada_row(order, price=cents, **amounts)
        self.invoice("Lazada", order, f"IV-{order[-4:]}", "2026-11-10", [("SKU-A", 1, cents + amounts.get("voucher", 0) + amounts.get("cofund", 0))])

    def a_month(self):
        """What the plan's table has for November: each reason once."""
        self.sold(voucher=-1000, cofund=400, rebate=100, back=-10900, voucher_back=1000, cofund_back=-400, rebate_back=-100, commission=-500)
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")["Total Refund Amount"] = "SGD 95.00"
        self.sold(self.ITEM_GONE, 5450, voucher=-450, cofund=200, rebate=50)
        self.lazada_row(self.LOST, status="Lost or Damaged", claim=500)
        self.fillers()
        self.exported(self.LAZADA, 9900)
        self.exported(self.ITEM_GONE, 8000, items=((5450, ""), (3500, "Cancelled")))
        self.exported(self.LOST, 7000, status="Lost or Damaged")
        self.exported(self.GONE, 4000, status="Cancelled")

    def test_from_the_order_export_to_net_sales(self):
        self.a_month()
        self.run_with_orders()
        self.assertEqual(self.bridge(), {
            "orders": (10900 + 9900 + 8000 + 7000 + 4000, 14), "returns": (-9500, 1), "cancelled": (-4000, 1), "lost": (-7000, 1), "cancelled_items": (-3000, 1),
            "rebate": (150, 2), "co_fund": (600, 2), "more_taken": (-900, 1), "net_sale": (10900 + 5250, 11)})
        self.assertEqual(self.parts(self.ITEM_GONE), {"cancelled_items": -3000, "rebate": 50, "co_fund": 200})
        self.assertEqual(self.finance()["orders"][self.GONE], {
            "number": self.GONE, "day": "2026-11-10", "status": "Cancelled", "total": 4000, "net_sale": 0, "parts": {"cancelled": -4000}})
        self.assertNotIn("CHECK: 2026-11 Lazada", self.stdout)

    def test_without_the_export_what_only_it_knows_is_not_known(self):
        self.a_month()
        self.run_sales()
        steps = {s["step"]: s for s in self.finance()["steps"]}
        self.assertEqual((steps["orders"]["cents"], self.finance()["starts_from"], self.finance()["order_export"]["cents"]), (10900 + 9900 + 5000, "payment report", None))
        for name in ("cancelled", "cancelled_items"):
            self.assertEqual((steps[name]["cents"], steps[name]["orders"]), (None, None))
            self.assertIn("order export", steps[name]["unknown"])
        self.assertNotIn(self.GONE, self.finance()["orders"])

    def test_the_buyers_shipping_is_no_sale(self):
        self.headers["Lazada"] = [*self.headers["Lazada"], "Shipping Fee (Paid By Customer)"]
        self.sold()
        self.every_day()
        for row in self.payments["Lazada"]:
            row["Shipping Fee (Paid By Customer)"] = "1.99" if row["Lazada Order No"] == f"#{self.LAZADA}" else "0"
        self.fillers()
        self.exported(self.LAZADA, 11099)
        self.run_with_orders()
        self.assertEqual(self.parts(self.LAZADA), {"shipping": -199})

    def test_a_gap_without_a_cancelled_item_of_that_price_is_not_explained(self):
        for name, items in (("none", ((10900, ""),)), ("too small", ((10900, ""), (2999, "Cancelled")))):
            with self.subTest(name):
                self.setUp()
                self.sold()
                self.fillers()
                self.exported(self.LAZADA, 13900, items=items)
                self.run_with_orders()
                self.assertEqual(self.parts(self.LAZADA), {"not_explained": -3000})

    def test_a_total_in_the_export_that_is_lower_than_the_reports_is_not_explained(self):
        """A cancelled item makes the export's total higher, never lower."""
        self.sold()
        self.fillers()
        self.exported(self.LAZADA, 8000, items=((8000, ""), (5000, "Cancelled")))
        self.run_with_orders()
        self.assertEqual(self.parts(self.LAZADA), {"not_explained": 2900})

    def test_an_export_without_a_cancelled_order_says_so(self):
        """Someone can have exported Completed only. The export looks whole then, and its total is too low."""
        self.sold()
        self.fillers()
        self.exported(self.LAZADA, 10900)
        self.run_with_orders()
        for channel in ("Lazada", "Shopee"):
            step = self.step("cancelled", channel)
            self.assertEqual((step["cents"], step["orders"]), (None, None))
            self.assertIn("exported without them", step["unknown"])
        self.exported(self.GONE, 4000, status="Cancelled")
        self.run_with_orders(out="with one")
        self.assertEqual((self.step("cancelled")["cents"], self.step("cancelled")["unknown"]), (-4000, ""))
        self.assertIn("exported without them", self.step("cancelled", "Shopee")["unknown"])  # each channel on its own

    def test_more_taken_back_than_the_listed_goods_cost_is_not_explained(self):
        self.lazada_row(self.LAZADA, price=21800, back=-21800)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900), ("SKU-B", 1, 10900)])
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")["Total Refund Amount"] = "SGD 100.00"
        self.run_sales()
        self.assertEqual(self.parts(self.LAZADA), {"returns": -10000, "more_taken": -900, "not_explained": -10900})

    def test_an_order_that_only_one_file_has(self):
        self.sold()
        self.fillers()
        self.exported(self.GONE, 4000, status="Completed")
        self.run_with_orders()
        self.assertEqual((self.finance()["orders"][self.LAZADA]["total"], self.parts(self.LAZADA)), (0, {"not_in_export": 10900}))
        self.assertEqual(self.parts(self.GONE), {"not_in_report": -4000})

    def test_a_return_that_lazada_has_not_taken_back_yet(self):
        self.sold()
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")["Total Refund Amount"] = "SGD 109.00"
        self.run_sales()
        self.assertEqual(self.parts(self.LAZADA), {"returns": -10900, "less_taken": 10900})

    def test_an_order_that_came_back_whole_and_is_still_in_the_report_in_part(self):
        """Lazada still has to take back its own share. We take it out already, so that is our own value."""
        self.sold(voucher=-1000, cofund=1000, back=-10900, voucher_back=1000)
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")["Total Refund Amount"] = "SGD 99.00"
        self.run_sales()
        self.assertEqual(self.parts(self.LAZADA), {"returns": -9900, "co_fund": 1000, "more_taken": -1000})
        self.assertIn("For 1 of these orders the payment report does not have all of the refund yet", self.step("more_taken")["says"])

    def test_a_refund_that_is_not_on_the_list(self):
        self.sold(back=-10900)
        self.run_sales()
        self.assertEqual(self.parts(self.LAZADA), {"report_refund": -10900})

    def test_a_return_whose_order_no_file_has(self):
        """Finance's column has it, so it is there, and it is taken out again under its own name."""
        self.came_back(self.GONE, "SKU-A", platform="Lazada")["Total Refund Amount"] = "SGD 40.00"
        self.run_sales()
        self.assertEqual((self.parts(self.GONE), self.finance()["orders"][self.GONE]["day"]), ({"returns": -4000, "only_on_list": 4000}, "2026-11-10"))


class ReturnListTest(FinanceCase):
    def test_the_column_repeats_the_whole_refund_on_every_row(self):
        self.bought(self.ORDER, 10900, items=[("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
        for item in ("SKU-A", "SKU-B"):
            self.came_back(self.ORDER, item)["Total Refund Amount"] = "SGD 109.00"
        self.bought(SECOND, 10900)
        self.came_back(SECOND, "SKU-A", status="CANCELLED")["Total Refund Amount"] = "SGD 7.00"
        self.run_sales()
        found = self.finance("Shopee")["return_list"]
        self.assertEqual(found["given_back"], {"returns": 1, "rows": 2, "each_once": 10900, "column": 21800})
        self.assertEqual(found["not_given_back"], {"returns": 1, "rows": 1, "each_once": 700, "column": 700})
        self.assertEqual(self.parts(self.ORDER, "Shopee"), {"returns": -10900})
        self.assertEqual(self.parts(SECOND, "Shopee"), {})

    def test_two_returns_of_one_order_count_each(self):
        self.bought(self.ORDER, 10900, items=[("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
        for number, item in (("R1", "SKU-A"), ("R2", "SKU-B")):
            self.came_back(self.ORDER, item, number=number)["Total Refund Amount"] = "SGD 54.50"
        self.run_sales()
        self.assertEqual(self.finance("Shopee")["return_list"]["given_back"], {"returns": 2, "rows": 2, "each_once": 10900, "column": 10900})

    def test_an_amount_of_a_return_that_was_not_given_back_can_be_missing(self):
        """It is not known then, never 0. Nothing else needs it."""
        self.bought(self.ORDER, 10900)
        self.came_back(self.ORDER, "SKU-A", status="CANCELLED")["Total Refund Amount"] = ""
        self.run_sales()
        self.assertEqual(self.finance("Shopee")["return_list"]["not_given_back"], {"returns": 1, "rows": 1, "each_once": None, "column": None})

    def test_two_amounts_on_a_return_that_was_not_given_back_are_not_known_either(self):
        for item, amount in (("SKU-A", "SGD 10.00"), ("SKU-B", "SGD 20.00")):
            self.came_back(self.LAZADA, item, platform="Lazada", status="REQUEST_CANCEL")["Total Refund Amount"] = amount
        self.run_sales()
        self.assertEqual(self.finance()["return_list"]["not_given_back"], {"returns": 1, "rows": 2, "each_once": None, "column": None})

    def test_a_return_of_which_only_a_part_was_given_back(self):
        """Two items were asked back in one return and one was given back. Each row has the refund that was asked for, so the list does not say what one item was."""
        self.lazada_row(self.LAZADA, price=16350, back=-5450)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 1, 10900)])
        for item, status in (("SKU-A", "REFUND_SUCCESS"), ("SKU-B", "REQUEST_CANCEL")):
            self.came_back(self.LAZADA, item, platform="Lazada", status=status)["Total Refund Amount"] = "SGD 163.50"
        self.run_sales()
        self.assertEqual(self.parts(self.LAZADA), {"in_part": -5450})
        nothing = {"returns": 0, "rows": 0, "each_once": 0, "column": 0}
        self.assertEqual(self.finance()["return_list"], {
            "given_back": nothing, "in_part": {"returns": 1, "rows": 2, "each_once": 16350, "column": 32700}, "not_given_back": nothing})

    def part_return(self, back, given_back="SKU-A"):
        self.lazada_row(self.LAZADA, price=16350, back=back)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 1, 10900)])
        for item in ("SKU-A", "SKU-B"):
            self.came_back(self.LAZADA, item, platform="Lazada", status="REFUND_SUCCESS" if item == given_back else "REQUEST_CANCEL")["Total Refund Amount"] = "SGD 163.50"
        self.run_sales()

    def test_a_part_of_a_return_that_was_not_taken_back_yet_is_not_known(self):
        """No file says how much it will be. Without its step nobody would know that something is still to come."""
        self.part_return(0)
        step = self.step("in_part")
        self.assertEqual((self.parts(self.LAZADA), step["cents"], step["orders"]), ({}, None, None))
        self.assertIn("1 order", step["unknown"])
        self.assertIn("not taken back from us yet", step["unknown"])

    def test_of_a_part_of_a_return_no_more_than_its_goods_is_explained(self):
        self.part_return(-16350)
        self.assertEqual(self.parts(self.LAZADA), {"in_part": -5450, "not_explained": -10900})
        self.assertEqual(self.step("in_part")["unknown"], "")

    def test_the_month_of_a_return_is_the_one_of_its_order_in_the_payment_report(self):
        """The list has the order a day before, in October. Else the return would be missing in November."""
        self.lazada_row(self.LAZADA, day="2026-11-01", price=10900, back=-10900)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-01", [("SKU-A", 1, 10900)])
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada").update({"Total Refund Amount": "SGD 100.00", "Order Date": "2026-10-31 23:59:00"})
        self.run_sales()
        self.assertEqual(self.finance()["return_list"]["given_back"], {"returns": 1, "rows": 1, "each_once": 10000, "column": 10000})
        self.assertEqual(self.parts(self.LAZADA), {"returns": -10000, "more_taken": -900})

    def test_two_lists_with_another_refund_for_one_return_refuse_the_month(self):
        """Nobody knows which is right, so neither counts. The order of the files decides nothing."""
        self.lazada_row(self.LAZADA, price=10900, back=-10900)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900)])
        row = self.came_back(self.LAZADA, "SKU-A", platform="Lazada")
        row["Total Refund Amount"] = "SGD 90.00"
        older = str(self.export("older", self.headers["returns"], self.returns))
        row["Total Refund Amount"] = "SGD 100.00"
        newer = str(self.export("newer", self.headers["returns"], self.returns))
        for lists in ((older, newer), (newer, older)):
            self.run_sales(more=["--sitegiant-returns", *lists])
            (missing,) = self.key()["months_missing"]
            self.assertEqual((missing["month"], missing["platform"]), ("2026-11", "Lazada"))
            self.assertIn("different refunds", missing["why"])

    def test_a_return_without_the_day_of_its_order(self):
        """Nobody knows its month. When no other file has the order, every month that it could be of says so."""
        self.came_back("900000000000005", "SKU-A", platform="Lazada", status="REQUEST_CANCEL").update({"Total Refund Amount": "SGD 10.00", "Order Date": ""})
        self.run_sales()
        self.assertEqual(self.finance()["return_list"]["not_given_back"], {"returns": 1, "rows": 1, "each_once": None, "column": None})
        self.came_back("900000000000006", "SKU-A", platform="Lazada", number="R2").update({"Total Refund Amount": "SGD 10.00", "Order Date": ""})
        self.run_sales("given back")
        self.assertEqual([(m["month"], m["platform"]) for m in self.key()["months_missing"]], [("2026-11", "Lazada")])
        self.assertIn("return list", self.key()["months_missing"][0]["why"])

    def test_a_refund_that_is_not_clear_refuses_the_month_and_nothing_else(self):
        """Such a list worked before this key was there, so it must still work."""
        self.lazada_row(self.LAZADA, price=10900, back=-10900)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", [("SKU-A", 1, 5450), ("SKU-B", 1, 5450)])
        for first, second in (("SGD 50.00", "SGD 59.00"), ("SGD 109.00", ""), ("soon", "soon")):
            with self.subTest(first=first, second=second):
                self.returns = [r for r in self.returns if r["COID"] != self.LAZADA]
                for item, amount in (("SKU-A", first), ("SKU-B", second)):
                    self.came_back(self.LAZADA, item, platform="Lazada")["Total Refund Amount"] = amount
                self.run_sales(f"out {first}{second}")
                key = self.key()
                self.assertEqual([m["platform"] for m in key["months"]], ["Shopee"])
                (missing,) = key["months_missing"]
                self.assertEqual((missing["month"], missing["platform"]), ("2026-11", "Lazada"))
                self.assertIn("return list", missing["why"])
                self.assertIn(f"CHECK: 2026-11 Lazada: no steps from finance's two exports, because {missing['why']}", self.stdout)
                self.assertEqual(len(self.net_sales_file()["payment_reports"]["months"]), 2)


class PrivacyTest(FinanceCase):
    """The order export has buyers' names, phones and addresses. The slim copy has not, and only that is read."""

    def setUp(self):
        super().setUp()
        self.bought(self.ORDER, 10900)
        self.fillers()
        self.exported(self.ORDER, 10900, "Shopee")

    def nothing_leaks(self):
        text = self.stdout + self.stderr + "".join(p.read_text(encoding="utf-8-sig") for p in (self.dir / "out").glob("*"))
        for secret in (NAME, PHONE, STREET, NAME.split()[0], "buyer_name"):
            self.assertNotIn(secret, text)

    def test_a_file_with_any_other_column_is_refused(self):
        for column, value in (("buyer_name", NAME), ("buyer_phone", PHONE), ("shipping_address", STREET), ("Total", "10.90")):
            with self.subTest(column):
                rows = [{**row, column: value} for row in self.export_rows]
                self.stops("1 column that is not on the list of the slim copy", more=["--sitegiant-orders", str(self.slim(header=[*SLIM, column], rows=rows))])
                self.nothing_leaks()

    def test_a_file_without_its_first_line_is_refused_and_not_shown(self):
        path = self.slim(header=[NAME, PHONE, STREET], rows=[])
        self.stops("3 columns that are not on the list of the slim copy", more=["--sitegiant-orders", str(path)])
        self.nothing_leaks()

    def test_sitegiants_own_workbook_is_refused(self):
        path = self.export("orders", SLIM, self.export_rows)
        self.stops("not a CSV file", more=["--sitegiant-orders", str(path)])

    def test_text_in_a_column_that_is_not_needed_goes_nowhere(self):
        for row in self.export_rows:
            row.update(product_sku=NAME, isku=PHONE, payment_status=STREET, order_id=NAME)
        self.run_with_orders()
        self.assertEqual(self.finance("Shopee")["starts_from"], "order export")
        self.nothing_leaks()

    def test_text_in_the_wrong_column_is_never_shown(self):
        """A copy whose cells moved by one. The message has the row and the column, not what is in it."""
        for column, value in (("total", NAME), ("product_total", PHONE), ("order_creation_date", STREET), ("marketplace_order_id", NAME), ("marketplace_order_id", PHONE),
                              ("currency", NAME), ("total", ""), ("total", "-1.00"), ("marketplace", "")):
            with self.subTest(column=column, value=value):
                row = {**self.export_rows[-1], column: value}
                self.stops(f"orders-slim.csv row {len(self.export_rows) + 1}: {column}", more=["--sitegiant-orders", str(self.slim(rows=[*self.export_rows[:-1], row]))])
                self.nothing_leaks()

    def test_a_phone_number_under_the_name_of_the_order_number_is_refused(self):
        """A wrong copy can have the buyer's phone in that column. It must reach neither file that is kept."""
        local = "9" + "0" * 6 + "1"
        phones = {"local": local, "with the country": "65" + local, "dialled": "00" + "65" + local, "11 digits abroad": "86" + "138" + local,
                  "14 digits": "00" + "62" + "81" + local, "14 digits, too": "00" + "81" + "90" + local,
                  "14 digits that start as a month does": "86" + "01" + "38" + local, "two in one cell": local + local, "17 digits": "62" + "0812" + "345" + local}
        another_day = "261111" + self.ORDER[6:]
        for platform in ("Shopee", "Lazada"):
            others = {"the other channel's": self.LAZADA, "of another day than its row": another_day, "one character too long": self.ORDER + "7"} if platform == "Shopee" else {"the other channel's": self.ORDER}
            for name, number in {**phones, **others}.items():
                with self.subTest(name, platform=platform):
                    row = {**self.export_rows[-1], "marketplace": f"X-Boundaries {platform}", "marketplace_order_id": f"'{number}"}
                    self.stops(f"row {len(self.export_rows) + 1}: marketplace_order_id is not an order number of {platform}",
                               more=["--sitegiant-orders", str(self.slim(rows=[*self.export_rows[:-1], row]))])
                    self.assertNotIn(number, self.stdout + self.stderr)
                    for kept in (sales.REPORTED_FILE, sales.NET_SALES_FILE):
                        path = self.dir / "out" / kept
                        self.assertFalse(path.exists() and number in path.read_text(encoding="utf-8"), kept)

    def test_an_unknown_status_is_not_passed_on(self):
        self.exported("900000000000005", 1000, status=NAME)
        self.run_with_orders()
        self.assertEqual(self.finance()["orders"]["900000000000005"]["status"], "another status")
        self.assertEqual(self.parts("900000000000005"), {"not_in_report": -1000})
        self.nothing_leaks()

    def test_a_copy_that_is_not_whole_is_refused(self):
        short = [c for c in SLIM if c != "product_status"]
        for name, path in (("a column is missing", self.slim("a.csv", header=short)), ("no orders", self.slim("b.csv", rows=[])),
                           ("there twice", self.slim("c.csv", header=[*SLIM, "total"]))):
            with self.subTest(name):
                self.stops(name, more=["--sitegiant-orders", str(path)])
        cut = self.slim("d.csv")
        cut.write_text(cut.read_text(encoding="utf-8").rstrip()[:-40], encoding="utf-8")
        self.stops("cells", more=["--sitegiant-orders", str(cut)])

    def test_orders_of_other_shops_are_left_out(self):
        self.exported("1234", 99900, "xboundariessg", marketplace="xboundariessg")
        self.run_with_orders()
        self.assertNotIn("1234", self.finance("Shopee")["orders"])

    def test_a_shop_is_read_by_the_channel_in_its_name(self):
        """A shop can be renamed in SiteGiant. Its orders must not be left out without a word."""
        for name in ("X-Boundaries Shopee SG", "SHOPEE X-Boundaries", "XBShopeeSG"):
            with self.subTest(name):
                self.run_with_orders(self.slim(rows=[{**row, "marketplace": name} if row["marketplace"].endswith("Shopee") else row for row in self.export_rows]))
                self.assertEqual((self.finance("Shopee")["starts_from"], self.bridge("Shopee")["orders"]), ("order export", (21800, 11)))

    def test_a_shop_with_both_channels_in_its_name_is_refused(self):
        self.exported("900000000000005", 1000, marketplace="Shopee and Lazada")
        self.stops("marketplace is not a shop of one channel", more=["--sitegiant-orders", str(self.slim())])

    def test_one_order_with_two_totals_is_refused(self):
        self.exported(self.ORDER, 10800, "Shopee")
        self.stops("order ..0001 is there with two different", more=["--sitegiant-orders", str(self.slim())])
        first, second = self.slim("one.csv", rows=self.export_rows[:-1]), self.slim("two.csv", rows=self.export_rows[-1:])
        self.stops("order ..0001 is there with two different", more=["--sitegiant-orders", str(first), str(second)])

    def test_the_same_order_in_two_files_counts_once(self):
        self.run_with_orders(self.slim("one.csv"), self.slim("two.csv"))
        self.assertEqual(self.bridge("Shopee")["orders"], (21800, 11))

    def test_the_option_needs_the_other_sitegiant_files(self):
        with self.assertRaises(SystemExit):
            sales_tests.mm.read_arguments(["--settings", "s", "--out", "o", "--sales-lines", "x", "--autocount-read-on", "2026-12-01", "--statements-to", "2026-12-01",
                                           "--shopee", "x", "--sitegiant-orders", "y"])


class WholeMonthTest(FinanceCase):
    def test_an_export_that_lacks_a_part_of_the_month_is_not_used(self):
        """Its total would be too low, and nobody would see which cancelled orders it lacks."""
        self.fillers(days=range(1, 20, 3))
        self.run_with_orders()
        block = self.finance()
        self.assertEqual((block["starts_from"], block["order_export"]["read"], block["order_export"]["cents"]), ("payment report", False, None))
        self.assertIn("no order for 2026-11-20 to 2026-11-30", block["order_export"]["why"])
        self.assertIsNone(next(s for s in block["steps"] if s["step"] == "cancelled")["cents"])

    def test_it_takes_not_the_place_of_a_whole_one(self):
        self.fillers()
        self.run_with_orders()
        whole = self.finance()
        self.export_rows, self.export_number = [], 3
        self.fillers(days=[30])
        self.run_with_orders(previous="out", out="next")
        self.assertEqual(self.finance()["order_export"], whole["order_export"])
        self.assertIn("CHECK: the order export of 2026-11 Lazada has no order for 2026-11-01 to 2026-11-29: the one of an earlier run counts", self.stdout)


class LaterRunTest(FinanceCase):
    """A run reads three months. What it needs of an older one is kept, the order export too."""

    def setUp(self):
        super().setUp()
        self.months, self.read_on = ["2026-09", "2026-10", "2026-11"], "2027-01-30"
        self.lazada_row("900000000000009", day="2026-09-10", price=10900, back=-10900)
        self.invoice("Lazada", "900000000000009", "IV-9", "2026-09-10", [("SKU-A", 1, 10900)])
        self.came_back("900000000000009", "SKU-A", platform="Lazada", day="2026-10-01").update({"Total Refund Amount": "SGD 109.00", "Order Date": "2026-09-10 10:00:00"})
        self.fillers(month="2026-09")
        self.exported("900000000000009", 10900, day="2026-09-10")
        self.exported("900000000000008", 5000, day="2026-09-11", status="Cancelled")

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

    def test_an_older_month_stays(self):
        self.run_with_orders()
        before = self.finance(month="2026-09")
        self.assertEqual(self.bridge(month="2026-09")["cancelled"], (-5000, 1))
        self.later_run()
        self.assertEqual(self.finance(month="2026-09"), before)
        self.assertIn("From finance's two exports to our net sales: 2026-10 Shopee", self.stdout)  # the months that this run read

    def test_the_price_of_the_returned_goods_is_remembered(self):
        """Without it, an older month's "more taken back" would turn into "not explained" in the next run."""
        self.returns[-1]["Total Refund Amount"] = "SGD 100.00"
        self.run_with_orders()
        self.assertEqual(self.finance(month="2026-09")["orders"]["900000000000009"]["parts"], {"returns": -10000, "more_taken": -900})
        self.later_run()
        self.assertEqual(self.finance(month="2026-09")["orders"]["900000000000009"]["parts"], {"returns": -10000, "more_taken": -900})

    def test_the_export_is_remembered_when_its_month_is_read_again(self):
        self.run_with_orders()
        before = self.finance(month="2026-09")
        self.export_number = 3
        self.run_sales("again", previous="out")
        self.assertEqual(self.finance(month="2026-09"), before)

    def test_the_export_can_come_after_its_month_was_read(self):
        self.run_sales()
        self.assertIsNone(self.bridge(month="2026-09")["cancelled"][0])
        self.later_run(more=["--sitegiant-orders", str(self.slim())])
        self.assertEqual(self.bridge(month="2026-09")["cancelled"], (-5000, 1))
        self.assertIn("From finance's two exports to our net sales: 2026-09 Shopee, 2026-09 Lazada, 2026-10 Shopee (without", self.stdout)  # and what it was given

    def test_a_month_that_an_older_tool_read_is_named(self):
        self.run_sales()
        self.kept(lambda raw: raw.pop("finance_exports"))
        self.later_run()
        self.assertEqual([(m["month"], m["platform"]) for m in self.key()["months_missing"]], [("2026-09", "Shopee"), ("2026-09", "Lazada")])
        self.assertIn("older version", self.key()["months_missing"][0]["why"])
        self.kept(lambda raw: raw.pop("payment_reports"))
        self.run_sales("without both", previous="out", month="2026-12")
        self.assertEqual({m["month"] for m in self.key()["months_missing"]}, {"2026-09"})

    def test_an_export_of_a_month_that_no_run_read_is_named(self):
        """It is not kept, so nobody may think that it was."""
        self.exported("900000000000007", 5000, day="2026-07-11")
        self.run_with_orders()
        self.assertIn("CHECK: the order export has orders of 2026-07 Lazada, and no run with this tool read that month: they are not kept", self.stdout)

    def test_what_was_kept_is_checked(self):
        self.run_with_orders()
        path = self.dir / "out" / "reported.json"
        good = path.read_bytes()
        month = lambda raw: raw["finance_exports"]["2026-09"]["Lazada"]  # noqa: E731
        first = lambda raw, part: next(iter(month(raw)[part].values()))  # noqa: E731
        for name, change in (("a total as text", lambda raw: first(raw, "orders").__setitem__(2, "1")), ("a day", lambda raw: first(raw, "orders").__setitem__(0, "soon")),
                             ("too short", lambda raw: first(raw, "orders").pop()), ("a refund as text", lambda raw: first(raw, "returns")[0][2].__setitem__(0, "1")),
                             ("more rows given back than there are", lambda raw: first(raw, "returns")[0].__setitem__(1, 2)),
                             ("a price as text", lambda raw: month(raw)["goods_back"].update({"900000000000009": "1"})),
                             ("no returns", lambda raw: month(raw).pop("returns")), ("a list", lambda raw: raw.update(finance_exports=[])),
                             ("no such month", lambda raw: raw["finance_exports"].update({"2026-08": raw["finance_exports"]["2026-09"]}))):
            with self.subTest(name):
                path.write_bytes(good)
                self.kept(change)
                self.later_run(expect=2)
                self.assertIn("reported.json of the last run cannot be read", self.stderr)


class RestOfTheFileTest(FinanceCase):
    def test_a_month_that_does_not_add_up_is_refused_and_nothing_else(self):
        """No file can do that. This is what happens when the tool itself has a mistake: here each of three."""
        order, listed = fe.FinanceMonth._order, fe.FinanceMonth._list_total

        def less(self, number):
            found = order(self, number)
            return {**found, "parts": {**found["parts"], "shipping": -1}}

        def another_total(self, number):
            found = order(self, number)
            return {**found, "total": found["total"] + 1, "parts": {**found["parts"], "shipping": -1}}

        def another_list(self, kind):
            return {**listed(self, kind), "each_once": 1}

        self.run_sales("good")
        good = self.net_sales_file()
        for name, wrong in (("_order", less), ("_order", another_total), ("_list_total", another_list)):
            with self.subTest(wrong.__name__), mock.patch.object(fe.FinanceMonth, name, wrong):
                self.run_sales(wrong.__name__)
                now = self.net_sales_file()
                self.assertEqual([(m["month"], m["platform"]) for m in now["finance_exports"]["months_missing"]], [("2026-11", "Shopee"), ("2026-11", "Lazada")])
                self.assertIn("CHECK: 2026-11 Shopee: no steps from finance's two exports, because the steps", self.stdout)
                self.assertEqual({**now, "finance_exports": None}, {**good, "finance_exports": None})

    def test_it_is_what_it_was(self):
        """With the order export and without it, every other key and every other file is the same byte for byte."""
        self.lazada_row(self.LAZADA, price=10900)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900)])
        self.fillers()
        self.exported("900000000000004", 4000, status="Cancelled")
        self.run_sales("without")
        self.run_with_orders()
        texts = [(self.dir / out / sales.NET_SALES_FILE).read_bytes().decode("utf-8").partition(',\n "finance_exports": ') for out in ("without", "out")]
        self.assertEqual(texts[0][0], texts[1][0])
        self.assertNotEqual(texts[0][2], texts[1][2])
        self.assertEqual([line.count("\n") for *_, line in texts], [2, 2])  # one line, the last one
        for path in (self.dir / "without").glob("*.csv"):
            self.assertEqual(path.read_bytes(), (self.dir / "out" / path.name).read_bytes(), path.name)

    def test_the_screen_has_counts_only(self):
        self.bought(self.ORDER, 10900, total=11111)
        self.run_sales()
        self.assertIn("From finance's two exports to our net sales: 2026-11 Shopee (without its order export), 2026-11 Lazada (without its order export)", self.stdout)
        self.assertNotIn(self.ORDER[-4:], self.stdout)
        self.assertNotIn("111.11", self.stdout)


if __name__ == "__main__":
    unittest.main()
