"""Offline tests for the reader's place and the menu that follows the scroll (dashboards/hub/hub_place.js and .css, #292 rows
163 and 164): the rules with Node, and a page that really scrolls with headless Chrome, at a laptop's size, on a phone and in
a short window. Made-up rows only; no network. A missing Node or Chrome fails the tests."""

import base64
import contextlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from tests import test_hub_buying
from tests.test_hub_brands import MadeUp
from tests.test_xb_dash_top import find_chrome, run_chrome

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

    def test_how_much_of_a_heading_follows(self):
        # height, menu, the heading: as it is, in one row; the column titles
        self.assertEqual(rule("headKind", 650, 124, [60, 40], 36), "")
        self.assertEqual(rule("headKind", 420, 90, [90, 40], 36), "one", "title and buttons share a row")
        self.assertEqual(rule("headKind", 340, 100, [60, 40], 36), "none", "then only the column titles follow")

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
job("shown only when hidden", async function () { await to(scrollY + at("#seasons") - 300); var y = scrollY; place.show($("seasons"), true); var r = { was: y, now: scrollY }; await to(0); $("view").insertAdjacentHTML("beforeend", '<div style="height: 1500px"></div><p id="far">Far</p><div style="height: 1500px"></div>'); place.show($("far"), true); await frame(); r.far = at("#far"); r.under = Array.from(document.querySelectorAll(".hub-head.on")).reduce(function (m, h) { return Math.max(m, h.getBoundingClientRect().bottom); }, parseFloat(root.style.getPropertyValue("--bar-h"))); return r; });
job("an answer to a press", async function () {
  $("view").innerHTML = '<section class="panel"><div id="long" style="height: 3000px">List</div><div class="hub-said" role="status"></div></section><p id="under">Under</p>'; await to(700);
  var r = { was: at("#long"), under: at("#under"), high: innerHeight }; document.querySelector(".hub-said").innerHTML = '<p class="banner ok">Saved</p>'; var q = document.querySelector(".hub-said p").getBoundingClientRect(); r.now = at("#long"); r.top = q.top; r.bottom = q.bottom;
  // The pressed button is at the window's end itself, in a page that draws itself again with the answer.
  var draw = function (said) { $("view").innerHTML = '<section class="panel"><div style="height: 1800px">List</div><button type="button" class="btn" data-copy="1">Copy</button><div style="height: 1800px">List</div><div class="hub-said" role="status">' + (said ? '<p class="banner ok">Copied</p>' : "") + "</div></section>"; };
  draw(false); await frame(); var b = $("view").querySelector("[data-copy]"); await to(scrollY + b.getBoundingClientRect().bottom - innerHeight + 4); var y = scrollY; b.addEventListener("click", function () { draw(true); }); b.click(); await frame();
  var u = $("view").querySelector("[data-copy]").getBoundingClientRect(), v = $("view").querySelector(".banner"), w = v.getBoundingClientRect(); r.over = [u.top - w.bottom, scrollY - y, w.top > 0]; await to(y + 300); r.again = v.getBoundingClientRect().bottom - innerHeight; return r;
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
  fb.style.height = "50px"; r.menu = [root.classList.contains("hub-rows") ? "rows" : "button"]; place.look(); r.menu.push(root.classList.contains("hub-rows") ? "rows" : "button"); await to(400); r.one = seen(); pick.addEventListener("click", grow); pick.click(); await frame(); r.in_use = seen();
  pick.removeEventListener("click", grow); fb.style.height = "50px"; place.look(); $("view").querySelector("tr[data-row]").click(); grow(); await frame(); r.not_in_use = seen();
  await to(0); $("pick").click(); place.hold(draw); await frame(); r.at_the_top = [seen(), document.querySelector(".hub-menu-f").getAttribute("aria-expanded")]; await to(400); r.after_it = seen();
  // By the keyboard only: the arrow key opened the list, so no press was heard. The list closes and gives the focus back before the page is drawn.
  $("view").querySelector("tr[data-row]").click(); fb.style.height = "50px"; place.look(); await to(450); fb.insertAdjacentHTML("beforeend", '<div class="fb-panel" tabindex="0"></div>'); var list = fb.lastChild; list.focus({ preventScroll: true });
  list.addEventListener("keydown", function () { list.remove(); pick.focus({ preventScroll: true }); grow(); }); list.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); await frame(); r.by_key = [at("#ctrls") >= 0 && seen(), who()]; return r;
});
// Picked in the filters, then scrolled away: the page is drawn again, or the window gets another size.
job("a pick, then away", async function () {
  var fb = document.querySelector(".fb"), more = document.querySelector(".hub-menu-f"), seen = function () { return $("ctrls").getBoundingClientRect().bottom > 0; };
  var pick = async function (y) { await to(y); $("pick").focus({ preventScroll: true }); $("pick").click(); place.hold(draw); await frame(); }, resize = async function () { window.dispatchEvent(new Event("resize")); await frame(); await frame(); };
  var away = async function () { await to(700); var r = [seen()]; place.look(); r.push(seen()); place.hold(draw); await frame(); r.push(seen()); await resize(); r.push(seen()); return r; };
  var r = {}; await pick(0); r.top = await away();
  await to(0); await pick(at("#ctrls") - 40); r.under_the_menu = [at("#ctrls") > 0, document.querySelector(".hub-menu-at").classList.contains("on")].concat(await away());      // the tabs have just left, the filters have not
  await to(0); await to(700); r.offered = more.getClientRects().length > 0;
  if (r.offered) { if (!seen()) more.click(); await frame(); r.pressed = [seen(), who()]; await pick(scrollY); await resize(); r.stays = seen(); await to(0); r.after_filters = await away(); }
  await to(0); fb.style.height = "50px"; place.look(); await pick(500); await to(800); r.one_row = seen(); fb.style.height = ""; await resize(); r.narrower = seen();
  // The caret is in the search box: a screen keyboard makes the window lower, and the page may scroll a little for it.
  fb.style.height = "50px"; place.look(); fb.insertAdjacentHTML("beforeend", '<input class="fb-q">'); var q = fb.lastChild; q.focus({ preventScroll: true }); q.dispatchEvent(new Event("input", { bubbles: true })); await to(830); fb.style.height = ""; await resize(); r.typing = [seen(), document.activeElement === q]; q.remove(); return r;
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
        sizes = (("laptop", 1280, 650), ("phone", 375, 812), ("short window", 1024, 360), ("half a screen", 700, 480), ("higher", 700, 560))      # higher: one row of filters stands under the tabs, three bring the Menu button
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
            self.assertTrue(r["under"] <= r["far"] <= r["under"] + 24, r)

    def test_the_answer_to_a_press_shows_at_the_windows_end_and_moves_nothing_above_it(self):
        for _, r in self.each("an answer to a press"):
            self.assertEqual(r["now"], r["was"])
            self.assertGreater(r["under"], r["high"], "the end of the list is out of sight")
            self.assertTrue(r["high"] / 2 < r["top"] < r["bottom"] <= r["high"] + 1, r)
            self.assertTrue(0 <= r["over"][0] <= 12, "right over the pressed button when that is there: %s" % r["over"])
            self.assertEqual(r["over"][1:], [0, True])
            self.assertLessEqual(abs(r["again"]), 1, "at the window's end again when the button is elsewhere")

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
        for where in ("half a screen", "higher"):
            r = self.got[where]["a pick gives the filters a second row"]
            self.assertEqual(r, {"one": True, "in_use": True, "not_in_use": False, "at_the_top": [True, "false"], "after_it": False, "by_key": [True, "pick"], "menu": ["button", "button" if where == "half a screen" else "rows"]}, where)

    def test_after_a_pick_the_filters_stay_away_until_they_are_asked_for(self):
        for where in ("half a screen", "higher"):
            r = self.got[where]["a pick, then away"]
            gone = [False] * 4      # scrolled away, looked at again, drawn again, another size of the window
            self.assertEqual(r["top"], gone, "nobody pressed Filters")
            self.assertEqual(r["under_the_menu"], [True, True] + gone, "picked where the filters still stood in their own place")
            self.assertEqual((r["offered"], r["pressed"], r["stays"]), (True, [True, "pick"], True), "a press on Filters brings them, for more than one pick")
            self.assertEqual(r["after_filters"], gone, "back at the top they are in their own place again")
            self.assertEqual((r["one_row"], r["narrower"]), (True, False), "one row follows; when the window gets too narrow for that it leaves")
            self.assertEqual(r["typing"], [True, True], "but never from under who is typing in it")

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


# Sections as the Hub draws them: a title, the line under it, its buttons and its table. Made-up rows. The page is drawn again on every press.
HEADS = """<!doctype html><meta name="viewport" content="width=device-width"><style>:root { --bg: rgb(246, 245, 238); --surface: rgb(255, 255, 255); --ink: rgb(0, 0, 0); --navy: rgb(10, 20, 60); --on-navy: rgb(255, 255, 255); --line: rgb(200, 200, 200); }
%(css)s body { margin: 0; } .fb { height: 50px; } h1, h2, h3, p { margin: 0; } section.panel { padding: 16px; display: grid; gap: 12px; min-width: 0; background: var(--surface); } .split { display: grid; gap: 12px; } .sr-wide td { min-width: 190px; } .cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%%, 320px), 1fr)); gap: 14px; } #seasons th { padding: 7px 2px 7px 31px; text-align: right; font-size: 15px; } .rows-short tr.older { display: none; }</style>
<div class="wrap" id="app"><div id="top"><div class="xbt-band"><div style="height: 60px">Title</div><nav class="xbt-tabs"><button class="xbt-tab">Page</button></nav></div></div>
<div id="tabs"></div><div id="ctrls" class="fb-host"><div class="fb">Filters</div></div><main id="view" class="stack" tabindex="-1"></main></div>
<script>window.requestAnimationFrame = function (f) { return setTimeout(function () { f(performance.now()); }, 16); };</script>
<script>%(js)s</script><script>
var $ = function (s) { return document.getElementById(s); }, root = document.documentElement, S, pressed = [];
var FRESH = { all: true, by: "size", open: "", typed: "", more: false, before: false, many: "", wide: false, other: false, orders: false, fold: true, byname: "By order", gone: false, arrow: "", history: "", side: true, tail: false };
var rows = function (name, n, cells) { return Array.from({ length: n }, function (_, k) { var i = S.many === "sort3" ? n - 1 - k : k; return '<tr data-row="' + name + i + '" tabindex="0"><td>' + name + " " + i + "</td>" + (S.wide ? '<td class="n">1<br>and one line more</td>' : '<td class="n">1</td>').repeat(cells || 2) + "</tr>" + (S.open === name + i ? '<tr class="opened"><td colspan="3"><div class="inrow"><h3>Inside</h3><div class="scroll"><table class="in"><thead><tr><th>Order</th></tr></thead><tbody>' + "<tr><td>o</td></tr>".repeat(30) + "</tbody></table></div></div></td></tr>" : ""); }).join(""); };
var table = function (id, name, n, cells, cls) { return '<div class="scroll"><table id="' + id + '" class="' + (cls || "") + '"><thead><tr' + (S.tall ? ' style="height: 70px"' : "") + '><th data-key="a" data-mean="What it is" tabindex="0">' + name + "</th>" + Array.from({ length: cells || 2 }, function (_, i) { return '<th class="n" data-key="k' + i + '" tabindex="0">Column ' + i + "</th>"; }).join("") + "</tr></thead><tbody>" + rows(name, n, cells) + "</tbody></table></div>"; };
var bar = function (title, line, buttons) { return '<div class="tbar">' + (title ? "<div><h3>" + title + "</h3>" + (line ? '<p class="say">' + line + "</p>" : "") + "</div>" : "<span></span>") + '<div class="tbar-r">' + buttons + "</div></div>"; };
var button = function (what, words, on) { return '<button type="button" class="linkbtn" data-do="' + what + '"' + (on === undefined ? "" : ' aria-pressed="' + on + '"') + ">" + words + "</button>"; };
function drawView() {
  $("view").innerHTML = '<section class="panel"><div class="panel-head"><div><h2 id="first">Sizes</h2><span class="small muted">What sold</span></div></div><p>Words</p><a href="#x" data-jump>Go to the styles</a><input id="box" value="' + S.typed + '"><div style="height: 500px">Bars</div>' + (S.before ? '<div class="split"><h3>One more</h3><p>Words</p></div>' : "") +
    '<div class="split">' + bar(S.other ? "Newest styles" : "Styles that sold", "The styles behind these units, most sold first, with every word of a line that is longer than a phone.", button("all", S.all ? "Show top 20" : "Show all 100 styles") + (S.many ? ["Most units first", "Most sales first", "Newest styles first", "By category"].map(function (w, i) { return button("sort" + i, w, S.many === "sort" + i); }).join("") + button("more", S.wide ? "Fewer columns in the table" : "More columns") : "") + button("xl", "Export to Excel")) + table("styles", "Style", S.all ? 100 : 20, 2, "pin1") + '<p>Under the table</p><div class="seg"><button>Under it</button></div></div>' +
    '<div class="split">' + bar("Season by season", "One season per line.", '<div class="seg">' + button("size", "Sizes", S.by === "size") + button("colour", "Colours", S.by === "colour") + "</div>" + button("xl2", "Export to Excel") + (S.many ? button("tall", S.wide ? "Hide the count" : "Show the count") : "") + "<button hidden>Not now</button>") + table("seasons", "Season", S.few ? 20 : 40, 12, "sr-wide") + "</div>" +
    // A list that hides its rows and does not remove them, with a total at its end; and one place for several tables, with a part under them.
    (S.orders ? '<div class="split">' + bar(S.byname, "One order per line.", S.gone ? "" : button("fold", S.fold ? "Show all 345 rows" : "Show fewer")) + '<div class="' + (S.fold ? "scroll rows-short" : "scroll") + '">' + table("orders", "Order", 345).replace('<div class="scroll">', "").replace(/<tr (data-row="Order(\\d+)")/g, function (_, a, i) { return "<tr " + a + (i >= 20 ? ' class="older"' : ""); }).replace("</tbody>", '<tr data-row="total"><td>Total</td><td class="n">345</td><td class="n">345</td></tr></tbody>') + "</div>" : "") +
    (S.history ? '<div class="split">' + bar("History", "", '<div class="seg">' + button("category", "By category", S.history === "Category") + button("brand", "By brand", S.history === "Brand") + "</div>" + button("big", "Biggest first")) + table("history", S.history, 30, 12, "sr-wide").replace(S.history + "</th>", S.history + S.arrow + "</th>") + (S.tail ? '<div style="height: 1500px">How this is worked out</div>' : "") + '<details class="more"' + (S.side ? " open" : "") + "><summary>Side by side</summary>" + table("side", "Year", 30) + "</details></div>" : "") +
    (S.chart ? '<div class="split" id="chart">' + bar("Against target", "", '<div class="seg">' + button("aschart", "Chart", true) + "</div>") + table("behind", "Behind", 12).replace('class="scroll"', 'class="scroll xbc-away"') + '<div style="height: 1500px">Bars</div></div>' : "") +
    '<div class="split"><h3>Short</h3><p>One line</p></div>' +
    '<div class="split"><h3>Two tables</h3>' + bar("", "", button("one", "Export one")) + table("one", "One", 30) + bar("", "", button("two", "Export two")) + table("two", "Two", 30) + "</div>" +
    '<details class="more"' + (S.more ? " open" : "") + "><summary>Fee lines</summary>" + table("fees", "Fee", 30) + '<div class="cols"><div><h3>Fees</h3>' + table("near", "Near", 20) + "</div><div><h3>Vouchers</h3>" + table("far", "Far", 40) + "</div></div></details></section>" +
    '<div class="xb-stack"><div><h3>Left</h3><div style="height: 900px">L</div></div><div><h3>Right</h3><div style="height: 900px">R</div></div></div><div style="height: 1500px">End</div>';
}
var FIT = XBHubFit.watch({ view: $("view") });
var place = XBHubPlace.make({ view: $("view"), band: $("top"), tabs: $("tabs"), bar: $("ctrls"), root: root, settle: FIT, pages: function () { return []; }, now: function () { return {}; }, onPick: function () {} });
// Export to Excel, as the page does it: the answer comes later, and is written as a line into the button's own toolbar.
var ANSWER = ["", ""], write = function (b) { Promise.resolve().then(function () { var bar = b.closest(".tbar"), m = bar.querySelector("[data-xmsg]"); if (!m) { m = document.createElement("span"); m.className = "small muted"; m.style.flexBasis = "100%%"; m.setAttribute("role", "status"); m.setAttribute("data-xmsg", ""); if (ANSWER[1]) m.setAttribute("data-level", ANSWER[1]); bar.appendChild(m); } m.textContent = ANSWER[0]; }); };
// The clock of the page: what waits for seconds comes when the test says so.
var late = [], ahead = 0, soon = window.setTimeout, now = Date.now; window.setTimeout = function (f, ms) { return ms > 5000 ? late.push(f) : soon(f, ms); }; Date.now = function () { return now() + ahead; };
var ACTS = { big: function () { S.arrow = " \u2193"; }, fold: function () { S.fold = !S.fold; }, category: function () { S.history = "Category"; S.side = false; }, brand: function () { S.history = "Brand"; S.side = false; }, tall: function () { S.wide = !S.wide; }, more: function () { S.wide = !S.wide; }, sort0: function () { S.many = "sort0"; }, sort1: function () { S.many = "sort1"; }, sort2: function () { S.many = "sort2"; }, sort3: function () { S.many = "sort3"; }, all: function () { S.all = !S.all; }, size: function () { S.by = "size"; }, colour: function () { S.by = "colour"; } };
$("view").addEventListener("click", function (e) {
  if (e.target.closest("[data-jump]")) { e.preventDefault(); place.show(document.querySelector(".tbar h3")); return; }
  var b = e.target.closest("[data-do]"), t = e.target.closest("th[data-key]"); if (!b && !t) return;
  if (b && b.getAttribute("data-do") === "xl") { pressed.push("xl"); write(b); return; }
  pressed.push(b ? b.getAttribute("data-do") : t.closest("table").id + " " + t.getAttribute("data-key")); if (b && ACTS[pressed[pressed.length - 1]]) ACTS[pressed[pressed.length - 1]](); place.hold(drawView);
});
$("view").addEventListener("change", function (e) { S.typed = e.target.value; place.after(drawView); });
var lastY = 0, frame = function () { return new Promise(function (r) { requestAnimationFrame(function () { if (scrollY !== lastY) { lastY = scrollY; window.dispatchEvent(new Event("scroll")); } setTimeout(r, 0); }); }); };
var el = function (e) { return typeof e === "string" ? document.querySelector(e) : e; }, box = function (e) { return el(e).getBoundingClientRect(); }, top_ = function (e) { return Math.round(box(e).top); };
var menuH = function () { return parseFloat(root.style.getPropertyValue("--bar-h")); };
var to = async function (y) { window.scrollTo(0, y); for (var i = 0; i < 4; i++) await frame(); };
var into = function (e, px) { return to(scrollY + top_(e) - menuH() + px); };        // px of it is behind the menu
// Well into the wide table: past the top of its box where that scrolls by itself, else at its row 10.
var intoWide = function () { var b = el("#seasons").parentNode; return b.scrollHeight > b.clientHeight + 1 ? into(b, 60) : into("[data-row=Season10]", 0); };
var seen = function (s) { return Array.from(document.querySelectorAll(s)).filter(function (e) { return getComputedStyle(e).visibility === "visible" && e.getClientRects().length && e.getBoundingClientRect().bottom > menuH() + 1; }); };
// What follows: the headings on the screen, each with its words, and where the column titles stand.
var heads = function () { return seen(".hub-head").map(function (h) { var l = h.querySelector(".hub-head-t span"); return { title: h.querySelector("b").textContent, line: l && l.getClientRects().length ? l.textContent : "", buttons: Array.from(h.querySelectorAll("button")).map(function (b) { return b.textContent + (b.getAttribute("aria-pressed") === "true" ? "*" : ""); }), top: top_(h), bottom: Math.round(box(h).bottom), high: h.offsetHeight, cut: Array.from(h.querySelectorAll("b, .hub-head-b")).filter(function (x) { return x.scrollWidth > x.clientWidth + 1; }).length }; }); };
var titlesOf = function (id) { var own = el("#" + id).tHead, c = seen(".hub-cols").filter(function (x) { return x.textContent.indexOf(own.rows[0].cells[0].textContent) === 0; })[0]; return c ? { copy: true, top: top_(c), bottom: Math.round(box(c).bottom), cells: Array.from(c.querySelectorAll("th")) } : { copy: false, top: top_(own.rows[0].cells[0]), bottom: Math.round(box(own.rows[0].cells[0]).bottom), cells: Array.from(own.rows[0].cells) }; };
var tap = async function (b) { ["mousedown", "mouseup"].forEach(function (n) { b.dispatchEvent(new MouseEvent(n, { bubbles: true, cancelable: true })); }); b.click(); for (var i = 0; i < 4; i++) await frame(); };
// Every button with these words that a reader can press now, in the page or in the heading that follows.
var onScreen = function (words) { return Array.from(document.querySelectorAll("#app button, #top button")).filter(function (b) { var q = box(b), at = b.textContent === words && getComputedStyle(b).visibility === "visible" && q.height ? document.elementFromPoint(q.left + q.width / 2, q.top + q.height / 2) : null; return at && b.contains(at); }); };
var inHead = function (words) { return seen(".hub-head button").filter(function (b) { return b.textContent === words; })[0]; };
var shot = function (id) { var t = titlesOf(id); return { menu: menuH(), high: innerHeight, heads: heads(), titles: { copy: t.copy, top: t.top, bottom: t.bottom } }; };
var faults = 0; window.addEventListener("error", function () { faults++; });
var got = window.__xbt_result = {}, jobs = [], job = function (name, f) { jobs.push([name, f]); };
job("at the top", async function () { return heads(); });
job("in a table", async function () { await into("[data-row=Style20]", 0); var t = titlesOf("styles"), b = inHead("Export to Excel"); place.look(); return Object.assign(shot("styles"), { kept: b.isConnected, takes: !b.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true })), left: Math.round(box(t.cells[1]).left - box("[data-row=Style30] td:nth-child(2)").left), hides: document.querySelector(".hub-head").closest("[aria-hidden=true]") !== null, reach: Array.from(document.querySelectorAll(".hub-heads button, .hub-heads [tabindex]")).filter(function (b) { return b.tabIndex >= 0; }).length, ids: document.querySelectorAll(".hub-heads [id]").length }); });
job("the title goes", async function () { var h = el(".tbar h3"), r = {}; await into(h, -20); r.before = heads().map(function (x) { return x.title; }); await into(h, 2); r.after = heads().map(function (x) { return x.title; }); var a = seen(".hub-head").filter(function (x) { return x.textContent.indexOf("Styles") === 0; })[0]; r.moved = Math.abs(top_(a.querySelector("b")) - top_(h)); return r; });
job("the next section", async function () { await intoWide(); return shot("seasons"); });
job("show all", async function () { S.all = false; drawView(); await frame(); await into("[data-row=Style8]", 0); var y = scrollY, was = top_("[data-row=Style15]"); await tap(inHead("Show all 100 styles")); return { pressed: pressed, y: scrollY - y, moved: top_("[data-row=Style15]") - was, rows: el("#styles").tBodies[0].rows.length, buttons: heads()[0].buttons }; });
job("show fewer", async function () { await into("[data-row=Style80]", 0); await tap(inHead("Show top 20")); return { rows: el("#styles").tBodies[0].rows.length, under: top_(".tbar h3") - menuH() }; });
job("one press shows the other side", async function () { await intoWide(); var y = scrollY; await tap(inHead("Colours")); return { y: scrollY - y, pressed: pressed, buttons: heads()[0].buttons }; });
job("a box in use", async function () { $("box").focus({ preventScroll: true }); $("box").value = "7"; $("box").addEventListener("blur", function () { if ($("box") === this) this.dispatchEvent(new Event("change", { bubbles: true })); }); await intoWide(); var y = scrollY; await tap(inHead("Colours")); return { y: scrollY - y, pressed: pressed, typed: S.typed, buttons: heads()[0].buttons }; });
job("a wide table", async function () {
  await intoWide(); var b = el("#seasons").parentNode;
  b.scrollLeft = 333; b.dispatchEvent(new Event("scroll")); await frame(); await frame();
  var t = titlesOf("seasons"), r = Object.assign({ wide: b.classList.contains("wide") }, shot("seasons")); r.boxH = Math.round(box(b).height); var wordsOf = function (e) { var g = document.createRange(); g.selectNodeContents(e); return g.getBoundingClientRect(); };
  r.apart = Math.max.apply(null, t.cells.map(function (c, i) { var a = wordsOf(c), o = wordsOf(el("#seasons").tHead.rows[0].cells[i]); return Math.max(Math.abs(a.left - o.left), Math.abs(a.right - o.right)); }));
  var y = scrollY; await tap(t.cells[4]); r.pressed = pressed.slice(); r.y = scrollY - y; r.left = el("#seasons").parentNode.scrollLeft; r.hint = t.cells[0].title; place.hold(drawView); r.at_once = titlesOf("seasons").copy;
  r.ends = []; r.over = 0; for (var px = 100; px >= 0; px -= 10) { await to(scrollY + box(el("#seasons").parentNode).bottom - menuH() - px); var e = titlesOf("seasons"); if (e.copy) r.ends.push(e.bottom - Math.round(box(el("#seasons").parentNode).bottom));
    for (var h of document.querySelectorAll(".hub-head.on")) for (var part of h.querySelectorAll("b, button")) { var q = box(part), at = document.elementFromPoint(q.left + 4, q.top + q.height / 2); if (q.height && q.top > menuH() && at && at.closest(".hub-cols")) r.over++; } } return r;
});
job("an opened row", async function () { S.open = "Style30"; drawView(); await frame(); await into(".inrow", 200); return shot("styles"); });
job("a short section", async function () { var all = Array.from(document.querySelectorAll("h3")), h = all.filter(function (x) { return x.textContent === "Short"; })[0], n = all.filter(function (x) { return x.textContent === "Two tables"; })[0]; await into(h, 30); return { heads: heads(), next: top_(n), menu: menuH() }; });
job("a chart with its table behind it", async function () { S.chart = true; drawView(); await frame(); await into("#chart", 300); return { heads: heads().map(function (h) { return [h.title, h.buttons]; }), titles: Array.from(document.querySelectorAll(".hub-cols")).filter(function (c) { return c.textContent.indexOf("Behind") >= 0; }).length }; });
job("two tables", async function () { await into("[data-row=One10]", 0); var a = heads()[0]; await into("[data-row=Two10]", 0); var b = heads()[0]; return { one: [a.title, a.buttons], two: [b.title, b.buttons], titles: titlesOf("two").top - b.bottom }; });
job("no button stands twice", async function () { var h = el(".tbar h3"), r = []; for (var px = -80; px <= 160; px += 10) { await into(h, px); r.push([onScreen("Export to Excel").length, onScreen("Export to Excel").filter(function (b) { return b.closest(".hub-head"); }).length]); } return r; });
job("the end of a section", async function () { var r = [], end = el("#two").closest(".split"); for (var px = 160; px >= 0; px -= 8) { await to(scrollY + box(end).bottom - menuH() - px); r.push(heads().filter(function (h) { return h.title === "Two tables"; }).every(function (h) { return h.bottom <= box(end).bottom + 1; })); } return r; });
job("a part that is open", async function () { await into("details.more", 100); var shut = Array.from(document.querySelectorAll(".hub-head b")).map(function (b) { return b.textContent; }); S.more = true; drawView(); await frame(); await into("[data-row=Fee10]", 0); return { shut: shut, open: heads()[0].title }; });
// A phone moves the reader when the page gets wider than its screen, if only for a moment.
job("a part is opened", async function () { var r = []; for (var px of [-60, -200, -380]) { await into("details.more", px); var s = el("details.more > summary"), was = [scrollY, top_(s)]; s.click(); for (var i = 0; i < 4; i++) await frame(); r.push([scrollY - was[0], top_(s) - was[1]]); s.click(); for (i = 0; i < 4; i++) await frame(); r.push([scrollY - was[0], top_(s) - was[1]]); } var w = root.scrollWidth, d = document.createElement("div"); d.style.cssText = "position: absolute; width: 5000px; height: 9px"; el(".hub-heads-at").appendChild(d); r.push(root.scrollWidth - w); d.remove(); return r; });
job("nothing is left over", async function () { var n = function () { return [document.querySelectorAll(".hub-head").length, document.querySelectorAll(".hub-cols").length]; }, was = n(), r = []; for (var k of ["more", "before"]) { S[k] = true; place.hold(drawView); await frame(); r.push(n()[0] > was[0]); S[k] = false; place.hold(drawView); await frame(); r.push(String(n()) === String(was)); } return r; });
job("under each other", async function () { await into(".xb-stack", 300); return { heads: heads().map(function (h) { return h.title; }), left: seen(".hub-head").map(function (h) { return Math.round(box(h).left); }), own: Array.from(document.querySelectorAll(".xb-stack > div")).map(function (d) { return Math.round(box(d).left); }) }; });
job("side by side in a part", async function () { S.more = true; drawView(); await frame(); await into("[data-row=Far5]", 0); return { heads: heads().map(function (h) { return h.title; }), near: titlesOf("near").top - heads()[0].bottom }; });
job("the keyboard", async function () {
  await into("[data-row=Style20]", -3); var row = el("[data-row=Style20]"); row.focus({ preventScroll: true }); for (var i = 0; i < 4; i++) await frame(); var r = { seen: row.matches(":focus-visible"), row: top_(row) - titlesOf("styles").bottom };
  await into(".tbar .linkbtn", 10); var b = el(".tbar .linkbtn"); b.focus({ preventScroll: true }); for (i = 0; i < 4; i++) await frame(); r.button = top_(b) - Math.max.apply(null, [menuH()].concat(heads().map(function (h) { return h.bottom; })));
  // An answer that stays at the window's end hides nothing that gets the focus.
  await into("[data-row=Style20]", 0); ANSWER = ["This app cannot save files.", ""]; await tap(inHead("Export to Excel")); var edge = Math.round(box(".hub-line .banner").top), hid = Array.from(el("#styles").tBodies[0].rows).filter(function (x) { return box(x).bottom > edge + 5; })[0]; hid.focus({ preventScroll: true }); for (i = 0; i < 4; i++) await frame(); r.end = edge - Math.round(box(hid).bottom); tap(el("h2")); return r;
});
// Where the reader can read these words now: "" nowhere, else how far they end above the window's end.
var readable = function (words) { var e = Array.from(document.querySelectorAll("#app *")).filter(function (x) { return x.textContent === words && !x.closest("[aria-hidden=true]"); }).pop(), q = e && box(e), at = q && document.elementFromPoint(q.left + 20, q.top + q.height / 2); return at && e.contains(at) && q.top >= menuH() && q.bottom <= innerHeight ? Math.round(innerHeight - q.bottom) : ""; };
job("an answer in the toolbar", async function () {
  var r = [], GOOD = ["Saved: Styles that sold.xlsx", "ok"], BAD = ["This app cannot save files. Open the page in a browser or on a computer to export. Reference: TEST-0000.", ""];
  for (var answer of [GOOD, BAD]) for (var follows of [true, false]) {
    S = Object.assign({}, FRESH); place.open(drawView); await frame(); ANSWER = answer;
    await (follows ? into("[data-row=Style20]", 0) : into(".tbar h3", -30));
    var row = follows ? "[data-row=Style24]" : "[data-row=Style1]", y = top_(row), one = { good: answer === GOOD, follows: follows, moved: [] }, step = function () { one.moved.push(top_(row) - y); };
    await tap(follows ? inHead("Export to Excel") : el("[data-do=xl]")); step(); one.first = readable(answer[0]); one.left = $("view").textContent.indexOf(answer[0]) >= 0;
    place.hold(drawView); await frame(); step(); one.drawn = readable(answer[0]);
    await tap(el(row)); step(); one.next = readable(answer[0]); if (!one.next && !one.good) { await tap(follows ? inHead("Export to Excel") : el("[data-do=xl]")); await tap(el("#app > .hub-line .banner")); }
    ahead += 13000; late.splice(0).forEach(function (f) { f(); }); await frame(); step(); one.later = readable(answer[0]);
    var other = el(row); y = top_(row); await tap(other); step(); one.pressed = readable(answer[0]);
    ANSWER = ["", ""]; await tap(follows ? inHead("Export to Excel") : el("[data-do=xl]")); step(); one.told = el(".hub-line").getAttribute("role"); one.none = document.querySelectorAll("#app > .hub-line .banner").length; r.push(one);
  }
  return r;
});
job("rows that get higher", async function () {
  S.many = "sort0"; drawView(); await frame(); var r = {};
  // The first whole row under the heading: the one that is read.
  var first = function (id) { var under = titlesOf(id).bottom - 1; return "#" + id + " [data-row=" + Array.from(el("#" + id).tBodies[0].rows).filter(function (x) { return top_(x) >= under; })[0].getAttribute("data-row") + "]"; };
  await into("[data-row=Style60]", 0); var name = first("styles"), y = top_(name); await tap(inHead("More columns")); r.up = top_(name) - y; name = first("styles"); y = top_(name); await tap(inHead("Fewer columns in the table")); r.down = top_(name) - y;
  await intoWide(); var b = el("#seasons").parentNode, own = b.scrollHeight > b.clientHeight + 1; if (own) { b.scrollTop = 500; b.dispatchEvent(new Event("scroll")); await frame(); }
  b.scrollLeft = 120; name = first("seasons"); y = top_(name); await tap(inHead("Show the count")); r.box = top_(name) - y; r.sideways = el("#seasons").parentNode.scrollLeft - 120;
  // At the end of the section, with its last row still in sight: it stays too.
  S.wide = false; drawView(); await frame(); await intoWide(); el("#seasons").parentNode.scrollTop = 9999; await frame(); name = "[data-row=Season39]"; await to(scrollY + top_(name) - titlesOf("seasons").bottom - 1); y = top_(name); await tap(inHead("Colours")); r.end = top_(name) - y;
  // The list gets shorter, and the row that is read is its last one now: it stays, and the start is not shown.
  ACTS.size = function () { S.few = true; }; S.by = "colour"; drawView(); await frame(); b = el("#seasons").parentNode; b.scrollTop = 0; await intoWide(); name = "[data-row=Season19]"; b.scrollTop += top_(name) - titlesOf("seasons").bottom - 1; await frame(); await to(scrollY + top_(name) - titlesOf("seasons").bottom - 1); y = top_(name); r.first = name === first("seasons").slice(9) ? 0 : 99; await tap(inHead("Sizes")); r.shorter = top_(name) - y; S.few = false;
  // At the end of a section without a table: a press that changes nothing moves nothing.
  el(".xb-stack h3").insertAdjacentHTML("afterend", '<div class="seg"><button>Left only</button></div>'); el(".xb-stack > div > div:last-child").style.height = "90px"; await frame(); await into(el(".xb-stack h3"), 20); await to(scrollY + Math.round(box(".xb-stack > div").bottom) - heads()[0].bottom - 4); y = scrollY; await tap(inHead("Left only")); r.last = scrollY - y;
  // The table's own titles in sight, and higher after the press: its rows stay.
  S.wide = false; drawView(); await frame(); await into(".tbar .linkbtn", 24); ACTS.sort2 = function () { S.tall = true; }; y = top_("[data-row=Style0]"); await tap(inHead("Newest styles first")); r.titles = top_("[data-row=Style0]") - y; S.tall = false;
  // Another order: the page stays, and shows what stands there now.
  S.wide = false; drawView(); await frame(); await into("[data-row=Style60]", 0); y = scrollY; await tap(inHead("By category")); r.sorted = scrollY - y; return r;
});
job("a list that hides its rows", async function () {
  var r = {}, title = function () { return Array.from(document.querySelectorAll("h3")).filter(function (x) { return x.textContent.indexOf("By order") === 0; })[0]; };
  // At the first row that goes (the total takes its number), deep in the list, at its last rows, and with only its total left to read. Then: the press also changes the title, or takes the button away, or both.
  for (var at of ["Order20", "Order300", "Order343", "total", "new title", "no button", "neither"]) {
    S.orders = true; S.fold = false; S.byname = "By order"; S.gone = false; drawView(); await frame(); var row = "[data-row=" + (/^(total|Order\\d+)$/.test(at) ? at : "Order300") + "]";
    await into(row, -120); await to(scrollY + top_(row) - titlesOf("orders").bottom - 1);
    ACTS.fold = function () { S.fold = !S.fold; if (at === "new title" || at === "neither") S.byname = "By order, short"; if (at === "no button" || at === "neither") S.gone = true; };
    await tap(inHead("Show fewer")); r[at] = [top_(title()) - menuH(), Array.from(el("#orders").rows).filter(function (x) { return x.getClientRects().length; }).length, box("#orders").bottom > menuH()];
  }
  ACTS.fold = function () { S.fold = !S.fold; }; S.byname = "By order"; S.gone = false;
  // A row that is still there after the press stays where it is.
  S.fold = false; drawView(); await frame(); await into("[data-row=Order5]", 0); var name = "[data-row=" + Array.from(el("#orders").tBodies[0].rows).filter(function (x) { return top_(x) >= titlesOf("orders").bottom - 1; })[0].getAttribute("data-row") + "]", y = top_(name);
  await tap(inHead("Show fewer")); r.stays = top_(name) - y; await tap(inHead("Show all 345 rows")); r.back = top_(name) - y; return r;
});
job("another table under the same title", async function () {
  var r = {}, title = function () { return Array.from(document.querySelectorAll("h3")).filter(function (x) { return x.textContent === "History"; })[0]; };
  // In the table, and at the open part under it: the heading is still there.
  var deep = async function () { S.history = "Category"; S.side = true; drawView(); await frame(); var b = el("#history").parentNode; await into(b, 60); b.scrollTop = 400; await frame(); if (!b.scrollTop) await into("[data-row=Category12]", 0); };
  for (var at of ["table", "part"]) { await deep(); if (at === "part") await to(scrollY + top_("details.more > summary") - heads()[0].bottom - 6); r[at + " heading"] = heads()[0].title; await tap(inHead("By brand")); r[at] = [top_(title()) - menuH(), titlesOf("history").cells[0].textContent, (function () { var g = document.createRange(); g.selectNodeContents(el("[data-row=Brand0] td")); return g.getBoundingClientRect().top >= titlesOf("history").bottom - 1; })()]; }
  // The button of the table that is there already: nothing moves.
  await deep(); var y = scrollY; await tap(inHead("By category")); r.same = scrollY - y; await deep(); y = scrollY; await tap(inHead("Biggest first")); r.sorted = scrollY - y;
  // In the words under the table, far from the section's end: the same button moves nothing there either.
  S.tail = true; S.side = false; drawView(); await frame(); await to(scrollY + box("#history").bottom + 300); r["tail heading"] = heads()[0].title; y = scrollY; await tap(inHead("By category")); r.tail = scrollY - y; return r;
});
job("an answer beside the pressed button", async function () {
  var r = [];
  for (var answer of [["Saved: Styles that sold.xlsx", "ok"], ["This app cannot save files. Open the page in a browser or on a computer to export. Reference: TEST-0000.", ""]]) for (var px of [2, 30]) {
    S = Object.assign({}, FRESH); place.open(drawView); await frame(); ANSWER = answer; var b = el("[data-do=xl]"); await to(scrollY + Math.round(box(b).bottom) - innerHeight + px); var y = scrollY; await tap(b);
    var q = box(b), line = box(".hub-line .banner"), free = function (x, y) { var e = document.elementFromPoint(x, y); return !!e && b.contains(e); }, one = { free: free(q.left + q.width / 2, q.top + q.height / 2) && (line.bottom <= q.top || line.top >= q.bottom), moved: scrollY - y, read: readable(answer[0]) !== "" };
    // The chat button is a tab of 28px at the right edge (hub_look.css); the words end before it.
    var words = document.createRange(); words.selectNodeContents(el(".hub-line .banner")); one.edge = Array.from(words.getClientRects()).every(function (t) { return t.right <= innerWidth - 28; });
    // A press on the answer itself, to copy its reference, does not bring it back over the button.
    if (one.free) { el(".hub-line .banner").click(); await to(y + 1); q = box(b); one.free = free(q.left + q.width / 2, q.top + Math.min(q.height / 2, innerHeight - q.top - 1)); }
    if (px === 30) b.remove(); await to(y + 200); one.after = readable(answer[0]); r.push(one); ANSWER = ["", ""]; await tap(el("h2"));
  }
  return r;
});
job("a swiped row of buttons", async function () {
  S.many = "sort0"; drawView(); await frame(); await into("[data-row=Style20]", 0); var r = [], strip = function () { return seen(".hub-head-b")[0]; };
  var sight = function (b) { var q = box(b), k = box(strip()); return q.left >= k.left - 1 && q.right <= k.right + 1; };
  for (var words of ["By category", "Newest styles first", "More columns", "Fewer columns in the table"]) {
    var b = inHead(words), k = strip(), fits = k.scrollWidth <= k.clientWidth + 1; k.scrollLeft += Math.max(0, box(b).right - box(k).right); await frame(); var left = k.scrollLeft, n = b.getAttribute("data-n");
    await tap(b); var to = strip().querySelector('[data-n="' + n + '"]'); r.push({ fits: fits, sight: sight(to), by: words.indexOf("column") < 0 ? Math.abs(strip().scrollLeft - left) : 0 }); place.look(); await frame(); r.push({ fits: fits, sight: sight(strip().querySelector('[data-n="' + n + '"]')), by: 0 });
  }
  // A button half out at the start of the row, and another section in the same place of the next page.
  k = strip(); b = inHead("Most units first"); k.scrollLeft = 0; k.scrollLeft = box(b).left - box(k).left + 25; await tap(b); r.push({ fits: fits, sight: sight(inHead("Most units first")), by: 0 });
  k = strip(); b = inHead("By category"); k.scrollLeft += Math.max(0, box(b).right - box(k).right); ACTS.sort3 = function () { S.other = true; }; await tap(b); r.push({ fits: fits, sight: sight(inHead("By category")), by: 0 });
  strip().scrollLeft = 60; el(".tbar h3").textContent = "Another page"; place.look(); r.push({ fits: fits, sight: true, by: strip().scrollLeft });
  return r;
});
job("a jump link", async function () { el("[data-jump]").click(); await frame(); await frame(); return { under: top_(".tbar h3") - menuH(), heads: heads().map(function (h) { return h.title; }) }; });
job("the page itself", async function () { var was = $("view").innerHTML.replace(/ style="[^"]*"/g, ""); await into("[data-row=Style20]", 0); return $("view").innerHTML.replace(/ style="[^"]*"/g, "") === was; });
job("paper", async function () { await into("[data-row=Style20]", 0); var text = ""; Array.from(document.styleSheets).forEach(function (t) { Array.from(t.cssRules).forEach(function (m) { if (m.media && m.media.mediaText === "print") Array.from(m.cssRules).forEach(function (x) { text += x.cssText; }); }); }); var st = document.createElement("style"); st.textContent = text; document.head.appendChild(st); try { return [".hub-heads", ".hub-line"].map(function (x) { return getComputedStyle(document.querySelector(x)).display; }).join(" "); } finally { st.remove(); } });
(async function () {
  for (var i = 0; i < jobs.length; i++) {
    S = Object.assign({}, FRESH); pressed = []; place.open(drawView); await frame(); await frame();
    try { got[jobs[i][0]] = await jobs[i][1](); } catch (e) { got[jobs[i][0]] = { error: String(e.stack) }; }
  }
  got.faults = faults; window.__xbt_done = true;
})();
</script>"""


def heads_page():
    css = "".join(read(*p) for p in (("shared", "xb_dash_top.css"), ("shared", "xb_look.css"), ("shared", "xb_charts.css"), ("hub", "hub_look.css"), ("hub", "hub_place.css")))
    return HEADS % {"css": css, "js": read("hub", "hub_fit.js") + read("hub", "hub_place.js")}


class Hand:
    """A real mouse and wheel in headless Chrome, through its own debugging port on this computer (a WebSocket, by hand: no package)."""

    def __init__(self, page, width, height):
        with contextlib.ExitStack() as stack:
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
            (tmp / "page.html").write_text(page, encoding="utf-8")
            cmd = [find_chrome(), *(["--no-sandbox"] if sys.platform.startswith("linux") else []), "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars", "--disable-extensions",
                   "--remote-debugging-port=0", "--user-data-dir=" + str(tmp / "profile"), "about:blank"]
            chrome = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            stack.callback(chrome.wait, 30)
            stack.callback(chrome.kill)
            port = self.until(lambda: (tmp / "profile" / "DevToolsActivePort").read_text().split()[0])
            tab = self.until(lambda: next(t for t in json.load(urllib.request.urlopen("http://127.0.0.1:%s/json" % port, timeout=10)) if t["type"] == "page"))
            self.wire = stack.enter_context(socket.create_connection(("127.0.0.1", int(port)), 60))
            self.wire.sendall(("GET /devtools/page/%s HTTP/1.1\r\nHost: 127.0.0.1:%s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (tab["id"], port, base64.b64encode(os.urandom(16)).decode())).encode())
            self.pipe = stack.enter_context(self.wire.makefile("rb"))
            while self.pipe.readline().strip():
                pass
            self.last, self.x, self.y = 0, width // 2, height * 7 // 10
            self.ask("Emulation.setFocusEmulationEnabled", enabled=True)
            self.ask("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=width <= 640)
            self.ask("Page.navigate", url=(tmp / "page.html").as_uri())
            self.until(lambda: self.js("window.READY") or 1 / 0)
            self.stack = stack.pop_all()

    @staticmethod
    def until(get):
        end = time.monotonic() + 60
        while True:
            try:
                return get()
            except (OSError, IndexError, StopIteration, ZeroDivisionError):
                if time.monotonic() > end:
                    raise
                time.sleep(0.05)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stack.close()

    def ask(self, method, **params):
        self.last += 1
        data, mask = json.dumps({"id": self.last, "method": method, "params": params}).encode(), os.urandom(4)
        self.wire.sendall(b"\x81" + (bytes([128 | len(data)]) if len(data) < 126 else b"\xfe" + struct.pack(">H", len(data))) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        while True:
            size = self.pipe.read(2)[1]
            if size > 125:
                size = struct.unpack(">H" if size == 126 else ">Q", self.pipe.read(2 if size == 126 else 8))[0]
            got = json.loads(self.pipe.read(size))
            if got.get("id") == self.last:
                assert "error" not in got, got
                return got["result"]

    def js(self, code):
        got = self.ask("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in got, got
        return got["result"].get("value")

    def frames(self):
        self.js("(async function () { for (var i = 0; i < 5; i++) await new Promise(function (r) { setTimeout(r, 20); }); })()")

    def wheel(self, by):
        self.ask("Input.dispatchMouseEvent", type="mouseWheel", x=self.x, y=self.y, deltaX=0, deltaY=by)
        self.frames()

    def press(self, button):
        """button: a script that gives the button; the middle of it is pressed."""
        x, y = self.js("(function (b) { var r = b.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })(%s)" % button)
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            self.ask("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="none" if kind == "mouseMoved" else "left", clickCount=0 if kind == "mouseMoved" else 1)
        self.frames()


class WithARealMouse(unittest.TestCase):
    """"Show fewer", pressed in the heading from deep in a long list: the mouse and the wheel do it all, as a reader does."""

    def test_show_fewer_deep_in_a_list_shows_its_start(self):
        page = heads_page()
        i = page.index("(async function () {\n  for (var i = 0; i < jobs")
        page = page[:i] + "S = Object.assign({}, FRESH, { orders: true }); place.open(drawView); window.READY = true;</script>"
        for width, height in ((1280, 720), (375, 812)):
            with self.subTest(width=width), Hand(page, width, height) as hand:
                own, title = "el('[data-do=fold]')", "Array.from(document.querySelectorAll('h3')).filter(function (x) { return x.textContent === 'By order'; })[0]"
                for _ in range(60):
                    far = hand.js("top_(%s)" % own)
                    if far < height * 0.6:
                        break
                    hand.wheel(min(600, far - height // 2))
                hand.press(own)
                self.assertEqual(hand.js("S.fold"), False, "the whole list shows")
                for _ in range(60):
                    far = hand.js("top_('[data-row=Order300]')")
                    if far < height * 0.7:
                        break
                    hand.wheel(min(900, far - height // 2))
                hand.press("inHead('Show fewer')")
                self.assertEqual(hand.js("S.fold"), True)
                self.assertTrue(0 <= hand.js("top_(%s) - menuH()" % title) <= 24, "the list from its title: %s" % hand.js("top_(%s)" % title))
                self.assertGreater(hand.js("box('#orders').bottom"), hand.js("menuH()"), "the short list is in the window")

    def test_show_all_under_a_list_goes_on_with_the_next_row(self):
        """Clear speed has the button in its heading and once more under its first hundred rows. The real list, at item level."""
        made = test_hub_buying.BuyingViews()
        made.setUpClass()
        few, every = made.run_(*(dict(fn="speed", s=dict(level="item", showAll=x)) for x in ({}, {"bSpeed": True})), raw=made.many(250))
        button = '<button type="button" data-showall="bSpeed">Show</button>'
        lists = [re.sub(r'(<h3>By item</h3>)<button data-showall="bSpeed">', r'<div class="tbar">\1' + button + "</div>", x).replace('<button data-showall="bSpeed">', button) for x in (few, every)]
        page = heads_page()
        i = page.index("(async function () {\n  for (var i = 0; i < jobs")
        page = page[:i] + "var all = false, LISTS = " + json.dumps(lists).replace("</", "<\\/") + """;
          drawView = function () { $("view").innerHTML = '<section class="panel">' + LISTS[all ? 1 : 0] + '</section><div style="height: 300px">End</div>'; };
          $("view").addEventListener("click", function (e) { if (e.target.closest("[data-showall]")) { all = !all; place.hold(drawView); } });
          var rows = function () { return el("#bSpeed").tBodies[0].querySelectorAll("tr:not(.total)"); }, under = function () { return Array.from(document.querySelectorAll("#view [data-showall]")).pop(); };
          place.open(drawView); window.READY = true;</script>"""
        for width, height in ((1280, 720), (375, 812)):
            with self.subTest(width=width), Hand(page, width, height) as hand:
                focus = "Array.from(rows()).indexOf(document.activeElement)"

                def down():
                    hand.js("window.scrollTo(0, scrollY + top_(under()) - innerHeight + 60)")
                    hand.frames()
                self.assertEqual(hand.js("rows().length"), 100)
                down()
                was = hand.js("[rows()[99].textContent, top_(rows()[99])]")
                hand.press("under()")
                self.assertEqual(hand.js("rows().length"), 250)
                self.assertEqual(hand.js("[rows()[99].textContent, top_(rows()[99])]"), was, "the last row that was read stays where it is, and the next one follows")
                self.assertEqual(hand.js(focus), 100, "the keyboard goes on from the first new row")
                down()
                hand.press("under()")
                self.assertEqual(hand.js("rows().length"), 100)
                self.assertTrue(0 <= hand.js("top_('#view .tbar') - menuH()") <= 80, "the short list from its title: %s" % hand.js("top_('#view .tbar')"))
                self.assertTrue(hand.js("(function (h) { var b = box(h); return document.elementFromPoint(b.left + 5, b.top + b.height / 2) === h; })(el('#view .tbar h3'))"), "nothing covers the title")
                self.assertEqual(hand.js(focus), 0)
                # In the heading nothing changes: the button and the rows stay where they are.
                at = hand.js("top_('#view [data-showall]')")
                hand.press("el('#view [data-showall]')")
                self.assertEqual([hand.js("rows().length"), hand.js("top_('#view [data-showall]')"), hand.js("document.activeElement === el('#view [data-showall]')")], [250, at, True])


class HeadingsFollow(unittest.TestCase):
    """#292 row 172: a section's title, the line under it, its buttons and its column titles stand under the menu while it is on the screen."""

    @classmethod
    def setUpClass(cls):
        page = heads_page()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            got = [run_chrome(page, tmp, [size], "heads-" + size[0].split()[0])[0] for size in (("laptop", 1280, 650), ("phone", 375, 812), ("half a screen", 700, 600), ("low window", 1280, 400), ("small", 375, 330))]
        cls.got = {g["scenario"]: g["result"] for g in got}
        faults = {w: g.pop("faults") for w, g in cls.got.items()}
        assert not any(faults.values()), "no script fault in any job: %s" % faults
        cls.small = cls.got.pop("small")
        broken = {(w, k): r["error"] for w, all_ in cls.got.items() for k, r in all_.items() if isinstance(r, dict) and "error" in r}
        assert not broken, broken

    each = OnTheScreen.each

    def under_each_other(self, r):
        self.assertEqual(len(r["heads"]), 1, r)
        h = r["heads"][0]
        self.assertAlmostEqual(h["top"], r["menu"], delta=1)
        self.assertAlmostEqual(r["titles"]["top"], h["bottom"], delta=1)
        return h

    def test_the_heading_and_the_column_titles_stand_right_under_the_menu(self):
        for where, r in self.each("in a table"):
            h = self.under_each_other(r)
            self.assertEqual((h["title"], h["buttons"]), ("Styles that sold", ["Show top 20", "Export to Excel"]))
            self.assertLessEqual(abs(r["left"]), 1, "each title over its own column")
            self.assertEqual(h["line"], "", "its line of text scrolls away, so the bar stays slim")
        for _, r in self.each("at the top"):
            self.assertEqual(r, [])

    def test_a_low_window_gets_one_row_a_phone_no_line_and_most_of_the_window_stays_for_the_table(self):
        for where, r in self.each("in a table"):
            self.assertLessEqual(r["titles"]["bottom"], r["high"] * (0.5 if where == "low window" else 0.4), where)
            self.assertEqual(r["heads"][0]["cut"], 0, where + ": every word of the title and the buttons")
            self.assertLessEqual(r["heads"][0]["high"], {"low window": 40, "phone": 80}.get(where, 56), "a long line pushes no button down")
        r = self.small["the next section"]["heads"][0]
        self.assertEqual((r["title"], r["line"]), ("Season by season", ""))
        self.assertLessEqual(r["high"], 56, "one row, its buttons swiped sideways")

    def test_the_title_takes_over_where_it_stands(self):
        for _, r in self.each("the title goes"):
            self.assertEqual(r["before"], ["Sizes"])
            self.assertIn("Styles that sold", r["after"])
            self.assertLessEqual(r["moved"], 10)

    def test_the_next_heading_takes_its_place(self):
        for _, r in self.each("the next section"):
            self.assertEqual(r["heads"][0]["cut"], 0)
            self.assertEqual([(h["title"], h["buttons"]) for h in r["heads"]], [("Season by season", ["Sizes*", "Colours", "Export to Excel"])])

    def test_the_buttons_work_from_there_without_a_jump(self):
        for _, r in self.each("show all"):
            self.assertEqual((r["pressed"], r["y"], r["moved"], r["rows"], r["buttons"][0]), (["all"], 0, 0, 100, "Show top 20"))
        for _, r in self.each("one press shows the other side"):
            self.assertEqual((r["pressed"], r["y"], r["buttons"][:2]), (["colour"], 0, ["Sizes", "Colours*"]))
        for _, r in self.each("a box in use"):
            self.assertEqual((r["pressed"], r["y"], r["typed"], r["buttons"][:2]), (["colour"], 0, "7", ["Sizes", "Colours*"]), "what was typed counts, and so does the press")

    def test_a_list_that_gets_short_under_the_reader_shows_its_start(self):
        for _, r in self.each("show fewer"):
            self.assertEqual(r["rows"], 20)
            self.assertTrue(0 <= r["under"] <= 24, r)

    def test_a_table_that_scrolls_sideways_has_its_titles_there_too(self):
        for _, r in self.each("a wide table"):
            self.assertTrue(r["wide"])
            self.assertTrue(r["titles"]["copy"])
            self.under_each_other(r)
            self.assertLessEqual(r["apart"], 1, "each title over its own column, in the table own spacing")
            self.assertEqual((r["pressed"], r["y"], r["left"], r["hint"]), (["seasons k3"], 0, 333, "What it is"), "they sort, and nothing moves")

            self.assertTrue(r["at_once"], "with the drawing itself")
            self.assertLessEqual(max(r["ends"]), 1, "they leave with their table")
            self.assertEqual(r["over"], 0, "and go behind the title and its buttons")
        r = self.got["laptop"]["a wide table"]
        self.assertLessEqual(r["boxH"], r["high"] - r["heads"][0]["bottom"], "the box fits under the heading")

    def test_an_opened_row_keeps_the_heading_of_its_table(self):
        for _, r in self.each("an opened row"):
            self.assertEqual(self.under_each_other(r)["title"], "Styles that sold")

    def test_a_heading_never_covers_the_next_section(self):
        for _, r in self.each("a short section"):
            for h in r["heads"]:
                self.assertLessEqual(h["bottom"], max(r["next"], r["menu"]) + 1)
        for _, r in self.each("the end of a section"):
            self.assertTrue(all(r), r)

    def test_each_table_of_a_section_has_its_own_buttons(self):
        for _, r in self.each("two tables"):
            self.assertEqual((r["one"], r["two"]), (["Two tables", ["Export one"]], ["Two tables", ["Export two"]]))
            self.assertAlmostEqual(r["titles"], 0, delta=1)

    def test_a_chart_keeps_its_heading_and_not_the_titles_of_the_table_behind_it(self):
        for where, r in self.each("a chart with its table behind it"):
            self.assertEqual(r, {"heads": [["Against target", ["Chart*"]]], "titles": 0}, where)

    def test_a_part_that_is_shut_has_no_heading_and_an_open_one_has(self):
        for _, r in self.each("a part that is open"):
            self.assertEqual(r["shut"].count("Two tables"), 2, "one for each table")
            for title in ("Fee lines", "Fees", "Vouchers"):
                self.assertNotIn(title, r["shut"])
            self.assertEqual(r["open"], "Fee lines")

    def test_the_answer_to_a_press_moves_nothing_and_can_be_read(self):
        for _, r in self.each("an answer in the toolbar"):
            self.assertEqual([(x["good"], x["follows"]) for x in r], [(True, True), (True, False), (False, True), (False, False)])
            for x in r:
                self.assertEqual(x["moved"], [0] * 6, "the rows stay: %s" % x)
                self.assertFalse(x["left"], "no line in the section")
                self.assertEqual((x["first"], x["drawn"]), (0, 0), "at the window's end, also when the page is drawn again")
                self.assertEqual((x["next"], x["told"]), (0 if x["good"] else "", "status"), "a good one stays its seconds")
                self.assertEqual(x["later"], "" if x["good"] else 0, "a good answer goes, what went wrong stays to be read")
                self.assertEqual((x["pressed"], x["none"]), ("", 0), "until the next press")

    def test_the_row_that_is_read_stays_when_the_rows_get_higher(self):
        for _, r in self.each("rows that get higher"):
            self.assertLessEqual(max(abs(v) for v in r.values()), 1, r)

    def test_a_button_stands_in_its_own_place_or_in_the_heading_and_never_in_both(self):
        for at, r in self.each("no button stands twice"):
            self.assertEqual({n for n, _ in r}, {1}, (at, r))
            self.assertEqual((r[0][1], r[-1][1]), (0, 1), "in its own place at first, in the heading further down: %s" % (at,))

    def test_a_list_that_hides_its_rows_shows_its_start_when_it_gets_short(self):
        for _, r in self.each("a list that hides its rows"):
            for at in ("Order20", "Order300", "Order343", "total", "new title", "no button"):
                self.assertTrue(0 <= r[at][0] <= 24, "from its title: %s" % r)
                self.assertEqual(r[at][1:], [22, True])
            self.assertEqual(r["neither"][1], 22)
            self.assertLessEqual(max(abs(r["stays"]), abs(r["back"])), 1, "a row that is still there stays")

    def test_another_table_under_the_same_title_shows_its_start(self):
        for _, r in self.each("another table under the same title"):
            for at in ("table", "part"):
                self.assertEqual(r[at + " heading"], "History")
                self.assertTrue(0 <= r[at][0] <= 24, r)
                self.assertEqual(r[at][1:], ["Brand", True])
            self.assertEqual((r["same"], r["sorted"], r["tail"], r["tail heading"]), (0, 0, 0, "History"))

    def test_the_answer_never_stands_on_the_pressed_button(self):
        for _, r in self.each("an answer beside the pressed button"):
            for x in r:
                self.assertEqual((x["free"], x["moved"], x["read"], x["edge"]), (True, 0, True, True), x)
                self.assertEqual(x["after"], 0, "at the window's end again when the button is elsewhere")

    def test_a_swiped_row_of_buttons_stays_where_it_was(self):
        for where, r in self.each("a swiped row of buttons"):
            self.assertEqual(r[0]["fits"], where not in ("phone", "half a screen"), "the row to swipe")
            for x in r:
                self.assertTrue(x["sight"], "the pressed button is in sight")
                self.assertLessEqual(x["by"], 1)

    def test_a_part_that_opens_or_closes_moves_nothing(self):
        for _, r in self.each("a part is opened"):
            self.assertEqual(r, [[0, 0]] * 6 + [0])

    def test_sections_under_or_beside_each_other_keep_their_own(self):
        r = self.got["laptop"]["under each other"]
        self.assertEqual((r["heads"], set(r["left"])), (["Left"], set(r["own"])), "one at a time, where the section stands")
        for where in ("laptop", "low window"):
            r = self.got[where]["side by side in a part"]
            self.assertEqual(r["heads"], ["Fees", "Vouchers"])
            self.assertAlmostEqual(r["near"], 0, delta=1)

    def test_the_keyboard_and_a_jump_link_never_end_behind_it(self):
        for _, r in self.each("the keyboard"):
            self.assertTrue(r["seen"])
            self.assertGreaterEqual(r["row"], -1)
            self.assertGreaterEqual(r["button"], -1)
            self.assertGreaterEqual(r["end"], 0, "an answer that stays covers nothing with the focus")
        for _, r in self.each("a jump link"):
            self.assertTrue(0 <= r["under"] <= 24, r)
            self.assertNotIn("Styles that sold", r["heads"], "the title itself is there")

    def test_it_is_a_second_view_of_the_page_and_changes_nothing_in_it(self):
        """So Excel and Copy for email are the same, a screen reader hears each part once, and paper shows none of it."""
        for _, r in self.each("in a table"):
            self.assertEqual((r["hides"], r["reach"], r["ids"], r["takes"]), (True, 0, 0, True))
            self.assertTrue(r["kept"], "a button under the pointer is not replaced")
        for _, r in self.each("nothing is left over"):
            self.assertEqual(r, [True] * 4)
        for _, r in self.each("the page itself"):
            self.assertTrue(r)
        for _, r in self.each("paper"):
            self.assertEqual(r, "none none")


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
