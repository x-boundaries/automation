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
PAGE = ROOT / "dashboards" / "ap_approvals" / "approval_page.html"
STUB = ROOT / "tests" / "fixtures" / "ap_approval_page_stub.js"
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


def run_chrome(tmp, frames=FRAMES):
    page, stub = PAGE.read_text(encoding="utf-8"), STUB.read_text(encoding="utf-8")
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
        cls.script = cls.page[cls.page.index("<script>"):]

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
        self.assertEqual(r["inputs"], ["supMatch", "supLabel", "pickInput"])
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
        self.assertIn("S$1,234.50", r["wait"])
        self.assertIn("APPROVED Waiting for the next sync", r["wait"])
        self.assertIn("AutoCount PI PI-FAKE-0101", r["posted"])
        self.assertIn("UNDO ASKED Waiting for the next sync.", r["posted"])
        self.assertIn("HELD", r["other"])
        self.assertIn("DRY RUN", r["other"])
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
        lay = self.r[("demo", 375)]["layout"]
        self.assertTrue(lay["actionHeights"])
        self.assertTrue(all(h >= 44 for h in lay["actionHeights"]), lay["actionHeights"])
        self.assertTrue(all(w >= 375 - 2 * 16 - 2 * 16 - 2 for w in lay["actionWidths"]), lay["actionWidths"])
        self.assertTrue(all(h >= 44 for h in self.r[("demo", 1400)]["layout"]["actionHeights"]))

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
        self.assertIn("3", r["editSupRows"])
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
        courier = {s["code"]: s for s in r["selects"] if s["row"] == "courier-fake0000000003"}
        self.assertEqual({k: v["value"] for k, v in courier.items()},
                         {"creditor_code": "400-E003", "account_code": "6100-000", "tax_code": "TX-9"})
        self.assertNotIn("6300-000", courier["account_code"]["options"])  # inactive accounts are not offered
        self.assertNotIn("400-E002", courier["creditor_code"]["options"])
        self.assertEqual(r["approveAll"], "Approve all 2")  # the blocked bill is left out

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

    def test_a_bill_whose_tick_was_refused_cannot_be_approved_before_the_next_sync(self):
        # #197 row 9: a tick set before the sync has seen the cleared box would never be sent.
        r = self.r[("usedtick", 1400)]
        self.assertEqual(dict(r["approveIds"]), {"courier-fake0000000003": True, "courier-fake0000000007": False,
                                                 "courier-fake0000000008": False})
        self.assertIn("The last tick was not sent. Approve opens after the next sync, within about 15 minutes.", r["wait"])
        self.assertIn("NOT SENT Not sent for posting: tax_code ZZ", r["wait"])  # the ticked one is not called approved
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
    page, stub = PAGE.read_text(encoding="utf-8"), STUB.read_text(encoding="utf-8")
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
