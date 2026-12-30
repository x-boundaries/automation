"""The best ones beside the picked one (#292 rows 261 and 262), in Top sellers and in Items and brands: the real modules on a page in
headless Chrome at a computer's and a phone's size, light and dark, on made-up files. Every state of the picked one has its own test. No
network. A missing Node or Chrome fails the tests."""

import re
import tempfile
import unittest

from tests.test_hub_products import Shop, index, page
from tests.test_sales_margin_desk_top_sellers import STOCK
from tests.test_xb_dash_top import run_chrome

# What is noted of the part beside the list, after each press. at(): where the lines and the part stand in the window.
WORK = r"""
    const rows = () => all(".xbc-beside > .xbc-rows > .xbc-row"), part = () => all(".xbc-panel")[0], text = (q) => { const e = part() && part().querySelector(q); return e ? words(e) : ""; };
    const now = () => ({ lines: rows().map(words), picked: rows().findIndex((e) => e.getAttribute("aria-expanded") === "true"), parts: all(".xbc-panel").length, title: text("h3"), about: part() ? [...part().querySelectorAll(".xbc-panel-head p")].map(words) : [],
      best: all(".xbc-best > .xbc-row").map(words), open: all('.xbc-best > [aria-expanded="true"]').length, detail: text(".xbc-detail"), goes: text(".xbc-split"), tables: all(".xbc-sizes table").map((t) => [words(t.caption), ...[...t.rows].map(cells)]), links: all(".xbc-panel .xbc-link").map(words) });
    const pick = (name) => { const e = rows().find((x) => words(x).includes(name)); e.click(); return e; }, best = (name) => all(".xbc-best > .xbc-row").find((x) => words(x).includes(name)).click(), link = (t) => all(".xbc-link").find((x) => words(x).startsWith(t)).click();
    const at = () => ({ list: box(all(".xbc-beside")[0]), rows: rows().map(box), part: part() && box(part()), wide: wide(), tall: innerHeight }), to = async (y) => { scrollTo(0, y); for (let i = 0; i < 3; i++) await tick(); };
    const list = (o, side) => { on = "top"; tv = topOf(o); sel.groupBy = o.groupBy || "product"; sel.side = side || {}; draw(); }, items = (tab, channel, more) => { on = "items"; iv = itemsOf(channel || "all"); Object.assign(isel, { tab, sides: {}, query: "", brand: "", sort: "", open: "" }, more); draw(); };
    const key = (k) => document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true })), here = () => document.activeElement.getAttribute("data-xbc-key") || words(document.activeElement);
    const raw = (q) => all(q + " > tbody > tr").map((t) => [...t.cells].map((c) => c.textContent.replace(/\s+/g, " ").trim()));
    const page_ = document.createElement("div"); page_.style.height = "3000px"; view.after(page_);

    list({ groupBy: "brand" }); out.first = now(); out.place = at(); out.tips = all(".xbc-beside .xbc-said").length; out.figures = rows().map((r) => words(r.querySelector(".xbc-val")));
    out.table = { rows: raw("table.top:not([data-noexport])"), away: look(all("table.top:not([data-noexport])")[0].closest(".scroll")).visibility };
    pick("ZZ BETA"); out.second = now(); out.under = at(); best("CAP"); out.product = now(); link("Its orders"); out.orders = words(part()); best("CAP"); out.shut = now();
    pick("ZZ BETA"); out.again = now(); if (!part()) pick("ZZ BETA");
    list({ groupBy: "category" }, { line: "PINS" }); out.five = now(); all(".xbc-link").find((x) => words(x) === "Show all 12 products").click(); out.all = now(); out.focus = here(); link("First 5"); out.few = now();
    all('.xbc-best > .xbc-row')[4].click(); out.fifth = now(); out.long = at();
    await to(box(all(".xbc-beside")[0]).top + scrollY + 200); out.scrolled = at(); await to(0);
    all(".xbc-best > .xbc-row").forEach((e) => { if (e.getAttribute("aria-expanded") === "true") e.click(); }); out.high = all(".xbc-row, .xbc-link").map((e) => Math.round(box(e).height));
    list({}); out.whole = now(); rows()[0].focus(); key("ArrowDown"); key("ArrowDown"); out.arrows = here(); document.activeElement.click(); out.kept = here(); key("End"); out.end = here(); out.stops = rows().filter((e) => e.tabIndex === 0).length;
    for (const [k, name] of [["loss", "Gloves"], ["none", "WARMER"], ["plain", "SOCKS"]]) { list({ query: name }); out[k] = now(); }
    list({ channels: ["mg_pos"] }); out.shop = now();
    list({}, { line: "P|ZZ GONE|GONE" }); out.gone = now(); out.goneWas = sel.side.line;
    list({ query: "nothing has these words" }); out.empty = { parts: all(".xbc-beside").length, says: view.innerText, switch: all("[data-xbc-view]").length };
    list({ groupBy: "brand" }); press("table"); out.asTable = { parts: all(".xbc-beside").length, shown: look(all("table.top")[0].closest(".scroll")).visibility }; press("chart");
    for (const tab of ["products", "items", "brands"]) { items(tab); out[tab] = now(); out[tab + "Place"] = at(); out[tab + "Tips"] = all(".xbc-beside .xbc-said").length; out[tab + "Rows"] = raw(tab === "brands" ? "#brandsAll" : "#items"); }
    items("brands", "mg"); out.brandsShop = now(); best(""); out.brandsShopOpen = now();
    items("products", "all", { query: "warmer" }); out.itemNone = now(); items("products", "all", { query: "gloves" }); out.itemLoss = now(); items("products", "all", { query: "no such words" }); out.itemEmpty = { parts: all(".xbc-beside").length, says: view.innerText, switch: all("[data-xbc-view]").length };
    items("brands"); const dots = all(".xbc-dot"), far = dots[dots.length - 1]; out.far = far.getAttribute("data-xbc-key").split("|").pop(); far.click(); out.dot = now(); out.dotFocus = here(); pick("ZZ ALPHA"); out.after = now();
"""


class Beside(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fx = Shop()
        for n in range(6):                              # a category with more than five products: the PINS of twelve brands are there already
            fx.more("EXTRA-%d" % n, "ZZ BETA", "E-%d" % n, "Extra " + "ABCDEF"[n])
            fx.in_store(len(fx.days["items"]) - 1, 1, 3000 + n * 100, 1000)
        fx.index = index(fx.LIST, [("JACKET-M", STOCK[0][1], 4), ("JACKET-L", STOCK[0][1], 0)])
        html = page(fx, WORK)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cls.r = {n: run_chrome(html, tmp, [(n, w, 900)], n)[0]["result"] for n, w in (("computer", 1280), ("computer-dark", 1280), ("phone", 375), ("phone-dark", 375))}
        for where, r in cls.r.items():
            if r.get("error") or r.get("errors"):
                raise AssertionError(where + ": " + str(r.get("error") or r["errors"]))

    def each(self, *names):
        for self.where, r in self.r.items():
            yield self.where, r, *(r[n] for n in names)

    def _formatMessage(self, msg, standard):
        return super()._formatMessage(msg, standard) + " (%s)" % getattr(self, "where", "")

    def test_the_ten_best_stand_there_and_the_first_is_open_from_the_start(self):
        for where, r, top, products, brands in self.each("first", "whole", "brands"):
            for x in (top, products, brands):
                self.assertEqual((len(x["lines"]), x["picked"], x["parts"]), (10, 0, 1))
            self.assertEqual((top["title"], products["title"], brands["title"]), ("ZZ ALPHA", "MADE-UP JACKET", "ZZ ALPHA"))

    def test_the_picked_one_stands_beside_the_list_and_on_a_phone_right_under_its_line(self):
        for where, r, place, under in self.each("place", "under"):
            for x, picked in ((place, 0), (under, 1)):
                line, part, after = x["rows"][picked], x["part"], x["rows"][picked + 1]
                if "phone" in where:
                    self.assertAlmostEqual(part["top"], line["bottom"], delta=4)
                    self.assertGreaterEqual(after["top"], part["bottom"], "the next line comes after it")
                    self.assertAlmostEqual(part["width"], line["width"], delta=2)
                else:
                    self.assertGreater(part["left"], line["right"])
                    self.assertAlmostEqual(part["top"], x["list"]["top"], delta=1, msg="from the top of the list, whichever line is picked")
                    self.assertAlmostEqual(after["top"], line["bottom"], delta=1)

    def test_the_list_stays_in_view_while_the_page_scrolls(self):
        for where, r, long, scrolled in self.each("long", "scrolled"):
            high = [round(b["top"] - a["top"]) for a, b in zip(long["rows"], scrolled["rows"])]
            if "phone" in where:
                self.assertEqual(len(set(high)), 1, "on a phone the lines go with the page")
            else:
                self.assertLess(scrolled["part"]["top"], -100)
                self.assertGreaterEqual(min(x["top"] for x in scrolled["rows"]), 0)
                self.assertLessEqual(max(x["bottom"] for x in scrolled["rows"]), scrolled["tall"])
                self.assertEqual([round(b["top"] - a["bottom"]) for a, b in zip(scrolled["rows"], scrolled["rows"][1:])], [0] * (len(high) - 1), "one under the other")

    def test_five_products_stand_there_and_the_rest_is_one_press_away(self):
        for where, r, five, all_, few in self.each("five", "all", "few"):
            self.assertEqual((five["title"], len(five["best"]), len(all_["best"]), len(few["best"])), ("PINS", 5, 12, 5))
            self.assertIn("Show all 12 products", five["links"])
            self.assertEqual(all_["best"][:5], five["best"], "the best ones stay on top")
            self.assertEqual([x for x in all_["links"] if x.startswith("Show all")], [])
            self.assertEqual(r["focus"], "topLinesBest|P|ZZ TINY 6|MADEUPPIN", "the first of the new ones is next for the keyboard")

    def test_a_product_opens_in_place_to_where_its_money_goes_and_a_second_press_shuts_it(self):
        for where, r, open_, shut in self.each("product", "shut"):
            self.assertEqual((open_["open"], shut["open"], shut["detail"]), (1, 0, ""))
            self.assertEqual((open_["title"], len(open_["best"])), ("ZZ BETA", 5), "the others stay where they are")
            self.assertRegex(open_["goes"], r"^Cost S\$[\d,.]+ Shopee and Lazada fees S\$[\d,.]+ Left S\$[\d,.]+, \d+\.\d%$")
            net = self.cents(re.search(r"S\$([\d,.]+) net sale", open_["detail"]).group(1))
            self.assertEqual(sum(self.cents(x) for x in re.findall(r"S\$([\d,]+\.\d\d)", open_["goes"])), net, "its parts are the whole net sale")
            for said in ("Every figure, by size and colour", "Each step from price to margin", "Its orders"):
                self.assertIn(said, open_["links"])
            self.assertRegex(r["orders"], r"(SHOPEE|LAZADA)-2026-10-\d\d")

    def test_with_products_the_picked_one_is_the_product_itself(self):
        for where, r, top, items, single in self.each("whole", "products", "items"):
            for x in (top, items):
                self.assertEqual((x["title"], x["best"]), ("MADE-UP JACKET", []))
                self.assertIn("Left S$", x["goes"])
                self.assertEqual(x["tables"], [["MENS MADE-UP JACKET \u00b7 Men \u00b7 J-10", ["Colour", "M"], ["Red", "31 4 left"]], ["Women's Made-up Jacket \u00b7 Women \u00b7 J-11", ["Colour", "L"], ["Blue", "25 none left"]]])
            self.assertEqual((single["title"], len(single["tables"])), ("Made-up Jacket M", 1))
            self.assertEqual(top["goes"], items["goes"], "both pages say the same")

    def test_the_figures_are_those_of_the_table_behind_it(self):
        for where, r in self.each():
            rows = {x[0]: x for x in r["table"]["rows"]}
            self.assertEqual(r["table"]["away"], "hidden")
            for line, units in zip(r["first"]["lines"], r["figures"]):
                name = re.match(r"(.*?) \d+ products? ", line).group(1)
                self.assertEqual(units.split(" ")[0], next(x for n, x in rows.items() if name + " " in re.sub(r"[^\w ]", " ", n) + " ")[1], line)
            brands = {x[0]: x for x in r["brandsRows"]}
            for line in r["brands"]["lines"]:
                name, net = re.match(r"(.*?) \d+ products? S\$(.*)", line).groups()
                self.assertEqual(net, brands[name][2])
            self.assertIn(brands["ZZ ALPHA"][5] + " margin before fees", r["brands"]["about"][0])
            self.assertIn(brands["ZZ ALPHA"][7] + " margin after them", r["brands"]["about"][1])

    def test_no_tip_covers_a_line_that_has_its_figures(self):
        for where, r in self.each():
            self.assertEqual([r[k] for k in ("tips", "productsTips", "itemsTips", "brandsTips")], [0] * 4)

    # ---- Each state of the picked one
    def test_a_channel_without_fees_says_none_here(self):
        for where, r, top, brand in self.each("shop", "brandsShopOpen"):
            for x in (top, brand):
                self.assertIn("Shopee and Lazada fees none here", x["goes"])
                self.assertNotIn("after them", " ".join(x["about"]))

    def test_an_item_without_a_cost_says_so_and_has_no_margin_and_nothing_left(self):
        for where, r, top, items in self.each("none", "itemNone"):
            for x in (top, items):
                self.assertEqual(x["goes"], "Shopee and Lazada fees S$0.92 Cost and what is left not known: no cost in AutoCount")
                self.assertIn("no cost in AutoCount", x["about"][1])
                self.assertNotIn("%", " ".join(x["about"]) + x["goes"])

    def test_a_loss_is_called_a_loss(self):
        for where, r, top, items in self.each("loss", "itemLoss"):
            for x in (top, items):
                self.assertIn("Loss S$-120.00, -30.0%", x["goes"])
                self.assertNotIn("Left", x["goes"])

    def test_a_product_without_sizes_or_colours_says_so(self):
        for where, r, x in self.each("none"):
            self.assertEqual(x["tables"], [])
            self.assertIn("The item list has no sizes or colours for it.", x["detail"])

    def test_a_search_that_finds_nothing_leaves_no_empty_list_and_says_so(self):
        for where, r, top, items in self.each("empty", "itemEmpty"):
            self.assertEqual((top["parts"], top["switch"], items["parts"], items["switch"]), (0,) * 4)
            self.assertIn("No sales in this period for these channels and this search.", top["says"])
            self.assertIn("No product matches.", items["says"])

    def test_a_picked_line_that_leaves_the_list_makes_way_for_the_first(self):
        for where, r, x in self.each("gone"):
            self.assertEqual((x["picked"], x["parts"], x["title"]), (0, 1, "MADE-UP JACKET"))

    def test_a_dot_opens_its_brand_in_the_list_also_after_the_tenth(self):
        for where, r, dot, after in self.each("dot", "after"):
            self.assertEqual((dot["title"], len(dot["lines"]), dot["picked"]), (r["far"], 11, 10))
            self.assertTrue(r["dotFocus"].endswith("|" + r["far"]), "the keyboard goes on from there")
            self.assertEqual((after["title"], len(after["lines"])), ("ZZ ALPHA", 10))

    # ---- By keyboard, by thumb, and as a table
    def test_a_second_press_shuts_it_on_a_phone_and_beside_the_list_one_is_always_open(self):
        for where, r, x in self.each("again"):
            self.assertEqual(x["parts"], 0 if "phone" in where else 1)

    def test_the_arrow_keys_go_from_line_to_line_and_a_press_keeps_the_place(self):
        for where, r in self.each():
            self.assertEqual((r["arrows"], r["kept"], r["stops"]), ("topLines|I|CAP-ONE", "topLines|I|CAP-ONE", 1))
            self.assertTrue(r["end"].startswith("topLines|"), "the last line, not one of the products beside it")

    def test_the_table_button_shows_the_table_alone(self):
        for where, r, x in self.each("asTable"):
            self.assertEqual((x["parts"], x["shown"]), (0, "visible"))

    def test_nothing_is_wider_than_the_page_and_a_thumb_can_press_it(self):
        for where, r in self.each():
            for k in ("place", "under", "long", "productsPlace", "itemsPlace", "brandsPlace"):
                self.assertLessEqual(max(r[k]["wide"]), 0, k)
            self.assertGreaterEqual(min(r["high"]), 44 if "phone" in where else 40)

    @staticmethod
    def cents(text):
        return round(float(text.replace(",", "")) * 100)


if __name__ == "__main__":
    unittest.main()
