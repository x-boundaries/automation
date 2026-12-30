"""Whole products in the Hub (#292 rows 132 and 214): what one product is, the same total by product and by item, and the charts of
products, brands and an item's steps on a page in headless Chrome at a computer's and a phone's size, light and dark. The real modules
run on made-up files only; no network. A missing Node or Chrome fails the tests."""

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
MODULES = ["shared/xb_charts.js", "hub/hub_metrics.js", "sales_margin_desk/top_sellers.js", "hub/hub_shopify.js", "hub/hub_fees.js", "hub/hub_brands.js", "hub/hub_marketplace.js", "hub/hub_orders.js", "hub/hub_notes.js", "hub/hub_words.js"]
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
        self.assertRegex(fx.run(call)[0], r"The first 10 of \d+ products by units: \d\d?% of all units here\.")
        back = next(r for r in fx.days["rows"] if r[2] == 7)
        back[3] -= fx.run(dict(TOP, fn="top", groupBy="product"))[0]["total"]["units"] - 1        # one unit is left in all
        self.assertRegex(fx.run(call)[0], r"The first 10 of \d+ products by units\.<")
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


# The two pages as the Hub draws them: again on every press, with the charts' own listener.
PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>__CSS__
* { box-sizing: border-box; } :root { --surface: #fff; --sunk: #f1eee4; --ink: #1c1d1d; --muted: #6b6661; --line: #e3dfd2; --line-strong: #8c867d; --accent: #0f1e3d; --accent-soft: #edf1f9; --crit: #b3261e; --navy: #0f1e3d; --on-navy: #fff; --on-navy-muted: #c3d8f6; }
:root[data-theme="dark"] { --surface: #1e1c1b; --sunk: #262422; --ink: #e8e8e1; --muted: #a8a29a; --line: #34312e; --line-strong: #6e6862; --accent: #c3d8f6; --accent-soft: #2a2f3a; --crit: #f28b82; }
body { margin: 0; padding: 0 16px; background: var(--surface); color: var(--ink); } .seg button, .linkbtn { min-height: 32px; }</style>
<script>if (window.name.includes("dark")) document.documentElement.dataset.theme = "dark";</script><div id="view"></div><script>__JS__</script><script>
(async () => {
  const job = __JOB__, out = window.__xbt_result = {}, errors = [], view = document.getElementById("view"), tick = () => new Promise((r) => setTimeout(r, 20));
  addEventListener("error", (e) => errors.push(e.message));
  while (innerWidth + "px" !== frameElement.style.width) await tick();
  const HM = XBHubMetrics, HB = XBHubBrands, TS = XBTopSellers, XC = XBCharts, M = XBHubMarketplace, N = XBHubNotes, W = XBHubWords;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const sh = M.shared(job.days, job.feed, M.items(job.net, M.parse(job.net))), model = HM.parseItemDays(sh.days), ts = TS.parseItemDays(sh.days), ix = TS.parseStockIndex(job.index, null), rows = HB.rows(sh.days, model), cat = HB.catalogue(ts.items, ix, TS.products(ix));
  const ui = { esc, charts: XC, styles: TS.styles, words: TS.WORDS, tbar: (t, r) => '<div class="tbar">' + (t ? "<h3>" + t + "</h3>" : "<span></span>") + '<div class="tbar-r">' + (r || "") + "</div></div>", moreBtn: () => "", moreCls: () => "", shortCls: () => "", allBtn: () => "", isAll: () => true, cls: (v) => (v < 0 ? " neg" : ""), arrow: (c) => (c == null ? "" : (c * 100).toFixed(1) + "%"),
    seg: (a, list, on, name) => '<div class="seg" role="group" aria-label="' + name + '">' + list.map((x) => '<button type="button" ' + a + '="' + x[0] + '" aria-pressed="' + (x[0] === on) + '">' + x[1] + "</button>").join("") + "</div>", guide: () => "", time: (t) => t };
  const from = TS.dayNum("2026-10-01"), to = TS.dayNum("2026-10-31"), tv = TS.buildView(ts, ix, { from, to, channels: [], groupBy: "product", query: "" }), iv = HB.view({ model, rows, shared: sh, catalogue: cat, raw: job.feed, month: "2026-10", channel: "all", compare: true });
  const span = { from, to, picked: false, keep: () => true }, sel = { groupBy: "product", sort: "units", dir: -1, open: {}, openP: {}, channels: "All channels" }, isel = { tab: "brands", open: "", brandOpen: "" };
  let on = "top";
  const draw = () => {
    const key = document.activeElement && document.activeElement.getAttribute("data-xbc-key");
    view.innerHTML = on === "top" ? TS.html(tv, sel, Object.assign({}, ui, { under: () => "", panel: (p) => HB.panel(rows, sh, Object.assign({ codes: p.skus.map((x) => x.code), id: "top|" + p.key, order: "", channels: HB.channels(model, job.feed.platforms) }, span), ui) })) : HB.html(iv, isel, ui);
    const again = key && [...view.querySelectorAll("[data-xbc-key]")].find((e) => e.getAttribute("data-xbc-key") === key); if (again) again.focus({ preventScroll: true });
  };
  XC.listen(view, TS.CHART, { pick: (k) => { TS.pick(sel, k); draw(); }, view: draw });
  XC.listen(view, HB.CHARTS.brands, { pick: (k) => { isel.brandOpen = isel.brandOpen === k ? "" : k; draw(); }, view: draw });
  XC.listen(view, HB.CHARTS.steps, { pick: () => {}, view: draw });
  const box = (e) => { const r = e.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height, text: e.textContent }; }, all = (q) => [...view.querySelectorAll(q)], seen = (q) => all(q).filter((e) => e.getClientRects().length).map(box);
  const wide = () => [document.documentElement.scrollWidth - innerWidth, ...all(".xbc").map((e) => e.scrollWidth - e.clientWidth)], words = (e) => e.innerText.replace(/\\s+/g, " ");
  window.show = { top: () => { on = "top"; draw(); }, brands: () => { on = "items"; isel.tab = "brands"; draw(); }, products: (open) => { on = "items"; isel.tab = "products"; isel.open = open; draw(); }, sel, isel, all };
  const press = (v) => all("[data-xbc-view]").find((b) => b.getAttribute("data-xbc-view").endsWith("|" + v)).click(), bar = (q) => all(q).map((e) => ({ words: words(e), bars: [...e.querySelectorAll(".xbc-bar")].map(box), high: e.getBoundingClientRect().height }));
  const cells = (row) => [...row.cells].map((c) => c.innerText.replace(/\\s+/g, " ").trim()), look = (e) => getComputedStyle(e);
  try {
    draw();
    const alpha = () => all('[data-xbc="topLines"] [data-xbc-key]').find((e) => e.getAttribute("data-xbc-key").includes("ALPHA"));
    out.top = { bars: bar('[data-xbc="topLines"] .xbc-row'), says: words(all(".xbc-view .facts")[0]), wide: wide(), hidden: look(all("table.top")[0].closest(".scroll")).visibility, fill: look(all(".xbc-bar")[0]).backgroundColor, sheet: all("table.top:not([data-noexport])").length };
    alpha().click();
    out.opened = { open: all("table.top").map((t) => t.querySelectorAll('tr.prod[aria-expanded="true"]').length), prods: all("table.top").map((t) => t.querySelectorAll("tr.prod").length), words: words(all("table.top")[0]), wide: wide(), steps: bar('[data-xbc="itemSteps"] .xbc-row') };
    all("[data-xbc-view]").find((b) => b.getAttribute("data-xbc-view") === "itemSteps|table").click(); out.stepTable = [...all("table.top")[0].querySelectorAll('table.in tbody tr')].map(cells);
    all("[data-xbc-view]").find((b) => b.getAttribute("data-xbc-view") === "itemSteps|chart").click();
    alpha().click(); out.closed = [all("tr.prod[aria-expanded=true]").length, all("table.top").length];
    press("table"); out.topTable = { bars: all('[data-xbc="topLines"]').length, shown: look(all("table.top")[0].closest(".scroll")).visibility, rows: all("table.top tr.prod").map(cells), total: cells(all("table.top tr.total")[0]) }; press("chart");
    show.brands();
    out.brands = { says: all(".facts").map(words), wide: wide(), dots: all(".xbc-dot").map((e) => { const p = e.querySelector(".xbc-point"); return { name: e.getAttribute("data-xbc-key").split("|").pop(), said: e.getAttribute("aria-label"), point: box(p), hit: box(e), fill: look(p).backgroundColor, edge: look(p).borderTopStyle }; }),
      tags: seen(".xbc-tag"), lineName: seen(".xbc-linename"), levels: all(".xbc-level").map((e) => [e.textContent, box(e).bottom]), line: [box(all(".xbc-line")[0]).bottom, look(all(".xbc-line")[0]).borderBottomStyle], noroom: seen(".xbc-noroom").map((x) => x.text), stops: all(".xbc-dot").filter((e) => e.tabIndex === 0).length, high: box(all("[data-xbc-view]")[0]).height };
    all(".xbc-dot")[0].focus(); document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, cancelable: true })); out.next = document.activeElement.getAttribute("data-xbc-key");
    all(".xbc-dot")[0].click(); out.best = { rows: bar('[data-xbc="brandBest"] .xbc-row').map((x) => x.words), open: all(".xbc-dot[aria-expanded=true]").length, wide: wide(), see: all("[data-ibrand]").map((e) => e.getAttribute("data-ibrand")) };
    press("table"); out.brandTable = { dots: all(".xbc-dot").length, rows: all("#brandsAll tbody tr").map(cells) }; press("chart");
  } catch (e) { out.error = String(e.stack || e); }
  out.errors = errors; window.__xbt_done = true;
})();
</script>"""


def page(fx):
    js = "\n".join((DASH / m).read_text(encoding="utf-8") for m in MODULES)
    job = json.dumps({"days": fx.days, "feed": fx.feed, "net": fx.net, "index": fx.index}).replace("</", "<\\/")
    return PAGE.replace("__CSS__", "\n".join((DASH / s).read_text(encoding="utf-8") for s in STYLES)).replace("__JS__", js).replace("__JOB__", job)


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
            self.assertEqual([self.money(b["words"]) for b in bars], [self.money(x[2]) for x in rows[:10]])
            wide = [b["bars"][0]["width"] for b in bars]
            self.assertAlmostEqual(wide[1] / wide[0], units(bars[1]) / units(bars[0]), delta=.02, msg="a bar is as long as its units")
            total = r["topTable"]["total"]
            self.assertEqual((sum(int(x[1]) for x in rows), sum(self.money(x[2]) for x in rows)), (int(total[1]), self.money(total[2])))
            self.assertIn("%d%% of all units here" % round(100 * sum(map(units, bars)) / int(total[1])), r["top"]["says"])
            self.assertEqual((r["top"]["hidden"], r["topTable"]["shown"], r["topTable"]["bars"]), ("hidden", "visible", 0))

    def test_a_press_opens_the_styles_colours_and_sizes_once_and_a_second_press_shuts_them(self):
        for r in self.r.values():
            self.assertEqual((r["opened"]["open"], r["opened"]["prods"][0]), ([1, 0], 1), "under the chart, and not again in the table behind it")
            for said in ("MENS MADE-UP JACKET", "Women's Made-up Jacket", "Red \u00b7 M", "Blue \u00b7 L", "From price to margin"):
                self.assertIn(said, r["opened"]["words"])
            self.assertEqual(r["closed"], [0, 1])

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
        self.assertIn("more came back than was sold: ZZ DELTA.", says)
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
            self.assertEqual((r["best"]["open"], r["best"]["see"]), (1, ["ZZ ALPHA"]))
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
