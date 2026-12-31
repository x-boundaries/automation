"""The charts of Top sellers and of Items and brands show all of their list (#292 row 311): "Show all" in the heading and under the lines, a
long list 200 lines at a time, "First 10 only" back, and every brand in the chart with dots. The picked line, the search and the place on
the screen stay. The real modules on the Hub's page (tests/test_hub_steady_look.py) in headless Chrome, with made-up sales only."""

import re
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests.test_hub_place import Hand
from tests.test_hub_products import Shop, index
from tests.test_hub_steady_look import WIDTHS, steady_page

ITEMS, BRANDS = 430, 30                    # over two steps of 200 lines, and over 12 dots

WORK = r"""
    const list = () => all(".xbc-beside")[0], rows = () => [...list().querySelectorAll(":scope > .xbc-rows > .xbc-row")], picked = () => rows().find((e) => e.getAttribute("aria-expanded") === "true"), links = (root) => [...root.querySelectorAll("[data-xbc-do]")].filter((e) => /\|(more|first)$/.test(e.getAttribute("data-xbc-do")));
    const said = (e) => (e.checkVisibility({ visibilityProperty: true, opacityProperty: true }) ? "" : "not to be seen: ") + e.textContent.trim();
    const under = () => links(list()), over = () => links(bands()[0]), menuEnd = () => box(document.getElementById("ctrls")).bottom, press = (b) => { const at = performance.now(); b.click(); b.getBoundingClientRect(); return Math.round(performance.now() - at); };
    const state = () => ({ lines: rows().length, picked: picked() ? words(picked().querySelector(".xbc-name > span")) : "", over: over().map(said), under: under().map(said), says: all("p").map((e) => (/(first [\d,]+ of )?[\d,]+ (products|items|brands) by [^\u00b7.]*/.exec(e.textContent) || [""])[0]).find((t) => t) || "", wide: document.documentElement.scrollWidth - innerWidth });
    window.openPage = async (name) => { scrollTo(0, 0); sel.query = ""; await go(name, "chart"); await wait(); return state(); };
    window.top_ = async (text) => { const b = over().find((e) => said(e) === text), y = box(b.closest(".tbar, .xb-title")).top, ms = press(b); await wait(); return Object.assign(state(), { ms, moved: Math.round(box(over()[0].closest(".tbar, .xb-title")).top - y) }); };
    window.under_ = async (text) => { const last = rows()[rows().length - 1], key = last.getAttribute("data-xbc-key"), n = rows().length; last.scrollIntoView({ block: "center" }); await wait(); const y = box(last).top; { const b = under().find((e) => said(e) === text); if (!b) throw new Error(text + " is not under the list: " + under().map(said)); press(b); } await wait();
      const now = rows().find((e) => e.getAttribute("data-xbc-key") === key); return Object.assign(state(), { moved: now && Math.round(box(now).top - y), focus: rows().indexOf(document.activeElement), before: n, first: Math.round(box(rows()[0]).top - menuEnd()), tall: innerHeight }); };
    window.pick_ = async (n) => { const e = rows()[n]; e.scrollIntoView({ block: "center" }); await wait(); const y = box(e).top; e.click(); await wait(); const p = document.querySelector(".xbc-panel"), r = p && box(p); return Object.assign(state(), { moved: Math.round(box(rows()[n]).top - y), part: r && { top: Math.round(r.top - menuEnd()), bottom: Math.round(r.bottom), left: r.left, right: box(rows()[n]).right }, tall: innerHeight }); };
    window.find_ = async (q) => { sel.query = isel.query = q; if (on === "top") tv = topOf({ groupBy: sel.groupBy, query: q }); draw(); await wait(); return state(); };
    const dotWords = () => ({ dots: all(".xbc-dot").length, buttons: all('[data-xbc-do$="|dots"]').map(words), says: view.innerText });
    window.dots_ = async () => { const out = [dotWords()], b = () => all('[data-xbc-do$="|dots"]')[0]; b().scrollIntoView({ block: "center" }); await wait(); const y = box(b()).top; out.push(Object.assign({ ms: press(b()) }, dotWords())); await wait(); out[1].moved = Math.round(box(b()).top - y);
      const far = all(".xbc-dot").slice(-1)[0], brand = far.getAttribute("data-xbc-key").split("|").pop(); far.click(); await wait(); out.push(Object.assign({ brand }, dotWords(), state())); b().click(); await wait(); out.push(dotWords()); return out; };
"""


def big_shop():
    fx = Shop()
    for n in range(ITEMS):
        code, brand, size = "MANY-%03d" % n, "ZZ BRAND %02d" % (n % BRANDS), "One"
        fx.days["items"].append([code, "Item " + code, "TENTS", brand, "FAKE"])
        fx.LIST = fx.LIST + [(code, brand, "TENTS", "M-%03d" % n, "Made-up Tent %03d" % n, "U", "", size)]
        fx.in_store(len(fx.days["items"]) - 1, 1 + n % 7, (ITEMS + 5 - n) * 100, (ITEMS - n) * 40)
    for n in range(5):                      # five brands that only came back
        fx.days["items"].append(["GONE-%d" % n, "Made-up Rope", "ROPES", "ZZ GONE %d" % n, "FAKE"])
        fx.in_store(len(fx.days["items"]) - 1, -1, -500, -200, back=1)
    fx.index = index(fx.LIST)
    return fx


class ShowAll(unittest.TestCase):
    LISTS = {"Top sellers by product": "products", "Items and brands, products": "products", "Items and brands, items": "items"}

    @classmethod
    def setUpClass(cls):
        text, cls.r = steady_page(big_shop(), WORK), {}

        def at_width(w):
            with Hand(text, w, WIDTHS[w]) as hand:
                js, out = hand.js, {}
                for name, word in cls.LISTS.items():
                    r = out[name] = {"start": js("openPage('%s')" % name)}
                    total = r["total"] = int(re.search(r"of (\d+) ", r["start"]["over"][0]).group(1)) if r["start"]["over"] else 0
                    if not total:
                        continue
                    r["step"] = js("top_('Show 200 of %d %s')" % (total, word))
                    r["picked"] = js("pick_(150)")
                    r["more"] = js("under_('Show 200 more')")
                    r["all"] = js("top_('Show all %d %s')" % (total, word))
                    r["found"], r["lost"] = js("find_('Tent 01')"), js("find_('')")
                    r["back"] = js("under_('First 10 only')")
                    r["again"] = js("under_('Show 200 of %d %s')" % (total, word))
                r = out["brands"] = {"start": js("openPage('Items and brands, brands')")}
                if r["start"]["over"]:
                    r["all"], r["few"] = js("top_('%s')" % r["start"]["over"][0]), js("under_('First 10 only')")
                    r["dots"] = js("dots_()")
                return out
        with ThreadPoolExecutor(2) as pool:
            cls.r = dict(zip((1280, 375), pool.map(at_width, (1280, 375))))

    def lists(self):
        """Each list at each width -> its width, what was seen, how many lines it has, what they are."""
        out = []
        for w, r in self.r.items():
            for name in self.LISTS:
                self.assertGreater(r[name]["total"], ITEMS, (w, name, "no Show all over the chart"))
                out.append((w, r[name], r[name]["total"], self.LISTS[name]))
        return out

    def test_ten_lines_from_the_start_with_show_all_over_and_under_them(self):
        for _, r, total, word in self.lists():
            self.assertEqual(r["start"]["lines"], 10)
            self.assertEqual((r["start"]["over"], r["start"]["under"]), (["Show 200 of %d %s" % (total, word)],) * 2)
            self.assertRegex(r["start"]["says"], r"^first 10 of %d %s" % (total, word))

    def test_a_long_list_opens_in_steps_and_says_how_many_there_are_and_their_share(self):
        for _, r, total, word in self.lists():
            share = lambda x: int((re.search(r"(\d+)% of all", x["says"]) or [0, 100])[1])  # none is said when what came back makes it over 100%  # noqa: E731
            self.assertEqual([r[k]["lines"] for k in ("step", "more", "all")], [200, 400, total])
            self.assertEqual(r["step"]["over"], ["Show 200 more", "First 10 only"])
            self.assertEqual((r["more"]["over"], r["all"]["over"]), (["Show all %d %s" % (total, word), "First 10 only"], ["First 10 only"]))
            self.assertRegex(r["step"]["says"], r"^first 200 of %d %s" % (total, word))
            self.assertRegex(r["all"]["says"], r"^%d %s" % (total, word))
            self.assertLess(share(r["start"]), share(r["step"]))
            self.assertLess(share(r["step"]), share(r["all"]) + 1)

    def test_the_heading_stays_where_it_was_and_the_page_stays_quick(self):
        for _, r, *_ in self.lists():
            for k in ("step", "all"):
                self.assertAlmostEqual(r[k]["moved"], 0, delta=1)
                self.assertLess(r[k]["ms"], 1000)
                self.assertLessEqual(r[k]["wide"], 0)

    def test_under_the_list_more_lines_follow_the_last_one_which_stays_in_its_place(self):
        for _, r, *_ in self.lists():
            self.assertAlmostEqual(r["more"]["moved"], 0, delta=1)
            self.assertEqual(r["more"]["focus"], r["more"]["before"], "the first of the new lines is next")

    def test_the_picked_line_stays_picked_and_its_part_stands_beside_it(self):
        for w, r, *_ in self.lists():
            name = r["picked"]["picked"]
            self.assertTrue(name)
            self.assertAlmostEqual(r["picked"]["moved"], 0, delta=1)
            if w > 820:
                part = r["picked"]["part"]
                self.assertGreater(part["left"], part["right"])
                self.assertGreaterEqual(part["top"], 0)
                self.assertLessEqual(part["bottom"], r["picked"]["tall"])
            self.assertEqual([r[k]["picked"] for k in ("more", "all")], [name] * 2)
            self.assertEqual((r["back"]["lines"], r["back"]["picked"]), (11, name), "the first ten, and the picked one under them")

    def test_a_search_keeps_what_was_opened(self):
        for _, r, total, _ in self.lists():
            self.assertTrue(0 < r["found"]["lines"] < 50, r["found"])
            self.assertEqual(r["lost"]["lines"], total)

    def test_first_ten_only_under_the_list_leads_to_its_start(self):
        for _, r, total, word in self.lists():
            self.assertTrue(0 <= r["back"]["first"] < r["back"]["tall"] / 2, r["back"]["first"])
            self.assertEqual(r["back"]["over"], ["Show 200 of %d %s" % (total, word)])
            self.assertEqual(r["again"]["lines"], 200)

    def test_every_brand_with_sales_is_a_line_and_a_dot(self):
        for w, r in self.r.items():
            with self.subTest(width=w):
                b = r["brands"]
                brands = int(re.search(r"Show all (\d+) brands", b["start"]["over"][0]).group(1))
                self.assertGreater(brands, BRANDS)
                self.assertEqual((b["start"]["lines"], b["all"]["lines"], b["few"]["lines"]), (10, brands, 10))
                start, whole, press, few = b["dots"]
                self.assertEqual((start["dots"], start["buttons"]), (12, ["Show all %d brands" % brands]))
                self.assertEqual((whole["dots"], whole["buttons"]), (brands, ["First 12 only"]))
                self.assertAlmostEqual(whole["moved"], 0, delta=1)
                self.assertLess(whole["ms"], 1000)
                self.assertEqual((press["dots"], press["picked"]), (brands, press["brand"]), "a pressed dot opens its brand, and all dots stay")
                self.assertEqual(few["dots"], 12)

    def test_the_brands_without_a_place_in_the_chart_are_all_named(self):
        for w, r in self.r.items():
            start, whole = r["brands"]["dots"][:2]
            self.assertIn("smaller brands sold", start["says"])
            self.assertNotIn("smaller brands sold", whole["says"])
            self.assertIn("and 3 more", start["says"])
            line = next(x for x in whole["says"].split("\n") if "no sales are left after returns" in x)
            for n in range(5):
                self.assertIn("ZZ GONE %d" % n, line, w)


if __name__ == "__main__":
    unittest.main()
