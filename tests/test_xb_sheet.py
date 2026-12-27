"""Offline tests for dashboards/shared/xb_sheet.js: reading a Google Sheet and adding rows to it with the viewer's own
connections (#292 row 183). A made-up connector stands in for claude.ai; no network. A missing Node fails the tests."""

import base64
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "shared" / "xb_sheet.js"
DRIVER = r"""
const S = require(process.argv[1]), job = JSON.parse(require("fs").readFileSync(0, "utf8"));
// answers: what the connector gives, one after the other; { error } is thrown.
async function one(c) {
  const calls = [], waits = [], left = (c.answers || []).slice();
  const link = S.link({ callTool: async (server, tool, input, opts) => { calls.push({ server, tool, input, opts }); const a = left.shift(); if (a && a.error) throw a.error; return a; } }, { sleep: async (ms) => { waits.push(ms); } });
  try { return { value: await link[c.fn](...c.args), calls, waits }; } catch (e) { return { error: e, calls, waits }; }
}
(async () => {
  const out = [];
  for (const c of job) out.push(S[c.fn] && c.fn !== "link" ? { value: S[c.fn](...c.args) } : await one(c));
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { process.stderr.write(String(e.stack || e)); process.exit(1); });
"""


def run(*cases):
    p = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps(cases), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class Cells(unittest.TestCase):
    def test_a_csv_file_gives_the_cells_as_they_are(self):
        (r,) = run({"fn": "cells", "args": ['\ufeffa,b,c\r\n1,"x, ""y""",\r\n,,\r\n2,"two\nlines",z']})
        self.assertEqual(r["value"], [["a", "b", "c"], ["1", 'x, "y"', ""], ["", "", ""], ["2", "two\nlines", "z"]])

    def test_cells_copied_in_excel(self):
        (r,) = run({"fn": "cells", "args": ["1,200.00\t 5 \r\n\t7\r\n", "\t"]})
        self.assertEqual(r["value"], [["1,200.00", " 5 "], ["", "7"]])

    def test_the_gap_is_the_first_empty_row_with_rows_under_it(self):
        got = run(*({"fn": "gap", "args": [rows]} for rows in (
            [["h"], ["1"], ["2"]], [["h"], ["1"], [], [""]], [["h"], ["1"], [], ["  ", None], ["2"], [], ["3"]], [])))
        self.assertEqual([r["value"] for r in got], [0, 0, 3, 0])


class Connector(unittest.TestCase):
    def test_a_tab_is_read_through_google_sheets_and_the_first_tab_through_google_drive(self):
        tab, empty, look = run(
            {"fn": "rows", "args": ["SHEET", "Targets"], "answers": [{"payload": {"range": "x", "values": [["a", "b"], ["1"]]}}]},
            {"fn": "rows", "args": ["SHEET", "Targets"], "answers": [{"payload": {"range": "x"}}]},
            {"fn": "look", "args": ["SHEET"], "answers": [{"payload": {"content": b64("a,b\n1,\u00e9\n"), "mimeType": "text/csv"}}]})
        self.assertEqual(tab["value"], [["a", "b"], ["1"]])
        self.assertEqual([(c["server"], c["tool"], c["input"]) for c in tab["calls"]], [("Google Sheets", "get_values", {"spreadsheetId": "SHEET", "range": "'Targets'"})])
        self.assertEqual(tab["calls"][0]["opts"], {"cache": False}, "never an old copy")
        self.assertEqual(empty["value"], [])
        self.assertEqual(look["value"], [["a", "b"], ["1", "\u00e9"]])
        self.assertEqual([(c["server"], c["tool"], c["input"]) for c in look["calls"]], [("Google Drive", "download_file_content", {"fileId": "SHEET", "exportMimeType": "text/csv"})])

    def test_an_answer_that_is_not_rows_is_refused(self):
        got = run({"fn": "rows", "args": ["S", "T"], "answers": [{"payload": "sorry"}]}, {"fn": "rows", "args": ["S", "T"], "answers": [{"payload": {"values": "x"}}]},
                  {"fn": "look", "args": ["S"], "answers": [{"payload": {"message": "sorry"}}]})
        self.assertEqual([r["error"]["code"] for r in got], ["tool_error"] * 3)

    def test_a_read_is_tried_once_more_and_adding_rows_never_is(self):
        slow = {"error": {"code": "server_unavailable", "retryable": True, "retryAfterMs": 4000}}
        ok = {"payload": {"values": [["a"]]}}
        read, twice, add, refused = run(
            {"fn": "rows", "args": ["S", "T"], "answers": [slow, ok]}, {"fn": "rows", "args": ["S", "T"], "answers": [slow, slow, ok]},
            {"fn": "add", "args": ["S", "T", [["1"]]], "answers": [slow, ok]}, {"fn": "rows", "args": ["S", "T"], "answers": [{"error": {"code": "tool_error", "message": "no"}}, ok]})
        self.assertEqual((read["value"], read["waits"], len(read["calls"])), ([["a"]], [4000], 2))
        self.assertEqual((twice["error"]["code"], len(twice["calls"])), ("server_unavailable", 2))
        self.assertEqual((add["error"], len(add["calls"])), ({"code": "server_unavailable", "svc": "Google Sheets"}, 1))
        self.assertEqual((refused["error"], len(refused["calls"])), ({"code": "tool_error", "message": "no", "svc": "Google Sheets"}, 1))

    def test_rows_are_added_at_the_end_500_at_a_time(self):
        rows = [[str(i)] for i in range(501)]
        (r,) = run({"fn": "add", "args": ["SHEET", "Targets", rows], "answers": [{"payload": {}}, {"payload": {}}]})
        self.assertEqual([(c["tool"], c["input"]["range"], len(c["input"]["values"])) for c in r["calls"]], [("append_values", "'Targets'!A1", 500), ("append_values", "'Targets'!A1", 1)])
        self.assertEqual(sum((c["input"]["values"] for c in r["calls"]), []), rows)

    def test_what_went_wrong_is_said_in_plain_words(self):
        known, unknown, own = run({"fn": "trouble", "args": [{"code": "needs_reauth", "svc": "Google Sheets"}, "Edit"]}, {"fn": "trouble", "args": [None, "Reload"]},
                                  {"fn": "trouble", "args": [{"code": "sheet_layout", "message": "Row 1 is not the titles."}, "Reload"]})
        self.assertEqual(known["value"], {"title": "Google Sheets needs to be reconnected.", "detail": "Reconnect Google Sheets in claude.ai Settings > Connectors, then select Edit."})
        self.assertEqual(unknown["value"]["title"], "The connection could not be reached.")
        self.assertEqual(own["value"]["detail"], "Row 1 is not the titles.")


if __name__ == "__main__":
    unittest.main()
