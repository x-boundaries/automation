"""One item under an old and a new code counts as one in the Hub (#292 row 310).

Codes are one item only when the whole item name of the item list is the same, and never when a part of it is blank. The real modules
run with Node on made-up files only: no network, no real code, name or figure. A missing Node fails the tests.
"""

import copy
import unittest

from tests import test_sales_margin_desk_buying_tools as buying
from tests.test_hub_metrics import run_node as metrics
from tests.test_hub_products import OCT, TOP, Shop, index, plain, total_row
from tests.test_sales_margin_desk_top_sellers import ITEM_FIELDS, run_node

NAME = ("description", "brand", "style_code", "style_name", "gender", "size", "size_raw", "colour")
TEE = dict(description="AA T10 Made-up Tee Men M Red", brand="AA", category="TEES", style_code="T10", style_name="Made-up Tee", gender="M", size="M", size_raw="M", colour="Red", length="")


def listed(**codes):
    """An item list: {code: what differs from TEE}."""
    out = index([(c, "AA", "TEES", "T10", "Made-up Tee", "M", "Red", "M") for c in codes])
    for row, more in zip(out["items"], codes.values()):
        for k, v in dict(TEE, **more).items():
            row[ITEM_FIELDS.index(k)] = v
    return out


def codes_of(ix):
    """{code: every code of its item}, as Top sellers and as Buying say it. Both must say the same."""
    codes = [r[0] for r in ix["items"]]
    top = {c: x["codes"] for c, x in zip(codes, run_node({"itemDays": None, "index": ix, "calls": [{"fn": "products", "codes": codes}]})[0])}
    raw = buying.load_fixture()
    days = raw["item_days"]
    days["items"] = [[c, "", "", "", ""] for c in codes]
    days["rows"] = [[1, 0, n, 1] + [0] * 8 for n in range(len(codes))]
    rows = buying.run_node(dict(raw, index=ix), [{"fn": "byAttr", "opts": {"by": "item"}}])[0]["rows"]
    bought = {c: r["label"].get("codes", [r["label"]["item"]]) for r in rows for c in r["label"].get("codes", [r["label"]["item"]])}
    assert bought == top, (bought, top)
    return top


class WhatIsOneItem(unittest.TestCase):
    def test_the_same_whole_name_is_one_item(self):
        got = codes_of(listed(NEW={}, OLD={}, OTHER={"size": "L", "size_raw": "L", "description": "AA T10 Made-up Tee Men L Red"}))
        self.assertEqual(got, {"NEW": ["NEW", "OLD"], "OLD": ["NEW", "OLD"], "OTHER": ["OTHER"]})

    def test_three_codes_are_one_item_too(self):
        self.assertEqual(codes_of(listed(A={}, B={}, C={}))["B"], ["A", "B", "C"])

    def test_a_blank_part_joins_nothing(self):
        for part in NAME:
            for blank in ("", " ", "DEFAULT", "Default", "-", "."):
                both = {part: blank}
                self.assertEqual(codes_of(listed(A=both, B=both)), {"A": ["A"], "B": ["B"]}, (part, blank))

    def test_one_part_that_differs_keeps_two_items_apart(self):
        """Also when the description is the same, for it may have been cut off before the part that differs."""
        other = {"description": "AA T10 Made-up Tee Men M Crimson", "brand": "BB", "style_code": "T11", "style_name": "Made-up Tee Zip Left", "gender": "W", "size": "L", "size_raw": "M ", "colour": "Crimson"}
        for part in NAME:
            if part != "size_raw":
                self.assertEqual(codes_of(listed(A={}, B={part: other[part]})), {"A": ["A"], "B": ["B"]}, part)
        self.assertEqual(codes_of(listed(A={"size_raw": "32/30"}, B={"size_raw": "32/32"}))["A"], ["A"], "the size as typed counts")
        self.assertEqual(codes_of(listed(A={"length": "30"}, B={"length": "32"}))["A"], ["A"], "and the length of a leg")

    def test_a_name_in_other_letters_is_not_guessed(self):
        self.assertEqual(codes_of(listed(A={}, B={"description": TEE["description"].upper()}))["A"], ["A"])
        self.assertEqual(codes_of(listed(A={}, B={"colour": "RED"}))["A"], ["A"])

    def test_a_list_without_the_size_as_typed_joins_nothing(self):
        ix = listed(A={}, B={})
        at = ix["item_fields"].index("size_raw")
        ix["item_fields"] = [f for f in ix["item_fields"] if f != "size_raw"]
        ix["items"] = [r[:at] + r[at + 1:] for r in ix["items"]]
        self.assertEqual(codes_of(ix)["A"], ["A"])


def renamed(raw, old, new, **more):
    """The made-up buying files, with the item `new` under the whole name of `old`."""
    raw = copy.deepcopy(raw)
    f = raw["index"]["item_fields"]
    row = {r[0]: r for r in raw["index"]["items"]}
    if new not in row:
        row[new] = [new] + [None] * (len(f) - 1)
        raw["index"]["items"].append(row[new])
    row[new][1:] = row[old][1:]
    for k, v in more.items():
        row[new][f.index(k)] = v
    return raw


OLD, NEW = "FKA100-RED-S", "FKA100-RED-M"


class BuyingTogether(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = buying.load_fixture()
        cls.base["state"] = buying.build_state(cls.base["item_days"], cls.base["stock_ledger"])
        # The same files twice, but for one thing: whether the two codes have one name, or differ in the description only.
        cls.one = renamed(cls.base, OLD, NEW)
        cls.two = renamed(cls.base, OLD, NEW, description="Another made-up name")

    def both(self, calls):
        return zip(calls, buying.run_node(self.two, calls), buying.run_node(self.one, calls))

    def test_every_total_is_the_same_as_before(self):
        by = ("item", "size", "colour", "style", "brand", "category", "gender")
        calls = [{"fn": fn, "opts": dict({"by": b}, **more)} for fn in ("byAttr", "stock", "po") for b in by for more in ({}, {"channels": ["marketplace"]}, {"filter": {"brand": "FAKEBRAND"}}, {"filter": {"size": "S"}})]
        for call, two, one in self.both(calls):
            for k in set(two["totals"]) - {"negative"}:
                self.assertEqual(one["totals"][k], two["totals"][k], (call, k))
                self.assertEqual(sum(r[k] or 0 for r in one["rows"]), one["totals"][k] or 0, (call, k))
        for _, two, one in self.both([{"fn": "seasons", "opts": {"by": b}} for b in by]):
            self.assertEqual([(s["season"], s["total"], s["months"]) for s in one["seasons"]], [(s["season"], s["total"], s["months"]) for s in two["seasons"]])

    def test_clear_speed_keeps_its_units_and_its_stock(self):
        calls = [{"fn": "speed", "opts": {"level": lv, "channels": ch}} for lv in ("product", "style", "colour", "size", "item") for ch in ([], ["marketplace"])]
        for call, two, one in self.both(calls):
            for k in ("units", "returned", "giveaway", "sold", "base", "qtyNow", "onOrder"):
                self.assertEqual(one["totals"][k], two["totals"][k], (call, k))
            self.assertEqual(one["totals"]["items"], two["totals"]["items"] - 1, "one item less, for it was counted twice")

    def test_the_two_codes_are_one_row_with_the_figures_of_both(self):
        (_, two, one), (_, two_po, one_po) = self.both([{"fn": "byAttr", "opts": {"by": "item"}}, {"fn": "po", "opts": {"by": "item"}}])
        for key, two, one in (("units", two, one), ("ordered", two_po, one_po)):
            was, now = buying.by_key(two["rows"]), buying.by_key(one["rows"])
            self.assertNotIn(OLD, now)
            self.assertEqual(now[NEW]["label"]["codes"], [NEW, OLD])
            self.assertEqual(now[NEW][key], sum(was[c][key] for c in (OLD, NEW) if c in was))
            self.assertEqual({k: r[key] for k, r in now.items() if k != NEW}, {k: r[key] for k, r in was.items() if k not in (OLD, NEW)}, "no other row moves")

    def test_an_item_in_two_categories_has_one_of_them(self):
        raw = renamed(self.base, OLD, NEW, category="OTHER TEES")
        got = buying.run_node(raw, [{"fn": "byAttr", "opts": {"by": "item"}}, {"fn": "byAttr", "opts": {"by": "category"}}, {"fn": "byAttr", "opts": {"by": "item", "filter": {"category": "OTHER TEES"}}}])
        self.assertEqual(got[0]["totals"], got[1]["totals"])
        self.assertEqual(buying.by_key(got[2]["rows"])[NEW]["units"], buying.by_key(got[0]["rows"])[NEW]["units"], "so a pick of it never shows half of the item")


class StockOverBothCodes(unittest.TestCase):
    """The old code sold out within days; the goods go on under the new code."""
    SALES = [("2026-09-02", OLD, 3), ("2026-09-03", OLD, 2), ("2026-09-10", NEW, 1)]
    MOVES = [["2026-09-02", OLD, "ES1", 5, "GR"], ["2026-09-03", NEW, "ES1", 9, "GR"]]

    def speed(self, sales=None, moves=None, one=True, level="item", po=()):
        raw = buying.small_raw(buying.load_fixture(), sales or self.SALES, moves or self.MOVES)
        raw = renamed(raw, OLD, NEW, **({} if one else {"description": "Another made-up name"}))
        raw["purchasing"]["items"] = [c for c, _ in po]
        raw["purchasing"]["po_rows"] = [[n, 0, "2026-10-01", u, 0, u, 1, 1, 0, 9, False, 0] for n, (_, u) in enumerate(po)]
        out = buying.run_node(raw, [{"fn": "speed", "opts": {"level": level, "channels": ["marketplace"]}}, {"fn": "stock", "opts": {"by": "item"}}])
        return buying.by_key(out[0]["rows"]), out[0], out[1]

    def test_an_old_code_that_is_gone_is_no_missed_sale_while_the_new_one_is_in_stock(self):
        rows, _, _ = self.speed(one=False)
        self.assertTrue(rows[OLD]["lostDemand"], "by itself the old code looks sold out")
        rows, _, _ = self.speed()
        row = rows[NEW]
        self.assertEqual((row["units"], row["qtyNow"], row["lostDemand"], row["soldOutOn"]), (6, 8, False, None))
        # 2 Sep to 30 Nov: one of the two codes is there on every day.
        self.assertEqual((row["inStockDays"], row["outDays"]), (90, 0))
        self.assertEqual(row["sellThrough"]["base"], 14)

    def test_what_is_on_order_under_the_new_code_is_on_order_for_the_item(self):
        rows, all_, _ = self.speed(sales=self.SALES[:2], moves=self.MOVES[:1], po=[(NEW, 20), (OLD, 4)])
        self.assertEqual((rows[NEW]["onOrder"], all_["totals"]["onOrder"]), (24, 24))

    def test_a_code_below_zero_is_made_good_by_the_other_one(self):
        sales = self.SALES + [("2026-09-11", OLD, 2)]
        rows, _, stock = self.speed(sales=sales, one=False)
        self.assertIn("check_stock", rows[OLD]["flags"])
        self.assertEqual((stock["totals"]["stock"], stock["totals"]["negative"]), (6, -2))
        rows, _, stock = self.speed(sales=sales)
        self.assertNotIn("check_stock", rows[NEW]["flags"])
        self.assertEqual((rows[NEW]["qtyNow"], stock["totals"]["stock"], stock["totals"]["negative"]), (6, 6, 0))

    def test_an_item_below_zero_over_both_codes_still_says_so(self):
        rows, _, stock = self.speed(sales=self.SALES + [("2026-09-11", OLD, 12)])
        self.assertIn("check_stock", rows[NEW]["flags"])
        self.assertEqual(stock["totals"]["negative"], -4)

    def test_the_sizes_to_order_are_not_raised_for_days_that_the_new_code_was_there(self):
        """The old code sold 30 in February and was gone in March, when the new one came. Another size sold 30 as well, always in stock."""
        other = "FKA100-BLU-M"
        raw = buying.small_raw(buying.load_fixture(), [("2026-08-05", other, 1)], [["2026-07-03", OLD, "OU1", 10, "OPEN"], ["2026-07-03", other, "OU1", 90, "OPEN"]])
        raw["stock_ledger"]["moves"] += [["2026-03-01", OLD, "OU1", -10, "TR"], ["2026-03-01", NEW, "OU1", 10, "GR"]]
        raw = buying.longer(raw, [(OLD, "2026-02-10", 30), (other, "2026-02-10", 30)])
        share = {}
        for one in (True, False):
            got = buying.run_node(renamed(raw, OLD, NEW, **({} if one else {"description": "Another made-up name"})), [{"fn": "split", "opts": {"channels": ["mg_pos"], "filter": {"style": "FKA100"}, "seasons": 1}}])[0]
            share[one] = {r["key"]: r["pct"] for r in got["rows"]}
        self.assertEqual(share[True], {"S": 50, "M": 50})
        self.assertGreater(share[False]["S"], 80, "by itself the old code looks sold out for five months")

    def test_it_is_one_size_of_its_product(self):
        rows, _, _ = self.speed(level="product")
        self.assertEqual([r["items"] for r in rows.values()], [1])


class SalesTogether(unittest.TestCase):
    """The made-up shop, where the size L of the jacket is the size M under a new code."""
    @classmethod
    def setUpClass(cls):
        cls.one, cls.two = Shop(), Shop()
        for fx, same in ((cls.one, True), (cls.two, False)):
            fx.index = index(fx.LIST, [("JACKET-M", 0, 4), ("JACKET-L", 0, 3), ("CAP-ONE", 0, 7)])
            rows, k = {r[0]: r for r in fx.index["items"]}, fx.index["item_fields"].index
            rows["JACKET-L"][1:] = rows["JACKET-M"][1:]
            if not same:
                rows["JACKET-L"][k("description")] = "Another made-up name"

    def test_items_and_brands_has_one_line_with_the_figures_of_both(self):
        for channel in ("all", "marketplace", "Shopee", "mg"):
            call = dict(OCT, fn="view", channel=channel)
            one, two = self.one.run(call)[0], self.two.run(call)[0]
            keys = ("units", "net", "cost", "fees", "price", "discounts", "returns", "noCost")
            for k in keys:
                self.assertEqual(sum(i[k] or 0 for i in one["items"]), sum(i[k] or 0 for i in two["items"]), (channel, k))
            self.assertEqual(one["parts"], two["parts"], "no channel, brand or total moves")
            mine, parts = [i for i in one["items"] if i["code"] == "JACKET-L"], [i for i in two["items"] if i["code"].startswith("JACKET")]
            self.assertEqual(len(mine), 1 if parts else 0, channel)
            for i in mine:
                self.assertEqual((i["same"], i["of"]["stock"]), (["JACKET-L", "JACKET-M"], 7))
                for p, t in i["by"].items():
                    self.assertEqual(t["net"], sum(x["by"][p]["net"] for x in parts if p in x["by"]), (channel, p))
        self.assertFalse([i for i in one["items"] if i["code"] == "JACKET-M"])

    def test_the_line_shows_both_codes_and_either_one_finds_it(self):
        h = self.one.run(dict(OCT, fn="html", sel={"tab": "items"}))[0]
        self.assertIn("JACKET-L / JACKET-M", plain(h))
        was = self.two.run(dict(OCT, fn="html", sel={"tab": "items"}))[0]
        self.assertEqual(total_row(h, "items"), total_row(was, "items"))
        for q in ("JACKET-M", "JACKET-L"):
            self.assertEqual({r[3] for r in self.one.run(dict(OCT, fn="file", table="items", sel={"query": q}))[0]["orders"]["rows"]} - {""}, {"JACKET-M", "JACKET-L"}, q)

    def test_its_orders_and_its_excel_file_have_both_codes(self):
        file = {k: fx.run(dict(OCT, fn="file", table="items", sel={"query": "JACKET"}))[0] for k, fx in (("one", self.one), ("two", self.two))}
        self.assertEqual(file["one"]["orders"]["rows"], file["two"]["orders"]["rows"], "each order keeps the code on its document")
        self.assertLessEqual({"JACKET-M", "JACKET-L"}, {r[3] for r in file["one"]["orders"]["rows"]})

    def test_top_sellers_has_one_size_with_the_stock_of_both(self):
        for group in ("product", "category", "brand"):
            call = dict(TOP, fn="top", groupBy=group)
            one, two = self.one.run(call)[0], self.two.run(call)[0]
            self.assertEqual(one["total"], two["total"])
            self.assertEqual([(g["key"], g["units"], g["sales"], g["stockNow"]) for g in one["groups"]], [(g["key"], g["units"], g["sales"], g["stockNow"]) for g in two["groups"]])
            p = next(p for g in one["groups"] for p in g["products"] if "JACKET" in p["key"])
            self.assertEqual([(s["code"], s["stockNow"]) for s in p["items"]], [("JACKET-L / JACKET-M", 7)])
            for k in ("units", "sales", "cost", "fees"):
                self.assertEqual(p["items"][0][k], sum(s[k] for s in p["skus"]))
            self.assertEqual({s["code"] for s in p["skus"]}, {"JACKET-M", "JACKET-L"}, "the page asks for the orders of both")
        self.assertIn("1 size or colour", plain(self.one.run(dict(TOP, fn="topHtml", groupBy="product"))[0]))

    def test_the_twenty_best_sellers_of_home_have_it_once(self):
        call = dict(fn="stock", sel=dict(TOP, channels=["All"]), opts={"onOrder": {"JACKET-M": 5, "JACKET-L": 6}})
        one, two = [{r["item"]: r for r in metrics([dict(call, itemDays=fx.days, index=fx.index)])[0]["rows"]} for fx in (self.one, self.two)]
        both, parts = one["JACKET-L / JACKET-M"], [two["JACKET-L"], two["JACKET-M"]]
        self.assertEqual({k: both[k] for k in ("units", "stockNow", "onOrder")}, {"units": sum(r["units"] for r in parts), "stockNow": 7, "onOrder": 11})
        self.assertEqual(sum(r["units"] for r in one.values()), sum(r["units"] for r in two.values()))

    def test_a_search_for_one_code_finds_the_whole_item(self):
        got = [self.one.run(dict(TOP, fn="top", groupBy="product", query=q))[0]["total"] for q in ("JACKET-M", "JACKET-L")]
        self.assertEqual(got[0], got[1])
        self.assertEqual(got[0]["stockNow"], 7)

    def test_ask_claude_hears_of_both_codes(self):
        said = self.one.run(dict(OCT, fn="snapshot"))[0]
        self.assertIn("JACKET-L / JACKET-M", [i["item_code"] for i in said["items"]])


if __name__ == "__main__":
    unittest.main()
