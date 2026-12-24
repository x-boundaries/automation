"""Offline contract of the inactive AC2 AR/AP weekly summary n8n export (#321 tracking).

No n8n instance, Gmail account or VM is contacted. The committed Code node is executed with the
local Node runtime against events built by the real exporter (a full run with fake data and a
recording transport), and its output is checked against the committed Code node of the shared XB
Accounts Notice Email sub-workflow. The workflow keeps the AR/AP error alert's shape
(ac2_arap_alert.workflow.json); the tests pin that the graph, settings and responses stay the
same, and that each accounts notice answer maps to the right HTTP answer. Every value here is
synthetic.
"""

import contextlib
import io
import json
import shutil
import subprocess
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
import test_autocount_arap_aging as base  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "ac2_arap_weekly_summary.workflow.json"
ALERT_WORKFLOW = ROOT / "n8n-workflows" / "ac2_arap_alert.workflow.json"
SUB_WORKFLOW = ROOT / "n8n-workflows" / "accounts_notice_email.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
RUNBOOK = ROOT / "docs" / "autocount2-automation" / "arap_aging_runbook.md"
WEBHOOK_NODE = "AC2 ARAP Summary Webhook"
CODE_NODE = "Validate Summary Event"
CALL_NODE = "Send Summary Email"
RENAME_FROM_ALERT = {
    "AC2 ARAP Alert Webhook": WEBHOOK_NODE,
    "Validate Alert Event": CODE_NODE,
    "Send Alert Email": CALL_NODE,
    "Respond Alert Sent": "Respond Summary Sent",
}
RESPONSE_CODES = {
    "Respond Summary Sent": 200,
    "Respond Event Rejected": 400,
    "Respond Internal Error": 500,
    "Respond Email Failed": 502,
}
MONDAY = datetime(2026, 11, 23, 9, 30, 5, tzinfo=base.SGT)
SUMMARY_ENV_VAR = "XB_FAKE_ARAP_SUMMARY_SECRET"
# XB Accounts Notice Email's settings as the import step fills them (test mode, fake address).
NOTICE_SETTINGS = {
    "test_mode": True, "test_recipient": "ops@example.com", "director": "REPLACE_WITH_DIRECTOR_EMAIL",
    "accounts_lead": "REPLACE_WITH_ACCOUNTS_LEAD_EMAIL", "accounts_inbox": "REPLACE_WITH_ACCOUNTS_INBOX_EMAIL",
    "live_kinds": "", "sales_lead": "REPLACE_WITH_SALES_LEAD_EMAIL", "owner": "REPLACE_WITH_OWNER_EMAIL",
    "buying_lead": "REPLACE_WITH_BUYING_LEAD_EMAIL",
}
# The accounts notice answers and the HTTP answer each must give the VM.
OUTCOME_ROUTES = [
    ({"outcome": "sent", "reason": ""}, 200),
    ({"outcome": "held", "reason": "NOTICE_DUPLICATE"}, 200),
    ({"outcome": "send_failed", "reason": "gmail_error"}, 502),
    ({"outcome": "send_failed", "reason": "NOTICE_LOG_READ_FAILED"}, 502),
    ({"outcome": "held", "reason": "NOTICE_FLOOD"}, 502),
    ({"outcome": "rejected", "reason": "NOTICE_LINES"}, 500),
    ({"outcome": "something_new", "reason": ""}, 500),
]

HARNESS = r"""
const fs = require('fs');
const [workflowPath, casesPath, subPath, codeNode, callNode, settingsJson] = process.argv.slice(2);
const workflow = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const node = (wf, name) => wf.nodes.find((n) => n.name === name);
const code = node(workflow, codeNode).parameters.jsCode;
const pinned = node(workflow, callNode).parameters.workflowInputs.value;
const subCode = node(JSON.parse(fs.readFileSync(subPath, 'utf8')), 'Validate Notice Request').parameters.jsCode;
const settings = JSON.parse(settingsJson);
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
// The call node's mapping: each "={{ ... }}" value evaluated with $(codeNode) = the Code output.
const evaluate = (value, out) => {
  if (typeof value !== 'string' || !value.startsWith('={{')) return value;
  const $ = (name) => {
    if (name !== codeNode) throw new Error('unexpected node reference: ' + name);
    return { first: () => out };
  };
  return new Function('$', 'return (' + value.slice(3, -2) + ');')($);
};
const results = cases.map((body) => {
  const $input = { all: () => [{ json: { body, headers: { 'x-xb-alert-token': 'FAKE-SECRET-NOT-READ' } } }] };
  try {
    const out = new Function('$input', code)($input);
    let call = null;
    let sub = null;
    // A workflow with an "Anything To Send" If node (the AP due reminder) calls only when it is true.
    const gate = node(workflow, 'Anything To Send');
    const go = out.length === 1 && out[0].json.valid === true
      && (!gate || evaluate(gate.parameters.conditions.conditions[0].leftValue, out[0]) === true);
    if (go) {
      call = Object.fromEntries(Object.entries(pinned).map(([k, v]) => [k, evaluate(v, out[0])]));
      const $ = (name) => {
        const list = { 'When Called By Another Workflow': [call], 'Notice Settings': [settings] }[name];
        if (!list) throw new Error('unexpected node reference: ' + name);
        return { first: () => ({ json: list[0] }), all: () => list.map((json) => ({ json })) };
      };
      sub = new Function('$input', '$', subCode)({ all: () => [{ json: call }] }, $);
    }
    return { ok: true, out, call, sub };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  }
});
process.stdout.write(JSON.stringify(results));
"""

ROUTE_HARNESS = r"""
const fs = require('fs');
const [workflowPath, casesPath] = process.argv.slice(2);
const workflow = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const cond = (name) => workflow.nodes.find((n) => n.name === name).parameters.conditions.conditions[0].leftValue;
const test = (expr, json) => new Function('$json', 'return (' + expr.slice(3, -2) + ');')(json);
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
process.stdout.write(JSON.stringify(cases.map((json) => {
  if (test(cond('Email Was Handled'), json) === true) return 'handled';
  if (test(cond('Email Send Failed'), json) === true) return 'failed';
  return 'internal';
})));
"""


def run_node(script, workflow_path, cases, *extra):
    """Runs a Node harness: argv = workflow, cases file, extra arguments. Returns its parsed output."""
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "harness.js"
        harness.write_text(script, encoding="utf-8")
        cases_path = Path(tmp) / "cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        args = [shutil.which("node"), str(harness), str(workflow_path), str(cases_path)] + [str(a) for a in extra]
        done = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def route_outcomes(workflow_path):
    """The HTTP answer each accounts notice outcome gets, read from the committed If nodes."""
    names = run_node(ROUTE_HARNESS, workflow_path, [answer for answer, _ in OUTCOME_ROUTES])
    return [{"handled": 200, "failed": 502, "internal": 500}[name] for name in names]


def nodes_of(workflow):
    return {node["name"]: node for node in workflow["nodes"]}


def edges_of(workflow):
    return {
        (source, index, link["node"])
        for source, outputs in workflow["connections"].items()
        for index, branch in enumerate(outputs["main"])
        for link in branch
    }


def exporter_event(data=None, scope=None):
    """The event the real exporter POSTs on a Monday 09:30 run (fake book, recording transport)."""
    calls = []

    def transport(url, headers, body, timeout):
        calls.append(body)
        return 200

    with tempfile.TemporaryDirectory() as tmp:
        settings = arap.validate_settings({
            "source": {"server": base.FAKE_SERVER, "expected_database": base.FAKE_DB},
            "output": {"archive_root": str(Path(tmp) / "archive")},
            "parties": {"online_shop_debtor_codes": ["DEBT-WEB"]},
            "tracker": {"enabled": True},
            "summary": {"enabled": True, "webhook_url": "https://n8n.example.com/webhook/fake",
                        "secret_env_var": SUMMARY_ENV_VAR, "ar_overdue_min_amount": 200},
            **({"ap_scope": scope} if scope else {}),
        })
        source = base.FakeSource(sessions=[_dated(data or base.fixture_data())])
        with contextlib.redirect_stdout(io.StringIO()):
            result = arap.run_once(settings, source=source, environ=dict(base.ENV, **{SUMMARY_ENV_VAR: "fake"}),
                                   clock=lambda: MONDAY, sleep=lambda _s: None, summary_transport=transport)
    assert result["summary_status"] == "sent", result
    return json.loads(calls[0].decode("ascii"))


def _dated(data):
    session = base.FakeSession([data])
    session.read_sql_time = lambda: MONDAY
    return session


class WorkflowShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        cls.nodes = nodes_of(cls.workflow)
        cls.alert = json.loads(ALERT_WORKFLOW.read_text(encoding="utf-8"))

    def test_inactive_mcp_hidden_unsaved_and_free_of_live_identity(self):
        self.assertIs(self.workflow["active"], False)
        self.assertEqual(self.workflow["name"], "AC2 ARAP Export - Weekly Summary")
        settings = self.workflow["settings"]
        self.assertIs(settings["availableInMCP"], False)
        # The webhook item carries the shared secret and the body customer data.
        self.assertEqual(settings["saveDataSuccessExecution"], "none")
        self.assertEqual(settings["saveDataErrorExecution"], "none")
        self.assertIs(settings["saveManualExecutions"], False)
        self.assertIs(settings["saveExecutionProgress"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for node in self.workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])

    def test_ids_never_collide_with_the_error_alert(self):
        self.assertNotEqual(self.workflow["id"], self.alert["id"])
        self.assertNotEqual(self.workflow["versionId"], self.alert["versionId"])
        mine = {node["id"] for node in self.workflow["nodes"]}
        self.assertEqual(len(mine), len(self.workflow["nodes"]))
        self.assertFalse(mine & {node["id"] for node in self.alert["nodes"]})

    def test_same_shape_as_the_error_alert(self):
        rename = RENAME_FROM_ALERT
        self.assertEqual(edges_of(self.workflow),
                         {(rename.get(s, s), i, rename.get(t, t)) for s, i, t in edges_of(self.alert)})
        self.assertEqual(self.workflow["settings"], self.alert["settings"])
        theirs = {rename.get(name, name): node for name, node in nodes_of(self.alert).items()}
        self.assertEqual(set(self.nodes), set(theirs))
        for name, node in self.nodes.items():
            other = theirs[name]
            self.assertEqual((node["type"], node["typeVersion"], node.get("onError")),
                             (other["type"], other["typeVersion"], other.get("onError")), name)
            if node["type"] == "n8n-nodes-base.if" and name not in ("Email Was Handled", "Email Send Failed"):
                mine = dict(node["parameters"]["conditions"], conditions=[
                    {k: v for k, v in c.items() if k != "id"} for c in node["parameters"]["conditions"]["conditions"]])
                ref = dict(other["parameters"]["conditions"], conditions=[
                    {k: v for k, v in c.items() if k != "id"} for c in other["parameters"]["conditions"]["conditions"]])
                self.assertEqual(mine, ref, name)

    def test_webhook_responses_and_error_outputs(self):
        params = self.nodes[WEBHOOK_NODE]["parameters"]
        self.assertEqual((params["httpMethod"], params["path"], params["authentication"], params["responseMode"]),
                         ("POST", "REPLACE_WITH_ARAP_SUMMARY_WEBHOOK_PATH", "headerAuth", "responseNode"))
        for name, code in RESPONSE_CODES.items():
            self.assertEqual(self.nodes[name]["parameters"]["options"]["responseCode"], code, name)
        for name in (CODE_NODE, CALL_NODE):
            self.assertEqual(self.nodes[name].get("onError"), "continueErrorOutput", name)

    def test_call_pins_the_kind_and_the_week_ref(self):
        params = self.nodes[CALL_NODE]["parameters"]
        self.assertEqual(params["workflowId"],
                         {"__rl": True, "value": "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID", "mode": "id"})
        self.assertEqual(params["workflowInputs"]["value"], {
            "kind": "AR_OVERDUE_WEEKLY",
            "ref": "={{ 'week:' + $('Validate Summary Event').first().json.week }}",
            "short": "={{ $('Validate Summary Event').first().json.week }}",
            "lines": "={{ $('Validate Summary Event').first().json.lines }}",
            "report": "={{ $('Validate Summary Event').first().json.report }}",
        })
        self.assertEqual([(f["id"], f["type"]) for f in params["workflowInputs"]["schema"]],
                         [("kind", "string"), ("ref", "string"), ("short", "string"), ("lines", "array"),
                          ("report", "object")])
        self.assertIs(params["workflowInputs"]["convertFieldsToString"], False, "lines must stay an array")
        self.assertIs(params["options"]["waitForSubWorkflow"], True)
        for key in ("retryOnFail", "maxTries", "waitBetweenTries", "continueOnFail", "alwaysOutputData"):
            self.assertNotIn(key, self.nodes[CALL_NODE])

    def test_code_mirrors_the_exporter_contract(self):
        code = self.nodes[CODE_NODE]["parameters"]["jsCode"]
        self.assertIn("'%s'" % tracking.SUMMARY_SCHEMA, code)
        self.assertIn("'%s'" % tracking.SUMMARY_EVENT, code)
        for name, values in (("KEYS", tracking.SUMMARY_PAYLOAD_KEYS), ("OTHER_SYSTEMS", tracking.OTHER_SYSTEMS)):
            line = next(line for line in code.splitlines() if line.startswith("const %s = [" % name))
            listed = json.loads(line.split("=", 1)[1].strip().rstrip(";").replace("'", '"'))
            self.assertEqual(listed, list(values), name)
        self.assertIn("const MAX_LINES = %d;" % tracking.MAX_LINES, code)
        self.assertIn("const MAX_BODY = %d;" % tracking.MAX_BODY, code)
        for reader in (".headers", "['headers']", '["headers"]'):
            self.assertNotIn(reader, code, "the Code node must never read request headers")

    def test_notes_readme_and_runbook(self):
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"]
                          if n["type"] == "n8n-nodes-base.stickyNote")
        for text in ("Required manual configuration", "REPLACE_WITH_ARAP_SUMMARY_WEBHOOK_PATH",
                     "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID", "XB Accounts Notice Email", "Off by default"):
            self.assertIn(text, notes)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### ac2_arap_weekly_summary.workflow.json", readme)
        self.assertIn("AC2 ARAP Export - Weekly Summary", readme)
        runbook = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("## Tracker and weekly summary", runbook)
        self.assertIn("ac2_arap_weekly_summary.workflow.json", runbook)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code node")
class WorkflowCodeExecutionTests(unittest.TestCase):
    def run_cases(self, cases):
        return run_node(HARNESS, WORKFLOW, cases, SUB_WORKFLOW, CODE_NODE, CALL_NODE, json.dumps(NOTICE_SETTINGS))

    def test_the_real_exporter_event_becomes_one_accounts_notice(self):
        body = exporter_event()
        (result,) = self.run_cases([body])
        self.assertTrue(result["ok"], result)
        (item,) = result["out"]
        self.assertEqual(body["schema"], "xb.ac2.arap_weekly_summary.v2")
        self.assertEqual(item["json"], {"valid": True, "week": "2026-11-23", "lines": body["lines"],
                                        "report": body["report"]})
        self.assertEqual(result["call"], {"kind": "AR_OVERDUE_WEEKLY", "ref": "week:2026-11-23",
                                          "short": "2026-11-23", "lines": body["lines"], "report": body["report"]})
        (sub,) = result["sub"]
        notice = sub["json"]
        self.assertIs(notice["valid"], True, notice)
        self.assertEqual(notice["report"], body["report"], "the sender gets the report unchanged")
        self.assertEqual((notice["system"], notice["key"], notice["to"], notice["cc"]),
                         ("ACCOUNTS-TEST", "AR_OVERDUE_WEEKLY:week:2026-11-23", "ops@example.com", ""))
        self.assertEqual(notice["mail"]["subject"], "[ Accounts Test ] Overdue Customers, Week of 23 Nov 2026")
        self.assertNotIn("FAKE-SECRET", json.dumps(result))

    def test_a_v1_event_from_the_older_exporter_is_still_one_lines_notice(self):
        # The VM runs the older exporter until its pinned clone moves on: the webhook is updated first.
        good = exporter_event()
        v1 = {**{k: v for k, v in good.items() if k != "report"}, "schema": "xb.ac2.arap_weekly_summary.v1"}
        (result,) = self.run_cases([v1])
        self.assertEqual(result["out"][0]["json"], {"valid": True, "week": "2026-11-23", "lines": good["lines"],
                                                    "report": None})
        self.assertIsNone(result["call"]["report"])
        notice = result["sub"][0]["json"]
        self.assertIs(notice["valid"], True, notice)
        self.assertIsNone(notice["report"])

    def test_each_accounts_notice_answer_gets_its_http_answer(self):
        self.assertEqual(route_outcomes(WORKFLOW), [code for _, code in OUTCOME_ROUTES])

    def test_a_long_real_event_still_passes_the_sender(self):
        data = base.fixture_data()
        data["ar_parties"] += [base.party("DEBT-L%02d" % i, "Example HEALTH Club é %02d %s" % (i, "x" * 60))
                               for i in range(50)]
        data["ar_invoice"] += [base.debit(900 + i, "DEBT-L%02d" % i, "2026-08-01", "2026-08-31", "999.00")
                               for i in range(50)]
        (result,) = self.run_cases([exporter_event(data)])
        self.assertIs(result["out"][0]["json"]["valid"], True, result)
        self.assertIs(result["sub"][0]["json"]["valid"], True, result)
        self.assertLessEqual(len(result["call"]["lines"]), tracking.MAX_LINES)
        self.assertEqual(result["sub"][0]["json"]["report"], result["call"]["report"])

    def test_an_all_suppliers_event_passes_the_sender(self):
        # ap_scope "all": the suppliers table names every supplier's invoices and one line stands in
        # for the unkeyed-supplier list; the n8n check and the sender take it unchanged.
        for start in ("2026-11-15", "2026-12-01"):
            with self.subTest(from_doc_date=start):
                body = exporter_event(scope={"creditors": "all", "from_doc_date": start})
                self.assertIn("All suppliers are included", "\n".join(body["lines"]))
                (result,) = self.run_cases([body])
                self.assertIs(result["out"][0]["json"]["valid"], True, result)
                self.assertIs(result["sub"][0]["json"]["valid"], True, result)
                self.assertEqual(result["sub"][0]["json"]["report"], body["report"])

    def test_every_departure_from_the_contract_is_rejected(self):
        good = exporter_event()
        cases = [
            ({**good, "amount": 1200}, "ARAP_SUMMARY_KEYS"),
            ({k: v for k, v in good.items() if k != "report"}, "ARAP_SUMMARY_KEYS"),  # v2 needs the report
            ({**good, "schema": "xb.ac2.arap_weekly_summary.v1"}, "ARAP_SUMMARY_KEYS"),  # v1 has none
            ({**good, "report": None}, "ARAP_SUMMARY_REPORT"),
            ({**good, "report": {**good["report"], "to": "spy@example.com"}}, "ARAP_SUMMARY_REPORT"),
            ({**good, "report": {**good["report"], "headline": "<b>Café</b>"}}, "ARAP_SUMMARY_REPORT"),
            ({**good, "report": {**good["report"], "kpis": [{"label": "a", "value": "b", "tone": "red"}]}},
             "ARAP_SUMMARY_REPORT"),
            ({**good, "report": {**good["report"], "notes": ["Example HEALTH Club"]}}, "ARAP_SUMMARY_OTHER_SYSTEM"),
            ({k: v for k, v in good.items() if k != "run_id"}, "ARAP_SUMMARY_KEYS"),
            ({**good, "schema": "xb.ac2.arap_alert.v1"}, "ARAP_SUMMARY_SCHEMA"),
            ({**good, "event": "ac2_arap_alert"}, "ARAP_SUMMARY_EVENT"),
            ({**good, "run_id": "NOT-HEX"}, "ARAP_SUMMARY_RUN_ID"),
            ({**good, "week_start": "2026-11-24"}, "ARAP_SUMMARY_WEEK"),  # a Tuesday
            ({**good, "week_start": "2026-02-30"}, "ARAP_SUMMARY_WEEK"),
            ({**good, "week_start": 20261123}, "ARAP_SUMMARY_WEEK"),
            ({**good, "lines": []}, "ARAP_SUMMARY_LINES"),
            ({**good, "lines": "one line"}, "ARAP_SUMMARY_LINES"),
            ({**good, "lines": good["lines"] + ["x"] * (41 - len(good["lines"]))}, "ARAP_SUMMARY_LINES"),  # 41 lines
            ({**good, "lines": good["lines"][:1] + ["x" * 301]}, "ARAP_SUMMARY_LINES"),
            ({**good, "lines": good["lines"][:1] + ["Café"]}, "ARAP_SUMMARY_LINES"),
            ({**good, "lines": good["lines"][:1] + ["tab\there"]}, "ARAP_SUMMARY_LINES"),
            ({**good, "lines": good["lines"][:1] + ["y" * 299] * 21}, "ARAP_SUMMARY_LINES"),  # over 6000
            ({**good, "lines": ["Weekly AR/AP summary, week of 2026-11-16 (x)"]}, "ARAP_SUMMARY_LINES"),
            ({**good, "lines": good["lines"] + ["- DEBT-X Example HEALTH Club"]}, "ARAP_SUMMARY_OTHER_SYSTEM"),
            ([], "ARAP_SUMMARY_BODY"),
            (None, "ARAP_SUMMARY_BODY"),
        ]
        for (case, reason), result in zip(cases, self.run_cases([c for c, _ in cases])):
            with self.subTest(reason=reason, case=str(case)[:80]):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertEqual(item["json"], {"valid": False, "reason": reason})
                self.assertIsNone(result["sub"], "a rejected event never reaches the accounts notice")


if __name__ == "__main__":
    unittest.main()
