"""Offline tests for the reader's place and the menu that follows the scroll (dashboards/hub/hub_place.js and .css, #292 rows
163 and 164): the rules with Node, and a page that really scrolls with headless Chrome, at a laptop's size, on a phone and in
a short window. Made-up rows only; no network. A missing Node or Chrome fails the tests."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_hub_brands import MadeUp
from tests.test_xb_dash_top import run_chrome

ROOT = Path(__file__).resolve().parents[1]
PLACE = ROOT / "dashboards" / "hub" / "hub_place.js"


def read(*p):
    return (ROOT / "dashboards").joinpath(*p).read_text(encoding="utf-8")


def rule(name, *args):
    code = "const P = require(process.argv[1]); process.stdout.write(JSON.stringify(P[process.argv[2]](...JSON.parse(process.argv[3]))));"
    p = subprocess.run(["node", "-e", code, str(PLACE), name, json.dumps(args)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class Rules(unittest.TestCase):
    def test_three_rows_on_a_laptop_and_one_button_where_they_would_eat_the_screen(self):
        self.assertEqual(rule("menuKind", 1280, 650, 124), "rows")
        self.assertEqual(rule("menuKind", 375, 812, 140), "button")
        self.assertEqual(rule("menuKind", 1024, 420, 124), "button")

    def test_the_pressed_thing_keeps_its_place_also_past_the_end_of_the_page(self):
        self.assertEqual(rule("scrollFor", 700, 900, 100, False), {"y": 700, "room": 0})
        self.assertEqual(rule("scrollFor", 700, 640, 100, False), {"y": 700, "room": 60})
        self.assertEqual(rule("scrollFor", -30, 640, 100, False), {"y": 0, "room": 0})

    def test_a_filter_leaves_no_empty_screen_and_the_menu_where_it_is(self):
        self.assertEqual(rule("scrollFor", 700, 640, 100, True), {"y": 640, "room": 0}, "the end of the shorter page")
        self.assertEqual(rule("scrollFor", 700, 20, 100, True), {"y": 100, "room": 80}, "a page with next to nothing on it")
        self.assertEqual(rule("scrollFor", 60, 20, 100, True), {"y": 60, "room": 40}, "the menu had not reached the top yet")
        self.assertEqual(rule("scrollFor", 700, -300, 100, True), {"y": 100, "room": 400}, "a page that does not fill the window")
        self.assertEqual(rule("scrollFor", 0, -300, 100, True), {"y": 0, "room": 0})


# A small page of the Hub's own parts: the band with its page tabs, the sub-tabs, the filter bar and a view that is drawn again on
# every press. Its text is made up. job(name, f) keeps what f returns; every job starts on a fresh page at its top.
PAGE = """<!doctype html><meta name="viewport" content="width=device-width"><style>:root { --bg: rgb(246, 245, 238); --surface: rgb(255, 255, 255); --ink: rgb(0, 0, 0); --navy: rgb(10, 20, 60); --on-navy: rgb(255, 255, 255); }
%(css)s body { margin: 0; } .fb { height: 50px; }
@media (min-width: 641px) and (max-width: 760px) { .fb { height: 150px; } }   /* the filters stand in three rows */
@media (prefers-reduced-motion: reduce) { * { transition: none !important; animation: none !important; } }</style>
<div class="wrap" id="app"><div id="top"><div class="xbt-band"><div style="height: 60px">Title</div><nav class="xbt-tabs"><button class="xbt-tab" id="page2">Other page</button></nav></div></div>
<div id="tabs"></div><div id="ctrls" class="fb-host"><div class="fb"><span class="fb-count"> (2)</span><button disabled>Off</button><button style="display: none">On a phone</button><button id="pick">Filter</button></div></div><main id="view" class="stack" tabindex="-1"></main></div>
<script>// Chrome's --virtual-time-budget runs timers but no animation frames: a timer stands in for the frame clock, and frame() below
// sends the scroll event that a frame would have sent. The scrolling itself is the browser's own.
window.requestAnimationFrame = function (f) { return setTimeout(function () { f(performance.now()); }, 16); };</script>
<script>%(js)s</script><script>
var $ = function (s) { return document.getElementById(s); }, root = document.documentElement, S, tabsDrawn = 0;
var FRESH = { page: "buying", sub: "seasons", top: 1, bottom: 1, by: "size", open: false, gone: false, tiny: false, sort: 0, figure: 0 };
var rows = function (n) { return Array.from({ length: n }, function (_, i) { return '<tr data-row="' + i + '" tabindex="0"><td>Row ' + i + '</td><td class="n">1</td></tr>'; }).join(""); };
var titles = "<thead><tr><th>Colour</th><th>Units</th></tr></thead><tbody>";
function drawView() {
  if (S.tiny) { $("view").innerHTML = "<p>Nothing matches.</p>"; return; }
  $("view").innerHTML = '<div class="scroll"><table id="list" style="width: 100%%">' + titles + rows(S.open ? 40 : 12) + '</tbody></table></div><button data-all="c">Show all</button><div style="height: ' + 300 * S.top + 'px">Above</div>' +
    '<h2 id="seasons" tabindex="-1">Season by season</h2><button data-by="size">Sizes</button><button data-by="colour">Colours</button>' + (S.gone ? "" : '<button data-style="A">Style A</button>') + '<a href="#x" data-jump>Go there</a><input id="box" value="0"><span id="figure">Figure ' + S.figure + '</span>' +
    '<div class="scroll" style="width: 300px"><table data-tkey="wide"><thead><tr><th data-sort tabindex="0">Units</th></tr></thead><tbody><tr><td><div style="width: 900px">' + S.sort + "</div></td></tr></tbody></table></div>" +
    '<details><summary>How this is worked out</summary><div style="height: 700px">Words</div></details><div style="height: ' + 300 * S.bottom + 'px">Below</div><button data-last>Last</button>';
}
function draw() {
  place.setTabs('<nav class="subtabs">' + ["seasons", "speed"].map(function (s) { return "<button data-sub=" + s + (S.sub === s ? ' aria-current="page"' : "") + ">" + s + "</button>"; }).join("") + "</nav>");
  drawView();
}
var FIT = XBHubFit.watch({ view: $("view") });
var place = XBHubPlace.make({ view: $("view"), band: $("top"), tabs: $("tabs"), bar: $("ctrls"), root: root, settle: FIT,
  pages: function () { return [{ id: "home", label: "Home" }, { id: "buying", label: "Buying", subs: [{ id: "seasons", label: "Sizes" }, { id: "speed", label: "Speed" }] }]; },
  now: function () { return { page: S ? S.page : "", sub: S ? S.sub : "" }; }, onPick: function (p, s) { S.page = p; S.sub = s || ""; place.open(draw); } });
var change = null;     // what a press does to the page
$("view").addEventListener("click", function (e) {
  if (e.target.closest("[data-jump]")) { e.preventDefault(); place.show($("seasons")); return; }
  if (e.target.closest("button, th, tr[tabindex]") && change) { change(); place.hold(draw); }
});
$("view").addEventListener("change", function (e) { S.figure = e.target.value; place.after(drawView); });
var lastY = 0, frame = function () { return new Promise(function (r) { requestAnimationFrame(function () { if (scrollY !== lastY) { lastY = scrollY; window.dispatchEvent(new Event("scroll")); } setTimeout(r, 0); }); }); };
var at = function (e) { return Math.round((typeof e === "string" ? document.querySelector(e) : e).getBoundingClientRect().top); };
var who = function () { var e = document.activeElement; return e === document.body ? "" : e.id || e.textContent.trim().slice(0, 24); };
var to = async function (y) { window.scrollTo(0, y); await frame(); await frame(); };
// Brings what is pressed to 60%% of the window, presses it as a person does, and says where it stands before and after.
async function press(sel, does, key) {
  var e = document.querySelector(sel); change = does;
  await to(scrollY + at(e) - innerHeight * 0.6);
  var was = at(e); e.focus({ preventScroll: true }); e.click(); await frame(); await frame();
  return { was: was, now: at(sel), focus: who(), y: Math.round(scrollY), room: $("app").style.paddingBottom, bar: at("#ctrls"), barH: parseFloat(root.style.getPropertyValue("--bar-h")) };
}
var got = window.__xbt_result = {}, jobs = [];
var job = function (name, f) { jobs.push([name, f]); };
job("above grows", function () { return press("[data-by=colour]", function () { S.top = 4; S.by = "colour"; }); });
job("above shrinks", function () { return press("[data-by=colour]", function () { S.top = 0; }); });
job("below shrinks", async function () { var r = await press("[data-by=size]", function () { S.bottom = 0; }); await to(0); r.after = $("app").style.paddingBottom; return r; });
job("show all", function () { return press("[data-all]", function () { S.open = !S.open; }); });
job("the last button", async function () { S.bottom = 3; draw(); await frame(); return press("[data-last]", function () { S.bottom = 0; S.top = 0; }); });
job("pressed thing gone", async function () { var r, y; change = function () { S.gone = true; }; await to(600); y = scrollY; $("view").querySelector("[data-style]").focus({ preventScroll: true }); $("view").querySelector("[data-style]").click(); await frame(); return { was: y, now: scrollY, focus: who() }; });
job("a filter", async function () { await to(700); var y = scrollY, box = function () { return document.querySelectorAll(".scroll")[1]; }; box().scrollLeft = 140; S.top = 3; $("pick").focus({ preventScroll: true }); $("pick").click(); place.hold(draw); await frame(); await frame(); return { was: y, now: scrollY, focus: who(), left: box().scrollLeft }; });
job("a filter leaves nothing", async function () { await to(700); if (document.querySelector(".hub-menu-f").getClientRects().length) document.querySelector(".hub-menu-f").click(); var bar = at("#ctrls"); S.tiny = true; $("pick").click(); place.hold(draw); await frame(); return { was: bar, now: at("#ctrls"), view: at("#view"), barH: parseFloat(root.style.getPropertyValue("--bar-h")) }; });
job("sideways", async function () { var b = document.querySelectorAll(".scroll")[1]; b.scrollLeft = 140; var r = await press("[data-sort]", function () { S.sort++; }); b = document.querySelectorAll(".scroll")[1]; await frame(); r.left = b.scrollLeft; r.wide = b.classList.contains("wide"); return r; });
// A phone's name column gets its width from the measuring, so the table is narrower while it is measured.
job("measured again", async function () {
  var line = function (t) { return "<tr><" + t + '><div style="width: 40px">Name</div></' + t + ">" + ("<" + t + '><div style="width: 60px">1</div></' + t + ">").repeat(4) + "</tr>"; };
  $("view").innerHTML = '<div class="scroll" style="width: 300px"><table><thead>' + line("th") + "</thead><tbody>" + line("td") + "</tbody></table></div>"; FIT();
  var b = document.querySelector(".scroll"); b.scrollLeft = 9999; var was = b.scrollLeft, wide = b.scrollWidth; FIT(); return { was: was, now: b.scrollLeft, wide: wide };
});
// A box is left by pressing something further down: the browser says "change" while the button of the mouse is still down.
job("a box is left by a press", async function () {
  await to(400); $("box").focus({ preventScroll: true }); $("box").value = "5"; await to(500); var s = document.querySelector("summary"), was = at(s), tell = function (e, n) { e.dispatchEvent(new MouseEvent(n, { bubbles: true, cancelable: true })); };
  tell(s, "mousedown"); $("box").dispatchEvent(new Event("change", { bubbles: true })); s.focus({ preventScroll: true }); await frame();
  var there = s.isConnected; tell(s, "mouseup"); if (there) s.click(); await frame(); await frame(); s = document.querySelector("summary");
  return { there: there, was: was, now: at(s), open: s.parentNode.open, focus: who(), figure: $("figure").textContent };
});
job("a box is left by the keyboard", async function () { await to(400); $("box").value = "7"; $("box").dispatchEvent(new Event("change", { bubbles: true })); return $("figure").textContent; });
job("a press that gives no focus", async function () { change = function () { S.top = 4; }; var e = $("view").querySelector("[data-by=colour]"); await to(scrollY + at(e) - innerHeight * 0.6); var was = at(e); e.click(); await frame(); return { was: was, now: at("[data-by=colour]"), focus: who() }; });
job("the keyboard goes behind the menu", async function () {
  S.bottom = 6; draw(); await frame(); var h = function () { return parseFloat(root.style.getPropertyValue("--bar-h")); }, e = $("view").querySelector("[data-by=size]"); await to(scrollY + at(e) - h() + 30); var r = { was: at(e) - h() }; e.focus({ preventScroll: true }); r.seen = e.matches(":focus-visible"); await frame(); r.now = at(e) - h();
  S.open = true; draw(); await frame(); var row = $("view").querySelector('[data-row="20"]'), head = $("list").tHead; await to(scrollY + at(row) - h() - 4); r.rowWas = at(row) - h(); row.focus({ preventScroll: true }); await frame(); r.rowNow = at(row) - h(); r.titles = getComputedStyle(head.rows[0].cells[0]).position === "sticky" ? head.offsetHeight : 0; return r;
});
job("a sub-tab far to the right", async function () {
  place.setTabs('<nav class="subtabs">' + Array.from({ length: 20 }, function (_, i) { return "<button" + (i === 18 ? ' aria-current="page"' : "") + ">Sub-tab number " + i + "</button>"; }).join("") + "</nav>");
  var n = $("tabs").firstChild, a = n.getBoundingClientRect(), b = n.querySelector("[aria-current]").getBoundingClientRect(); return { wide: n.scrollWidth > n.clientWidth, seen: b.left >= a.left - 1 && b.right <= a.right + 1, y: scrollY };
});
job("shown only when hidden", async function () { await to(scrollY + at("#seasons") - 300); var y = scrollY; place.show($("seasons"), true); var r = { was: y, now: scrollY }; await to(0); $("view").insertAdjacentHTML("beforeend", '<div style="height: 1500px"></div><p id="far">Far</p><div style="height: 1500px"></div>'); place.show($("far"), true); r.far = at("#far"); r.barH = parseFloat(root.style.getPropertyValue("--bar-h")); return r; });
job("an answer to a press", async function () {
  $("view").innerHTML = '<section class="panel"><div id="long" style="height: 3000px">List</div><div class="hub-said" role="status"></div></section><p id="under">Under</p>'; await to(700);
  var r = { was: at("#long"), under: at("#under"), high: innerHeight }; document.querySelector(".hub-said").innerHTML = '<p class="banner ok">Saved</p>'; var q = document.querySelector(".hub-said p").getBoundingClientRect(); r.now = at("#long"); r.top = q.top; r.bottom = q.bottom; return r;
});
// The page's own answer, drawn again while it shows and later. The browser's clock for it is moved by hand.
job("an answer is drawn again", async function () {
  var time = 1000, said = XBHubPlace.answers(function () { return time; }), esc = function (s) { return s.replace("<", "&lt;"); }, r = {}, shows = function () { return $("view").querySelector(".banner"); };
  var draw = function () { $("view").innerHTML = '<section class="panel"><div style="height: 3000px">List</div><div class="hub-said" role="status">' + said.html(esc) + "</div></section>"; };
  var there = function () { var b = shows(); return !b ? "none" : b.getBoundingClientRect().bottom <= innerHeight + 1 ? "at the end of the window" : "in its panel"; }, left = function () { var a = shows().getAnimations()[0]; return a ? Math.round((a.effect.getComputedTiming().endTime - a.currentTime) / 1000) : 0; };
  draw(); r.nothing = there(); await to(400);
  said.say("<Saved", "ok"); draw(); r.at_once = [there(), left(), shows().textContent, shows().className]; time += 5000; draw(); r.after_5 = [there(), left()];
  shows().getAnimations().forEach(function (a) { a.finish(); }); r.over = there(); time += 7001; draw(); r.after_12 = there();
  said.say("It did not work", "crit"); draw(); r.failed = there(); time += 12001; draw(); r.failed_later = there(); said.say("", ""); draw(); r.taken_back = there(); return r;
});
// The rules for paper, put on the screen: what they give is read from the browser.
job("paper", async function () {
  S.open = true; draw(); await to(600); $("app").style.paddingBottom = "500px"; var text = ""; Array.from(document.styleSheets).forEach(function (t) { Array.from(t.cssRules).forEach(function (m) { if (m.media && m.media.mediaText === "print") Array.from(m.cssRules).forEach(function (x) { text += x.cssText; }); }); });
  var st = document.createElement("style"); st.textContent = text; document.head.appendChild(st); var css = function (q, n) { return getComputedStyle(document.querySelector(q))[n]; };
  try { return { room: css("#app", "paddingBottom"), rows: ["#top", "#tabs", "#ctrls", "#list th"].map(function (q) { return css(q, "position"); }), button: css(".hub-menu", "display") }; } finally { st.remove(); $("app").style.paddingBottom = ""; }
});
job("a part closes", async function () { document.querySelector("details").open = true; S.bottom = 0; await frame(); var s = document.querySelector("summary"); await to(scrollY + at(s) - 200); var was = at(s); s.click(); await frame(); await frame(); return { was: was, now: at(s) }; });
job("a late file", async function () { await to(650); var y = scrollY; $("seasons").focus({ preventScroll: true }); var was = at("#seasons"); S.top = 2; place.hold(draw); await frame(); return { was: was, now: at("#seasons"), focus: who() }; });
job("another page", async function () { await to(900); var was = scrollY; S.sub = "speed"; place.open(draw); await frame(); return { was: was, now: scrollY, room: $("app").style.paddingBottom }; });
job("sub-tabs stay", async function () { await to(500); var n = $("tabs").firstChild; place.hold(draw); return n === $("tabs").firstChild; });
job("the menu", async function () {
  await to(400); var box = function (s) { var r = document.querySelector(s).getBoundingClientRect(); return [Math.round(r.top), Math.round(r.bottom)]; }, m = document.querySelector(".hub-menu-at"), b = document.querySelector(".hub-menu-b");
  return { strip: box(".xbt-tabs"), tabs: box("#tabs"), bar: box("#ctrls"), button: box(".hub-menu-b"), wide: b.offsetWidth, shows: m.classList.contains("on") && getComputedStyle(m).visibility === "visible", words: b.getAttribute("aria-label"),
    left: parseFloat(getComputedStyle($("ctrls")).paddingLeft), barH: parseFloat(root.style.getPropertyValue("--bar-h")), high: innerHeight };
});
job("filters that stand in rows", async function () {
  await to(400); var b = document.querySelector(".hub-menu-f"), h = function () { return parseFloat(root.style.getPropertyValue("--bar-h")); }, seen = function () { var x = $("ctrls").getBoundingClientRect(); return x.bottom > 0 && x.top < innerHeight; };
  var r = { high: innerHeight, offered: b.getClientRects().length > 0, words: b.textContent, barH: h(), seen: seen(), y: scrollY }; if (!r.offered) return r;
  b.click(); await frame(); var c = $("ctrls").getBoundingClientRect(); r.open = { seen: seen(), under: Math.round(c.top - b.getBoundingClientRect().bottom), barH: h(), said: b.getAttribute("aria-expanded"), focus: who(), y: scrollY };
  $("pick").click(); place.hold(draw); await frame(); r.stays = seen();
  b.click(); await frame(); r.shut = { seen: seen(), said: b.getAttribute("aria-expanded"), y: scrollY };
  b.click(); await to(0); await to(400); await frame(); r.again = seen(); b.click(); S.sub = "speed"; place.open(draw); await frame(); await to(400); r.other = seen(); return r;
});
job("a pick gives the filters a second row", async function () {
  var fb = document.querySelector(".fb"), pick = $("pick"), grow = function () { place.hold(function () { fb.style.height = ""; draw(); }); }, seen = function () { return $("ctrls").getBoundingClientRect().bottom > 0; }, r = {};
  fb.style.height = "50px"; place.look(); await to(400); r.one = seen(); pick.addEventListener("click", grow); pick.click(); await frame(); r.in_use = seen();
  pick.removeEventListener("click", grow); fb.style.height = "50px"; place.look(); $("view").querySelector("tr[data-row]").click(); grow(); await frame(); r.not_in_use = seen();
  await to(0); $("pick").click(); place.hold(draw); await frame(); r.at_the_top = [seen(), document.querySelector(".hub-menu-f").getAttribute("aria-expanded")]; await to(400); r.after_it = seen(); return r;
});
job("at the top", async function () { return { shows: document.querySelector(".hub-menu-at").classList.contains("on"), left: parseFloat(getComputedStyle($("ctrls")).paddingLeft), title: at("#top"), view: at("#view") }; });
job("table titles", async function () { S.open = true; draw(); await frame(); await to(scrollY + at("#list") + 200); var c = document.querySelector("#list th"); return { top: at(c), sticky: getComputedStyle(c).position, barH: parseFloat(root.style.getPropertyValue("--bar-h")) }; });
job("a jump link", async function () { S.bottom = 4; draw(); await frame(); document.querySelector("[data-jump]").click(); await frame(); return { top: at("#seasons"), barH: parseFloat(root.style.getPropertyValue("--bar-h")) }; });
job("the list of pages", async function () {
  await to(400); var y = scrollY; document.querySelector(".hub-menu-b").click(); var l = document.querySelector(".hub-menu-list"), r = { open: l.open, names: Array.from(l.querySelectorAll("nav button")).map(function (b) { return b.textContent; }), focus: who(), kept: scrollY === y };
  l.querySelector("[data-menu-close]").click(); r.shut = !l.open; document.querySelector(".hub-menu-b").click(); l.click(); r.beside = !l.open; document.querySelector(".hub-menu-b").click();
  l.querySelector('[data-menu-sub="speed"]').click(); await frame(); r.now = S.page + " " + S.sub; r.y = scrollY; r.shutAgain = !l.open; r.then = who(); return r;
});
(async function () {
  for (var i = 0; i < jobs.length; i++) {
    S = Object.assign({}, FRESH); change = null; place.open(draw); await frame(); await frame();
    try { got[jobs[i][0]] = await jobs[i][1](); } catch (e) { got[jobs[i][0]] = { error: String(e.stack) }; }
  }
  window.__xbt_done = true;
})();
</script>"""


class OnTheScreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        css = "".join(read(*p) for p in (("shared", "xb_dash_top.css"), ("shared", "xb_look.css"), ("hub", "hub_look.css"), ("hub", "hub_place.css")))
        page = PAGE % {"css": css, "js": read("hub", "hub_fit.js") + read("hub", "hub_place.js")}
        sizes = (("laptop", 1280, 650), ("phone", 375, 812), ("short window", 1024, 360), ("half a screen", 700, 480))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            # One at a time: the focus is in one frame of a window only.
            got = [run_chrome(page, tmp, [size], size[0].split()[0])[0] for size in sizes]
            got += [run_chrome(page, tmp, [("less motion", 1280, 650)], "less", ("--force-prefers-reduced-motion",))[0]]
        cls.got = {g["scenario"]: g["result"] for g in got}
        broken = {(w, k): r["error"] for w, all_ in cls.got.items() for k, r in all_.items() if isinstance(r, dict) and "error" in r}
        assert not broken, broken

    def each(self, job):
        for where, r in self.got.items():
            with self.subTest(where, job=job):
                yield where, r[job]

    def test_what_is_pressed_stays_where_it_was_with_the_focus_on_it(self):
        for job, focus in (("above grows", "Colours"), ("above shrinks", "Colours"), ("below shrinks", "Sizes"), ("show all", "Show all"), ("the last button", "Last"), ("sideways", "Units")):
            for _, r in self.each(job):
                self.assertAlmostEqual(r["now"], r["was"], delta=1)
                self.assertEqual(r["focus"], focus)

    def test_the_room_a_short_page_needs_is_gone_after_scrolling_up(self):
        for _, r in self.each("below shrinks"):
            self.assertNotEqual(r["room"], "", "the page had become too short")
            self.assertEqual(r["after"], "")

    def test_a_part_that_closes_near_the_end_of_the_page_stays(self):
        for _, r in self.each("a part closes"):
            self.assertAlmostEqual(r["now"], r["was"], delta=1)

    def test_a_box_that_is_left_by_a_press_loses_neither_the_press_nor_the_place(self):
        for _, r in self.each("a box is left by a press"):
            self.assertTrue(r["there"], "what is pressed is still there when the press ends")
            self.assertAlmostEqual(r["now"], r["was"], delta=1)
            self.assertEqual((r["open"], r["focus"], r["figure"]), (True, "How this is worked out", "Figure 5"), "the press works, and the new figures are there")
        for _, r in self.each("a box is left by the keyboard"):
            self.assertEqual(r, "Figure 7", "nothing to wait for")

    def test_a_press_that_gives_no_focus_stays_too(self):
        """A pressed button gets no focus on an iPhone."""
        for _, r in self.each("a press that gives no focus"):
            self.assertAlmostEqual(r["now"], r["was"], delta=1)
            self.assertEqual(r["focus"], "")

    def test_the_keyboard_never_goes_behind_the_menu_or_the_table_titles(self):
        for where, r in self.each("the keyboard goes behind the menu"):
            self.assertTrue(r["seen"])
            self.assertLess(r["was"], 0)
            self.assertGreaterEqual(r["now"], 0)
            self.assertLess(r["rowWas"], 10)
            self.assertGreaterEqual(r["rowNow"], r["titles"])
            if where == "laptop":
                self.assertGreater(r["titles"], 0)

    def test_the_open_sub_tab_is_in_view_sideways(self):
        for _, r in self.each("a sub-tab far to the right"):
            self.assertEqual(r, {"wide": True, "seen": True, "y": 0})

    def test_a_part_already_on_the_screen_is_not_moved_to(self):
        for _, r in self.each("shown only when hidden"):
            self.assertEqual(r["now"], r["was"])
            self.assertTrue(r["barH"] <= r["far"] <= r["barH"] + 24, r)

    def test_the_answer_to_a_press_shows_at_the_windows_end_and_moves_nothing_above_it(self):
        for _, r in self.each("an answer to a press"):
            self.assertEqual(r["now"], r["was"])
            self.assertGreater(r["under"], r["high"], "the end of the list is out of sight")
            self.assertTrue(r["high"] / 2 < r["top"] < r["bottom"] <= r["high"] + 1, r)

    def test_the_answer_leaves_the_windows_end_after_12_seconds_and_does_not_come_back(self):
        """Also for a reader who asked for less motion. The page draws itself again at any time."""
        for _, r in self.each("an answer is drawn again"):
            self.assertEqual(r["nothing"], "none")
            self.assertEqual(r["at_once"], ["at the end of the window", 12, "<Saved", "banner small ok"])
            self.assertEqual(r["after_5"], ["at the end of the window", 7], "it does not start again")
            self.assertEqual((r["over"], r["after_12"]), ("in its panel", "none"))
            self.assertEqual((r["failed"], r["failed_later"], r["taken_back"]), ("at the end of the window", "in its panel", "none"), "what went wrong can still be read")

    def test_filters_in_rows_leave_the_window_and_come_back_with_a_press(self):
        r = self.got["half a screen"]["filters that stand in rows"]
        self.assertLessEqual(r["barH"], r["high"] / 4, "the tables keep their room")
        self.assertEqual((r["offered"], r["seen"], r["words"]), (True, False, "Filters (2)"))
        self.assertEqual(r["open"], {"seen": True, "under": 0, "barH": r["barH"] + 150, "said": "true", "focus": "pick", "y": r["y"]})
        self.assertTrue(r["stays"], "for more than one pick")
        self.assertEqual(r["shut"], {"seen": False, "said": "false", "y": r["y"]})
        self.assertEqual((r["again"], r["other"]), (False, False), "at the top they are in their own place, and another page starts without them")

    def test_the_filters_do_not_leave_the_reader_who_is_picking(self):
        r = self.got["half a screen"]["a pick gives the filters a second row"]
        self.assertEqual(r, {"one": True, "in_use": True, "not_in_use": False, "at_the_top": [True, "false"], "after_it": False})

    def test_filters_in_one_row_follow_as_before(self):
        for where in ("laptop", "phone", "short window"):
            r = self.got[where]["filters that stand in rows"]
            self.assertEqual((r["offered"], r["seen"]), (False, True), where)

    def test_on_paper_nothing_follows_and_no_room_is_printed(self):
        for _, r in self.each("paper"):
            self.assertEqual(r, {"room": "0px", "rows": ["static"] * 4, "button": "none"})

    def test_what_is_gone_passes_the_focus_to_nothing_else_and_the_page_stays(self):
        for _, r in self.each("pressed thing gone"):
            self.assertEqual((r["now"], r["focus"]), (r["was"], ""))

    def test_a_filter_leaves_the_page_and_the_menu_where_they_are(self):
        for _, r in self.each("a filter"):
            self.assertEqual((r["now"], r["focus"]), (r["was"], "pick"))
        for _, r in self.each("a filter leaves nothing"):
            self.assertEqual(r["now"], r["was"], "the filter bar does not jump away from the pointer")
            self.assertGreaterEqual(r["view"], r["barH"] - 1, "and the answer is not behind it")

    def test_a_file_that_comes_in_late_moves_nothing_under_the_readers_hands(self):
        for _, r in self.each("a late file"):
            self.assertAlmostEqual(r["now"], r["was"], delta=1)
            self.assertEqual(r["focus"], "seasons")

    def test_a_table_scrolled_sideways_keeps_that_place(self):
        for _, r in self.each("sideways"):
            self.assertEqual((r["left"], r["wide"]), (140, True))
        for _, r in self.each("a filter"):
            self.assertEqual(r["left"], 140, "also when something else was pressed")
        for _, r in self.each("measured again"):
            self.assertGreater(r["was"], 0)
            self.assertEqual(r["now"], r["was"], "its width is measured again after every drawing")

    def test_only_another_page_or_sub_tab_starts_at_its_top(self):
        for _, r in self.each("another page"):
            self.assertGreater(r["was"], 300)
            self.assertEqual((r["now"], r["room"]), (0, ""))

    def test_the_sub_tabs_are_written_only_when_they_change(self):
        for _, r in self.each("sub-tabs stay"):
            self.assertTrue(r, "a tab under the pointer or with the focus is not replaced")

    def test_on_a_laptop_the_three_rows_stop_under_each_other(self):
        r = self.got["laptop"]["the menu"]
        self.assertEqual((r["strip"][0], r["tabs"][0], r["bar"][0]), (0, r["strip"][1], r["tabs"][1]))
        self.assertAlmostEqual(r["bar"][1], r["barH"], delta=1)
        self.assertLessEqual(r["barH"], r["high"] / 4, "the tables keep their room")
        self.assertFalse(r["shows"], "no Menu button beside the menu itself")

    def test_on_a_phone_the_menu_button_stands_beside_the_filters(self):
        r = self.got["phone"]["the menu"]
        self.assertTrue(r["shows"])
        self.assertEqual((r["button"][0], r["bar"][0], r["left"]), (0, 0, r["wide"]))
        self.assertLessEqual(r["barH"], 60)
        self.assertLess(r["wide"], 130)
        self.assertEqual(r["words"], "Menu, now Buying: Sizes")

    def test_in_a_short_window_the_menu_button_stands_over_the_filters(self):
        r = self.got["short window"]["the menu"]
        self.assertTrue(r["shows"])
        self.assertEqual((r["button"][0], r["bar"][0]), (0, r["button"][1]))
        self.assertAlmostEqual(r["bar"][1], r["barH"], delta=1)

    def test_at_the_top_the_page_looks_as_before(self):
        for _, r in self.each("at the top"):
            self.assertEqual((r["shows"], r["left"], r["title"]), (False, 0, 0))

    def test_table_titles_and_a_jump_link_stop_right_under_the_menu(self):
        r = self.got["laptop"]["table titles"]       # a narrow window's titles do not follow (hub_look.css)
        self.assertEqual(r["sticky"], "sticky")
        self.assertAlmostEqual(r["top"], r["barH"], delta=1)
        for _, r in self.each("a jump link"):
            self.assertTrue(r["barH"] <= r["top"] <= r["barH"] + 24, r)

    def test_every_page_is_two_presses_away(self):
        for _, r in self.each("the list of pages"):
            self.assertEqual((r["open"], r["names"], r["focus"], r["kept"], r["shut"]), (True, ["Home", "Sizes", "Speed"], "Sizes", True, True))
            self.assertEqual((r["now"], r["y"], r["shutAgain"]), ("buying speed", 0, True))
            self.assertEqual((r["beside"], r["then"]), (True, "view"), "a press beside the list closes it, and a picked page has the focus")


# The page draws the whole view again on every press. Two drawings of the same view: before and after.
FOCUS = """<!doctype html><meta name="viewport" content="width=device-width"><div id="app"><input id="outside"><div id="top"></div><div id="tabs"></div><div id="ctrls"></div><div id="view"></div></div><script>%(js)s</script><script>
var drawings = %(drawings)s, $ = function (s) { return document.getElementById(s); }, view = $("view"), got = window.__xbt_result = [];
var place = XBHubPlace.make({ view: view, band: $("top"), tabs: $("tabs"), bar: $("ctrls"), root: document.documentElement, pages: function () { return []; }, now: function () { return {}; } });
var says = function (e) { return !e || e === document.body ? "" : e.id || e.tagName.toLowerCase() + " " + Array.from(e.attributes).filter(function (a) { return a.name.indexOf("data-") === 0; }).map(function (a) { return a.name + "=" + a.value; }).join(" ") + " #" + Array.from(view.querySelectorAll(e.tagName)).indexOf(e); };
drawings.forEach(function (d) {
  view.innerHTML = d.before;
  var e = d.at === "#outside" ? $("outside") : view.querySelectorAll(d.at)[d.nth || 0];
  e.focus();
  var was = says(document.activeElement);
  place.hold(function () { view.innerHTML = d.after; });
  got.push({ was: was, now: says(document.activeElement) });
});
window.__xbt_done = true;
</script>"""


class FocusStaysOnTheRow(unittest.TestCase):
    """#520 row 129: whoever works with the keyboard stays where they were when the view is drawn again."""

    @classmethod
    def setUpClass(cls):
        fx = MadeUp()
        order = next(o for o in fx.run({"fn": "orders"})[0] if o["number"] == "PART-RETURN")
        place, item = order["i"], order["figures"]["lines"][0]["code"]
        items = lambda **sel: {"fn": "html", "month": "2026-10", "channel": "Shopee", "sel": dict(sel, tab="items")}  # noqa: E731
        shut, opened, deeper = fx.run(items(), items(open=item), items(open=item, order=place), all_=["ord|" + item])     # every order of the item listed
        two = "".join('<table><tbody><tr data-openp="p%d" tabindex="0"><td>x</td></tr><tr data-order="7" tabindex="0"><td>o</td></tr></tbody></table>' % n for n in (1, 2))
        cls.jobs = {
            "an item is opened": (shut, opened, '[data-openi="%s"]' % item, 0), "an item is closed": (opened, shut, '[data-openi="%s"]' % item, 0),
            "an order inside it is opened": (opened, deeper, '[data-order="%d"]' % place, 0), "a column title sorts": (shut, shut, 'th[data-key="units"]', 0),
            "the same order stands under two products": (two, two, '[data-order="7"]', 1), "the row is gone": (shut, "<p>Nothing</p>", '[data-openi="%s"]' % item, 0), "the focus is elsewhere": (shut, opened, "#outside", 0),
        }
        drawings = json.dumps([{"before": b, "after": a, "at": at, "nth": n} for b, a, at, n in cls.jobs.values()]).replace("</", "<\\/")
        page = FOCUS % {"js": read("hub", "hub_place.js"), "drawings": drawings}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            got = run_chrome(page, tmp, [("computer", 1280, 700)], "focus")
        assert got[0]["result"] and len(got[0]["result"]) == len(cls.jobs), got
        cls.got = dict(zip(cls.jobs, got[0]["result"]))

    def test_the_focus_stays(self):
        for what, r in self.got.items():
            with self.subTest(what):
                self.assertNotEqual(r["was"], "")
                if what == "the row is gone":
                    self.assertEqual(r["now"], "", "nothing else gets it")
                elif what == "an item is opened" or what == "an item is closed" or what.startswith("an order"):
                    self.assertEqual(r["now"].split(" #")[0], r["was"].split(" #")[0])
                else:
                    self.assertEqual(r["now"], r["was"])


if __name__ == "__main__":
    unittest.main()
