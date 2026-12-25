"""Offline tests for wide tables (dashboards/hub/hub_fit.js and hub_look.css, #292 row 130): the width of a phone table's
name column with Node, and which table the styles reach with headless Chrome. Made-up rows only; no network. A missing Node
or Chrome fails the tests."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_hub_brands import MadeUp
from tests.test_xb_dash_top import run_chrome

ROOT = Path(__file__).resolve().parents[1]
DRIVER = "const F = require(process.argv[1]); process.stdout.write(JSON.stringify(F.nameWidth(JSON.parse(process.argv[2]), +process.argv[3], +process.argv[4], +process.argv[5])));"


def name_width(widths, at, room, held=0):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards" / "hub" / "hub_fit.js"), json.dumps(widths), str(at), str(room), str(held)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class NameColumn(unittest.TestCase):
    def test_the_name_takes_the_room_left_so_the_last_figure_in_view_is_whole(self):
        self.assertEqual(name_width([104, 90, 100, 80], 0, 324), 134)   # 134 + 90 + 100 = 324; the 80 waits for a swipe

    def test_a_number_column_before_the_name_and_hidden_columns_keep_their_width(self):
        self.assertEqual(name_width([40, 120, 0, 70, 0, 110], 1, 324), 214)

    def test_a_last_column_that_stays_at_the_right_edge_covers_no_figure(self):
        self.assertEqual(name_width([104, 47, 66, 93, 90], 0, 324, held=90), 121)   # 121 + 47 + 66 + the 90 that stays = 324

    def test_with_no_room_for_one_figure_the_name_keeps_its_usual_width(self):
        self.assertIsNone(name_width([104, 260, 90], 0, 324))
        self.assertIsNone(name_width([104, 0, 260], 0, 324))


# A wide table with an opened row that holds a small table of its own, once with the name first and once after a number (pin2).
NESTED = """<!doctype html><meta name="viewport" content="width=device-width"><style>:root { --surface: rgb(255, 255, 255); --ink: rgb(0, 0, 0); --line: rgb(200, 200, 200); --line-strong: rgb(90, 90, 90); --sunk: rgb(240, 240, 240); }
%(css)s</style><div id="bar" style="height: 40px"></div><div id="view"></div><script>%(js)s</script><script>
var cells = function (n, tag, first) { return Array.from({ length: n }, function (_, i) { return i === first ? "<" + tag + ">Example name</" + tag + ">" : "<" + tag + ' class="n">1,234,567.00</' + tag + ">"; }).join(""); };
var table = function (id, cls, first) { return '<div class="scroll"><table id="' + id + '" class="' + cls + '"><thead><tr>' + cells(16, "th", first) + "</tr></thead><tbody><tr>" + cells(16, "td", first) + '</tr><tr class="opened"><td colspan="16"><table class="in"><thead><tr><th>Fees</th><th class="n">Units</th></tr></thead><tbody><tr><th scope="row">A fee with a rather long name</th><td class="n">1</td></tr></tbody></table></td></tr></tbody></table></div>'; };
var view = document.getElementById("view");
view.innerHTML = table("one", "", 0) + table("two", "pin2", 1);
XBHubFit.watch({ view: view, bar: document.getElementById("bar"), root: document.documentElement });
var look = function (s) { var e = document.querySelector(s), c = getComputedStyle(e); return { position: c.position, width: c.width, minWidth: c.minWidth, maxWidth: c.maxWidth, snap: c.scrollSnapAlign, back: c.backgroundColor }; };
window.__xbt_result = { wide: document.querySelectorAll(".scroll.wide").length };
[["one", 1], ["two", 2]].forEach(function (t) {
  var own = "#" + t[0] + " > ", inner = "#" + t[0] + " table.in > ";
  window.__xbt_result[t[0]] = { title: look(own + "thead > tr > th:nth-child(3)"), name: look(own + "tbody > tr > td:nth-child(" + t[1] + ")"),
    innerTitles: [1, 2].map(function (i) { return look(inner + "thead > tr > :nth-child(" + i + ")"); }), innerCells: [1, 2].map(function (i) { return look(inner + "tbody > tr > :nth-child(" + i + ")"); }) };
});
window.__xbt_done = true;
</script>"""


class OnlyTheBoxesOwnTable(unittest.TestCase):
    """#292 row 130, review of 25 Dec 2026: a small table inside an opened row keeps its own look."""

    @classmethod
    def setUpClass(cls):
        read = lambda *p: (ROOT / "dashboards").joinpath(*p).read_text(encoding="utf-8")
        page = NESTED % {"css": read("shared", "xb_look.css") + read("hub", "hub_look.css"), "js": read("hub", "hub_fit.js")}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            got = run_chrome(page, tmp, [("computer", 1280, 700), ("phone", 375, 700)], "fit")
        cls.computer, cls.phone = got[0]["result"], got[1]["result"]
        assert cls.computer and cls.phone and cls.computer["wide"] == cls.phone["wide"] == 2, got

    def test_the_outer_table_keeps_its_titles_and_its_name_in_view(self):
        for t in ("one", "two"):
            self.assertEqual(self.computer[t]["title"]["position"], "sticky", t)
            self.assertEqual(self.phone[t]["name"]["position"], "sticky", t)
            self.assertEqual(self.phone[t]["title"]["snap"], "start", t)
            self.assertEqual(self.phone[t]["name"]["minWidth"], self.phone[t]["name"]["maxWidth"], t + ": the name column has a set width")

    def test_a_table_inside_an_opened_row_is_left_alone(self):
        for where, r in (("computer", self.computer), ("phone", self.phone)):
            for t in ("one", "two"):
                for c in r[t]["innerTitles"] + r[t]["innerCells"]:
                    with self.subTest(where, table=t):
                        self.assertEqual((c["position"], c["maxWidth"], c["snap"]), ("static", "none", "none"))
                        self.assertEqual(c["back"], "rgba(0, 0, 0, 0)", "no white block on the opened row")


# Items and brands with an item and one of its orders open, drawn by the page's own code (made-up orders).
ITEMS = """<!doctype html><meta name="viewport" content="width=device-width"><style>%(css)s</style><style>:root { --surface: rgb(255, 255, 255); --bg: rgb(246, 245, 238); }</style>
<div id="bar" style="height: 40px"></div><div id="view">%(html)s</div><script>%(js)s</script><script>
XBHubFit.watch({ view: document.getElementById("view"), bar: document.getElementById("bar"), root: document.documentElement });
var look = function (e) { var c = getComputedStyle(e); return { position: c.position, back: c.backgroundColor, width: e.getBoundingClientRect().width, pad: c.paddingRight, max: c.maxWidth }; };
var all = function (s) { return Array.from(document.querySelectorAll(s)).filter(function (e) { return e.offsetWidth; }).map(look); };
window.__xbt_result = { titles: all(".inrow table.in > thead > tr > th"), names: all(".inrow .scroll.wide > table.in > tbody > tr > :first-child:not([colspan])"),
  first: all("#items > tbody > tr.item > td:first-child")[0], figure: all("#items > tbody > tr.item > td.n")[0], codes: all(".inrow table.card > thead > tr > th.n"),
  opened: all("#items > tbody > tr.opened > td").concat(all("#items tr.ord + tr.opened > td")) };
window.__xbt_done = true;
</script>"""


class ItemMarginTables(unittest.TestCase):
    """Top sellers and Items and brands: the tables a row opens lie on the panel's own colour, and a phone has the margin in view."""

    @classmethod
    def setUpClass(cls):
        read = lambda *p: (ROOT / "dashboards").joinpath(*p).read_text(encoding="utf-8")
        fx = MadeUp()
        three = ("Shopee", "THREE-ITEMS", "2026-10-31", [[code, 1, 0, 0, 10000, -1000, 0, 1000, 300, 450, 100, 0, 0, 3000] for code in ("JACKET-M", "JACKET-L", "CAP-ONE")])
        net = fx.file(fx.orders + [three])
        place = next(o["i"] for o in fx.run({"fn": "orders"}, net=net)[0] if o["number"] == "THREE-ITEMS")
        html = fx.run({"fn": "html", "month": "2026-10", "channel": "marketplace", "sel": {"tab": "items", "open": "JACKET-M", "order": place}}, net=net)[0]
        page = ITEMS % {"css": read("shared", "xb_look.css") + read("hub", "hub_look.css"), "js": read("hub", "hub_fit.js"), "html": html}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            got = run_chrome(page, tmp, [("computer", 1280, 700), ("phone", 375, 700)], "items")
        cls.computer, cls.phone = got[0]["result"], got[1]["result"]
        assert cls.computer and cls.phone and cls.computer["titles"] and cls.phone["codes"], got

    def test_no_white_block_inside_an_opened_row(self):
        panel = "rgb(246, 245, 238)"
        for where, r in (("computer", self.computer), ("phone", self.phone)):
            for c in r["titles"] + r["names"]:
                with self.subTest(where):
                    self.assertIn(c["back"], ("rgba(0, 0, 0, 0)", panel))
        for c in self.computer["titles"]:
            self.assertEqual(c["position"], "static")
        self.assertTrue(self.phone["names"], "the card is wider than a phone")
        for c in self.phone["names"]:
            self.assertEqual((c["position"], c["back"]), ("sticky", panel), "the figures pass under the name, so it is not see-through")

    def test_the_row_an_item_opens_has_the_panels_colour(self):
        """#520 row 143: on a phone it was white, as the name column that stays in view."""
        for where, r in (("computer", self.computer), ("phone", self.phone)):
            self.assertEqual([c["back"] for c in r["opened"]], ["rgb(246, 245, 238)"] * 2, where + ": the item's row and the order's inside it")

    def test_a_phone_keeps_the_narrow_columns_of_the_item_list(self):
        self.assertEqual((self.phone["first"]["max"], self.phone["figure"]["pad"]), ("110px", "2px"), "or the margin after fees falls off the screen")

    def test_an_item_code_on_a_phone_has_room(self):
        for c in self.phone["codes"][:3]:
            self.assertGreaterEqual(round(c["width"]), 62)


# The page draws the whole view again on every press. Two drawings of the same view: before and after.
FOCUS = """<!doctype html><meta name="viewport" content="width=device-width"><input id="outside"><div id="view"></div><script>%(js)s</script><script>
var drawings = %(drawings)s, view = document.getElementById("view"), got = window.__xbt_result = [];
var says = function (e) { return !e || e === document.body ? "" : e.id || e.tagName.toLowerCase() + " " + Array.from(e.attributes).filter(function (a) { return a.name.indexOf("data-") === 0; }).map(function (a) { return a.name + "=" + a.value; }).join(" ") + " #" + Array.from(view.querySelectorAll(e.tagName)).indexOf(e); };
drawings.forEach(function (d) {
  view.innerHTML = d.before;
  var e = d.at === "#outside" ? document.getElementById("outside") : view.querySelectorAll(d.at)[d.nth || 0];
  e.focus();
  var was = says(document.activeElement);
  XBHubFit.keepFocus(view, function () { view.innerHTML = d.after; });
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
        page = FOCUS % {"js": (ROOT / "dashboards" / "hub" / "hub_fit.js").read_text(encoding="utf-8"), "drawings": drawings}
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
