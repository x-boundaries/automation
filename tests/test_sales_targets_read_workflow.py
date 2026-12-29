"""Offline tests for n8n-workflows/sales_targets_read.workflow.json (`Sales Targets - Read`, #292 row 184).

The committed export is walked step by step along its own connections, as in tests/test_reorder_levels_read_workflow.py:
Code steps run as n8n 3.6.4 runs them, expressions are evaluated as written, and Google is a made-up Sheet that answers
only the ranges it is asked for. The answer then goes through the real job (scripts/sales_weekly.py) and must mean the
same as on the Hub's page (tests/fixtures/sales_targets.fake.fixture). Nothing here imports, activates or runs a workflow.
"""

import json
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT / "scripts", ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import sales_weekly as sw  # noqa: E402
import test_reorder_levels_read_workflow as walks  # noqa: E402

EXPORT = ROOT / "n8n-workflows" / "sales_targets_read.workflow.json"
WORKFLOW = json.loads(EXPORT.read_text(encoding="utf-8"))
NODES = {n["name"]: n for n in WORKFLOW["nodes"]}
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "sales_targets.fake.fixture").read_text(encoding="utf-8"))
TITLES = FIXTURE["rows"][0]
RUN_ID = "sw-20270104T090000-a1b2c3"
HOOK = {"webhook_url": "x", "auth_header_name": "X-Fake", "secret_credential_target": "x", "timeout_seconds": 20}


def request(**over):
    return dict({"schema": sw.TARGETS_REQUEST_SCHEMA, "run_id": RUN_ID}, **over)


class Google:
    """The Sheets API for one made-up tab. As the real one, it leaves out empty cells at the end of a row and empty rows at
    the end. `answer` replaces the whole answer."""

    def __init__(self, rows, answer=None):
        self.rows, self.answer, self.urls = rows, answer, []

    def get(self, url):
        self.urls.append(url)
        if self.answer is not None:
            return self.answer
        query = parse_qs(urlsplit(url).query)
        assert urlsplit(url).path.endswith("/values:batchGet") and query["majorDimension"] == ["ROWS"], url
        ranges = []
        for wanted in query["ranges"]:
            first, top, last, bottom = re.fullmatch(r"'Targets'!([A-Z])(\d*):([A-Z])(\d*)", wanted).groups()
            rows = [list(row[ord(first) - 65:ord(last) - 64]) for row in self.rows[int(top or 1) - 1:int(bottom or len(self.rows))]]
            for row in rows:
                while row and row[-1] in ("", None):
                    row.pop()
            while rows and not rows[-1]:
                rows.pop()
            ranges.append(dict({"range": wanted, "majorDimension": "ROWS"}, **({"values": rows} if rows else {})))
        return {"statusCode": 200, "body": {"spreadsheetId": "x", "valueRanges": ranges}}


class ReaderTests(unittest.TestCase):
    @staticmethod
    def planned(rows, body=None, headers=None, answer=None):
        return walks.Walk(Google(rows, answer), body if body is not None else request(), headers, WORKFLOW)

    def call(self, rows, **more):
        self.walk = self.planned(rows, **more)
        walks.run_walks([self.walk])
        return self.walk.status, self.walk.answer

    def problems(self, cases):
        """`cases`: [(status, reason, how many Google answers were asked for, walk)]."""
        walks.run_walks([walk for *_, walk in cases])
        for n, (status, reason, asked, walk) in enumerate(cases):
            with self.subTest(case=n, reason=reason):
                self.assertEqual((walk.status, walk.answer, walk.path[-1], len(walk.google.urls)),
                                 (status, {"ok": False, "reason": reason}, "Respond Problem", asked))

    def test_the_job_reads_the_made_up_sheet_as_the_page_does(self):
        """Both sides of the contract, end to end: the job's own question in, the job's own check of the answer."""
        now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0)

        def fetcher(url, headers, body, timeout):
            status, answer = self.call(FIXTURE["rows"], body=json.loads(body))
            return status, json.dumps(answer).encode()
        book = sw.read_targets(HOOK, RUN_ID, now, fetcher=fetcher, cred_reader=lambda target: "FAKE")
        self.assertEqual((book.problem, book.bad_rows), (None, FIXTURE["bad_rows"]))
        for key, cents in FIXTURE["targets_cents"].items():
            self.assertEqual(book.of(*key.split("|")) * 100, cents, key)
        for month, cents in FIXTURE["month_totals_cents"].items():
            total = book.total(month)
            self.assertEqual(total if total is None else total * 100, cents, month)

    def test_rows_come_back_as_text_with_their_sheet_row(self):
        rows = [TITLES, ["2027", "1", "Shopee", "30,500", "none", "u-one", "", ""], ["", "", "", "", "", "u-two"], [],
                ["2027", "2", "Shopee", "x" * 41, "none"], ["2027"], [" ", "", "", "none", ""]]
        status, answer = self.call(rows)
        self.assertEqual((status, set(answer)), (200, {"ok", "schema", "run_id", "read_at", "rows"}))
        self.assertEqual((answer["ok"], answer["schema"], answer["run_id"]), (True, sw.TARGETS_ANSWER_SCHEMA, RUN_ID))
        self.assertEqual(answer["rows"], [[2, "2027", "1", "Shopee", "30,500", "none"], [5, "2027", "2", "Shopee", "#TOO LONG", "none"],
                                          [6, "2027", None, None, None, None], [7, None, None, None, "none", None]])
        self.assertEqual(self.call([TITLES])[1]["rows"], [])

    def test_who_saved_a_row_is_never_asked_for(self):
        self.call(FIXTURE["rows"])
        (url,) = self.walk.google.urls
        self.assertEqual(parse_qs(urlsplit(url).query)["ranges"], ["'Targets'!A1:H1", "'Targets'!A:E"])
        self.assertIn("valueRenderOption=FORMATTED_VALUE", url)   # a figure typed by hand arrives as the page sees it
        self.assertNotIn("u-one", json.dumps(self.walk.done["Read Targets Sheet"]))

    def test_other_titles_are_refused(self):
        self.problems([(422, "TARGETS_TITLES", 1, self.planned(rows)) for rows in (
            [], [[]], [TITLES[:5]], [TITLES[::-1]], [["Year", *TITLES[1:]]], [TITLES[:7] + ["id"]], [[], TITLES])])

    def test_google_says_no_or_nothing(self):
        answers = {"TARGETS_GOOGLE_REFUSED": [{"statusCode": 403, "body": {"error": {"message": "SECRET-NAME has no access"}}}],
                   "TARGETS_GOOGLE_NO_ANSWER": [{"error": {"message": "timeout SECRET-NAME"}}],
                   "TARGETS_GOOGLE_UNREADABLE": [{"statusCode": 200, "body": body} for body in (
                       None, "SECRET-NAME", {"valueRanges": [{}]}, {"valueRanges": [{"values": "SECRET-NAME"}, {}]},
                       {"valueRanges": [{"values": [TITLES]}, {"values": ["SECRET-NAME"]}]}, {"valueRanges": [None, None]})]}
        self.problems([(502, reason, 1, self.planned([TITLES], answer=answer)) for reason, some in answers.items() for answer in some])

    def test_only_this_request_is_answered(self):
        cases = {"TARGETS_KEYS": [[], "text", {}, request(columns=["saved_by"]), {"schema": sw.TARGETS_REQUEST_SCHEMA}],
                 "TARGETS_SCHEMA": [request(schema="xb.sales_targets.request.v2")],
                 "TARGETS_RUN_ID": [request(run_id="x"), request(run_id=RUN_ID + "\n"), request(run_id=[RUN_ID])]}
        self.problems([(400, reason, 0, self.planned([TITLES], body=body)) for reason, bodies in cases.items() for body in bodies])

    def test_a_call_from_outside_is_not_answered(self):
        outside = [self.planned([TITLES], headers={name: "x"}) for name in ("CF-Ray", "cf-connecting-ip", "X-Forwarded-For", "x-real-ip")]
        walks.run_walks(outside)
        self.assertEqual([(w.status, w.answer, w.google.urls) for w in outside], [(404, "", [])] * 4)


class ExportTests(unittest.TestCase):
    def test_inactive_with_no_real_id_or_credential(self):
        self.assertIs(WORKFLOW["active"], False)
        text = EXPORT.read_text(encoding="utf-8")
        for word in ('"credentials"', '"webhookId"', '"pinData"', "docs.google.com"):
            self.assertNotIn(word, text)
        settings = {a["name"]: a["value"] for a in NODES["Sheet Settings"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual(settings, {"spreadsheet_id": "REPLACE_WITH_SALES_TARGETS_SPREADSHEET_ID", "sheet_tab": "Targets"})
        self.assertEqual(NODES["Sales Targets Webhook"]["parameters"]["path"], "REPLACE_WITH_SALES_TARGETS_WEBHOOK_PATH")
        self.assertEqual(NODES["Sales Targets Webhook"]["parameters"]["authentication"], "headerAuth")
        self.assertEqual({WORKFLOW["settings"][k] for k in ("saveDataSuccessExecution", "saveDataErrorExecution")}, {"none"})
        self.assertIs(WORKFLOW["settings"]["availableInMCP"], False)

    def test_it_can_only_read(self):
        (call,) = [n for n in WORKFLOW["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"]
        p = call["parameters"]
        self.assertEqual((p["method"], p["nodeCredentialType"], call["onError"]), ("GET", "googleSheetsOAuth2Api", "continueRegularOutput"))
        self.assertIn("'https://sheets.googleapis.com/v4/spreadsheets/'", p["url"])
        self.assertIs(p["options"]["redirect"]["redirect"]["followRedirects"], False)
        self.assertLess(p["options"]["timeout"], HOOK["timeout_seconds"] * 1000, "Google's answer fits in the time the runbook gives the job")
        kinds = {n["type"].rsplit(".", 1)[1] for n in WORKFLOW["nodes"]}
        self.assertEqual(kinds, {"webhook", "if", "code", "set", "httpRequest", "respondToWebhook", "stickyNote"})

    def test_every_step_that_can_fail_answers_the_caller(self):
        for node in WORKFLOW["nodes"]:
            if node["type"] == "n8n-nodes-base.code":
                self.assertEqual(node["onError"], "continueErrorOutput", node["name"])
                self.assertEqual(WORKFLOW["connections"][node["name"]]["main"][1][0]["node"], "Respond Internal Error")


if __name__ == "__main__":
    unittest.main()
