"""Offline tests for the look every dashboard page shares (dashboards/shared/xb_look.css, xb_filterbar.js and
xb_columns.js, #292 row 85).

Headless Chrome loads tests/fixtures/xb_look_harness.html with the real files inlined by scripts/dashboard_embed.py,
at computer and phone width, and works the filter bar by keyboard and by press, then the tables. Node runs the pure
date words. Made-up data only; no network. A missing Node or Chrome fails the tests.
"""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_xb_dash_top import run_chrome

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "dashboards" / "shared"
HARNESS = ROOT / "tests" / "fixtures" / "xb_look_harness.html"


class SharedLookInTheBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            page = Path(tmp) / "look.html"
            subprocess.run([sys.executable, str(ROOT / "scripts" / "dashboard_embed.py"), str(HARNESS), "--out", str(page)],
                           check=True, capture_output=True, timeout=60)
            got = run_chrome(page.read_text(encoding="utf-8"), tmp, [("look", 1280, 900), ("look", 375, 780)], "look")
        cls.wide, cls.phone = got[0]["result"], got[1]["result"]
        assert cls.wide and cls.phone, got

    def both(self):
        return (("computer", self.wide), ("phone", self.phone))

    def test_filters_start_at_the_left_and_actions_stay_at_the_right(self):
        s = self.wide["start"]
        self.assertEqual(s["order"], ["period", "chan", "brand", "size", "q"])
        self.assertLess(s["first"]["left"] - s["bar"]["left"], 3)
        self.assertLess(s["bar"]["right"] - s["end"]["right"], 3)
        self.assertTrue(s["clear"], "nothing picked: no Clear all")
        self.assertEqual(s["off"], {"disabled": True, "why": "Pick a brand first"})

    def test_the_keyboard_opens_finds_and_picks(self):
        for where, r in self.both():
            with self.subTest(where):
                self.assertEqual(r["cut"], "First 80 of 121. Type to narrow.")
                self.assertEqual(r["found"], ["Brand 17code 17", "Brand 117code 117"])
                self.assertEqual(r["brand"], {"value": "B17", "word": "Brand 17", "on": True, "focus": True, "open": False})

    def test_several_picks_and_all_of_them(self):
        for where, r in self.both():
            with self.subTest(where):
                self.assertEqual(r["two"], {"value": ["a", "b"], "word": "2 channels", "open": True})
                self.assertEqual(r["all"], {"value": [], "word": "All channels"})
                self.assertEqual(r["esc"], {"open": False, "focus": True, "word": "Shop A"})

    def test_own_dates(self):
        for where, r in self.both():
            with self.subTest(where):
                self.assertEqual(r["badDates"], {"text": "Pick a start date on or before the end date.", "open": True})
                self.assertEqual(r["dates"]["word"], "Own dates")
                self.assertTrue(r["dates"]["focus"])
                self.assertIn(["dates", "2026-11-10", "2026-11-12"], r["seen"])
                self.assertNotIn(["dates", "2026-11-10", "2026-11-02"], r["seen"])

    def test_clearing_one_and_all(self):
        for where, r in self.both():
            with self.subTest(where):
                self.assertEqual(r["x"], {"value": "", "chan": ["a"]})
                self.assertEqual(r["cleared"], {"period": "m1", "chan": [], "clear": True})
                self.assertIn(["save"], r["seen"])
                self.assertTrue(r["save"])

    def test_the_phone_sheet(self):
        r = self.phone
        self.assertEqual(r["sheet"]["role"], "dialog")
        self.assertAlmostEqual(r["sheet"]["rect"]["bottom"], 780, delta=1)
        self.assertEqual(r["sheet"]["low"], [], "every target in the sheet is 44px high")
        self.assertTrue(r["dates"]["sheetKept"], "mounting again keeps the sheet open")
        self.assertEqual(r["count"], " (3)")
        self.assertEqual(r["closed"], {"on": False, "focus": True, "chips": ["Own dates", "Shop A", "Brand 17"]})

    def test_a_title_the_hint_and_the_box_say_the_same(self):
        for where, r in self.both():
            with self.subTest(where):
                t = r["table"]
                self.assertEqual(t["means"][:5], [None, "Pieces, this table's own words.", "What the customers paid.", "Sales in Oct 2026.", None])
                self.assertEqual(t["box"], ["Units", "Net sales", "Oct 2026"])
                self.assertEqual((t["tip"], t["tipShown"], t["tipGone"]), ("What the customers paid.", True, True))
                self.assertEqual(t["say"], ["How much each shop sold.", "Units x price."], "the table's line stands first in its box, and dressing twice adds nothing")
                self.assertEqual(t["boxes"], 2)
                self.assertTrue(t["notesIn"])

    def test_tables_that_name_a_guide_share_its_list(self):
        for where, r in self.both():
            with self.subTest(where):
                self.assertEqual(r["guide"], {"boxes": 1, "words": ["Units", "Net sales"], "hints": 3})

    def test_tables_read_plainly_and_never_widen_the_page(self):
        for where, r in self.both():
            with self.subTest(where):
                t = r["table"]
                self.assertEqual(t["title"], "Shops, 1 to 20 Nov 2026")
                self.assertEqual(t["cell"], ["5 Oct 2026", "2026-10-05"], "the cell still sorts by its date")
                self.assertEqual(t["raw"], ["Shop A 2026-11 2026-11-09", None], "a number marked data-raw is never read as a date")
                self.assertEqual((t["transform"], t["extra"]), ("none", "none"))
                self.assertLessEqual(t["wide"], 0)
        self.assertEqual(self.phone["table"]["pin"], "sticky")
        self.assertEqual(self.wide["table"]["pin"], "static")

    def test_a_tap_on_a_title_shows_its_words(self):
        for where, r in self.both():
            with self.subTest(where):
                self.assertEqual(r["tap"], {"shown": True, "text": "What the customers paid."})

    def test_drawing_the_bar_again_keeps_the_focus_where_the_person_is(self):
        for where, r in self.both():
            with self.subTest(where):
                self.assertTrue(r["elsewhere"], "an earlier pick never pulls the focus out of another box")
                self.assertEqual(r["typing"], {"redrawn": True, "focus": True, "value": "abc", "caret": 1})
                self.assertTrue(r["picked"])
                self.assertTrue(r["reloaded"], "a pressed action keeps the focus")

    def test_words_from_the_data_stay_words(self):
        for where, r in self.both():
            with self.subTest(where):
                h, bad = r["hostile"], r["hostile"]["bad"]
                self.assertEqual(h["made"], 0, "a tag in a name was built")
                self.assertEqual(h["options"], [bad, bad + "2" + bad])
                self.assertEqual((h["picked"], h["value"]), (bad + "2", True))
                self.assertEqual((h["say"], h["term"], h["means"]), (bad + " says", bad, bad + " means"))

    def test_the_closed_box_is_big_enough_for_a_finger(self):
        self.assertGreaterEqual(self.phone["howHeight"], 44)


class SharedLookSource(unittest.TestCase):
    def test_date_words(self):
        cases = {"2026-11-09": "9 Nov 2026", "2026-11": "Nov 2026", "1. 2026-11-01 to 2026-11-21.": "1. 1 to 21 Nov 2026.",
                 "2026-10-30 to 2026-11-02": "30 Oct 2026 to 2 Nov 2026", "IV-2026-11-09": "IV-2026-11-09", "2026-13-01": "2026-13-01",
                 "report-2026-11.xlsx": "report-2026-11.xlsx", "2026-11.csv": "2026-11.csv"}
        js = "const C=require(process.argv[1]);process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map(C.dates)))"
        out = subprocess.run(["node", "-e", js, str(SHARED / "xb_columns.js"), json.dumps(list(cases))], capture_output=True, text=True, encoding="utf-8", timeout=60, check=True)
        self.assertEqual(json.loads(out.stdout), list(cases.values()))

    def test_no_colour_or_font_values_in_the_shared_files(self):
        css = (SHARED / "xb_look.css").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b(?=\s*[;,)}])", css), [])
        used = set(re.findall(r"var\((--[a-z-]+)", css)) - {"--a"}
        named = set(re.findall(r"--[a-z-]+", css[:css.index("*/")]))
        self.assertEqual(used - named, set(), "every variable the page must define is listed at the top of the file")

    def test_the_files_keep_nothing_and_ask_nobody(self):
        for name in ("xb_filterbar.js", "xb_columns.js"):
            src = (SHARED / name).read_text(encoding="utf-8")
            for word in ("localStorage", "sessionStorage", "fetch(", "XMLHttpRequest", "window.claude"):
                self.assertNotIn(word, src, name)


if __name__ == "__main__":
    unittest.main()
