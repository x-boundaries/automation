"""Offline tests for the margin per item from SiteGiant's figures (marketplace_items.py, #520 rows 1 and 96).

Every order number, item code, cost and price here is made up. Unless it says otherwise, a test runs the real monthly
command over files that have the shape of the real ones, and reads the key `sitegiant` of what it wrote.
"""

import csv
import gzip
import json
import random
import sys
import unittest
from datetime import date
from fractions import Fraction
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_items as items  # noqa: E402
import marketplace_statements as ms  # noqa: E402
import test_marketplace_match as base  # noqa: E402
import test_marketplace_sales as sales_tests  # noqa: E402
import test_marketplace_shopee_files as own_tests  # noqa: E402

NET_SALES = "marketplace_net_sales.json"
FEES = ("commission", "payment", "programme", "shipping", "other", "affiliate")
ORDER_COLUMNS = ["number", "day", "payout", "net_sale", "not_in_payout", "note", "split", "items"]
ITEM_COLUMNS = ["code", "units", "back", "back_in_stock", "price", "discounts", "returns", "commission", "payment", "programme",
                "shipping", "other", "affiliate", "cost"]
AB = (("SKU-A", 1, 10900), ("SKU-B", 1, 10900))


def feed_of(sales, costs, read_on):
    """AutoCount's nightly margin feed for those sales lines. `costs`: cents of one unit by item; 30.00 when it is not there."""
    months = {}
    for day, doc_type, doc, _, number, channel, platform, _, _, code, name, kind, qty, subtotal, *_ in sales:
        order = months.setdefault(day[:7], {}).setdefault((platform, number), {
            "channel": channel, "order_id": "1", "mp_order_id": number, "platform": platform, "documents": {}})
        document = order["documents"].setdefault(doc, {
            "doc_no": doc, "doc_type": doc_type, "date": day, "products": [], "discounts": [], "fees": [], "note": None})
        if kind == "product":
            cost = costs.get(code, 3000)
            document["products"].append([code, name, float(qty), float(subtotal), None if cost is None else round(float(qty) * cost / 100, 2), 0.0, 0.0, 0.0])
        else:
            document[f"{kind}s"].append([name, float(subtotal)])
    return {
        "schema": "xb.ac2.sales_margin_feed", "version": 1, "as_of_local": f"{read_on}T02:40:11",
        "months": [{"month": month, "orders": [{**o, "documents": list(o["documents"].values())} for o in orders.values()]} for month, orders in sorted(months.items())]}


class ItemsMixin:
    """The files that the margin per item needs beside the monthly ones."""

    def new_items(self):
        self.costs, self.received = {}, []
        self.receives_name = "stock-receives-FAKE-20270131.csv"

    def receive(self, code, day, units=1, is_return="yes", number="SR-1"):
        self.received.append([number, day, code, str(units), is_return])

    def feed_file(self, folder=None, name="sales_margin_feed.json.gz", read_on=None):
        path = (folder or self.dir) / name
        data = json.dumps(feed_of(self.sales, self.costs, read_on or self.read_on)).encode("utf-8")
        path.write_bytes(gzip.compress(data) if name.endswith(".gz") else data)
        return path

    def receives_file(self, folder=None):
        path = (folder or self.dir) / self.receives_name
        with open(path, "w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerows([["document_number", "date", "item_code", "quantity", "return"], *self.received])
        return path


class ItemsCase(ItemsMixin, sales_tests.ConfirmedCase):
    """November, read at the end of January: every return time is over."""

    def setUp(self):
        super().setUp()
        self.new_items()
        self.first_sales = list(self.sales)

    def start_again(self):
        """For the next case of a test: as if no order had been made yet."""
        self.payments, self.sales, self.returns, self.received = {"Shopee": [], "Lazada": []}, list(self.first_sales), [], []

    def run_items(self, out="out", receives=True, more=(), feed=None, **options):
        self.every_day()
        for row in self.payments["Lazada"]:
            row.update({column: "0" for column in self.headers["Lazada"] if column not in sales_tests.LAZADA_TEXT and column not in row})
        given = ["--sales-feed", str(feed or self.feed_file()), *(["--stock-receives", str(self.receives_file())] if receives else [])]
        self.run_sales(out, more=(*given, *more), fill=False, **options)
        if options.get("expect", 0) == 0:
            self.check_adds_up()

    # --- what was written
    def net_sales(self):
        return json.loads((self.out / NET_SALES).read_text(encoding="utf-8"))

    def block(self):
        return self.net_sales()["sitegiant"]

    def orders(self, month="2026-11", platform="Shopee"):
        block = self.block()
        found = next((m for m in block["months"] if (m["month"], m["platform"]) == (month, platform)), None)
        orders = {}
        for row in found["orders"] if found else ():
            order = dict(zip(block["order_columns"], row, strict=True))
            order["items"] = {i[0]: dict(zip(block["item_columns"], i, strict=True)) for i in order["items"]}
            orders[order["number"]] = order
        return orders

    def got(self, number=None, platform="Shopee"):
        return self.orders(platform=platform)[number or (self.ORDER if platform == "Shopee" else self.LAZADA)]

    def of(self, column, number=None, platform="Shopee"):
        """{item: that column}"""
        return {code: item[column] for code, item in self.got(number, platform)["items"].items()}

    def check_adds_up(self):
        """What the Hub page checks before it uses the key. Every run of these tests must pass it."""
        data = self.net_sales()
        block = data["sitegiant"]
        above = {(m["month"], m["platform"]): m["figure"][0] + m["figure"][2] for m in data["months"]}
        self.assertEqual((block["order_columns"], block["item_columns"]), (ORDER_COLUMNS, ITEM_COLUMNS))
        self.assertEqual(len({(m["month"], m["platform"]) for m in block["months"]}), len(block["months"]))
        for month in block["months"]:
            orders = list(self.orders(month["month"], month["platform"]).values())
            self.assertEqual(len(orders), len(month["orders"]))
            for o in orders:
                lines = o["items"].values()
                for i in lines:
                    self.assertTrue(all(type(value) is int for name, value in i.items() if name not in ("code", "cost")), i)
                    self.assertTrue(i["units"] >= i["back"] >= i["back_in_stock"] >= 0, i)
                    self.assertTrue(i["discounts"] <= 0 and i["returns"] <= 0 and (i["cost"] is None or i["cost"] >= 0), i)
                self.assertEqual(o["day"][:7], month["month"])
                self.assertEqual(sum(i["price"] + i["discounts"] + i["returns"] for i in lines), o["net_sale"])
                if lines:
                    self.assertEqual(o["net_sale"] - sum(i[fee] for i in lines for fee in FEES), o["payout"] + o["not_in_payout"])
                else:
                    self.assertEqual((o["net_sale"], o["not_in_payout"]), (0, 0))
                self.assertIn(o["split"], ("one", "exact", "open", "item unknown") if lines else ("",))
            self.assertEqual(month["totals"], {
                "payout": sum(o["payout"] for o in orders), "net_sale": sum(o["net_sale"] for o in orders),
                "not_in_payout": sum(o["not_in_payout"] for o in orders), "no_goods": sum(o["payout"] for o in orders if not o["items"])})
            self.assertLessEqual(abs(Fraction(month["totals"]["net_sale"] * 100, 109) - above[(month["month"], month["platform"])]), 5)

    # --- orders
    def discount(self, cents, code="ZD001", platform="Shopee", order=None):
        self.sale_row(platform, order or self.ORDER, f"IV-{(order or self.ORDER)[-4:]}", "2026-11-10", "discount", code, 1, base.ex(cents))

    def bundle(self, cents, order=None):
        self.discount(-cents, "ZB002", order=order)

    def sold(self, products=AB, off=0, bundle=0, order=None, **amounts):
        """A Shopee order: the products, less a bundle and a voucher (`off`). Everything with GST."""
        order = order or self.ORDER
        self.shopee_row(order, sum(cents for *_, cents in products) - bundle - off, **amounts)
        self.invoice("Shopee", order, f"IV-{order[-4:]}", "2026-11-10", products)
        if bundle:
            self.bundle(bundle, order)
        if off:
            self.discount(-off, order=order)

    def sold_on_lazada(self, products=AB, status="Completed", more=(), **amounts):
        cells = self.lazada_row(self.LAZADA, status=status, price=sum(cents for *_, cents in products), **amounts)
        for column, cents in more:
            if column not in self.headers["Lazada"]:
                self.headers["Lazada"] = [*self.headers["Lazada"], column]
            cells[column] = base.money(cents)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", products)


class SplitTest(ItemsCase):
    """How the money of one order falls on its items."""

    def test_the_example_of_the_guide(self):
        """The order in the page's own guide and in the agreed file format, to the cent."""
        self.costs = {"JACKET-M": 6000, "CAP-ONE": 1500}
        self.sold((("JACKET-M", 1, 21800), ("CAP-ONE", 1, 5450)), bundle=2725, off=4905,
                  commission=2780, transaction=642, service=1069, ams=1090, charge=-230)
        self.run_items()
        block = self.block()
        row = next(o for m in block["months"] if m["platform"] == "Shopee" for o in m["orders"] if o[0] == self.ORDER)
        self.assertEqual(row, [self.ORDER, "2026-11-10", 13809, 19620, 0, "", "exact", [
            ["JACKET-M", 1, 0, 0, 21800, -6104, 0, 2224, 514, 855, 115, 0, 872, 6000],
            ["CAP-ONE", 1, 0, 0, 5450, -1526, 0, 556, 128, 214, 115, 0, 218, 1500]]])
        self.assertEqual({k: v for k, v in block.items() if not k.endswith("columns") and k != "months"}, {
            "version": 1, "reports_read_on": "2027-01-31", "cost_read_on": "2027-01-31", "stock_receives_read_on": "2027-01-31",
            "stock_receives_warning": "", "gst_percent": 9})

    def test_one_item_gets_everything(self):
        self.costs = {"SKU-A": 2500}
        self.sold((("SKU-A", 2, 21800),), off=1000, commission=2001, charge=-333, ams=77)
        self.run_items()
        self.assertEqual(self.got()["split"], "one")
        self.assertEqual(self.got()["items"]["SKU-A"], {
            "code": "SKU-A", "units": 2, "back": 0, "back_in_stock": 0, "price": 21800, "discounts": -1000, "returns": 0, "commission": 2001,
            "payment": 0, "programme": 0, "shipping": 333, "other": 0, "affiliate": 77, "cost": 5000})

    def test_the_last_cent_goes_to_the_largest_part_left_over(self):
        self.sold((("SKU-A", 1, 10900), ("SKU-B", 1, 10900), ("SKU-C", 1, 5450)), commission=1001, charge=-100)
        self.run_items()
        self.assertEqual(self.of("commission"), {"SKU-A": 401, "SKU-B": 400, "SKU-C": 200})  # 400.4, 400.4 and 200.2
        self.assertEqual(self.of("shipping"), {"SKU-A": 34, "SKU-B": 33, "SKU-C": 33})

    def test_the_same_item_on_two_lines_is_one_row(self):
        self.sold((("SKU-A", 1, 10900), ("SKU-B", 1, 5450), ("SKU-A", 2, 10900)))
        self.run_items()
        self.assertEqual((self.of("units"), self.of("price"), self.of("cost")),
                         ({"SKU-A": 3, "SKU-B": 1}, {"SKU-A": 21800, "SKU-B": 5450}, {"SKU-A": 9000, "SKU-B": 3000}))

    def test_a_bundle_of_one_percent(self):
        self.sold((("SKU-A", 1, 20000), ("SKU-B", 1, 10000)), bundle=1500)
        self.run_items()
        self.assertEqual((self.got()["split"], self.of("discounts")), ("exact", {"SKU-A": -1000, "SKU-B": -500}))

    def test_a_bundle_that_only_one_mix_explains(self):
        """10% of the first and 5% of the second. The voucher then goes by the price after it."""
        self.sold((("SKU-A", 1, 20000), ("SKU-B", 1, 7000)), bundle=2350, off=2465, commission=2465)
        self.run_items()
        self.assertEqual((self.got()["split"], self.of("discounts")), ("exact", {"SKU-A": -3800, "SKU-B": -1015}))
        self.assertEqual(self.of("commission"), {"SKU-A": 1800, "SKU-B": 665})  # of 162.00 and 59.85

    def test_a_bundle_that_several_mixes_explain_goes_by_price_and_is_marked(self):
        """5% of either of two equal prices is the same amount."""
        self.sold((("SKU-A", 1, 10000), ("SKU-B", 1, 10000)), bundle=500)
        self.run_items()
        self.assertEqual((self.got()["split"], self.of("discounts")), ("open", {"SKU-A": -250, "SKU-B": -250}))

    def test_a_gift_does_not_make_a_bundle_unclear(self):
        self.sold((("SKU-A", 1, 20000), ("SKU-B", 1, 7000), ("GIFT", 1, 0)), bundle=2350)
        self.run_items()
        self.assertEqual((self.got()["split"], self.of("discounts")), ("exact", {"SKU-A": -2000, "SKU-B": -350, "GIFT": 0}))

    def test_a_gift_takes_no_sale_and_no_fee_but_its_piece_of_the_shipping_and_its_cost(self):
        self.costs = {"GIFT": 730}
        self.sold((("SKU-A", 1, 10900), ("GIFT", 1, 0)), commission=1000, charge=-200)
        self.run_items()
        gift = self.got()["items"]["GIFT"]
        self.assertEqual({k: gift[k] for k in ("price", "commission", "shipping", "cost")}, {"price": 0, "commission": 0, "shipping": 100, "cost": 730})

    def test_an_order_whose_items_have_no_price_goes_by_piece(self):
        self.shopee_row(self.ORDER, 300)
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-11-10", [("SKU-A", 1, 0), ("SKU-B", 2, 0)])
        self.run_items(expect=1)  # AutoCount has no sale for it, so the match finds no reason
        self.check_adds_up()
        self.assertEqual(self.of("price"), {"SKU-A": 100, "SKU-B": 200})

    def test_lazadas_fees_land_in_their_own_columns(self):
        self.sold_on_lazada(commission=-3001, affiliate=-200, shipping=-150, voucher=-1800, more=(
            ("Payment Fee", -400), ("Payment Fee Credit", 40), ("SPA program Fee", -600), ("Reversal of SPA Program Fee", 60),
            ("LazCoins Discount Promotion Fee", -90), ("Commission fee - correction for undercharge", -10)))
        self.discount(-1800, "ZD003", "Lazada", self.LAZADA)
        self.run_items()
        order = self.got(platform="Lazada")
        self.assertEqual({fee: sum(i[fee] for i in order["items"].values()) for fee in FEES},
                         {"commission": 3001, "payment": 360, "programme": 540, "affiliate": 200, "shipping": 150, "other": 100})
        self.assertEqual((order["net_sale"], order["payout"], order["split"]), (20000, 15649, "exact"))
        self.assertEqual(self.of("commission", platform="Lazada"), {"SKU-A": 1501, "SKU-B": 1500})

    def test_a_bundle_line_means_nothing_on_lazada(self):
        self.sold_on_lazada((("SKU-A", 1, 20000), ("SKU-B", 1, 7000)), voucher=-2350)
        self.discount(-2350, "ZB002", "Lazada", self.LAZADA)
        self.run_items()
        self.assertEqual(self.of("discounts", platform="Lazada"), {"SKU-A": -1741, "SKU-B": -609})

    def test_a_missing_cost_is_not_nought(self):
        for name, cost in (("nought", 0), ("empty", None)):
            with self.subTest(name):
                self.start_again()
                self.costs = {"SKU-B": cost}
                self.sold()
                self.run_items(out=name)
                self.assertEqual(self.of("cost"), {"SKU-A": 3000, "SKU-B": None})


class ReturnTest(ItemsCase):
    """A refund goes to the returned item. Its cost comes out only once the goods are seen back in stock."""

    def part(self, products=AB, item="SKU-A", refund=10900, units=1, **amounts):
        self.sold(products, refund=-refund, **amounts)
        if item:
            self.came_back(self.ORDER, item, units, day="2026-12-01")

    def credit(self, item="SKU-A", cents=10900, units=1):
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-12-03", [(item, units, cents)], doc_type="CN")

    def test_a_part_return_not_seen_back(self):
        self.part(commission=1000, reverse=250, charge=-200)
        self.run_items()
        order = self.got()
        self.assertEqual((order["net_sale"], order["not_in_payout"], order["split"], order["note"]), (10900, 0, "exact", ""))
        self.assertEqual(order["items"]["SKU-A"], {
            "code": "SKU-A", "units": 1, "back": 1, "back_in_stock": 0, "price": 10900, "discounts": 0, "returns": -10900, "commission": 0, "payment": 0,
            "programme": 0, "shipping": 350, "other": 0, "affiliate": 0, "cost": 3000})
        self.assertEqual((self.of("commission")["SKU-B"], self.of("shipping")["SKU-B"], self.of("back")["SKU-B"]), (1000, 100, 0))

    def test_a_credit_note_puts_the_goods_back_in_stock(self):
        self.part()
        self.credit()
        self.run_items()
        self.assertEqual((self.of("back_in_stock"), self.of("cost")), ({"SKU-A": 1, "SKU-B": 0}, {"SKU-A": 0, "SKU-B": 3000}))

    def test_one_of_two_units_came_back(self):
        self.part((("SKU-A", 2, 10900), ("SKU-B", 1, 10900)), refund=5450)
        self.receive("SKU-A", "2026-12-10")
        self.run_items()
        a = self.got()["items"]["SKU-A"]
        self.assertEqual([a[k] for k in ("units", "back", "back_in_stock", "returns", "cost")], [2, 1, 1, -5450, 3000])

    def test_a_stock_receive_of_the_same_item_counts_in_its_time_only(self):
        for day, seen in (("2026-11-23", 0), ("2026-11-24", 1), ("2027-01-30", 1), ("2027-01-31", 0)):  # 7 days before to 60 days after
            with self.subTest(day):
                self.start_again()
                self.part()
                self.receive("SKU-A", day)
                self.receive("SKU-B", "2026-12-05")  # another item
                self.run_items(out=day)
                self.assertEqual((self.of("back_in_stock"), self.of("cost")["SKU-A"]), ({"SKU-A": seen, "SKU-B": 0}, 0 if seen else 3000))

    def test_only_a_receive_for_a_return_counts(self):
        self.part()
        for kind in ("no", "exchange"):
            self.receive("SKU-A", "2026-12-05", is_return=kind)
        self.run_items()
        self.assertEqual(self.of("back_in_stock")["SKU-A"], 0)

    def test_a_received_unit_is_used_once_by_the_oldest_refund(self):
        for order, day in (("2611FAKE000003", "2026-12-20"), ("2611FAKE000002", "2026-12-05"), ("2611FAKE000004", "2026-12-06")):
            self.sold(order=order, refund=-10900)
            self.came_back(order, "SKU-A", day=day)
        self.receive("SKU-A", "2026-12-14", 2)  # in the time of all three
        self.run_items()
        self.assertEqual([self.of("back_in_stock", f"2611FAKE00000{n}")["SKU-A"] for n in (2, 3, 4)], [1, 0, 1])

    def test_goods_with_a_credit_note_do_not_use_up_a_receive(self):
        self.part()
        self.credit()
        self.sold(order="2611FAKE000002", refund=-10900)
        self.came_back("2611FAKE000002", "SKU-A", day="2026-12-20")
        self.receive("SKU-A", "2026-12-21")
        self.run_items()
        self.assertEqual((self.of("back_in_stock")["SKU-A"], self.of("back_in_stock", "2611FAKE000002")["SKU-A"]), (1, 1))

    def test_one_unit_with_a_credit_note_and_one_received(self):
        self.part((("SKU-A", 3, 32700),), refund=21800, units=2)
        self.credit()
        self.receive("SKU-A", "2026-12-05", 2)
        self.run_items(expect=1)  # half of the return is booked, for which the match has no reason
        self.check_adds_up()
        self.assertEqual((self.of("back_in_stock"), self.of("cost")), ({"SKU-A": 2}, {"SKU-A": 3000}))

    def test_without_the_list_only_credited_goods_are_back(self):
        self.part()
        self.receive("SKU-A", "2026-12-05")
        self.run_items(receives=False)
        self.assertEqual((self.of("cost")["SKU-A"], self.block()["stock_receives_read_on"]), (3000, None))

    def test_everything_came_back(self):
        """Nothing is left of the sale. What Shopee still charges stays on the items."""
        self.sold(refund=-21800, reverse=300)
        for item in ("SKU-A", "SKU-B"):
            self.came_back(self.ORDER, item, day="2026-12-01")
        self.receive("SKU-A", "2026-12-05")
        self.run_items()
        order = self.got()
        self.assertEqual((order["net_sale"], order["payout"], self.of("back"), self.of("returns")),
                         (0, -300, {"SKU-A": 1, "SKU-B": 1}, {"SKU-A": -10900, "SKU-B": -10900}))
        self.assertEqual((self.of("shipping"), self.of("cost")), ({"SKU-A": 150, "SKU-B": 150}, {"SKU-A": 0, "SKU-B": 3000}))

    def test_a_refund_whose_item_is_not_known_is_shared_and_the_cost_stays(self):
        self.sold_on_lazada((("SKU-A", 1, 10900), ("SKU-B", 1, 5450)), back=-5450)
        self.receive("SKU-A", "2026-12-14")
        self.receive("SKU-B", "2026-12-14")
        self.run_items()
        order = self.got(platform="Lazada")
        self.assertEqual((order["split"], self.of("returns", platform="Lazada")), ("item unknown", {"SKU-A": -3633, "SKU-B": -1817}))
        self.assertEqual((self.of("back", platform="Lazada"), self.of("cost", platform="Lazada")), ({"SKU-A": 0, "SKU-B": 0}, {"SKU-A": 3000, "SKU-B": 3000}))
        self.assertIn("item is not known", order["note"])

    def test_the_only_item_of_an_order_is_the_one_that_came_back(self):
        """The list has the return under a code that the invoice does not have."""
        self.part((("SKU-A", 2, 21800),), item="SKU-OTHER")
        self.receive("SKU-A", "2026-12-05")
        self.run_items()
        self.assertEqual((self.got()["split"], self.of("back"), self.of("cost")), ("one", {"SKU-A": 1}, {"SKU-A": 3000}))

    def test_a_return_that_took_nothing_off_the_sale_changes_nothing(self):
        """Lazada's report decides. The list alone takes nothing off, so the item counts as sold."""
        self.sold_on_lazada()
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada", day="2026-12-01")
        self.receive("SKU-A", "2026-12-05")
        self.run_items()
        self.assertEqual((self.of("back", platform="Lazada")["SKU-A"], self.of("cost", platform="Lazada")["SKU-A"]), (0, 3000))

    def came_back_on_lazada(self, items, refund, credited=(), received=()):
        """Items of 109.00 with a return on the list each. Lazada's report has taken `refund` off."""
        self.sold_on_lazada(back=-refund)
        for n, item in enumerate(items):
            self.came_back(self.LAZADA, item, platform="Lazada", number=f"R{n}", day="2026-12-01")
        if credited:
            self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-03", [(item, 1, 10900) for item in credited], doc_type="CN")
        for item in received:
            self.receive(item, "2026-12-05")

    STILL_IN = "the rest is still in the sale, so its cost stays"

    def test_the_cost_stays_while_the_sale_is_still_in(self):
        """Everything came back, one item with a credit note and one received. Lazada took off 5.00 of 218.00 so far."""
        self.came_back_on_lazada(("SKU-A", "SKU-B"), 500, credited=("SKU-A",), received=("SKU-B",))
        self.run_items(expect=1)  # half of the credit is no reason that the match knows
        self.check_adds_up()
        order = self.got(platform="Lazada")
        self.assertEqual((order["net_sale"], order["split"], self.of("back", platform="Lazada")), (21300, "item unknown", {"SKU-A": 0, "SKU-B": 0}))
        self.assertEqual(self.of("cost", platform="Lazada"), {"SKU-A": 3000, "SKU-B": 3000})
        self.assertIn(self.STILL_IN, order["note"])

    def test_the_cost_goes_once_the_sale_is_out(self):
        self.came_back_on_lazada(("SKU-A", "SKU-B"), 21800, credited=("SKU-A", "SKU-B"))
        self.run_items()
        self.assertEqual((self.of("cost", platform="Lazada"), self.got(platform="Lazada")["note"]), ({"SKU-A": 0, "SKU-B": 0}, ""))

    def test_only_the_item_whose_sale_is_out_loses_its_cost(self):
        """Both came back, and Lazada took back one of them so far."""
        self.sold_on_lazada((("SKU-A", 1, 10900), ("SKU-B", 1, 5450)), back=-10900)
        for n, item in enumerate(("SKU-A", "SKU-B")):
            self.came_back(self.LAZADA, item, platform="Lazada", number=f"R{n}", day="2026-12-01")
            self.receive(item, "2026-12-05")
        self.run_items()
        order = self.got(platform="Lazada")
        self.assertEqual((self.of("returns", platform="Lazada"), self.of("cost", platform="Lazada")),
                         ({"SKU-A": -10900, "SKU-B": 0}, {"SKU-A": 0, "SKU-B": 3000}))
        self.assertEqual(order["split"], "exact")
        self.assertIn(self.STILL_IN, order["note"])

    def more_back_than_refunded(self, refund, *goods, credited=()):
        """A Shopee order of which all of `goods` came back, and were received at the shop or have a credit note."""
        self.start_again()
        self.sold(goods, refund=-refund)
        for n, (item, units, _) in enumerate(goods):
            self.came_back(self.ORDER, item, units, number=f"R{n}", day="2026-12-01")
            self.receive(item, "2026-12-05", units)
        if credited:
            self.invoice("Shopee", self.ORDER, "CN-1", "2026-12-03", [line for line in goods if line[0] in credited], doc_type="CN")
        self.run_items(f"out{refund}{len(goods)}{len(credited)}", expect=1)  # nobody knows if a second refund is missing, so it has no reason
        self.check_adds_up()
        self.assertIn(self.STILL_IN, self.got()["note"])
        return self.got()["net_sale"], self.of("back"), self.of("cost")

    def test_more_came_back_than_shopees_refund_covers(self):
        """The goods that the refund pays for lose their cost. The others keep it, because their sale is still in."""
        self.assertEqual(self.more_back_than_refunded(10900, *AB), (10900, {"SKU-A": 1, "SKU-B": 0}, {"SKU-A": 0, "SKU-B": 3000}))
        self.assertEqual(self.more_back_than_refunded(5450, ("SKU-A", 1, 10900), ("SKU-B", 1, 5450)),
                         (10900, {"SKU-A": 0, "SKU-B": 1}, {"SKU-A": 3000, "SKU-B": 0}))
        self.assertEqual(self.more_back_than_refunded(10900, ("SKU-A", 3, 32700)), (21800, {"SKU-A": 1}, {"SKU-A": 6000}))
        self.assertEqual(self.more_back_than_refunded(10900, *AB, ("GIFT", 1, 0))[2], {"SKU-A": 0, "SKU-B": 3000, "GIFT": 0})

    def test_a_shopee_refund_that_pays_for_none_of_the_goods_keeps_every_cost(self):
        self.assertEqual(self.more_back_than_refunded(5000, *AB)[1:], ({"SKU-A": 0, "SKU-B": 0}, {"SKU-A": 3000, "SKU-B": 3000}))
        self.assertEqual(self.more_back_than_refunded(5000, *AB, credited=("SKU-A", "SKU-B"))[2], {"SKU-A": 3000, "SKU-B": 3000})

    def test_a_third_return_that_is_not_decided_keeps_its_cost_too(self):
        products = (*AB, ("SKU-C", 1, 10900))
        self.sold(products, refund=-10900)
        for item, status in (("SKU-A", None), ("SKU-B", None), ("SKU-C", "PROCESSING")):
            self.came_back(self.ORDER, item, number=f"R-{item}", day="2026-12-01", status=status)
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-12-03", products, doc_type="CN")
        self.run_items(expect=1)
        self.check_adds_up()
        self.assertEqual(self.of("cost"), {"SKU-A": 0, "SKU-B": 3000, "SKU-C": 3000})

    def test_a_returned_item_without_a_price_does_not_hold_the_others(self):
        """The list has an item code that the invoice does not have, so nobody can say what the refund covers."""
        self.sold(refund=-10900)
        for item in ("SKU-A", "SKU-Q"):
            self.came_back(self.ORDER, item, number=f"R-{item}", day="2026-12-01")
        self.receive("SKU-A", "2026-12-05")
        self.run_items(expect=1)
        self.check_adds_up()
        self.assertEqual((self.of("cost"), self.got()["note"]), ({"SKU-A": 0, "SKU-B": 3000}, ""))

    def test_a_return_that_is_not_decided_keeps_its_cost_also_with_a_credit_note(self):
        self.sold_on_lazada((("SKU-A", 1, 10900), ("SKU-B", 1, 5450)), back=-10900)
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada", number="R1", day="2026-12-01")
        self.came_back(self.LAZADA, "SKU-B", platform="Lazada", number="R2", day="2026-12-01", status="REQUEST_INITIATE")
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-03", [("SKU-A", 1, 10900), ("SKU-B", 1, 5450)], doc_type="CN")
        self.run_items(expect=1)
        self.check_adds_up()
        self.assertEqual(self.of("cost", platform="Lazada"), {"SKU-A": 0, "SKU-B": 3000})

    def test_a_return_that_lazada_has_only_started_keeps_its_cost(self):
        """Lazada took back its own 5.00 so far and not the price. AutoCount credited the item already."""
        self.sold_on_lazada(rebate=500, rebate_back=-500)
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-12-03", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_items(expect=1)
        self.check_adds_up()
        self.assertEqual((self.got(platform="Lazada")["net_sale"], self.of("cost", platform="Lazada")), (21800, {"SKU-A": 3000, "SKU-B": 3000}))
        self.assertIn(self.STILL_IN, self.got(platform="Lazada")["note"])

    def test_goods_whose_sale_is_still_in_use_up_their_receive(self):
        """The one unit received is the older return's. The newer return of the same item must not take it."""
        self.came_back_on_lazada(("SKU-A", "SKU-B"), 500, received=("SKU-A",))
        self.sold(refund=-10900)
        self.came_back(self.ORDER, "SKU-A", day="2026-12-04")
        self.run_items()
        self.assertEqual((self.of("cost")["SKU-A"], self.of("cost", platform="Lazada")["SKU-A"]), (3000, 3000))

    def test_goods_with_a_credit_note_whose_sale_is_still_in_leave_their_receive_to_others(self):
        self.came_back_on_lazada(("SKU-A", "SKU-B"), 500, credited=("SKU-A",), received=("SKU-A",))
        self.sold(refund=-10900)
        self.came_back(self.ORDER, "SKU-A", day="2026-12-04")
        self.run_items(expect=1)
        self.check_adds_up()
        self.assertEqual((self.of("cost")["SKU-A"], self.of("cost", platform="Lazada")["SKU-A"]), (0, 3000))

    def test_an_item_cancelled_inside_a_shopee_order_is_left_out(self):
        """AutoCount invoiced and credited it, and SiteGiant's sale never had it. It is on no return list."""
        self.shopee_row(self.ORDER, 10900, commission=1000)
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-11-10", AB)
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-11-12", [("SKU-B", 1, 10900)], doc_type="CN")
        self.run_items()
        order = self.got()
        self.assertEqual((list(order["items"]), order["split"], order["items"]["SKU-A"]["price"], order["items"]["SKU-A"]["cost"]), (["SKU-A"], "one", 10900, 3000))
        self.assertIn("cancelled", order["note"])

    def test_a_credited_item_of_a_shopee_order_is_only_left_out_when_the_sale_lacks_it(self):
        """Shopee's rebate is as much as the item, so the sale fits the invoice with and without it. Then nothing was cancelled."""
        self.sold(rebate=10900)
        self.invoice("Shopee", self.ORDER, "CN-1", "2026-11-12", [("SKU-B", 1, 10900)], doc_type="CN")
        self.run_items()
        self.assertEqual(list(self.got()["items"]), ["SKU-A", "SKU-B"])

    def test_a_returned_item_of_a_shopee_order_is_not_taken_for_a_cancelled_one(self):
        self.part()
        self.credit()
        self.run_items()
        self.assertEqual((list(self.got()["items"]), self.got()["note"]), (["SKU-A", "SKU-B"], ""))

    def test_a_refund_larger_than_the_item(self):
        """Shopee can take back more than the item's part of the sale. The rest falls on what stayed."""
        self.sold(off=2180, refund=-10900)
        self.came_back(self.ORDER, "SKU-A", day="2026-12-01")
        self.run_items()
        self.assertEqual(self.of("returns"), {"SKU-A": -9810, "SKU-B": -1090})

    def test_a_refund_that_sitegiant_does_not_show_takes_its_fees_with_it(self):
        self.sold(commission=2000, service=1000, charge=-200, ams=300)
        self.came_back(self.ORDER, "SKU-A", day="2026-12-01")
        self.run_items()
        order = self.got()
        self.assertEqual((order["payout"], order["net_sale"], order["not_in_payout"]), (18300, 10900, -9400))  # 109.00 less half of 30.00
        self.assertEqual((self.of("commission"), self.of("programme"), self.of("affiliate")),
                         ({"SKU-A": 0, "SKU-B": 1000}, {"SKU-A": 0, "SKU-B": 500}, {"SKU-A": 0, "SKU-B": 300}))
        self.assertIn("SiteGiant's payout does not show this refund", order["note"])

    def after_payout(self, adjustment, items=("SKU-A",), **amounts):
        """Two items of 109.00 with 20.00 of commission. Those `items` came back after the payout, and SiteGiant has this adjustment."""
        self.sold(commission=2000, adjustment=adjustment, **amounts)
        for item in items:
            self.came_back(self.ORDER, item, day="2026-12-01")

    def test_a_part_refund_that_sitegiant_shows_as_an_adjustment_comes_off_once(self):
        """Shopee takes back 109.00 less 10.00 of fees. The adjustment can have the handling fee too, and something for the parcel."""
        for name, adjustment, other in (("with the handling fee", -10347, 447), ("without it", -9900, 0), ("with 2.85 for the parcel", -10185, 285)):
            with self.subTest(name):
                self.start_again()
                self.after_payout(adjustment)
                self.run_items(out=name)
                order = self.got()
                self.assertEqual((order["net_sale"], order["payout"], order["not_in_payout"], order["note"]), (10900, 19800 + adjustment, 0, ""))
                self.assertEqual((self.of("commission"), self.of("other")), ({"SKU-A": 0, "SKU-B": 1000}, {"SKU-A": 0, "SKU-B": other}))

    def test_a_whole_refund_that_sitegiant_shows_as_an_adjustment_comes_off_once(self):
        self.after_payout(-20247, ("SKU-A", "SKU-B"))
        self.run_items()
        order = self.got()
        self.assertEqual((order["net_sale"], order["payout"], order["not_in_payout"], order["note"]), (0, -447, 0, ""))
        self.assertEqual((self.of("commission"), sum(self.of("other").values())), ({"SKU-A": 0, "SKU-B": 0}, 447))

    def test_an_adjustment_that_is_not_the_refund_stays_a_charge(self):
        """The handling fee alone, or an amount that is too small to be the refund: then the refund is still to come."""
        for adjustment in (-447, -9899):
            with self.subTest(adjustment):
                self.start_again()
                self.after_payout(adjustment)
                self.run_items(out=str(adjustment))
                order = self.got()
                self.assertEqual((order["not_in_payout"], sum(self.of("other").values())), (-9900, -adjustment))
                self.assertIn("SiteGiant's payout does not show this refund", order["note"])

    def test_an_item_cancelled_before_delivery_is_left_out(self):
        """Lazada's price never had it, AutoCount invoiced and credited it, and it is not on the return list."""
        self.lazada_row(self.LAZADA, price=10900, commission=-1000)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", (("SKU-A", 1, 10900), ("SKU-B", 2, 10900)))
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-11-12", [("SKU-B", 2, 10900)], doc_type="CN")
        self.run_items()
        order = self.got(platform="Lazada")
        self.assertEqual((list(order["items"]), order["split"], order["items"]["SKU-A"]["commission"]), (["SKU-A"], "one", 1000))
        self.assertIn("cancelled", order["note"])

    def test_some_units_of_an_item_cancelled_before_delivery(self):
        self.lazada_row(self.LAZADA, price=21800)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", (("SKU-A", 1, 10900), ("SKU-B", 2, 21800)))
        self.invoice("Lazada", self.LAZADA, "CN-1", "2026-11-12", [("SKU-B", 1, 10900)], doc_type="CN")
        self.run_items()
        self.assertEqual((self.of("units", platform="Lazada"), self.of("cost", platform="Lazada"), self.of("back", platform="Lazada")),
                         ({"SKU-A": 1, "SKU-B": 1}, {"SKU-A": 3000, "SKU-B": 3000}, {"SKU-A": 0, "SKU-B": 0}))


class OldListTest(ItemsCase):
    """A list of goods received back that is too old says so, in the file and on the screen. AutoCount was read on 31 January."""

    def warning(self, list_day, returned="2026-12-01", **options):
        self.start_again()
        self.receives_name = f"stock-receives-FAKE-{list_day}.csv"
        self.sold(refund=-10900)
        self.came_back(self.ORDER, "SKU-A", day=returned)
        self.run_items(list_day + returned, **options)
        said = self.block()["stock_receives_warning"]
        self.assertEqual(f"CHECK: {said}\n" in self.stdout, bool(said))
        return said

    def test_a_list_of_more_than_a_week_before(self):
        self.assertEqual(self.warning("20270124"), "")
        self.assertEqual(self.warning("20270123"), "The list of goods received back is of 2027-01-23, more than 7 days before AutoCount's files. "
                                                   "Read a new one from AutoCount")

    def test_goods_that_came_back_after_the_list(self):
        self.assertEqual(self.warning("20270130", returned="2027-01-30"), "")
        self.assertEqual(self.warning("20270129", returned="2027-01-30"), "The list of goods received back is of 2027-01-29. 1 returned "
                                                                          "piece came back after that day, so its cost still counts. Read a new one from AutoCount")

    def test_both(self):
        said = self.warning("20270101", returned="2027-01-02")
        self.assertIn("more than 7 days", said)
        self.assertIn("1 returned piece", said)

    def test_goods_with_a_credit_note_wait_for_no_list(self):
        self.start_again()
        self.receives_name = "stock-receives-FAKE-20270129.csv"
        self.sold(refund=-10900)
        self.came_back(self.ORDER, "SKU-A", day="2027-01-30")
        self.invoice("Shopee", self.ORDER, "CN-1", "2027-01-30", [("SKU-A", 1, 10900)], doc_type="CN")
        self.run_items()
        self.assertEqual(self.block()["stock_receives_warning"], "")

    def test_no_list_is_no_old_list(self):
        self.assertEqual(self.warning("20261201", receives=False), "")


class OddOrderTest(ItemsCase):
    """Orders without a sale, without amounts or without an invoice."""

    def test_amounts_that_never_came_take_autocounts_sale_and_fees(self):
        self.shopee_row(self.ORDER, 0)
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-11-10", AB, [("ZF005", -2180)])
        self.run_items()
        order = self.got()
        self.assertEqual((order["net_sale"], order["payout"], order["not_in_payout"]), (21800, 0, 19620))
        self.assertEqual((self.of("other"), self.of("commission")), ({"SKU-A": 1090, "SKU-B": 1090}, {"SKU-A": 0, "SKU-B": 0}))
        self.assertIn("AutoCount", order["note"])

    def test_an_order_that_still_waits_for_its_amounts_is_left_out(self):
        """The page then counts it from the sales feed. A cancelled one is listed without items, so that it does not."""
        for order, status, amounts in (("2611FAKE000002", "Shipped", {}), ("2611FAKE000003", "Cancelled", {}), ("2611FAKE000004", "Shipped", {"commission": 300})):
            self.shopee_row(order, 0, status=status, **amounts)
            self.invoice("Shopee", order, f"IV-{order[-4:]}", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_items()
        orders = self.orders()
        self.assertNotIn("2611FAKE000002", orders)
        self.assertNotIn("2611FAKE000004", orders)
        self.assertEqual(orders["2611FAKE000003"], {
            "number": "2611FAKE000003", "day": "2026-11-10", "payout": 0, "net_sale": 0, "not_in_payout": 0, "note": "", "split": "", "items": {}})

    def test_an_order_only_autocount_has_is_left_out(self):
        self.invoice("Shopee", self.ORDER, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_items(expect=1)
        self.check_adds_up()
        self.assertNotIn(self.ORDER, self.orders())

    def test_a_lost_parcel_is_paid_without_an_item(self):
        self.lazada_row(self.LAZADA, status="Lost Or Damaged", claim=7000)
        self.run_items()
        order = self.got(platform="Lazada")
        self.assertEqual((order["payout"], order["net_sale"], order["items"]), (7000, 0, {}))
        self.assertIn("no item", order["note"])
        totals = next(m["totals"] for m in self.block()["months"] if m["platform"] == "Lazada")
        self.assertEqual(totals["no_goods"], 7000)
        self.assertFalse([m for m in self.block()["months"] if "without_item" in m], "a lost parcel and a cancelled order did not come back")

    def test_a_lost_parcel_that_the_buyer_was_refunded_for_did_not_come_back(self):
        self.lazada_row(self.LAZADA, status="Lost Or Damaged", price=7000, back=-7000, claim=7000)
        self.run_items()
        self.assertIn("a parcel that was not sold", self.got(platform="Lazada")["note"])
        self.assertFalse([m for m in self.block()["months"] if "without_item" in m])

    def test_a_cancelled_order_did_not_come_back(self):
        self.shopee_row(self.ORDER, 0, status="Cancelled")
        self.run_items()
        self.assertEqual((self.got()["items"], self.got()["note"]), ({}, ""))
        self.assertFalse([m for m in self.block()["months"] if "without_item" in m])

    def test_a_lost_parcel_with_an_invoice_keeps_its_cost(self):
        self.lazada_row(self.LAZADA, status="Lost Or Damaged", claim=7000)
        self.invoice("Lazada", self.LAZADA, "IV-0001", "2026-11-10", [("SKU-A", 1, 10900)])
        self.run_items()
        self.assertEqual((self.of("other", platform="Lazada"), self.of("cost", platform="Lazada")), ({"SKU-A": -7000}, {"SKU-A": 3000}))

    def test_a_sale_without_an_invoice_is_named_and_has_no_cost(self):
        self.shopee_row(self.ORDER, 10900, commission=1000)
        self.run_items()
        order = self.got()
        self.assertEqual(list(order["items"]), ["NOT IN AUTOCOUNT YET"])
        item = order["items"]["NOT IN AUTOCOUNT YET"]
        self.assertEqual([item[k] for k in ("units", "price", "commission", "cost")], [1, 10900, 1000, None])
        self.assertIn("AutoCount", order["note"])


class OwnFilesTest(ItemsMixin, own_tests.OwnFilesCase):
    """What only Shopee's own files show is taken off here too."""

    run_items, net_sales, block, orders = ItemsCase.run_items, ItemsCase.net_sales, ItemsCase.block, ItemsCase.orders
    got, of, check_adds_up = ItemsCase.got, ItemsCase.of, ItemsCase.check_adds_up

    def setUp(self):
        super().setUp()
        self.new_items()

    def test_a_deduction_that_sitegiant_does_not_show(self):
        """One of three jackets: 90.00 is a third of the payout. Nobody says which one, so the refund is shared."""
        self.three_items()
        self.adjusted(self.ORDER, -9000, own_tests.PART)
        self.run_items(more=("--shopee-files", str(self.income_file()), str(self.balance_file())))
        order = self.got()
        self.assertEqual((order["net_sale"], order["payout"], order["not_in_payout"], order["split"]), (21800, 27000, -9000, "item unknown"))
        self.assertIn("taken back by Shopee", order["note"])

    def test_a_deduction_that_sitegiant_shows_as_an_adjustment_comes_off_once(self):
        """The same 90.00, now in SiteGiant too, with the handling fee. Shopee's own files say what the adjustment is."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5700, adjustment=-9447)
        self.released(self.ORDER, 27000, paid=32700, price=32700, commission=-5700)
        self.adjusted(self.ORDER, -9000, own_tests.PART)
        self.adjusted(self.ORDER, -447, own_tests.HANDLING)
        self.run_items(more=("--shopee-files", str(self.income_file()), str(self.balance_file())))
        order = self.got()
        self.assertEqual((order["net_sale"], order["payout"], order["not_in_payout"]), (21800, 17553, 0))
        self.assertEqual(sum(self.of("other").values()), 447)
        self.assertNotIn("does not show", order["note"])

    def test_a_handling_fee_beside_a_deduction_is_no_refund(self):
        """SiteGiant has the fee only. The 90.00 is still to come, so it is a difference."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5700, adjustment=-447)
        self.released(self.ORDER, 27000, paid=32700, price=32700, commission=-5700)
        self.adjusted(self.ORDER, -9000, own_tests.PART)
        self.adjusted(self.ORDER, -447, own_tests.HANDLING)
        self.run_items(more=("--shopee-files", str(self.income_file()), str(self.balance_file())))
        self.assertEqual((self.got()["not_in_payout"], sum(self.of("other").values())), (-9000, 447))
        self.assertIn("does not show", self.got()["note"])


class InputTest(ItemsCase):
    """The files it reads. A wrong one stops the run, and nothing is written."""

    def test_the_figures_of_before_do_not_change(self):
        """Without the new files the result is what it was, byte for byte. With them only the one key is more."""
        self.sold(refund=-10900, commission=1000)
        self.came_back(self.ORDER, "SKU-A")
        self.run_items("with")
        self.run_sales("without", fill=False)
        for path in sorted((self.dir / "without").iterdir()):
            other = (self.dir / "with" / path.name).read_bytes()
            if path.name == NET_SALES:  # the key is one line, with the comma of the line before it
                before, _, line = other.partition(b',\n "sitegiant": ')
                other = before + line[line.index(b',\n "payment_reports": '):]
            self.assertEqual(path.read_bytes(), other, path.name)
        self.assertNotIn("sitegiant", json.loads((self.dir / "without" / NET_SALES).read_text(encoding="utf-8")))

    def test_the_feed_as_text_reads_the_same(self):
        self.sold()
        self.run_items("gz")
        self.run_items("text", feed=self.feed_file(name="sales_margin_feed.json"))
        self.assertEqual((self.dir / "gz" / NET_SALES).read_bytes(), (self.dir / "text" / NET_SALES).read_bytes())

    def refused(self, text, out="refused", **options):
        self.run_items(out, expect=2, **options)
        self.assertIn(text, self.stderr)
        self.assertFalse((self.dir / out).exists())

    def test_a_feed_of_another_night(self):
        self.sold()
        self.refused("read on 2027-01-30", feed=self.feed_file(read_on="2027-01-30"))

    def test_a_feed_that_does_not_have_the_same_invoices(self):
        for name, change in (("price", lambda row: row.__setitem__(13, "1.00")), ("units", lambda row: row.__setitem__(12, "2.00")),
                             ("item", lambda row: row.__setitem__(9, "SKU-Q")), ("order", lambda row: row.__setitem__(4, "2611FAKE000099"))):
            with self.subTest(name):
                self.start_again()
                self.sold()
                self.every_day()
                kept = [list(row) for row in self.sales]
                change(next(row for row in self.sales if row[4] == self.ORDER))
                feed, self.sales = self.feed_file(), kept
                self.refused("..0001", out=name, feed=feed)

    def test_a_feed_that_cannot_be_read(self):
        self.sold()
        path = self.dir / "sales_margin_feed.json.gz"
        for data in (b"no gzip", gzip.compress(b"{"), gzip.compress(b"[]"), gzip.compress(b'{"schema": "other", "version": 1}'),
                     gzip.compress(b'{"schema": "xb.ac2.sales_margin_feed", "version": 2}')):
            path.write_bytes(data)
            self.refused("sales_margin_feed.json.gz", feed=path)
        self.refused("cannot be read", feed=self.dir / "nothing.json.gz")
        self.every_day()
        raw = json.loads(gzip.decompress(self.feed_file().read_bytes()))
        raw["months"][-1]["orders"][0]["documents"][0]["products"][0][2] = 1.5  # half a jacket
        path.write_bytes(gzip.compress(json.dumps(raw).encode("utf-8")))
        self.refused("cannot be read", feed=path)

    def test_a_list_of_received_goods_that_is_not_right(self):
        self.sold()
        for row in (["SR-1", "yesterday", "SKU-A", "1", "yes"], ["SR-1", "2026-12-01", "", "1", "yes"], ["SR-1", "2026-12-01", "SKU-A", "1.5", "yes"],
                    ["SR-1", "2026-12-01", "SKU-A", "-1", "yes"], ["SR-1", "2026-12-01", "SKU-A", "1", "maybe"], ["SR-1", "2026-12-01", "SKU-A", "1"],
                    ["SR-1", "2027-02-01", "SKU-A", "1", "yes"]):
            with self.subTest(row):
                self.received = [row]
                self.refused("row 2")
        self.received, self.receives_name = [], "stock-receives.csv"
        self.refused("day")

    def test_a_list_whose_day_is_still_to_come(self):
        """2029 typed for 2026: nothing would ever say that such a list is old."""
        self.sold()
        for name in ("stock-receives-FAKE-20291231.csv", "stock-receives-FAKE-20270201.csv"):
            self.receives_name = name
            self.refused(f"{name}: the day in its name is still to come")

    def test_the_new_files_belong_to_the_monthly_run(self):
        with self.assertRaises(SystemExit):
            self.run_sales(more=("--stock-receives", str(self.receives_file())))  # without the feed

    def test_nothing_private_is_said(self):
        self.sold(refund=-10900)
        self.came_back(self.ORDER, "SKU-A")
        self.receive("SKU-A", "2027-01-02")
        self.run_items()
        self.assertIn("Margin per item: 2026-11 Shopee, 2026-11 Lazada", self.stdout)
        self.assertNotIn(self.ORDER, self.stdout)
        self.assertNotIn("SKU-A", self.stdout)


class EarlierMonthTest(ItemsCase):
    """A run reads three months. The ones before stay in the key, with what the run that read them last found."""

    def setUp(self):
        super().setUp()
        self.months = ["2026-09", "2026-10", "2026-11"]
        self.shopee_row("2609FAKE000001", 21800, day="2026-09-10", refund=-10900, commission=1000)
        self.invoice("Shopee", "2609FAKE000001", "IV-S9", "2026-09-10", AB)
        self.came_back("2609FAKE000001", "SKU-A", day="2026-10-01")

    def later_run(self, **options):
        """December, which does not read September."""
        self.months, self.export_number = ["2026-10", "2026-11", "2026-12"], 3
        for platform in self.payments:
            self.payments[platform] = [row for row in self.payments[platform] if row["Order Date"][:7] != "2026-09"]
        self.shopee_row("2612FAKENEWEST", 1090, day="2026-12-20", commission=109)
        self.run_items("december", previous="out", **options)

    def test_september_stays_after_a_december_run(self):
        self.run_items()
        before = self.orders("2026-09")
        self.assertEqual(before["2609FAKE000001"]["items"]["SKU-A"]["cost"], 3000)
        self.later_run()
        self.assertEqual(self.orders("2026-09"), before)
        self.assertEqual([m["month"] for m in self.block()["months"]], ["2026-09"] * 2 + ["2026-10"] * 2 + ["2026-11"] * 2 + ["2026-12"] * 2)

    def test_its_cost_and_the_goods_received_back_are_read_anew(self):
        self.run_items()
        self.costs = {"SKU-B": 3100}
        self.receive("SKU-A", "2026-10-05")
        self.later_run()
        lines = self.orders("2026-09")["2609FAKE000001"]["items"]
        self.assertEqual([(i["back_in_stock"], i["cost"]) for i in lines.values()], [(1, 0), (0, 3100)])

    def test_a_month_that_an_older_tool_read_has_no_items(self):
        self.run_items()
        path = self.dir / "out" / "reported.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        del raw["sitegiant"]
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.later_run()
        self.assertEqual({m["month"] for m in self.block()["months"]}, {"2026-10", "2026-11", "2026-12"})

    def test_a_run_without_the_feed_keeps_the_chain(self):
        self.run_sales()
        self.later_run()
        self.assertIn("2609FAKE000001", self.orders("2026-09"))

    def test_what_was_kept_is_checked(self):
        self.run_items()
        path = self.dir / "out" / "reported.json"
        good = json.loads(path.read_text(encoding="utf-8"))
        rows = lambda raw: raw["sitegiant"]["months"]["2026-09"]["Shopee"]  # noqa: E731
        for name, change in (("text", lambda raw: rows(raw)[0].__setitem__(4, "1")), ("short", lambda raw: rows(raw)[0].pop()),
                             ("day", lambda raw: rows(raw)[0].__setitem__(1, "soon")), ("columns", lambda raw: raw["sitegiant"]["columns"].reverse()),
                             ("month", lambda raw: raw["sitegiant"]["months"].update({"September": {}})),
                             ("no such month", lambda raw: raw["sitegiant"]["months"].update({"2026-08": raw["sitegiant"]["months"]["2026-09"]}))):
            with self.subTest(name):
                raw = json.loads(json.dumps(good))
                change(raw)
                path.write_text(json.dumps(raw), encoding="utf-8")
                self.later_run(expect=2)
                self.assertIn("reported.json of the last run cannot be read", self.stderr)

    def test_a_month_that_is_not_its_net_sales_is_never_written(self):
        self.run_items()
        path = self.dir / "out" / "reported.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["months"]["2026-09"]["Shopee"]["net_sales"] += 6
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.later_run(expect=2)
        self.assertIn("2026-09 Shopee", self.stderr)
        self.assertFalse((self.dir / "december").exists())


class RuleTest(unittest.TestCase):
    """The rule by itself, over many made-up orders: whatever goes in, the items add up."""

    def test_shares_add_up_and_never_leave_a_cent(self):
        self.assertEqual(items.shares(100, [1, 1, 1]), [34, 33, 33])
        self.assertEqual(items.shares(-100, [1, 1, 1]), [-33, -33, -34])
        self.assertEqual(items.shares(7, [0, 5]), [0, 7])

    def test_items_always_add_up_to_their_order(self):
        luck = random.Random(520)
        rule = items.ItemRule(9)
        for _ in range(3000):
            goods = items.Goods()
            for n in range(luck.randint(1, 5)):
                goods.sell(f"SKU-{n}", luck.randint(1, 3), luck.choice((0, 917, 4587, 10000, 23303)), luck.choice((0, 730, 5000)))
            for code in goods.sold:
                if luck.random() < 0.2:
                    goods.credit(code, 1)
            goods.bundle = luck.choice((0, 0, 500, 1234))
            goods.fees = luck.choice((0, 1500))
            platform = luck.choice(("Shopee", "Lazada"))
            net = luck.choice((0, 2, 5000, 19999))
            fees = [luck.choice((0, 0, 1, 777, 1499)) for _ in range(7)]
            money = items.OrderMoney(
                platform, "2611FAKE000001", "2026-11-10", True, net + luck.choice((0, 0, 3000)), luck.choice((0, 0, 1, 4500)), net, *fees, luck.random() < 0.3, luck.choice((0, 21800)),
                *(tuple((f"SKU-{luck.randint(0, 5)}", 1, "2026-12-01") for _ in range(luck.randint(0, 2))) for _ in range(2)), "2026-12-01", "")
            split = rule.split(money, goods)
            with self.subTest(money=money, goods=goods.sold):
                self.assertEqual(sum(line.net for line in split.lines), money.net)
                self.assertEqual(money.net - sum(line.fee(name) for line in split.lines for name in FEES), money.payout + split.not_in_payout)
                self.assertTrue(all(line.discounts <= 0 and line.returns <= 0 and line.net >= 0 for line in split.lines) or money.sale > sum(line.price for line in split.lines) - goods.bundle * 1.09)  # else no price explains the sale
                self.assertTrue(all(0 <= line.in_stock <= line.back <= line.back + line.still_sold <= line.units for line in split.lines))
                self.assertTrue(split.notes or not split.not_in_payout)

    def test_one_line_without_a_cost_leaves_the_item_without_one(self):
        for costs in ((None, 3000), (3000, None)):
            goods = items.Goods()
            for cost in costs:
                goods.sell("SKU-A", 1, 10000, cost)
            self.assertIsNone(goods.sold["SKU-A"].cost)

    @staticmethod
    def split(platform="Lazada", refund=0, net=21800, other=0, list_price=21800, returned=(), credited=(), still_sold=()):
        """Two items of 109.00 each, by the rule alone."""
        goods = items.Goods()
        for code in ("SKU-A", "SKU-B"):
            goods.sell(code, 1, 10000, 3000)
        for code in credited:
            goods.credit(code, 1)
        fees = (1000, 0, 0, 0, 0, 0, other)
        return items.ItemRule(9).split(items.OrderMoney(
            platform, "2611FAKE000001", "2026-11-10", True, 21800 - refund, refund, net, *fees, False, list_price, returned, still_sold, "2026-12-01", "said"), goods)

    def test_a_refund_not_shown_takes_the_other_charges_along_on_lazada_only(self):
        """There they are corrections of the fees. Shopee's are for one parcel, such as the fee for checking it."""
        for platform, other in (("Lazada", 200), ("Shopee", 400)):
            split = self.split(platform, net=10900, other=400, returned=(("SKU-A", 1, "2026-12-01"),))
            self.assertEqual([sum(line.fee(name) for line in split.lines) for name in ("commission", "other")], [500, other], platform)

    def test_a_returned_item_is_never_taken_for_a_cancelled_one(self):
        """AutoCount's price is higher by just that item. It is on the return list, so it was delivered."""
        listed = (("SKU-A", 1, "2026-12-01"),)
        for name, refund, back, more in (("returned", 10900, 1, []), ("still_sold", 0, 0, [items.SAID_STILL_SOLD])):
            split = self.split(refund=refund, net=21800 - refund, list_price=10900, credited=("SKU-A",), **{name: listed})
            self.assertEqual([(line.code, line.back) for line in split.lines], [("SKU-A", back), ("SKU-B", 0)], name)
            self.assertEqual(split.notes, [items.SAID_OTHER_PRICE, *more], name)

    def test_a_difference_from_the_payout_without_a_note_is_never_written(self):
        split = self.split(net=10900, returned=(("SKU-A", 1, "2026-12-01"),))
        self.assertTrue(split.not_in_payout and split.notes)
        months, figures = {("2026-11", "Lazada"): [split]}, {("2026-11", "Lazada"): 10000}
        items.block(months, figures, 9, date(2027, 1, 31), date(2027, 1, 31), None)
        split.notes.clear()
        with self.assertRaisesRegex(items.ItemsError, "Lazada order ..0001 do not add up"):
            items.block(months, figures, 9, date(2027, 1, 31), date(2027, 1, 31), None)

    def test_received_goods_are_never_used_twice(self):
        received = items.ReceivedGoods(date(2027, 1, 31), [("SKU-A", date(2026, 12, 10), 1), ("sku-a", date(2026, 12, 30), 1)])
        wants = [("first", "SKU-A", 1, date(2026, 11, 1)), ("second", "SKU-A", 2, date(2026, 12, 5)), ("third", "SKU-A", 1, date(2026, 12, 6))]
        self.assertEqual(received.match(wants), {("first", "SKU-A"): 1, ("second", "SKU-A"): 1})

    def test_the_marketplace_statement_error_is_what_stops_a_run(self):
        self.assertTrue(issubclass(items.ItemsError, ms.StatementError))


if __name__ == "__main__":
    unittest.main()
