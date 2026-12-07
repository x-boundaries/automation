"""Offline contract of the inactive member sync error-alert n8n export (#155, owner 6 Dec 2026).

No n8n instance, Gmail account or VM is contacted. The committed Code node is executed with the
local Node runtime against events built by the real wrapper (xb_member_sync_alert.build_event),
and its output is checked against the committed Code node of the shared XB Ops Alert Email
sub-workflow. The workflow is a copy of the AC2 sales alert's shape (ac2_sales_alert.workflow.json);
the tests pin that the graph, settings and responses stay the same. Every value here is synthetic.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "directlocal") not in sys.path:
    sys.path.insert(0, str(ROOT / "directlocal"))

import xb_directlocal  # noqa: E402
import xb_member_sync_alert as alert  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "member_sync_error_alert.workflow.json"
SALES_WORKFLOW = ROOT / "n8n-workflows" / "ac2_sales_alert.workflow.json"
SUB_WORKFLOW = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
RUNBOOK = ROOT / "docs" / "autocount2-automation" / "member_sync_phase1.md"
WEBHOOK_NODE = "Member Sync Alert Webhook"
CODE_NODE = "Validate Alert Event"
CALL_NODE = "Send Alert Email"
SGT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 7, 9, 5, 30, tzinfo=SGT)
LINE_RE = re.compile(r"^[ -~]{0,300}$")
OTHER_SYSTEMS = ("AC2-STOCK", "AC2-ARAP", "AC2-SALES", "ENERGYGRID", "HEALTH", "KIT-RETAG", "MEMBER-POS", "XT-CODES", "XT-TILL")

HARNESS = r"""
const fs = require('fs');
const [workflowPath, subPath, casesPath] = process.argv.slice(2);
const codeOf = (path, name) => JSON.parse(fs.readFileSync(path, 'utf8')).nodes.find((n) => n.name === name).parameters.jsCode;
const code = codeOf(workflowPath, 'Validate Alert Event');
const subCode = codeOf(subPath, 'Validate Alert Request');
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const results = cases.map((body) => {
  const $input = { all: () => [{ json: { body, headers: { 'x-xb-alert-token': 'FAKE-SECRET-NOT-READ' } } }] };
  try {
    const out = new Function('$input', code)($input);
    let sub = null;
    if (out.length === 1 && out[0].json.valid === true) {
      const j = out[0].json;
      const call = { system: 'MEMBER-SYNC', severity: j.severity, key: j.key, short: j.short, lines: j.lines };
      sub = new Function('$input', subCode)({ all: () => [{ json: call }] });
    }
    return { ok: true, out, sub };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  }
});
process.stdout.write(JSON.stringify(results));
"""

# One detail per code, as the wrapper's judgement produces it.
DETAILS = {"sync_refused": "sync_config_unreadable", "sync_crashed": 1, "runs_unfinished": 2, "uncertain_writes": 3,
           "alert_unexpected": ["changelog_id_reset_detected"]}
# A real AutoCount refusal, made by the sync's own bridge reader.
LOGIN_REJECTED = xb_directlocal.bridge_failure_code(b'{"error":"autocount_login_rejected"}\n', 1)
LONGEST = "bridge_read_failed:" + "a" * 61  # 80 characters, the sync's longest code


def event(*codes, **details):
    problems = {code: details.get(code, DETAILS.get(code)) for code in codes}
    return alert.build_event(problems, NOW)


def nodes_of(workflow):
    return {node["name"]: node for node in workflow["nodes"]}


def edges_of(workflow):
    return {(s, i, link["node"]) for s, outs in workflow["connections"].items() for i, branch in enumerate(outs["main"])
            for link in branch}


class WorkflowShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        cls.nodes = nodes_of(cls.workflow)
        cls.sales = json.loads(SALES_WORKFLOW.read_text(encoding="utf-8"))

    def test_inactive_mcp_hidden_unsaved_and_free_of_live_identity(self):
        self.assertIs(self.workflow["active"], False)
        self.assertEqual(self.workflow["name"], "Member Sync - Error Alert")
        settings = self.workflow["settings"]
        self.assertIs(settings["availableInMCP"], False)
        self.assertEqual(settings["saveDataSuccessExecution"], "none")
        self.assertEqual(settings["saveDataErrorExecution"], "none")
        self.assertIs(settings["saveManualExecutions"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for node in self.workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])

    def test_same_shape_as_the_sales_alert_with_its_own_ids(self):
        rename = {"AC2 Sales Alert Webhook": WEBHOOK_NODE}
        self.assertEqual(edges_of(self.workflow), {(rename.get(s, s), i, rename.get(t, t)) for s, i, t in edges_of(self.sales)})
        self.assertEqual(self.workflow["settings"], self.sales["settings"])
        sales_nodes = {rename.get(n, n): node for n, node in nodes_of(self.sales).items()}
        self.assertEqual(set(self.nodes), set(sales_nodes))
        for name, node in self.nodes.items():
            other = sales_nodes[name]
            self.assertEqual((node["type"], node["typeVersion"], node.get("onError")),
                             (other["type"], other["typeVersion"], other.get("onError")), name)
            if node["type"] in ("n8n-nodes-base.if", "n8n-nodes-base.respondToWebhook"):
                same = json.dumps(node["parameters"]).replace("-9155-", "-8246-")
                self.assertEqual(json.loads(same), other["parameters"], name)
        self.assertNotEqual(self.workflow["id"], self.sales["id"])
        self.assertNotEqual(self.workflow["versionId"], self.sales["versionId"])
        mine = {node["id"] for node in self.workflow["nodes"]}
        self.assertEqual(len(mine), len(self.workflow["nodes"]))
        self.assertFalse(mine & {node["id"] for node in self.sales["nodes"]})

    def test_webhook_and_call_node(self):
        params = self.nodes[WEBHOOK_NODE]["parameters"]
        self.assertEqual((params["httpMethod"], params["path"], params["authentication"], params["responseMode"]),
                         ("POST", "REPLACE_WITH_MEMBER_SYNC_ALERT_WEBHOOK_PATH", "headerAuth", "responseNode"))
        call = self.nodes[CALL_NODE]["parameters"]
        self.assertEqual(call["workflowId"]["value"], "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID")
        self.assertEqual(call["workflowInputs"]["value"]["system"], "MEMBER-SYNC")
        sub = json.loads(SUB_WORKFLOW.read_text(encoding="utf-8"))
        self.assertIn("'MEMBER-SYNC'", next(n for n in sub["nodes"] if n["name"] == "Validate Alert Request")
                      ["parameters"]["jsCode"])

    def test_code_allowlist_mirrors_the_wrapper_contract(self):
        code = self.nodes[CODE_NODE]["parameters"]["jsCode"]
        self.assertIn("'%s'" % alert.EVENT_SCHEMA, code)
        self.assertIn("'%s'" % alert.EVENT_NAME, code)
        for name, values in {"KEYS": alert.EVENT_KEYS, "CODES": alert.ALERT_CODES}.items():
            line = next(line for line in code.splitlines() if line.startswith("const %s = [" % name))
            listed = json.loads(line.split("=", 1)[1].strip().rstrip(";").replace("'", '"'))
            self.assertEqual(listed, list(values), name)
        self.assertIn("const COUNT_MAX = %d;" % alert.COUNT_MAX, code)
        for reader in (".headers", "['headers']", '["headers"]'):
            self.assertNotIn(reader, code)

    def test_notes_readme_and_runbook(self):
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.stickyNote")
        for text in ("Required manual configuration", "REPLACE_WITH_MEMBER_SYNC_ALERT_WEBHOOK_PATH",
                     "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "XB Ops Alert Email", "MEMBER-SYNC",
                     "xb_member_sync_alert.py", alert.SETTINGS_NAME):
            self.assertIn(text, notes)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### member_sync_error_alert.workflow.json", readme)
        self.assertIn("Member Sync - Error Alert", readme)
        runbook = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("### Error alerts", runbook)
        self.assertIn("member_sync_error_alert.workflow.json", runbook)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code node")
class WorkflowCodeExecutionTests(unittest.TestCase):
    def run_cases(self, cases):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            cases_path = Path(tmp) / "cases.json"
            cases_path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SUB_WORKFLOW), str(cases_path)],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_real_wrapper_events_render_a_closed_email_request(self):
        cases = [
            (event("sync_refused"), "sync_refused:sync_config_unreadable", "sync_refused:sync_config_unreadable",
             ["Member sync: ERROR", "- The sync refused to run: sync_config_unreadable.", "Time: 2026-12-07 09:05 SGT",
              'section "Error alerts"', "Next: forward this email to Claude."]),
            (event("sync_crashed", sync_crashed=-1073741510), "sync_crashed", "sync_crashed", ["(exit code -1073741510)"]),
            (event("runs_unfinished", "uncertain_writes"), "runs_unfinished", "runs_unfinished+1",
             ["- 2 sync run(s) in the last hour did not finish.", "- 3 write(s) are uncertain"]),
            (event("sync_refused", sync_refused=LOGIN_REJECTED), "sync_refused:bridge_read_failed:autocount_login_rejected",
             "sync_refused:bridge_read_failed:autocount_login_rejected",
             ["- The sync refused to run: bridge_read_failed:autocount_login_rejected."]),
            (event("possible_duplicate_member", "shopify_write", "alert_unexpected",
                   alert_unexpected=["created_time_missing", "member_linked_to_other_customer"]),
             "possible_duplicate_member", "possible_duplicate_member+2",
             ["possible duplicate member", "Shopify customer create",
              "- A sync run raised an alert that is not a staff matter: created_time_missing.\n"
              "- A sync run raised an alert that is not a staff matter: member_linked_to_other_customer."]),
            (event("alert_unexpected"), "alert_unexpected:changelog_id_reset_detected",
             "alert_unexpected:changelog_id_reset_detected", ["not a staff matter: changelog_id_reset_detected."]),
        ]
        results = self.run_cases([body for body, *_ in cases])
        for (body, key, short, expected), result in zip(cases, results):
            with self.subTest(short=short):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertEqual(set(item["json"]), {"valid", "severity", "key", "short", "lines"})
                self.assertEqual((item["json"]["severity"], item["json"]["key"], item["json"]["short"]), ("ERROR", key, short))
                text = "\n".join(item["json"]["lines"])
                for line in expected:
                    self.assertIn(line, text)
                for leak in ("FAKE-SECRET",) + OTHER_SYSTEMS:
                    self.assertNotIn(leak, json.dumps(item))
                (sub,) = result["sub"]
                self.assertIs(sub["json"]["valid"], True, sub)

    def test_every_code_and_the_full_set_are_accepted_by_the_shared_email_sub_workflow(self):
        cases = [event(code) for code in alert.ALERT_CODES]
        cases.append(event(*alert.ALERT_CODES, runs_unfinished=alert.COUNT_MAX, uncertain_writes=alert.COUNT_MAX,
                           sync_crashed=alert.EXIT_CODE_MAX, sync_refused=LONGEST,
                           alert_unexpected=[LONGEST[:-1] + c for c in "abcde"]))
        cases.append(event("sync_refused", sync_refused=alert.UNREADABLE_REFUSAL))
        cases.append(event("alert_unexpected", alert_unexpected=[alert.UNREADABLE_ALERT]))
        for body, result in zip(cases, self.run_cases(cases)):
            with self.subTest(codes=body["codes"]):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertIs(item["json"]["valid"], True, item)
                extra = len(body["unexpected_alerts"]) - 1 if body["unexpected_alerts"] else 0
                self.assertEqual(len(item["json"]["lines"]), len(body["codes"]) + extra + 6)
                for line in item["json"]["lines"]:
                    self.assertRegex(line, LINE_RE)
                self.assertRegex(item["json"]["key"], r"^[A-Za-z0-9_:+.-]{1,120}$")
                self.assertRegex(item["json"]["short"], r"^[A-Za-z0-9_:+.-]{1,120}$")
                (sub,) = result["sub"]
                self.assertIs(sub["json"]["valid"], True, sub)

    def test_every_departure_from_the_contract_is_rejected(self):
        base = event("runs_unfinished")
        refused = event("sync_refused")
        crashed = event("sync_crashed")
        odd = event("alert_unexpected")
        cases = [
            {**base, "member_no": "M-FAKE-001"}, {**base, "phone": "FAKE-PHONE"},
            {k: v for k, v in base.items() if k != "exit_code"},
            {**base, "schema": "xb.ac2.sales_alert.v1"}, {**base, "event": "daily_summary"},
            {**base, "run_day_local": "2026-12-07T09:05"}, {**base, "run_time_local": "24:00"},
            {**base, "run_time_local": "9:05"},
            {**base, "codes": []}, {**base, "codes": "runs_unfinished"}, {**base, "codes": ["made_up"]},
            {**base, "codes": ["runs_unfinished", "runs_unfinished"]},
            {**event("sync_refused", "sync_crashed"), "codes": ["sync_crashed", "sync_refused"]},
            {**base, "codes": ["waiting_for_staff"]},
            {**base, "refusal_code": "sync_config_unreadable"}, {**refused, "refusal_code": None},
            {**refused, "refusal_code": "Not A Code"}, {**refused, "refusal_code": "x" * 81},
            {**refused, "refusal_code": "a/b"}, {**refused, "refusal_code": "A:b"},
            {**base, "unexpected_alerts": ["x"]}, {**odd, "unexpected_alerts": None}, {**odd, "unexpected_alerts": []},
            {**odd, "unexpected_alerts": "created_time_missing"}, {**odd, "unexpected_alerts": ["b_code", "a_code"]},
            {**odd, "unexpected_alerts": ["a_code", "a_code"]}, {**odd, "unexpected_alerts": ["Bad Code"]},
            {**odd, "unexpected_alerts": ["c%d" % i for i in range(6)]}, {**odd, "unexpected_alerts": ["x" * 81]},
            {**base, "exit_code": 1}, {**crashed, "exit_code": None}, {**crashed, "exit_code": "1"},
            {**crashed, "exit_code": 1.5}, {**crashed, "exit_code": 2 ** 32},
            {**base, "runs_unfinished": None}, {**base, "runs_unfinished": 0}, {**base, "runs_unfinished": "2"},
            {**base, "runs_unfinished": alert.COUNT_MAX + 1}, {**base, "uncertain_writes": 1},
            [], None, "text",
        ]
        for case, result in zip(cases, self.run_cases(cases)):
            with self.subTest(case=str(case)[:100]):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertEqual(item["json"]["valid"], False)
                self.assertRegex(item["json"]["reason"], r"^MEMBER_SYNC_ALERT_[A-Z_]+$")
                self.assertIsNone(result["sub"])


if __name__ == "__main__":
    unittest.main()
