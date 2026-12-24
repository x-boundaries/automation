"""The AR AP Tracker page (dashboards/arap_tracker/arap_tracker.html, #292 row 88) in headless Chrome, on made-up data.

- every figure, customer, supplier, document, age and due date is the same as on the page it replaces, in the three age
  views, with a start date on either side and with the online shop left out (tests/fixtures/arap_tracker_page_before.fake.fixture,
  recorded from the live page of 17 Dec 2026 on tests/fixtures/arap_dashboard_feed.fake.fixture)
- start dates and notes are saved in the same documents and shapes as before, and a save that fails says so
- the page only searches and downloads from Google Drive; every other write is one of those two documents
- the filters offer every customer and supplier of the file; Notes lists what is due and what is settled
- Ask Claude gets the same tool answers as before and never a note; without its private rules it is off and says so
- nothing scrolls sideways on a phone

The runner is the one of the AP Approvals page test. No Google Drive, Claude, AutoCount or network access. A missing
Chrome fails the test, it does not skip it.
"""

import base64
import copy
import gzip
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import dashboard_embed  # noqa: E402
from tests import test_ap_approval_page as chrome  # noqa: E402

PAGE = ROOT / "dashboards" / "arap_tracker" / "arap_tracker.html"
STUB = ROOT / "tests" / "fixtures" / "arap_tracker_page_stub.js"
FEED = ROOT / "tests" / "fixtures" / "arap_dashboard_feed.fake.fixture"
BEFORE = ROOT / "tests" / "fixtures" / "arap_tracker_page_before.fake.fixture"
FAKE_RULES = ROOT / "tests" / "fixtures" / "xb_ask_rules.fake.md"
CLAUDE_LIMITS = ROOT / "tests" / "fixtures" / "fake_sample_limits.js"
RULES_SLOT = '<script type="text/plain" id="askRules"></script>'
FIGURES = ("in", "out", "instart", "outstart", "inhide")
SCENARIOS = FIGURES + ("savedates", "cleardates", "savenotes", "savefails", "notes", "filters", "nodb", "ask",
                       "gate", "nofolder", "nomcp", "testfeed")
STAMP = re.compile(r"^2026-11-17T06:4\d:\d\d\.\d{3}Z$")


def feed_script():
    """The made-up file as the page downloads it. The page refuses an all-zero run id, so the live one gets another."""
    feed = json.loads(FEED.read_text(encoding="utf-8"))
    files = {"test": feed, "live": dict(copy.deepcopy(feed), run_id="a1b2c3d4" * 4)}
    packed = {k: base64.b64encode(gzip.compress(json.dumps(v).encode("utf-8"), mtime=0)).decode("ascii") for k, v in files.items()}
    return "window.__ARAP_FEED = " + json.dumps(packed) + ";\n"


def built_page(rules=True):
    page = dashboard_embed.embed(PAGE.read_text(encoding="utf-8"), ROOT)[0]
    if rules:
        text = FAKE_RULES.read_text(encoding="utf-8")
        assert "</script" not in text.lower()
        page = page.replace(RULES_SLOT, RULES_SLOT.replace("></", ">" + text + "</"))
    return page


def run(page, frames, stub=None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        got = chrome.run_chrome(tmp, frames, page=page, stub=feed_script() + CLAUDE_LIMITS.read_text(encoding="utf-8") + (stub or STUB.read_text(encoding="utf-8")))
    out = {}
    for f in got:
        res = f["result"] or {"error": "no result"}
        if res.get("error"):
            raise AssertionError(f"{f['scenario']} @ {f['width']}px failed in the page: {res['error']}")
        out[(f["scenario"], f["width"])] = res
    return out


def without_times(value):
    """The same value with every time that the page took from the clock replaced by a word."""
    if isinstance(value, dict):
        return {k: without_times(v) for k, v in value.items()}
    if isinstance(value, list):
        return [without_times(v) for v in value]
    return "<now>" if isinstance(value, str) and STAMP.match(value) else value


class PageSource(unittest.TestCase):
    def test_no_private_rules_ids_or_test_leftovers_in_the_source(self):
        page = PAGE.read_text(encoding="utf-8")
        self.assertEqual(page.count(RULES_SLOT), 1)  # the rules text is private: filled at publish, never in this repository
        self.assertNotIn("TEST_PAGE", page)
        self.assertEqual(re.findall(r"docs\.google\.com|/d/[A-Za-z0-9_-]{25,}|@[a-z0-9-]+\.com", page), [])
        self.assertEqual(sorted(set(re.findall(r"cl\.use\(\"(\w+)\"\)", page))), ["db", "mcp", "permissions", "sample"])


class PageInChrome(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.before = json.loads(BEFORE.read_text(encoding="utf-8"))
        cls.r = run(built_page(), [(s, 1400) for s in SCENARIOS] + [("layout", 375), ("layout", 768)])
        cls.r.update(run(built_page(rules=False), [("norules", 1400)]))

    def test_every_figure_is_the_same_as_on_the_page_it_replaces(self):
        for scn in FIGURES:
            for basis, old in self.before["figures"][scn].items():
                with self.subTest(scn, basis=basis):
                    self.assertTrue(old["rows"])
                    self.assertEqual(self.r[(scn, 1400)]["facts"][basis], old)

    def test_saves_write_the_same_documents_as_the_page_it_replaces(self):
        for scn in ("savedates", "cleardates", "savenotes"):
            with self.subTest(scn):
                self.assertTrue(self.before["writes"][scn])
                self.assertEqual(without_times(self.r[(scn, 1400)]["writes"]), self.before["writes"][scn])
        self.assertIn("Saved.", self.r[("savedates", 1400)]["did"]["panel"])
        self.assertIn("Second made-up note", self.r[("savenotes", 1400)]["did"]["detail"])

    def test_a_save_that_fails_says_so_and_keeps_nothing(self):
        r = self.r[("savefails", 1400)]
        self.assertEqual(r["writes"], [])
        self.assertNotIn("Saved.", r["did"]["detail"])
        self.assertIn(self.before["save_error"], r["did"]["detail"])

    def test_without_the_database_nothing_can_be_saved(self):
        did = self.r[("nodb", 1400)]["did"]
        self.assertIn("Start dates and notes are not available in this view", did["notices"])
        self.assertIn("Start dates cannot be read or saved in this view.", did["panel"])
        self.assertTrue(did["save"])
        self.assertEqual(did["addnote"], 0)

    def test_only_drive_reads_and_the_two_kinds_of_saved_document(self):
        for key, r in self.r.items():
            with self.subTest(key):
                self.assertLessEqual(set(r["drive"]), {"Google Drive:search_files", "Google Drive:download_file_content"})
                self.assertTrue(all(w["path"] == "settings/start_dates" or w["path"].startswith("notes/n+") for w in r["writes"]))
                self.assertEqual(r["errors"], [])
                if not key[0].startswith("save") and key[0] != "cleardates":
                    self.assertEqual(r["writes"], [])

    def test_filters_offer_every_party_of_the_file(self):
        did, feed = self.r[("filters", 1400)]["did"], json.loads(FEED.read_text(encoding="utf-8"))
        for side in ("ar", "ap"):
            codes = sorted({p["code"] for p in feed[side]["parties"]} | {d["party"] for d in feed[side]["docs"]})
            self.assertEqual(len(did[side]), len(codes) + 1)
            for code in codes:
                self.assertEqual(len([o for o in did[side] if code in o]), 1, code)
        self.assertIn("DEBT-A02", did["opened"])
        self.assertEqual(len(did["shop"]), 2)

    def test_notes_lists_what_is_due_and_what_is_settled(self):
        did = self.r[("notes", 1400)]["did"]
        due, notes = did["tables"]["followTable"], did["tables"]["allNotes"]
        self.assertEqual([re.search(r"(DEBT|CRED)-[A-Z]\d\d", x).group(0) for x in due], ["DEBT-A02", "DEBT-A04", "CRED-B01"])
        self.assertEqual(len(notes), 6)
        self.assertEqual(len(did["offered"]["party"]), 1 + 5)  # every account with a note, and All
        self.assertEqual(did["settled"]["followTable"], [])
        self.assertEqual(len(did["settled"]["allNotes"]), 1)
        self.assertIn("settled doc", did["settled"]["allNotes"][0])

    def test_ask_claude_gets_the_same_answers_and_never_a_note(self):
        r = self.r[("ask", 1400)]
        self.assertEqual(r["asked"], 1)
        self.assertEqual(without_times(r["did"]["tools"]), self.before["ask_tools"])
        self.assertGreaterEqual(len(r["did"]["tools"]), 5)
        self.assertNotIn("NOTE-MARKER", json.dumps(r["did"]))

    def test_without_its_private_rules_ask_claude_is_off_and_says_so(self):
        r = self.r[("norules", 1400)]
        self.assertEqual(r["did"], {"off": True, "page": True})
        self.assertEqual(r["asked"], 0)

    def test_the_messages_when_the_file_cannot_be_read_are_the_same(self):
        for scn in ("gate", "nofolder", "nomcp", "testfeed"):
            with self.subTest(scn):
                self.assertTrue(self.r[(scn, 1400)]["appHidden"])
                old, new = (re.sub(r"(Reference: [A-Z_-]+)-\d+", r"\1", x) for x in (self.before["splash"][scn], self.r[(scn, 1400)]["splash"]))
                self.assertEqual(new, old)

    def test_no_sideways_scroll_on_a_phone_or_tablet(self):
        for width in (375, 768):
            did = self.r[("layout", width)]["did"]
            with self.subTest(width=width):
                self.assertEqual(did["width"], width)
                for name in ("Money in", "Money out", "Notes", "detail"):
                    self.assertLessEqual(did[name], width, name)


if __name__ == "__main__":
    unittest.main()
