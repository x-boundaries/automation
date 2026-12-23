"""Offline contract of the inactive AC2 AP Due Reminder n8n export (AR/AP accounts notices).

No n8n instance, Gmail account or VM is contacted. The committed Code node is executed with the
local Node runtime against events built by the real exporter (a full run with fake data and a
recording transport); a valid event with lines is passed through the call node's mapping into the
committed Code node of the shared XB Accounts Notice Email sub-workflow. Every value here is
synthetic.
"""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT / "scripts", ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import autocount_arap_aging as arap  # noqa: E402
import autocount_arap_tracking as tracking  # noqa: E402
import test_ac2_arap_weekly_summary_workflow as weekly  # noqa: E402
import test_autocount_arap_aging as base  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "accounts_reminder.workflow.json"
OTHER_WORKFLOWS = [ROOT / "n8n-workflows" / name for name in (
    "ac2_arap_alert.workflow.json", "ac2_arap_weekly_summary.workflow.json", "accounts_notice_email.workflow.json")]
README = ROOT / "n8n-workflows" / "README.md"
RUNBOOK = ROOT / "docs" / "autocount2-automation" / "arap_aging_runbook.md"
WEBHOOK_NODE = "AC2 AP Reminder Webhook"
CODE_NODE = "Validate Reminder Event"
CALL_NODE = "Send Reminder Email"
RESPONSE_CODES = {
    "Respond Reminder Handled": 200,
    "Respond Event Rejected": 400,
    "Respond Internal Error": 500,
    "Respond Email Failed": 502,
}
EDGES = {
    (WEBHOOK_NODE, 0, CODE_NODE),
    (CODE_NODE, 0, "Event Is Valid"), (CODE_NODE, 1, "Respond Internal Error"),
    ("Event Is Valid", 0, "Anything To Send"), ("Event Is Valid", 1, "Respond Event Rejected"),
    ("Anything To Send", 0, CALL_NODE), ("Anything To Send", 1, "Respond Reminder Handled"),
    (CALL_NODE, 0, "Email Was Handled"), (CALL_NODE, 1, "Respond Internal Error"),
    ("Email Was Handled", 0, "Respond Reminder Handled"), ("Email Was Handled", 1, "Email Send Failed"),
    ("Email Send Failed", 0, "Respond Email Failed"), ("Email Send Failed", 1, "Respond Internal Error"),
}
ENV_VAR = "XB_FAKE_AP_REMINDER_SECRET"


def exporter_event(now, scope=None):
    """The event the real exporter POSTs on a run at ``now`` (fake book, recording transport)."""
    calls = []

    def transport(url, headers, body, timeout):
        calls.append(body)
        return 200

    with tempfile.TemporaryDirectory() as tmp:
        settings = arap.validate_settings({
            "source": {"server": base.FAKE_SERVER, "expected_database": base.FAKE_DB},
            "output": {"archive_root": str(Path(tmp) / "archive")},
            "ap_scope": scope or {"creditors": ["CRED-B03"]},
            "reminder": {"enabled": True, "webhook_url": "https://n8n.example.com/webhook/fake",
                         "secret_env_var": ENV_VAR},
        })
        session = base.FakeSession([base.fixture_data()])
        session.read_sql_time = lambda: now
        with contextlib.redirect_stdout(io.StringIO()):
            result = arap.run_once(settings, source=base.FakeSource(sessions=[session]),
                                   environ=dict(base.ENV, **{ENV_VAR: "fake"}), clock=lambda: now,
                                   sleep=lambda _s: None, reminder_transport=transport)
    assert result["reminder_status"] == "sent", result
    return json.loads(calls[0].decode("ascii"))


TUE = datetime(2026, 11, 17, 9, 30, 5, tzinfo=base.SGT)
MON = datetime(2026, 11, 16, 9, 30, 5, tzinfo=base.SGT)


class WorkflowShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        cls.nodes = weekly.nodes_of(cls.workflow)

    def test_inactive_mcp_hidden_unsaved_and_free_of_live_identity(self):
        self.assertIs(self.workflow["active"], False)
        self.assertEqual(self.workflow["name"], "AC2 AP Due Reminder")
        settings = self.workflow["settings"]
        self.assertIs(settings["availableInMCP"], False)
        # The webhook item carries the shared secret and the body supplier data.
        self.assertEqual(settings["saveDataSuccessExecution"], "none")
        self.assertEqual(settings["saveDataErrorExecution"], "none")
        self.assertIs(settings["saveManualExecutions"], False)
        self.assertIs(settings["saveExecutionProgress"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for node in self.workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
        allowed = {"n8n-nodes-base.webhook", "n8n-nodes-base.code", "n8n-nodes-base.if",
                   "n8n-nodes-base.executeWorkflow", "n8n-nodes-base.respondToWebhook", "n8n-nodes-base.stickyNote"}
        self.assertLessEqual({node["type"] for node in self.workflow["nodes"]}, allowed)

    def test_ids_are_its_own(self):
        mine = {node["id"] for node in self.workflow["nodes"]}
        self.assertEqual(len(mine), len(self.workflow["nodes"]))
        for path in OTHER_WORKFLOWS:
            other = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotEqual(self.workflow["id"], other["id"])
            self.assertNotEqual(self.workflow["versionId"], other["versionId"])
            self.assertFalse(mine & {node["id"] for node in other["nodes"]}, path.name)

    def test_graph_responses_and_error_outputs(self):
        self.assertEqual(weekly.edges_of(self.workflow), EDGES)
        params = self.nodes[WEBHOOK_NODE]["parameters"]
        self.assertEqual((params["httpMethod"], params["path"], params["authentication"], params["responseMode"]),
                         ("POST", "REPLACE_WITH_AP_REMINDER_WEBHOOK_PATH", "headerAuth", "responseNode"))
        for name, code in RESPONSE_CODES.items():
            self.assertEqual(self.nodes[name]["parameters"]["options"]["responseCode"], code, name)
        for name in (CODE_NODE, CALL_NODE):
            self.assertEqual(self.nodes[name].get("onError"), "continueErrorOutput", name)
        for key in ("retryOnFail", "maxTries", "waitBetweenTries", "continueOnFail", "alwaysOutputData"):
            self.assertNotIn(key, self.nodes[CALL_NODE])

    def test_call_pins_the_kind_and_the_day_ref(self):
        params = self.nodes[CALL_NODE]["parameters"]
        self.assertEqual(params["workflowId"],
                         {"__rl": True, "value": "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID", "mode": "id"})
        self.assertEqual(params["workflowInputs"]["value"], {
            "kind": "AP_DUE",
            "ref": "={{ 'apdue:' + $('Validate Reminder Event').first().json.day }}",
            "short": "={{ $('Validate Reminder Event').first().json.day }}",
            "lines": "={{ $('Validate Reminder Event').first().json.lines }}",
            "report": "={{ $('Validate Reminder Event').first().json.report }}",
        })
        self.assertEqual([(f["id"], f["type"]) for f in params["workflowInputs"]["schema"]],
                         [("kind", "string"), ("ref", "string"), ("short", "string"), ("lines", "array"),
                          ("report", "object")])
        self.assertIs(params["workflowInputs"]["convertFieldsToString"], False, "lines must stay an array")
        self.assertIs(params["options"]["waitForSubWorkflow"], True)

    def test_code_mirrors_the_exporter_contract(self):
        code = self.nodes[CODE_NODE]["parameters"]["jsCode"]
        self.assertIn("'%s'" % tracking.REMINDER_SCHEMA, code)
        self.assertIn("'%s'" % tracking.REMINDER_EVENT, code)
        line = next(line for line in code.splitlines() if line.startswith("const KEYS = ["))
        self.assertEqual(json.loads(line.split("=", 1)[1].strip().rstrip(";").replace("'", '"')),
                         list(tracking.REMINDER_PAYLOAD_KEYS))
        self.assertIn("const MAX_LINES = %d;" % tracking.MAX_LINES, code)
        self.assertIn("const MAX_BODY = %d;" % tracking.MAX_BODY, code)
        self.assertIn("const KEYED_MAX = %d;" % tracking.KEYED_MAX, code)
        for reader in (".headers", "['headers']", '["headers"]'):
            self.assertNotIn(reader, code, "the Code node must never read request headers")

    def test_notes_readme_and_runbook(self):
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"]
                          if n["type"] == "n8n-nodes-base.stickyNote")
        for text in ("Required manual configuration", "REPLACE_WITH_AP_REMINDER_WEBHOOK_PATH",
                     "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID", "XB Accounts Notice Email", "Off by default"):
            self.assertIn(text, notes)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### accounts_reminder.workflow.json", readme)
        self.assertIn("AC2 AP Due Reminder", readme)
        runbook = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("## AP due reminder", runbook)
        self.assertIn("accounts_reminder.workflow.json", runbook)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code node")
class WorkflowCodeExecutionTests(unittest.TestCase):
    def run_cases(self, cases):
        return weekly.run_node(weekly.HARNESS, WORKFLOW, cases, weekly.SUB_WORKFLOW, CODE_NODE, CALL_NODE,
                               json.dumps(weekly.NOTICE_SETTINGS))

    def test_the_real_exporter_event_becomes_one_accounts_notice(self):
        body = exporter_event(TUE)
        self.assertEqual((body["schema"], len(body["lines"])), ("xb.ac2.ap_due_reminder.v2", 4))
        self.assertEqual(body["report"]["status"], "TO DO")
        (result,) = self.run_cases([body])
        self.assertTrue(result["ok"], result)
        (item,) = result["out"]
        self.assertEqual(item["json"], {"valid": True, "day": "2026-11-17", "lines": body["lines"], "keyed_count": 2,
                                        "report": body["report"]})
        self.assertEqual(result["call"], {"kind": "AP_DUE", "ref": "apdue:2026-11-17", "short": "2026-11-17",
                                          "lines": body["lines"], "report": body["report"]})
        notice = result["sub"][0]["json"]
        self.assertIs(notice["valid"], True, notice)
        self.assertEqual(notice["report"], body["report"], "the sender gets the report unchanged")
        self.assertEqual((notice["system"], notice["key"], notice["to"]),
                         ("ACCOUNTS-TEST", "AP_DUE:apdue:2026-11-17", "ops@example.com"))
        self.assertEqual(notice["mail"]["subject"], "[ Accounts Test ] Supplier Payments Due, 17 Nov 2026")
        self.assertNotIn("FAKE-SECRET", json.dumps(result))

    def test_a_v1_event_from_the_older_exporter_is_still_one_lines_notice(self):
        good = exporter_event(TUE)
        v1 = {**{k: v for k, v in good.items() if k != "report"}, "schema": "xb.ac2.ap_due_reminder.v1"}
        (result,) = self.run_cases([v1])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["out"][0]["json"]["report"], None)
        self.assertIsNone(result["call"]["report"])
        notice = result["sub"][0]["json"]
        self.assertIs(notice["valid"], True, notice)
        self.assertIsNone(notice["report"])

    def test_a_day_with_nothing_due_answers_without_an_email(self):
        body = exporter_event(MON)
        self.assertEqual((body["lines"], body["report"]), ([], None))
        (result,) = self.run_cases([body])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["out"][0]["json"]["valid"], True)
        self.assertIsNone(result["call"], "no lines: the accounts notice is not called")
        self.assertIsNone(result["sub"])

    def test_each_accounts_notice_answer_gets_its_http_answer(self):
        self.assertEqual(weekly.route_outcomes(WORKFLOW), [code for _, code in weekly.OUTCOME_ROUTES])

    def test_every_departure_from_the_contract_is_rejected(self):
        good = exporter_event(TUE)
        entry = good["keyed"][0]
        cases = [
            ({**good, "amount": 1200}, "AP_REMINDER_KEYS"),
            ({k: v for k, v in good.items() if k != "keyed"}, "AP_REMINDER_KEYS"),
            ({**good, "schema": "xb.ac2.arap_weekly_summary.v1"}, "AP_REMINDER_SCHEMA"),
            ({k: v for k, v in good.items() if k != "report"}, "AP_REMINDER_KEYS"),  # v2 needs the report
            ({**good, "schema": "xb.ac2.ap_due_reminder.v1"}, "AP_REMINDER_KEYS"),  # v1 has none
            ({**good, "report": None}, "AP_REMINDER_REPORT"),  # lines without a report
            ({**good, "lines": [], "report": good["report"]}, "AP_REMINDER_REPORT"),  # a report with nothing to send
            ({**good, "report": {**good["report"], "to": "spy@example.com"}}, "AP_REMINDER_REPORT"),
            ({**good, "report": {**good["report"], "headline": "<b>Caf\u00e9</b>"}}, "AP_REMINDER_REPORT"),
            ({**good, "report": {**good["report"], "status": "PAY NOW"}}, "AP_REMINDER_REPORT"),
            ({**good, "report": {**good["report"], "notes": ["a", "b", "c"]}}, "AP_REMINDER_REPORT"),
            ({**good, "event": "ac2_arap_weekly_summary"}, "AP_REMINDER_EVENT"),
            ({**good, "run_id": "NOT-HEX"}, "AP_REMINDER_RUN_ID"),
            ({**good, "day": "2026-02-30"}, "AP_REMINDER_DAY"),
            ({**good, "day": 20261117}, "AP_REMINDER_DAY"),
            ({**good, "lines": "one line"}, "AP_REMINDER_LINES"),
            ({**good, "lines": good["lines"] + ["x"] * 40}, "AP_REMINDER_LINES"),
            ({**good, "lines": good["lines"][:1] + ["x" * 301]}, "AP_REMINDER_LINES"),
            ({**good, "lines": good["lines"][:1] + ["Café"]}, "AP_REMINDER_LINES"),
            ({**good, "lines": good["lines"][:1] + ["y" * 299] * 21}, "AP_REMINDER_LINES"),
            ({**good, "lines": ["- CRED-X Example: SGD 1.00, due Fri 2026-11-20"]}, "AP_REMINDER_LINES"),
            ({**good, "keyed": "none"}, "AP_REMINDER_KEYED"),
            ({**good, "keyed": [dict(entry, amount=1)]}, "AP_REMINDER_KEYED"),
            ({**good, "keyed": [dict(entry, creditor="")]}, "AP_REMINDER_KEYED"),
            ({**good, "keyed": [dict(entry, ref="Réf")]}, "AP_REMINDER_KEYED"),
            ({**good, "keyed": [dict(entry, doc_no=5)]}, "AP_REMINDER_KEYED"),
            ({**good, "keyed": [entry] * 1001}, "AP_REMINDER_KEYED"),
            ([], "AP_REMINDER_BODY"),
            (None, "AP_REMINDER_BODY"),
        ]
        for (case, reason), result in zip(cases, self.run_cases([c for c, _ in cases])):
            with self.subTest(reason=reason, case=str(case)[:80]):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertEqual(item["json"], {"valid": False, "reason": reason})
                self.assertIsNone(result["sub"], "a rejected event never reaches the accounts notice")


if __name__ == "__main__":
    unittest.main()
