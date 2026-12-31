"""One look on every page of the XB Performance Hub (#292 rows 295 and 297 to 299): a section's heading keeps its band and its size, and
Chart, Table and the other buttons keep their place, in both views and while the heading follows the scroll; a table or a chart is as
wide as its card, its last figures at the right end (row 306) and each name over its figures; no two tables stand side by side; and a
long table stays quick (row 300). The real modules on a page in headless Chrome at 1280, 1536 and 375 px, with
the Hub's own menu, headings and column titles. Made-up files only; no network. A missing Node or Chrome fails the tests."""

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests.test_hub_ac1_money import build_money
from tests.test_hub_beside import shop
from tests.test_hub_faults_open import drawn
from tests.test_hub_place import Hand
from tests.test_hub_products import DASH, page
from tests.test_hub_sales_charts import MAIN, STORES
from tests.test_xb_dash_top import run_chrome

WIDTHS = {1280: 800, 1536: 860, 375: 812}
WHITE = "rgb(255, 255, 255)"
# The page's own buttons, as the Hub's shell writes them.
BUTTON = """'<button type="button" class="linkbtn" data-%s="' + %s + '">' + %s + "</button>\""""
WORK = r"""
    const wait = async (n) => { for (let i = 0; i < (n || 4); i++) await tick(); }, F = __EXTRA__, room = document.createElement("div"); room.style.height = "2500px"; view.after(room);
    const COLS = XBColumns.make({ common: {}, tables: {}, other: () => "", GUIDES: {} }), money = (c) => (c < 0 ? "-" : "") + "S$" + HM.formatCents(Math.abs(c)), how = (n) => '<details class="how-t"><summary>How this is worked out</summary><p>' + n.map(esc).join(" ") + "</p></details>";
    const smodel = HM.parseItemDays(F.sales.days), feed = HM.parseMarginFeed(F.sales.feed), old = HM.parseAc1Money(F.money);
    const S = XBHubSalesCharts.make({ HM, XC, esc, money, how, arrow: (c) => c === null ? "" : HM.formatPct(Math.abs(c)), dates: XBColumns.dates, hold: (f) => f(), storage: () => localStorage, data: () => ({ model: smodel, feed, stores: F.stores }), channels: () => [], month: () => "2026-11", compare: () => true, notes: () => [], more: () => ({ button: ui.moreBtn("trend"), cls: "" }) });
    const PAGES = {};
    for (const g of ["product", "category", "brand"]) PAGES["Top sellers by " + g] = () => { on = "top"; tv = topOf({ groupBy: g }); Object.assign(sel, { groupBy: g, side: {} }); return paint; };
    for (const t of ["products", "items", "brands"]) PAGES["Items and brands, " + t] = () => { on = "items"; iv = itemsOf("all"); Object.assign(isel, { tab: t, sides: {}, query: "", brand: "", open: "" }); return paint; };
    const both = itemsOf("marketplace"); PAGES["Items and brands, brands of Shopee and Lazada"] = () => { on = "items"; iv = both; Object.assign(isel, { tab: "brands", sides: {}, query: "", brand: "", open: "" }); return paint; };
    for (const t of ["home", "trend", "stores"]) PAGES["Sales, " + t] = () => () => { view.innerHTML = '<section class="panel">' + S.html(t) + "</section>"; };
    PAGES["Before August 2026"] = () => () => { view.innerHTML = XBHubOldSales.html(old, {}, { HM, XC, esc, money, how, arrow: (c) => HM.formatPct(c), allBtn: ui.allBtn, shortCls: () => "" }); };
    // A press on Chart or Table draws the page again, as the Hub does it.
    const END = '<div class="xb-end"><div class="tbar-r"><button type="button" class="linkbtn">Export to Excel</button></div></div>';      // the end line of a section: its button is not one of the heading's
    const go = async (name, v) => { const now = PAGES[name](); window.shown = () => place.hold(() => { now(); all(".scroll, .sc-charts, .xbc-beside").slice(-1)[0].insertAdjacentHTML("afterend", END); COLS.dress(view); fit(); }); draw(); await wait(1);
      const b = all("[data-xbc-view]").filter((e) => e.closest(".tbar, .xb-title") && !e.closest(".xbc-panel") && e.getAttribute("data-xbc-view").endsWith("|" + v)); for (const id of b.map((e) => e.getAttribute("data-xbc-view"))) all("[data-xbc-view]").find((e) => e.getAttribute("data-xbc-view") === id).click(); draw(); await wait(); };
    // The whole Home, as the page puts it together: the headline and the channels in one card with the months, then the next card.
    const from = XBHubHome.channelRows(HM.channelGroupTable(smodel, "2026-11"), (k) => "Channel " + k, { esc, arrow: (c) => HM.formatPct(Math.abs(c)), parts: (k, cents) => [{ v: cents, c: "one" }] });
    window.home = async () => {
      window.shown = () => place.hold(() => { view.innerHTML = '<div class="calm stack"><section class="panel"><div><h1 class="calm-headline">November is ahead of October.</h1></div><div class="xb-stack"><div>' + from + "</div><div>" + S.html("home") + '</div></div></section><section class="panel"><h2>Needs attention</h2><p>Nothing.</p></section></div>'; COLS.dress(view); fit(); });
      scrollTo(0, 0); draw(); await wait(); const band = look(all("table.from thead th")[0]).backgroundColor, out = { band, names: all("table.from tbody th").length, seen: {}, after: 0 }, end = box(all("table.from")[0]).bottom + scrollY;
      for (let y = 0; y < end + 100; y += 20) { scrollTo(0, y); await wait(3);
        const top = box(document.getElementById("ctrls")).bottom, drawn = [...document.querySelectorAll(".hub-head b, .hub-cols .xb-head, #view .xb-head")].filter((e) => { const b = box(e), x = look(e).visibility === "visible" && b.top >= top - 1 && b.bottom <= innerHeight && document.elementFromPoint(b.left + 4, b.top + b.height / 2); return /Where sales came from/.test(words(e)) && x && (x === e || x.contains(e)); });
        const back = (e) => { for (; e; e = e.parentElement) { const c = look(e).backgroundColor; if (c !== "rgba(0, 0, 0, 0)") return c; } }; const as = drawn.map(back).join(" and "); (out.seen[as] = out.seen[as] || []).push(y); if (box(all("table.from")[0]).top < top - 40 && box(all("table.from tr.total")[0]).top > top + 90 && drawn.length !== 1) out.after++; }
      scrollTo(0, 0); return out; };
    // What a reader sees of a section's heading: its band, its letters, and where each button ends, from the right end of the band.
    const see = (e, h) => { const b = box(e), c = look(e), t = look(h); return { left: Math.round(b.left), right: Math.round(b.right), high: Math.round(b.height), back: c.backgroundColor, size: t.fontSize, weight: t.fontWeight, title: words(h), text: Math.round(box(h).left - b.left), middle: Math.round(box(h).top - b.top),
      buttons: [...e.querySelectorAll("button")].filter((x) => x.getClientRects().length && look(x).visibility !== "hidden").map((x) => [words(x), Math.round(b.right - box(x).right), Math.round(box(x).top - b.top)]) }; };
    const bands = () => all(".tbar, .xb-title").filter((e) => e.querySelector("[data-xbc-view]") && !e.closest(".xbc-panel") && e.getClientRects().length);
    window.walk = async (name, v) => {
      scrollTo(0, 0); await go(name, v); await wait(); const e = bands()[0], h = e && e.querySelector("h2, h3, h4"), out = { bands: bands().length, rest: h ? see(e, h) : null, on: all("[data-xbc-view][aria-pressed=true]").map(words), wide: document.documentElement.scrollWidth - innerWidth };
      let n = e && e.nextElementSibling; while (n && box(n).height < 2) n = n.nextElementSibling; out.under = n ? Math.round(box(n).top - box(e).bottom) : null;
      const names = (root) => { const t = [...root.querySelectorAll("thead > tr:last-child > *")].filter((x) => x.getClientRects().length); return [...new Set(t.map((x) => [look(x).backgroundColor, look(x).color, look(x).borderBottomWidth, look(x).borderBottomColor].join(" | ")))]; }; if (v === "table" && n) out.names = names(n);
      if (!h) return out;
      const menu = () => box(document.getElementById("ctrls")).bottom; for (let i = 0; i < 2; i++) { scrollTo(0, scrollY + box(e).bottom - menu() + 60); await wait(6); }
      const f = [...document.querySelectorAll(".hub-head")].filter((x) => look(x).visibility !== "hidden"); out.heads = f.length; if (f.length) { out.follow = see(f[0], f[0].querySelector(".hub-head-t b")); out.gap = Math.round(box(f[0]).top - menu()); }
      if (out.names) out.follows = [...document.querySelectorAll(".hub-cols")].filter((x) => look(x).visibility !== "hidden").flatMap(names);
      scrollTo(0, 0); return out; };
    // A heading without buttons over its table: the colour under it at rest, and in the heading that follows the scroll.
    window.plain = async (name) => {
      scrollTo(0, 0); await go(name, "chart"); const out = {}, heads = () => all(".xb-told").filter((h) => h.getClientRects().length && look(h).position !== "absolute" && !h.closest(".xb-title, .xbc-panel, details"));
      for (let i = 0; i < heads().length; i++) { const h = heads()[i], at = [h, h.closest(".tbar")].filter(Boolean).map((e) => look(e).backgroundColor).find((c) => c !== "rgba(0, 0, 0, 0)");
        for (let n = 0; n < 2; n++) { scrollTo(0, scrollY + box(h).bottom - box(document.getElementById("ctrls")).bottom + 30); await wait(6); }
        const f = [...document.querySelectorAll(".hub-head")].filter((x) => look(x).visibility !== "hidden"); out[words(h)] = [at, f.map((x) => [words(x.querySelector("b")), look(x).backgroundColor])]; }
      scrollTo(0, 0); return out; };
    __ENDS__
    window.figures = async (name, v) => { scrollTo(0, 0); await go(name, v); return all(".scroll:not(.xbc-away) > table").filter((t) => t.getClientRects().length && !t.closest(".xbc-panel, details")).map(ends); };
    // A heading right over a chart, with buttons or without: the colour it stands on.
    window.overCharts = async (name) => { scrollTo(0, 0); await go(name, "chart"); return all("h2, h3").filter((h) => { let n = (h.closest(".tbar, .xb-title") || h).nextElementSibling; while (n && n.matches("p, .xbc-legend")) n = n.nextElementSibling; return h.getClientRects().length && !h.closest(".xbc-panel, .xb-told") && n && n.matches(".xbc, .sc-charts") && n.getClientRects().length; }).map((h) => [words(h), look(h.closest(".xb-title") || h).backgroundColor]); };
    // Every table and chart of the page, with the inner width of the card it stands in; the picked line's part beside its list has its own.
    window.widths = async (name, v) => {
      scrollTo(0, 0); await go(name, v); const card = (e) => e.closest("section, article") || view, inner = (e) => { const c = look(e), b = box(e); return [b.left + parseFloat(c.paddingLeft) + parseFloat(c.borderLeftWidth), b.right - parseFloat(c.paddingRight) - parseFloat(c.borderRightWidth)]; };
      return all(".scroll, .sc-charts > .xbc, .xbc-split, table").filter((e) => e.getClientRects().length && look(e).visibility !== "hidden" && !e.closest(".xbc-beside, .xbc-away, details")).map((e) => { const [l, r] = inner(card(e)), b = box(e); return { what: e.tagName + "." + e.className + " " + (e.dataset.tkey || e.id || ""), table: e.tagName === "TABLE", left: Math.round(b.left - l), right: Math.round(r - b.right), top: b.top, bottom: b.bottom, from: b.left, to: b.right }; }); };
    // A picked line with everything unfolded: each table, the room it has, and the band of its column names.
    window.opened = async (name) => {
      scrollTo(0, 0); await go(name, "chart"); const part = () => document.querySelector(".xbc-panel"); if (!part()) { all(".xbc-beside > .xbc-rows > .xbc-row")[0].click(); await wait(); } if (!document.querySelector(".xbc-panel .xbc-fold")) { document.querySelector(".xbc-panel .xbc-best > .xbc-row").click(); await wait(); }
      for (let b; (b = document.querySelector('.xbc-panel .xbc-fold > [aria-expanded="false"]'));) { b.click(); await tick(); } await wait(); const p = box(part()), folds = [...part().querySelectorAll(".xbc-fold")];
      return { charts: folds.filter((f) => f.querySelector(".xbc-rows")).map((f) => ({ of: words(f.firstChild), short: [...f.querySelectorAll(".xbc-rows > .xbc-row")].map((e) => Math.round(box(f).width - box(e).width)) })), folds: folds.map((f) => words(f.firstChild)), room: folds.map((f) => Math.round(p.right - p.left - box(f).width)), tables: folds.flatMap((f) => [...f.querySelectorAll(".scroll:not(.xbc-away)")].map((e) => { const t = e.querySelector("table"), a = box(e), b = box(f); return { of: words(f.firstChild), short: Math.round(Math.max(b.width - a.width, a.width - box(t).width)), bands: [...new Set([...t.tHead.rows[0].cells].filter((c) => c.getClientRects().length).map((c) => look(c).backgroundColor))] }; })) }; };
    window.PAGES = Object.keys(PAGES); window.READY = true;
"""


# Where the figures of a table end: each name over its own column, and the last column at the table's right end.
ENDS = r"""const ends = (t) => { const textEnd = (e) => { const r = document.createRange(); r.selectNodeContents(e); return Math.max(0, ...[...r.getClientRects()].filter((x) => x.width > .5 && x.height > 2).map((x) => x.right)); }, T = t.getBoundingClientRect(), head = [...t.tHead.rows].pop(), rows = [...t.tBodies].flatMap((b) => [...b.rows]).filter((r) => r.getClientRects().length && r.cells.length === head.cells.length).slice(0, 30);
      return { of: t.dataset.tkey || t.id || t.className, heads: t.tHead.rows.length, wide: T.width, cols: [...head.cells].map((h, i) => ({ n: h.classList.contains("n") && !h.querySelector(".xb-band"), name: textEnd(h) - T.left, figure: Math.max(0, ...rows.map((r) => textEnd(r.cells[i]))) - T.left })) }; };"""


def steady_page(fx=None, work=""):
    """work: more of the page's script, for the tests of one part (test_hub_show_all.py)."""
    sales = {"days": MAIN["item_days"], "feed": MAIN["feed"]}
    extra = json.dumps({"sales": sales, "stores": STORES, "money": build_money()}).replace("</", "<\\/")
    out = page(fx or shop(), WORK.replace("    window.PAGES = ", work + "    window.PAGES = ").replace("__ENDS__", ENDS).replace("__EXTRA__", extra))
    css = lambda *names: "".join((DASH / n).read_text(encoding="utf-8") for n in names)  # noqa: E731
    more = "".join("<script>%s</script>" % (DASH / n).read_text(encoding="utf-8") for n in ("hub/hub_place.js", "shared/xb_columns.js", "hub/hub_sales_charts.js", "hub/hub_old_sales.js"))
    home = (DASH / "hub/hub_home.js").read_text(encoding="utf-8")
    for old, new in (("  while (innerWidth + \"px\" !== frameElement.style.width) await tick();\n", ""),
                     ('<div id="view"></div><script>', '<div class="wrap" id="app"><div id="top"><div class="xbt-band"><div style="height: 28px">Title</div><nav class="xbt-tabs"><button class="xbt-tab">Page</button></nav></div></div><div id="tabs"></div><div id="ctrls" class="fb-host"><div class="fb" style="height: 60px">Filters</div></div><main id="view" class="stack" tabindex="-1"></main></div>'
                      "<script>window.requestAnimationFrame = (f) => setTimeout(() => f(performance.now()), 16);</script>" + more + "<script>"),
                     ("</script><script>\n(async () => {\n  const job", "</script><script>%s</script><script>\n(async () => {\n  const job" % home),
                     # In the order of the Hub's page: the shared look, the headings and the charts, then the Hub's own.
                     ("body { margin: 0;", css("shared/xb_dash_top.css", "shared/xb_look.css", "shared/xb_headings.css", "shared/xb_charts.css", "hub/hub_look.css", "hub/hub_place.css", "hub/hub_sales_charts.css") + ":root { --font-body: Arial, sans-serif; --bg: #f6f4ee; } button { font: inherit; } #view { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; } section.panel { padding: 16px; display: grid; gap: 12px; min-width: 0; } .panel-head { display: flex; flex-wrap: wrap; justify-content: space-between; } .scroll { overflow-x: auto; } table { border-collapse: collapse; width: 100%; } h1, h2, h3, h4, p { margin: 0; } body { font: 15px/1.5 Arial, sans-serif; margin: 0;"),
                     ('moreBtn: () => ""', "moreBtn: (k) => " + BUTTON % ("more", "k", '"More columns"')), ('allBtn: () => ""', "allBtn: (k, n, what) => " + BUTTON % ("showall", "k", '"Show all " + n + " " + what')),
                     ("  const draw = () => {", '  const place = XBHubPlace.make({ view, band: document.getElementById("top"), tabs: document.getElementById("tabs"), bar: document.getElementById("ctrls"), root: document.documentElement, settle: fit, pages: () => [], now: () => ({}), onPick: () => {} });\n  const draw = () => (window.shown || paint)(), paint = () => {')):
        assert out.count(old) == 1, (out.count(old), old)
        out = out.replace(old, new)
    return out


class OnEveryPage(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        text, cls.seen, cls.wide, cls.opened, cls.plain, cls.ends, cls.home, cls.over = steady_page(), {}, {}, {}, {}, {}, {}, {}

        def at_width(w):
            with Hand(text, w, WIDTHS[w]) as hand:
                names = hand.js("PAGES")
                for name in names:
                    for view in ("chart", "table"):
                        cls.seen[w, name, view] = hand.js("walk(%s, '%s')" % (json.dumps(name), view))
                        cls.wide[w, name, view] = hand.js("widths(%s, '%s')" % (json.dumps(name), view))
                        cls.ends[w, name, view] = hand.js("figures(%s, '%s')" % (json.dumps(name), view))
                    cls.over[w, name] = hand.js("overCharts(%s)" % json.dumps(name))
                    if name.startswith(("Top", "Items")):
                        cls.opened[w, name] = hand.js("opened(%s)" % json.dumps(name))
                cls.home[w] = hand.js("home()")
                if w == 375:
                    cls.plain = {name: hand.js("plain(%s)" % json.dumps(name)) for name in names}
                return names
        with ThreadPoolExecutor(len(WIDTHS)) as pool:          # one browser a width, at the same time
            cls.pages = list(pool.map(at_width, WIDTHS))[0]

    def test_every_page_with_a_chart_is_walked_in_both_views(self):
        self.assertEqual(len(self.pages), 11)
        self.assertEqual(len(self.seen), 3 * 11 * 2)
        for at, r in self.seen.items():
            self.assertGreaterEqual(r["bands"], 1, at)
            self.assertIn(at[2].capitalize(), r["on"], at)
            self.assertLessEqual(r["wide"], 0, "nothing is wider than the page: %s" % (at,))

    def test_a_heading_stands_with_its_buttons_in_one_band_on_every_page(self):
        looks = {(r["rest"]["back"], r["rest"]["size"], r["rest"]["weight"], r["rest"]["text"]) for r in self.seen.values() if r["rest"]}
        self.assertEqual([at for at, r in self.seen.items() if not r["rest"]], [])
        self.assertEqual(len(looks), 1, "one colour, one size and one start: %s" % looks)
        self.assertNotIn("rgba(0, 0, 0, 0)", next(iter(looks)))

    def test_what_stands_under_a_band_never_touches_it(self):
        self.assertEqual({at: r["under"] for at, r in self.seen.items() if r["under"] is None or not 4 <= r["under"] <= 28}, {})

    def test_the_names_of_the_columns_stand_on_white_under_a_band_also_while_it_follows(self):
        look, some = WHITE + " | rgb(107, 102, 97) | 1px | rgb(140, 134, 125)", 0
        for at, r in self.seen.items():
            if at[2] == "table":
                with self.subTest(at):
                    self.assertEqual(r["names"], [look])
                    self.assertLessEqual(set(r["follows"]), {look})
                some += bool(r["follows"])
        self.assertGreater(some, 10)

    def test_chart_and_table_never_move_between_the_views(self):
        for w in WIDTHS:
            for name in self.pages:
                self.assertTrue(self.seen[w, name, "chart"]["rest"] and self.seen[w, name, "table"]["rest"], (w, name, "no heading beside Chart and Table"))
                a, b = ({k: at for k, *at in self.seen[w, name, v]["rest"]["buttons"]} for v in ("chart", "table"))
                with self.subTest(name, width=w):
                    self.assertEqual({k: a.get(k) for k in ("Chart", "Table")}, {k: b.get(k) for k in ("Chart", "Table")})
                    self.assertEqual(self.seen[w, name, "chart"]["rest"]["title"], self.seen[w, name, "table"]["rest"]["title"])
                    self.assertLessEqual(a["Table"][0], 12, "at the right end of the band")

    def test_chart_and_table_stand_in_one_place_on_every_page(self):
        for w in WIDTHS:
            self.assertEqual([k for k, r in self.seen.items() if not r["rest"]], [], "Chart and Table without a heading beside them")
            self.assertEqual(len({next(x[1] for x in self.seen[w, name, v]["rest"]["buttons"] if x[0] == "Table") for name in self.pages for v in ("chart", "table")}), 1, w)

    def test_the_heading_that_follows_the_scroll_is_the_same_one(self):
        for (w, name, view), r in self.seen.items():
            with self.subTest(name, width=w, view=view):
                self.assertEqual((r["rest"] is not None, r.get("heads")), (True, 1))
                self.assertAlmostEqual(r["gap"], 0, delta=1)
                for k in ("left", "right", "back", "size", "weight", "title", "text", "buttons"):
                    self.assertEqual(r["follow"][k], r["rest"][k], k)
                self.assertAlmostEqual(r["follow"]["high"], r["rest"]["high"], delta=2)

    def test_on_a_phone_a_heading_over_its_table_keeps_its_band_when_it_follows(self):
        self.assertIn("By year", self.plain["Before August 2026"])
        for name, heads in self.plain.items():
            for title, (rest, follow) in heads.items():
                with self.subTest(name, heading=title):
                    self.assertIsNotNone(rest)
                    self.assertEqual(follow, [[title, rest]])

    def test_the_heading_of_homes_channels_keeps_its_band_and_stands_once_while_the_table_scrolls(self):
        for w, r in self.home.items():
            with self.subTest(width=w):
                self.assertGreater(r["names"], 3)
                self.assertNotEqual(r["band"], "rgba(0, 0, 0, 0)")
                self.assertLessEqual(set(r["seen"]), {"", r["band"]}, "in its band and not twice: %s" % r["seen"])
                self.assertGreaterEqual(len(r["seen"][r["band"]]), 5)
                self.assertEqual(r["after"], 0, "it stays as long as the table does")

    def test_a_heading_over_a_chart_has_the_band_also_without_buttons(self):
        some = {title for heads in self.over.values() for title, _ in heads}
        self.assertLessEqual({"Sales and margin by brand, Shopee", "Sales and margin by brand, Lazada"}, some)
        self.assertEqual({(at, title) for at, heads in self.over.items() for title, back in heads if back == "rgba(0, 0, 0, 0)"}, set())

    def test_figures_end_at_the_right_edge_and_each_name_ends_over_its_figures(self):
        self.assertGreater(sum(even_ends(self, at, t) for at, tables in self.ends.items() for t in tables), 5, "tables of three columns")

    def test_a_table_and_a_chart_are_as_wide_as_their_card(self):
        some = 0
        for at, all_ in self.wide.items():
            self.assertTrue(all_ or "chart" in at[2], at)
            for e in all_:
                some += 1
                self.assertLessEqual(abs(e["left"]), 1, (at, e))
                self.assertLessEqual(e["right"], 1, (at, e))
        self.assertGreater(some, 100)

    def test_what_opens_under_a_picked_line_is_as_wide_as_its_part(self):
        self.assertEqual(len(self.opened), 3 * 7)
        self.assertIn("Every figure, by size and colour", self.opened[1280, "Items and brands, products"]["folds"][0])
        for at, r in self.opened.items():
            self.assertTrue(r["tables"], at)
            steps = [c for c in r["charts"] if c["of"].endswith("Each step from price to margin")]
            self.assertEqual(len(steps), sum("Each step" in f for f in r["folds"]), at)
            self.assertTrue(at[1] == "Top sellers by category" or at[1] == "Top sellers by brand" or steps, at)
            for c in r["charts"]:
                self.assertTrue(c["short"] and max(map(abs, c["short"])) <= 1, ("a chart in it is as wide as the fold", at, c))
            self.assertTrue(all(0 <= n <= 30 for n in r["room"]), (at, "only the part's own edge beside it", r["room"]))
            for t in r["tables"]:
                self.assertLessEqual(t["short"], 1, (at, t))
                self.assertEqual(len(t["bands"]), 1, ("the first heading cell has the band too", at, t))
                self.assertNotIn("rgba(0, 0, 0, 0)", t["bands"], (at, t))

    def test_no_two_tables_stand_side_by_side(self):
        for at, all_ in self.wide.items():
            tables = [e for e in all_ if e["table"]]
            for i, a in enumerate(tables):
                for b in tables[i + 1:]:
                    self.assertFalse(a["top"] < b["bottom"] - 1 and b["top"] < a["bottom"] - 1 and (a["to"] <= b["from"] + 1 or b["to"] <= a["from"] + 1), (at, a, b))


def even_ends(test, at, t):
    """1 for a table of three columns with two of figures, which stand at even places on a computer."""
    figures = [c for c in t["cols"] if c["n"] and c["figure"] > 0 and c["name"] > 0]
    for c in figures:
        test.assertAlmostEqual(c["name"], c["figure"], delta=1.5, msg=(at, t))
    if figures and t["cols"][-1]["n"]:
        test.assertLessEqual(t["wide"] - figures[-1]["figure"], 11, ("the last figures at the right end", at, t))
    if at[0] < 641 or t["heads"] > 1 or len(t["cols"]) != 3 or len(figures) != 2:
        return 0
    test.assertAlmostEqual((figures[0]["figure"] + 10) / t["wide"], 2 / 3, delta=.02, msg=("at even places", at, t))
    return 1


TABLES = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>:root { --bg: #f6f4ee; --surface: #fff; --sunk: #f1eee4; --ink: #1c1d1d; --muted: #6b6661; --line: #e3dfd2; --line-strong: #8c867d; --accent: #0f1e3d; --accent-soft: #edf1f9; --warn: #8a5300; --font-body: Arial, sans-serif; } h1, h2, h3, h4, p { margin: 0; }
__CSS__ * { box-sizing: border-box; } body { margin: 0; padding: 0 16px; font: 15px/1.5 Arial, sans-serif; } section.card { padding: 16px; background: var(--surface); } .scroll { overflow-x: auto; } table { border-collapse: collapse; width: 100%; }</style><main id="view">__VIEWS__</main><script>__JS__</script><script>
(async () => { while (innerWidth + "px" !== frameElement.style.width) await new Promise((r) => setTimeout(r, 20));
  const out = window.__xbt_result = { wide: document.documentElement.scrollWidth - innerWidth, views: {} };
  XBColumns.make({ common: {}, tables: {}, other: () => "", GUIDES: {} }).dress(document.getElementById("view"));
  for (const v of document.querySelectorAll("section.card")) { v.querySelectorAll("details").forEach((d) => { d.open = true; }); const c = v.getBoundingClientRect();
    out.views[v.dataset.name] = [...v.querySelectorAll(".scroll")].filter((e) => e.getClientRects().length && !e.closest("td, .how-t")).map((e) => { const a = e.getBoundingClientRect(), t = e.querySelector("table").getBoundingClientRect(); return { of: e.querySelector("table").className + " " + (e.querySelector("table").dataset.tkey || ""), left: Math.round(a.left - c.left - 16), right: Math.round(c.right - 16 - a.right), short: Math.round(a.width - t.width), top: a.top, bottom: a.bottom }; }); }
  __ENDS__
  out.ends = [...document.querySelectorAll("section.card .scroll > table")].filter((t) => t.getClientRects().length && !t.closest("td, .how-t") && t.tHead.getBoundingClientRect().height > 2).map(ends);
  // A plain heading over its table: its band, and what the names under it stand on.
  out.joined = [...document.querySelectorAll("section.card h3")].filter((h) => h.getClientRects().length && h.nextElementSibling && h.nextElementSibling.matches(".scroll")).map((h) => { const b = getComputedStyle(h, "::before"), own = h.getBoundingClientRect(), t = h.nextElementSibling.getBoundingClientRect(), names = h.nextElementSibling.querySelector("thead").getBoundingClientRect().height > 2;
    return { of: h.innerText, names, band: [getComputedStyle(h).backgroundColor, b.content], under: [...h.nextElementSibling.querySelectorAll("thead > tr > *")].map((e) => getComputedStyle(e).backgroundColor), over: Math.round(own.bottom - t.top) }; });
  window.__xbt_done = true; })();
</script>"""


class PagesOfTables(unittest.TestCase):
    """The pages without a chart: payout to margin, the steps of the platforms' own exports, sizes and colours, and the lines of the report."""
    VIEWS = ("payments, margin off", "payments, SiteGiant's columns", "steps, a month missing", "Buying, sizes", "Buying", "report")

    PLAIN = '<section class="card" data-name="plain" style="display: grid; gap: 14px"><h3>By year</h3><div class="scroll"><table class="t" data-tkey="years"><thead><tr><th>Year</th><th class="n">Sales</th></tr></thead><tbody><tr><td>2025</td><td class="n">1.00</td></tr></tbody></table></div></section>'

    @classmethod
    def setUpClass(cls):
        views = drawn()
        css = "".join((DASH / n).read_text(encoding="utf-8") for n in ("shared/xb_look.css", "shared/xb_headings.css", "shared/xb_charts.css", "hub/hub_report.css", "hub/hub_look.css"))
        html = TABLES.replace("__ENDS__", ENDS).replace("__CSS__", css).replace("__JS__", (DASH / "shared/xb_columns.js").read_text(encoding="utf-8")).replace("__VIEWS__", "".join('<section class="card" data-name="%s">%s</section>' % (n, views[n]) for n in cls.VIEWS) + cls.PLAIN)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cls.r = {r["scenario"]: r["result"] for r in run_chrome(html, tmp, [(str(w), w, h) for w, h in WIDTHS.items()], "tables")}

    def test_each_table_is_as_wide_as_its_card_and_under_the_one_before(self):
        for w, r in self.r.items():
            self.assertLessEqual(r["wide"], 0, w)
            for name in self.VIEWS:
                tables = r["views"][name]
                self.assertTrue(tables, (w, name))
                for a, b in zip(tables, tables[1:]):
                    self.assertGreaterEqual(b["top"], a["bottom"], (w, name, a["of"], b["of"]))
                for t in tables:
                    self.assertLessEqual(max(abs(t["left"]), t["right"], t["short"]), 1, (w, name, t))

    def test_the_tables_of_shopee_and_lazada_stand_under_each_other(self):
        for w, r in self.r.items():
            self.assertGreaterEqual(sum("payColumns" in t["of"] for t in r["views"]["payments, SiteGiant's columns"]), 2, w)

    def test_figures_end_at_the_right_edge_and_each_name_ends_over_its_figures(self):
        for w in (1280, 1536):
            self.assertGreaterEqual(sum(even_ends(self, (w,), t) for t in self.r[str(w)]["ends"]), 4, "tables of three columns")

    def test_on_a_phone_the_band_ends_with_the_heading_and_the_names_stand_on_white(self):
        rows = {r["of"]: r for r in self.r["375"]["joined"]}
        self.assertIn("By year", rows)
        for name, r in rows.items():
            if r["names"]:
                self.assertNotEqual(r["band"][0], "rgba(0, 0, 0, 0)", name)
                self.assertEqual(r["band"][1], "none", "nothing blue runs on under it: %s" % name)
                self.assertEqual(set(r["under"]), {WHITE}, name)
                self.assertLessEqual(r["over"], 0, "the heading never covers the names: %s" % name)


LONG = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>:root { --bg: #f6f4ee; --surface: #fff; --sunk: #f1eee4; --ink: #1c1d1d; --muted: #6b6661; --line: #e3dfd2; --line-strong: #8c867d; --accent: #0f1e3d; --accent-soft: #edf1f9; --warn: #8a5300; --font-body: Arial, sans-serif; }
__CSS__</style><main id="view"><section class="panel"><div class="tbar"><h3>Items</h3><div class="tbar-r"><button>Table</button></div></div><div class="scroll cx"><table class="pin1 full"></table></div></section></main><script>__JS__</script><script>
const t = document.querySelector("table"), n = 1000, cols = 9;
t.innerHTML = "<thead><tr><th>Item</th>" + '<th class="n">Figure</th>'.repeat(cols - 1) + "</tr></thead><tbody>" + ('<tr class="item"><td>Made-up item</td>' + '<td class="n">1.00</td>'.repeat(cols - 1) + "</tr>").repeat(n) + "</tbody>";
XBColumns.make({ common: {}, tables: {}, other: () => "", GUIDES: {} }).dress(document.getElementById("view"));
window.change = () => { const took = []; for (let i = 0; i < 5; i++) { const at = performance.now(); t.rows[i + 1].cells[0].appendChild(document.createElement("i")); t.getBoundingClientRect(); took.push(performance.now() - at); } return { rows: t.rows.length, ms: took.sort((a, b) => a - b)[2] }; };
t.getBoundingClientRect(); window.READY = true;
</script>"""


class ALongTable(unittest.TestCase):
    """Items and brands lists more than a thousand items. A rule that makes the browser look through the whole table for each cell takes
    1.5 seconds after every press there, and 2 ms without it (#292 row 300)."""

    def test_one_small_change_in_a_long_table_is_drawn_at_once(self):
        css = "".join(p.read_text(encoding="utf-8") for p in [*sorted((DASH / "shared").glob("*.css")), *sorted((DASH / "hub").glob("*.css"))])
        html = LONG.replace("__CSS__", css).replace("__JS__", (DASH / "shared/xb_columns.js").read_text(encoding="utf-8"))
        for w, h in WIDTHS.items():
            with self.subTest(width=w), Hand(html, w, h) as hand:
                r = hand.js("change()")
                self.assertEqual(r["rows"], 1001)
                self.assertLess(r["ms"], 200)


if __name__ == "__main__":
    unittest.main()
