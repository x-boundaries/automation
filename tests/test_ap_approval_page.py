"""Offline tests for the AP approvals page (dashboards/ap_approvals/approval_page.html, runbook docs/ap_approvals.md).

Two real paths, fake data only:

- Static: the page keeps the Sheet contract of n8n-workflows/shared/xb_ap_approvals.js (the same 19 Approvals
  headers, and the Suppliers and Lists headers), fixed tab names, and holds no Sheet id.
- Headless Chrome loads the real page inside iframes (1400px and 375px wide) behind
  tests/fixtures/ap_approval_page_stub.js, which stands in for claude.ai: a fake Google Drive search_files and a fake
  Google Sheets get_values / update_values. It checks that the page finds the Sheet by itself (one, zero and several
  matches, over two result pages), reads only the fixed Approvals, Suppliers and Lists tabs, never guesses, keeps
  the hidden "Use a different Sheet" choice working and visible, escapes every value from the Sheet, ticks exactly
  one cell per approve or undo, and lays out at phone width without sideways scroll and with 44px targets.
  #197 v2 (plan r2, slice R3): bills with no matching supplier come first and cannot be approved, a supplier-table
  row is added or changed from the page, a bill's AutoCount codes are changed in one cell, and a row changed under
  the page is refused.
  #292 row 88 (the dashboards' shared design): on the same made-up Sheets the page shows the same rows, totals, marks,
  links, buttons, confirmation words and messages, and writes the same cells, as the page it replaces
  (tests/fixtures/ap_approval_page_before.fake.fixture, recorded from that page at f53f0871). Every filter offers every
  value of the Sheet, and Approve all never ticks an invoice that a filter hides, even when the page stays open past
  midnight. No bill is approved or changed while the supplier table or the AutoCount lists cannot be read.

No Google Drive, Google Sheets, Claude or network access (the page's web font link may fail offline; layout uses the
fallback fonts). A missing Chrome fails the tests (set XB_CHROME to the browser path if it is not in a standard place).

Screenshots for review: python tests/test_ap_approval_page.py --shots <folder>
"""

import html as htmllib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import dashboard_embed  # noqa: E402

PAGE = ROOT / "dashboards" / "ap_approvals" / "approval_page.html"
STUB = ROOT / "tests" / "fixtures" / "ap_approval_page_stub.js"
BEFORE = ROOT / "tests" / "fixtures" / "ap_approval_page_before.fake.fixture"
SHARED = ROOT / "n8n-workflows" / "shared" / "xb_ap_approvals.js"
DOC = ROOT / "docs" / "ap_approvals.md"

ONE = "FAKEsheetONE0000000000000000000000000001"
TWO = "FAKEsheetTWO0000000000000000000000000002"
PICK = "FAKEsheetPICK000000000000000000000000003"
FIND_QUERY = "title = 'AP approvals' and mimeType = 'application/vnd.google-apps.spreadsheet' and trashed = false"

FRAMES = [
    ("one", 1400), ("zero", 1400), ("several", 1400), ("paged", 1400), ("escape", 1400), ("approve", 1400),
    ("undo", 1400), ("layout", 1400), ("pick", 1400), ("pickbad", 1400), ("pickstored", 1400), ("driveerr", 1400),
    ("nomcp", 1400), ("empty", 1400), ("demo", 1400), ("demo", 375), ("several", 375),
    ("bills", 1400), ("bills", 375), ("addsup", 1400), ("addclash", 1400), ("setcode", 1400), ("raced", 1400),
    ("supraced", 1400), ("notabs", 1400), ("supbad", 1400),
    ("crosssame", 1400), ("crossother", 1400), ("crossyes", 1400), ("crossraced", 1400), ("usedtick", 1400), ("usedraced", 1400),
    ("crosssource", 1400), ("crosssourcematch", 1400), ("editself", 1400), ("editsame", 1400),
    ("filterone", 1400), ("filterone", 375), ("filterlone", 1400), ("filterall", 1400), ("approveall", 1400), ("longnumber", 1400), ("longnumber", 375), ("markedraced", 1400),
    ("mix", 1400), ("mix", 375), ("midnight", 1400), ("nosup", 1400), ("suphead", 1400), ("nolists", 1400), ("listhead", 1400),
    ("lostsup", 1400), ("lostlists", 1400), ("lostcode", 1400), ("lostall", 1400), ("raceall", 1400), ("moved", 1400),
    ("nocode", 1400), ("doubletap", 1400), ("midnightweek", 1400), ("doubled", 1400),
    ("undoheld", 1400), ("undotwice", 1400), ("undonosup", 1400), ("undolostlists", 1400),
    ("found", 1400), ("foundbad", 1400), ("foundnolists", 1400),
    ("foundback", 1400), ("foundcreditor", 1400), ("foundtwin", 1400), ("foundrenamed", 1400), ("foundnosup", 1400),
]
READS = [{"spreadsheetId": ONE, "range": "'Approvals'"}, {"spreadsheetId": ONE, "range": "'Suppliers'"},
         {"spreadsheetId": ONE, "range": "'Lists'"}]
SUP_ROW_2 = ["courier", "", "Example Courier", "post", "400-E003", "6100-000", "TX-9", "NR-0", ""]

RUNNER = """<!doctype html><meta charset="utf-8"><body style="margin:0"><pre id="out">pending</pre><script>
var PAGE = %s, STUB = %s, FRAMES = %s, frames = [];
FRAMES.forEach(function (f) {
  var el = document.createElement("iframe");
  el.style.cssText = "display:block;border:0;width:" + f[1] + "px;height:1600px";
  el.srcdoc = "<script>window.__AP_SCENARIO = " + JSON.stringify(f[0]) + ";<\\/script><script>" + STUB + "<\\/script>" + PAGE;
  document.body.appendChild(el);
  frames.push(el);
});
var started = Date.now();
(function poll() {
  var all = frames.every(function (el) { try { return el.contentWindow.__ap_done; } catch (e) { return false; } });
  if (!all && Date.now() - started < 60000) return setTimeout(poll, 50);
  document.getElementById("out").textContent = JSON.stringify(frames.map(function (el, i) {
    var r = null; try { r = el.contentWindow.__ap_result || null; } catch (e) { r = { error: String(e) }; }
    return { scenario: FRAMES[i][0], width: FRAMES[i][1], result: r };
  }));
})();
</script>"""


def find_chrome():
    env = os.environ.get("XB_CHROME")
    if env and Path(env).is_file():
        return env
    for name in ("chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if Path(p).is_file():
            return p
    raise AssertionError("Google Chrome or Chromium is required for the page tests; set XB_CHROME to its path")


def chrome_cmd(tmp, name, *extra):
    cmd = [find_chrome(), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--hide-scrollbars", "--user-data-dir=" + str(Path(tmp) / ("profile-" + name)), *extra]
    if sys.platform.startswith("linux"):
        cmd.insert(1, "--no-sandbox")
    return cmd


def js_string(text):
    # A JSON string literal that is also safe inside an inline <script>.
    return json.dumps(text).replace("</", "<\\/")


def built_page():
    """The page as it is published: the shared parts embedded."""
    return dashboard_embed.embed(PAGE.read_text(encoding="utf-8"), ROOT)[0]


def run_chrome(tmp, frames=FRAMES, page=None, stub=None):
    """Every (scenario, width) of frames in one headless Chrome. Also used by tests/test_arap_tracker_page.py."""
    page, stub = page or built_page(), stub or STUB.read_text(encoding="utf-8")
    runner = Path(tmp) / "runner.html"
    runner.write_text(RUNNER % (js_string(page), js_string(stub), json.dumps(frames)), encoding="utf-8")
    cmd = chrome_cmd(tmp, "runner", "--window-size=1500,1200", "--virtual-time-budget=60000", "--dump-dom", runner.as_uri())
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
    start = proc.stdout.find('<pre id="out">')
    end = proc.stdout.find("</pre>", start)
    if start < 0 or end < 0:
        raise AssertionError("Chrome returned no result; stderr: " + proc.stderr[-2000:])
    text = htmllib.unescape(proc.stdout[start + len('<pre id="out">'):end])
    if text == "pending":
        raise AssertionError("the page did not finish inside Chrome's time budget")
    return json.loads(text)


# ------------------------------------------------------------------ static contract


class PageContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")
        cls.script = cls.page[cls.page.rindex("<script>"):]

    def test_headers_equal_the_shared_sheet_contract(self):
        def headers(src, name):
            m = re.search(r"const " + name + r" = \[(.*?)\];", src, re.S)
            self.assertIsNotNone(m, name + " not found")
            return re.findall(r"'([a-z0-9_]+)'", m.group(1))
        shared = SHARED.read_text(encoding="utf-8")
        self.assertEqual(headers(self.page, "HEADERS"), headers(shared, "AP_HEADERS"))
        self.assertEqual(headers(self.page, "SUP_HEADERS"), headers(shared, "AP_SUPPLIER_HEADERS"))
        self.assertEqual(headers(self.page, "LIST_HEADERS"), headers(shared, "AP_LISTS_HEADERS"))
        self.assertEqual(headers(self.page, "BILL_SOURCES"), headers(shared, "AP_BILL_SOURCES"))
        self.assertEqual(headers(self.page, "MATCH_REQUIRED"), headers(shared, "AP_MATCH_REQUIRED"))

    def test_title_and_tab_are_fixed_in_the_code_and_named_in_the_runbook(self):
        self.assertIn("const SHEET_TITLE = 'AP approvals';", self.script)
        self.assertIn("const TAB = 'Approvals';", self.script)
        self.assertIn("const SUP_TAB = 'Suppliers';", self.script)
        self.assertIn("const LIST_TAB = 'Lists';", self.script)
        self.assertNotIn("tabInput", self.page)
        doc = DOC.read_text(encoding="utf-8")
        self.assertIn("`AP approvals`", doc)
        self.assertIn("`Approvals`", doc)
        self.assertIn("`Suppliers`", doc)
        self.assertIn("`Lists`", doc)

    def test_page_holds_no_sheet_id_and_no_pasted_link_box_on_first_view(self):
        # Long id-like tokens (Google file ids are 25 to 60 characters) must not appear in the public source.
        self.assertEqual(re.findall(r"[A-Za-z0-9_-]{25,}", re.sub(r"https?://\S+", "", self.page)), [])
        self.assertNotIn("TEST_PAGE", self.page)
        self.assertNotIn("/spreadsheets/d/1", self.page)
        self.assertNotIn('id="sheetInput"', self.page)

    def test_only_the_two_connectors_and_three_tools_are_called(self):
        calls = set(re.findall(r"call\((DRIVE|SHEETS), '([a-z_]+)'", self.script))
        self.assertEqual(calls, {("DRIVE", "search_files"), ("SHEETS", "get_values"), ("SHEETS", "update_values")})
        self.assertNotIn("innerHTML", self.script)


# ------------------------------------------------------------------ Chrome: the real page behind fake connectors


class PageInChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            got = run_chrome(tmp)
        cls.r = {}
        for f in got:
            res = f["result"]
            if res is None:
                raise AssertionError(f"{f['scenario']} @ {f['width']}px did not finish")
            if res.get("error"):
                raise AssertionError(f"{f['scenario']} @ {f['width']}px failed in the page: {res['error']}")
            cls.r[(f["scenario"], f["width"])] = res

    def calls(self, scn, width=1400, server=None, tool=None):
        return [c for c in self.r[(scn, width)]["calls"]
                if (server is None or c["server"] == server) and (tool is None or c["tool"] == tool)]

    # ---- discovery
    def test_one_match_is_found_by_exact_title_and_read_on_the_fixed_tab(self):
        r = self.r[("one", 1400)]
        search = self.calls("one", server="Google Drive", tool="search_files")
        self.assertEqual(len(search), 1)
        self.assertEqual(search[0]["input"]["query"], FIND_QUERY)
        reads = self.calls("one", server="Google Sheets", tool="get_values")
        self.assertEqual([c["input"] for c in reads], READS)
        self.assertEqual(r["phase"], "ready")
        self.assertTrue(r["work"])
        self.assertEqual(r["msg"], "")
        self.assertIn("found in your Google Drive", r["sheetLine"])
        self.assertEqual(r["sheetLink"], "https://docs.google.com/spreadsheets/d/" + ONE + "/edit")
        # No box to paste a link or a tab name into on the page itself: only the hidden fallback dialog's one field
        # and the hidden supplier-table form's two text fields.
        self.assertEqual(r["inputs"], ["supLabel", "supMatch", "pickInput"])
        self.assertFalse(r["pickOpen"])

    def test_zero_matches_stop_with_a_plain_message_and_read_nothing(self):
        r = self.r[("zero", 1400)]
        self.assertEqual(r["phase"], "stopped")
        self.assertIn('No Sheet called "AP approvals" is shared with you.', r["msg"])
        self.assertIn("Use a different Sheet", r["msg"])
        self.assertIn("crit", r["msgKind"])
        self.assertFalse(r["work"])
        self.assertEqual(self.calls("zero", server="Google Sheets"), [])

    def test_several_matches_stop_list_each_copy_and_never_guess(self):
        for scn in ("several", "paged"):
            with self.subTest(scn):
                r = self.r[(scn, 1400)]
                self.assertEqual(r["phase"], "stopped")
                self.assertIn('2 Sheets are called "AP approvals".', r["msg"])
                self.assertIn("will not guess", r["msg"])
                self.assertIn("Last changed 9 Dec 2026, 16:47 SGT", r["msg"])
                for sid in (ONE, TWO):
                    self.assertIn("https://docs.google.com/spreadsheets/d/" + sid + "/edit", r["hrefs"])
                self.assertFalse(r["work"])
                self.assertIsNone(r["sheetLink"])
                self.assertEqual(self.calls(scn, server="Google Sheets"), [])
        paged = self.calls("paged", server="Google Drive")
        self.assertEqual([c["input"].get("pageToken") for c in paged], [None, "page-1"])

    def test_a_drive_error_says_what_to_do_with_its_code(self):
        r = self.r[("driveerr", 1400)]
        self.assertIn("Google Drive needs to be reconnected.", r["msg"])
        self.assertIn("Code: needs_reauth", r["msg"])
        self.assertFalse(r["work"])

    def test_without_connectors_the_page_says_so(self):
        r = self.r[("nomcp", 1400)]
        self.assertEqual(r["phase"], "stopped")
        self.assertIn("This view cannot read the Sheet.", r["msg"])

    def test_a_wrong_header_row_stops_and_names_the_column(self):
        r = self.r[("layout", 1400)]
        self.assertIn("does not have the expected layout", r["msg"])
        self.assertIn('Column "note" is missing from row 1 of the Approvals tab.', r["msg"])
        self.assertEqual(self.calls("layout", tool="update_values"), [])

    def test_an_empty_sheet_reads_as_nothing_waiting(self):
        r = self.r[("empty", 1400)]
        self.assertEqual(r["phase"], "ready")
        self.assertEqual(r["counts"], ["0", "0", "0", "0", "0"])
        self.assertIn("Nothing is waiting for approval.", r["wait"])

    # ---- the hidden fallback
    def test_use_a_different_sheet_reads_the_chosen_sheet_and_says_it_was_chosen_by_hand(self):
        r = self.r[("pick", 1400)]
        self.assertEqual(r["phase"], "ready")
        self.assertEqual(self.calls("pick", tool="get_values")[-3]["input"], {"spreadsheetId": PICK, "range": "'Approvals'"})
        self.assertEqual(r["sheetLine"], "Sheet chosen by hand in this browser")
        self.assertEqual(json.loads(r["store"]["xb-ap-approvals-pick"]), {"sheetId": PICK})
        self.assertNotIn("xb-ap-approvals-sheet", r["store"])  # the first version's pasted link is dropped

    def test_a_bad_link_is_refused_in_the_dialog(self):
        r = self.r[("pickbad", 1400)]
        self.assertTrue(r["pickOpen"])
        self.assertIn("That is not a Google Sheets link.", r["pickErr"])
        self.assertEqual(self.calls("pickbad", server="Google Sheets"), [])
        self.assertNotIn("xb-ap-approvals-pick", r["store"])

    def test_a_stored_choice_is_shown_and_can_go_back_to_automatic(self):
        r = self.r[("pickstored", 1400)]
        self.assertEqual(r["before"]["sheetLine"], "Sheet chosen by hand in this browser")
        self.assertEqual(r["before"]["calls"][0]["input"], {"spreadsheetId": PICK, "range": "'Approvals'"})
        self.assertEqual(r["sheetLine"], 'Sheet "AP approvals", found in your Google Drive')
        self.assertEqual(self.calls("pickstored", tool="get_values")[-1]["input"]["spreadsheetId"], ONE)
        self.assertNotIn("xb-ap-approvals-pick", r["store"])

    # ---- what the page shows
    def test_waiting_first_with_counts_and_plain_states(self):
        r = self.r[("demo", 1400)]
        self.assertEqual(r["layout"]["firstSection"], "Waiting for approval")
        self.assertEqual(r["counts"], ["3", "0", "1", "2", "2"])
        self.assertEqual(r["approveAll"], "Approve all 3")
        self.assertIn("Example Gear Co", r["wait"])
        self.assertIn("1,234.50", r["wait"])
        self.assertIn("Total (S$)", r["wait"])
        self.assertIn("Approved Waiting for the next sync", r["wait"])
        self.assertIn("AutoCount invoice", r["posted"])
        self.assertIn("PI-FAKE-0101 9 Dec 2026, 10:15 Matches our sales report 640.00", r["posted"])
        self.assertIn("Undo asked Waiting for the next sync.", r["posted"])
        self.assertIn("Held", r["other"])
        self.assertIn("Dry run", r["other"])
        self.assertIn("supplier code is not in AutoCount", r["other"])

    def test_values_from_the_sheet_are_shown_as_text_never_markup(self):
        r = self.r[("escape", 1400)]
        self.assertEqual(r["phase"], "ready")
        self.assertIsNone(r["xss"])
        self.assertEqual(r["imgs"], 0)
        self.assertEqual(r["bolds"], 0)
        self.assertEqual(r["scripts"], 0)
        self.assertIn('<img src=x onerror="window.__xss=1">', r["wait"])
        self.assertIn("<b>EX-1</b>", r["wait"])
        self.assertIn("<script>window.__xss=4</script>Held", r["other"])
        self.assertFalse(any(h.lower().startswith("javascript:") for h in r["hrefs"]))

    # ---- ticks: one cell per action, then read back
    def test_approve_ticks_only_the_approve_cell_of_that_row(self):
        r = self.r[("approve", 1400)]
        writes = self.calls("approve", tool="update_values")
        self.assertEqual([w["input"] for w in writes], [{"spreadsheetId": ONE, "range": "'Approvals'!J2", "values": [[True]]}])
        self.assertIn("Approved 1 invoice.", r["msg"])
        self.assertIn("good", r["msgKind"])
        self.assertEqual([r["counts"][0], r["counts"][2]], ["2", "2"])

    def test_undo_ticks_only_the_undo_cell_of_that_posted_row(self):
        r = self.r[("undo", 1400)]
        writes = self.calls("undo", tool="update_values")
        self.assertEqual([w["input"] for w in writes], [{"spreadsheetId": ONE, "range": "'Approvals'!K6", "values": [[True]]}])
        self.assertIn("Undo asked for 1 invoice.", r["msg"])

    # ---- layout
    def test_band_is_a_navy_card_like_the_hub(self):
        lay = self.r[("demo", 1400)]["layout"]
        self.assertEqual(lay["bandBg"], "rgb(15, 30, 61)")
        self.assertEqual(lay["bandRadius"], "10px")

    def test_reload_sits_on_the_right(self):
        lay = self.r[("demo", 1400)]["layout"]
        self.assertLessEqual(abs(lay["reloadRight"] - lay["shellRight"]), 1)

    def test_phone_width_has_no_sideways_scroll_and_big_full_width_buttons(self):
        for scn in ("demo", "several", "bills"):
            with self.subTest(scn):
                lay = self.r[(scn, 375)]["layout"]
                self.assertEqual(lay["innerWidth"], 375)
                self.assertLessEqual(lay["scrollWidth"], 375)
                self.assertTrue(all(w <= 375 for w in self.r[(scn, 375)]["widths"].values()), self.r[(scn, 375)]["widths"])
        lay = self.r[("demo", 375)]["layout"]
        self.assertTrue(lay["actionHeights"])
        self.assertTrue(all(h >= 44 for h in lay["actionHeights"]), lay["actionHeights"])
        self.assertTrue(all(w >= 375 - 2 * 16 - 2 * 16 - 2 for w in lay["actionWidths"]), lay["actionWidths"])
        # With a mouse the buttons take the shared design's compact height; a touch screen gets 44 px (shared stylesheet).
        self.assertTrue(all(h >= 36 for h in self.r[("demo", 1400)]["layout"]["actionHeights"]))

        bills = self.r[("bills", 375)]["layout"]
        self.assertTrue(all(h >= 44 for h in bills["actionHeights"]), bills["actionHeights"])

    # ---- v2 (#197): bills, the supplier table and the AutoCount codes
    def test_no_matching_supplier_comes_first_and_cannot_be_approved(self):
        r = self.r[("bills", 1400)]
        self.assertEqual(r["phase"], "ready")
        self.assertEqual(r["layout"]["firstSection"], "No matching supplier")
        self.assertEqual(r["counts"], ["3", "2", "0", "0", "0"])
        ids = dict(r["approveIds"])
        self.assertNotIn("energygrid-fake00000001", ids)
        self.assertNotIn("simba-fake000000000002", ids)
        self.assertIn("Example Power Pte Ltd", r["noSup"])
        self.assertIn("ADD TO SUPPLIER TABLE", r["noSup"].upper())
        self.assertIn("Or ask accounts to create creditor 400-E002 in AutoCount.", r["noSup"])
        self.assertEqual(r["addSupIds"], ["energygrid-fake00000001"])
        # The creditor-missing bill offers its one matching supplier-table row (Sheet row 3).
        self.assertEqual(r["noSupEdit"], ["3"])
        self.assertNotIn("4", r["editSupRows"])  # the consignment row is edited in the Sheet only
        self.assertEqual(self.calls("bills", tool="update_values"), [])

    def test_a_waiting_bill_shows_its_codes_and_flags_and_blocks_bad_codes(self):
        r = self.r[("bills", 1400)]
        ids = dict(r["approveIds"])
        self.assertIs(ids["courier-fake0000000003"], False)
        self.assertIs(ids["consign-fake-004"], False)
        self.assertIs(ids["town_council-fake00005"], True)  # creditor 400-E002 is not active in AutoCount
        self.assertIn("Fix first: Creditor 400-E002 is not active in AutoCount.", r["wait"])
        self.assertEqual(r["flagChips"], ["Scanned bill", "Sums do not add up", "GST is not 9%"])
        courier = r["codes"]["courier-fake0000000003"]
        self.assertEqual({k: v["options"] for k, v in courier.items()}, {
            "creditor_code": ["400-C001 \u00b7 Example Consignor", "400-E001 \u00b7 Example Power Pte Ltd", "400-E003 \u00b7 Example Courier"],
            "account_code": ["6100-000 \u00b7 Utilities", "6200-000 \u00b7 Freight"],  # inactive codes are not offered
            "tax_code": ["NR-0 \u00b7 No GST", "TX-9 \u00b7 Purchases with GST"]})
        for code, value in (("creditor_code", "400-E003"), ("account_code", "6100-000"), ("tax_code", "TX-9")):
            self.assertIn(value, courier[code]["value"])
        self.assertEqual(r["approveAll"], "Approve all 2")  # the blocked bill is left out

    def test_a_number_autocount_cannot_hold_is_marked_in_words(self):
        self.assertEqual(self.r[("longnumber", 1400)]["flagChips"], ["Number over 30 characters: key by hand"])

    def test_a_number_autocount_cannot_hold_has_no_approve_button(self):
        # #197 row 187: its question said "It will be posted into AutoCount", which never happens. No button: nothing to click or press.
        for width in (1400, 375):
            with self.subTest(width=width):
                r = self.r[("longnumber", width)]
                self.assertEqual((r["shownRows"], r["approveIds"], r["waitButtons"]), (["consign-fake-205"], [], 0))
                self.assertIn("Do not approve Accounts key it into AutoCount by hand.", r["wait"])

    def test_an_invoice_marked_while_the_page_is_open_is_not_ticked(self):
        self.assertEqual(self.ticked("markedraced"), ["J3", "J4", "J5"])
        self.assertIn("invoice EX-2001, S$10.00, because AutoCount cannot take its number: accounts key it by hand.", self.r[("markedraced", 1400)]["msg"])

    def test_add_a_mapping_writes_one_supplier_row_and_reads_it_back(self):
        r = self.r[("addsup", 1400)]
        self.assertEqual(r["form"], {"source": "energygrid", "match": "EX-REG-0001", "label": "Example Power Pte Ltd"})
        writes = [w["input"] for w in self.calls("addsup", tool="update_values")]
        self.assertEqual(writes, [{"spreadsheetId": ONE, "range": "'Suppliers'!A5:H5", "values": [
            ["energygrid", "EX-REG-0001", "Example Power Pte Ltd", "post", "400-E001", "6100-000", "TX-9", ""]]}])
        self.assertEqual(r["tabs"]["Suppliers"][4][:8],
                         ["energygrid", "EX-REG-0001", "Example Power Pte Ltd", "post", "400-E001", "6100-000", "TX-9", ""])
        self.assertIn("Added to the supplier table.", r["msg"])
        self.assertIn("good", r["msgKind"])
        self.assertEqual([c["input"]["range"] for c in self.calls("addsup", tool="get_values")][-4:],
                         ["'Suppliers'", "'Approvals'", "'Suppliers'", "'Lists'"])  # read back, then Reload

    def test_after_the_supplier_is_added_the_page_says_two_syncs_and_offers_nothing_to_add(self):
        # #197 row 152: Sync fills in the codes first and opens the bill one run later.
        two = "Approve opens after two syncs, within about 30 minutes."
        added = self.r[("addsup", 1400)]
        self.assertIn("move to Waiting at the sync after it, within about 30 minutes.", added["msg"])
        self.assertEqual([], added["addSupIds"])
        self.assertIn("Nothing to add. " + two, added["noSup"])
        self.assertIn("two syncs, within about 30 minutes", added["noSup"])
        found = self.r[("found", 1400)]
        self.assertEqual(["town_council-fake00015"], found["addSupIds"])  # the only one whose supplier-table row is missing
        self.assertEqual(1, found["noSup"].count("Nothing to add. Approve opens at the next sync, within about 15 minutes."))
        self.assertEqual(2, found["noSup"].count("clear it in the Sheet. Then " + two))
        self.assertEqual(1, found["noSup"].count("Nothing to add. " + two))  # Sync did not run yet: its note still says that the row is missing
        # A table row that has to be repaired opens nothing. Without the lists nobody knows whether AutoCount has the creditor.
        self.assertEqual(["town_council-fake00015"], self.r[("foundbad", 1400)]["addSupIds"])
        self.assertEqual(["courier-fake0000000014", "town_council-fake00015"], self.r[("foundnolists", 1400)]["addSupIds"])

    def test_a_waiting_bill_shows_the_code_that_the_supplier_table_has_instead(self):
        # Review of #197 row 149: Sync leaves the row's code alone, so the approver has to see it before Approve is pressed.
        said = "The supplier table has another code Account 6200-000 \u00b7 Freight"
        bills = re.split(r"(?=Invoice EC-00)", self.r[("found", 1400)]["wait"])[1:]
        self.assertEqual(["21", "22", "23", "24", "25"], sorted(b[13:15] for b in bills))
        for text in bills:
            with self.subTest(text[8:15]):
                shown = text[13:15] in ("21", "23", "24")  # not when the code was put right since, or was never another one
                self.assertEqual(shown, said in text, text)
                self.assertEqual(shown, "supplier table" in text, text)
                if text[13:15] == "21":
                    self.assertIn(said + " Tax code TX 9 Change codes", text)
        sync = (ROOT / "n8n-workflows" / "ap_approvals_sync.workflow.json").read_text(encoding="utf-8")
        self.assertIn("' The supplier table says ' + other.map((name) => name + ' ' + resolved.codes[name]).join(' and ') + '.'", sync)

    def test_a_code_that_the_supplier_table_no_longer_has_is_not_shown(self):
        # #197 row 153: the table was put right after the bill opened. The sync's note still names the old code, and
        # somebody who follows it changes a right code to a wrong one. That code with another supplier, for another kind of bill
        # or in another column does not count. A row that got a new name still counts, also when another row has the old name.
        for scenario, shown in (("foundback", 0), ("foundcreditor", 0), ("foundnosup", 0), ("foundrenamed", 3), ("foundtwin", 3)):
            with self.subTest(scenario):
                text = self.r[(scenario, 1400)]["wait"]
                self.assertEqual(5, text.count("Invoice EC-00"))
                self.assertEqual(shown, text.count("The supplier table has another code"), text)

    def test_a_second_row_matching_the_same_bills_is_refused(self):
        r = self.r[("addclash", 1400)]
        self.assertEqual(self.calls("addclash", tool="update_values"), [])
        self.assertIn("Row 2 (Example Courier) already matches these bills.", r["msg"])
        self.assertIn("crit", r["msgKind"])

    def test_a_registration_row_for_a_supplier_already_matched_by_sender_is_refused(self):
        # #197 row 7: a bill carries both its sender and its registration number, so the two rows would both match it.
        r = self.r[("crosssame", 1400)]
        self.assertEqual(self.calls("crosssame", tool="update_values"), [])
        self.assertIn("The supplier table was not changed.", r["msg"])
        self.assertIn("Row 5 (Example Power) already sends bills of this supplier (creditor 400-E001)", r["msg"])
        self.assertIn("billing@example.com", r["msg"])
        self.assertIn("crit", r["msgKind"])
        self.assertIsNone(r["dialog"])

    def test_a_sender_row_and_a_registration_row_of_two_suppliers_need_a_yes(self):
        r = self.r[("crossother", 1400)]
        self.assertEqual(self.calls("crossother", tool="update_values"), [])  # nothing saved before the yes
        self.assertIn("Row 5 (Example Power): matches billing@example.com, creditor 400-E001", r["dialog"])
        self.assertIn("Only save if they are two different suppliers", r["dialog"])
        yes = self.r[("crossyes", 1400)]
        self.assertEqual([w["input"] for w in self.calls("crossyes", tool="update_values")],
                         [{"spreadsheetId": ONE, "range": "'Suppliers'!A6:H6", "values": [
                             ["energygrid", "EX-REG-0001", "Example Power Two", "post", "400-E003", "6100-000", "TX-9", ""]]}])
        self.assertIn("Added to the supplier table.", yes["msg"])
        self.assertIsNone(yes["dialog"])
        # The yes covers the rows it named: a row changed meanwhile is asked about again.
        raced = self.r[("crossraced", 1400)]
        self.assertEqual(self.calls("crossraced", tool="update_values"), [])
        self.assertIn("matches accounts@example.com", raced["dialog"])

    def test_the_supplier_check_looks_only_at_rows_of_the_same_source(self):
        # #538 row 24: the Example Power row of another source sends to the same creditor by sender. It is no reason to stop,
        # and the same match value on it is not "already in the table".
        for scn, match in (("crosssource", "EX-REG-0009"), ("crosssourcematch", "billing@example.com")):
            with self.subTest(scn):
                r = self.r[(scn, 1400)]
                self.assertEqual([w["input"] for w in self.calls(scn, tool="update_values")],
                                 [{"spreadsheetId": ONE, "range": "'Suppliers'!A6:H6", "values": [
                                     ["town_council", match, "Example Power Council", "post", "400-E001", "6100-000", "TX-9", ""]]}])
                self.assertIsNone(r["dialog"])
                self.assertIn("Added to the supplier table.", r["msg"])

    def test_an_edited_supplier_row_is_not_compared_with_itself(self):
        # #538 row 24: the row's own old match value is not another row, whether the match changes or stays.
        for scn, match, label in (("editself", "EX-REG-0001", "Example Power"), ("editsame", "billing@example.com", "Example Power Renamed")):
            with self.subTest(scn):
                r = self.r[(scn, 1400)]
                self.assertEqual([w["input"] for w in self.calls(scn, tool="update_values")],
                                 [{"spreadsheetId": ONE, "range": "'Suppliers'!A5:H5", "values": [
                                     ["energygrid", match, label, "post", "400-E001", "6100-000", "TX-9", ""]]}])
                self.assertIsNone(r["dialog"])
                self.assertIn("Supplier-table row 5 changed.", r["msg"])

    def test_a_bill_whose_tick_was_refused_cannot_be_approved_before_the_next_sync(self):
        # #197 row 9: a tick set before the sync has seen the cleared box would never be sent.
        r = self.r[("usedtick", 1400)]
        self.assertEqual(dict(r["approveIds"]), {"courier-fake0000000003": True, "courier-fake0000000007": False,
                                                 "courier-fake0000000008": False})
        self.assertIn("The last tick was not sent. Approve opens after the next sync, within about 15 minutes.", r["wait"])
        self.assertIn("Not sent Not sent for posting: tax_code ZZ", r["wait"])  # the ticked one is not called approved
        self.assertEqual(r["approveAll"], "Approve all 2")
        self.assertEqual(r["counts"][2], "0")
        raced = self.r[("usedraced", 1400)]
        self.assertEqual(self.calls("usedraced", tool="update_values"), [])
        self.assertIn("its last tick was not sent", raced["msg"])

    def test_the_page_knows_the_notes_the_sync_writes(self):
        sync = (ROOT / "n8n-workflows" / "ap_approvals_sync.workflow.json").read_text(encoding="utf-8")
        page = PAGE.read_text(encoding="utf-8")
        for words in ("Not sent for posting: ", "This tick is not used again"):
            self.assertIn("'" + words, sync)
            self.assertIn("'" + words, page)
        self.assertIn("'Supplier found (' + label + ') at ' + at + ': ", sync)
        self.assertIn("), but a box is ticked: clear Approve and Undo.", sync)
        self.assertIn(r"/^Supplier found \(.*\) at /.test(note)", page)

    # ---- the new design against the page it replaces (#292 row 88)
    def test_same_rows_words_and_writes_as_the_page_it_replaces(self):
        before = json.loads(BEFORE.read_text(encoding="utf-8"))
        self.assertEqual(len(before), 15)
        for scn, old in before.items():
            r = self.r[(scn, 1400)]
            with self.subTest(scn):
                self.assertEqual(r["counts"], old["counts"])
                self.assertEqual(r["approveAll"], old["approveAll"])
                self.assertEqual(r["msg"], old["msg"])
                self.assertEqual(r["rows"], old["rows"])
                self.assertEqual(r["dialogs"], old["dialogs"])
                self.assertEqual({row: {c: len(v["options"]) for c, v in codes.items()} for row, codes in r["codes"].items()},
                                 {row: {c: n for c, n in codes.items()} for row, codes in old["codes"].items()})
                self.assertEqual([c["input"] for c in self.calls(scn, tool="update_values")], old["writes"])

    def test_looking_around_reads_and_writes_nothing(self):
        for (scn, width), r in self.r.items():
            with self.subTest(scn, width=width):
                self.assertEqual(r["callsAfter"], len(r["calls"]))

    def test_filters_offer_every_value_the_sheet_has(self):
        for scn in ("demo", "bills", "usedtick"):
            with self.subTest(scn):
                r, rows = self.r[(scn, 1400)], self.r[(scn, 1400)]["tabs"]["Approvals"][1:]
                names = [o.rstrip("0123456789") for o in r["offered"]["supplier"]]
                self.assertEqual(names, ["All suppliers"] + sorted({x[1] for x in rows}))
                self.assertEqual(len(r["offered"]["source"]) - 1, len({x[0].split("-")[0] for x in rows}))
        self.assertEqual(self.r[("bills", 1400)]["offered"]["check"], ["All invoices", "Something to check", "Nothing to check",
                         "A code to fix", "GST is not 9%", "Scanned bill", "Sums do not add up"])
        self.assertEqual(self.r[("demo", 1400)]["offered"]["status"], ["All", "Dry run1", "Held1"])

    # ---- Approve all takes only what is on screen
    def test_approve_all_without_a_filter_ticks_every_ready_invoice(self):
        r = self.r[("approveall", 1400)]
        self.assertEqual([w["input"]["range"] for w in self.calls("approveall", tool="update_values")],
                         ["'Approvals'!J2", "'Approvals'!J3", "'Approvals'!J4", "'Approvals'!J5"])
        self.assertIn("These are the 4 on screen.", r["allDialog"])
        self.assertNotIn("filter", r["allDialog"])

    def test_approve_all_leaves_out_an_invoice_marked_do_not_approve(self):
        # #197 row 183: the fifth invoice on screen has a number that AutoCount cannot hold.
        r = self.r[("approveall", 1400)]
        self.assertEqual([x[9] for x in r["tabs"]["Approvals"][1:]], [True, True, True, True, False])
        self.assertIn("These are the 4 on screen.", r["allDialog"])
        self.assertNotIn("EX-2005", r["allDialog"])
        self.assertIn("Approved 4 invoices.", r["msg"])
        self.assertIsNone(self.r[("longnumber", 1400)]["approveAll"])

    def test_approve_all_says_what_is_on_screen_and_what_a_filter_hides(self):
        for width in (1400, 375):
            with self.subTest(width=width):
                r = self.r[("filterone", width)]
                self.assertEqual(r["shownRows"], ["consign-fake-201", "consign-fake-203"])
                self.assertEqual(r["approveAll"], "Approve all 2 on screen")
                self.assertEqual(r["hiddenNote"], "A filter hides 2 more invoices ready to approve. Approve all leaves them out.")
        self.assertEqual(self.r[("filterone", 1400)]["counts"][0], "4")  # the counts are of the whole Sheet
        # One invoice left on screen: it has its own button, so there is no Approve all and nothing said about it.
        lone = self.r[("filterlone", 1400)]
        self.assertEqual((lone["shownRows"], lone["approveAll"], lone["hiddenNote"]), (["consign-fake-204"], None, None))

    def test_approve_all_never_ticks_a_hidden_invoice(self):
        r = self.r[("filterall", 1400)]
        self.assertEqual([w["input"] for w in self.calls("filterall", tool="update_values")],
                         [{"spreadsheetId": ONE, "range": "'Approvals'!J2", "values": [[True]]},
                          {"spreadsheetId": ONE, "range": "'Approvals'!J4", "values": [[True]]}])
        self.assertEqual([x[9] for x in r["tabs"]["Approvals"][1:]], [True, False, True, False])
        self.assertIn("These are the 2 on screen. A filter hides 2 more invoices ready to approve. Approve all leaves them out.", r["allDialog"])
        for hidden in ("SO-2002", "TT-2004"):
            self.assertNotIn(hidden, r["allDialog"])
        self.assertIn("Approved 2 invoices.", r["msg"])

    def ticked(self, scn):
        return [w["input"]["range"].split("!")[1] for w in self.calls(scn, tool="update_values")]

    def test_approve_all_after_midnight_takes_the_rows_that_were_drawn(self):
        # Read on 24 Dec at 23:50 with "Past due" on; pressed an hour later, when the row due on 24 Dec is past due too.
        r = self.r[("midnight", 1400)]
        self.assertIn("These are the 2 on screen. A filter hides 4 more invoices ready to approve.", r["allDialog"])
        self.assertNotIn("EX-3003", r["allDialog"])
        self.assertEqual(self.ticked("midnight"), ["J2", "J3"])
        self.assertIn("Approved 2 invoices.", r["msg"])

    def test_approve_all_after_midnight_keeps_a_drawn_row_whose_due_choice_changed(self):
        # "Next 7 days" shows the row due on 24 Dec. An hour later it is past due, but it is still on screen, so it is taken.
        r = self.r[("midnightweek", 1400)]
        self.assertIn("These are the 2 on screen.", r["allDialog"])
        self.assertIn("EX-3003", r["allDialog"])
        self.assertEqual(self.ticked("midnightweek"), ["J4", "J5"])
        self.assertIn("Approved 2 invoices.", r["msg"])

    def test_every_filter_shows_its_rows_and_approve_all_follows(self):
        # Today is 24 Dec 2026: the 23rd is past due, the 31st is the last of the next 7 days, 1 Jan is later.
        want = {"Past due": ("301 302", 2), "Next 7 days": ("303 304", 2), "Later": ("305", 1), "No due date": ("306", 1),
                "Consignment": ("301 303 305 306", 4), "Courier": ("302 304", 2),
                "Something to check": ("302 305", 2), "Nothing to check": ("301 303 304 306", 4),
                "Sums do not add up": ("302", 1), "Sales report check": ("305", 1)}
        for width in (1400, 375):
            mix = self.r[("mix", width)]["mix"]
            for words, (rows, n) in want.items():
                with self.subTest(words, width=width):
                    self.assertEqual(mix[words], {"rows": rows, "all": "Approve all %d on screen" % n if n > 1 else None})
            self.assertEqual(mix["late"], ["307 Past due", "301 Past due", "302 Past due"])

    def test_no_bill_is_approved_or_changed_without_both_tables(self):
        # A missing tab or a renamed header, of either table: bills are on hold, consignment invoices go on.
        for scn, why in (("nosup", "the supplier table"), ("suphead", "the supplier table"),
                         ("nolists", "the AutoCount lists"), ("listhead", "the AutoCount lists")):
            with self.subTest(scn):
                r = self.r[(scn, 1400)]
                self.assertEqual(self.ticked(scn), ["J2", "J4", "J6", "J7"])
                self.assertIn("These are the 4 on screen.", r["allDialog"])
                self.assertEqual(dict(r["approveIds"]), {"courier-fake0000000302": True, "courier-fake0000000304": True})
                self.assertEqual(r["codesIds"], [])
                self.assertIn("Bills are on hold: " + why + " could not be read.", r["wait"])
                self.assertIn("bills cannot be changed or approved here until this is fixed", r["tablesMsg"])

    def test_a_table_lost_while_the_page_is_open_stops_the_write(self):
        for scn, why in (("lostsup", "the supplier table"), ("lostlists", "the AutoCount lists"), ("lostcode", "the supplier table")):
            with self.subTest(scn):
                self.assertEqual(self.ticked(scn), [])
                self.assertIn("because " + why + " could not be read.", self.r[(scn, 1400)]["msg"])
        self.assertEqual(self.ticked("lostall"), ["J2", "J4", "J6", "J7"])
        self.assertIn("Not ticked: Example Courier invoice EC-3002", self.r[("lostall", 1400)]["msg"])

    def test_buttons_that_need_the_lists_are_off_without_them(self):
        for scn in ("nolists", "listhead"):
            with self.subTest(scn):
                r = self.r[(scn, 1400)]
                self.assertEqual((r["addSupOff"], r["editOff"]), ([True, True], [True, True]))
        self.assertEqual((self.r[("mix", 1400)]["addSupOff"], self.r[("mix", 1400)]["editOff"]), ([False, False], [False, False]))

    def test_a_changed_total_or_a_row_no_longer_waiting_is_refused(self):
        r = self.r[("raceall", 1400)]
        self.assertEqual(self.ticked("raceall"), ["J3", "J5", "J7"])
        self.assertIn("invoice EX-3001, S$10.00, because its total changed since you looked.", r["msg"])
        self.assertIn("invoice EX-3003, S$30.00, because it is no longer waiting", r["msg"])
        self.assertIn("invoice TT-3005, S$50.00, because it is no longer waiting (now HELD).", r["msg"])
        self.assertIn("Approved 3 invoices.", r["msg"])

    def test_a_row_that_is_in_the_sheet_twice_is_never_ticked(self):
        r = self.r[("doubled", 1400)]
        self.assertEqual(self.ticked("doubled"), ["J3", "J4", "J5", "J6", "J7"])
        self.assertIn("invoice EX-3001, S$10.00, because the row is missing or doubled in the Sheet.", r["msg"])

    def test_an_undo_is_refused_when_the_invoice_is_no_longer_posted(self):
        for scn, now in (("undoheld", "HELD"), ("undotwice", "POSTED")):
            with self.subTest(scn):
                self.assertEqual(self.ticked(scn), [])
                self.assertIn(f"invoice EC-3009, S$90.00, because it is no longer posted (now {now}).", self.r[(scn, 1400)]["msg"])

    def test_an_undo_needs_neither_table(self):
        # The sync cancels a posted bill without the supplier table or the lists.
        for scn in ("undonosup", "undolostlists"):
            with self.subTest(scn):
                self.assertEqual(self.ticked(scn), ["K10"])
                self.assertIn("Undo asked for 1 invoice.", self.r[(scn, 1400)]["msg"])

    def test_a_row_that_moved_while_writing_is_reported(self):
        r = self.r[("moved", 1400)]
        self.assertEqual(self.ticked("moved"), ["J5"])
        self.assertIn("Check the Sheet now.", r["msg"])
        self.assertIn("Sheet row 5 was ticked for Example Courier invoice EC-3004", r["msg"])
        self.assertIn("that row now holds Test Trail Supplies invoice TT-3005", r["msg"])
        self.assertNotIn("Approved 1", r["msg"])

    def test_a_supplier_row_needs_all_three_codes(self):
        self.assertEqual(self.r[("nocode", 1400)]["form"], {"#supCreditorBar": "Creditor is empty", "#supAccountBar": "Account is empty",
                                                            "#supTaxBar": "Tax code is empty"})
        self.assertEqual(self.calls("nocode", tool="update_values"), [])

    def test_a_double_tap_never_confirms(self):
        self.assertEqual(self.r[("doubletap", 1400)]["form"], {"open": True, "calls": 0})
        self.assertEqual(self.ticked("doubletap"), ["J5"])  # a press after half a second does

    def test_posted_and_held_show_the_due_date_and_what_was_odd(self):
        for width in (1400, 375):
            r = self.r[("mix", width)]
            with self.subTest(width=width):
                self.assertIn("19 Dec 2026", r["posted"])
                self.assertIn("29 Dec 2026", r["posted"])
                self.assertIn("Sums do not add up GST is not 9% Scanned bill Total much higher than usual", r["posted"])
                self.assertIn("18 Dec 2026", r["other"])
                self.assertNotIn("Past due", r["posted"] + r["other"])  # nothing is late once it is posted or held
                self.assertEqual(r["lists"], "AutoCount lists as at 9 Dec 2026, 09:45")
        self.assertIsNone(self.r[("nolists", 1400)]["lists"])

    def test_a_refused_undo_says_so_and_why(self):
        words = "Undo refused (undo_fake_reason): the PI is still in AutoCount. Clear Undo, then tick it again to retry."
        posted = self.r[("mix", 1400)]["posted"]
        self.assertEqual(posted.count(words), 2)
        self.assertEqual(posted.count("Undo refused Clear Undo in the Sheet."), 1)
        self.assertEqual(posted.count("Undo is cleared. Wait for the next sync, within about 15 minutes, before you ask again."), 1)
        self.assertNotIn("Undo asked", posted)
        sync = (ROOT / "n8n-workflows" / "ap_approvals_sync.workflow.json").read_text(encoding="utf-8")
        self.assertIn("note: 'Undo refused (' + r.reason + ')", sync)

    def test_codes_sent_that_are_not_the_rows_are_shown(self):
        # #197 row 126: the note names the codes that were sent; the page shows those that differ from the row's now.
        account = "Account 6200-000 \u00b7 Freight The row now shows 6100-000"
        # A code may hold a space, and even the word "and" (row 130): it is shown whole, and TX 9 is what the row still has.
        said = {"posted": "Sent with other codes " + account,
                "other": "Sent with other codes Creditor 400 E and 9 The row now shows 400-E003 " + account}
        for width in (1400, 375):
            r = self.r[("mix", width)]
            with self.subTest(width=width):
                self.assertEqual((1, 1), tuple(r[view].count(said[view]) for view in ("posted", "other")), (r["posted"], r["other"]))
                self.assertEqual((1, 1), (r["posted"].count("Sent with"), r["other"].count("Sent with")))
                self.assertNotIn("Tax code TX-9 \u00b7", r["posted"])  # put back since: no difference to show
                self.assertNotIn("Tax code TX", r["other"])
        # The words are the sync's own.
        sync = (ROOT / "n8n-workflows" / "ap_approvals_sync.workflow.json").read_text(encoding="utf-8")
        for words in ("It was sent with ", ", not with what this row shows now."):
            self.assertIn(words, sync)

    def test_change_a_code_then_approve(self):
        r = self.r[("setcode", 1400)]
        writes = [w["input"] for w in self.calls("setcode", tool="update_values")]
        self.assertEqual(writes, [{"spreadsheetId": ONE, "range": "'Approvals'!Q4", "values": [["6200-000"]]},
                                  {"spreadsheetId": ONE, "range": "'Approvals'!J4", "values": [[True]]}])
        row4 = r["tabs"]["Approvals"][3]
        self.assertEqual((row4[16], row4[9]), ("6200-000", True))
        self.assertIn("Approved 1 invoice.", r["msg"])

    def test_a_row_changed_under_the_page_is_refused(self):
        r = self.r[("raced", 1400)]
        self.assertEqual(self.calls("raced", tool="update_values"), [])
        self.assertIn("Nothing was ticked.", r["msg"])
        self.assertIn("its AutoCount codes changed since you looked", r["msg"])
        s = self.r[("supraced", 1400)]
        self.assertEqual(self.calls("supraced", tool="update_values"), [])
        self.assertIn("Supplier-table row 2 was changed in the Sheet since you opened it.", s["msg"])
        self.assertEqual(s["tabs"]["Suppliers"][1], ["courier", "", "Changed By Someone", *SUP_ROW_2[3:]])

    def test_supplier_rows_the_workflows_refuse_are_flagged_on_the_page(self):
        # Same checks as apReadSuppliers: a row Add Row and Sync refuse (AP_SUPPLIERS_INVALID) never looks usable.
        r = self.r[("supbad", 1400)]
        self.assertEqual(r["phase"], "ready")
        sup = r["sup"].upper()  # chips are shown in capitals
        for label, problem in (("Bad No GST Code", "Fix: no-GST tax code"), ("Bad Match Value", "Fix: match value"),
                               ("Bad Consignor Account", "Fix: account code")):
            with self.subTest(label):
                at = sup.index(label.upper())
                self.assertIn(problem.upper(), sup[at:sup.find(" EDIT", at)])
        self.assertEqual(sup.count("FIX: "), 3)  # the three good rows stay clean
        self.assertEqual(self.calls("supbad", tool="update_values"), [])

    def test_without_the_new_tabs_consignment_still_works(self):
        r = self.r[("notabs", 1400)]
        self.assertEqual(r["phase"], "ready")
        self.assertIn("The supplier table or the AutoCount lists could not be read.", r["tablesMsg"])
        self.assertIn("The Suppliers tab is missing or cannot be read.", r["tablesMsg"])
        self.assertEqual([w["input"] for w in self.calls("notabs", tool="update_values")],
                         [{"spreadsheetId": ONE, "range": "'Approvals'!J2", "values": [[True]]}])


# ------------------------------------------------------------------ screenshots for review (not part of the test run)


SHOT_PAGE = """<script>window.__AP_SCENARIO = %s;</script><script>%s</script>%s"""


def write_screenshots(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    page, stub = built_page(), STUB.read_text(encoding="utf-8")
    shots = [("demo", 1400, 1500, "desktop"), ("demo", 375, 3300, "phone"), ("several", 375, 900, "phone-several"),
             ("zero", 1400, 700, "desktop-zero"), ("bills", 1400, 2400, "desktop-bills"), ("bills", 375, 4400, "phone-bills")]
    with tempfile.TemporaryDirectory() as tmp:
        for scn, width, height, name in shots:
            src = Path(tmp) / (name + ".html")
            inner = SHOT_PAGE % (json.dumps(scn), stub, page)
            # An iframe of exactly the width, so the page's viewport is that width even where headless Chrome keeps
            # its window wider than a phone.
            src.write_text('<!doctype html><meta charset="utf-8"><body style="margin:0"><iframe style="border:0;display:block;'
                           'width:%dpx;height:%dpx" srcdoc="%s"></iframe>' % (width, height, htmllib.escape(inner, quote=True)),
                           encoding="utf-8")
            target = out / (name + ".png")
            cmd = chrome_cmd(tmp, name, "--window-size=%d,%d" % (width, height), "--virtual-time-budget=10000",
                             "--screenshot=" + str(target), src.as_uri())
            subprocess.run(cmd, capture_output=True, timeout=120)
            print(target, "written" if target.is_file() else "MISSING")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--shots":
        write_screenshots(sys.argv[2])
    else:
        unittest.main()
