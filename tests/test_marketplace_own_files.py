"""Offline tests for the month that comes from Shopee's and Lazada's own files (marketplace_own_files.py, #520 row 235).

Every order number, item code, cost and price here is made up. The tests run the real monthly command over files with the shape of the
real ones: August from Shopee's income file and Lazada's income report, November from SiteGiant's reports. What comes out is read by the
Hub's own code (Node) and by the sales emails' reader, so a missing Node fails them.
"""

import csv
import json
import subprocess
import sys
import unittest
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_order_sales as mos  # noqa: E402
import marketplace_own_files as own  # noqa: E402
import marketplace_statements as ms  # noqa: E402
import marketplace_weekly as mw  # noqa: E402
import test_marketplace_items as items_tests  # noqa: E402
import test_marketplace_match as base  # noqa: E402

AUGUST, SHOPEE, LAZADA = "2026-08", "Shopee", "Lazada"
SALE_NAMES = {"Item Price Credit", "Reversal Item Price", "Promotional Charges Vouchers", "Reversal Promotional Charges Vouchers",
              "Seller Virtual Credit - Co-fund Voucher", "Seller Virtual Credit-LazCoins Discount Rebate"}
HUB = r"""
const M = require(process.argv[1] + '/hub/hub_marketplace.js'), P = require(process.argv[1] + '/hub/hub_payments.js'), E = require(process.argv[1] + '/hub/hub_exports.js');
const net = JSON.parse(require('fs').readFileSync(0, 'utf8')), data = M.parse(net), read = M.items(net, data), pay = P.read(net, data), out = E.read(net, data);
process.stdout.write(JSON.stringify({ why: read.why, detail: read.detail, months: read.block && read.block.months,
  orders: read.block && read.block.orders.map((o) => ({ number: o.number, platform: o.platform, day: o.day, source: o.source, net: o.lines.reduce((n, l) => n + l.net, 0) })),
  payments: pay.why ? { why: pay.why, detail: pay.detail } : pay.data.missing, exports: out.why ? { why: out.why, detail: out.detail } : out.data.missing }));
"""


def hub(net):
    done = subprocess.run(["node", "-e", HUB, str(REPO / "dashboards")], input=json.dumps(net), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if done.returncode:
        raise AssertionError("node failed: " + done.stderr[-2000:])
    return json.loads(done.stdout)


class OwnFilesCase(items_tests.ItemsCase):
    """August: an order every third day on each platform, and the named ones below. November: SiteGiant's."""

    WHOLE, LATER, LATE_PAID = "2608FAKEWHOLE1", "2608FAKELATER1", "2608FAKEPAID01"
    PART, CO_FUND, NOT_BOOKED = "700000000001", "700000000002", "700000000003"

    def setUp(self):
        super().setUp()
        self.period = ("2026-07-16", "2027-01-15")
        self.settings["own_files"] = {"month": AUGUST, SHOPEE: [str(self.dir / "shopee.xlsx")], LAZADA: [str(self.dir / "lazada.csv")]}
        day = date(2026, 8, 1)
        while day.month == 8:
            self.on_shopee(f"2608FAKES{day:%m%d}", f"{day}", price=1090, commission=-109)
            self.on_lazada(f"7100000{day:%m%d}", f"{day}", [("1", "SKU-F", 1090)])
            day += timedelta(days=3)
        self.on_shopee(self.WHOLE, "2026-08-12", price=10900, refund=-10900)
        self.on_shopee(self.LATER, "2026-08-13", price=21800, voucher=-1800, commission=-2000)
        self.adjust(self.LATER, -9000, day="2026-09-10")     # half of the 180.00 that was paid out
        self.on_shopee(self.LATE_PAID, "2026-08-31", paid="2026-09-28", price=5450, commission=-450)
        self.on_lazada(self.PART, "2026-08-14", [("1", "SKU-A", 10900), ("2", "SKU-B", 5450)])
        self.lazada_return(self.PART, "2", "SKU-B", 5450, day="10 Sep 2026")
        self.on_lazada(self.CO_FUND, "2026-08-15", [("1", "SKU-A", 10900)])
        self.lazada_line(self.CO_FUND, "Seller Virtual Credit - Co-fund Voucher", 545, day="20 Aug 2026", created="15 Aug 2026")
        self.on_lazada(self.NOT_BOOKED, "2026-08-16", [("1", "SKU-A", 10900)], booked=False)
        self.lazada_return(self.NOT_BOOKED, "1", "SKU-A", 10900, day="12 Sep 2026")
        self.lazada_days(last="2026-10-31")

    # --- an order on both sides: in the platform's file and on an AutoCount invoice
    def on_shopee(self, order, day, paid=None, booked=True, **amounts):
        self.shopee_order(order, created=day, paid=paid or f"{date.fromisoformat(day) + timedelta(days=5)}", **amounts)
        if booked:
            self.invoice(SHOPEE, order, f"IV-{order}", day, [("SKU-F", 1, amounts["price"] + amounts.get("voucher", 0))], [("ZF005", amounts["commission"])] if "commission" in amounts else ())

    def on_lazada(self, order, day, units, booked=True):
        text = f"{date.fromisoformat(day):%d %b %Y}"
        for line, sku, price in units:
            for fee, cents in self.unit_lines(price).items():
                self.lazada_line(order, fee, cents, line, sku, day=text, created=text)
        if booked:
            price = sum(price for *_, price in units)
            self.invoice(LAZADA, order, f"IV-{order}", day, [(sku, 1, price) for _, sku, price in units], [("ZF003", -(price // 20))])
            self.sale_row(LAZADA, order, f"IV-{order}", day, "discount", "ZD003", 1, base.ex(-(price // 10)))

    # --- what was written
    def month(self, platform, month=AUGUST):
        return next(m for m in self.net_sales()["months"] if (m["month"], m["platform"]) == (month, platform))

    def without_august(self):
        """Everything in the file that is not August."""
        data = self.net_sales()
        for part in (data, data["sitegiant"], *(data[key] for key in ("payment_reports", "finance_exports"))):
            part["months"] = [m for m in part["months"] if m["month"] != AUGUST]
            if "months_missing" in part:
                part["months_missing"] = [m for m in part["months_missing"] if m["month"] != AUGUST]
        return data


class TheMonthIsItsFiles(OwnFilesCase):
    def by_hand(self):
        """The two files added up here, without the module: {platform: {what: cents with GST}}."""
        shopee, lazada = defaultdict(int), defaultdict(int)
        at = {name: base.SHOPEE_HEADER.index(name) for name in ("Product Price", "Refund Amount", "Voucher Sponsored by Seller", "Commission fee (Incl. GST)")}
        for row in self.shopee:
            for name, i in at.items():
                shopee[name] += round(float(row[i]) * 100)
        for row in self.lazada:
            if row[10]:
                lazada["sale" if row[3] in SALE_NAMES else "fees"] += ms.to_cents(row[4], "")
                # An order that AutoCount does not have has no item to show a return on. It all came back, so it adds nothing to the sale.
                lazada["back"] += ms.to_cents(row[4], "") if row[3].startswith("Reversal") and row[3] in SALE_NAMES and row[10] != self.NOT_BOOKED else 0
        # Shopee took back half of what it paid out for one order, so half of its sale and half of its fees are gone.
        return {SHOPEE: {"sale": sum(shopee[n] for n in at) - shopee["Commission fee (Incl. GST)"] - 10000, "fees": -shopee["Commission fee (Incl. GST)"] - 1000,
                         "back": shopee["Refund Amount"] - 10000}, LAZADA: {**lazada, "fees": -lazada["fees"]}}

    def test_sales_returns_and_fees_are_the_two_files_to_the_cent(self):
        self.run_items()
        for platform, want in self.by_hand().items():
            orders = self.orders(AUGUST, platform)
            lines = [i for o in orders.values() for i in o["items"].values()]
            self.assertEqual(sum(o["net_sale"] for o in orders.values()), want["sale"], platform)
            self.assertEqual(sum(i["returns"] for i in lines), want["back"], platform)
            self.assertEqual(sum(i[fee] for i in lines for fee in items_tests.FEES), want["fees"], platform)
            self.assertEqual(self.month(platform)["figure"], [round(want["sale"] * 100 / 109), "Confirmed", 0], platform)

    def test_each_platform_names_its_file_and_sitegiants_months_name_none(self):
        self.run_items()
        self.assertEqual({(m["month"], m["platform"]): m.get("source") for m in self.net_sales()["months"]}, {
            (AUGUST, SHOPEE): "Shopee's income file", (AUGUST, LAZADA): "Lazada's income report", ("2026-11", SHOPEE): None, ("2026-11", LAZADA): None})
        self.assertIn("2026-08 Shopee: from Shopee's income file, 14 orders, Confirmed", self.stdout)

    def test_a_returned_item_takes_its_cost_out_only_when_it_is_back(self):
        self.costs = {"SKU-A": 4000, "SKU-B": 2000}
        self.run_items()
        self.assertEqual({c: (i["units"], i["back"], i["back_in_stock"]) for c, i in self.orders(AUGUST, LAZADA)[self.PART]["items"].items()},
                         {"SKU-A": (1, 0, 0), "SKU-B": (1, 1, 0)})
        self.receive("SKU-B", "2026-09-15")
        self.run_items(out="again")
        back = self.orders(AUGUST, LAZADA)[self.PART]["items"]["SKU-B"]
        self.assertEqual((back["back"], back["back_in_stock"], back["cost"]), (1, 1, 0))

    def test_an_order_paid_out_in_september_counts_once_in_the_month_it_was_placed(self):
        self.run_items()
        read = hub(self.net_sales())
        self.assertEqual([(o["day"], o["source"]) for o in read["orders"] if o["number"] == self.LATE_PAID], [("2026-08-31", "Shopee's income file")])

    def test_an_order_that_sitegiants_months_have_stays_there(self):
        self.shopee_sold(self.ORDER, 10900)
        self.shopee_order(self.ORDER, created="2026-08-20", price=10900)     # the platform's file has another day for it
        self.run_items()
        self.assertNotIn(self.ORDER, self.orders(AUGUST))
        self.assertIn(self.ORDER, self.orders("2026-11"))
        self.assertEqual([o["day"][:7] for o in hub(self.net_sales())["orders"] if o["number"] == self.ORDER], ["2026-11"])

    def test_lazadas_part_of_a_voucher_is_the_reason_and_an_unknown_difference_keeps_the_month_open(self):
        self.run_items()
        self.assertIn("1  Lazada's part of a discount is not in AutoCount", self.stdout)
        self.sale_row(LAZADA, self.CO_FUND, f"IV-{self.CO_FUND}", "2026-08-15", "discount", "ZD003", 1, "-1.23")
        self.run_items(out="again")
        self.assertEqual(self.month(LAZADA)["figure"][1:], ["Provisional", 0])
        self.assertEqual([o[5] for o in self.month(LAZADA)["orders"] if o[0] == self.CO_FUND], ["no reason found"])


class WhatCameBack(OwnFilesCase):
    """Which item a refund of Shopee is for, when it came back, and what the order says of it."""

    HANDLING = "2026-10-16"      # Shopee books its fee for looking at a return weeks after the refund

    def sold(self, order, *rows, invoice, **amounts):
        """An order with a row for each product, as Shopee's file has them below it: (price, refund, voucher). `invoice`: (item, units, cents of all)."""
        total = [sum(row[i] for row in rows) for i in range(3)]
        row = self.shopee_order(order, created="2026-08-10", paid="2026-08-20", price=total[0], refund=total[1], voucher=total[2], **amounts)
        for cells in rows:
            product = [row[0], "Sku", *row[2:4], "1", "Made-up product", *row[6:10], *[0.0] * len(base.SHOPEE_AMOUNTS), *row[-2:]]
            for name, cents in zip(("Product Price", "Refund Amount", "Voucher Sponsored by Seller"), cells):
                product[10 + base.SHOPEE_AMOUNTS.index(name)] = cents / 100
            self.shopee.append(product)
        self.invoice(SHOPEE, order, f"IV-{order}", "2026-08-10", invoice)
        for code, cents in (("ZB002", total[0] - sum(cents for *_, cents in invoice)), ("ZD001", total[2])):      # a bundle, and our voucher
            if cents < 0:
                self.sale_row(SHOPEE, order, f"IV-{order}", "2026-08-10", "discount", code, 1, base.ex(cents))

    def handling_fee(self, order):
        self.adjust(order, -447, kind=ms.ADJUSTMENT_WITH_REASON, reason=base.HANDLING, day=self.HANDLING)

    def back(self, order):
        return {code: item["back"] for code, item in self.orders(AUGUST)[order]["items"].items()}

    def test_the_day_of_the_return_is_the_day_of_the_refund_and_never_of_a_fee(self):
        self.costs = dict.fromkeys(("SKU-P", "SKU-L", "SKU-N"), 4000)
        in_payout, later, never = "2608FAKEBACK01", "2608FAKEBACK02", "2608FAKEBACK03"
        self.sold(in_payout, (10900, -10900, 0), invoice=[("SKU-P", 1, 10900)])
        self.sold(later, (10900, 0, 0), invoice=[("SKU-L", 1, 10900)])
        self.adjust(later, -10900, day="2026-08-25")
        self.sold(never, (10900, -10900, 0), invoice=[("SKU-N", 1, 10900)])
        for order in (in_payout, later, never):
            self.handling_fee(order)
        self.receive("SKU-P", "2026-08-22")
        self.receive("SKU-L", "2026-08-29")
        self.receive("SKU-N", "2026-10-30")      # near the fee, but more than 60 days after the refund: another order's
        self.run_items()
        got = {order: [(i["back"], i["back_in_stock"], i["cost"]) for i in self.orders(AUGUST)[order]["items"].values()] for order in (in_payout, later, never)}
        self.assertEqual(got, {in_payout: [(1, 1, 0)], later: [(1, 1, 0)], never: [(1, 0, 4000)]})

    def test_a_refund_in_the_payout_goes_to_the_product_that_the_file_names(self):
        cases = {
            "one of two items": ([(10900, 0, 0), (5450, -5450, 0)], [("SKU-A", 1, 10900), ("SKU-B", 1, 5450)], {"SKU-A": 0, "SKU-B": 1}),
            "two of three": ([(10900, 0, 0), (5450, -5450, 0), (3270, -3270, 0)], [("SKU-A", 1, 10900), ("SKU-B", 1, 5450), ("SKU-C", 1, 3270)],
                             {"SKU-A": 0, "SKU-B": 1, "SKU-C": 1}),
            "each less another part of a bundle": ([(9810, 0, 0), (6213, -6213, 0)], [("SKU-A", 1, 10900), ("SKU-B", 1, 6540)], {"SKU-A": 0, "SKU-B": 1}),
            "one of two units": ([(9810, -4905, 0), (20000, 0, 0)], [("SKU-A", 2, 10900), ("SKU-B", 1, 20000)], {"SKU-A": 1, "SKU-B": 0}),
            "one of two units, nothing else": ([(10900, -5450, 0)], [("SKU-A", 2, 10900)], {"SKU-A": 1}),
            "a row for each unit": ([(5450, -5450, 0), (5450, 0, 0), (20000, 0, 0)], [("SKU-A", 2, 10900), ("SKU-B", 1, 20000)], {"SKU-A": 1, "SKU-B": 0}),
            "a gift beside it": ([(10900, 0, 0), (5450, -5450, 0), (0, 0, 0)], [("SKU-A", 1, 10900), ("SKU-B", 1, 5450), ("GIFT", 1, 0)],
                                 {"SKU-A": 0, "SKU-B": 1, "GIFT": 0})}
        for i, (rows, invoice, _) in enumerate(cases.values()):
            self.sold(f"2608FAKENAMED{i}", *rows, invoice=invoice)
        self.run_items()
        for i, (name, (rows, _, want)) in enumerate(cases.items()):
            with self.subTest(name):
                order = self.orders(AUGUST)[f"2608FAKENAMED{i}"]
                self.assertEqual(self.back(order["number"]), want)
                self.assertNotIn("not known", order["note"])
                refund = {code: item["returns"] for code, item in order["items"].items() if item["returns"] < -3}       # rounding is no refund
                self.assertEqual((sum(item["returns"] for item in order["items"].values()), set(refund)), (sum(row[1] for row in rows), {code for code, units in want.items() if units}))

    def test_an_item_stays_not_known_when_more_than_one_fits_or_none(self):
        both = [("SKU-A", 1, 10900), ("SKU-B", 1, 5450)]
        cases = {
            "two items at one price": ([(10900, 0, 0), (10900, -10900, 0)], [("SKU-A", 1, 10900), ("SKU-B", 1, 10900)]),
            "two prices that a bundle makes the same": ([(9000, 0, 0), (9000, -9000, 0)], [("SKU-A", 1, 10000), ("SKU-B", 1, 9000)]),
            "the products are not in the file": ([], both),
            "a price that the invoice does not have": ([(10900, 0, 0), (4000, -4000, 0)], both),
            "most of one unit": ([(10900, 0, 0), (5450, -4000, 0)], both)}
        for i, (rows, invoice) in enumerate(cases.values()):
            order = f"2608FAKEOPEN{i}"
            if rows:
                self.sold(order, *rows, invoice=invoice)
            else:
                self.shopee_order(order, created="2026-08-10", paid="2026-08-20", price=16350, refund=-5450)
                self.invoice(SHOPEE, order, f"IV-{order}", "2026-08-10", invoice)
        self.run_items()
        for i, name in enumerate(cases):
            with self.subTest(name):
                self.assertEqual(self.back(f"2608FAKEOPEN{i}"), {"SKU-A": 0, "SKU-B": 0})
                self.assertIn("The returned item is not known", self.orders(AUGUST)[f"2608FAKEOPEN{i}"]["note"])

    def test_money_back_on_a_single_item_is_no_return(self):
        self.sold("2608FAKEMONEY1", (10900, -2000, 0), invoice=[("SKU-A", 1, 10900)])
        self.run_items()
        self.assertEqual(self.back("2608FAKEMONEY1"), {"SKU-A": 0})

    def test_a_later_refund_goes_to_the_only_goods_whose_price_it_fits(self):
        """Shopee takes back the sale of the goods less its fees, and up to 10.00 for the parcel."""
        fits, two_fit, part = "2608FAKEFITS01", "2608FAKEFITS02", "2608FAKEFITS03"
        self.sold(fits, (8000, 0, -1600), (5000, 0, -1000), invoice=[("SKU-A", 1, 8000), ("SKU-B", 2, 5000)], commission=-2080)
        self.adjust(fits, -5400, day="2026-08-25")           # 64.00 less 20% is 51.20; both socks are 32.00, one is 16.00
        self.sold(two_fit, (8000, 0, 0), (7500, 0, 0), invoice=[("SKU-A", 1, 8000), ("SKU-B", 1, 7500)], commission=-3100)
        self.adjust(two_fit, -6500, day="2026-08-25")        # 64.00 and 60.00 less the fees
        self.sold(part, (8000, 0, 0), (2000, 0, 0), invoice=[("SKU-A", 1, 8000), ("SKU-B", 1, 2000)], commission=-1000, ship=-500)
        self.adjust(part, -1700, kind=ms.ADJUSTMENT_WITH_REASON, reason=base.DEDUCTION, day="2026-08-25")      # a fifth of the 85.00 that was paid out
        self.run_items()
        self.assertEqual([self.back(order) for order in (fits, two_fit, part)], [{"SKU-A": 1, "SKU-B": 0}, {"SKU-A": 0, "SKU-B": 0}, {"SKU-A": 0, "SKU-B": 1}])
        self.assertIn("The returned item is not known", self.orders(AUGUST)[two_fit]["note"])

    def test_an_order_in_two_files_has_its_products_once(self):
        self.sold("2608FAKETWICE1", (5450, -5450, 0), (5450, 0, 0), (20000, 0, 0), invoice=[("SKU-A", 2, 10900), ("SKU-B", 1, 20000)])
        self.settings["own_files"][SHOPEE].append(str(self.dir / "later.xlsx"))
        self.income_workbook(self.dir / "later.xlsx")
        self.run_items()
        self.assertEqual(self.back("2608FAKETWICE1"), {"SKU-A": 1, "SKU-B": 0})

    def test_the_order_says_that_its_refund_came_after_the_payout(self):
        whole, guess = "2608FAKEWHOLE2", "2608FAKEGUESS1"
        self.sold(whole, (10900, 0, 0), invoice=[("SKU-A", 1, 10900)])
        self.adjust(whole, -10900, day="2026-08-25")
        self.sold(guess, (10900, 0, 0), (5450, 0, 0), invoice=[("SKU-A", 1, 10900), ("SKU-B", 1, 5450)], commission=-1635)
        self.adjust(guess, -7000, day="2026-08-25")          # less its fees the first item is 98.10, the other 49.05
        self.run_items()
        orders = self.orders(AUGUST)
        said = "Shopee took this refund back after the payout"
        self.assertEqual(orders[whole]["note"], said)
        for order in (guess, self.LATER):                    # half of a single jacket is no goods either
            self.assertTrue(orders[order]["note"].startswith(said + "; the amount is an estimate, because "), orders[order]["note"])
        self.assertEqual(orders[self.WHOLE]["note"], "", "its refund is in the payout")

    def test_a_sale_that_came_back_whole_and_autocount_never_had_reads_as_that(self):
        both, units = "700000000004", [("1", "SKU-A", 10900), ("2", "SKU-B", 5450)]
        self.on_lazada(both, "2026-08-17", units, booked=False)
        for line, sku, price in units:
            self.lazada_return(both, line, sku, price, day="12 Sep 2026")
        self.run_items()
        months = {(m["month"], m["platform"]): m for m in self.block()["months"]}

        def sale(order):
            return sum(ms.to_cents(row[4], "") for row in self.lazada if row[10] == order and row[3] in SALE_NAMES and not row[3].startswith("Reversal"))
        self.assertEqual(months[AUGUST, LAZADA]["without_item"], [[self.NOT_BOOKED, 1, sale(self.NOT_BOOKED)], [both, 2, sale(both)]])
        self.assertEqual([m for m in months if "without_item" in months[m]], [(AUGUST, LAZADA)])
        note = self.orders(AUGUST, LAZADA)[self.NOT_BOOKED]["note"]
        self.assertEqual(note, "AutoCount never had this order, so what was sold and came back is on no item")
        read = hub(self.net_sales())
        self.assertEqual((read["why"], read["detail"]), ("", ""))


class NoOtherMonthMoves(OwnFilesCase):
    def test_everything_but_august_is_the_same_with_and_without_it(self):
        self.shopee_sold(self.ORDER, 10900, refund=-10900)
        self.payments[SHOPEE][-1]["Seller Return Refund (SGD)"] = "-109.00"
        self.lazada_row(self.LAZADA, price=10900, back=-10900)
        self.invoice(LAZADA, self.LAZADA, "IV-1", "2026-11-10", [("SKU-B", 1, 10900)])
        self.came_back(self.LAZADA, "SKU-B", platform=LAZADA)
        self.receive("SKU-B", "2027-01-05")      # one unit seen back: SiteGiant's order of November gets it, whatever August asks for
        self.run_items()
        with_it, kept = self.without_august(), (self.out / "reported.json").read_bytes()
        self.assertEqual(self.orders(AUGUST, LAZADA)[self.PART]["items"]["SKU-B"]["back_in_stock"], 0)
        del self.settings["own_files"]
        self.run_items(out="plain")
        self.assertEqual(self.net_sales(), with_it)
        self.assertEqual((self.out / "reported.json").read_bytes(), kept, "the months the next run starts from")

    def test_the_setting_can_go_again(self):
        """The weekly job refuses to take a Confirmed figure off the Hub. A month from the platforms' own files is none of its own."""
        self.run_items()
        before = mw.NetSales((self.out / items_tests.NET_SALES).read_bytes()).confirmed
        del self.settings["own_files"]
        self.run_items(out="plain")
        self.assertEqual(mw.NetSales((self.out / items_tests.NET_SALES).read_bytes()).confirmed, before)
        self.assertTrue(before)


class ReadByTheHubAndTheEmails(OwnFilesCase):
    def test_both_take_the_month_from_its_files(self):
        self.run_items()
        net = self.net_sales()
        read, block = hub(net), mos.read(net)
        self.assertEqual((read["why"], read["detail"]), ("", ""))
        self.assertEqual({(m["month"], m["platform"]): m["source"] for m in read["months"]}, {
            (AUGUST, SHOPEE): "Shopee's income file", (AUGUST, LAZADA): "Lazada's income report", ("2026-11", SHOPEE): "", ("2026-11", LAZADA): ""})
        theirs = {(o["platform"], o["number"]): (o["source"], o["net"]) for o in read["orders"]}
        self.assertEqual({(o.platform, o.number): (o.source, sum(c for _, c in o.items)) for o in block.orders}, theirs)
        for platform in (SHOPEE, LAZADA):
            self.assertEqual(sum(o["net"] for o in read["orders"] if (o["platform"], o["day"][:7]) == (platform, AUGUST)), self.month(platform)["figure"][0])

    def test_the_pages_of_sitegiants_reports_say_why_they_do_not_have_it(self):
        self.run_items()
        read = hub(self.net_sales())
        for page in ("payments", "exports"):
            self.assertEqual({(m["month"], m["platform"]): m["why"] for m in read[page]}, {
                (AUGUST, platform): f"SiteGiant does not have this month: its figures come from {source}" for platform, source in own.SOURCES.items()}, page)

    def test_an_order_that_only_autocount_has_is_not_nothing(self):
        """It is named as not in the file and keeps the month open; the Hub counts it from AutoCount."""
        self.invoice(SHOPEE, "2608FAKEALONE1", "IV-ALONE", "2026-08-20", [("SKU-A", 1, 10900)])
        self.run_items()
        month = self.month(SHOPEE)
        self.assertEqual([o[3:] for o in month["orders"] if o[0] == "2608FAKEALONE1"], [["Provisional", 0, "not in Shopee's income file"]])
        self.assertEqual((month["figure"][1], month["open"]), ("Provisional", 1))
        read = hub(self.net_sales())
        self.assertEqual((read["why"], read["detail"]), ("", ""))
        self.assertNotIn("2608FAKEALONE1", [o["number"] for o in read["orders"]])


class WhatStopsTheRun(OwnFilesCase):
    def stop(self, text, **options):
        self.run_items(expect=2, **options)
        self.assertIn(text, self.stderr)
        self.assertFalse((self.dir / "out").exists())

    def test_a_file_that_is_not_there(self):
        self.settings["own_files"][LAZADA] = [str(self.dir / "gone.csv")]
        self.stop("gone.csv")

    def test_a_file_that_lacks_a_part_of_the_month(self):
        self.period = ("2026-08-05", "2027-01-15")
        self.stop("Shopee's income file has no line for 2026-08-01 to 2026-08-04, so it does not hold the whole of 2026-08")

    def test_a_file_that_ends_and_goes_on_later(self):
        """A return can stand in the weeks between."""
        self.lazada = [row for row in self.lazada if not date(2026, 9, 15) < datetime.strptime(row[2], "%d %b %Y").date() < date(2026, 9, 25)]
        self.stop("Lazada's income report has no line for")
        self.assertIn("so a refund of 2026-08 can be missing", self.stderr)

    def test_a_month_with_no_orders_for_a_week(self):
        self.shopee = [row for row in self.shopee if not "2026-08-14" < row[6] < "2026-08-31"]
        self.stop("Shopee's income file has no order for")

    def test_an_amount_that_no_such_month_ever_had(self):
        row = self.shopee_order("2608FAKEADS001", created="2026-08-20", price=1090)
        row[10 + base.SHOPEE_AMOUNTS.index("Ads Escrow Top Up Fee")] = -1.0
        row[10 + base.SHOPEE_AMOUNTS.index("Total Released Amount (S$)")] = 9.9
        self.stop("Ads Escrow Top Up Fee holds money")

    def test_a_month_that_sitegiant_has(self):
        self.settings["own_files"]["month"] = "2026-11"
        self.stop("SiteGiant's figures have 2026-11")

    def test_a_month_before_autocounts_full_orders(self):
        self.settings["own_files"]["month"] = "2026-07"
        self.stop("AutoCount holds full orders from 2026-08-01 only")

    def test_a_setting_that_is_not_whole(self):
        for change in ({"month": AUGUST}, {"month": "August", SHOPEE: ["a"], LAZADA: ["b"]}, {"month": AUGUST, SHOPEE: [], LAZADA: ["b"]}, {"month": AUGUST, SHOPEE: "a", LAZADA: ["b"]}):
            with self.subTest(change):
                self.settings["own_files"] = change
                self.stop("settings")


if __name__ == "__main__":
    unittest.main()
