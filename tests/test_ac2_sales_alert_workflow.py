"""Offline contract of the inactive AC2 sales extract error-alert n8n export (#246 slice S2).

No n8n instance, Gmail account or VM is contacted. The committed Code node is executed with the
local Node runtime against events built by the real extract (build_alert_payload), and its output
is checked against the committed Code node of the shared XB Ops Alert Email sub-workflow. The
workflow is a copy of the AR/AP alert's shape (ac2_arap_alert.workflow.json); the tests pin that
the graph, settings and responses stay the same. Every value here is synthetic.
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
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import autocount_sales_extract as ext  # noqa: E402

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tests import ops_alert_chain as chain  # noqa: E402
from tests.email_subjects import alert_subject  # noqa: E402
from tests.test_ac2_arap_alert_workflow import EXPECTED_EDGES as ARAP_EDGES, RESPONSE_CODES  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "ac2_sales_alert.workflow.json"
ARAP_WORKFLOW = ROOT / "n8n-workflows" / "ac2_arap_alert.workflow.json"
SUB_WORKFLOW = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
RUNBOOK = ROOT / "docs" / "autocount2-automation" / "sales_extract_runbook.md"
WEBHOOK_NODE = "AC2 Sales Alert Webhook"
CODE_NODE = "Validate Alert Event"
CALL_NODE = "Send Alert Email"
SGT = timezone(timedelta(hours=8))
STARTED = datetime(2026, 12, 2, 2, 40, 5, tzinfo=SGT)
RUN_ID = "0123456789abcdef0123456789abcdef"
CANARY = "IV-CANARY-0001"
LINE_RE = re.compile(r"^[ -~]{0,300}$")
OTHER_SYSTEMS = ("AC2-STOCK", "AC2-ARAP", "ENERGYGRID", "MEMBER-SYNC", "HEALTH", "KIT-RETAG", "MEMBER-POS", "XT-CODES", "XT-TILL")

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
      const call = { system: 'AC2-SALES', severity: j.severity, key: j.key, short: j.short, lines: j.lines,
        report: j.report };
      sub = new Function('$input', subCode)({ all: () => [{ json: call }] });
    }
    return { ok: true, out, sub };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  }
});
process.stdout.write(JSON.stringify(results));
"""


def status(**overrides):
    value = {
        "job": ext.JOB, "run_id": RUN_ID, "status": "success", "failure_class": None, "build_failure_class": None,
        "message": "free text " + CANARY, "delivery_status": ext.DELIVERY_HANDED,
    }
    value.update(overrides)
    return value


def event(kind="new", **overrides):
    st = status(**overrides)
    return ext.build_alert_payload(st, ext.alert_conditions(st), kind, STARTED)


def failed_event(failure_class="source_error", build_failure_class=None, kind="new"):
    return event(kind, status="failed", failure_class=failure_class, build_failure_class=build_failure_class,
                 delivery_status=ext.DELIVERY_SKIPPED)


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
        cls.arap = json.loads(ARAP_WORKFLOW.read_text(encoding="utf-8"))

    def test_inactive_mcp_hidden_unsaved_and_free_of_live_identity(self):
        self.assertIs(self.workflow["active"], False)
        self.assertEqual(self.workflow["name"], "AC2 Sales Extract - Error Alert")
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

    def test_same_shape_as_the_arap_alert_with_its_own_ids(self):
        rename = {"AC2 ARAP Alert Webhook": WEBHOOK_NODE}
        self.assertEqual(edges_of(self.workflow), {(rename.get(s, s), i, rename.get(t, t)) for s, i, t in edges_of(self.arap)})
        self.assertEqual(self.workflow["settings"], self.arap["settings"])
        arap_nodes = {rename.get(n, n): node for n, node in nodes_of(self.arap).items()}
        self.assertEqual(set(self.nodes), set(arap_nodes))
        for name, node in self.nodes.items():
            other = arap_nodes[name]
            self.assertEqual((node["type"], node["typeVersion"], node.get("onError")),
                             (other["type"], other["typeVersion"], other.get("onError")), name)
            if node["type"] in ("n8n-nodes-base.if", "n8n-nodes-base.respondToWebhook"):
                same = json.dumps(node["parameters"]).replace("-8246-", "-8321-")
                self.assertEqual(json.loads(same), other["parameters"], name)
        self.assertNotEqual(self.workflow["id"], self.arap["id"])
        self.assertNotEqual(self.workflow["versionId"], self.arap["versionId"])
        mine = {node["id"] for node in self.workflow["nodes"]}
        self.assertEqual(len(mine), len(self.workflow["nodes"]))
        self.assertFalse(mine & {node["id"] for node in self.arap["nodes"]})

    def test_webhook_and_call_node(self):
        params = self.nodes[WEBHOOK_NODE]["parameters"]
        self.assertEqual((params["httpMethod"], params["path"], params["authentication"], params["responseMode"]),
                         ("POST", "REPLACE_WITH_SALES_ALERT_WEBHOOK_PATH", "headerAuth", "responseNode"))
        call = self.nodes[CALL_NODE]["parameters"]
        self.assertEqual(call["workflowId"]["value"], "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID")
        self.assertEqual(call["workflowInputs"]["value"]["system"], "AC2-SALES")
        # The table-first report (#117 E3a) goes to the sender's optional `report` input, as an object.
        self.assertEqual(call["workflowInputs"]["value"]["report"], "={{ $json.report }}")
        self.assertEqual([(f["id"], f["type"]) for f in call["workflowInputs"]["schema"]],
                         [("system", "string"), ("severity", "string"), ("key", "string"), ("short", "string"),
                          ("lines", "array"), ("report", "object")])
        sub = json.loads(SUB_WORKFLOW.read_text(encoding="utf-8"))
        self.assertIn("'AC2-SALES'", next(n for n in sub["nodes"] if n["name"] == "Validate Alert Request")
                      ["parameters"]["jsCode"])

    def test_code_allowlist_mirrors_the_extract_contract(self):
        code = self.nodes[CODE_NODE]["parameters"]["jsCode"]
        self.assertIn("'%s'" % ext.ALERT_SCHEMA, code)
        self.assertIn("'%s'" % ext.ALERT_EVENT, code)
        groups = {
            "KEYS": ext.ALERT_PAYLOAD_KEYS,
            "CONDITIONS": ext.ALERT_CONDITIONS,
            "KINDS": ext.ALERT_KINDS,
            "FAILURE_CLASSES": ext.ALERT_FAILURE_CLASSES + ("unknown",),
            "BUILD_FAILURE_CLASSES": ext.BUILD_FAILURE_CLASSES,
            "DELIVERY_STATUSES": ext.DELIVERY_STATUSES,
            "DELIVERY_FAILURES": ext.DELIVERY_FAILURES,
        }
        for name, values in groups.items():
            line = next(line for line in code.splitlines() if line.startswith("const %s = [" % name))
            listed = json.loads(line.split("=", 1)[1].strip().rstrip(";").replace("'", '"'))
            self.assertEqual(listed, list(values), name)
        for reader in (".headers", "['headers']", '["headers"]'):
            self.assertNotIn(reader, code)

    def test_notes_readme_and_runbook(self):
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.stickyNote")
        for text in ("Required manual configuration", "REPLACE_WITH_SALES_ALERT_WEBHOOK_PATH",
                     "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "XB Ops Alert Email", "AC2-SALES"):
            self.assertIn(text, notes)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### ac2_sales_alert.workflow.json", readme)
        self.assertIn("AC2 Sales Extract - Error Alert", readme)
        runbook = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("## Error alerts", runbook)
        self.assertIn("ac2_sales_alert.workflow.json", runbook)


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

    def test_real_extract_events_render_a_closed_email_request(self):
        cases = [
            (failed_event(), "run_failed:source_error",
             ["- Nightly sales extract | FAIL | - | Nothing new published; the Drive folders keep the last good files",
              "Night 2026-12-02 | run 01234567 | failure source_error", "sales_extract_runbook.md"]),
            (failed_event("build_failed", "unknown_fee_item"), "run_failed:build_failed:unknown_fee_item",
             ["failure build_failed (builder unknown_fee_item)"]),
            (event(delivery_status=ext.DELIVERY_FOLDER_MISSING), "delivery_failed",
             ["- Drive copy | FAIL | - | Not updated; the next night retries", "delivery folder_missing"]),
            (failed_event(kind="repeat"), "run_failed:source_error", ["- Nightly sales extract | FAIL |"]),
        ]
        results = self.run_cases([body for body, *_ in cases])
        for (body, short, expected), result in zip(cases, results):
            with self.subTest(short=short):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertEqual(set(item["json"]), {"valid", "severity", "key", "short", "lines", "report"})
                self.assertEqual((item["json"]["severity"], item["json"]["short"], item["json"]["key"]), ("ERROR", short, short))
                text = "\n".join(item["json"]["lines"])
                for line in expected:
                    self.assertIn(line, text)
                for leak in ("FAKE-SECRET", CANARY, "free text") + OTHER_SYSTEMS:
                    self.assertNotIn(leak, json.dumps(item))
                (sub,) = result["sub"]
                self.assertIs(sub["json"]["valid"], True, sub)

    def test_every_closed_value_is_accepted_by_the_shared_email_sub_workflow(self):
        cases = [failed_event(c) for c in ext.ALERT_FAILURE_CLASSES + ("unknown", "not_a_class") if c != ext.FAILURE_BUILD]
        cases += [failed_event(ext.FAILURE_BUILD, b) for b in ext.BUILD_FAILURE_CLASSES + ("not_a_class",)]
        cases += [event(kind, delivery_status=d) for kind in ext.ALERT_KINDS for d in ext.DELIVERY_FAILURES]
        for body, result in zip(cases, self.run_cases(cases)):
            with self.subTest(body=str(body)[:120]):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertIs(item["json"]["valid"], True, item)
                for line in item["json"]["lines"]:
                    self.assertRegex(line, LINE_RE)
                self.assertRegex(item["json"]["short"], r"^[A-Za-z0-9_:+.-]{1,120}$")
                (sub,) = result["sub"]
                self.assertIs(sub["json"]["valid"], True, sub)

    def test_every_departure_from_the_contract_is_rejected(self):
        base = event(delivery_status=ext.DELIVERY_COPY_FAILED)
        bad = failed_event()
        build = failed_event(ext.FAILURE_BUILD, "line_value")
        cases = [
            {**base, "doc_no": CANARY}, {**base, "message": "free text"}, {**base, "amount": 1},
            {k: v for k, v in base.items() if k != "build_failure_class"},
            {**base, "schema": "xb.ac2.arap_alert.v1"}, {**base, "event": "ac2_arap_alert"},
            {**base, "run_id": "nope"}, {**base, "run_day_local": "2026-12-02T02:40:05+08:00"},
            {**base, "alert_kind": "cleared"}, {**base, "status": "ok"},
            {**base, "failure_class": "source_error"}, {**bad, "failure_class": None}, {**bad, "failure_class": "<b>"},
            {**bad, "build_failure_class": "line_value"}, {**build, "build_failure_class": None},
            {**build, "build_failure_class": "made_up"}, {**base, "build_failure_class": "line_value"},
            {**base, "conditions": []}, {**base, "conditions": ["run_failed"]}, {**bad, "conditions": ["delivery_failed"]},
            {**base, "conditions": ["delivery_failed", "delivery_failed"]}, {**base, "conditions": "delivery_failed"},
            {**base, "delivery_status": "uploaded"}, {**base, "delivery_status": ext.DELIVERY_HANDED},
            {**base, "delivery_status": None},
            [], None, "text",
        ]
        for case, result in zip(cases, self.run_cases(cases)):
            with self.subTest(case=str(case)[:100]):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertEqual(item["json"]["valid"], False)
                self.assertRegex(item["json"]["reason"], r"^SALES_ALERT_[A-Z_]+$")
                self.assertIsNone(result["sub"])


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class TableFirstEmailTests(unittest.TestCase):
    """#117 email tables E3a: the email the sender really builds from this caller's request (decisions 1A, 3A)."""

    def test_subject_is_the_outcome_and_stable_per_problem(self):
        # No date, run id or reminder word in the subject, so repeats of one problem share a Gmail thread.
        cases = [
            ("Sales extract failed", [failed_event(), failed_event(kind="repeat"),
                                      failed_event(ext.FAILURE_BUILD, "line_value")]),
            ("Sales extract: Drive copy not updated",
             [event(delivery_status=ext.DELIVERY_COPY_FAILED), event("repeat", delivery_status=ext.DELIVERY_FOLDER_MISSING,
                                                                     run_id="f" * 32)]),
        ]
        bodies = [body for _, group in cases for body in group]
        results = iter(chain.send(WORKFLOW, "AC2-SALES", bodies))
        for title, group in cases:
            for body in group:
                with self.subTest(title=title, kind=body["alert_kind"]):
                    result = next(results)
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(result["mail"]["subject"], alert_subject("AC2-SALES", title))
                    self.assertEqual(result["out"][0]["json"]["report"]["title"], title)

    def test_email_is_one_table_row_with_next_and_one_note(self):
        (result,) = chain.send(WORKFLOW, "AC2-SALES", [failed_event(ext.FAILURE_BUILD, "line_value", kind="repeat")])
        report = result["out"][0]["json"]["report"]
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["headline"], "Daily reminder, still not fixed. The sales extract for the night of"
                                             " 2 Dec 2026 failed. Nothing new was published.")
        (section,) = report["sections"]
        self.assertEqual([c["label"] for c in section["columns"]], ["What", "Status", "Count", "Action"])
        self.assertEqual([row["cells"] for row in section["rows"]], [
            ["Nightly sales extract", "FAIL", "-", "Nothing new published; the Drive folders keep the last good files"]])
        self.assertEqual(report["next"], "Forward this email to Claude.")
        self.assertEqual(report["notes"], ["Night 2026-12-02 | run 01234567 | failure build_failed (builder line_value)"
                                           " | runbook sales_extract_runbook.md, Failure classes"])
        mail = result["mail"]
        self.assertEqual(result["render_code"], "")
        self.assertIn("What | Status | Count | Action\n- Nightly sales extract | FAIL | - |", mail["text"])
        self.assertEqual(mail["text"].split("\n--\n")[1].strip().split("\n"), [
            report["notes"][0],
            "AC2-SALES | ERROR | run_failed:build_failed:line_value | XB automation: repeats within 60 minutes are folded"])
        for other in OTHER_SYSTEMS:
            self.assertNotIn(other, mail["text"] + mail["html"])

    def test_text_only_fallback_keeps_the_row(self):
        # G2 L3: if the HTML cannot be built, the sender mails Decide's text alone; it must still carry the row.
        (result,) = chain.send(WORKFLOW, "AC2-SALES", [event(delivery_status=ext.DELIVERY_VERIFY_FAILED)])
        (row,) = result["out"][0]["json"]["report"]["sections"][0]["rows"]
        line = "- " + " | ".join(row["cells"])
        self.assertEqual(result["out"][0]["json"]["lines"][0], line)
        fallback = result["decide"]["mail"]["text"]
        self.assertTrue(fallback.startswith("Sales extract: Drive copy not updated\nThe sales extract for the night of"
                                            " 2 Dec 2026 finished, but the Drive copy was not updated.\n" + line + "\n"))
        self.assertIn("delivery verify_failed", fallback)

    def test_every_closed_value_sends_a_table_email(self):
        cases = [failed_event(c) for c in ext.ALERT_FAILURE_CLASSES + ("unknown",) if c != ext.FAILURE_BUILD]
        cases += [failed_event(ext.FAILURE_BUILD, b, kind="repeat") for b in ext.BUILD_FAILURE_CLASSES]
        cases += [event(kind, delivery_status=d) for kind in ext.ALERT_KINDS for d in ext.DELIVERY_FAILURES]
        for body, result in zip(cases, chain.send(WORKFLOW, "AC2-SALES", cases)):
            with self.subTest(body=str(body)[:120]):
                self.assertTrue(result["ok"], result)
                self.assertIsNotNone(result.get("mail"), result.get("sub"))
                self.assertEqual(result["render_code"], "")
                self.assertIn("\nWhat | Status | Count | Action\n- ", result["mail"]["text"])

    def test_a_refused_report_or_failed_send_never_answers_200(self):
        (refused,) = chain.run_chain(WORKFLOW, "AC2-SALES", [{"body": failed_event(), "report_patch": {"status": "WARN"}}])
        self.assertEqual(refused["sub"][0]["json"], {"valid": False, "reason": "OPS_ALERT_REPORT_STATUS"})
        self.assertIsNone(refused.get("mail"))
        rename = {"AC2 ARAP Alert Webhook": WEBHOOK_NODE}
        self.assertEqual(edges_of(json.loads(WORKFLOW.read_text(encoding="utf-8"))),
                         {(rename.get(s, s), i, rename.get(t, t)) for s, i, t in ARAP_EDGES})
        expected = {"sent": 200, "folded": 200, "folded_flood": 200, "send_failed": 502, "rejected": 500, "error": 500}
        edges = {(source, index): target for source, index, target in ARAP_EDGES}
        for outcome, (handled, failed) in chain.routes(WORKFLOW, "AC2-SALES", list(expected)).items():
            with self.subTest(outcome=outcome):
                node = edges[("Email Was Handled", 0 if handled else 1)]
                if node == "Email Send Failed":
                    node = edges[(node, 0 if failed else 1)]
                self.assertEqual(RESPONSE_CODES[node], expected[outcome])


if __name__ == "__main__":
    unittest.main()
