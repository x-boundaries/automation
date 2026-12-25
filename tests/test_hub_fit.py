"""Offline tests for wide tables (dashboards/hub/hub_fit.js and hub_look.css, #292 row 130): the width of a phone table's
name column with Node, and which table the styles reach with headless Chrome. Made-up rows only; no network. A missing Node
or Chrome fails the tests."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
