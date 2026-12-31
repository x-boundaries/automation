"""Headings that stand out (dashboards/shared/xb_headings.css, #292 row 263): the one place of the rule, the pages that carry it, and how it
looks in headless Chrome at a computer's and a phone's size, light and dark. Made-up words only; no network. A missing Chrome fails the tests."""

import re
import tempfile
import unittest
from pathlib import Path

from tests.test_xb_dash_top import run_chrome

DASH = Path(__file__).resolve().parents[1] / "dashboards"
HEADINGS = DASH / "shared" / "xb_headings.css"
PAGES = ["arap_tracker/arap_tracker.html", "ap_approvals/approval_page.html", "delivery_tracker/delivery_tracker.html"]

PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>
* { box-sizing: border-box; } :root { --bg: #f6f4ee; --surface: #ffffff; --sunk: #f1eee4; --ink: #1c1d1d; --muted: #6b6661; --line: #e3dfd2; --line-strong: #8c867d; --accent: #0f1e3d; --accent-soft: #edf1f9; --navy: #0f1e3d; --on-navy: #ffffff; --on-navy-muted: #c3d8f6; --crit: #b3261e; --font-body: sans-serif; --font-display: serif; }
:root[data-theme="dark"] { --bg: #141312; --surface: #1e1c1b; --sunk: #262422; --ink: #e8e8e1; --muted: #a8a29a; --line: #34312e; --line-strong: #6e6862; --accent: #c3d8f6; --accent-soft: #2a2f3a; }
body { margin: 0; padding: 0 16px; font: 16px/1.5 var(--font-body); background: var(--surface); color: var(--ink); } h2, h3 { font: 400 1rem var(--font-display); } table { border-collapse: collapse; } .xbc-away { display: none; }
__CSS__</style><script>if (window.name.includes("dark")) document.documentElement.dataset.theme = "dark";</script><div id="view">
<h1 id="title">Made-up page</h1><p id="text">Words</p><h2 id="part">Section</h2>
<h3 id="over">Over a table</h3><div class="scroll"><table class="pin1" id="t"><thead><tr><th id="first">Item</th><th data-mean="words" tabindex="0" id="col">Units</th></tr></thead><tbody><tr><td id="cell">Cup</td><td>1</td></tr><tr class="total"><td id="total">Total</td><td>1</td></tr></tbody></table></div>
<div class="tbar" id="bar"><h3 id="inbar">With a button</h3><button>Export</button></div><div class="scroll"><table><thead><tr><th id="under">Item</th></tr></thead><tbody><tr><td>Cup</td></tr></tbody></table></div>
<h3 id="line">With a line of text</h3><p>What it says</p><div class="scroll"><table><thead><tr><th>Item</th></tr></thead></table></div>
<h3 id="list">Over a list</h3><ul><li>One</li></ul><div class="scroll"><table><thead><tr><th>Item</th></tr></thead></table></div>
<table><caption id="own">In its table</caption><thead><tr><th id="named">Item</th></tr></thead></table>
<h3 class="xb-told">Joined</h3><div class="scroll"><table><thead><tr><th id="joined"><span class="xb-band" aria-hidden="true">Joined</span><span class="xb-own">Item</span></th><th id="beside">Units</th></tr></thead><tbody><tr class="now"><td id="now">December</td><td id="figure">1</td></tr></tbody></table></div><table class="from"><thead><tr><th><h2 class="xb-head" id="home">Where sales came from</h2></th><th>Net sales</th></tr></thead><tbody><tr><th scope="row">Shop</th><td>1</td></tr><tr class="total"><th scope="row" id="allname">All</th><td id="allsum">1</td></tr></tbody></table>
<div class="tbar" id="chart"><h3>Over a chart</h3></div><div class="scroll xbc-away"><table><thead><tr><th>Item</th></tr></thead></table></div></div>
<script>(async () => {
  while (innerWidth + "px" !== frameElement.style.width) await new Promise((r) => setTimeout(r, 20));
  const out = window.__xbt_result = {}, e = (id) => document.getElementById(id), s = (id, p) => { const c = getComputedStyle(e(id), p); return { top: c.borderTopWidth + " " + c.borderTopColor, line: c.borderBottomWidth + " " + c.borderBottomColor, before: getComputedStyle(e(id), "::before").content, font: c.fontFamily, weight: +c.fontWeight, size: parseFloat(c.fontSize), color: c.color, back: c.backgroundColor, shadow: c.boxShadow, left: c.borderLeftWidth + " " + c.borderLeftColor }; };
  for (const id of ["title", "text", "part", "over", "first", "col", "cell", "total", "inbar", "line", "list", "chart", "own", "home", "bar", "under", "named", "joined", "beside", "now", "figure", "allname", "allsum"]) out[id] = s(id);
  const token = (n) => { const d = document.createElement("i"); d.style.color = "var(" + n + ")"; document.body.append(d); return getComputedStyle(d).color; }; for (const n of ["--accent", "--accent-soft", "--ink", "--cream", "--muted", "--surface", "--line-strong"]) out[n] = token(n);
  out.wide = document.documentElement.scrollWidth - innerWidth; window.__xbt_done = true;
})();</script>"""


def contrast(a, b):
    def light(c):
        v = [int(x) / 255 for x in re.findall(r"\d+", c)[:3]]
        v = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in v]
        return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]
    a, b = sorted((light(a), light(b)))
    return (b + .05) / (a + .05)


class OnAPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The Hub's own styles come after the shared ones, and leave the headings as they are.
        shared = ["shared/xb_look.css", "shared/xb_headings.css"]
        css = {"": shared, "hub ": shared + ["hub/hub_look.css", "hub/hub_place.css", "shared/xb_charts.css"]}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cls.r = {k + n: run_chrome(PAGE.replace("__CSS__", "\n".join((DASH / f).read_text(encoding="utf-8") for f in files)), tmp, [(n, w, 900)], (k + n).replace(" ", "-"))[0]["result"]
                     for k, files in css.items() for n, w in (("computer", 1280), ("computer-dark", 1280), ("phone", 375), ("phone-dark", 375))}

    def test_titles_and_headings_are_bold_larger_than_the_text_and_in_the_accent_colour(self):
        for where, r in self.r.items():
            for id_ in ("title", "part", "over", "inbar", "line", "list", "own", "home"):
                with self.subTest(where, id=id_):
                    self.assertEqual((r[id_]["weight"], r[id_]["color"], r[id_]["font"]), (700, r["--accent"], "sans-serif"))
                    self.assertGreater(r[id_]["size"], r["text"]["size"])
            self.assertTrue(r["title"]["size"] > r["part"]["size"] or "phone" in where, where)
            self.assertGreater(r["part"]["size"], r["over"]["size"])

    def test_the_light_band_is_behind_the_heading_only(self):
        for where, r in self.r.items():
            with self.subTest(where):
                for id_ in ("over", "line", "own", "bar"):       # own: the table's own caption; bar: a heading with a button
                    self.assertEqual((r[id_]["back"], r[id_]["left"]), (r["--accent-soft"], "4px " + r["--accent"]), id_)
                    self.assertIn(r["--accent"] + " 0px -2px 0px 0px inset", r[id_]["shadow"], "a dark line under it: " + id_)
                    self.assertEqual(r[id_]["before"], "none", "nothing blue runs on below it: " + id_)

    def test_column_names_under_a_heading_stand_on_white_with_a_thin_line(self):
        for where, r in self.r.items():
            for id_ in ("first", "col", "under", "named") + (("joined", "beside") if "phone" in where else ()):
                with self.subTest(where, id=id_):
                    self.assertEqual((r[id_]["back"], r[id_]["color"], r[id_]["line"]), (r["--surface"], r["--muted"], "1px " + r["--line-strong"]))
                    self.assertNotIn(r["--accent"], r[id_]["shadow"])
                    self.assertGreaterEqual(r[id_]["weight"], 600)
            self.assertEqual(r["total"]["back"], r["--cream"])
            self.assertGreater(r["total"]["weight"], r["cell"]["weight"])

    def test_a_heading_in_one_line_with_its_column_names_has_the_band_behind_both(self):
        for where, r in self.r.items():
            if "computer" in where:
                for id_ in ("joined", "beside"):
                    self.assertEqual((r[id_]["back"], r[id_]["color"]), (r["--accent-soft"], r["--ink"]), (where, id_))
                    self.assertIn(r["--accent"] + " 0px -2px 0px 0px inset", r[id_]["shadow"])
                self.assertIn(r["--accent"] + " 4px 0px 0px 0px inset", r["joined"]["shadow"])

    def test_the_line_over_a_total_is_one_line_under_names_and_figures(self):
        for where, r in self.r.items():
            for id_ in ("total", "allname", "allsum"):          # a name can be a cell or a heading of its row
                self.assertEqual(r[id_]["top"], "2px " + r["--line-strong"], (where, id_))

    def test_the_row_of_the_months_page_has_a_bold_name_and_no_colour(self):
        for where, r in self.r.items():
            self.assertEqual((r["now"]["weight"], r["now"]["back"], r["now"]["shadow"]), (700, "rgba(0, 0, 0, 0)", "none"), where)
            self.assertEqual((r["figure"]["weight"], r["figure"]["back"]), (400, "rgba(0, 0, 0, 0)"), where)

    def test_a_heading_over_a_list_or_a_chart_has_no_band(self):
        for where, r in self.r.items():
            for id_ in ("list", "chart", "part"):
                self.assertEqual(r[id_]["back"], "rgba(0, 0, 0, 0)", (where, id_))

    def test_every_heading_can_be_read_on_its_band(self):
        for where, r in self.r.items():
            for a, b in ((r["over"]["color"], r["over"]["back"]), (r["col"]["color"], r["col"]["back"]), (r["total"]["color"], r["total"]["back"])):
                self.assertGreaterEqual(contrast(a, b), 4.5, where)
            self.assertLessEqual(r["wide"], 0)

    def test_dark_has_colours_of_its_own(self):
        self.assertNotEqual(self.r["computer"]["over"]["back"], self.r["computer-dark"]["over"]["back"])


class Files(unittest.TestCase):
    def test_the_rule_has_no_colour_and_no_font_of_its_own(self):
        text = re.sub(r"/\*.*?\*/", "", HEADINGS.read_text(encoding="utf-8"), flags=re.S)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|oklch)\(|url\(|@import", text), [])
        self.assertEqual({f.strip() for f in re.findall(r"font-family:([^;}]*)", text)}, {"var(--font-body)"})

    def test_every_page_has_a_value_for_every_name_the_rule_uses(self):
        names = lambda text: set(re.findall(r"(--[a-z][a-z-]*):", re.sub(r"/\*.*?\*/", "", text, flags=re.S)))  # noqa: E731
        rule = re.sub(r"/\*.*?\*/", "", HEADINGS.read_text(encoding="utf-8"), flags=re.S)
        used = set(re.findall(r"var\((--[a-z-]+)", rule)) - names(rule)
        for page in PAGES:
            with self.subTest(page):
                text = (DASH / page).read_text(encoding="utf-8")
                parts = [(DASH.parent / p).read_text(encoding="utf-8") for p in re.findall(r"<!-- EMBED (dashboards/\S+\.css) -->", text)]
                self.assertEqual(used - names("\n".join([text] + parts)), set())

    def test_every_page_carries_the_rule_after_its_own_styles_and_loads_the_bold_font(self):
        for page in PAGES:
            with self.subTest(page):
                text = (DASH / page).read_text(encoding="utf-8")
                line = "<!-- EMBED dashboards/shared/xb_headings.css -->"
                self.assertEqual(text.count(line), 1)
                look = text.find("<!-- EMBED dashboards/shared/xb_look.css -->")
                self.assertGreater(text.index(line), max(look, text.rindex("</style>")))
                self.assertRegex(text, r"family=Open\+Sans:wght@[\d;]*700")


if __name__ == "__main__":
    unittest.main()
