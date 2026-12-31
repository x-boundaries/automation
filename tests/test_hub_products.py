"""Whole products in the Hub (#292 rows 132 and 214): what one product is, the same total by product and by item, and the charts of
products, brands and an item's steps on a page in headless Chrome at a computer's and a phone's size, light and dark. The real modules
run on made-up files only; no network. A missing Node or Chrome fails the tests."""

import html
import json
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from tests.test_hub_brands import MadeUp, item_run
from tests.test_sales_margin_desk_top_sellers import ITEM_FIELDS, make_index, run_node
from tests.test_xb_dash_top import run_chrome

DASH = Path(__file__).resolve().parents[1] / "dashboards"
MODULES = ["shared/xb_charts.js", "hub/hub_metrics.js", "hub/hub_fit.js", "sales_margin_desk/top_sellers.js", "hub/hub_shopify.js", "hub/hub_fees.js", "hub/hub_brands.js", "hub/hub_marketplace.js", "hub/hub_orders.js", "hub/hub_notes.js", "hub/hub_words.js"]
STYLES = ["shared/xb_look.css", "hub/hub_look.css", "shared/xb_charts.css"]


def index(rows, stock=()):
    """rows: (code, brand, category, style number, style name, gender, colour, size)."""
    out = make_index([(c, "Made-up " + c, "FAKE", b, cat, size, None, colour, no, name) for c, b, cat, no, name, g, colour, size in rows], list(stock))
    for r, row in zip(out["items"], rows):
        r[ITEM_FIELDS.index("gender")] = row[5]
    return out


# One shirt in two spellings and two numbers, one number at two brands, a name that is only a category's word, and items without a name or a number.
RULE = [("TEE-M1", "AA", "TEES", "T10", "MENS 260 CREWE", "M", "Red", "S"), ("TEE-M2", "AA", "TEES", "T10", "Men\u2019s 260 Crew", "M", "Red", "M"), ("TEE-M3", "AA", "TEES", "T10", "Other Words", "M", "Red", "L"),
        ("TEE-W1", "AA", "SHIRTS", "T11", "WOMENS 260 CREW", "W", "Blue", "S"), ("TEE-N", "AA", "TEES", "", "260 Crew", "U", "", ""), ("ODD", "AA", "TEES", "T12", "OTHER WORDS", "U", "", ""),
        ("CUP-A", "BB", "CUPS", "T10", "Cup", "U", "", ""), ("CUP-B", "BB", "CUPS", "T20", "CUPS", "U", "", ""), ("CUP-C", "BB", "CUPS", "T21", "Cups", "U", "", ""), ("LONE", "AA", "TEES", "", "", "U", "", ""), ("NOBRAND", "", "TEES", "T10", "260 Crew", "U", "", "")]


def rule(rows=RULE, codes=None):
    codes = codes or [r[0] for r in rows] + ["NOT-THERE"]
    days = {"items": codes, "of": True}
    return {c: x for c, x in zip(codes, run_node({"itemDays": None, "index": index(rows), "calls": [{"fn": "products", "codes": days["items"]}]})[0])}


class OneProduct(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.of = rule()

    def same(self, *codes):
        return len({self.of[c]["key"] for c in codes}) == 1

    def test_one_number_of_a_brand_is_one_product_also_in_two_spellings(self):
        self.assertTrue(self.same("TEE-M1", "TEE-M2", "TEE-M3"))

    def test_the_mens_and_the_womens_number_of_one_name_are_one_product(self):
        self.assertTrue(self.same("TEE-M1", "TEE-W1"))
        self.assertEqual({self.of[c]["name"].upper() for c in ("TEE-M1", "TEE-W1")}, {"260 CREW"}, "the name of both has no Men's or Women's")
        two = rule([("A", "AA", "TEES", "T10", "MENS 260 CREWE", "M", "", ""), ("B", "AA", "TEES", "T11", "WOMENS 260 CREW", "W", "", "")])
        self.assertEqual((two["A"]["key"], two["A"]["name"]), (two["B"]["key"], "260 CREWE"), "also when each number has a spelling of its own and no item has the bare name")

    def test_one_odd_spelling_in_a_number_joins_no_other_product(self):
        self.assertFalse(self.same("TEE-M3", "ODD"))

    def test_the_same_number_at_two_brands_is_two_products(self):
        self.assertFalse(self.same("TEE-M1", "CUP-A"))
        self.assertEqual((self.of["CUP-A"]["key"], self.of["CUP-A"]["name"]), ("P|BB|CUP", "Cup"), "nor does it take the other brand's name")

    def test_a_name_that_is_only_the_word_for_a_category_joins_nothing(self):
        self.assertFalse(self.same("CUP-B", "CUP-C"))
        self.assertEqual([self.of[c]["alone"] for c in ("CUP-B", "CUP-C")], [False, False], "their numbers still say which product they are")

    def test_an_item_without_a_number_goes_by_its_name(self):
        self.assertTrue(self.same("TEE-N", "TEE-M1"))

    def test_an_item_without_a_name_and_number_a_brand_or_a_place_in_the_list_stands_alone(self):
        for c in ("LONE", "NOBRAND", "NOT-THERE"):
            self.assertEqual((self.of[c]["key"], self.of[c]["alone"]), ("I|" + c, True))
        self.assertEqual(self.of["LONE"]["name"], "Made-up LONE")

    def test_the_order_of_the_list_changes_nothing(self):
        back = rule(RULE[::-1])
        self.assertEqual({c: (x["key"], x["name"]) for c, x in back.items()}, {c: (x["key"], x["name"]) for c, x in self.of.items()})

    def test_a_sign_that_makes_another_model_parts_two_products(self):
        """A plus, and any sign between two digits: a point, a dash or a slash."""
        for one, other in (("Stove 2", "Stove 2+"), ("Flask 1.5L", "Flask 15L"), ("Hut 1/2", "Hut 12"), ("Bag 3-4", "Bag 34"), ("Lamp 2.5", "Lamp 2-5")):
            two = rule([("A", "AA", "GEAR", "T1", one, "U", "", ""), ("B", "AA", "GEAR", "T2", other, "U", "", "")])
            self.assertNotEqual(two["A"]["key"], two["B"]["key"], one + " and " + other)
        for one, other in (("Ski+ Sock", "SKI+SOCK"), ("Flask 1.5L", "FLASK 1.5 L"), ("Bag 3-4", "Bag 3 - 4"), ("T-Shirt (V.2)", "T Shirt V 2"), ("Hat, Wool", "Hat Wool")):
            two = rule([("A", "AA", "GEAR", "T1", one, "U", "", ""), ("B", "AA", "GEAR", "T2", other, "U", "", "")])
            self.assertEqual(two["A"]["key"], two["B"]["key"], "one name in two spellings: " + one)

    def test_a_name_written_with_and_without_an_s_is_one_product(self):
        for one, other in (("260 Tech Top LS Crewe", "260 Tech Tops LS Crew"), ("Trail Glove", "TRAIL GLOVES"), ("Kids Cap", "Kid's Caps")):
            two = rule([("A", "AA", "GEAR", "T1", one, "U", "", ""), ("B", "AA", "GEAR", "T2", other, "U", "", "")])
            self.assertEqual(two["A"]["key"], two["B"]["key"], one + " and " + other)

    def test_an_s_that_makes_another_name_or_model_parts_two_products(self):
        for one, other in (("Lamp 25GT", "Lamp 25GTS"), ("Lamp XT5", "Lamp XTS5"), ("Gas Can", "Ga Can"), ("Pas Cup", "Pa Cup"), ("Cross Bag", "Cros Bag"), ("Tech Top", "Tech Stop"), ("Glove", "Glover")):
            two = rule([("A", "AA", "GEAR", "T1", one, "U", "", ""), ("B", "AA", "GEAR", "T2", other, "U", "", "")])
            self.assertNotEqual(two["A"]["key"], two["B"]["key"], one + " and " + other)
        two = rule([("A", "AA", "GEAR", "T1", "Trail Glove", "U", "", ""), ("B", "BB", "GEAR", "T2", "Trail Gloves", "U", "", "")])
        self.assertNotEqual(two["A"]["key"], two["B"]["key"], "two brands")

    def test_a_style_for_kids_is_a_product_of_its_own(self):
        two = rule([("A", "AA", "TEES", "T1", "MENS 260 CREW", "M", "", ""), ("K", "AA", "TEES", "T2", "KIDS 260 CREW", "K", "", ""), ("S", "AA", "TEES", "T3", "KID'S 260 CREW", "K", "", "")])
        self.assertEqual(len({x["key"] for c, x in two.items() if c in ("A", "K")}), 2)
        self.assertNotEqual(two["A"]["key"], two["S"]["key"])

    def test_a_style_number_in_small_letters_is_the_same_number(self):
        two = rule([("A", "AA", "TEES", "T30", "Vest", "U", "", ""), ("B", "AA", "TEES", "T30", "Vest", "U", "", ""), ("C", "aa", "TEES", " t30", "Other Words", "U", "", "")])
        self.assertEqual(two["A"]["key"], two["C"]["key"])

    def test_a_product_for_one_side_only_keeps_that_word_in_its_name(self):
        self.assertEqual(rule([r for r in RULE if r[0] == "TEE-W1"])["TEE-W1"]["name"], "WOMENS 260 CREW")


class Shop(MadeUp):
    """MadeUp with an item list: a jacket for men and one for women, a number at two brands, a cap without a name and number, a brand sold at
    a loss, one that only came back, and small brands enough that not all fit in the chart."""
    ITEMS = MadeUp.ITEMS + [["LOSS", "Made-up Gloves", "GLOVES", "ZZ EPSILON", "FAKE"], ["BACK", "Made-up Belt", "BELTS", "ZZ DELTA", "FAKE"]] + [["TINY-%d" % n, "Made-up Pin %d" % n, "PINS", "ZZ TINY %d" % n, "FAKE"] for n in range(12)]
    LIST = [("JACKET-M", "ZZ ALPHA", "JACKETS", "J-10", "MENS MADE-UP JACKET", "M", "Red", "M"), ("JACKET-L", "ZZ ALPHA", "COATS", "J-11", "Women's Made-up Jacket", "W", "Blue", "L"), ("CAP-ONE", "ZZ BETA", "CAPS", "", "", "U", "", ""),
            ("SOCK-S", "ZZ BETA", "SOCKS", "J-10", "Made-up Socks", "U", "Grey", "S"), ("WARMER", "ZZ GAMMA", "CAPS", "W-1", "Made-up Warmer", "U", "", ""), ("LOSS", "ZZ EPSILON", "GLOVES", "G-1", "Made-up Gloves", "U", "", "One"),
            ("BACK", "ZZ DELTA", "BELTS", "B-1", "Made-up Belt", "U", "", "")] + [("TINY-%d" % n, "ZZ TINY %d" % n, "PINS", "P-%d" % n, "Made-up Pin", "U", "", "") for n in range(12)]

    def __init__(self):
        super().__init__()
        at = (date(2026, 10, 20) - date(2026, 8, 1)).days
        row = lambda item, units, net, cost, back=0: [at, 2, item, units, net + back, 0, net, cost, 0, 0, 1 if back else 0, back, None]  # noqa: E731
        self.days["rows"] += [row(6, 2, 40000, 52000), row(7, -1, -2500, -1000, 0)] + [row(8 + n, 1, net, net * 2 // 5) for n, net in enumerate([200, 400, 600, 800] + list(range(1400, 2200, 100)))]
        self.index = index(self.LIST)

    def run(self, *calls, net=None, all_=()):
        return item_run(self.days, self.feed, self.net if net is None else net, list(calls), all_, index=self.index)


    def more(self, code, brand, number, name):
        """One more item, in the sales file and in the list -> its place."""
        self.days["items"].append([code, "Item " + code, "CAPS", brand, "FAKE"])
        self.LIST = self.LIST + [(code, brand, "CAPS", number, name, "U", "", code)]
        self.index = index(self.LIST)
        return len(self.days["items"]) - 1

    def in_store(self, item, units, net, cost, back=0, day=21):
        """A line of the MG store: a sale, a gift (net 0) or a return (units and net below 0, back = units that came back)."""
        self.days["rows"].append([(date(2026, 10, day) - date(2026, 8, 1)).days, 2, item, units, 0 if back else net, 0, net, cost, 0, 1 if not net else 0, back, -net if back else 0, None])

    def online(self, code, price, cost):
        """An order of one unit on Lazada, with GST. cost None = none in AutoCount."""
        self.orders.append(("Lazada", "MORE-%d" % len(self.orders), "2026-10-12", [[code, 1, 0, 0, price, 0, 0, 0, 0, 0, 0, 0, 0, cost]]))
        self.net = self.file(self.orders)


def plain(h):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h))).strip()


def total_row(h, table):
    """The total of a table, by column title, in cents."""
    t = re.search(r'<table id="%s".*?</table>' % table, h, re.S).group(0)
    heads = [re.sub(r" [\u2191\u2193]$", "", plain(x)) for x in re.findall(r"<th[ >].*?</th>", t.split("</thead>")[0])]
    cells = [plain(x) for x in re.findall(r"<td.*?</td>", re.search(r'<tr class="total">.*?</tr>', t, re.S).group(0))]
    return {k: round(float(v.replace(",", "")) * 100) if re.fullmatch(r"-?[\d,]+\.\d\d", v) else v for k, v in zip(heads, cells)}


OCT = {"month": "2026-10", "channel": "all"}
TOP = {"from": "2026-10-01", "to": "2026-10-31"}


class SameTotals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Shop()

    def test_top_sellers_by_product_is_the_same_to_the_cent_as_by_item(self):
        keys = ("units", "sales", "cost", "fees")
        for chans in ([], ["marketplace"], ["mg_pos"]):
            by = {g: self.fx.run(dict(TOP, fn="top", groupBy=g, channels=chans))[0] for g in ("product", "category", "brand")}
            totals = [{k: v["total"][k] for k in keys} for v in by.values()]
            self.assertEqual(totals, [totals[0]] * 3)
            lines = by["product"]["groups"]
            self.assertEqual({k: sum(g[k] for g in lines) for k in keys}, totals[0])
            self.assertEqual({k: sum(s[k] for g in lines for p in g["products"] for s in p["skus"]) for k in keys}, totals[0])
            sold = [s["code"] for g in lines for p in g["products"] for s in p["skus"]]
            self.assertEqual(sorted(sold), sorted(s["code"] for g in by["category"]["groups"] for p in g["products"] for s in p["skus"]), "no item is dropped")
            self.assertEqual(len(sold), len(set(sold)), "and none counts twice")

    def test_a_style_for_men_and_women_in_two_categories_is_one_line(self):
        v = self.fx.run(dict(TOP, fn="top", groupBy="product"))[0]
        self.assertEqual([len(g["products"]) for g in v["groups"]], [1] * len(v["groups"]))
        jacket = next(g for g in v["groups"] if "JACKET" in g["key"])
        self.assertEqual([[s["code"] for s in st["list"]] for st in sorted(jacket["products"][0]["styles"], key=lambda s: s["key"])], [["JACKET-M"], ["JACKET-L"]])
        self.assertEqual(jacket["units"], sum(s["units"] for s in jacket["products"][0]["skus"]))
        self.assertEqual(v["issues"]["splitStyles"], [], "by product there is nothing to split")

    def test_items_without_a_name_and_number_are_counted_in_words(self):
        for call in (dict(TOP, fn="topHtml", groupBy="product", sel={"groupBy": "product"}), dict(OCT, fn="html", sel={})):
            h = re.sub(r"<[^>]+>", " ", self.fx.run(call)[0])
            self.assertIn("1 item has no style name or number in AutoCount, so it has a line of its own.", h)

    def test_products_of_items_and_brands_add_up_to_its_items(self):
        for channel in ("all", "marketplace", "Shopee", "mg"):
            v, rows = self.fx.run(dict(OCT, fn="view", channel=channel), dict(OCT, fn="products", channel=channel))
            for k in ("units", "net", "cost", "fees", "price", "discounts", "returns", "noCost"):
                self.assertEqual(sum(r[k] or 0 for r in rows), sum(i[k] or 0 for i in v["items"]), (channel, k))
            self.assertEqual(sorted(c for r in rows for c in r["codes"]), sorted(i["code"] for i in v["items"]))
            for r in rows:
                for part, t in r["by"].items():
                    self.assertEqual(t["net"], sum(i["by"][part]["net"] for i in v["items"] if i["code"] in r["codes"] and part in i["by"]))

    def test_both_pages_call_the_same_items_one_product(self):
        top, rows = self.fx.run(dict(TOP, fn="top", groupBy="product"), dict(OCT, fn="products"))
        self.assertEqual({g["key"]: g["units"] for g in top["groups"]}, {r["key"]: r["units"] for r in rows})

    def test_the_pages_open_with_products(self):
        items, brands = self.fx.run(dict(OCT, fn="html", sel={}), dict(OCT, fn="html", sel={"tab": "brands"}))
        self.assertIn('data-ipanel="products"', items)
        self.assertIn('data-ipanel="brands"', brands)
        self.assertEqual(run_node({"calls": [{"fn": "groups"}]})[0][0][0], "product")

    def test_a_brand_without_a_cost_is_called_a_ring_only_where_the_chart_draws_it(self):
        fx = Shop()
        first, many = "No cost in AutoCount for ZZ GAMMA: a dashed ring, and left out of the margin of all brands.", "No cost in AutoCount for ZZ GAMMA: left out of the margin of all brands."
        self.assertIn(first, fx.run(dict(OCT, fn="html", sel={"tab": "brands"}))[0])
        for r in fx.days["rows"][-4 - 8:]:
            r[4], r[6] = r[4] + 2000, r[6] + 2000       # every small brand now sells more than it, so it is not one of the twelve
        self.assertIn(many, fx.run(dict(OCT, fn="html", sel={"tab": "brands"}))[0])

    def test_the_chart_says_no_share_over_the_whole_when_much_came_back(self):
        fx, call = Shop(), dict(TOP, fn="topHtml", groupBy="product", sel={"groupBy": "product"})
        self.assertRegex(fx.run(call)[0], r"first 10 of \d+ products by units, \d\d?% of all units here<")
        back = next(r for r in fx.days["rows"] if r[2] == 7)
        back[3] -= fx.run(dict(TOP, fn="top", groupBy="product"))[0]["total"]["units"] - 1        # one unit is left in all
        self.assertRegex(fx.run(call)[0], r"first 10 of \d+ products by units<")
        self.assertNotIn("of all units here", fx.run(call)[0])

    def test_an_opened_product_shows_its_styles_sizes_and_orders(self):
        key = "P|ZZ ALPHA|MADEUPJACKET"
        h = self.fx.run(dict(OCT, fn="html", sel={"open": key}))[0]
        row = re.search(r'<tr class="item" data-openi="%s".*?</tr>' % re.escape(key), h).group(0)
        self.assertIn("made-up jacket", re.sub(r"<[^>]+>", " ", row).lower())
        sizes = h.split('data-tkey="itemSizes"')[1].split("</table>")[0]
        words = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", sizes))
        for said in ("MENS MADE-UP JACKET \u00b7 Men \u00b7 J-10", "Women's Made-up Jacket \u00b7 Women \u00b7 J-11", "Red \u00b7 M", "Blue \u00b7 L"):
            self.assertIn(said, words)
        self.assertIn("SHOPEE-2026-10", h, "its orders")

    def test_ask_claude_gets_the_products_once(self):
        items, top = self.fx.run(dict(OCT, fn="productSnap"), dict(TOP, fn="topSnap", groupBy="product"))
        self.assertEqual(items["products_listed"].split(" ")[0], str(len(items["products"])))
        jacket = next(p for p in items["products"] if "J-11" in p["style_numbers"])
        self.assertEqual((sorted(jacket["style_numbers"].split(", ")), jacket["sizes_and_colours"]), (["J-10", "J-11"], 2))
        self.assertIsInstance(top["rows"], str)
        self.assertEqual(sorted(top["top_products"][0]["style_code"].split(", ")), ["J-10", "J-11"])


class ACostThatIsMissing(unittest.TestCase):
    """A size without a cost in AutoCount beside one that has it: the cost that is known stays in every total."""

    def totals(self, fx):
        """[cost, profit] of the same items by product, single item, brand and in Top sellers."""
        products, items, view, top = fx.run(dict(OCT, fn="html", sel={"tab": "products"}), dict(OCT, fn="html", sel={"tab": "items"}), dict(OCT, fn="view"), dict(TOP, fn="top", groupBy="product"))
        t, all_ = top["total"], view["together"]["total"]
        return {"products": [total_row(products, "items")[k] for k in ("Cost", "Profit")], "items": [total_row(items, "items")[k] for k in ("Cost", "Profit")],
                "brands": [all_["cost"], all_["profitAfterFees"]], "top": [t["cost"], t["sales"] - t["cost"] + t["fees"]]}

    def test_every_total_has_the_cost_of_the_other_sizes(self):
        before = self.totals(Shop())
        self.assertEqual(list(before.values()), [before["top"]] * 4)
        cases = {"another size given away": ("WARMER-2", 1, 0, 800, 0), "another size came back": ("WARMER-2", -1, -500, -200, 1), "the same size given away": ("WARMER", 1, 0, 300, 0)}
        for name, (code, units, net, cost, back) in cases.items():
            fx = Shop()
            at = fx.more(code, "ZZ GAMMA", "W-1", "Made-up Warmer") if code == "WARMER-2" else 5
            fx.in_store(at, units, net, cost, back)
            want = [before["top"][0] + cost, before["top"][1] + net - cost]
            row = next(r for r in fx.run(dict(OCT, fn="products"))[0] if r["brand"] == "ZZ GAMMA")
            with self.subTest(name):
                self.assertEqual((row["without"], row["margin"], row["profitAfterFees"]), (True, None, None), "the line itself still has no margin and no profit")
                self.assertEqual(self.totals(fx), {k: want for k in before})

    def test_the_steps_of_a_product_have_the_cost_of_every_channel(self):
        fx = Shop()
        at = fx.more("WARMER-2", "ZZ GAMMA", "W-1", "Made-up Warmer")
        fx.online("WARMER-2", 0, 800)                    # given away on Lazada, where the other size has no cost
        fx.in_store(at, 1, 20000, 7000)
        h, rows = fx.run(dict(OCT, fn="html", sel={"open": "P|ZZ GAMMA|MADEUPWARMER"}), dict(OCT, fn="products"))
        steps = {plain(r).rsplit(" ", 1)[0].split(" ")[0]: plain(r) for r in re.findall(r"<tr.*?</tr>", h.split('data-tkey="itemSteps"')[1].split("</table>")[0], re.S)}
        self.assertEqual(steps["Cost"], "Cost No cost -70.00 -78.00")
        self.assertEqual(next(r["cost"] for r in rows if r["brand"] == "ZZ GAMMA"), 7800)

    def test_the_steps_of_an_item_without_a_cost_say_so_and_show_no_profit(self):
        h = plain(Shop().run(dict(OCT, fn="html", sel={"open": "P|ZZ GAMMA|MADEUPWARMER"}))[0].split('data-xbc="itemSteps"')[1].split("data-tkey=")[0])
        self.assertIn("No cost in AutoCount", h)
        self.assertRegex(h, r"Profit .*Not known without a cost")
        self.assertNotIn("9.08", h, "the net sale less the fee is no profit")

    def test_a_loss_at_the_end_of_the_steps_is_called_a_loss(self):
        loss, gain = (plain(h.split('data-xbc="itemSteps"')[1].split("data-tkey=")[0]) for h in Shop().run(*(dict(OCT, fn="html", sel={"open": k}) for k in ("P|ZZ EPSILON|MADEUPGLOVE", "P|ZZ ALPHA|MADEUPJACKET"))))
        self.assertRegex(loss, r"Profit -120\.00 Loss")
        self.assertNotIn("Loss", gain)

    def test_a_cost_that_is_missing_is_last_when_the_list_is_sorted_by_cost(self):
        fx = Shop()
        fx.in_store(fx.more("WARMER-2", "ZZ GAMMA", "W-1", "Made-up Warmer"), 1, 0, 800)
        for d in (1, -1):
            self.assertEqual(fx.run(dict(OCT, fn="products", sel={"sort": "cost", "dir": d}))[0][-1]["brand"], "ZZ GAMMA")

    def test_the_bars_of_a_brand_add_up_to_it(self):
        fx = Shop()
        for n in range(5):
            fx.in_store(fx.more("MANY-%d" % n, "ZZ MANY", "M-%d" % n, "Many %s" % "ABCDE"[n]), 1, 50000 + n * 10000, 20000)
        fx.in_store(fx.more("MANY-5", "ZZ MANY", "M-5", "Many F"), 1, 20000, 5000)
        fx.more("MANY-6", "ZZ MANY", "M-6", "Many G")
        fx.in_store(fx.more("MANY-7", "ZZ MANY", "M-6", "Many G"), 1, 0, 800)
        fx.online("MANY-6", 1090, None)
        pick = {"brands": {"line": "ZZ MANY"}}
        few, all_, v = fx.run(dict(OCT, fn="html", sel={"tab": "brands", "sides": pick}), dict(OCT, fn="html", sel={"tab": "brands", "sides": {"brands": dict(pick["brands"], all=True)}}), dict(OCT, fn="view"))
        best = lambda h: [plain(x) for x in re.findall(r'<button[^>]*data-xbc-key="itemLinesBest:brands\|P\|ZZ MANY[^>]*>.*?</button>', h, re.S)]  # noqa: E731
        self.assertEqual((len(best(few)), len(best(all_))), (5, 7), "the first five, the rest one press away")
        self.assertIn("Show all 7 products", plain(few))
        self.assertEqual(sum(round(float(re.search(r"S\$(-?[\d,]+\.\d\d)", x).group(1).replace(",", "")) * 100) for x in best(all_)), next(b["net"] for b in v["together"]["brands"] if b["brand"] == "ZZ MANY"))
        self.assertIn("no cost", best(all_)[-1])


class TheListOfProducts(unittest.TestCase):
    def test_a_column_title_sorts_the_products_both_ways(self):
        fx = Shop()
        for key in ("units", "net", "cost", "code"):
            for d in (1, -1):
                h, rows = fx.run(dict(OCT, fn="html", sel={"sort": key, "dir": d}), dict(OCT, fn="products", sel={"sort": key, "dir": d}))
                self.assertEqual([html.unescape(k) for k in re.findall(r'data-openi="([^"]+)"', h)], [r["key"] for r in rows], (key, d))
                known = [r[key] for r in rows if not (key == "cost" and r["without"])]
                self.assertEqual(known, sorted(known, key=(lambda x: x.lower()) if key == "code" else None, reverse=d < 0), (key, d))
                self.assertGreater(len(set(known)), 5)

    def test_the_search_finds_a_product_by_its_style_name(self):
        fx = Shop()
        fx.more("ZZ-9", "ZZ GAMMA", "N-9", "Northern Light")
        fx.in_store(len(fx.days["items"]) - 1, 1, 5000, 2000)
        self.assertNotIn("northern", json.dumps(fx.days["items"]).lower(), "only the item list has the name")
        for tab in ("products", "items"):
            h = fx.run(dict(OCT, fn="html", sel={"tab": tab, "query": " northern l"}))[0]
            self.assertEqual(len(re.findall(r"data-openi=", h)), 1, tab)

    def test_the_best_selling_style_is_the_first_under_a_product(self):
        for item, first in ((0, "Men"), (1, "Women")):
            fx = Shop()
            fx.in_store(item, 500, 900000, 300000)
            key = "P|ZZ ALPHA|MADEUPJACKET"
            page, top = fx.run(dict(OCT, fn="html", sel={"open": key}), dict(TOP, fn="topHtml", groupBy="product", sel={"groupBy": "product", "open": {}, "openP": {"g|" + key + "|" + key: True}}))
            for h in (page.split('data-tkey="itemSizes"')[1].split("</table>")[0], top):
                self.assertEqual(re.findall("\u00b7 (Men|Women) \u00b7", plain(h))[0], first)


class BrandsWithoutADot(unittest.TestCase):
    def says(self, fx, channel="all"):
        return [plain(x) for x in re.findall(r'<p class="facts">.*?</p>', fx.run(dict(OCT, fn="html", channel=channel, sel={"tab": "brands"}))[0]) if "In the table only" in x]

    def test_a_brand_that_was_given_away_is_not_said_to_have_come_back(self):
        fx = Shop()
        fx.in_store(fx.more("GIFT-1", "ZZ GIFTS", "F-1", "Gift"), 3, 0, 90)
        both = fx.more("BOTH-1", "ZZ BOTH", "F-2", "Both")
        fx.in_store(both, 2, 0, 50)
        fx.in_store(both, -1, -700, -300, 1)
        even = fx.more("EVEN-1", "ZZ EVEN", "F-3", "Even")
        fx.in_store(even, 1, 900, 300)
        fx.in_store(even, -1, -900, -300, 1, day=22)
        for channel in ("all", "mg"):
            self.assertEqual(self.says(fx, channel), ["In the table only, because no sales are left after returns: ZZ EVEN, ZZ BOTH, ZZ DELTA.", "In the table only, because all of it was given away: ZZ GIFTS."], channel)

    def test_nothing_is_said_of_a_reason_that_no_brand_has(self):
        self.assertEqual(self.says(Shop()), ["In the table only, because no sales are left after returns: ZZ DELTA."])

    def test_the_scale_of_the_margins_starts_at_nothing(self):
        fx = Shop()
        fx.days["rows"] = [r for r in fx.days["rows"] if r[2] != 6]           # without the brand at a loss every margin is far over 0%
        h, v = fx.run(dict(OCT, fn="html", sel={"tab": "brands"}), dict(OCT, fn="view"))
        self.assertGreater(min(b["margin"] for b in v["together"]["brands"] if b["net"] > 0 and not b["without"]), .3)
        self.assertEqual(re.findall(r'xbc-level[^>]*style="bottom:(.*?)"[^>]*><span>(\d+%)', h)[0], ("0px", "0%"))


# The two pages as the Hub draws them: again on every press, with the charts' own listener. __WORK__ is what is done and noted there.
PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>__CSS__
* { box-sizing: border-box; } :root { --surface: #fff; --sunk: #f1eee4; --ink: #1c1d1d; --muted: #6b6661; --line: #e3dfd2; --line-strong: #8c867d; --accent: #0f1e3d; --accent-soft: #edf1f9; --crit: #b3261e; --crit-soft: #fbe4e2; --navy: #0f1e3d; --on-navy: #fff; --on-navy-muted: #c3d8f6; }
:root[data-theme="dark"] { --surface: #1e1c1b; --sunk: #262422; --ink: #e8e8e1; --muted: #a8a29a; --line: #34312e; --line-strong: #6e6862; --accent: #c3d8f6; --accent-soft: #2a2f3a; --crit: #f28b82; --crit-soft: #3a2422; }
body { margin: 0; padding: 0 16px; background: var(--surface); color: var(--ink); } .seg button, .linkbtn { min-height: 32px; }</style>
<script>if (window.name.includes("dark")) document.documentElement.dataset.theme = "dark";</script><div id="view"></div><script>__JS__</script><script>
(async () => {
  const job = __JOB__, out = window.__xbt_result = {}, errors = [], view = document.getElementById("view"), tick = () => new Promise((r) => setTimeout(r, 20));
  addEventListener("error", (e) => errors.push(e.message));
  while (innerWidth + "px" !== frameElement.style.width) await tick();
  const HM = XBHubMetrics, HB = XBHubBrands, TS = XBTopSellers, XC = XBCharts, M = XBHubMarketplace, N = XBHubNotes, W = XBHubWords;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const sh = M.shared(job.days, job.feed, M.items(job.net, M.parse(job.net))), model = HM.parseItemDays(sh.days), ts = TS.parseItemDays(sh.days), ix = TS.parseStockIndex(job.index, null), rows = HB.rows(sh.days, model), cat = HB.catalogue(ts.items, ix, TS.products(ix));
  const ui = { esc, charts: XC, styles: TS.styles, grids: TS.grids, words: TS.WORDS, tbar: (t, r) => '<div class="tbar">' + (t ? "<h3>" + t + "</h3>" : "<span></span>") + '<div class="tbar-r">' + (r || "") + "</div></div>", moreBtn: () => "", moreCls: () => "", shortCls: () => "", allBtn: () => "", isAll: () => true, cls: (v) => (v < 0 ? " neg" : ""), arrow: (c) => (c == null ? "" : (c * 100).toFixed(1) + "%"),
    seg: (a, list, on, name) => '<div class="seg" role="group" aria-label="' + name + '">' + list.map((x) => '<button type="button" ' + a + '="' + x[0] + '" aria-pressed="' + (x[0] === on) + '">' + x[1] + "</button>").join("") + "</div>", guide: () => "", time: (t) => t };
  const from = TS.dayNum("2026-10-01"), to = TS.dayNum("2026-10-31"), topOf = (o) => TS.buildView(ts, ix, Object.assign({ from, to, channels: [], groupBy: "product", query: "" }, o)), itemsOf = (channel) => HB.view({ model, rows, shared: sh, catalogue: cat, raw: job.feed, month: "2026-10", channel, compare: true });
  let tv = topOf({}), iv = itemsOf("all");
  const span = { from, to, picked: false, keep: () => true }, sel = { groupBy: "product", sort: "units", dir: -1, open: {}, openP: {}, side: {}, channels: "All channels" }, isel = { tab: "brands", open: "", sides: {} };
  let on = "top";
  const fit = XBHubFit.watch({ view });
  const draw = () => {
    const key = document.activeElement && document.activeElement.getAttribute("data-xbc-key");
    view.innerHTML = on === "top" ? TS.html(tv, sel, Object.assign({}, ui, { under: () => "", panel: (p) => HB.panel(rows, sh, Object.assign({ codes: p.skus.map((x) => x.code), id: "top|" + p.key, order: "", channels: HB.channels(model, job.feed.platforms) }, span), ui) })) : HB.html(iv, isel, ui);
    const again = key && [...view.querySelectorAll("[data-xbc-key]")].find((e) => e.getAttribute("data-xbc-key") === key); if (again) again.focus({ preventScroll: true }); fit();
  };
  XC.sides(view, TS.CHART, () => sel.side, draw); XC.sides(view, HB.CHARTS.lines, (list) => HB.sideIn(isel.sides, list), draw);
  XC.listen(view, HB.CHARTS.brands, { pick: (k) => { const id = HB.pickBrand(isel.sides, k); draw(); XC.bring(view, id); }, view: draw });
  XC.listen(view, HB.CHARTS.steps, { pick: () => {}, view: draw });
  const box = (e) => { const r = e.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height, text: e.textContent }; }, all = (q) => [...view.querySelectorAll(q)], seen = (q) => all(q).filter((e) => e.getClientRects().length).map(box);
  const wide = () => [document.documentElement.scrollWidth - innerWidth, ...all(".xbc").map((e) => e.scrollWidth - e.clientWidth)], words = (e) => e.innerText.replace(/\\s+/g, " ");
  window.show = { top: () => { on = "top"; draw(); }, brands: () => { on = "items"; isel.tab = "brands"; draw(); }, products: (open) => { on = "items"; isel.tab = "products"; isel.open = open; draw(); }, sel, isel, all };
  const press = (v) => all("[data-xbc-view]").find((b) => b.getAttribute("data-xbc-view").endsWith("|" + v)).click(), bar = (q) => all(q).map((e) => ({ words: words(e), bars: [...e.querySelectorAll(".xbc-bar")].map(box), high: e.getBoundingClientRect().height }));
  const cells = (row) => [...row.cells].map((c) => c.innerText.replace(/\\s+/g, " ").trim()), look = (e) => getComputedStyle(e);
  try {
__WORK__  } catch (e) { out.error = String(e.stack || e); }
  out.errors = errors; window.__xbt_done = true;
})();
</script>"""

WORK = """    draw();
    const alpha = () => all('[data-xbc="topLines"] > [data-xbc-key]').find((e) => e.getAttribute("data-xbc-key").includes("ALPHA"));
    out.top = { bars: bar('[data-xbc="topLines"] > .xbc-row'), says: words(all(".panel-head .note")[0]), wide: wide(), hidden: look(all("table.top")[0].closest(".scroll")).visibility, fill: look(all(".xbc-bar")[0]).backgroundColor, sheet: all("table.top:not([data-noexport])").length };
    if (alpha().getAttribute("aria-expanded") !== "true") alpha().click();
    const fold = (text) => all(".xbc-panel .xbc-link").find((b) => b.textContent.startsWith(text)).click(); fold("Every figure"); fold("Each step");
    out.opened = { open: all(".xbc-panel").length, lines: all('tr.prod[aria-expanded="true"]').length, words: words(all(".xbc-panel")[0]), wide: wide(), steps: bar('[data-xbc="itemSteps"] .xbc-row') };
    all("[data-xbc-view]").find((b) => b.getAttribute("data-xbc-view") === "itemSteps|table").click(); out.stepTable = [...all(".xbc-panel table.in:not(.top *)")].flatMap((t) => [...t.tBodies[0].rows].map(cells));
    all("[data-xbc-view]").find((b) => b.getAttribute("data-xbc-view") === "itemSteps|chart").click();
    alpha().click(); out.closed = [all(".xbc-panel").length, all('[data-xbc="topLines"] > [aria-expanded=true]').length];
    press("table"); out.topTable = { bars: all('[data-xbc="topLines"]').length, shown: look(all("table.top")[0].closest(".scroll")).visibility, rows: all("table.top tr.prod").map(cells), total: cells(all("table.top tr.total")[0]) }; press("chart");
    show.brands();
    out.brands = { says: all(".facts, .say").map(words), wide: wide(), dots: all(".xbc-dot").map((e) => { const p = e.querySelector(".xbc-point"); return { name: e.getAttribute("data-xbc-key").split("|").pop(), said: e.getAttribute("aria-label"), point: box(p), hit: box(e), fill: look(p).backgroundColor, edge: look(p).borderTopStyle }; }),
      tags: seen(".xbc-tag"), lineName: seen(".xbc-linename"), levels: all(".xbc-level").map((e) => [e.textContent, box(e).bottom]), line: [box(all(".xbc-line")[0]).bottom, look(all(".xbc-line")[0]).borderBottomStyle], noroom: seen(".xbc-noroom").map((x) => x.text), stops: all(".xbc-dot").filter((e) => e.tabIndex === 0).length, high: box(all("[data-xbc-view]")[0]).height };
    all(".xbc-dot")[0].focus(); document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, cancelable: true })); out.next = document.activeElement.getAttribute("data-xbc-key");
    all(".xbc-dot")[0].click(); out.dotOpens = all(".xbc-panel").length; out.best = { rows: bar('[data-xbc^="itemLinesBest"] > .xbc-row').map((x) => x.words), head: words(all(".xbc-panel h3")[0]), open: all(".xbc-dot[aria-expanded=true]").length, wide: wide(), see: all("[data-ibrand]").map((e) => e.getAttribute("data-ibrand")) };
    press("table"); out.brandTable = { dots: all(".xbc-dot").length, rows: all("#brandsAll tbody tr").map(cells) }; press("chart");
"""


def page(fx, work=WORK):
    js = "\n".join((DASH / m).read_text(encoding="utf-8") for m in MODULES)
    job = json.dumps({"days": fx.days, "feed": fx.feed, "net": fx.net, "index": fx.index}).replace("</", "<\\/")
    return PAGE.replace("__CSS__", "\n".join((DASH / s).read_text(encoding="utf-8") for s in STYLES)).replace("__JS__", js).replace("__JOB__", job).replace("__WORK__", work)


class OnAPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx, html = Shop(), page(Shop())
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cls.r = {n: run_chrome(html, tmp, [(n, w, 900)], n)[0]["result"] for n, w in (("computer", 1280), ("computer-dark", 1280), ("phone", 375), ("phone-dark", 375))}
        for where, r in cls.r.items():
            if r.get("error") or r.get("errors"):
                raise AssertionError(where + ": " + str(r.get("error") or r["errors"]))

    def money(self, text):
        return round(float(re.search(r"-?[\d,]+\.\d\d", text).group(0).replace(",", "")) * 100)

    def test_the_ten_best_products_are_bars_with_their_figures_and_the_table_has_the_same(self):
        for where, r in self.r.items():
            bars, rows, units = r["top"]["bars"], r["topTable"]["rows"], lambda x: int(re.search(r"(\d+) units?\b", x["words"]).group(1))
            self.assertEqual(len(bars), 10)
            self.assertEqual([units(b) for b in bars], [int(x[1]) for x in rows[:10]], where)
            self.assertIn("S$" + next(x[2] for x in rows if "MADE-UP JACKET" in x[0].upper()), r["opened"]["words"], "its sales stand beside it")
            wide = [b["bars"][0]["width"] for b in bars]
            self.assertAlmostEqual(wide[1] / wide[0], units(bars[1]) / units(bars[0]), delta=.02, msg="a bar is as long as its units")
            total = r["topTable"]["total"]
            self.assertEqual((sum(int(x[1]) for x in rows), sum(self.money(x[2]) for x in rows)), (int(total[1]), self.money(total[2])))
            self.assertIn("%d%% of all units here" % round(100 * sum(map(units, bars)) / int(total[1])), r["top"]["says"])
            self.assertEqual((r["top"]["hidden"], r["topTable"]["shown"], r["topTable"]["bars"]), ("hidden", "visible", 0))

    def test_a_press_opens_the_styles_colours_and_sizes_once_and_a_second_press_shuts_them(self):
        for where, r in self.r.items():
            self.assertEqual((r["opened"]["open"], r["opened"]["lines"]), (1, 0), "beside the chart, and not again in the table behind it")
            for said in ("MENS MADE-UP JACKET", "Women's Made-up Jacket", "Red \u00b7 M", "Blue \u00b7 L", "From price to margin"):
                self.assertIn(said, r["opened"]["words"])
            self.assertEqual(r["closed"], [0, 0] if "phone" in where else [1, 1], "beside each other one is always open")

    def test_every_step_starts_where_the_one_before_ended_and_the_table_says_the_same(self):
        for where, r in self.r.items():
            steps = {re.match(r"[A-Za-z ]+?(?= -?\d)", x["words"]).group(0): (x["bars"][0]["left"], x["bars"][0]["right"], self.money(x["words"])) for x in r["opened"]["steps"]}
            names = list(steps)
            self.assertEqual((names[0], names[-1]), ("Price", "Profit"))
            at, left = steps["Price"][1], steps["Price"][0]
            for n in names[1:]:
                a, b, _ = steps[n]
                if n in ("Net sale", "Profit"):
                    self.assertAlmostEqual(a, left, delta=1, msg=n)
                    self.assertAlmostEqual(b, at, delta=2.5, msg=where + ": " + n + " ends where the steps before it do")
                else:
                    self.assertAlmostEqual(b, at, delta=3.1, msg=where + ": " + n)
                    at = a
            off = sum(v[2] for n, v in steps.items() if n not in ("Price", "Net sale", "Profit"))
            self.assertEqual(steps["Price"][2] + off, steps["Profit"][2])
            table = {x[0]: self.money(x[-1]) for x in r["stepTable"] if re.search(r"\.\d\d$", x[-1])}
            self.assertEqual({n: table.get(n) for n in names}, {n: v[2] for n, v in steps.items()}, where)

    def test_a_brand_stands_at_its_margin_and_the_dashed_line_at_that_of_all_with_a_cost(self):
        for r in self.r.values():
            rows, levels = {x[0]: x for x in r["brandTable"]["rows"]}, {float(t.rstrip("%")): y for t, y in r["brands"]["levels"] if t.endswith("%")}
            up = lambda m: levels[0] + (levels[50] - levels[0]) * m / 50  # noqa: E731
            for d in r["brands"]["dots"]:
                margin = rows[d["name"]][5]
                if d["name"] == "ZZ GAMMA":
                    self.assertEqual((d["edge"], margin), ("dashed", "No cost"))
                    self.assertGreater(d["point"]["top"], levels[min(levels)], "under the scale, not at a margin")
                else:
                    self.assertAlmostEqual((d["point"]["top"] + d["point"]["bottom"]) / 2, up(float(margin.rstrip("%"))), delta=1.5, msg=d["name"])
                    self.assertIn(margin, d["said"])
            total = next(x for n, x in rows.items() if n.startswith("All brands"))
            self.assertAlmostEqual(r["brands"]["line"][0], up(float(total[5].rstrip("%"))), delta=1.5)
            self.assertEqual(r["brands"]["line"][1], "dashed")
            says = " ".join(r["brands"]["says"])
            self.assertIn("The dashed line is all brands with a cost together: " + total[5], says)
            self.assertIn("No cost in AutoCount for ZZ GAMMA: a dashed ring, and left out of the margin of all brands.", says)
            self.assertIn("margins without ZZ GAMMA: no cost", total[0])

    def test_the_brands_in_the_chart_and_the_ones_in_words_are_all_brands(self):
        r = self.r["computer"]
        rows, says = {x[0]: x for x in r["brandTable"]["rows"]}, " ".join(r["brands"]["says"])
        total = self.money(next(x for n, x in rows.items() if n.startswith("All brands"))[2])
        drawn = [d["name"] for d in r["brands"]["dots"]]
        small = re.search(r"(\d+) smaller brands sold S\$([\d,.]+\d) together", says)
        self.assertEqual((len(drawn), int(small.group(1))), (12, 4))
        self.assertEqual(sum(self.money(rows[n][2]) for n in drawn) + self.money(small.group(2)) + self.money(rows["ZZ DELTA"][2]), total)
        self.assertIn("no sales are left after returns: ZZ DELTA.", says)
        self.assertNotIn("ZZ DELTA", drawn)

    def test_a_brand_at_a_loss_is_red_and_says_so(self):
        for r in self.r.values():
            fills = {d["name"]: d["fill"] for d in r["brands"]["dots"]}
            self.assertNotEqual(fills["ZZ EPSILON"], fills["ZZ ALPHA"])
            self.assertIn("ZZ EPSILON -30.0% (loss)", [t["text"] for t in r["brands"]["tags"]])

    def test_the_largest_brands_have_their_name_and_no_name_lies_on_another_or_on_a_dot(self):
        for where, r in self.r.items():
            b = r["brands"]
            tags, dots = b["tags"] + b["lineName"], {d["name"]: d["point"] for d in b["dots"]}
            for name in ("ZZ ALPHA", "ZZ BETA", "ZZ EPSILON", "ZZ GAMMA"):
                self.assertTrue(any(t["text"].startswith(name + " ") for t in tags), where + ": " + name)
            hit = lambda a, c: a["left"] < c["right"] - .5 and c["left"] < a["right"] - .5 and a["top"] < c["bottom"] - .5 and c["top"] < a["bottom"] - .5  # noqa: E731
            self.assertEqual([(a["text"], c["text"]) for i, a in enumerate(tags) for c in tags[:i] if hit(a, c)], [], where)
            self.assertEqual([(t["text"], n) for t in tags for n, p in dots.items() if hit(t, p)], [], where)
            named = [n for n in dots if any(t["text"].startswith(n + " ") for t in tags)]
            self.assertEqual([n for n in dots if n not in named and not any(n + " " in w for w in b["noroom"])], [], "a name without room is in the line under the chart")

    def test_a_press_on_a_brand_shows_its_best_products_and_the_way_to_all_of_them(self):
        for r in self.r.values():
            self.assertEqual((r["best"]["open"], r["best"]["see"], r["best"]["head"]), (1, ["ZZ ALPHA"], "ZZ ALPHA"))
            self.assertEqual([self.money(x) for x in r["best"]["rows"]], [self.money(next(x for x in r["brandTable"]["rows"] if x[0] == "ZZ ALPHA")[2])])
            self.assertTrue(r["next"].endswith("|ZZ BETA"), "the arrow keys go from brand to brand")
            self.assertEqual((r["brands"]["stops"], r["brandTable"]["dots"]), (1, 0))

    def test_nothing_is_wider_than_the_screen_and_a_thumb_can_press_it(self):
        for where, r in self.r.items():
            for part in ("top", "opened", "brands", "best"):
                self.assertLessEqual(max(r[part]["wide"]), 0, where + ": " + part)
        phone = self.r["phone"]
        self.assertGreaterEqual(min([d["hit"][k] for d in phone["brands"]["dots"] for k in ("width", "height")] + [b["high"] for b in phone["top"]["bars"]] + [phone["brands"]["high"]]), 44)

    def test_dark_has_colours_of_its_own(self):
        for size in ("computer", "phone"):
            light, dark = self.r[size], self.r[size + "-dark"]
            self.assertNotEqual(light["top"]["fill"], dark["top"]["fill"])
            self.assertTrue(all(a["fill"] != b["fill"] for a, b in zip(light["brands"]["dots"], dark["brands"]["dots"])))


if __name__ == "__main__":
    unittest.main()
