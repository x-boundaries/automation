"""Offline tests for n8n-workflows/reorder_levels_read.workflow.json (`Reorder Levels - Read`, #292 row 31).

The committed export is walked node by node along its own connections: Code steps run as n8n 3.6.4 runs them
(tests/n8n_code_runtime.py), its expressions are evaluated as written, and Google is a made-up sheet that answers only
the ranges it is asked for. The answer then goes through the real job (scripts/restock_list.py). Nothing here imports,
activates or runs a workflow, and every value is made up.
"""

import json
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT / "scripts", ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import restock_list as rl  # noqa: E402
from n8n_code_runtime import run_code_steps  # noqa: E402
from test_restock_list import HEADERS, RAW_PLACES, WATCHED  # noqa: E402

EXPORT = ROOT / "n8n-workflows" / "reorder_levels_read.workflow.json"
WORKFLOW = json.loads(EXPORT.read_text(encoding="utf-8"))
NODES = {n["name"]: n for n in WORKFLOW["nodes"]}
LEVEL_HEADERS = [HEADERS[k] for k in WATCHED]
RUN_ID = "rw-20261228T081500-a1b2c3"
# Shaped like the real sheet: the levels in the middle, UOM and Rate twice, prices and costs around them.
HEADER_ROW = ["Name", "UOM", "Rate", "Retail Price (SGD)", *LEVEL_HEADERS, "Margin", "Unit Cost", "UOM", "Rate", "ItemCode"]
SECRETS = ("77.7", "SECRET-NAME", "88.8", "99.9")  # a name, a price, a margin and a cost: never asked for


def sheet(*rows, header=HEADER_ROW):
    """Rows by header text; the cells nobody may read hold the values of SECRETS."""
    private = {"Name": "SECRET-NAME", "Retail Price (SGD)": 77.7, "Margin": 88.8, "Unit Cost": 99.9}
    return [list(header)] + [[dict(private, **row).get(h, "") for h in header] for row in rows]


def item(code, *levels):
    return dict(zip(["ItemCode", *LEVEL_HEADERS], [code, *levels]))


def request(**over):
    return dict({"schema": rl.REQUEST_SCHEMA, "run_id": RUN_ID, "item_header": "ItemCode", "level_headers": LEVEL_HEADERS}, **over)


class Google:
    """The Sheets API for one made-up sheet: header row, then whole columns. `answers` overrides whole answers."""

    def __init__(self, cells, answers=(), later=None):
        self.cells, self.answers, self.later, self.urls = cells, list(answers), later, []

    def get(self, url):
        self.urls.append(url)
        if self.answers:
            answer = self.answers.pop(0)
            if answer is not None:
                return answer
        cells = self.later if self.later and len(self.urls) > 1 else self.cells
        path, query = urlsplit(url).path, parse_qs(urlsplit(url).query)
        if path.endswith("/values:batchGet"):
            assert query["majorDimension"] == ["COLUMNS"], query
            ranges = []
            for wanted in query["ranges"]:
                letters = re.fullmatch(r"'[^!]+'!([A-Z]+):\1", wanted).group(1)
                n = 0
                for letter in letters:
                    n = n * 26 + ord(letter) - 64
                column = [row[n - 1] if n <= len(row) else "" for row in cells]
                while column and column[-1] == "":
                    column.pop()
                ranges.append({"range": wanted, "majorDimension": "COLUMNS", "values": [column] if column else []})
            return {"statusCode": 200, "body": {"spreadsheetId": "x", "valueRanges": ranges}}
        assert re.search(r"'!1:1$", unquote(path)), path
        return {"statusCode": 200, "body": {"range": "x", "values": [cells[0]]}}


class Walk:
    """One call of the workflow: follows the connections until a Respond node. `path` names the nodes that ran.

    `steps` yields each piece of JavaScript and takes its result back, so that run_walks can run many calls together.
    """

    def __init__(self, google, body, headers=None, workflow=WORKFLOW):
        self.google, self.done, self.path, self.workflow = google, {}, [], workflow
        self.items = [{"json": {"headers": headers or {"content-type": "application/json"}, "params": {}, "query": {}, "body": body}}]
        self.status = self.answer = None

    def value(self, template, items):
        """An n8n parameter: text as it is, ={{ ... }} evaluated."""
        if not (isinstance(template, str) and template.startswith("={{")):
            return template
        code = "return [{ json: { value: (%s) } }];" % template[3:].rsplit("}}", 1)[0]
        result = yield {"code": code, "input": items, "refs": self.done}
        assert result["ok"], result
        return result["output"][0]["json"].get("value")

    def steps(self):
        nodes = {n["name"]: n for n in self.workflow["nodes"]}
        (name,), items = [n["name"] for n in nodes.values() if n["type"].endswith(".webhook")], self.items
        while True:
            node, output = nodes[name], 0
            kind, p = node["type"].rsplit(".", 1)[1], node["parameters"]
            self.path.append(name)
            if kind == "respondToWebhook":
                self.answer = "" if p["respondWith"] == "noData" else (yield from self.value(p["responseBody"], items))
                self.status = yield from self.value(p["options"]["responseCode"], items)
                return
            if kind == "if":
                (rule,) = p["conditions"]["conditions"]
                output = 0 if (yield from self.value(rule["leftValue"], items)) is rule["rightValue"] else 1
            elif kind == "code":
                result = yield {"code": p["jsCode"], "input": items, "refs": self.done, "watch": True}
                assert not result["reached"], result
                if result["ok"]:
                    items = result["output"]
                else:
                    items, output = [{"json": {"error": result["error"]}}], 1
            elif kind == "set":
                fields = {}
                for a in p["assignments"]["assignments"]:
                    fields[a["name"]] = yield from self.value(a["value"], items)
                items = [{"json": fields}]
            elif kind == "httpRequest":
                items = [{"json": self.google.get((yield from self.value(p["url"], items)))}]
            self.done[name] = items
            name = self.workflow["connections"][name]["main"][output][0]["node"]


def run_walks(walks):
    """Every call to its end, one round of JavaScript at a time."""
    waiting = [(steps, next(steps)) for steps in (walk.steps() for walk in walks)]
    while waiting:
        results = run_code_steps([case for _, case in waiting])
        after = []
        for (steps, _), result in zip(waiting, results):
            try:
                after.append((steps, steps.send(result)))
            except StopIteration:
                pass
        waiting = after


class ReaderTests(unittest.TestCase):
    @staticmethod
    def planned(*rows, body=None, headers=None, header=HEADER_ROW, **google):
        return Walk(Google(sheet(*rows, header=header), **google), body if body is not None else request(), headers)

    def call(self, *rows, **more):
        self.walk = self.planned(*rows, **more)
        run_walks([self.walk])
        return self.walk.status, self.walk.answer

    def problems(self, cases):
        """`cases`: [(status, reason, how many Google answers were asked for, walk)]."""
        run_walks([walk for *_, walk in cases])
        for n, (status, reason, asked, walk) in enumerate(cases):
            with self.subTest(case=n, reason=reason):
                self.assertEqual((walk.status, walk.answer, walk.path[-1], len(walk.google.urls)),
                                 (status, {"ok": False, "reason": reason}, "Respond Problem", asked))

    def test_the_filled_rows_come_back_with_their_sheet_row(self):
        status, answer = self.call(item("FAKE-1", 5, "", 0, ""), item("FAKE-2", "", "", "", ""), item("00123", "", "ten", "", 46384),
                                   item("", "", "", "", 7), item(456, " ", "", "", True), item("FAKE-3", " ", "", "", ""))
        self.assertEqual(status, 200)
        self.assertEqual({k: answer[k] for k in ("ok", "schema", "run_id", "headers", "rows")}, {
            "ok": True, "schema": rl.ANSWER_SCHEMA, "run_id": RUN_ID, "headers": ["ItemCode", *LEVEL_HEADERS],
            "rows": [[2, "FAKE-1", 5, None, 0, None], [4, "00123", None, "ten", None, 46384], [5, None, None, None, None, 7],
                     [6, 456, None, None, None, True]]})
        self.assertEqual(set(answer), {"ok", "schema", "run_id", "read_at", "headers", "rows"})
        self.assertRegex(answer["read_at"], r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z\Z")

    def test_a_level_typed_below_the_last_item_code_still_comes_back(self):
        """Google ends each column at its last filled cell, so here the code column is the shorter one."""
        status, answer = self.call(item("FAKE-1", 5, "", "", ""), item("", "", "", "", ""), item("", "", 7, "", ""))
        self.assertEqual((status, answer["rows"]), (200, [[2, "FAKE-1", 5, None, None, None], [4, None, None, 7, None, None]]))

    def test_only_the_header_row_and_our_own_columns_are_asked_for(self):
        self.call(item("FAKE-1", 5, 1, 1, 1))
        header, columns = map(unquote, self.walk.google.urls)
        self.assertTrue(urlsplit(self.walk.google.urls[0]).path.endswith("!1%3A1"), header)
        letters = re.findall(r"'!([A-Z]+):([A-Z]+)", columns)
        own = [HEADER_ROW.index(h) for h in ["ItemCode", *LEVEL_HEADERS]]
        self.assertEqual(letters, [(chr(65 + n),) * 2 for n in own])
        for part in ("valueRenderOption=UNFORMATTED_VALUE", "dateTimeRenderOption=FORMATTED_STRING", "majorDimension=COLUMNS"):
            self.assertIn(part, columns)
        self.assertNotIn(SECRETS[1], json.dumps(self.walk.done["Read Level Columns"]))

    def test_the_columns_are_found_wherever_they_stand(self):
        walks = [self.planned(item("FAKE-1", 1, 2, 3, 4), header=header) for header in (
            ["ItemCode", *LEVEL_HEADERS], [*reversed(LEVEL_HEADERS), "Name", "ItemCode"],
            ["ItemCode", *["Extra %d" % n for n in range(24)], *LEVEL_HEADERS])]  # over Z into AA
        run_walks(walks)
        for walk in walks:
            self.assertEqual((walk.status, walk.answer["rows"]), (200, [[2, "FAKE-1", 1, 2, 3, 4]]))

    def test_a_header_that_is_missing_or_there_twice_reads_no_column(self):
        cases = []
        for header in ("ItemCode", LEVEL_HEADERS[0], LEVEL_HEADERS[3]):
            without = [h for h in HEADER_ROW if h != header]
            cases += [(422, "LEVELS_HEADER_MISSING", 1, self.planned(item("FAKE-1", 5), header=without)),
                      (422, "LEVELS_HEADER_TWICE", 1, self.planned(item("FAKE-1", 5), header=HEADER_ROW + [header]))]
        # Close is not the same: another case or a space may be another column.
        for near in ("itemcode", "ItemCode ", "Item Code"):
            cases.append((422, "LEVELS_HEADER_MISSING", 1, self.planned(header=[near if h == "ItemCode" else h for h in HEADER_ROW])))
        self.problems(cases)

    def test_a_column_that_moved_between_the_two_reads(self):
        moved = sheet(item("FAKE-1", 5), header=["New column", *HEADER_ROW])
        self.problems([(422, "LEVELS_SHEET_CHANGED", 2, self.planned(item("FAKE-1", 5), later=moved))])

    def test_google_says_no_or_nothing(self):
        answers = {"LEVELS_GOOGLE_REFUSED": {"statusCode": 403, "body": {"error": {"message": "SECRET-NAME has no access"}}},
                   "LEVELS_GOOGLE_NO_ANSWER": {"error": {"message": "timeout SECRET-NAME"}},
                   "LEVELS_GOOGLE_UNREADABLE": {"statusCode": 200, "body": {"values": "SECRET-NAME"}}}
        self.problems([(502, reason, len(before) + 1, self.planned(answers=before + [answer]))
                       for before in ([], [None]) for reason, answer in answers.items()])

    def test_only_this_request_is_answered(self):
        cases = {
            "LEVELS_KEYS": [[], "text", {}, request(extra=1), {k: v for k, v in request().items() if k != "run_id"}],
            "LEVELS_SCHEMA": [request(schema="xb.reorder_levels.request.v2")],
            "LEVELS_RUN_ID": [request(run_id="x"), request(run_id=RUN_ID + "\n")],
            "LEVELS_ITEM_HEADER": [request(item_header="Unit Cost"), request(item_header=["ItemCode"])],
            "LEVELS_LEVEL_HEADERS": [request(level_headers=h) for h in (
                [], "Reorder Level: Total", ["Unit Cost"], ["Margin"], [*LEVEL_HEADERS, "Retail Price (SGD)"], LEVEL_HEADERS[:1] * 2,
                ["Reorder Level: "], ["Reorder Level: x" + "y" * 60], ["Reorder Level: %d" % n for n in range(9)], [5])],
        }
        self.problems([(400, reason, 0, self.planned(body=body)) for reason, bodies in cases.items() for body in bodies])

    def test_a_call_from_outside_is_not_answered(self):
        walks = [self.planned(headers={name: "x"}) for name in ("CF-Ray", "cf-connecting-ip", "X-Forwarded-For", "x-real-ip")]
        run_walks(walks)
        self.assertEqual([(w.status, w.answer, w.google.urls) for w in walks], [(404, "", [])] * 4)

    def test_no_cell_value_leaves_in_an_error_and_long_text_is_cut(self):
        status, answer = self.call(item("C" * 500, "x" * 500, "", "", ""))
        self.assertEqual((status, [len(v or "") for v in answer["rows"][0][1:]]), (200, [64, 40, 0, 0, 0]))
        self.assertFalse(any(word in json.dumps(answer) for word in SECRETS))

    def test_the_job_accepts_exactly_this_answer(self):
        """The two sides of the contract, end to end: the job's own request in, the job's own check of the answer."""
        now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0)
        settings = {"places": [rl.Place(**p) for p in RAW_PLACES], "total": {"label": "Total", "header": HEADERS["total"]},
                    "levels": {"webhook_url": "x", "auth_header_name": "X-Fake", "secret_credential_target": "x", "timeout_seconds": 60}}

        def fetcher(url, headers, body, timeout):
            status, answer = self.call(item("FAKE-1", 5, "", "", 1), body=json.loads(body))
            return status, json.dumps(answer).encode()
        levels = rl.read_levels(settings, RUN_ID, now, fetcher=fetcher, cred_reader=lambda t: "FAKE")
        self.assertEqual(levels.rows, [[2, "FAKE-1", 5, None, None, 1]])
        self.assertEqual([HEADERS[k] for k in WATCHED], [h for _, h in rl.level_columns(settings)])


class ExportTests(unittest.TestCase):
    def test_inactive_with_no_real_id_or_credential(self):
        self.assertIs(WORKFLOW["active"], False)
        text = EXPORT.read_text(encoding="utf-8")
        for word in ('"credentials"', '"webhookId"', '"pinData"', "docs.google.com"):
            self.assertNotIn(word, text)
        settings = {a["name"]: a["value"] for a in NODES["Sheet Settings"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual(settings, {"spreadsheet_id": "REPLACE_WITH_STOCK_MASTER_SPREADSHEET_ID",
                                    "sheet_tab": "REPLACE_WITH_STOCK_MASTER_TAB_NAME"})
        self.assertEqual(NODES["Reorder Levels Webhook"]["parameters"]["path"], "REPLACE_WITH_REORDER_LEVELS_WEBHOOK_PATH")
        self.assertEqual(WORKFLOW["settings"]["saveDataSuccessExecution"], "none")
        self.assertEqual(WORKFLOW["settings"]["saveDataErrorExecution"], "none")
        self.assertIs(WORKFLOW["settings"]["availableInMCP"], False)

    def test_it_can_only_read(self):
        calls = [n for n in WORKFLOW["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"]
        self.assertEqual(sorted(n["name"] for n in calls), ["Read Header Row", "Read Level Columns"])
        for node in calls:
            self.assertEqual(node["parameters"]["method"], "GET")
            self.assertIn("'https://sheets.googleapis.com/v4/spreadsheets/'", node["parameters"]["url"])
            self.assertEqual(node["onError"], "continueRegularOutput")
            self.assertIs(node["parameters"]["options"]["redirect"]["redirect"]["followRedirects"], False)
        kinds = {n["type"].rsplit(".", 1)[1] for n in WORKFLOW["nodes"]}
        self.assertEqual(kinds, {"webhook", "if", "code", "set", "httpRequest", "respondToWebhook", "stickyNote"})
        self.assertEqual(NODES["Reorder Levels Webhook"]["parameters"]["authentication"], "headerAuth")

    def test_every_step_that_can_fail_answers_the_caller(self):
        for node in WORKFLOW["nodes"]:
            if node["type"] == "n8n-nodes-base.code":
                self.assertEqual(node["onError"], "continueErrorOutput", node["name"])
                self.assertEqual(WORKFLOW["connections"][node["name"]]["main"][1][0]["node"], "Respond Internal Error")
        limits = [n["parameters"]["options"]["timeout"] for n in WORKFLOW["nodes"] if n["type"].endswith(".httpRequest")]
        self.assertLess(sum(limits), 60000, "Google's two answers fit in the job's own time limit")


if __name__ == "__main__":
    unittest.main()
