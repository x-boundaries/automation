"""The best ones beside the picked one (#292 rows 261 and 262), in Top sellers and in Items and brands: the real modules on a page in
headless Chrome at a computer's and a phone's size, light and dark, on made-up files. Every state of the picked one has its own test. No
network. A missing Node or Chrome fails the tests."""

import re
import tempfile
import unittest

from tests.test_hub_place import Hand
from tests.test_hub_products import DASH, Shop, index, page
from tests.test_sales_margin_desk_top_sellers import ITEM_FIELDS, STOCK
from tests.test_xb_dash_top import run_chrome

LONG = "Made-up Layer of Merino Wool with a Name Too Long for One Line of the List"
LAYER = [("LAYER-S", "S", 1), ("LAYER-L", "L", 2), ("LAYER-M", "M", 3), ("LAYER-M2", "M", 2)]

# What is noted of the part beside the list, after each press. at(): where the lines and the part stand in the window.
WORK = r"""
    const rows = () => all(".xbc-beside > .xbc-rows > .xbc-row"), part = () => all(".xbc-panel")[0], text = (q) => { const e = part() && part().querySelector(q); return e ? words(e) : ""; };
    const now = () => ({ lines: rows().map(words), picked: rows().findIndex((e) => e.getAttribute("aria-expanded") === "true"), parts: all(".xbc-panel").length, title: text("h3"), about: part() ? [...part().querySelectorAll(".xbc-panel-head p")].map(words) : [],
      best: all(".xbc-best > .xbc-row").map(words), open: all('.xbc-best > [aria-expanded="true"]').length, detail: text(".xbc-detail"), goes: text(".xbc-split .xbc-legend"), tables: all(".xbc-sizes table").map((t) => [...t.rows].map(cells)), big: words(part() && part().querySelector(".xbc-big") || document.createElement("i")), links: all(".xbc-panel .xbc-link").map(words) });
    const pick = (name) => { const e = rows().find((x) => words(x).includes(name)); e.click(); return e; }, best = (name) => all(".xbc-best > .xbc-row").find((x) => words(x).includes(name)).click(), link = (t) => { const e = all(".xbc-link").find((x) => words(x).startsWith(t)); if (e) e.click(); };
    const at = () => ({ list: box(all(".xbc-beside")[0]), rows: rows().map(box), part: part() && box(part()), wide: wide(), tall: innerHeight }), to = async (y) => { scrollTo(0, y); for (let i = 0; i < 3; i++) await tick(); };
    // In a narrow window nothing is open until a line is pressed, so the first one is pressed here (it opens over the page there: xb_layer.js).
    const fresh = [], first = (line) => { fresh.push(all(".xbc-panel").length); if (window.XBCharts.narrow() && !part() && rows().length) { (rows().find((e) => line && e.getAttribute("data-xbc-key").endsWith("|" + line)) || rows()[0]).click(); } }; out.fresh = fresh;
    const list = (o, side) => { on = "top"; tv = topOf(o); sel.groupBy = o.groupBy || "product"; sel.side = side || {}; draw(); first(sel.side.line); }, items = (tab, channel, more) => { on = "items"; iv = itemsOf(channel || "all"); Object.assign(isel, { tab, sides: {}, query: "", brand: "", sort: "", open: "" }, more); draw(); first(); };
    const key = (k) => document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true })), here = () => document.activeElement.getAttribute("data-xbc-key") || words(document.activeElement);
    const wait_ = async () => { for (let i = 0; i < 3; i++) await tick(); };
    const folded = () => all('.xbc-fold > [aria-expanded="true"]').length;
    const raw = (q) => all(q + " > tbody > tr").map((t) => [...t.cells].map((c) => c.textContent.replace(/\s+/g, " ").trim()));
    const page_ = document.createElement("div"); page_.style.height = "3000px"; view.after(page_);

    list({ groupBy: "brand" }); out.first = now(); out.place = at(); out.tips = all(".xbc-beside .xbc-said").length; out.figures = rows().map((r) => words(r.querySelector(".xbc-val")));
    out.table = { rows: raw("table.top:not([data-noexport])"), away: look(all("table.top:not([data-noexport])")[0].closest(".scroll")).visibility };
    pick("ZZ BETA"); out.second = now(); out.under = at(); best("CAP"); out.product = now(); link("Its orders"); out.orders = words(part()); best("CAP"); out.shut = now();
    pick("ZZ BETA"); out.again = now(); if (!part()) pick("ZZ BETA");
    list({ groupBy: "category" }, { line: "PINS" }); out.five = now(); all(".xbc-link").find((x) => words(x) === "Show all 12 products").click(); out.all = now(); out.focus = here(); link("First 5"); out.few = now();
    all('.xbc-best > .xbc-row')[4].click(); out.fifth = now(); out.long = at();
    await to(box(all(".xbc-beside")[0]).top + scrollY + 200); out.scrolled = at(); pick("CAPS"); await wait_(); out.fromFar = at(); await to(0); pick("PINS");
    // Everything unfolded, then another line: it starts afresh.
    all(".xbc-link").find((x) => words(x) === "Show all 12 products").click(); link("Every figure of this category"); out.figuresOf = [...part().lastElementChild.querySelectorAll("tr")].map(cells); out.unfolded = folded(); pick("CAPS"); out.afresh = Object.assign(now(), { folds: folded() });
    list({}); for (const t of ["Every figure", "Each step", "Its orders"]) link(t); out.unfoldedOne = folded(); pick("Socks"); out.afreshOne = folded();
    list({ groupBy: "category" }, { line: "PINS" });
    all(".xbc-best > .xbc-row").forEach((e) => { if (e.getAttribute("aria-expanded") === "true") e.click(); }); out.high = all(".xbc-row, .xbc-link").map((e) => Math.round(box(e).height));
    list({}); out.whole = now(); rows()[0].focus(); key("ArrowDown"); key("ArrowDown"); out.arrows = here(); document.activeElement.click(); out.kept = here(); key("End"); out.end = here(); out.stops = rows().filter((e) => e.tabIndex === 0).length;
    for (const [k, name] of [["loss", "Gloves"], ["none", "WARMER"], ["plain", "SOCKS"]]) { list({ query: name }); out[k] = now(); }
    list({ channels: ["mg_pos"] }); out.shop = now();
    list({}, { line: "P|ZZ GONE|GONE" }); out.gone = now(); out.goneWas = sel.side.line;
    list({ query: "nothing has these words" }); out.empty = { parts: all(".xbc-beside").length, says: view.innerText, switch: all("[data-xbc-view]").length };
    // The name of a table's Excel file, as the page finds it: the table's own, else the nearest heading before it.
    const file = (t) => { if (t.dataset.ttitle) return t.dataset.ttitle; for (let e = t.closest(".scroll") || t; e !== view; e = e.parentElement) for (let p = e.previousElementSibling; p; p = p.previousElementSibling) { const h = p.matches("h2, h3") ? [p] : [...p.querySelectorAll("h2, h3")]; if (h.length) return h.pop().textContent.trim(); } return ""; };
    const files = () => all("table:not([data-noexport])").map(file); out.files = {};
    for (const g of ["product", "category", "brand"]) { list({ groupBy: g }); const c = files(); press("table"); out.files[g] = [c, files()]; press("chart"); }
    for (const [tab, channel] of [["products", "all"], ["items", "all"], ["brands", "all"], ["brands", "marketplace"], ["brands", "mg"]]) { items(tab, channel); const c = files(); press("table"); out.files[tab + " " + channel] = [c, files()]; press("chart"); }
    list({ groupBy: "brand" }); press("table"); out.asTable = { parts: all(".xbc-beside").length, shown: look(all("table.top")[0].closest(".scroll")).visibility }; press("chart");
    for (const tab of ["products", "items", "brands"]) { items(tab); out[tab] = now(); out[tab + "Place"] = at(); out[tab + "Tips"] = all(".xbc-beside .xbc-said").length; out[tab + "Rows"] = raw(tab === "brands" ? "#brandsAll" : "#items"); }
    items("brands", "mg"); out.brandsShop = now(); best(""); out.brandsShopOpen = now();
    items("products", "all", { query: "warmer" }); out.itemNone = now(); items("products", "all", { query: "gloves" }); out.itemLoss = now(); items("products", "all", { query: "no such words" }); out.itemEmpty = { parts: all(".xbc-beside").length, says: view.innerText, switch: all("[data-xbc-view]").length };
    // Its own channel: on two platforms side by side, a product under a brand has the orders and the steps of the one it stands under.
    items("brands", "marketplace"); const named = (l, q, t) => [...l.querySelectorAll(q)].find((e) => words(e).includes(t)), lists = () => all(".xbc-beside"); out.own = {};
    for (const i of [0, 1]) { const line = named(lists()[i], ".xbc-rows > .xbc-row", "ZZ ALPHA"); if (line.getAttribute("aria-expanded") !== "true") line.click(); if (!lists()[i].querySelector(".xbc-detail")) named(lists()[i], ".xbc-best > .xbc-row", "JACKET").click();
      for (const t of ["Its orders", "Each step"]) named(lists()[i], ".xbc-link", t).click(); const l = lists()[i]; out.own[l.getAttribute("data-xbc") || l.querySelector("[data-xbc]").getAttribute("data-xbc")] = { orders: words(l.querySelector(".xbc-panel")).match(/(SHOPEE|LAZADA|PART|NO)-[A-Z0-9-]+/g), steps: words(l.querySelector(".xbc-detail")), channels: [...l.querySelectorAll('[data-tkey="itemSteps"] thead th')].map((c) => c.textContent.trim()) }; }
    // A colour sold in three sizes, one of them as two items: the grid beside it.
    list({ query: "layer" }); out.layer = now(); const cell = (e) => ({ words: words(e), back: look(e).backgroundColor, color: look(e.querySelector("small")).color }); out.cells = all(".xbc-sizes td").map(cell); out.red = (() => { const e = document.createElement("i"); e.style.color = "var(--crit)"; view.append(e); const c = look(e).color; e.remove(); return c; })();
    items("products", "all", { query: "layer" }); out.layerItems = now();
    items("brands"); const dots = all(".xbc-dot"), far = dots[dots.length - 1]; out.far = far.getAttribute("data-xbc-key").split("|").pop(); far.click(); out.dot = now(); out.dotFocus = here(); pick("ZZ ALPHA"); out.after = now();
"""


def shop():
    fx = Shop()
    for n in range(6):                              # a category with more than five products: the PINS of twelve brands are there already
        fx.more("EXTRA-%d" % n, "ZZ BETA", "E-%d" % n, "Extra " + "ABCDEF"[n])
        fx.in_store(len(fx.days["items"]) - 1, 1, 3000 + n * 100, 1000)
    for code, size, units in LAYER:                 # sold most in M, where it is two items; none of L is left
        fx.days["items"].append([code, "Item " + code, "TEES", "ZZ LAYER", "FAKE"])
        fx.LIST = fx.LIST + [(code, "ZZ LAYER", "TEES", "Y-1", LONG, "U", "Green", size)]
        fx.in_store(len(fx.days["items"]) - 1, units, units * 1000, units * 400)
    fx.index = index(fx.LIST, [("JACKET-M", STOCK[0][1], 4), ("JACKET-L", STOCK[0][1], 0)] + [(code, STOCK[0][1], n) for code, n in zip([x[0] for x in LAYER], (2, 0, 3, 4))])
    for row in fx.index["items"]:
        if row[0].startswith("LAYER"):
            row[ITEM_FIELDS.index("size_order")] = "SML".index(row[ITEM_FIELDS.index("size")])
    return fx


class Beside(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        html = page(shop(), WORK)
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

    def test_a_line_pressed_from_far_down_a_long_part_shows_its_own_from_the_start(self):
        for where, r, far, now in self.each("scrolled", "fromFar"):
            if "phone" not in where:
                self.assertLess(far["part"]["top"], -100)
                self.assertGreaterEqual(now["part"]["top"], 0)
                self.assertLess(now["part"]["top"], 40)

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
            net = self.cents(re.search(r"Where the S\$([\d,.]+) goes net sale", open_["detail"]).group(1))
            self.assertEqual(sum(self.cents(x) for x in re.findall(r"S\$([\d,]+\.\d\d)", open_["goes"])), net, "its parts are the whole net sale")
            for said in ("Every figure, by size and colour", "Each step from price to margin", "Its orders"):
                self.assertIn(said, open_["links"])
            self.assertRegex(r["orders"], r"(SHOPEE|LAZADA)-2026-10-\d\d")

    def test_with_products_the_picked_one_is_the_product_itself(self):
        for where, r, top, items, single in self.each("whole", "products", "items"):
            for x in (top, items):
                self.assertEqual((x["title"], x["best"]), ("MADE-UP JACKET", []))
                self.assertIn("Left S$", x["goes"])
                self.assertEqual(x["tables"], [[["MENS MADE-UP JACKET \u00b7 Men \u00b7 J-10 , by colour", "M"], ["Red", "31 4 left"]], [["Women's Made-up Jacket \u00b7 Women \u00b7 J-11 , by colour", "L"], ["Blue", "25 none left"]]])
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

    def test_the_head_of_the_picked_one_has_its_margin_after_fees_and_the_change(self):
        for where, r, top, five, brands in self.each("first", "five", "brands"):
            alpha = next(x for x in r["table"]["rows"] if "ZZ ALPHA" in x[0])
            self.assertTrue(top["about"][0].endswith(", " + alpha[3] + " after Shopee and Lazada fees"), top["about"])
            self.assertRegex(five["about"][0], r"margin before fees, \d+\.\d% after Shopee and Lazada fees$")
            was, change = next(x for x in r["brandsRows"] if x[0] == "ZZ ALPHA")[3:5]
            self.assertEqual(brands["about"][2], "Up %s against Sep 2026, S$%s" % (change, was))

    def test_every_figure_of_a_category_is_one_press_away(self):
        for where, r, five, rows in self.each("five", "figuresOf"):
            self.assertIn("Every figure of this category", five["links"])
            self.assertEqual((rows[0][:3], rows[1][:3]), (["Category", "Qty", "Sales"], ["PINS", "12", "160.00"]))

    def test_a_product_under_a_brand_on_one_channel_has_the_orders_and_steps_of_that_channel(self):
        for where, r, own in self.each("own"):
            self.assertEqual(set(own), {"itemLines:brands-shopee", "itemLines:brands-lazada"})
            for name, x in own.items():
                mine, other = ("SHOPEE", "LAZADA") if "shopee" in name else ("LAZADA", "SHOPEE")
                self.assertGreater(sum(o.startswith(mine) for o in x["orders"]), 5)
                self.assertEqual([o for o in x["orders"] if o.startswith(other)], [], name)
                net = re.search(r"Where the S\$([\d,.]+) goes net sale", x["steps"]).group(1)
                self.assertEqual(re.search(r"Net sale ([\d,.]+) 100\.0% of net sale", x["steps"]).group(1), net, "the steps end at the net sale of its own channel")
                self.assertEqual(x["channels"][1:], [mine.capitalize()], "and have no column of another one")

    def test_a_grid_adds_up_two_items_of_one_size_and_has_the_sizes_in_their_order(self):
        for where, r, top, items in self.each("layer", "layerItems"):
            for x in (top, items):
                self.assertEqual(x["tables"], [[["Unisex \u00b7 Y-1 , by colour", "S", "M", "L"], ["Green", "1 2 left", "5 7 left", "2 none left"]]])
                self.assertEqual(x["big"], "8 units 9 in stock", "the stock of all its sizes")

    def test_none_left_is_red(self):
        for where, r, cells, red in self.each("cells", "red"):
            for x in cells:
                self.assertEqual((x["color"] == red, x["back"] != "rgba(0, 0, 0, 0)"), ("none left" in x["words"],) * 2, x["words"])
            self.assertEqual(sum(x["color"] == red for x in cells), 1)

    def test_a_newly_picked_line_starts_with_nothing_unfolded_and_five_products(self):
        for where, r, x in self.each("afresh"):
            self.assertEqual((r["unfolded"], x["title"], x["folds"], x["open"], len(x["best"])), (1, "CAPS", 0, 0, 5))
            self.assertIn("Show all 8 products", x["links"])
            self.assertEqual((r["unfoldedOne"], r["afreshOne"]), (3, 0), "also from product to product")

    def test_the_excel_file_of_a_table_keeps_its_name_whatever_is_picked_beside_it(self):
        for where, r, files in self.each("files"):
            for name, (chart, table) in files.items():
                self.assertEqual(chart, table, name)
                self.assertGreater(len(table), 0, name)
            self.assertEqual([files[g][0] for g in ("product", "category", "brand")], [["Top sellers"]] * 3)
            self.assertEqual(files["brands marketplace"][0], ["Brands on Shopee, Oct 2026", "Brands on Lazada, Oct 2026"])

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


# The same lists under the Hub's own menu, filters and heading (hub_place.js), as high as they are there. put(): a list with its long part
# unfolded, read from far down. at(): where the lines, the part and the focus are.
ON_HUB = r"""
    const wait = async (n) => { for (let i = 0; i < (n || 6); i++) await tick(); }, rows = () => all(".xbc-beside > .xbc-rows > .xbc-row"), css = (e, n) => parseFloat(getComputedStyle(e).getPropertyValue(n)) || 0;
    const room = document.createElement("div"); room.style.height = "2000px"; view.after(room); window.rows = rows;
    window.at = () => { const l = all(".xbc-beside")[0], f = document.activeElement; return { top: css(document.documentElement, "--bar-h") + css(l, "--head-h"), menu: box(document.getElementById("ctrls")).bottom, rows: rows().map(box), part: box(all(".xbc-panel")[0]), on: rows().indexOf(f), focus: box(f), tall: innerHeight, y: scrollY, touch: matchMedia("(pointer: coarse)").matches,
      over: rows().filter((r) => [...r.querySelectorAll(".xbc-name > *, .xbc-track, .xbc-val")].some((e) => { const a = box(e), b = box(r); return a.height && (a.top < b.top - 1 || a.bottom > b.bottom + 1); })).length, onBar: rows().filter((r) => box(r.querySelector(".xbc-name")).bottom > box(r.querySelector(".xbc-track")).top && r.closest(".xbc-beside.stack")).length }; };
    window.put = async (kind, down) => {
      if (["products", "brands"].includes(kind)) { on = "items"; iv = itemsOf("all"); Object.assign(isel, { tab: kind, sides: {}, query: "", brand: "", open: "" }); } else { on = "top"; tv = topOf({ groupBy: kind }); sel.groupBy = kind; sel.side = {}; }
      scrollTo(0, 0); draw(); await wait(); if (!all(".xbc-detail").length) all(".xbc-best > .xbc-row")[0].click();
      for (let b; (b = all('.xbc-fold > [aria-expanded="false"]')[0]);) { b.click(); await tick(); } await wait();
      scrollTo(0, box(all(".xbc-beside")[0]).top + scrollY + (down || 0) - at().top); await wait(); return at();
    };
    window.READY = true;
"""


def hub_page():
    """The made-up page with the Hub's menu, filters and headings around it, drawn again on every press as the Hub does it."""
    out = page(shop(), ON_HUB)
    for old, new in (("  while (innerWidth + \"px\" !== frameElement.style.width) await tick();\n", ""),
                     ('<div id="view"></div><script>', '<div class="wrap" id="app"><div id="top"><div class="xbt-band"><div style="height: 28px">Title</div><nav class="xbt-tabs"><button class="xbt-tab">Page</button></nav></div></div><div id="tabs"></div><div id="ctrls" class="fb-host"><div class="fb" style="height: 90px">Filters</div></div><main id="view" class="stack" tabindex="-1"></main></div>'
                      "<script>window.requestAnimationFrame = (f) => setTimeout(() => f(performance.now()), 16);</script><script>" + (DASH / "hub" / "hub_place.js").read_text(encoding="utf-8") + "</script><script>"),
                     ("body { margin: 0;", "".join((DASH / f).read_text(encoding="utf-8") for f in ("shared/xb_dash_top.css", "shared/xb_headings.css", "hub/hub_place.css")) + "body { margin: 0;"),
                     ("  const draw = () => {", '  const place = XBHubPlace.make({ view, band: document.getElementById("top"), tabs: document.getElementById("tabs"), bar: document.getElementById("ctrls"), root: document.documentElement, settle: fit, pages: () => [], now: () => ({}), onPick: () => {} });\n  const draw = () => place.hold(paint), paint = () => {')):
        assert out.count(old) == 1, old
        out = out.replace(old, new)
    return out


class OnTheHub(unittest.TestCase):
    """A low window: a laptop's browser leaves 600 to 790 px for the page. Real mouse, wheel and keys."""

    KINDS = ("product", "category", "brands")

    @classmethod
    def setUpClass(cls):
        cls.mouse, cls.touch, cls.end, cls.press = {}, {}, {}, {}
        with Hand(hub_page(), 1280, 650) as hand:
            def size(w, h):
                hand.ask("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)
                hand.frames()
            for touch, got, heights in ((False, cls.mouse, (600, 650, 900)), (True, cls.touch, (600, 700))):
                hand.ask("Emulation.setTouchEmulationEnabled", enabled=touch)
                for h in heights:
                    size(1366 if h == 650 else 1280, h)
                    for kind in cls.KINDS:
                        got[kind, h] = hand.js("put('%s', 300)" % kind)
                        hand.js("rows()[0].focus({ preventScroll: true })")
                        for key, code in (("End", 35), ("ArrowUp", 38)):
                            hand.ask("Input.dispatchKeyEvent", type="rawKeyDown", key=key, code=key, windowsVirtualKeyCode=code)
                            hand.frames()
                            cls.end[kind, h, touch, key] = hand.js("at()")
            hand.ask("Emulation.setTouchEmulationEnabled", enabled=False)
            size(1280, 650)
            for kind in cls.KINDS:
                hand.js("put('%s', 300)" % kind)
                hand.press("rows()[2]")
                cls.press[kind] = hand.js("at()")

    def test_the_menu_and_the_heading_are_as_high_as_on_the_hub(self):
        for (kind, h), r in self.mouse.items():
            self.assertTrue(160 <= r["top"] <= 215, (kind, h, r["top"]))
            self.assertGreater(r["top"] - r["menu"], 30, "with the heading under the menu")

    def test_all_lines_stay_in_view_while_the_part_beside_them_is_read(self):
        for (kind, h), r in self.mouse.items():
            with self.subTest(kind, height=h):
                self.assertLess(r["part"]["top"], r["top"] - 200, "far down")
                self.assertGreater(r["part"]["bottom"], r["tall"] - 100)
                self.assertGreaterEqual(len(r["rows"]), 6)
                self.assertGreaterEqual(r["rows"][0]["top"], r["top"], "under the heading")
                self.assertLessEqual(r["rows"][-1]["bottom"], r["tall"])
                for a, b in zip(r["rows"], r["rows"][1:]):
                    self.assertAlmostEqual(b["top"], a["bottom"], delta=1)
                self.assertEqual((r["over"], r["onBar"]), (0, 0), "no word is cut off or on another line")
        self.assertEqual({len(self.mouse[k, 650]["rows"]) for k in ("product", "brands")}, {10})

    def test_the_lines_have_their_full_height_where_there_is_room(self):
        self.assertEqual([round(self.mouse[k, 900]["rows"][0]["height"]) for k in ("product", "brands")], [48, 50])

    def test_the_keyboard_never_goes_to_a_line_that_is_out_of_view(self):
        for (kind, h, touch, key), r in self.end.items():
            with self.subTest(kind, height=h, touch=touch, key=key):
                self.assertEqual(r["on"], len(r["rows"]) - (1 if key == "End" else 2))
                self.assertGreaterEqual(r["focus"]["top"], r["top"] - 1)
                self.assertLessEqual(r["focus"]["bottom"], r["tall"] + 1)

    def test_a_line_is_high_enough_for_a_thumb_on_a_touch_screen(self):
        for (kind, h), r in self.touch.items():
            with self.subTest(kind, height=h):
                self.assertTrue(r["touch"])
                self.assertGreaterEqual(round(min(x["height"] for x in r["rows"]), 1), 44)
                if h > 600:
                    self.assertLessEqual(r["rows"][-1]["bottom"], r["tall"], "and all of them are in view")
        few = self.touch["product", 600]
        self.assertLess(few["rows"][0]["top"], 0, "where ten of that height do not fit, they go with the page")

    def test_a_press_from_far_down_shows_the_new_part_from_its_start(self):
        for kind, r in self.press.items():
            with self.subTest(kind):
                self.assertAlmostEqual(r["part"]["top"], r["top"] + 8, delta=3)
                self.assertGreaterEqual(r["rows"][0]["top"], r["top"])
                self.assertLessEqual(r["rows"][-1]["bottom"], r["tall"])


if __name__ == "__main__":
    unittest.main()
