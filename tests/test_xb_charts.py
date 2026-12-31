"""Offline tests for the shared chart part (dashboards/shared/xb_charts.js and .css, #292 row 214): what it draws with Node,
and the tip, the keyboard and the layout with headless Chrome at a computer's and a phone's size, light and dark. Made-up
figures only; no network. A missing Node or Chrome fails the tests."""

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_xb_dash_top import run_chrome

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "dashboards" / "shared"
JS, CSS = SHARED / "xb_charts.js", SHARED / "xb_charts.css"

DRIVER = "const C = require(process.argv[1]); const f = new Function('C', 'x', JSON.parse(require('fs').readFileSync(0, 'utf8')).code); process.stdout.write(JSON.stringify(f(C, null)));"

# Lying bars: over the target, a stack of two, a loss, a part of 1%, a zero, no figure, and the total.
ROWS = """{ id: "t", label: "Sales against target", max: 1.2, axis: [{ at: 1, text: "Target" }, { at: 0, text: "0%" }, { at: .5, text: "50%" }], items: [
  { key: "a", name: "First shop", state: { level: "ok", text: "Target met" }, segs: [{ v: 1.08, c: "mg" }], marks: [{ at: 1 }], value: "108.0%", sub: "S$1,080 of S$1,000", tip: ["S$1,080", "First shop, Feb 2027"], open: false },
  { key: "b", name: "Two together", segs: [{ v: .5, c: "shopee" }, { v: .01, c: "lazada" }], part: true, marks: [{ at: 1 }, { at: .4, look: "pace" }], value: "51.0%", tip: ["S$510", "Two together, 1 to 10 Mar 2027, still running"], open: true },
  { key: "c", name: "More back than sold", segs: [{ v: -.2, c: "other" }], value: "-20.0%", tip: ["-S$200"], open: false },
  { key: "d", name: "Nothing sold", segs: [{ v: 0, c: "jbm" }], value: "0.0%", tip: ["S$0"], open: false },
  { key: "e", name: "Not known", none: "No figure", value: "-", tip: ["No figure"], open: false },
  { key: "all", name: "All", segs: [{ v: .6, c: "rest" }], value: "60.0%", tip: ["S$2,000"], total: true }] }"""
# Standing bars: twelve months, one missing, one with more given back than sold, the last still running.
COLS = """{ id: "m", label: "Sales by month", axis: C.money, items: "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ").map((n, i) => ({ key: n, name: n, tip: [i === 3 ? "No figure" : "S$" + i, n + " 2027"], figure: "S$" + (100 + i) + "k",
  none: i === 3 ? "No figure" : "", part: i === 11, segs: [{ v: (i === 6 ? -20 : 100 + i) * 100000, c: "shopee" }, { v: i === 6 ? 0 : 1000000, c: "lazada" }] })) }"""

# Forty-seven months over two books: the names must not touch, the first year has no room for its name, one line stands between the books.
LONG = """{ id: "l", label: "Every month", axis: C.money, items: Array.from({ length: 47 }, (_, i) => { const m = (i + 1) % 12; return { key: "k" + i, name: "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ")[m], under: String(2023 + Math.floor((i + 1) / 12)), tip: ["S$1"], figure: "S$1", segs: [{ v: i === 41 ? 200 : 100 + i, c: i < 42 ? "old" : "mg" }] }; }) }"""


def js(code):
    p = subprocess.run(["node", "-e", DRIVER, str(JS)], input=json.dumps({"code": code}), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class WhatIsDrawn(unittest.TestCase):
    def test_a_name_with_markup_is_text_everywhere(self):
        bad = '<img src=x onerror=1>"&'
        html = js("const b = %s; return C.rows({ id: b, label: b, axis: [{ at: 0, text: b }], items: [{ key: b, name: b, state: { level: 'ok', text: b }, segs: [{ v: 1, c: 'mg' }], value: b, sub: b, tip: [b, b] }, { key: 'n', name: b, none: b, tip: [b] }] })"
                  " + C.columns({ id: b, label: b, axis: () => b, items: [{ key: b, name: b, segs: [{ v: 1, c: 'mg' }], figure: b, tip: [b] }, { key: 'n', name: b, none: b, tip: [b] }] }) + C.legend([{ c: 'mg', text: b }]);" % json.dumps(bad))
        self.assertNotIn("<img", html)
        self.assertGreaterEqual(html.count("&lt;img src=x onerror=1&gt;&quot;&amp;"), 20)

    def test_the_name_for_a_screen_reader_has_the_state_and_the_words_of_a_dashed_box(self):
        names = js("return C.rows({ id: 'x', label: 'x', items: [{ key: 'a', name: 'A', state: { level: 'warn', text: 'Behind pace' }, segs: [{ v: 1, c: 'mg' }], tip: ['S$1', 'Mar'] }, { key: 'b', name: 'B', none: 'Target is 0', tip: ['S$2', 'Mar'] }, { key: 'c', name: 'C', none: 'No figure', tip: ['No figure', 'Mar'] }] })"
                   " + C.columns({ id: 'y', label: 'y', axis: String, items: [{ key: 'd', name: 'D', none: 'Not started', tip: ['S$0'] }] });")
        self.assertEqual(re.findall(r'data-xbc-key="[^"]*" tabindex="-?\d" aria-label="([^"]*)"', names), ["A. Behind pace. S$1. Mar", "B. Target is 0. S$2. Mar", "C. No figure. Mar", "D. Not started. S$0"])

    def test_a_colour_is_a_name_from_the_list_and_nothing_else(self):
        self.assertEqual(js("return ['red;}', '#fff', 'url(x)', '', undefined].map((c) => { try { C.rows({ id: 'x', label: 'x', items: [{ key: 'a', name: 'a', segs: [{ v: 1, c }], tip: ['1'] }] }); return 'drawn'; } catch (e) { return 'refused'; } });"), ["refused"] * 5)

    def test_a_figure_that_is_no_number_is_refused_and_never_drawn_as_zero(self):
        for v in ("undefined", "null", "NaN", "'12'"):
            for how in ("rows", "columns"):
                self.assertEqual(js("try { C.%s({ id: 'x', label: 'x', axis: %s, items: [{ key: 'a', name: 'a', segs: [{ v: %s, c: 'mg' }], tip: ['1'] }] }); return 'drawn'; } catch (e) { return e.message; }" % (how, "[]" if how == "rows" else "String", v)), "a chart figure is not a number", (how, v))

    def test_the_figures_on_the_axis_are_round_and_hold_every_bar(self):
        self.assertEqual(js("return [C.ticks(0, 230), C.ticks(-20, 90), C.ticks(0, 0), C.ticks(0, 0.3)];"), [[0, 100, 200, 300], [-50, 0, 50, 100], [0], [0, 0.1, 0.2, 0.3]])

    def test_money_is_short_and_rounded_to_the_nearest(self):
        self.assertEqual(js("return [0, 99900, 1234500, 25000000, -1234500, 123456700000].map(C.money);"), ["S$0", "S$999", "S$12.3k", "S$250k", "-S$12.3k", "S$1,234.6m"])
        self.assertEqual(js("return [71360, 71349, -71360, 99960, 40, -40, 50, -50].map(C.money);"), ["S$714", "S$713", "-S$714", "S$1k", "S$0", "S$0", "S$1", "S$0"])

    def test_labels_of_the_axis_that_would_touch_leave_out_the_later_ones(self):
        html = js("return C.rows({ id: 'x', label: 'x', axis: [{ at: 1, text: 'Target' }, { at: 0, text: '0%' }, { at: .5, text: '50%' }], items: [{ key: 'a', name: 'a', segs: [{ v: 5, c: 'mg' }], tip: ['1'] }] });")
        self.assertEqual(re.findall(r">(Target|0%|50%)<", html), ["Target", "0%"])

    def test_the_name_of_the_year_is_drawn_where_asked(self):
        html = js("return C.columns({ id: 'x', label: 'x', axis: String, items: [{ key: 'a', name: 'Dec', segs: [{ v: 1, c: 'old' }], figure: '1', tip: ['1'] }, { key: 'b', name: 'Jan', under: '<2027>', segs: [{ v: 1, c: 'mg' }], figure: '1', tip: ['1'] }] });")
        a, b = html.split('data-xbc-key="x|b"')
        self.assertEqual((a.count("&lt;2027&gt;"), b.count("&lt;2027&gt;")), (0, 1))

    def test_without_a_place_to_keep_it_the_chart_shows_first(self):
        self.assertEqual(js("return [C.view('x'), C.away('x')];"), ["chart", " xbc-away"])


# Both charts on a page, drawn again on every press, as the Hub does.
PAGE = """<!doctype html><meta name="viewport" content="width=device-width"><style>:root { --surface: #fff; --sunk: #eee; --ink: #111; --muted: #555; --line: #ddd; --line-strong: #888; --accent: #00f; --accent-soft: #eef; --navy: #003; --on-navy: #fff; --on-navy-muted: #ccd;
  --action: #333; --on-action: #fff; --ok: #060; --ok-soft: #dfd; --warn: #850; --warn-soft: #fec; --crit: #b00; --crit-soft: #fdd; --font-body: Arial, sans-serif; --radius: 10px; } * { box-sizing: border-box; } body { margin: 0; padding: 0 16px; font: 15px/1.55 Arial, sans-serif; } button { font: inherit; padding: 6px 12px; }
__CSS__</style><script>if (window.name.includes("dark")) document.documentElement.dataset.theme = "dark";</script><div style="height: 200px"></div><button id="before">Before</button><div id="view"></div><button id="after">After</button><div style="height: 1500px"></div><script>__JS__</script><script>
(async () => {
  const C = window.XBCharts, out = window.__xbt_result = {}, view = document.getElementById("view"), tick = () => new Promise((r) => setTimeout(r, 20)), errors = [];
  addEventListener("error", (e) => errors.push(e.message));
  while (innerWidth + "px" !== frameElement.style.width) await tick();
  let picks = [], kinds = [];
  const rows = __ROWS__, cols = __COLS__, long = __LONG__;
  const draw = () => { const key = document.activeElement.getAttribute("data-xbc-key"); view.innerHTML = C.viewSwitch("t") + '<div class="scroll' + C.away("t") + '"><table><tr><td>1,000</td></tr></table></div>' + (C.view("t") === "chart" ? C.rows(rows) + C.columns(cols) + C.columns(long) + C.legend([{ c: "mg", text: "One" }, { look: "line", text: "Target" }, { look: "part", c: "rest", text: "Still running" }, { look: "none", text: "No figure" }]) : "");
    const again = key && [...view.querySelectorAll("[data-xbc-key]")].find((e) => e.getAttribute("data-xbc-key") === key); if (again) again.focus({ preventScroll: true }); };
  draw(); C.listen(view, "t", { pick: (k) => { picks.push(k); rows.items.forEach((i) => { if (i.open !== undefined) i.open = i.key === k && !i.open; }); draw(); }, view: (v) => { kinds.push(v); draw(); } });
  const $ = (q) => { const e = document.querySelector(q); if (!e) throw new Error("not there: " + q); return e; }, mark = (k) => [...view.querySelectorAll("[data-xbc-key]")].find((e) => e.getAttribute("data-xbc-key") === k), box = (e) => { const r = e.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height }; };
  const tip = () => { const t = $(".xbc-tip"); return t.hidden ? null : t.innerText.split("\\n").filter(Boolean); }, key = (k, more) => document.activeElement.dispatchEvent(new KeyboardEvent("keydown", Object.assign({ key: k, bubbles: true, cancelable: true }, more)));
  const at = () => document.activeElement.getAttribute("data-xbc-key"), stops = (id) => [...view.querySelectorAll('[data-xbc="' + id + '"] [data-xbc-key]')].filter((e) => e.tabIndex === 0).map((e) => e.getAttribute("data-xbc-key"));
  const point = (e, type, kind, more) => { const r = e.getBoundingClientRect(); e.dispatchEvent(new PointerEvent(type, Object.assign({ pointerType: kind, bubbles: true, cancelable: true, clientX: r.left + 30, clientY: r.top + 10 }, more))); };
  try {
    const bars = (k) => [...mark(k).querySelectorAll(".xbc-bar")].map(box), track = box(mark("t|a").querySelector(".xbc-track")), zero = box(mark("t|a").querySelector(".xbc-zero")).left;
    out.rows = { track, zero, a: bars("t|a"), b: bars("t|b"), c: bars("t|c"), d: bars("t|d").length, e: bars("t|e").length, marks: [...mark("t|b").querySelectorAll(".xbc-mark")].map((m) => box(m).left), target: box(mark("t|a").querySelector(".xbc-mark")).left,
      none: getComputedStyle(mark("t|e").querySelector(".xbc-none")).borderTopStyle, noneText: mark("t|e").querySelector(".xbc-none").textContent, striped: ["a", "b"].map((k) => getComputedStyle(mark("t|" + k).querySelector(".xbc-bar")).backgroundImage.includes("repeating")), colours: ["a", "b"].map((k) => getComputedStyle(mark("t|" + k).querySelector(".xbc-bar")).backgroundColor),
      high: Math.min(...[...view.querySelectorAll("button.xbc-row, .seg button")].map((e) => e.getBoundingClientRect().height)) };
    const colBars = (k) => [...mark("m|" + k).querySelectorAll(".xbc-bar")].map(box), base = colBars("Jan")[0].bottom;
    out.cols = { base, plot: box(mark("m|Jul").querySelector(".xbc-plot")), jan: colBars("Jan"), dec: colBars("Dec"), jul: colBars("Jul"), apr: { bars: colBars("Apr").length, none: getComputedStyle(mark("m|Apr").querySelector(".xbc-none")).borderTopStyle, high: box(mark("m|Apr").querySelector(".xbc-none")).height }, striped: getComputedStyle(mark("m|Dec").querySelector(".xbc-bar")).backgroundImage.includes("repeating"),
      names: [...view.querySelectorAll('[data-xbc="m"] .xbc-short')].filter((e) => getComputedStyle(e).visibility === "visible").map((e) => { const r = document.createRange(); r.selectNodeContents(e); return box(r); }), caps: [...view.querySelectorAll('[data-xbc="m"] .xbc-cap')].filter((e) => e.getClientRects().length).map((e) => [e.textContent, box(e)]) };
    const named = (q) => [...view.querySelectorAll('[data-xbc="l"] ' + q)].filter((e) => e.textContent && getComputedStyle(e).visibility === "visible").map((e) => { const r = document.createRange(); r.selectNodeContents(e); return Object.assign({ text: e.textContent }, box(r)); });
    out.long = { names: named(".xbc-short"), years: named(".xbc-under"), caps: named(".xbc-cap").filter((e) => e.width), shades: ["k41", "k42"].map((k) => getComputedStyle(mark("l|" + k).querySelector(".xbc-bar")).backgroundColor) };
    out.wide = [document.documentElement.scrollWidth - innerWidth, view.scrollWidth - view.clientWidth];
    const away = $(".xbc-away"); out.away = { cell: away.querySelector("td").getClientRects().length, seen: getComputedStyle(away.querySelector("td")).visibility, high: away.getBoundingClientRect().height };
    // Mouse: the tip starts with the figure, stays on the screen, and goes with the pointer.
    point(mark("t|a"), "pointermove", "mouse"); out.mouse = [tip(), box($(".xbc-tip")).left >= 0 && box($(".xbc-tip")).right <= innerWidth];
    point(mark("t|a"), "pointerout", "mouse", { relatedTarget: document.body }); out.gone = tip();
    // Tap: the same tip, and the press; it stays with the mark after the drawing.
    point(mark("t|b"), "pointerdown", "touch"); mark("t|b").click(); out.tap = [tip(), picks.slice()]; point($("#after"), "pointerdown", "touch"); out.tapAway = tip();
    // Keyboard: one stop for a chart, the arrows from mark to mark, Enter opens, the place stays.
    out.stops = [stops("t"), stops("m")]; mark("t|a").focus(); key("ArrowDown"); key("ArrowRight"); out.keys = [at(), stops("t")]; key("End"); out.end = [at(), document.activeElement.tagName]; key("Home"); key("ArrowUp"); out.home = at();
    key("ArrowDown"); out.focusTip = tip(); document.activeElement.click(); out.enter = [at(), picks[picks.length - 1], stops("t"), document.activeElement.getAttribute("aria-expanded")]; key("Escape"); out.escape = tip();
    out.named = mark("t|b").getAttribute("aria-label"); out.img = [mark("m|Apr").getAttribute("role"), mark("m|Apr").getAttribute("aria-label")];
    // A screen that moves under a tip of the keyboard keeps it with its mark.
    mark("t|a").focus(); key("ArrowDown"); const was = box($(".xbc-tip")).top; scrollBy(0, 40); await tick(); await tick(); out.scrolled = tip() && Math.round(was - box($(".xbc-tip")).top);
    // Row 221: the tip of a tap stays whole on the screen and off the Chart and Table buttons: the first bar right under them, a bar half over the
    // top of the screen, and one at its foot.
    out.tips = [];
    for (const [what, k, to] of [["under the buttons", "t|a", 120], ["half above", "t|b", -30], ["at the foot", "t|e", innerHeight - 40], ["a tall column", "m|Jan", 60], ["a column half above", "m|Jan", -120]]) {
      document.activeElement.blur(); scrollBy(0, box(mark(k)).top - to); await tick(); point(mark(k), "pointerdown", "touch"); mark(k).click(); await tick();
      out.tips.push([what, box($(".xbc-tip")), [...view.querySelectorAll(".seg button")].map(box), innerHeight, $(".xbc-tip").hidden]);
    }
    [...view.querySelectorAll(".seg button")][1].click(); out.table = { kinds, view: C.view("t"), charts: view.querySelectorAll("[data-xbc-key]").length, away: view.querySelectorAll(".xbc-away").length, tip: tip(), pressed: [...view.querySelectorAll(".seg button")].map((b) => b.getAttribute("aria-pressed")) };
  } catch (e) { out.error = String(e.stack || e); }
  out.errors = errors; window.__xbt_done = true;
})();
</script>"""


# Every newest month there can be, for periods from a half year to six years: twelve charts of each length, under each other.
SPANS = (6, 12, 24, 47, 72)
ENDS = """<!doctype html><meta name="viewport" content="width=device-width"><style>:root { --surface: #fff; --ink: #111; --muted: #555; --line: #ddd; --line-strong: #888; --accent: #00f; } * { box-sizing: border-box; } body { margin: 0; padding: 0 16px; font: 15px/1.55 Arial, sans-serif; }
__CSS__</style><div id="view"></div><script>__JS__</script><script>
(async () => {
  const C = window.XBCharts, out = window.__xbt_result = { charts: [] }, view = document.getElementById("view"), names = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
  while (innerWidth + "px" !== frameElement.style.width) await new Promise((r) => setTimeout(r, 20));
  const ends = []; for (const long of __SPANS__) for (let e = 0; e < 12; e++) ends.push([long, 2026 * 12 + e]);
  view.innerHTML = ends.map(([long, end]) => C.columns({ id: long + "-" + end, label: "x", axis: C.money, items: Array.from({ length: long }, (_, i) => { const at = end - long + 1 + i; return { key: String(at), name: names[at % 12], under: String(Math.floor(at / 12)), tip: ["S$1"], figure: "S$1", segs: [{ v: 100, c: "mg" }] }; }) })).join("");
  const seen = (box, q) => [...box.querySelectorAll(q)].filter((e) => e.textContent && getComputedStyle(e).visibility === "visible" && e.getClientRects().length).map((e) => { const r = document.createRange(); r.selectNodeContents(e); const b = r.getBoundingClientRect(); return { month: +e.closest("[data-xbc-key]").getAttribute("data-xbc-key").split("|")[1], text: e.textContent, left: b.left, right: b.right }; });
  out.charts = ends.map(([long, end]) => { const box = view.querySelector('[data-xbc="' + long + "-" + end + '"]'); return { long, end, names: seen(box, ".xbc-short"), years: seen(box, ".xbc-under") }; });
  out.wide = document.documentElement.scrollWidth - innerWidth; window.__xbt_done = true;
})();
</script>"""


class NamesAndYears(unittest.TestCase):
    WIDTHS = (375, 768, 1024, 1280)

    @classmethod
    def setUpClass(cls):
        page = ENDS.replace("__CSS__", CSS.read_text(encoding="utf-8")).replace("__JS__", JS.read_text(encoding="utf-8")).replace("__SPANS__", json.dumps(SPANS))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cls.r = {w: run_chrome(page, tmp, [(str(w), w, 700)], str(w))[0]["result"] for w in cls.WIDTHS}

    def charts(self):
        for width, r in self.r.items():
            self.assertEqual(len(r["charts"]), 12 * len(SPANS))
            for c in r["charts"]:
                yield "%d px, %d months to %d-%02d" % (width, c["long"], c["end"] // 12, c["end"] % 12 + 1), c

    def test_a_year_stands_under_a_name_of_that_year_whichever_month_is_the_newest(self):
        for say, c in self.charts():
            shown = {n["month"] for n in c["names"]}
            for y in c["years"]:
                self.assertIn(y["month"], shown, say + ": " + y["text"] + " stands under no name")
                self.assertEqual(y["text"], str(y["month"] // 12), say)

    def test_every_name_can_be_read_with_its_year(self):
        # A reader takes the year under the name, or else the one before it: that is the right one for every name that is shown.
        for say, c in self.charts():
            years = {y["month"]: y["text"] for y in c["years"]}
            self.assertEqual(c["names"][-1]["month"], c["end"], say + ": the newest keeps its name")
            for n in c["names"]:
                before = [m for m in years if m <= n["month"]]
                self.assertTrue(before, say + ": " + n["text"] + " has no year")
                self.assertEqual(years[max(before)], str(n["month"] // 12), say + ": " + n["text"])

    def test_no_name_and_no_year_touches_another(self):
        for say, c in self.charts():
            for what in ("names", "years"):
                for a, b in zip(c[what], c[what][1:]):
                    self.assertGreaterEqual(b["left"], a["right"] + 3, say + ": " + a["text"] + " and " + b["text"])
            for y in c["years"]:
                for n in c["names"]:
                    if n["month"] != y["month"]:
                        self.assertTrue(n["right"] + 1 <= y["left"] or n["left"] >= y["right"] + 1, say + ": " + y["text"] + " reaches under " + n["text"])
        self.assertEqual({w: r["wide"] for w, r in self.r.items()}, {w: 0 for w in self.WIDTHS})


class OnAPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        page = PAGE.replace("__CSS__", (SHARED / "xb_look.css").read_text(encoding="utf-8") + CSS.read_text(encoding="utf-8")).replace("__JS__", JS.read_text(encoding="utf-8")).replace("__ROWS__", ROWS).replace("__COLS__", COLS).replace("__LONG__", LONG)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            # One at a time: two frames in one window take the focus from each other.
            cls.r = {name: run_chrome(page, tmp, [(name, width, 700)], name)[0]["result"] for name, width in (("computer", 1280), ("phone", 375), ("phone-dark", 375))}
        for where, r in cls.r.items():
            if r.get("error") or r.get("errors"):
                raise AssertionError(where + ": " + str(r.get("error") or r["errors"]))

    def test_lying_bars_start_at_zero_and_a_loss_goes_left(self):
        for where, r in self.r.items():
            v = r["rows"]
            one = v["target"] - v["zero"]
            self.assertAlmostEqual(v["a"][0]["left"], v["zero"], delta=1.5, msg=where)
            self.assertAlmostEqual(v["a"][0]["width"], 1.08 * one, delta=2, msg=where)
            self.assertAlmostEqual(v["c"][0]["right"], v["zero"], delta=1.5, msg=where + ": left of zero")
            self.assertGreaterEqual(v["c"][0]["left"], v["track"]["left"] - 1, where + ": and not over the name")
            self.assertAlmostEqual(v["c"][0]["width"], 0.2 * one, delta=2, msg=where)
            self.assertAlmostEqual(v["marks"][1] - v["zero"], 0.4 * one, delta=2, msg=where + ": the even pace")
            self.assertLessEqual(v["a"][0]["right"], v["track"]["right"] + 1, where + ": over the target and still in its box")

    def test_a_part_of_one_percent_is_seen_and_a_zero_draws_nothing(self):
        for where, r in self.r.items():
            v = r["rows"]
            self.assertEqual(len(v["b"]), 2)
            self.assertGreaterEqual(v["b"][1]["width"], 3, where)
            self.assertGreaterEqual(v["b"][1]["left"] - v["b"][0]["right"], 1.5, where + ": a gap between the two")
            self.assertEqual((v["d"], v["e"]), (0, 0), where + ": no bar for zero, and none for a missing figure")

    def test_missing_is_dashed_with_its_words_and_running_is_striped(self):
        for where, r in self.r.items():
            self.assertEqual((r["rows"]["none"], r["rows"]["noneText"]), ("dashed", "No figure"), where)
            self.assertEqual(r["rows"]["striped"], [False, True], where)
            c = r["cols"]
            self.assertEqual((c["apr"]["bars"], c["apr"]["none"], c["striped"]), (0, "dashed", True), where)
            self.assertGreater(c["apr"]["high"], 20, where + ": a missing month never looks like a zero")

    def test_standing_bars_share_one_base_line_and_a_loss_hangs_under_it(self):
        for where, r in self.r.items():
            c = r["cols"]
            jan, dec = c["base"] - min(b["top"] for b in c["jan"]), c["base"] - min(b["top"] for b in c["dec"])
            self.assertAlmostEqual(dec / jan, 121 / 110, delta=0.02, msg=where)
            self.assertAlmostEqual(c["dec"][0]["bottom"], c["base"], delta=1, msg=where)
            self.assertAlmostEqual(c["jul"][0]["top"], c["base"], delta=1, msg=where)
            self.assertLessEqual(c["jul"][0]["bottom"], c["plot"]["bottom"] + 1, where + ": and not over the month's name")
            self.assertAlmostEqual(c["jul"][0]["height"] / jan, 20 / 110, delta=0.02, msg=where)

    def test_nothing_is_wider_than_the_page_and_the_names_do_not_touch(self):
        for where, r in self.r.items():
            self.assertEqual(r["wide"], [0, 0], where)
            for what in (r["cols"]["names"], [b for _, b in r["cols"]["caps"]]):
                for a, b in zip(what, what[1:]):
                    self.assertGreaterEqual(b["left"], a["right"] + 3, where)
                self.assertLessEqual(max(b["right"] for b in what), 1280 if where == "computer" else 375, where)
        self.assertEqual([len(self.r[w]["cols"]["names"]) for w in ("computer", "phone")], [12, 6], "on a phone every second name, the newest too")
        self.assertEqual(len(self.r["computer"]["cols"]["caps"]), 12, "with room, every month has its figure")
        self.assertEqual([t for t, _ in self.r["phone"]["cols"]["caps"]], ["S$111k"], "on a phone the highest")
        self.assertGreaterEqual(self.r["phone"]["rows"]["high"], 44)

    def test_the_tip_starts_with_the_figure_for_mouse_tap_and_keyboard(self):
        for where, r in self.r.items():
            self.assertEqual(r["mouse"], [["S$1,080", "First shop, Feb 2027"], True], where)
            self.assertIsNone(r["gone"], where)
            running = ["S$510", "Two together, 1 to 10 Mar 2027, still running"]
            self.assertEqual(r["tap"], [running, ["b"]], where)
            self.assertIsNone(r["tapAway"], where)
            self.assertEqual(r["focusTip"], running, where)
            self.assertIsNone(r["escape"], where)
            self.assertEqual(r["scrolled"], 40, where)

    def test_the_tip_of_a_tap_is_whole_on_the_screen_and_off_the_buttons(self):
        for where, r in self.r.items():
            for what, tip, buttons, high, hidden in r["tips"]:
                say = where + ", " + what
                self.assertFalse(hidden, say)
                self.assertGreaterEqual(tip["top"], 0, say)
                self.assertLessEqual(tip["bottom"], high, say)
                self.assertTrue(tip["left"] >= 0 and tip["right"] <= (1280 if where == "computer" else 375), say)
                for b in buttons:
                    self.assertFalse(tip["left"] < b["right"] and tip["right"] > b["left"] and tip["top"] < b["bottom"] and tip["bottom"] > b["top"], say + ": over a button")

    def test_forty_seven_months_keep_their_names_apart(self):
        for where, r in self.r.items():
            v = r["long"]
            for what, least in (("names", 3), ("years", 3), ("caps", 1)):
                for a, b in zip(v[what], v[what][1:]):
                    self.assertGreaterEqual(b["left"], a["right"] + 3, where + ": " + a["text"] + " and " + b["text"])
                self.assertGreaterEqual(len(v[what]), least, where)
            self.assertEqual(v["names"][-1]["text"], "Dec", where + ": the newest keeps its name")
            self.assertEqual([y["text"] for y in v["years"]], ["2023", "2024", "2025", "2026"], where)
            self.assertNotEqual(v["shades"][0], v["shades"][1], where)
            self.assertEqual(len({round(n["top"]) for n in v["names"]}), 1, where + ": the names stand on one line, with a year under them or not")

    def test_the_keyboard_goes_from_mark_to_mark_and_keeps_its_place(self):
        for where, r in self.r.items():
            self.assertEqual(r["stops"], [["t|a"], ["m|Jan"]], where + ": one stop each")
            self.assertEqual(r["keys"], ["t|c", ["t|c"]], where)
            self.assertEqual(r["end"], ["t|all", "DIV"], where + ": the total has a tip and nothing to open")
            self.assertEqual(r["home"], "t|a", where)
            self.assertEqual(r["enter"], ["t|b", "b", ["t|b"], "true"], where)
            self.assertEqual(r["named"], "Two together. S$510. Two together, 1 to 10 Mar 2027, still running", where)
            self.assertEqual(r["img"], ["img", "Apr. No figure. Apr 2027"], where)

    def test_the_exact_table_keeps_its_boxes_behind_the_chart_and_the_switch_shows_it(self):
        for where, r in self.r.items():
            self.assertEqual(r["away"], {"cell": 1, "seen": "hidden", "high": 0}, where + ": the Excel button of a page reads only cells that have a box")
            self.assertEqual(r["table"], {"kinds": ["table"], "view": "table", "charts": 0, "away": 0, "tip": None, "pressed": ["false", "true"]}, where)

    def test_dark_has_colours_of_its_own(self):
        light, dark = self.r["phone"]["rows"]["colours"], self.r["phone-dark"]["rows"]["colours"]
        self.assertTrue(all(a != b for a, b in zip(light, dark)), (light, dark))


SIZES = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>:root { --accent: #0f1e3d; --ink: #111; --muted: #555; --line: #ddd; --crit: #b00; --crit-soft: #fdd; --surface: #fff; } * { box-sizing: border-box; } body { margin: 0; padding: 12px; font: 15px/1.5 Arial; }
__CSS__</style><div id="view"></div><script>__JS__</script><script>
(async () => { while (innerWidth + "px" !== frameElement.style.width) await new Promise((r) => setTimeout(r, 20));
  const cols = ["23.0", "23.5", "24.0", "24.5", "25.0", "25.5", "26.0", "26.5", "27.0"], view = document.getElementById("view");
  view.innerHTML = window.XBCharts.sizes({ caption: __NAME__, cols, rows: [{ name: "Made-up Blue", cells: cols.map((c, i) => i % 2 ? { v: "3", left: i } : null) }] });
  // Where each letter of the heading stands, wherever in the grid the heading is.
  const walk = document.createTreeWalker(view, NodeFilter.SHOW_TEXT); let node; while ((node = walk.nextNode()) && !node.data.includes("W-1234")); const spot = [];
  for (let i = 0; i < node.data.length; i++) { const r = document.createRange(); r.setStart(node, i); r.setEnd(node, i + 1); const b = r.getBoundingClientRect(); if (b.width) spot.push([b.left, b.right, b.top, b.bottom]); }
  const seen = (e) => { const c = getComputedStyle(e); return c.visibility === "visible" && c.clipPath === "none" && +c.opacity > 0; }, box = view.querySelector(".xbc-sizes").getBoundingClientRect();
  window.__xbt_result = { spot, seen: seen(node.parentElement), size: parseFloat(getComputedStyle(node.parentElement).fontSize), box: [box.left, box.right], first: view.querySelector("td").getBoundingClientRect().top, swipe: view.querySelector(".xbc-sizes").scrollWidth - view.querySelector(".xbc-sizes").clientWidth, wide: document.documentElement.scrollWidth, names: [...view.querySelectorAll("tbody th")].map((e) => e.getAttribute("scope")) }; window.__xbt_done = true; })();
</script>"""


class SizesOnAPhone(unittest.TestCase):
    """#292 row 274: over a grid with many sizes, "Women" and the style number stood in the middle of a table wider than the phone."""

    def test_the_heading_over_the_sizes_can_be_read_without_a_swipe(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            for name in ("Women \u00b7 W-1234", "Made-up Trail Shoe with a Long Name \u00b7 Women \u00b7 W-1234"):
                page = SIZES.replace("__CSS__", CSS.read_text(encoding="utf-8")).replace("__JS__", JS.read_text(encoding="utf-8")).replace("__NAME__", json.dumps(name))
                r = run_chrome(page, tmp, [("phone", 375, 700)], "sizes")[0]["result"]
                with self.subTest(name):
                    self.assertGreater(r["swipe"], 100, "the sizes themselves need a swipe")
                    self.assertLessEqual(r["wide"], 375, "and the page does not")
                    self.assertTrue(r["seen"])
                    self.assertGreaterEqual(r["size"], 13)
                    self.assertEqual(len(r["spot"]) >= len(name.replace(" ", "")), True)
                    self.assertTrue(all(r["box"][0] <= a and b <= min(375, r["box"][1]) for a, b, _, _ in r["spot"]), "every letter stands in the window")
                    self.assertLessEqual(max(d for *_, d in r["spot"]), r["first"] + 1, "over the first row, not on it")
                    self.assertEqual(r["names"], ["row"])


PARTS = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>:root { --accent: #0f1e3d; --ink: #111; --muted: #555; --line: #ddd; --surface: #fff; } * { box-sizing: border-box; } body { margin: 0; font: 16px/1.5 __FONT__, sans-serif; }
__CSS__</style><div id="view"></div><script>__JS__</script><script>
(async () => { while (innerWidth + "px" !== frameElement.style.width) await new Promise((r) => setTimeout(r, 20));
  const C = window.XBCharts, view = document.getElementById("view"), out = window.__xbt_result = [];
  for (const [bar, items] of __BARS__) for (const px of __WIDTHS__) {
    view.innerHTML = '<div style="width:' + px + 'px">' + C.split({ items }) + "</div>";
    const parts = view.querySelector(".xbc-parts"), legend = [...view.querySelectorAll(".xbc-legend > span")], whole = parts.getBoundingClientRect();
    // How much of the words can be read inside e: all of them, or none. A range ends where the words end, also when a box cuts them.
    const read = (nodes, e) => { const c = e.getBoundingClientRect(); const seen = nodes.map((n) => { const r = document.createRange(); r.selectNodeContents(n); const b = r.getBoundingClientRect(); return c.height < 1 || c.width < 1 || b.top >= c.bottom - 1 ? "none" : b.left >= c.left - .5 && b.right <= c.right + .5 && b.top >= c.top - 1 && b.bottom <= c.bottom + 1 ? "all" : "cut"; }); return new Set(seen).size === 1 ? seen[0] : "cut"; };
    out.push({ bar, px, high: whole.height, over: document.documentElement.scrollWidth - innerWidth, parts: items.map((it, i) => { const p = parts.children[i], s = p && p.querySelector("span"), l = legend[i];
      return { name: it.name, wide: p ? p.getBoundingClientRect().width : 0, high: p ? p.getBoundingClientRect().height : 0, slant: s ? getComputedStyle(s).fontStyle : "", inside: s ? read([s.firstChild, s.querySelector("b").firstChild], s) : "none", under: read([l.childNodes[1], l.querySelector("b").firstChild], l), said: l.textContent, top: s ? s.getBoundingClientRect().top - whole.top : 0 }; }) }); }
  window.__xbt_done = true; })();
</script>"""


def month(*shares):
    """The bar of "Where S$100 of sales goes": made-up shares, like the ones of a finished month."""
    return [{"name": n, "v": v, "c": c, "text": "%.2f" % v} for (n, c), v in zip((("Cost of the goods", "cost"), ("Platform fees", "fees"), ("Marketing", "spend"), ("Left", "left")), shares)]


class PartsOfASum(unittest.TestCase):
    """#292 row 294: a name and its figure stand inside the part, and only the ones of a part that is too narrow stand under the bar. Each once and whole."""
    MONTHS = {"a": month(44.10, 28.30, 12.40, 15.20), "b": month(42.70, 30.10, 11.20, 16.00), "c": month(43.20, 29.60, 14.10, 13.10), "one narrow": month(46.00, 30.00, 5.00, 19.00)}
    OPEN = {"no marketing yet": [{"name": "Cost of the goods", "v": 44, "c": "cost", "text": "44.00"}, {"name": "Platform fees", "v": 29, "c": "fees", "text": "29.00"}, {"name": "Left before marketing", "v": 27, "c": "left", "text": "27.00"}]}
    MONEY = {"%s %s" % (n, v): [{"name": "Cost", "v": 100 - v, "c": "cost", "text": "S$18,956.66"}, {"name": n, "v": v, "c": "fees", "text": "S$3,528.17"}] for n, v in (("Shopee and Lazada fees", 16), ("Fees", 17), ("Marketing", 14), ("Left", 3))}

    @classmethod
    def setUpClass(cls):
        bars, cls.got = list({**cls.MONTHS, **cls.OPEN, **cls.MONEY}.items()), {}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            for font in ("Verdana", "Arial"):           # a wide letter and a narrow one
                page = PARTS.replace("__CSS__", CSS.read_text(encoding="utf-8")).replace("__JS__", JS.read_text(encoding="utf-8")).replace("__FONT__", font).replace("__BARS__", json.dumps(bars)).replace("__WIDTHS__", "[1166, 842, 676, 459, 309, 280]")
                for r in run_chrome(page, tmp, [("parts", 1280, 700)], "parts" + font)[0]["result"]:
                    cls.got[font, r["bar"], r["px"]] = r

    def test_every_name_stands_whole_in_one_place(self):
        self.assertEqual(len(self.got), 2 * 9 * 6)
        for at, r in self.got.items():
            self.assertLessEqual(r["over"], 0, at)
            for p in r["parts"]:
                self.assertEqual(sorted((p["inside"], p["under"])), ["all", "none"], (at, p))
                self.assertIn(p["name"], p["said"], "read aloud either way")

    def test_the_bar_has_one_height_in_every_month_and_width(self):
        self.assertEqual({(r["high"], p["high"]) for r in self.got.values() for p in r["parts"]}, {(46, 46)})
        self.assertEqual({p["slant"] for r in self.got.values() for p in r["parts"]}, {"normal"})

    def test_on_a_computer_the_names_stand_inside_in_every_month(self):
        for font in ("Verdana", "Arial"):
            for bar in self.MONTHS:
                parts = self.got[font, bar, 1166]["parts"]
                self.assertEqual([p["name"] for p in parts if p["inside"] != "all"], ["Marketing"] if bar == "one narrow" else [], (font, bar))
                self.assertEqual(len({p["top"] for p in parts}), 1, "at one height")
            self.assertEqual({p["inside"] for p in self.got[font, "no marketing yet", 1166]["parts"]}, {"all"}, font)

    def test_only_the_part_that_is_too_narrow_has_its_name_under_the_bar(self):
        for at, r in self.got.items():
            for p in r["parts"]:
                if p["inside"] == "none":
                    self.assertLess(p["wide"], 210, (at, p))
        phone = {p["name"]: p["inside"] for p in self.got["Arial", "a", 309]["parts"]}
        self.assertEqual((phone["Cost of the goods"], phone["Marketing"]), ("all", "none"), "one part's name goes under the bar, not all of them")


class Files(unittest.TestCase):
    def test_colours_stand_only_in_the_list_on_top_and_both_modes_have_all_of_them(self):
        text = re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S)
        lists = re.findall(r":root[^{]*\{([^{}]*)\}", text)
        self.assertEqual(len(lists), 3, "light, dark by the device, dark by the page's own switch")
        names = [re.findall(r"(--xbc-[a-z]+): (?:#[0-9a-f]{6}|var\(--[a-z-]+\));", part) for part in lists]
        own = re.findall(r"(--xbc-[a-z]+): var\(", lists[0])       # a part of a sum follows a colour of the page, in light and dark alike
        self.assertEqual([n for n in names[0] if n not in own], names[1])
        self.assertEqual(re.sub(r"\s+", " ", lists[1]).strip(), re.sub(r"\s+", " ", lists[2]).strip())
        rest = re.sub(r":root[^{]*\{[^{}]*\}", "", text)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|oklch)\(", rest), [])
        self.assertEqual(sorted(js("return C.COLOURS;")), sorted(n[6:] for n in names[0]))

    def test_the_part_is_small_and_asks_for_nothing_from_outside(self):
        text = JS.read_text(encoding="utf-8") + CSS.read_text(encoding="utf-8")
        self.assertLess(len(text.encode("utf-8")), 59000)
        self.assertEqual(re.findall(r"https?:|fetch\(|XMLHttpRequest|@import|url\(", text), [])


if __name__ == "__main__":
    unittest.main()
