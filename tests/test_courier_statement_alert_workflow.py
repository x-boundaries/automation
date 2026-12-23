"""Offline contract of the inactive "Courier Statements - Sign-in Alert Email" n8n export.

No n8n instance, Gmail account or courier portal is contacted. The committed Code node is run with the
local Node runtime against events built by the downloader's own build_payload (round trip) and literal
departures from the contract. A valid result is handed to the committed check of the shared XB Ops Alert
Email sub-workflow, report included. The graph, settings and responses are the reviewed XT till alert's.
Every value here is synthetic.
"""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tests.email_subjects import alert_subject  # noqa: E402
WORKFLOW = ROOT / "n8n-workflows" / "courier_statement_alert.workflow.json"
TEMPLATE = ROOT / "n8n-workflows" / "xt_till_status_alert.workflow.json"
SUB_WORKFLOW = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
WEBHOOK_NODE = "Courier Alert Webhook"
SYSTEM = "COURIER"
KEYS = ["schema", "event", "code", "reason", "since", "account", "portal"]
COPY_KEYS = ["schema", "event", "since", "failures", "more", "portal"]


def downloader():
    sys.path.insert(0, str(ROOT / "courier-statement-downloader"))
    from courier_statement_downloader import alert, errors

    return alert, errors


def event(**overrides):
    body = {"schema": "xb.courier.sign_in_alert.v1", "event": "sign_in_needed", "code": "LL_SIGN_IN_NEEDED",
            "reason": "login_page", "since": "2026-12-06", "account": "***ltd", "portal": "Courier"}
    body.update(overrides)
    return body


def copy_event(**overrides):
    body = {"schema": "xb.courier.copy_alert.v1", "event": "copy_failed", "since": "2026-12-06",
            "failures": [{"month": "2026-10", "reason": "different_file"}, {"month": "2026-11", "reason": "write_failed"}],
            "more": 0, "portal": "Courier"}
    body.update(overrides)
    return body


def nodes_of(workflow):
    return {node["name"]: node for node in workflow["nodes"]}


def edges_of(workflow):
    return {(source, index, link["node"]) for source, outputs in workflow["connections"].items()
            for index, branch in enumerate(outputs["main"]) for link in branch}


HARNESS = r"""
const fs = require('fs');
const [workflowPath, subPath, casesPath, system] = process.argv.slice(2);
const codeOf = (path, name) => JSON.parse(fs.readFileSync(path, 'utf8')).nodes.find((n) => n.name === name).parameters.jsCode;
const code = codeOf(workflowPath, 'Validate Alert Event');
const subCode = codeOf(subPath, 'Validate Alert Request');
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
process.stdout.write(JSON.stringify(cases.map((body) => {
  const $input = { all: () => [{ json: { body, headers: { 'x-courier-alert': 'FAKE-SECRET-NOT-READ' } } }] };
  try {
    const out = new Function('$input', code)($input);
    let sub = null;
    if (out.length === 1 && out[0].json.valid === true) {
      const j = out[0].json;
      const call = { system, severity: j.severity, key: j.key, short: j.short, lines: j.lines, report: j.report };
      sub = new Function('$input', subCode)({ all: () => [{ json: call }] });
    }
    return { ok: true, out, sub };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  }
})));
"""


class WorkflowShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        cls.nodes = nodes_of(cls.workflow)
        cls.template = json.loads(TEMPLATE.read_text(encoding="utf-8"))

    def test_inactive_hidden_unsaved_and_free_of_live_identity(self):
        self.assertIs(self.workflow["active"], False)
        self.assertEqual(self.workflow["name"], "Courier Statements - Sign-in Alert Email")
        settings = self.workflow["settings"]
        self.assertIs(settings["availableInMCP"], False)
        self.assertEqual((settings["saveDataSuccessExecution"], settings["saveDataErrorExecution"]), ("none", "none"))
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for node in self.workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertTrue(text.isascii())
        self.assertNotRegex(text, r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

    def test_same_graph_settings_and_responses_as_the_reviewed_till_alert(self):
        rename = {"XT Till Status Webhook": WEBHOOK_NODE}
        self.assertEqual(edges_of(self.workflow),
                         {(rename.get(s, s), i, rename.get(t, t)) for s, i, t in edges_of(self.template)})
        self.assertEqual(self.workflow["settings"], self.template["settings"])
        other = {rename.get(name, name): node for name, node in nodes_of(self.template).items()}
        self.assertEqual(set(self.nodes), set(other))
        for name, node in self.nodes.items():
            self.assertEqual((node["type"], node["typeVersion"], node.get("onError")),
                             (other[name]["type"], other[name]["typeVersion"], other[name].get("onError")), name)
            if node["type"] in ("n8n-nodes-base.if", "n8n-nodes-base.respondToWebhook"):
                same = json.dumps(node["parameters"]).replace("-8342-", "-8355-")
                self.assertEqual(json.loads(same), other[name]["parameters"], name)
        mine = {node["id"] for node in self.workflow["nodes"]}
        self.assertFalse(mine & {node["id"] for node in self.template["nodes"]})
        self.assertNotEqual(self.workflow["versionId"], self.template["versionId"])

    def test_webhook_and_call_node(self):
        params = self.nodes[WEBHOOK_NODE]["parameters"]
        self.assertEqual((params["httpMethod"], params["authentication"], params["responseMode"], params["path"]),
                         ("POST", "headerAuth", "responseNode", "REPLACE_WITH_COURIER_ALERT_WEBHOOK_PATH"))
        call = self.nodes["Send Alert Email"]["parameters"]
        self.assertEqual(call["workflowId"]["value"], "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID")
        value = call["workflowInputs"]["value"]
        self.assertEqual(value["system"], SYSTEM)
        self.assertEqual(value["report"], "={{ $json.report }}")
        sub = nodes_of(json.loads(SUB_WORKFLOW.read_text(encoding="utf-8")))
        self.assertRegex(sub["Validate Alert Request"]["parameters"]["jsCode"],
                         r"\nconst SYSTEMS = \[[^\]\n]*'COURIER'[^\]\n]*\];\n")

    def test_code_mirrors_the_downloaders_contract(self):
        alert, errors = downloader()
        code = self.nodes["Validate Alert Event"]["parameters"]["jsCode"]
        self.assertEqual(list(alert.PAYLOAD_KEYS), KEYS)
        self.assertIn("const KEYS = [%s];" % ", ".join("'%s'" % key for key in KEYS), code)
        self.assertIn("'%s'" % alert.ALERT_SCHEMA, code)
        self.assertIn("'%s'" % alert.ALERT_EVENT, code)
        reasons = "LL_SIGN_IN_NEEDED: [%s]" % ", ".join("'%s'" % r for r in errors.SIGN_IN_REASONS)
        self.assertIn(reasons, code)
        self.assertIn("LL_WRONG_ACCOUNT: ['%s']" % alert.WRONG_ACCOUNT_REASON, code)
        self.assertEqual(list(alert.COPY_PAYLOAD_KEYS), COPY_KEYS)
        self.assertIn("const COPY_KEYS = [%s];" % ", ".join("'%s'" % key for key in COPY_KEYS), code)
        self.assertIn("'%s'" % alert.COPY_ALERT_SCHEMA, code)
        self.assertIn("'%s'" % alert.COPY_ALERT_EVENT, code)
        self.assertIn("const MAX_FAILURES = %d;" % alert.MAX_COPY_FAILURES, code)
        for reader in (".headers", "['headers']", '["headers"]'):
            self.assertNotIn(reader, code)

    def test_notes_and_readme(self):
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"]
                          if n["type"] == "n8n-nodes-base.stickyNote")
        for text in ("Required manual configuration", "REPLACE_WITH_COURIER_ALERT_WEBHOOK_PATH",
                     "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "XB Ops Alert Email", SYSTEM, "Header Auth",
                     "Changes nothing", "needs you to sign in again", "xb.courier.copy_alert.v1",
                     "statement not copied to the shared drive"):
            self.assertIn(text, notes)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### courier_statement_alert.workflow.json", readme)
        self.assertIn("`COURIER`", readme)
        self.assertIn("xb.courier.copy_alert.v1", readme)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code node")
class WorkflowCodeExecutionTests(unittest.TestCase):
    def run_cases(self, cases):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            cases_path = Path(tmp) / "cases.json"
            cases_path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SUB_WORKFLOW),
                                   str(cases_path), SYSTEM], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_every_event_the_downloader_can_send_makes_one_accepted_email(self):
        alert, errors = downloader()
        cases = [alert.build_payload("LL_SIGN_IN_NEEDED", reason, date(2026, 12, 6), "***ltd", "Courier")
                 for reason in errors.SIGN_IN_REASONS]
        cases.append(alert.build_payload("LL_WRONG_ACCOUNT", "wrong_account", date(2026, 12, 6), "***ltd", "Courier"))
        whys = set()
        for body, result in zip(cases, self.run_cases(cases)):
            self.assertTrue(result["ok"], result)
            (item,) = result["out"]
            j = item["json"]
            self.assertEqual(set(j), {"valid", "severity", "key", "short", "lines", "report"})
            self.assertEqual((j["valid"], j["severity"]), (True, "WARN"))
            self.assertEqual(j["key"], "sign_in:%s:2026-12-06" % body["reason"])
            report = j["report"]
            self.assertEqual((report["title"], report["status"]), ("Courier needs you to sign in again", "TO DO"))
            self.assertEqual(alert_subject(SYSTEM, report["title"]), "[ Courier Statements ] Courier Needs You to Sign in Again")
            (section,) = report["sections"]
            (row,) = section["rows"]
            self.assertEqual(row["cells"][:2], ["Courier sign-in", "TO DO"])
            self.assertEqual(j["lines"], ["- " + " | ".join(row["cells"])])  # one line per table row
            self.assertEqual(len(report["notes"]), 1)
            self.assertIn("sign-in shortcut", report["next"])
            whys.add(row["cells"][2])
            text = json.dumps(item)
            self.assertNotIn("FAKE-SECRET", text)
            self.assertNotIn("XB alert", text)
            (sub,) = result["sub"]
            self.assertIs(sub["json"]["valid"], True, sub)
            self.assertEqual(sub["json"]["system"], SYSTEM)
        self.assertEqual(len(whys), len(cases))  # every reason has its own plain line

    def test_a_failed_copy_makes_one_accepted_email_that_names_every_month(self):
        alert, _ = downloader()
        from courier_statement_downloader.drive_copy import COPY_REASONS

        months = ["%d-%02d" % (y, m) for y in (2024, 2025) for m in range(1, 13)]
        few = list(zip(months, COPY_REASONS))
        many = [(month, "folder_missing") for month in months]
        cases = [alert.build_copy_payload(failures, date(2026, 12, 6), "Courier") for failures in (few, many)]
        small, large = self.run_cases(cases)
        for result, first in ((small, "2024-01"), (large, "2024-01")):
            self.assertTrue(result["ok"], result)
            j = result["out"][0]["json"]
            self.assertEqual((j["valid"], j["severity"], j["key"]), (True, "WARN", "copy_failed:2026-12-06:" + first))
            self.assertEqual((j["report"]["title"], j["report"]["status"]),
                             ("Courier statement not copied to the shared drive", "TO DO"))
            self.assertEqual(alert_subject(SYSTEM, j["report"]["title"]),
                             "[ Courier Statements ] Courier Statement Not Copied to the Shared Drive")
            self.assertIn("Google Drive", j["report"]["next"])
            self.assertIs(result["sub"][0]["json"]["valid"], True, result["sub"])
            self.assertEqual(j["lines"], ["- " + " | ".join(r["cells"]) for r in j["report"]["sections"][0]["rows"]])
        rows = [r["cells"] for r in small["out"][0]["json"]["report"]["sections"][0]["rows"]]
        self.assertEqual([r[0] for r in rows], ["Jan 2024", "Feb 2024", "Mar 2024", "Apr 2024", "May 2024"])
        self.assertEqual(len({r[2] for r in rows}), len(COPY_REASONS))  # every reason has its own plain line
        rows = [r["cells"] for r in large["out"][0]["json"]["report"]["sections"][0]["rows"]]
        self.assertEqual((len(rows), rows[-1][0]), (21, "4 more months"))

    def test_every_departure_from_the_copy_contract_is_rejected(self):
        one = {"month": "2026-10", "reason": "write_failed"}
        months = [{"month": "2024-%02d" % m, "reason": "write_failed"} for m in range(1, 13)]
        bad = {
            "COURIER_KEYS": [{k: v for k, v in copy_event().items() if k != "more"}, {**copy_event(), "folder": "x"},
                             dict(reversed(list(copy_event().items())))],
            "COURIER_EVENT": [copy_event(event="sign_in_needed")],
            "COURIER_SINCE": [copy_event(since="2026-02-30")],
            "COURIER_PORTAL": [copy_event(portal="Courier <b>")],
            "COURIER_FAILURES": [copy_event(failures=f) for f in (
                [], "2026-10", None, [None], ["2026-10"], [{**one, "file": "x"}], [{**one, "reason": "disk full"}],
                [{**one, "month": "2026-13"}], [{**one, "month": 202610}], [one, one],
                months + [{**m, "month": m["month"].replace("2024", "2025")} for m in months])],
            "COURIER_MORE": [copy_event(more=m) for m in (-1, 1, 1.5, "0", None)],
        }
        cases = [case for group in bad.values() for case in group]
        expected = [reason for reason, group in bad.items() for _ in group]
        for case, reason, result in zip(cases, expected, self.run_cases(cases)):
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["out"], [{"json": {"valid": False, "reason": reason}}], case)

    def test_every_departure_from_the_contract_is_rejected(self):
        bad = {
            "COURIER_KEYS": [{k: v for k, v in event().items() if k != "portal"}, {**event(), "extra": "x"},
                             dict(reversed(list(event().items())))],
            "COURIER_SCHEMA": [event(schema="xb.courier.sign_in_alert.v2")],
            "COURIER_EVENT": [event(event="statement_failed")],
            "COURIER_CODE": [event(code="LL_GUARD_BLOCKED"), event(code=None)],
            "COURIER_REASON": [event(reason="captcha"), event(code="LL_WRONG_ACCOUNT", reason="login_page"),
                               event(reason="wrong_account")],
            "COURIER_SINCE": [event(since="2026-02-30"), event(since="06/12/2026"), event(since=20261206)],
            "COURIER_ACCOUNT": [event(account="Example Trading Pte Ltd"), event(account="***LTD"),
                                event(account="ltd")],
            "COURIER_PORTAL": [event(portal="courier"), event(portal="Courier <b>"), event(portal="")],
            "COURIER_BODY": [["not", "an", "object"], None],
        }
        cases = [case for group in bad.values() for case in group]
        results = self.run_cases(cases)
        expected = [reason for reason, group in bad.items() for _ in group]
        for case, reason, result in zip(cases, expected, results):
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["out"], [{"json": {"valid": False, "reason": reason}}], case)
            self.assertIsNone(result["sub"])


if __name__ == "__main__":
    unittest.main()
