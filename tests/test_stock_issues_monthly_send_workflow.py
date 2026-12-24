"""Offline contract of the inactive "Stock Issues Monthly - Send" n8n workflow (#197 row 13, #292 rows 22 and 31).

No n8n instance, Gmail account, Data Table or webhook is contacted. The committed Code nodes run in the local Node
runtime. The events are the real ones the monthly task builds and POSTs (scripts/stock_issues_monthly.py on the fake
nights of tests/test_stock_issues_monthly.py), and each accepted event is passed on, through the call node's own
mapping, to the real validators of XB Accounts Notice Email and XB Ops Alert Email. The graph is the one of the sales
reports' send workflow, so its shape is checked against that file. Every value here is fake.

The same workflow takes the weekly restock event (`xb.restock_weekly.v1`). The restock job that posts it is built after
it, so the events here start from the two written down in docs/accounts_notice_email.md: the job must send that shape.
"""

import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import test_sales_weekly_send_workflow as sales  # noqa: E402  (the sales twin: its file, harness and helpers)
import test_stock_issues_monthly as tsi  # noqa: E402  (the fake nights and the real task)

si, sw = tsi.si, tsi.sw
WORKFLOW = ROOT / "n8n-workflows" / "stock_issues_monthly_send.workflow.json"
WEBHOOK, VALIDATE, REPORT_CALL = "Stock Issues Webhook", "Validate Stock Issue Event", "Send Stock Issue Report"
# The sales twin's names -> this workflow's. Everything else in the graph keeps its name.
RENAMED = {sales.WEBHOOK: WEBHOOK, sales.VALIDATE: VALIDATE, sales.REPORT_CALL: REPORT_CALL}
PLACEHOLDERS = {RENAMED.get(node, node): value for node, value in sales.PLACEHOLDERS.items()}
PLACEHOLDERS[WEBHOOK] = "REPLACE_WITH_STOCK_ISSUES_WEBHOOK_PATH"
SENDER_LIVE = dict(sales.SENDER_TEST, test_mode=False, live_kinds=si.KIND)
RESTOCK_KIND, RESTOCK_SCHEMA = "RESTOCK_WEEKLY", "xb.restock_weekly.v1"
RESTOCK_CODES = ("files_missing", "stale_data", "unreadable", "tie_out", "report_invalid")
RESTOCK_PARTS = ("stock", "orders", "levels", "state", "report")
RESTOCK_LIVE = dict(sales.SENDER_TEST, test_mode=False, live_kinds=RESTOCK_KIND)
MONDAY_MS = int(datetime(2026, 12, 28, 0, 15, tzinfo=timezone.utc).timestamp() * 1000)  # Mon 28 Dec 2026, 08:15 SGT
NOW_MS = int(datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc).timestamp() * 1000)  # 1 Jan 2027, 09:00 SGT


def renamed(text):
    for old, new in RENAMED.items():
        text = text.replace(old, new)
    return text


class ShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = sales.load(WORKFLOW)
        cls.nodes = {n["name"]: n for n in cls.workflow["nodes"]}

    def test_inactive_hidden_saves_nothing_and_free_of_live_identity(self):
        self.assertEqual((self.workflow["name"], self.workflow["active"]), ("Stock Issues Monthly - Send", False))
        self.assertEqual(self.workflow["settings"], {
            "executionOrder": "v1", "availableInMCP": False, "timezone": "Asia/Singapore",
            "saveDataErrorExecution": "none", "saveDataSuccessExecution": "none", "saveManualExecutions": False,
            "saveExecutionProgress": False})
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for n in self.workflow["nodes"]:
            self.assertFalse({"credentials", "webhookId"} & set(n), n["name"])
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertTrue(text.isascii())
        self.assertEqual(sales.EMAIL_RE.findall(text), [], "no address: recipients live only in the sender")
        self.assertIsNone(re.search(r"sales_weekly|sales_monthly|SALES_|AC2-SALES|-8246-", text), "a leftover of the twin")

    def test_no_node_id_or_workflow_id_is_shared_with_another_export(self):
        ids = [n["id"] for n in self.workflow["nodes"]]
        self.assertEqual(len(ids), len(set(ids)))
        others = [sales.load(p) for p in WORKFLOW.parent.glob("*.workflow.json") if p != WORKFLOW]
        self.assertFalse(set(ids) & {n["id"] for w in others for n in w["nodes"]})
        self.assertNotIn(self.workflow["id"], [w.get("id") for w in others])

    def test_the_graph_is_the_reviewed_one_of_the_sales_reports(self):
        self.assertEqual(sales.edges_of(self.workflow),
                         {(RENAMED.get(a, a), i, RENAMED.get(b, b)) for a, i, b in sales.EXPECTED_EDGES})
        twin = {RENAMED.get(n["name"], n["name"]): n for n in sales.load(sales.WORKFLOW)["nodes"]}
        self.assertEqual(set(self.nodes), set(twin))
        own = {WEBHOOK, VALIDATE, sales.HELD_CALL, sales.JUDGE, "Start Here", "Setup", "Respond Internal Error"}
        for name, node in self.nodes.items():
            other = json.loads(renamed(json.dumps(twin[name]).replace("-8246-", "-8292-")))
            with self.subTest(node=name):
                same = {k: v for k, v in node.items() if k != "parameters"}
                self.assertEqual(same, {k: v for k, v in other.items() if k != "parameters"})
                if name not in own:
                    self.assertEqual(node["parameters"], other["parameters"])
        self.assertEqual(self.nodes["Respond Internal Error"]["parameters"]["options"], {"responseCode": 500})

    def test_the_webhook_and_the_two_calls(self):
        self.assertEqual(self.nodes[WEBHOOK]["parameters"], {
            "httpMethod": "POST", "path": PLACEHOLDERS[WEBHOOK], "authentication": "headerAuth",
            "responseMode": "responseNode", "options": {}})
        checked = "$('%s').first().json" % VALIDATE
        for name, want in ((REPORT_CALL, {f: "={{ %s.notice.%s }}" % (checked, f)
                                          for f in ("kind", "ref", "short", "lines", "report")}),
                           (sales.HELD_CALL, {"system": "AC2-STOCK", "severity": "ERROR", "key": "={{ %s.key }}" % checked,
                                              "short": "={{ %s.alert.short }}" % checked,
                                              "lines": "={{ %s.alert.lines }}" % checked})):
            params = self.nodes[name]["parameters"]
            self.assertEqual(params["workflowInputs"]["value"], want, name)
            self.assertEqual(params["workflowId"]["value"], PLACEHOLDERS[name], name)

    def test_the_check_mirrors_the_task_contract(self):
        code = self.nodes[VALIDATE]["parameters"]["jsCode"]
        jobs = {}
        for schema, job in re.findall(r"^  '(xb\.[a-z_]+\.v1)': \{\n(.*?)^  \},$", code, re.MULTILINE | re.DOTALL):
            why, parts = (re.findall(r"^      ([a-z_]+): ['\"]", job.split("    %s: {\n" % name)[1].split("    },")[0], re.MULTILINE)
                          for name in ("why", "parts"))
            jobs[schema] = (re.search(r"kind: '([A-Z_]+)'", job).group(1), why, parts)
        self.assertEqual(jobs, {si.EVENT_SCHEMA: (si.KIND, list(si.HOLD_CODES), list(si.HELD_PARTS)),
                                RESTOCK_SCHEMA: (RESTOCK_KIND, list(RESTOCK_CODES), list(RESTOCK_PARTS))})
        for name in (VALIDATE, sales.JUDGE):
            self.assertIsNone(re.search(r"\.headers|\[\s*['\"]headers|\$env", self.nodes[name]["parameters"]["jsCode"]), name)
        generated = subprocess.run([sys.executable, str(sales.GENERATOR), "--check"], capture_output=True, text=True,
                                   timeout=60)
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        self.assertIn(WORKFLOW.name, generated.stdout)

    def test_notes_and_runbooks(self):
        notes = "\n".join(self.nodes[n]["parameters"]["content"] for n in ("Start Here", "Setup"))
        for text in list(PLACEHOLDERS.values()) + ["Required manual configuration", "AC2-STOCK", "STOCK-ISSUES",
                                                   "docs/stock_issues_monthly.md", RESTOCK_SCHEMA, RESTOCK_KIND,
                                                   "docs/accounts_notice_email.md"]:
            self.assertIn(text, notes)
        runbook = tsi.RUNBOOK.read_text(encoding="utf-8")
        for text in list(PLACEHOLDERS.values()) + [self.workflow["name"], "STOCK-ISSUES", si.KIND,
                                                   "[ Monthly Stock Issues Test ]"]:
            self.assertIn(text, runbook)
        self.assertIn("### " + WORKFLOW.name, sales.README.read_text(encoding="utf-8"))
        self.assertIn("`STOCK-ISSUES`", sales.TABLE_DOC.read_text(encoding="utf-8"))
        for path in (sales.ROOT_README, sales.SENDER_RUNBOOK):
            self.assertIn(self.workflow["name"], path.read_text(encoding="utf-8"), path.name)


class NodeRuns:
    """Runs events through the committed Code nodes and on into the real senders."""

    def run_cases(self, cases):
        with tempfile.TemporaryDirectory() as tmp:
            harness, path = Path(tmp) / "harness.js", Path(tmp) / "cases.json"
            harness.write_text(renamed(sales.HARNESS), encoding="utf-8")
            path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(sales.SENDER),
                                   str(sales.OPS_ALERT), str(path)], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        results = json.loads(done.stdout)
        for r in results:
            self.assertTrue(r["ok"], r.get("error"))
        return results

    def check(self, *bodies, now_ms=NOW_MS, settings=sales.SENDER_TEST, render=False):
        return self.run_cases([{"body": b, "now_ms": now_ms, "settings": settings, "render": render} for b in bodies])


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class CodeTests(NodeRuns, tsi.StockFolder):
    """The monthly task's real events."""

    def setUp(self):
        super().setUp()
        self.december()

    def sent_event(self):
        """What the task POSTs on 1 Jan 09:00 with sending on."""
        self.publish()
        self.assertEqual(self.job().run()[1]["post"], "posted")
        return self.posted[-1]["event"]

    def held_event(self, code, part):
        job = self.job()
        job.run_id = "si-20270101T120000-abc123"
        return job.event(hold=sw.Hold(code, part))

    def test_the_real_event_becomes_one_email_to_the_owners_inbox_in_test_mode(self):
        event = self.sent_event()
        (r,) = self.check(event, render=True)
        notice = event["notices"][0]
        self.assertEqual({k: v for k, v in r["out"][0]["json"].items() if k != "notice"},
                         {"valid": True, "outcome": "send", "key": "STOCK_ISSUES_MONTHLY:month:2026-12"})
        self.assertEqual(r["call"], {k: notice[k] for k in ("kind", "ref", "short", "lines", "report")})
        accepted = r["accepted"]
        self.assertEqual((accepted["valid"], accepted["system"], accepted["to"], accepted["cc"]),
                         (True, "ACCOUNTS-TEST", sales.TEST_INBOX, ""))
        self.assertEqual(r["raw"]["render_code"], "")
        message = sales.decode_raw(r["raw"]["raw"])
        self.assertEqual(message["Subject"], "[ Monthly Stock Issues Test ] Dec 2026: 21 Units in 7 Documents")
        text, html = (part.get_content().replace("\r\n", "\n") for part in message.iter_parts())
        self.assertTrue(text.startswith("TEST: would go to OWNER\n"), text[:80])
        self.assertIn("INFO | 1 to 31 Dec 2026 - units - AutoCount", text)
        self.assertIn("X-BOUNDARIES - STOCK", html)
        for word in ("By reason", "By brand", "By model", "By location", "Trail Jacket", "FA-100", "Staff purchase 12, Exchange 3"):
            self.assertIn(word.upper(), text.upper())  # the text part has its headings in capitals
            self.assertIn(word, html)

    def test_once_live_it_goes_to_the_owner_only(self):
        (r,) = self.check(self.sent_event(), settings=SENDER_LIVE, render=True)
        accepted = r["accepted"]
        self.assertEqual((accepted["system"], accepted["to"], accepted["cc"], accepted["reply_to"]),
                         ("ACCOUNTS", "owner@example.com", "", "owner@example.com"))
        self.assertEqual(sales.decode_raw(r["raw"]["raw"])["Subject"],
                         "[ Monthly Stock Issues ] Dec 2026: 21 Units in 7 Documents")

    def test_a_month_without_issues_and_a_full_month_both_render(self):
        self.book.con.execute("DELETE FROM dbo.StockDTL")
        empty = self.sent_event()
        for n in range(40):
            code = "FAKE-L%02d" % n
            self.items[code] = tsi.fake_item(code, "BRANDNAME LONG %02d" % n, "M-%02d" % n, "Style name %02d " % n * 6)
            self.book.issue("2027-01-10", "bday", [(code, 100 - n, "LOC-%02d" % n)])
        self.publish(tsi.date(2027, 2, 1))
        self.job(datetime(2027, 2, 1, 9, 0)).run()
        february = int(datetime(2027, 2, 1, 1, 0, tzinfo=timezone.utc).timestamp() * 1000)
        for event, now_ms, subject in (
                (empty, NOW_MS, "Dec 2026: No Stock Issues, Please Check"),
                (self.posted[-1]["event"], february, "Jan 2027: 3,220 Units in 40 Documents")):
            (r,) = self.check(event, now_ms=now_ms, render=True)
            with self.subTest(subject=subject):
                self.assertEqual(r["raw"]["render_code"], "")  # the HTML part is there, within its size limit
                self.assertEqual(sales.decode_raw(r["raw"]["raw"])["Subject"], "[ Monthly Stock Issues Test ] " + subject)

    def test_every_held_month_becomes_one_operations_alert_in_plain_words(self):
        cases = [(code, part) for code in si.HOLD_CODES for part in ("month_file", "manifest")] + [("unreadable", "state")]
        why = {"files_missing": "is not in the Drive folder", "stale_data": "too old", "unreadable": "damaged",
               "tie_out": "do not add up", "report_invalid": "did not pass the email check"}
        for (code, part), r in zip(cases, self.check(*[self.held_event(*c) for c in cases])):
            with self.subTest(code=code, part=part):
                key = "stock_issues_monthly_held:%s:%s" % (code, part)  # the part too: the sender folds by key
                self.assertEqual((r["call"]["system"], r["call"]["severity"], r["call"]["key"]), ("AC2-STOCK", "ERROR", key))
                self.assertIs(r["accepted"]["valid"], True, r["accepted"])
                lines = r["call"]["lines"]
                if part == "state":  # it cannot know whether the email went, so it must not say that it did not
                    self.assertIn("cannot read its own record", lines[0])
                    self.assertIn("If the email for 2026-12 has arrived, only the record needs fixing.", lines[1])
                    self.assertNotIn("was not sent", "\n".join(lines))
                else:
                    self.assertTrue(lines[0].startswith("The monthly stock issue email for 2026-12 was not sent: "), lines[0])
                    self.assertIn(why[code], lines[0])
                self.assertIn('docs/stock_issues_monthly.md, "A held month"', "\n".join(lines))
                self.assertIn("up to 31 Jan 2027.", "\n".join(lines))
                self.assertIn("Code: %s | Part: %s | Run: si-20270101T120000-abc123" % (code, part), lines)

    def test_the_alert_names_the_last_day_and_says_the_email_is_not_sent_after_it(self):
        for month, now, last in (("2026-12", datetime(2027, 1, 31, 15, 59), "31 Jan 2027"),
                                 ("2028-01", datetime(2028, 1, 31, 16, 0), "29 Feb 2028"),  # 1 Feb in Singapore
                                 ("2027-11", datetime(2027, 12, 1, 4, 0), "31 Dec 2027")):
            event = dict(self.held_event("files_missing", "manifest"), month=month)
            (r,) = self.check(event, now_ms=int(now.replace(tzinfo=timezone.utc).timestamp() * 1000))
            with self.subTest(month=month):
                self.assertIn("The task tries again by itself every day up to %s. If it is not fixed by then, the email "
                              "for %s is never sent." % (last, month), r["call"]["lines"])

    def test_an_event_outside_the_contract_is_rejected(self):
        good, held = self.sent_event(), self.held_event("stale_data", "manifest")

        def send(**over):
            return dict(copy.deepcopy(good), **over)

        def notice(**over):
            return send(notices=[dict(copy.deepcopy(good["notices"][0]), **over)])

        report = good["notices"][0]["report"]
        cases = {
            "STOCK_BODY": [None, [], "text"],
            "STOCK_KEYS": [send(to="spy@example.com"), {k: v for k, v in good.items() if k != "month"}],
            "STOCK_SCHEMA": [send(schema="xb.sales_monthly.v1")],
            "STOCK_EVENT": [send(event="sales_monthly")],
            "STOCK_RUN_ID": [send(run_id="sm-20270101T090000-abc123"), send(run_id=good["run_id"] + "\n"), send(run_id=7)],
            "STOCK_MONTH": [send(month="2026-13"), send(month="2026-12-01"), send(month="2026-12\n"), send(month=None)],
            "STOCK_STALE": [send(month="2026-11"), send(month="2027-01"), send(month="2025-12")],
            "STOCK_OUTCOME": [send(outcome="sent")],
            "STOCK_HOLD": [send(hold_code="tie_out"), send(held_part="state"), dict(held, hold_code="disk_full"),
                           dict(held, hold_code="constructor"), dict(held, held_part="files")],
            "STOCK_NOTICES": [send(notices=[]), send(notices=good["notices"] * 2), send(notices={}),
                              dict(held, notices=good["notices"])],
            "STOCK_NOTICE_KEYS": [notice(to="spy@example.com"), send(notices=["x"])],
            "STOCK_KIND": [notice(kind="SALES_MONTHLY_ALL"), notice(kind="AP_DUE"), notice(kind=RESTOCK_KIND)],
            "STOCK_REF": [notice(ref="month:2026-11")],
            "STOCK_SHORT": [notice(short=" "), notice(short="x" * 101), notice(short="a\nb")],
            "STOCK_LINES": [notice(lines=[]), notice(lines=["x"] * 41), notice(lines=["x" * 301]), notice(lines=["a\nb"]),
                            notice(lines=["x" * 300] * 21)],
            "STOCK_REPORT": [notice(report=None), notice(report=dict(report, sections=[]))],
            "STOCK_SIZE": [notice(report=dict(report, headline="x" * 80000))],
        }
        flat = [(reason, body) for reason, bodies in cases.items() for body in bodies]
        for (reason, body), r in zip(flat, self.check(*[b for _, b in flat])):
            with self.subTest(reason=reason, body=str(body)[:80]):
                self.assertEqual(r["out"], [{"json": {"valid": False, "reason": reason}}])
                self.assertIsNone(r["call"])
        (two,) = self.run_cases([{"bodies": [good, good], "now_ms": NOW_MS, "settings": sales.SENDER_TEST}])
        self.assertEqual(two["out"], [{"json": {"valid": False, "reason": "STOCK_ITEM_COUNT"}}])

    def test_the_month_just_closed_is_accepted_on_any_singapore_day_of_the_next(self):
        good = self.sent_event()
        for utc, ok in (("2026-12-31T15:30:00", False), ("2026-12-31T16:30:00", True), ("2027-01-31T15:30:00", True),
                        ("2027-01-31T16:30:00", False)):
            now_ms = int(datetime.fromisoformat(utc + "+00:00").timestamp() * 1000)
            (r,) = self.check(good, now_ms=now_ms)
            with self.subTest(utc=utc):
                self.assertEqual(r["out"][0]["json"]["valid"], ok, r["out"])

    def test_the_answers_the_task_reads(self):
        send = {"valid": True, "outcome": "send", "key": "STOCK_ISSUES_MONTHLY:month:2026-12"}
        held = {"valid": True, "outcome": "held", "key": "stock_issues_monthly_held:tie_out:month_file"}
        table = [
            (send, {"outcome": "sent", "reason": ""}, 200, False),
            (send, {"outcome": "held", "reason": "NOTICE_DUPLICATE"}, 200, False),
            (send, {"outcome": "held", "reason": "NOTICE_FLOOD"}, 503, False),
            (send, {"outcome": "send_failed", "reason": "gmail_error"}, 503, False),
            (send, {"outcome": "rejected", "reason": "NOTICE_KIND"}, 422, True),  # the sender is not updated yet
            (send, {"error": {"message": "Workflow is not active"}}, 502, True),
            (held, {"ok": True, "outcome": "folded", "code": ""}, 200, False),
            (held, {"ok": False, "outcome": "send_failed", "code": "http_503"}, 503, False),
            (held, {"ok": False, "outcome": "rejected", "code": "OPS_ALERT_LINES"}, 422, True),
        ]
        results = self.run_cases([{"judge": True, "checked": c, "answer": a, "now_ms": NOW_MS} for c, a, _, _ in table])
        for (checked, answer, status, log), r in zip(table, results):
            with self.subTest(answer=answer):
                self.assertEqual((r["judge"]["status"], r["judge"]["log"]), (status, log))
                row = r["judge"]["log_row"]
                self.assertEqual((row["system"], row["key"], row["outcome"]), ("STOCK-ISSUES", checked["key"], "send_failed"))


def documented(outcome):
    """The example event of docs/accounts_notice_email.md ("What the restock job sends") with this outcome."""
    section = sales.SENDER_RUNBOOK.read_text(encoding="utf-8").split("#### What the restock job sends\n")[1].split("\n### ")[0]
    events = {e["outcome"]: e for e in map(json.loads, re.findall(r"```json\n(.*?)```", section, re.DOTALL))}
    return events[outcome]


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class RestockTests(NodeRuns, unittest.TestCase):
    """The weekly restock event: made-up items, places, sizes and quantities only."""

    def check(self, *bodies, now_ms=MONDAY_MS, **more):
        return super().check(*bodies, now_ms=now_ms, **more)

    def setUp(self):
        self.good, self.held = documented("send"), documented("held")

    def with_report(self, short="28 Dec 2026: 63 low, 45 with nothing on order", **over):
        event = copy.deepcopy(self.good)
        event["notices"][0]["short"] = short
        event["notices"][0]["report"].update(over)
        return event

    def test_the_documented_event_becomes_one_test_email_to_the_operations_inbox(self):
        (r,) = self.check(self.good, render=True)
        notice = self.good["notices"][0]
        self.assertEqual({k: v for k, v in r["out"][0]["json"].items() if k != "notice"},
                         {"valid": True, "outcome": "send", "key": "RESTOCK_WEEKLY:week:2026-12-28"})
        self.assertEqual(r["call"], {k: notice[k] for k in ("kind", "ref", "short", "lines", "report")})
        accepted = r["accepted"]
        self.assertEqual((accepted["valid"], accepted["system"], accepted["to"], accepted["cc"], accepted["reply_to"]),
                         (True, "ACCOUNTS-TEST", sales.TEST_INBOX, "", sales.TEST_INBOX))
        self.assertEqual(r["raw"]["render_code"], "")
        message = sales.decode_raw(r["raw"]["raw"])
        self.assertEqual(message["Subject"], "[ Weekly Restock Test ] 28 Dec 2026: 3 Low, 2 with Nothing on Order")
        text, html = (part.get_content().replace("\r\n", "\n") for part in message.iter_parts())
        self.assertTrue(text.startswith("TEST: would go to BUYING_LEAD\n"), text[:80])
        self.assertIn("X-BOUNDARIES - STOCK", html)
        # The text part keeps the table: the item with its New tag, its figures, then its low sizes.
        self.assertIn("LOW, NOTHING ON ORDER\nStock is at or below the reorder level.\nItem | Stock | Level | On order\n"
                      "- Example Trail Jacket, Black [New] | 5 | 26 | 0\n    S: 0 of 9, M: 5 of 17\n", text)
        self.assertIn("Place | Sold out | Refill | Order\n- Example shop and website | 2 | 1 | 1\n", text)
        for word in ("Low, already on order", "By place", "Please fix in the stock master sheet", "Row 12"):
            self.assertIn(word.upper(), text.upper())
            self.assertIn(word, html)

    def test_once_live_it_goes_to_the_buying_lead_only_and_replies_go_to_the_owner(self):
        (r,) = self.check(self.good, settings=RESTOCK_LIVE, render=True)
        accepted = r["accepted"]
        self.assertEqual((accepted["system"], accepted["to"], accepted["cc"], accepted["reply_to"]),
                         ("ACCOUNTS", "buying-lead@example.com", "", "owner@example.com"))
        message = sales.decode_raw(r["raw"]["raw"])
        self.assertEqual((message["Subject"], message["To"], message["Cc"], message["Bcc"]),
                         ("[ Weekly Restock ] 28 Dec 2026: 3 Low, 2 with Nothing on Order", "buying-lead@example.com", None, None))
        self.assertNotIn("TEST", message.as_string())
        # The monthly stock issue kind being live does not switch this one on.
        (r,) = self.check(self.good, settings=SENDER_LIVE)
        self.assertEqual((r["accepted"]["system"], r["accepted"]["to"]), ("ACCOUNTS-TEST", sales.TEST_INBOX))

    def test_the_documented_example_adds_up(self):
        """The example is what the restock job is built from, so its own figures must follow the documented rules."""
        report = self.good["notices"][0]["report"]
        tables = {s["heading"]: s for s in report["sections"] if s["kind"] == "table"}
        self.assertEqual(list(tables), ["Low, nothing on order", "Low, already on order", "By place"])
        items = {name: tables[name]["rows"] for name in list(tables)[:2]}
        for name, rows in items.items():
            self.assertEqual([c["label"] for c in tables[name]["columns"]], ["Item", "Stock", "Level", "On order"])
            for row in rows:
                stock, level, on_order = map(int, row["cells"][1:])
                self.assertLessEqual(stock, level)
                self.assertEqual(on_order > 0, name == "Low, already on order")
                sizes = re.findall(r"(\d+) of (\d+)", row.get("sub", ""))
                if sizes:
                    self.assertEqual((stock, level), tuple(sum(map(int, column)) for column in zip(*sizes)))
        self.assertEqual([c["label"] for c in tables["By place"]["columns"]], ["Place", "Sold out", "Refill", "Order"])
        for row in tables["By place"]["rows"]:
            sold_out, refill, order = map(int, row["cells"][1:])
            self.assertEqual(sold_out, refill + order)
        low, bare = (len(items["Low, nothing on order"]) + len(items["Low, already on order"]), len(items["Low, nothing on order"]))
        self.assertEqual(report["title"], "28 Dec 2026: %d low, %d with nothing on order" % (low, bare))
        self.assertEqual(self.good["notices"][0]["short"], report["title"])

    def test_a_week_with_nothing_low_still_sends_an_email_with_the_places(self):
        # A size with nothing left anywhere is always low, so no place has one to order.
        places = [dict(s, rows=[{"cells": ["Example shop and website", "2", "2", "0"]}, {"cells": ["Example marketplaces", "1", "1", "0"]},
                                {"cells": ["Example wholesale", "0", "0", "0"]}])
                  for s in self.good["notices"][0]["report"]["sections"] if s["heading"] == "By place"]
        event = self.with_report(short="28 Dec 2026: nothing is low", title="28 Dec 2026: nothing is low", status="OK",
                                 headline="None of the 12 items on the list is low.", sections=places,
                                 next="Move stock to a place that can be refilled.")
        (r,) = self.check(event, render=True)
        self.assertEqual(r["raw"]["render_code"], "")
        message = sales.decode_raw(r["raw"]["raw"])
        self.assertEqual(message["Subject"], "[ Weekly Restock Test ] 28 Dec 2026: Nothing Is Low")
        self.assertIn("Example shop and website", [part.get_content() for part in message.iter_parts()][1])

    def test_the_longest_email_the_contract_allows_still_has_its_tables(self):
        """60 item rows, every text at its documented limit and full of characters that grow when escaped."""
        columns, places = (self.good["notices"][0]["report"]["sections"][n]["columns"] for n in (0, 2))
        row = {"cells": [("Example 'A' & 'B' jacket " * 3)[:60], "12,345", "12,345", "12,345"], "tag": "New",
               "sub": ("XXL: 1,234 of 5,678, " * 6)[:120]}
        sections = [{"heading": "Low, nothing on order, %d of 3" % n, "kind": "table", "columns": columns, "rows": [row] * size}
                    for n, size in enumerate((25, 25, 1), 1)]
        sections += [{"heading": "Low, already on order", "kind": "table", "columns": columns, "rows": [row] * 9},
                     {"heading": "By place", "kind": "table", "intro": "i" * 200, "columns": places,
                      "rows": [{"cells": [("Example 'shop' & website " * 3)[:60], "12,345", "12,345", "12,345"]}] * 3},
                     {"heading": "Please fix in the stock master sheet", "kind": "bullets", "columns": [],
                      "rows": [{"cells": [("Row 123: the 'level' is not a number & " * 4)[:120]]}] * 10}]
        self.assertEqual(sum(len(s["rows"]) for s in sections[:4]), 60)
        (r,) = self.check(self.with_report(sections=sections, status="WARN", notes=["n" * 200] * 2, next="x" * 200),
                          settings=RESTOCK_LIVE, render=True)
        self.assertIs(r["accepted"]["valid"], True, r["accepted"])
        self.assertEqual(r["raw"]["render_code"], "", "over the sender's size limit the tables are lost")

    def test_every_held_week_becomes_one_operations_alert_in_plain_words(self):
        why = {"files_missing": "something it needs could not be found or opened", "stale_data": "too old",
               "unreadable": "something it needs is damaged, empty or not in the expected form", "tie_out": "do not match",
               "report_invalid": "did not pass the email check"}
        files = {"stock": "the hourly stock files", "orders": "the open orders file",
                 "levels": "the Reorder Level column in the stock master sheet", "report": "the built report"}
        cases = [(code, part) for code in RESTOCK_CODES for part in RESTOCK_PARTS]
        events = [dict(self.held, hold_code=code, held_part=part) for code, part in cases]
        for (code, part), r in zip(cases, self.check(*events)):
            with self.subTest(code=code, part=part):
                key = "restock_weekly_held:%s:%s" % (code, part)
                self.assertEqual((r["call"]["system"], r["call"]["severity"], r["call"]["key"]), ("AC2-STOCK", "ERROR", key))
                self.assertIs(r["accepted"]["valid"], True, r["accepted"])
                lines = r["call"]["lines"]
                if part == "state":
                    self.assertIn("cannot read its own record", lines[0])
                    self.assertNotIn("was not sent", "\n".join(lines))
                else:
                    self.assertTrue(lines[0].startswith("The weekly restock email for the week of 28 Dec 2026 was not sent: "),
                                    lines[0])
                    self.assertIn(why[code], lines[0])
                    self.assertIn("(%s)" % files[part], lines[0])
                self.assertIn('Next: see docs/restock_list.md, "A held week".', lines)
                self.assertIn("The task tries every hour up to 12:15 on Monday. After that, run it by hand by 3 Jan 2027, or "
                              "the list waits for the next Monday.", lines)
                self.assertEqual(lines[-1], "Code: %s | Part: %s | Run: %s" % (code, part, self.held["run_id"]))
                self.assertNotIn("stock issue", "\n".join(lines))

    def test_only_this_weeks_monday_is_accepted_on_any_singapore_day_of_it(self):
        for utc, ok in (("2026-12-27T15:59:00", False), ("2026-12-27T16:00:00", True), ("2026-12-28T04:00:00", True),
                        ("2027-01-03T15:59:00", True), ("2027-01-03T16:00:00", False)):
            (r,) = self.check(self.good, now_ms=int(datetime.fromisoformat(utc + "+00:00").timestamp() * 1000))
            with self.subTest(utc=utc):
                self.assertEqual(r["out"][0]["json"], {"valid": False, "reason": "STOCK_STALE"} if not ok
                                 else dict(r["out"][0]["json"], valid=True))

    def test_an_event_outside_the_contract_is_rejected(self):
        good, held = self.good, self.held

        def send(**over):
            return dict(copy.deepcopy(good), **over)

        def notice(**over):
            return send(notices=[dict(copy.deepcopy(good["notices"][0]), **over)])

        month = {k: v for k, v in good.items() if k != "week"}
        cases = {
            "STOCK_KEYS": [send(to="spy@example.com"), send(month="2026-12"), dict(month, month="2026-12"), month],
            "STOCK_SCHEMA": [send(schema="xb.restock_weekly.v2"), send(schema="constructor"), send(schema=None)],
            "STOCK_EVENT": [send(event="stock_issues_monthly")],
            "STOCK_RUN_ID": [send(run_id="si-20261228T080500-abc123"), send(run_id=good["run_id"] + "\n"), send(run_id=7)],
            "STOCK_WEEK": [send(week="2026-12"), send(week="2026-12-29"), send(week="2026-13-28"), send(week="2026-02-30"),
                           send(week="2026-12-28\n"), send(week=None), send(week=20261228)],
            "STOCK_STALE": [send(week="2026-12-21"), send(week="2027-01-04"), send(week="2025-12-29")],
            "STOCK_OUTCOME": [send(outcome="sent")],
            "STOCK_HOLD": [send(hold_code="tie_out"), send(held_part="levels"), dict(held, hold_code="disk_full"),
                           dict(held, hold_code="constructor"), dict(held, held_part="month_file"),
                           dict(held, held_part="list"), dict(held, held_part="purchasing"),
                           dict(held, held_part="constructor"), dict(held, held_part=None)],
            "STOCK_NOTICES": [send(notices=[]), send(notices=good["notices"] * 2), dict(held, notices=good["notices"])],
            "STOCK_NOTICE_KEYS": [notice(to="spy@example.com")],
            "STOCK_KIND": [notice(kind=si.KIND), notice(kind="SALES_WEEKLY_ALL")],
            "STOCK_REF": [notice(ref="week:2026-12-21"), notice(ref="month:2026-12"), notice(ref="restock_weekly:2026-12-28")],
            "STOCK_SHORT": [notice(short=" "), notice(short="x" * 101)],
            "STOCK_LINES": [notice(lines=[]), notice(lines=["x"] * 41)],
            "STOCK_REPORT": [notice(report=None), notice(report=dict(good["notices"][0]["report"], price="1"))],
        }
        flat = [(reason, body) for reason, bodies in cases.items() for body in bodies]
        for (reason, body), r in zip(flat, self.check(*[b for _, b in flat])):
            with self.subTest(reason=reason, body=str(body)[:120]):
                self.assertEqual(r["out"], [{"json": {"valid": False, "reason": reason}}])
                self.assertIsNone(r["call"])

    def test_no_weeks_of_sales_or_order_quantities_are_left(self):
        """The owner chose one reorder level (#292): these words belong to the rule it replaced."""
        gone = re.compile(r"order now|order soon|weeks? left|short by|to order now|weeks of sales|weeks to cover|quiet until|"
                          r"restock list workbook|core items?|evergreen|before a new order can arrive|restock_weekly\.(py|md)", re.I)
        paths = [sales.SENDER_RUNBOOK, ROOT / "docs" / "email_subjects.md", ROOT / "n8n-workflows" / "README.md",
                 ROOT / "n8n-workflows" / "accounts_notice_email.workflow.json", WORKFLOW]
        for path in paths:
            self.assertEqual([m.group(0) for m in gone.finditer(path.read_text(encoding="utf-8"))], [], path.name)

    def test_a_send_problem_is_logged_under_the_restock_key(self):
        (r,) = self.run_cases([{"judge": True, "now_ms": MONDAY_MS, "answer": {"outcome": "rejected", "reason": "NOTICE_KIND"},
                                "checked": {"valid": True, "outcome": "send", "key": "RESTOCK_WEEKLY:week:2026-12-28"}}])
        self.assertEqual((r["judge"]["status"], r["judge"]["log"], r["judge"]["log_row"]["key"]),
                         (422, True, "RESTOCK_WEEKLY:week:2026-12-28"))


if __name__ == "__main__":
    unittest.main()
