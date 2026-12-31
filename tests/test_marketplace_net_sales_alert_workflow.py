"""Offline contract of the inactive "Marketplace Net Sales - Alert Email" n8n export (#520 row 90).

No n8n instance or mailbox is contacted. The committed Code nodes run with the local Node runtime, from the event that
scripts/marketplace_daily.py builds to the finished email of XB Ops Alert Email. The graph, settings and responses are
those of the reviewed courier alert. Every value here is made up.
"""

import json
import re
import shutil
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
import marketplace_daily as daily  # noqa: E402
from tests import ops_alert_chain  # noqa: E402
from tests.email_subjects import alert_subject  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "marketplace_net_sales_alert.workflow.json"
TEMPLATE = ROOT / "n8n-workflows" / "courier_statement_alert.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
SYSTEM, WEBHOOK_NODE = "NET-SALES", "Marketplace Alert Webhook"
DAY = date(2026, 12, 14)
CHANGE = {"month": "2026-11", "channel": "Shopee", "orders": 2, "orders_confirmed": 123456, "orders_now": 23450,
          "month_confirmed": None, "month_now": None, "new": True}


def edges_of(workflow):
    return {(source, index, link["node"]) for source, outputs in workflow["connections"].items()
            for index, branch in enumerate(outputs["main"]) for link in branch}


def result(changes=(CHANGE,), before=0, now=0):
    """The event of a good run, as the job builds it."""
    return daily.Alerts.result(mock.Mock(id="0003-20261228", record={"changed_after_confirmed": list(changes), "orders_without_reason": now}),
                               mock.Mock(record={"orders_without_reason": before}))


class WorkflowShapeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.workflow, cls.template = json.loads(cls.text), json.loads(TEMPLATE.read_text(encoding="utf-8"))
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}

    def test_inactive_hidden_unsaved_and_free_of_live_identity(self):
        self.assertIs(self.workflow["active"], False)
        settings = self.workflow["settings"]
        self.assertEqual((settings["availableInMCP"], settings["saveDataSuccessExecution"], settings["saveDataErrorExecution"]), (False, "none", "none"))
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for node in self.workflow["nodes"]:
            self.assertFalse({"credentials", "webhookId"} & set(node), node["name"])
        self.assertTrue(self.text.isascii())
        self.assertNotRegex(self.text, r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

    def test_the_graph_is_the_reviewed_courier_alert(self):
        """Every node but the check, the path, the system and the notes is the same."""
        def comparable(workflow, webhook):
            nodes = {}
            for node in workflow["nodes"]:
                node = json.loads(re.sub(r"-8(342|520)-", "-", json.dumps(node)).replace(webhook, "WEBHOOK"))
                if node["name"] == "WEBHOOK":
                    node["parameters"].pop("path")
                elif node["name"] == "Send Alert Email":
                    node["parameters"]["workflowInputs"]["value"].pop("system")
                elif node["name"] == "Validate Alert Event" or node["type"].endswith("stickyNote"):
                    node.pop("parameters")
                nodes[node["name"]] = node
            return nodes, {(s.replace(webhook, "WEBHOOK"), i, t) for s, i, t in edges_of(workflow)}, workflow["settings"]
        self.assertEqual(comparable(self.workflow, WEBHOOK_NODE), comparable(self.template, "Courier Alert Webhook"))
        self.assertNotEqual(self.workflow["versionId"], self.template["versionId"])

    def test_placeholders_system_and_notes(self):
        self.assertEqual(self.nodes[WEBHOOK_NODE]["parameters"]["path"], "REPLACE_WITH_MARKETPLACE_ALERT_WEBHOOK_PATH")
        call = self.nodes["Send Alert Email"]["parameters"]
        self.assertEqual((call["workflowId"]["value"], call["workflowInputs"]["value"]["system"]), ("REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", SYSTEM))
        code = self.nodes["Validate Alert Event"]["parameters"]["jsCode"]
        self.assertNotRegex(code, r"\.headers|\[.headers.\]")
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"] if n["type"].endswith("stickyNote"))
        for text in ("Required manual configuration", "REPLACE_WITH_MARKETPLACE_ALERT_WEBHOOK_PATH", "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "XB Ops Alert Email",
                     SYSTEM, "Header Auth", "Changes nothing", daily.ALERT_SCHEMA, "files_not_used", "goods_list_not_used", "job_stopped", "result_changed", "sign_in_needed", "files_missing", "marketplace_month_job.py"):
            self.assertIn(text, notes)
        self.assertNotIn("ourier", self.text)
        readme = README.read_text(encoding="utf-8")
        for text in ("### marketplace_net_sales_alert.workflow.json", f"`{SYSTEM}`", daily.ALERT_SCHEMA):
            self.assertIn(text, readme)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class EmailTest(unittest.TestCase):
    def emails(self, *events):
        """The finished email of each event, sent the way the job sends it (keys in alphabetical order)."""
        results = ops_alert_chain.send(WORKFLOW, SYSTEM, [json.loads(json.dumps(event, sort_keys=True)) for event in events])
        for event, found in zip(events, results):
            self.assertTrue(found.get("mail"), (event, found))
        return results

    def test_every_code_of_the_job_makes_an_email(self):
        """Also with the longest sentence. The second morning of one failure and of another have keys of their own."""
        events = [daily.Alerts.failure(code, "Shopee payments 2026-11", DAY) for code in daily.weekly.CODES]
        found = self.emails(*events)
        self.assertEqual(len({r["out"][0]["json"]["key"] for r in found}), len(events))
        for event, email in zip(events, found):
            title, step = {
                "files_not_used": ("SiteGiant files not used", "from SiteGiant again"),
                "goods_list_not_used": ("List of goods received not used", "from AutoCount again"),
                "job_stopped": ("Job stopped", "Forward this email to Claude.")}[event["kind"]]
            mail = email["mail"]
            self.assertEqual(mail["subject"], alert_subject(SYSTEM, title))
            for text in (event["what"], "14 Dec 2026", "Shopee payments 2026-11", step):
                self.assertIn(text, mail["text"])

    def test_a_file_named_after_another_system_is_no_reason_to_refuse_the_email(self):
        events = [daily.Alerts.failure("receives_wrong_day", f"stock-receives-{name}-20991231.csv", DAY) for name in ("COURIER", "AC2-STOCK", "XB05")]
        for found in self.emails(*events):
            self.assertIn("20991231.csv", found["mail"]["text"])

    def test_two_results_are_never_folded_into_one_email(self):
        runs = [{**result(), "run": run} for run in ("0003-20261228", "0004-20261228")]
        self.assertEqual([r["out"][0]["json"]["key"] for r in self.emails(*runs)], ["result:0003-20261228", "result:0004-20261228"])

    def test_a_changed_figure(self):
        month = {**CHANGE, "channel": "Lazada", "month": "2026-10", "orders": 1, "month_confirmed": 1000000, "month_now": 1234567}
        (found,) = self.emails(result([CHANGE, month]))
        self.assertEqual(found["mail"]["subject"], alert_subject(SYSTEM, "Confirmed figure changed"))
        (section,) = found["out"][0]["json"]["report"]["sections"]
        self.assertEqual([row["cells"] for row in section["rows"]],
                         [["Nov 2026, Shopee", "S$1,234.56", "S$234.50", "-S$1,000.06"], ["Oct 2026, Lazada", "S$10,000.00", "S$12,345.67", "S$2,345.67"]])
        self.assertIn("Only the 2 orders that changed", section["rows"][0]["sub"])
        self.assertIn("The whole month. 1 order changed.", section["rows"][1]["sub"])
        self.assertIn("Tell finance", found["mail"]["text"])

    def test_the_largest_email_still_goes_out(self):
        (found,) = self.emails(result([{**CHANGE, "orders_confirmed": 10**11, "orders_now": -10**11}] * 900, 3, 99999))
        report = found["out"][0]["json"]["report"]
        self.assertEqual((len(report["sections"][0]["rows"]), report["sections"][0]["rows"][-1]["cells"][0], len(report["sections"])), (21, "880 more", 2))
        self.assertIn("no filter on", " ".join(report["notes"]))  # what to do about the second table is not lost
        self.assertIn("Tell finance", report["next"])

    def test_more_orders_without_a_reason(self):
        (found,) = self.emails(result([], 1, 40))
        self.assertEqual(found["mail"]["subject"], alert_subject(SYSTEM, "Many more orders without a reason"))
        self.assertEqual(found["out"][0]["json"]["report"]["sections"][0]["rows"][0]["cells"], ["Orders that no rule explains", "1", "40"])
        self.assertIn("no filter on", found["out"][0]["json"]["report"]["next"])

    def test_the_test_emails_say_so(self):
        found = self.emails(*daily.Alerts.made_up(DAY))
        self.assertEqual(found[-1]["mail"]["subject"], alert_subject(SYSTEM, "Test, nothing to do: Confirmed figure changed"))
        titles = [r["out"][0]["json"]["report"]["title"].split(": ", 1) for r in found]
        self.assertEqual([t[1] for t in titles], ["SiteGiant files not used", "List of goods received not used", "Job stopped", "SiteGiant needs you to sign in again", "Confirmed figure changed"])
        for email in found:
            self.assertIn("Test, Nothing to Do", email["mail"]["subject"])
            self.assertIn("a test with made-up values", email["mail"]["text"])
            self.assertTrue(email["out"][0]["json"]["key"].startswith("test:"))
        (real,) = self.emails(daily.Alerts.sign_in(DAY))
        self.assertEqual(real["mail"]["subject"], alert_subject(SYSTEM, "SiteGiant needs you to sign in again"))

    def test_the_job_hears_whether_the_email_went_out(self):
        self.assertEqual(ops_alert_chain.routes(WORKFLOW, SYSTEM, ["sent", "folded", "folded_flood", "send_failed", "other"]),
                         {"sent": (True, False), "folded": (True, False), "folded_flood": (True, False), "send_failed": (False, True), "other": (False, False)})

    def test_anything_else_is_refused(self):
        failure, changed = daily.Alerts.failure("rows_differ", "returns", DAY), result([CHANGE], 0, 9)
        change = changed["changes"][0]
        bad = {
            "NET_SALES_BODY": [None, [], "x"],
            "NET_SALES_SCHEMA": [{**failure, "schema": "xb.marketplace_daily.alert.v2"}, {}],
            "NET_SALES_KIND": [{**failure, "kind": "toString"}, {**failure, "kind": None}],
            "NET_SALES_KEYS": [{**failure, "order": "x"}, {**failure, "kind": "result_changed"}, {k: v for k, v in changed.items() if k != "run"}],
            "NET_SALES_TEST": [{**failure, "test": "no"}],
            "NET_SALES_SINCE": [{**failure, "since": day} for day in ("2026-02-30", "14/12/2026", 20261214, None)],
            "NET_SALES_CODE": [{**failure, "code": code} for code in ("Rows differ", "", None)],
            "NET_SALES_WHAT": [{**failure, "what": what} for what in ("", " ", "x" * 201, "caf\u00e9", None)],
            "NET_SALES_WHERE": [{**failure, "where": where} for where in ("a@example.com", "C:\\folder", "x" * 61, None)],
            "NET_SALES_RUN": [{**changed, "run": "../0003-20261228"}],
            "NET_SALES_CHANGES": [{**changed, "changes": changes} for changes in (
                None, [None], [{**change, "order": "x"}], [{**change, "month": "2026-13"}], [{**change, "channel": "Other"}], [{**change, "of": "day"}],
                [{**change, "now": "0"}], [{**change, "now": 1.5}], [{**change, "orders": -1}], [change] * 21)] + [{**changed, "changes": [], "without_reason": None}],
            "NET_SALES_MORE": [{**changed, "more_changes": more} for more in (1, -1, None)],
            "NET_SALES_WITHOUT_REASON": [{**changed, "without_reason": orders} for orders in (9, {"before": 9, "now": 9}, {"before": None, "now": 9}, {"now": 9})],
        }
        cases = [(reason, body) for reason, bodies in bad.items() for body in bodies]
        for (reason, body), found in zip(cases, ops_alert_chain.send(WORKFLOW, SYSTEM, [body for _, body in cases])):
            self.assertEqual(found.get("out"), [{"json": {"valid": False, "reason": reason}}], (body, found))


if __name__ == "__main__":
    unittest.main()
