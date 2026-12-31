"""Offline contract of the inactive shared "XB Ops Alert Email" n8n sub-workflow (#288, slice 1).

No n8n instance, Gmail account or Data Table is contacted. The committed Code nodes are executed
with the local Node runtime against synthetic requests and synthetic log rows. Every value here is
fake.
"""

import base64
import email
import email.policy
import importlib.util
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
sys.path.insert(0, str(ROOT / "tests"))

from email_alert_samples import joined  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
CALLER = ROOT / "n8n-workflows" / "ac2_stock_alert.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
TABLE_DOC = ROOT / "docs" / "ops_alert_email_log.md"
VALIDATE = "Validate Alert Request"
DECIDE = "Decide Fold Or Send"
GMAIL = "Send Alert Email"
RENDER = "Render Email"
CHOOSE = "Choose Message"
MESSAGE = "$('Choose Message').first().json.message."
GENERATOR = ROOT / "n8n-workflows" / "scripts" / "generate_email_render.py"
NEXT_BOX = "<strong>Next:</strong> Forward this email to Claude.</div>"
RECIPIENT_PLACEHOLDER = "REPLACE_WITH_OPERATIONS_INBOX"
TABLE_PLACEHOLDER = "REPLACE_WITH_ALERT_LOG_TABLE_ID"
INPUT_FIELDS = [("system", "string"), ("severity", "string"), ("key", "string"), ("short", "string"),
                ("lines", "array"), ("report", "object")]
# The one small-print line of an ordinary alert (#117 email tables E1): system, severity, key, the fold rule.
FOLD_RULE = "XB automation: repeats within 60 minutes are folded"
LOG_COLUMNS = ["system", "key", "severity", "outcome", "code", "folded_count", "sent_at"]
LOG_NODES = ("Log Held Back Alert", "Log Email Sent", "Log Send Failed")
RETURN_NODES = ("Return Sent", "Return Send Failed", "Return Held Back", "Return Rejected")
ALLOWED_TYPES = {
    "n8n-nodes-base.executeWorkflowTrigger",
    "n8n-nodes-base.code",
    "n8n-nodes-base.if",
    "n8n-nodes-base.dataTable",
    "n8n-nodes-base.httpRequest",
    "n8n-nodes-base.set",
    "n8n-nodes-base.wait",
    "n8n-nodes-base.stickyNote",
}
EXPECTED_EDGES = {
    ("When Called By Another Workflow", 0, VALIDATE),
    (VALIDATE, 0, "Request Is Valid"),
    (VALIDATE, 1, CHOOSE),
    ("Request Is Valid", 0, "Read Recent Log"),
    ("Request Is Valid", 1, "Request Was Refused"),
    ("Request Was Refused", 0, "Return Rejected"),
    ("Request Was Refused", 1, CHOOSE),
    ("Read Recent Log", 0, DECIDE),
    (DECIDE, 0, "Hold Back Alert"),
    (DECIDE, 1, CHOOSE),
    ("Hold Back Alert", 0, "Log Held Back Alert"),
    ("Hold Back Alert", 1, RENDER),
    ("Log Held Back Alert", 0, "Flood Notice Due"),
    ("Flood Notice Due", 0, RENDER),
    (RENDER, 0, CHOOSE),
    (RENDER, 1, CHOOSE),
    (CHOOSE, 0, GMAIL),
    ("Flood Notice Due", 1, "Return Held Back"),
    (GMAIL, 0, "Log Email Sent"),
    (GMAIL, 1, "Classify Send Error"),
    ("Log Email Sent", 0, "Return Sent"),
    ("Classify Send Error", 0, "Try Sending Again"),
    ("Try Sending Again", 0, "Wait Before Next Try"),
    ("Try Sending Again", 1, "Log Send Failed"),
    ("Wait Before Next Try", 0, GMAIL),
    ("Log Send Failed", 0, "Return Send Failed"),
}
HEALTH_WORKFLOW = Path(__file__).resolve().parents[1] / "n8n-workflows" / "xb_daily_health.workflow.json"
SYSTEMS = ("AC2-STOCK", "AC2-ARAP", "ENERGYGRID", "MEMBER-SYNC", "KIT-RETAG", "MEMBER-POS", "XT-CODES", "AC2-SALES", "XT-TILL",
           "TC-NOTICE", "CONSIGN-INV", "SIMBA-INV", "COURIER", "NET-SALES", "WEBSITE", "ITEM-IMPORT", "AUTO-SYNC")
# The house style (docs/email_subjects.md): the system's plain name, then words; never a code, an underscore or a raw date.
SUBJECT_RE = re.compile(r"^\[ (Stock Export|AR/AP Export|EnergyGrid|Member Sync|Kit Tags|Member Discounts|XT Trip Codes|"
                        r"Sales Extract|XT Till Status|Town Council Notices|Consignment Check|SIMBA Bills|Courier Statements|Marketplace Net Sales|Website Checks|Item Import|Auto Sync List) \] "
                        r"[A-Z][A-Za-z0-9 ,-]{1,118}$")
FLOOD_WORDS = "Too Many Alerts, the Rest Are Held Back"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CANARY = "CANARY-NOTE-0001-XYZ"
# Markup, template and quote strings a caller's report could carry; each must reach the email as plain text.
HOSTILE = ["Export <script>alert(1)</script>", '"><img src=x onerror=alert(1)>', "Hour: <b>14</b> & 'more'",
           "<!-- x --><style>*{display:none}</style>", '<a href="https://example.com/x">click</a>',
           "{{ $json.secret }} ${x} </td></tr></table>", "=cmd|calc & <iframe>", "&amp; &lt; literal"]
# 6 Nov 2026 14:30:00 SGT, a fixed clock for every Decide run.
NOW = datetime(2026, 11, 6, 6, 30, 0, tzinfo=timezone.utc)

HARNESS = r"""
const fs = require('fs');
const [workflowPath, casesPath] = process.argv.slice(2);
const wf = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const codeOf = (name) => wf.nodes.find((n) => n.name === name).parameters.jsCode;
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const realNow = Date.now;
const results = cases.map((c) => {
  const $input = { all: () => c.raw || c.items.map((json) => ({ json })) };
  const $ = (name) => {
    if (!(name in (c.nodes || {}))) throw new Error('unexpected node reference: ' + name);
    return { first: () => ({ json: c.nodes[name] }) };
  };
  Date.now = () => (c.now_ms === undefined ? realNow() : c.now_ms);
  try {
    return { ok: true, out: new Function('$input', '$', codeOf(c.node))($input, $) };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  } finally {
    Date.now = realNow;
  }
});
process.stdout.write(JSON.stringify(results));
"""


def request(**overrides):
    value = {
        "system": "AC2-STOCK",
        "severity": "ERROR",
        "key": "run_failed:ledger_mismatch",
        "short": "run_failed:ledger_mismatch",
        "lines": ["AC2 stock export: ERROR", "", "- Hourly export FAILED: ledger_mismatch", "Run: 01234567"],
    }
    value.update(overrides)
    return value


def validated(**overrides):
    return {"valid": True, **request(**overrides)}


def brief(**overrides):
    """A table-first report an alert caller sends (email tables E1), fake values only."""
    value = {
        "title": "Stock export: ledger check failed",
        "status": "FAIL",
        "period": "",
        "headline": "The 14:00 stock run stopped. Drive still shows the 13:00 stock.",
        "kpis": [],
        "sections": [{"heading": "", "kind": "table",
                      "columns": [{"label": "What", "align": "left"}, {"label": "Status", "align": "left", "badge": True},
                                  {"label": "Count", "align": "right"}, {"label": "Action", "align": "left"}],
                      "rows": [{"cells": ["Ledger check", "FAIL", "-", "Forward to Claude"]},
                               {"cells": ["Large balances", "WARN", "3 rows", "Check the items"]}]}],
        "notes": ["run 01234567 | runbook: stock_balance_hourly_runbook.md"],
    }
    value.update(overrides)
    return value


def row(minutes_ago, outcome="sent", system="AC2-STOCK", key="run_failed:ledger_mismatch", row_id=None, **extra):
    at = NOW - timedelta(minutes=minutes_ago)
    value = {"id": row_id if row_id is not None else int(10000 - minutes_ago * 10), "system": system, "key": key,
             "severity": "ERROR", "outcome": outcome, "code": "", "folded_count": 0,
             "sent_at": at.isoformat().replace("+00:00", "Z"),
             "createdAt": at.isoformat(), "updatedAt": at.isoformat()}
    value.update(extra)
    return value


def load_workflow():
    return json.loads(WORKFLOW.read_text(encoding="utf-8"))


def walk_keys(value, trail=()):
    if isinstance(value, dict):
        for key, child in value.items():
            yield trail + (key,), key, child
            yield from walk_keys(child, trail + (key,))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk_keys(child, trail + (index,))


def decode_raw(raw):
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)


def edges_of(workflow):
    return {
        (source, index, link["node"])
        for source, outputs in workflow["connections"].items()
        for index, branch in enumerate(outputs["main"])
        for link in branch
    }


class OpsAlertEmailShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load_workflow()
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}

    def test_inactive_mcp_hidden_and_free_of_live_identity(self):
        self.assertEqual(self.workflow["name"], "XB Ops Alert Email")
        self.assertIs(self.workflow["active"], False)
        settings = self.workflow["settings"]
        self.assertIs(settings["availableInMCP"], False)
        self.assertEqual(settings["callerPolicy"], "workflowsFromSameOwner")
        self.assertEqual(settings["saveDataSuccessExecution"], "none")
        self.assertIs(settings["saveManualExecutions"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for node in self.workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
            self.assertIn(node["type"], ALLOWED_TYPES, node["name"])

    def test_no_credential_id_or_address_anywhere(self):
        for path in (WORKFLOW, CALLER):
            text = path.read_text(encoding="utf-8")
            data = json.loads(text)
            for trail, key, _ in walk_keys(data):
                self.assertNotIn(key.lower(), ("credentials", "credentialid", "credential_id"), (path.name, trail))
            self.assertEqual(EMAIL_RE.findall(text), [], path.name)
            self.assertNotRegex(text.lower(), r"telegram|chat_?id|bot[0-9]{6,}:", path.name)
        for path in (README, TABLE_DOC):
            emails = [e for e in EMAIL_RE.findall(path.read_text(encoding="utf-8")) if not e.endswith("example.com")]
            self.assertEqual(emails, [], path.name)

    def test_trigger_declares_exactly_the_closed_input(self):
        trigger = self.nodes["When Called By Another Workflow"]
        self.assertEqual(trigger["type"], "n8n-nodes-base.executeWorkflowTrigger")
        params = trigger["parameters"]
        self.assertEqual(params["inputSource"], "workflowInputs")
        declared = [(v["name"], v["type"]) for v in params["workflowInputs"]["values"]]
        self.assertEqual(declared, INPUT_FIELDS)
        triggers = [n for n in self.workflow["nodes"] if "trigger" in n["type"].lower() or n["type"].endswith("webhook")]
        self.assertEqual([n["name"] for n in triggers], ["When Called By Another Workflow"])

    def test_edges_are_exactly_the_reviewed_graph(self):
        self.assertEqual(edges_of(self.workflow), EXPECTED_EDGES)
        working = {name for name, node in self.nodes.items() if node["type"] != "n8n-nodes-base.stickyNote"}
        self.assertEqual(working, {e[0] for e in EXPECTED_EDGES} | {e[2] for e in EXPECTED_EDGES})
        # Every path ends in a Return node; nothing stops the caller with an error.
        sinks = working - {e[0] for e in EXPECTED_EDGES}
        self.assertEqual(sinks, set(RETURN_NODES))
        for name in (VALIDATE, DECIDE, RENDER, GMAIL):
            self.assertEqual(self.nodes[name].get("onError"), "continueErrorOutput", name)
        # The step that settles the message needs no task runner. If it fails itself, the run fails: the caller sees it.
        self.assertEqual((self.nodes[CHOOSE]["type"], self.nodes[CHOOSE].get("onError"), self.nodes[CHOOSE]["executeOnce"]),
                         ("n8n-nodes-base.set", None, True))

    def test_a_failed_log_read_reaches_decide_once(self):
        # G2 H1: with an error output wired too, a failed read ran Decide twice (once on the empty
        # always-output item, once on the error item) and sent two emails. One regular output only.
        read = self.nodes["Read Recent Log"]
        self.assertEqual(read.get("onError"), "continueRegularOutput")
        self.assertIs(read.get("alwaysOutputData"), True)
        self.assertEqual(self.workflow["connections"]["Read Recent Log"],
                         {"main": [[{"node": DECIDE, "type": "main", "index": 0}]]})
        feeding_decide = [(source, index) for source, index, target in edges_of(self.workflow) if target == DECIDE]
        self.assertEqual(feeding_decide, [("Read Recent Log", 0)])

    def test_send_is_one_gmail_api_post_of_the_rendered_message(self):
        # Email format S1: the Gmail node cannot send a text part with an HTML part, so Render Email builds
        # one multipart/alternative message and Send Alert Email posts it to the Gmail API.
        node = self.nodes[GMAIL]
        self.assertEqual((node["type"], node["typeVersion"]), ("n8n-nodes-base.httpRequest", 4.2))
        self.assertEqual(node["parameters"], {
            "method": "POST",
            "url": "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            "authentication": "predefinedCredentialType",
            "nodeCredentialType": "gmailOAuth2",
            "sendBody": True,
            "contentType": "json",
            "specifyBody": "json",
            "jsonBody": "={{ JSON.stringify({ raw: " + MESSAGE + "raw }) }}",
            "options": {"redirect": {"redirect": {"followRedirects": False}}, "timeout": 60000},
        })
        # No automatic retry: a retry after a timeout can double-send (same rule as Owner Email).
        self.assertIs(node.get("retryOnFail"), False)
        for key in ("maxTries", "waitBetweenTries", "continueOnFail", "alwaysOutputData"):
            self.assertNotIn(key, node)
        types = [n["type"] for n in self.workflow["nodes"]]
        self.assertEqual([n["name"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"], [GMAIL])
        self.assertNotIn("n8n-nodes-base.gmail", types)
        render = self.nodes[RENDER]
        self.assertEqual((render["type"], render.get("onError")), ("n8n-nodes-base.code", "continueErrorOutput"))
        # The placeholder is the only recipient value in the export (outside the notes), in the two steps that write a message.
        working = json.dumps([n for n in self.workflow["nodes"] if n["type"] != "n8n-nodes-base.stickyNote"])
        self.assertEqual(working.count(RECIPIENT_PLACEHOLDER), 2)
        self.assertIn("const RECIPIENT = '" + RECIPIENT_PLACEHOLDER + "';", render["parameters"]["jsCode"])
        self.assertIn("'To: " + RECIPIENT_PLACEHOLDER + "'", self.message_expression())
        self.assertNotIn('"sendTo"', WORKFLOW.read_text(encoding="utf-8"))
        # Its renderer is the generated copy of the shared source (the drift check covers this target).
        spec = importlib.util.spec_from_file_location("generate_email_render", GENERATOR)
        generator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(generator)
        self.assertEqual(generator.TARGETS["ops_alert_email.workflow.json"], {VALIDATE: ["report-check"], "Decide Fold Or Send": ["subject"], RENDER: ["design", "render"]})

    def message_expression(self):
        (one,) = self.nodes[CHOOSE]["parameters"]["assignments"]["assignments"]
        self.assertEqual((one["name"], one["type"]), ("message", "object"))
        return one["value"]

    def test_the_expression_is_one_n8n_can_read(self):
        # n8n ends an expression at the first "}}".
        value = self.message_expression()
        self.assertTrue(value.startswith("={{ ") and value.endswith(" }}"))
        self.assertNotIn("}}", value[:-2])

    def test_every_outcome_is_logged_and_a_log_failure_never_blocks(self):
        outcomes = {}
        for name in LOG_NODES:
            node = self.nodes[name]
            params = node["parameters"]
            self.assertEqual((params["resource"], params["operation"]), ("row", "insert"), name)
            self.assertEqual(params["dataTableId"], {"__rl": True, "value": TABLE_PLACEHOLDER, "mode": "id"}, name)
            columns = params["columns"]
            self.assertEqual(columns["mappingMode"], "defineBelow", name)
            self.assertEqual(set(columns["value"]), set(LOG_COLUMNS), name)
            self.assertEqual([c["id"] for c in columns["schema"]], LOG_COLUMNS, name)
            self.assertEqual(node.get("onError"), "continueRegularOutput", name)
            self.assertIs(node.get("alwaysOutputData"), True, name)
            outcomes[name] = columns["value"]["outcome"]
        self.assertEqual(outcomes["Log Email Sent"], "sent")
        self.assertEqual(outcomes["Log Send Failed"], "send_failed")
        self.assertEqual(outcomes["Log Held Back Alert"], "={{ $('Decide Fold Or Send').first().json.held_row.outcome }}")
        self.assertEqual(self.nodes["Log Send Failed"]["parameters"]["columns"]["value"]["code"],
                         "={{ $('Classify Send Error').first().json.send_code }}")
        read = self.nodes["Read Recent Log"]["parameters"]
        self.assertEqual((read["operation"], read["orderBy"], read["orderByColumn"], read["orderByDirection"]),
                         ("get", True, "id", "DESC"))
        self.assertEqual(read["dataTableId"]["value"], TABLE_PLACEHOLDER)
        self.assertIs(self.nodes["Read Recent Log"].get("alwaysOutputData"), True)
        # G2 L1: the 500-row bound is per system; Decide filters again as a second guard.
        self.assertEqual(read["matchType"], "allConditions")
        self.assertEqual(read["filters"], {"conditions": [
            {"keyName": "system", "condition": "eq", "keyValue": "={{ $json.system }}"}]})
        self.assertFalse(read["returnAll"])
        self.assertEqual(read["limit"], 500)
        # G2 L3: a send_failed row carries the same k as the send it stands for; the doc says so.
        self.assertEqual(self.nodes["Log Send Failed"]["parameters"]["columns"]["value"]["folded_count"],
                         "={{ " + MESSAGE + "folded_count }}")
        self.assertIn("On a `sent` or `send_failed` row of an alert", TABLE_DOC.read_text(encoding="utf-8"))

    def test_send_failed_is_returned_never_thrown(self):
        failed = {a["name"]: a["value"] for a in
                  self.nodes["Return Send Failed"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual(failed["outcome"], "={{ " + MESSAGE + "held_outcome || 'send_failed' }}")
        self.assertEqual(failed["code"], "={{ $('Classify Send Error').first().json.send_code }}")
        for name in RETURN_NODES:
            fields = [a["name"] for a in self.nodes[name]["parameters"]["assignments"]["assignments"]]
            self.assertEqual(fields, ["ok", "outcome", "code"], name)
            self.assertFalse(self.nodes[name]["parameters"].get("includeOtherFields", False), name)
        types = {n["type"] for n in self.workflow["nodes"]}
        self.assertNotIn("n8n-nodes-base.stopAndError", types)

    def test_no_global_all_system_remains(self):
        # Owner, 6 Nov 2026: each app's alerts stay separate; there is no cross-app flood mail.
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("'ALL'", text)
        self.assertNotIn("ALL WARN", text)
        for path in (README, TABLE_DOC):
            self.assertNotIn("ALL WARN", path.read_text(encoding="utf-8"), path.name)

    def test_fold_window_and_flood_cap_are_settings(self):
        code = self.nodes[DECIDE]["parameters"]["jsCode"]
        self.assertIn("const FOLD_MINUTES = 60;", code)
        self.assertIn("const FLOOD_CAP = 10;", code)
        self.assertIn("FOLD_MINUTES", self.nodes["Setup"]["parameters"]["content"])

    def test_notes_and_readme(self):
        notes = "\n".join(
            n["parameters"]["content"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.stickyNote")
        self.assertIn("Required manual configuration", notes)
        self.assertIn(RECIPIENT_PLACEHOLDER, notes)
        self.assertIn(TABLE_PLACEHOLDER, notes)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("ops_alert_email.workflow.json", readme)
        self.assertIn(RECIPIENT_PLACEHOLDER, readme)
        self.assertIn("[ Member Sync ]", readme)
        self.assertIn("[ Daily Health ]", readme)
        self.assertIn("HEALTH", notes)
        self.assertIn("AC2-ARAP", notes)
        self.assertIn("`AC2-ARAP`", readme)
        self.assertIn("KIT-RETAG", notes)
        self.assertIn("`KIT-RETAG`", readme)
        self.assertIn("MEMBER-POS", notes)
        self.assertIn("`MEMBER-POS`", readme)
        self.assertIn("XT-CODES", notes)
        self.assertIn("`XT-CODES`", readme)
        self.assertIn("AC2-SALES", notes)
        self.assertIn("`AC2-SALES`", readme)
        self.assertIn("XT-TILL", notes)
        self.assertIn("`XT-TILL`", readme)
        self.assertIn("TC-NOTICE", notes)
        self.assertIn("`TC-NOTICE`", readme)
        self.assertIn("SIMBA-INV", notes)
        self.assertIn("`SIMBA-INV`", readme)
        self.assertIn("COURIER", notes)
        self.assertIn("`COURIER`", readme)
        self.assertIn("WEBSITE", notes)
        self.assertIn("`WEBSITE`", readme)
        self.assertIn("ITEM-IMPORT", notes)
        self.assertIn("`ITEM-IMPORT`", readme)
        self.assertIn("AUTO-SYNC", notes)
        self.assertIn("`AUTO-SYNC`", readme)
        doc = TABLE_DOC.read_text(encoding="utf-8")
        for column in LOG_COLUMNS + ["xb_alert_email_log", "folded_flood", "send_failed", "daily_health", "HEALTH",
                                     "AC2-ARAP", "KIT-RETAG", "MEMBER-POS", "XT-CODES", "AC2-SALES", "XT-TILL", "TC-NOTICE",
                                     "CONSIGN-INV", "SIMBA-INV", "COURIER", "WEBSITE", "ITEM-IMPORT", "AUTO-SYNC"]:
            self.assertIn(column, doc)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class OpsAlertEmailCodeTests(unittest.TestCase):
    def run_cases(self, cases, expect_ok=True):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            cases_path = Path(tmp) / "cases.json"
            cases_path.write_text(json.dumps(cases), encoding="utf-8")
            # UTF-8 explicitly: a plan carries the brand's middle dot, and Windows would read it as cp1252.
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(cases_path)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        results = json.loads(done.stdout)
        if not expect_ok:
            return results
        for result in results:
            self.assertTrue(result["ok"], result)
        return [result["out"] for result in results]

    def validate(self, *bodies):
        return [out[0]["json"] for out in self.run_cases([{"node": VALIDATE, "items": [b]} for b in bodies])]

    def decide(self, rows, req=None, read_error=False, raw=None):
        items = [{"error": "Data table not found"}] if read_error else (rows or [{}])
        case = {"node": DECIDE, "items": items, "now_ms": int(NOW.timestamp() * 1000),
                "nodes": {VALIDATE: req or validated()}}
        if raw is not None:
            case["raw"] = raw
        (out,) = self.run_cases([case])
        (item,) = out
        return item["json"]

    # ---- closed input ---- #
    def test_valid_request_passes_only_the_allowlisted_fields(self):
        (out,) = self.validate(request())
        self.assertEqual(out, validated())
        for system in SYSTEMS:
            for severity in ("ERROR", "WARN", "INFO"):
                (out,) = self.validate(request(system=system, severity=severity))
                self.assertIs(out["valid"], True, (system, severity))

    def test_unknown_system_severity_or_extra_field_is_rejected(self):
        cases = {
            "OPS_ALERT_SYSTEM": [request(system="ALL"), request(system="ac2-stock"), request(system="SHOPIFY"),
                                 request(system=None)],
            "OPS_ALERT_SEVERITY": [request(severity="CRITICAL"), request(severity="error"), request(severity=None)],
            "OPS_ALERT_KEYS": [{**request(), "recipient": "someone@example.com"}, {**request(), "note": CANARY},
                               {k: v for k, v in request().items() if k != "short"}],
            "OPS_ALERT_KEY": [request(key=""), request(key="a b"), request(key="x" * 121), request(key=7)],
            "OPS_ALERT_SHORT": [request(short="<b>x</b>"), request(short="line\nbreak")],
            "OPS_ALERT_LINES": [request(lines=[]), request(lines="one line"), request(lines=[1]),
                                request(lines=["tab\there"]), request(lines=["new\nline"]),
                                request(lines=["x" * 301]), request(lines=["ok"] * 31), request(lines=["caf\u00e9"]),
                                request(lines=["x" * 300] * 14)],
            "OPS_ALERT_INPUT": [None, [], "text"],
            # The flood notice key is reserved, so a caller's alert can never match a flood row.
            "OPS_ALERT_KEY_RESERVED": [request(key="alert_flood")],
            # A request belongs to one system: no field may name another one.
            "OPS_ALERT_OTHER_SYSTEM": [request(lines=["see ENERGYGRID"]), request(key="MEMBER-SYNC:x"),
                                       request(short="ENERGYGRID"),
                                       request(system="ENERGYGRID", key="k", short="k", lines=["AC2-STOCK too"])],
        }
        for reason, bodies in cases.items():
            for body, out in zip(bodies, self.validate(*bodies)):
                with self.subTest(reason=reason, body=str(body)[:60]):
                    expected = "OPS_ALERT_KEY" if reason == "OPS_ALERT_KEY_RESERVED" else reason
                    self.assertEqual(out, {"valid": False, "reason": expected})
        (two,) = self.run_cases([{"node": VALIDATE, "items": [request(), request()]}])
        self.assertEqual(two[0]["json"], {"valid": False, "reason": "OPS_ALERT_ITEM_COUNT"})

    # ---- subject and body ---- #
    def test_subject_format(self):
        plan = self.decide([])
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")
        # A code without words of its own gets the words of its severity: the code stays in the small print.
        for system, severity, short, subject in (
                ("ENERGYGRID", "WARN", "bill_pending", "[ EnergyGrid ] Needs a Look"),
                ("MEMBER-SYNC", "INFO", "possible_duplicate_member", "[ Member Sync ] Update"),
                ("AC2-STOCK", "WARN", "large_balance+late_change", "[ Stock Export ] Needs a Look")):
            plan = self.decide([], validated(system=system, severity=severity, key=short, short=short))
            self.assertEqual(plan["mail"]["subject"], subject)
            self.assertIn(short, plan["mail"]["text"])
            self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
            self.assertNotRegex(plan["mail"]["subject"], r"\d\d:\d\d|2026", "no time in the subject")

    def test_no_field_outside_the_allowlist_reaches_the_body_or_the_log(self):
        req = {**validated(), "recipient": "someone@example.com", "note": CANARY, "token": "FAKE-TOKEN-0001"}
        plan = self.decide([row(30, key="other_key", note=CANARY, extra_secret="FAKE-TOKEN-0001")], req)
        rendered = json.dumps(plan)
        for leak in ("someone@example.com", CANARY, "FAKE-TOKEN"):
            self.assertNotIn(leak, rendered)
        text = plan["mail"]["text"]
        self.assertTrue(text.startswith("\n".join(request()["lines"]) + "\n\n--\n"), text)
        self.assertEqual(set(plan["mail_row"]), {"system", "key", "severity", "folded_count", "code", "sent_at"})
        self.assertNotRegex(text, EMAIL_RE)
        self.assertRegex(text, r"^[\x20-\x7E\n]+$")

    # ---- fold ---- #
    def test_same_key_within_60_minutes_is_folded(self):
        for minutes in (1, 30, 59.9):
            plan = self.decide([row(minutes)])
            self.assertEqual(plan["held_outcome"], "folded", minutes)
            self.assertIsNone(plan["mail"])
            self.assertEqual(plan["held_row"]["outcome"], "folded")
            self.assertEqual(plan["held_row"]["system"], "AC2-STOCK")
            self.assertEqual(plan["held_row"]["sent_at"], "2026-11-06T06:30:00.000Z")

    def test_other_keys_old_sends_and_failed_sends_do_not_fold(self):
        for rows in ([row(10, key="large_balance")], [row(10, system="ENERGYGRID")], [row(60)], [row(61)],
                     [row(5, outcome="send_failed")], [row(5, outcome="folded")]):
            plan = self.decide(rows)
            self.assertIsNone(plan["held_outcome"], rows)
            self.assertIsNotNone(plan["mail"], rows)

    def test_next_real_send_says_how_many_were_folded_since_when(self):
        # Sent 13:00 SGT, folded at 13:20 and 13:50 (both inside the window), real send at 14:30 SGT.
        rows = [row(90, row_id=1), row(70, outcome="folded", row_id=2), row(40, outcome="folded", row_id=3),
                row(35, outcome="folded", key="large_balance", row_id=4)]
        plan = self.decide(rows)
        self.assertIsNone(plan["held_outcome"])
        self.assertIn("\n\n(+2 folded since 13:00)\n", plan["mail"]["text"])
        self.assertEqual(plan["mail_row"]["folded_count"], 2)
        # Nothing folded since the last send: no note at all.
        plan = self.decide([row(70, outcome="folded", row_id=1), row(65, row_id=2)])
        self.assertNotIn("folded since", plan["mail"]["text"])
        self.assertEqual(plan["mail_row"]["folded_count"], 0)

    # ---- flood ---- #
    def test_flood_cap_holds_back_and_sends_one_flood_mail(self):
        busy = [row(5 * i + 1, key="k%d" % i, row_id=100 + i) for i in range(10)]
        plan = self.decide(busy)
        self.assertEqual(plan["held_outcome"], "folded_flood")
        self.assertEqual(plan["held_row"]["outcome"], "folded_flood")
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Too Many Alerts, the Rest Are Held Back")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        self.assertIn("First held back: AC2-STOCK ERROR run_failed:ledger_mismatch", plan["mail"]["text"])
        self.assertEqual({k: plan["mail_row"][k] for k in ("system", "key", "severity")},
                         {"system": "AC2-STOCK", "key": "alert_flood", "severity": "WARN"})
        # A flood notice already sent in the last 60 minutes: held back, no second notice.
        plan = self.decide(busy + [row(20, key="alert_flood", row_id=200)])
        self.assertEqual(plan["held_outcome"], "folded_flood")
        self.assertIsNone(plan["mail"])
        # The previous notice is older than 60 minutes: one new notice.
        plan = self.decide(busy + [row(61, key="alert_flood", row_id=1)])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Too Many Alerts, the Rest Are Held Back")
        # Another system's recent flood notice does not stand in for this system's notice.
        plan = self.decide(busy + [row(20, system="ENERGYGRID", key="alert_flood", row_id=201)])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Too Many Alerts, the Rest Are Held Back")

    def test_flood_mail_names_the_flooding_system_never_all(self):
        subjects = set()
        for system in SYSTEMS:
            busy = [row(5 * i + 1, system=system, key="k%d" % i) for i in range(10)]
            plan = self.decide(busy, validated(system=system, key="k99", short="k99", lines=["fake alert"]))
            subject = plan["mail"]["subject"]
            self.assertRegex(subject, SUBJECT_RE)
            self.assertTrue(subject.endswith(" ] " + FLOOD_WORDS), subject)
            subjects.add(subject)
            self.assertNotIn("ALL", subject.split())
            self.assertEqual(plan["mail_row"]["system"], system)
            self.assertEqual(plan["held_row"]["system"], system)
        self.assertEqual(len(subjects), len(SYSTEMS), "every system has its own name")

    def test_a_flood_in_one_system_never_holds_back_another(self):
        # 11 ENERGYGRID sends in the last hour plus its flood notice: an AC2-STOCK alert, even with the
        # same key as an ENERGYGRID alert sent 5 minutes ago, is sent at once with no fold note.
        flood = [row(5 * i + 1, system="ENERGYGRID", key="k%d" % i) for i in range(11)]
        flood += [row(4, system="ENERGYGRID", key="alert_flood"), row(5, system="ENERGYGRID"),
                  row(3, system="ENERGYGRID", outcome="folded_flood"), row(2, system="ENERGYGRID", outcome="folded")]
        plan = self.decide(flood)
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")
        self.assertNotIn("folded since", plan["mail"]["text"])
        self.assertEqual(plan["mail_row"]["folded_count"], 0)
        # And the other way round: AC2-STOCK at its cap never delays a MEMBER-SYNC alert.
        ac2 = [row(5 * i + 1, key="k%d" % i) for i in range(11)]
        plan = self.decide(ac2, validated(system="MEMBER-SYNC", severity="WARN", key="possible_duplicate_member",
                                          short="possible_duplicate_member", lines=["fake member-sync alert"]))
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Member Sync ] Needs a Look")

    def test_no_email_ever_names_two_systems(self):
        others = lambda own: [s for s in SYSTEMS if s != own]
        for own in SYSTEMS:
            req = validated(system=own, severity="ERROR", key="shared_key", short="shared_key", lines=["fake line"])
            noise = []
            for other in others(own):
                noise += [row(5 * i + 1, system=other, key="k%d" % i) for i in range(11)]
                noise += [row(30, system=other, key="shared_key"), row(20, system=other, key="shared_key", outcome="folded"),
                          row(10, system=other, key="alert_flood")]
            scenarios = {
                "send": noise,
                "send with fold note": noise + [row(90, system=own, key="shared_key", row_id=1),
                                                row(70, system=own, key="shared_key", outcome="folded", row_id=2)],
                "fold": noise + [row(10, system=own, key="shared_key")],
                "flood": noise + [row(5 * i + 1, system=own, key="own%d" % i) for i in range(10)],
            }
            for name, rows in scenarios.items():
                with self.subTest(system=own, scenario=name):
                    plan = self.decide(rows, req)
                    for part in ("held_row", "mail_row"):
                        if plan[part]:
                            self.assertEqual(plan[part]["system"], own)
                    if plan["mail"]:
                        rendered = plan["mail"]["subject"] + "\n" + plan["mail"]["text"]
                        named = {s for s in SYSTEMS if s in rendered}
                        self.assertEqual(named, {own}, rendered)
                    if name == "send with fold note":
                        # Only its own folded row counts; the other systems' rows add nothing.
                        self.assertIn("(+1 folded since 13:00)", plan["mail"]["text"])
                        self.assertEqual(plan["mail_row"]["folded_count"], 1)

    def test_below_the_cap_or_outside_the_hour_sends_normally(self):
        nine = [row(5 * i + 1, key="k%d" % i) for i in range(9)]
        for rows in (nine, nine + [row(61, key="k9")], nine + [row(3, key="k9", outcome="send_failed")],
                     nine + [row(3, key="alert_flood")], nine + [row(3, system="ENERGYGRID", key="k9")]):
            plan = self.decide(rows)
            self.assertIsNone(plan["held_outcome"])
            self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")

    def test_fold_wins_over_flood_and_a_held_key_reports_its_flood_folds_later(self):
        busy = [row(5 * i + 1, key="k%d" % i) for i in range(10)]
        plan = self.decide(busy + [row(2)])
        self.assertEqual(plan["held_outcome"], "folded")
        plan = self.decide([row(30, outcome="folded_flood", row_id=1)])
        self.assertIn("(+1 folded since 14:00)", plan["mail"]["text"])

    # ---- failure handling ---- #
    def test_log_read_failure_still_sends_and_is_coded(self):
        plan = self.decide(None, read_error=True)
        self.assertIsNone(plan["held_outcome"])
        self.assertIsNotNone(plan["mail"])
        self.assertEqual(plan["mail_row"]["code"], "log_read_failed")

    def test_each_read_shape_gives_one_decision_and_at_most_one_send(self):
        # The shapes Read Recent Log can hand Decide on n8n 2.39.10 with continueRegularOutput and
        # alwaysOutputData: rows, the empty item of an empty table, an item carrying `error` (on the
        # json or on the item), and the bare request echo the Data Table router returns for some
        # failures (G2 L4). Each is one Decide run; each must give one plan and at most one email.
        busy_same_key = [row(10)]
        echo = validated()
        shapes = {
            "rows": ({"rows": busy_same_key}, ""),
            "empty table": ({"rows": [{}]}, ""),
            "error on json": ({"raw": [{"json": {"error": "Data table with ID x could not be found"}}]}, "log_read_failed"),
            "error on item": ({"raw": [{"json": {}, "error": {"message": "boom"}}]}, "log_read_failed"),
            "error with echo": ({"raw": [{"json": {**echo, "error": "boom"}}]}, "log_read_failed"),
            "bare request echo": ({"raw": [{"json": echo}]}, "log_read_failed"),
        }
        for name, (shape, code) in shapes.items():
            with self.subTest(shape=name):
                case = {"node": DECIDE, "items": shape.get("rows", []), "now_ms": int(NOW.timestamp() * 1000),
                        "nodes": {VALIDATE: validated()}}
                if "raw" in shape:
                    case["raw"] = shape["raw"]
                (out,) = self.run_cases([case])
                self.assertEqual(len(out), 1, "exactly one decision")
                plan = out[0]["json"]
                self.assertIsInstance(plan["mail"], (dict, type(None)), "at most one email")
                row_written = plan["mail_row"] or plan["held_row"]
                self.assertEqual(row_written["code"], code)
                if name == "rows":
                    self.assertEqual(plan["held_outcome"], "folded")
                else:
                    # No usable history: decided as new, so exactly one email goes out.
                    self.assertIsNone(plan["held_outcome"])
                    self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")
                    self.assertNotIn("folded since", plan["mail"]["text"])

    def test_failed_sends_are_not_counted_in_the_fold_note(self):
        # G2 L2, mutant M4: a send_failed row is an attempt, not a held-back alert.
        rows = [row(90, row_id=1), row(70, outcome="folded", row_id=2),
                row(40, outcome="send_failed", row_id=3), row(30, outcome="send_failed", row_id=4)]
        plan = self.decide(rows)
        self.assertIsNone(plan["held_outcome"])
        self.assertIn("(+1 folded since 13:00)", plan["mail"]["text"])
        self.assertEqual(plan["mail_row"]["folded_count"], 1)
        plan = self.decide([row(90, row_id=1), row(30, outcome="send_failed", row_id=2)])
        self.assertNotIn("folded since", plan["mail"]["text"])
        self.assertEqual(plan["mail_row"]["folded_count"], 0)

    def test_a_failed_flood_notice_is_retried(self):
        # G2 L2, mutant M8: only a flood notice that was sent stops the next one.
        busy = [row(5 * i + 1, key="k%d" % i) for i in range(10)]
        plan = self.decide(busy + [row(10, key="alert_flood", outcome="send_failed")])
        self.assertEqual(plan["held_outcome"], "folded_flood")
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Too Many Alerts, the Rest Are Held Back")

    def test_future_dated_rows_never_count(self):
        # G2 L2, mutant M9: a row dated after now (a clock that ran ahead) neither folds nor floods.
        plan = self.decide([row(-5)])
        self.assertIsNone(plan["held_outcome"])
        self.assertIsNotNone(plan["mail"])
        plan = self.decide([row(-5 - i, key="k%d" % i) for i in range(10)])
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")
        # A future-dated send must not hide a real send 10 minutes ago: still folded.
        plan = self.decide([row(10, row_id=1), row(-5, row_id=2)])
        self.assertEqual(plan["held_outcome"], "folded")
        self.assertIsNone(plan["mail"])
        # A future-dated fold is not counted in the note either.
        plan = self.decide([row(90, row_id=1), row(-5, outcome="folded", row_id=2)])
        self.assertNotIn("folded since", plan["mail"]["text"])

    def test_send_error_code_is_closed(self):
        node = next(n for n in load_workflow()["nodes"] if n["name"] == "Classify Send Error")
        (assignment,) = node["parameters"]["assignments"]["assignments"]
        expression = assignment["value"]
        self.assertTrue(expression.startswith("={{ ") and expression.endswith(" }}"))
        body = expression[4:-3]
        script = ("const cases = %s; process.stdout.write(JSON.stringify(cases.map(($json) => (%s))));"
                  % (json.dumps([
                      # The Gmail 2.1 error item: { json: { error: <message> } } (G2 L6). Its NodeApiError
                      # messages carry no status number, so these are gmail_error.
                      {"error": "Forbidden - perhaps check your credentials?"},
                      {"error": "The resource you are requesting could not be found"},
                      {"error": "Invalid recipient someone@example.com"},
                      # Only a message that itself carries a 4xx or 5xx status gives http_<status>.
                      {"error": "Request failed with status code 429"},
                      # Defensive: an object shape, or nothing at all, still maps to a closed code.
                      {"error": {"message": "socket hang up", "code": "ECONNRESET"}},
                      # The HTTP Request step gives n8n's error object: httpCode is the network code when no answer came.
                      {"error": {"httpCode": "ENOTFOUND", "message": "getaddrinfo ENOTFOUND gmail.googleapis.com"}},
                      {"error": {"httpCode": "EAI_FAIL", "message": "getaddrinfo EAI_FAIL gmail.googleapis.com"}},
                      # A port or a word in the text is no status, and a text alone never proves "no connection".
                      {"error": {"httpCode": "ENETUNREACH", "message": "connect ENETUNREACH 192.0.2.1:443"}},
                      {"error": "getaddrinfo ENOTFOUND gmail.googleapis.com"},
                      {"error": {"message": "Forbidden", "httpCode": "403"}},
                      {},
                  ]), body))
        done = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        codes = json.loads(done.stdout)
        self.assertEqual(codes, ["gmail_error", "gmail_error", "gmail_error", "http_429", "no_answer", "no_connection",
                                 "no_connection", "gmail_error", "gmail_error", "http_403", "gmail_error"])
        for code in codes:
            self.assertRegex(code, r"^(no_connection|no_answer|gmail_error|http_[45][0-9][0-9])$")

    # ---- daily summary path (#288 slice 3) ---- #
    def daily(self, **overrides):
        value = {"system": "MEMBER-SYNC", "severity": "INFO", "key": "daily_summary", "short": "CLEAN 2026-11-07",
                 "lines": ["MEMBER-SYNC daily summary 2026-11-07: CLEAN", "No stop condition found."]}
        value.update(overrides)
        return {"valid": True, **value}

    def test_daily_summary_subject_and_body(self):
        plan = self.decide([], self.daily())
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Member Sync ] Daily Check OK, 7 Nov 2026")
        self.assertEqual(plan["mail_row"]["key"], "daily_summary")
        self.assertEqual(plan["mail_row"]["folded_count"], 0)
        text = plan["mail"]["text"]
        self.assertTrue(text.startswith("MEMBER-SYNC daily summary 2026-11-07: CLEAN\nNo stop condition found.\n\n--\n"), text)
        self.assertTrue(text.endswith("\n--\nMEMBER-SYNC | Daily summary | XB automation: never folded"), text)
        self.assertNotIn("folded since", text)
        plan = self.decide([], self.daily(severity="WARN", short="STOP 2026-11-07"))
        self.assertEqual(plan["mail"]["subject"], "[ Member Sync ] Daily Check Stopped, 7 Nov 2026")
        self.assertEqual(plan["mail_row"]["severity"], "WARN")

    def test_daily_summary_is_never_folded(self):
        rows = [row(m, system="MEMBER-SYNC", key="daily_summary") for m in (1, 5, 30)]
        rows.append(row(2, system="MEMBER-SYNC", key="daily_summary", outcome="folded"))
        plan = self.decide(rows, self.daily())
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Member Sync ] Daily Check OK, 7 Nov 2026")
        self.assertEqual(plan["mail_row"]["folded_count"], 0)

    def test_daily_summary_is_never_held_by_a_flood_and_never_counts_toward_one(self):
        flood = [row(m, system="MEMBER-SYNC", key="alert_%d" % m) for m in range(1, 12)]
        for rows in (flood, flood + [row(3, system="MEMBER-SYNC", key="alert_flood")]):
            plan = self.decide(rows, self.daily())
            self.assertIsNone(plan["held_outcome"])
            self.assertEqual(plan["mail"]["subject"], "[ Member Sync ] Daily Check OK, 7 Nov 2026")
        # The flood still holds back this system's alerts: the daily path changes nothing for them.
        alert = validated(system="MEMBER-SYNC", severity="ERROR", key="uncertain_writes", short="uncertain_writes", lines=["x"])
        self.assertEqual(self.decide(flood, alert)["held_outcome"], "folded_flood")
        # Eleven daily rows in the hour (manual re-runs) never make an alert a flood.
        dailies = [row(m, system="MEMBER-SYNC", key="daily_summary") for m in range(1, 12)]
        plan = self.decide(dailies, alert)
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Member Sync ] Something Failed")

    def test_daily_key_and_short_are_closed(self):
        bad = [request(system="MEMBER-SYNC", key="daily_summary", short=short, lines=["x"])
               for short in ("CLEAN", "clean 2026-11-07", "CLEAN 2026-11-7", "CLEAN  2026-11-07", "CLEAN 2026-11-07 x",
                             "CLEAN_2026-11-07", "A 2026-11-07", "CLEAN\n2026-11-07", "run_failed:ledger_mismatch")]
        # A space is still refused in an alert's short: only the daily key has the status-and-date form.
        bad.append(request(short="CLEAN 2026-11-07"))
        for body, out in zip(bad, self.validate(*bad)):
            with self.subTest(short=body["short"], key=body["key"]):
                self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SHORT"})
        (ok,) = self.validate(request(system="MEMBER-SYNC", key="daily_summary", short="STOP 2026-11-07", lines=["x"]))
        self.assertIs(ok["valid"], True)
        # A daily summary is one app's email too.
        (other,) = self.validate(request(system="MEMBER-SYNC", key="daily_summary", short="CLEAN 2026-11-07",
                                         lines=["see AC2-STOCK"]))
        self.assertEqual(other, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"})

    # ---- AC2-ARAP (#321 A3): its own system, apart from AC2-STOCK ---- #
    def arap(self, **overrides):
        value = request(system="AC2-ARAP", key="run_failed:outstanding_mismatch",
                        short="run_failed:outstanding_mismatch",
                        lines=["AC2 AR/AP export: ERROR", "", "- Hourly AR/AP export FAILED: outstanding_mismatch",
                               "Run: 01234567"])
        value.update(overrides)
        return value

    def test_ac2_arap_is_an_ordinary_alert_system(self):
        (out,) = self.validate(self.arap())
        self.assertEqual(out, {"valid": True, **self.arap()})
        plan = self.decide([], {"valid": True, **self.arap()})
        self.assertEqual(plan["mail"]["subject"], "[ AR/AP Export ] Run Failed")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        self.assertTrue(plan["mail"]["text"].endswith(
            "\n--\nAC2-ARAP | ERROR | run_failed:outstanding_mismatch | " + FOLD_RULE), plan["mail"]["text"])
        self.assertEqual(plan["mail_row"]["system"], "AC2-ARAP")
        # The reserved keys stay reserved for it too.
        bad = {"OPS_ALERT_KEY": [self.arap(key="alert_flood"), self.arap(key="daily_health", short="FAIL 1 jobs 2026-11-19")]}
        for reason, bodies in bad.items():
            for body, out in zip(bodies, self.validate(*bodies)):
                self.assertEqual(out, {"valid": False, "reason": reason}, body["key"])

    def test_ac2_arap_and_ac2_stock_never_name_or_fold_into_each_other(self):
        bodies = [self.arap(lines=["see AC2-STOCK"]), self.arap(short="AC2-STOCK"),
                  request(lines=["see AC2-ARAP"]), request(key="AC2-ARAP:x")]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)
        # The same key sent for AC2-STOCK 5 minutes ago, plus a stock flood, never folds or holds
        # back an AC2-ARAP alert, and the other way round.
        same_key = "run_failed:internal_error"
        stock_rows = [row(5 * i + 1, key="k%d" % i) for i in range(11)] + [row(5, key=same_key),
                                                                           row(4, key="alert_flood")]
        plan = self.decide(stock_rows, {"valid": True, **self.arap(key=same_key, short=same_key)})
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ AR/AP Export ] Run Failed")
        self.assertNotIn("folded since", plan["mail"]["text"])
        arap_rows = [row(5 * i + 1, system="AC2-ARAP", key="k%d" % i) for i in range(11)]
        arap_rows += [row(5, system="AC2-ARAP", key=same_key)]
        plan = self.decide(arap_rows, validated(key=same_key, short=same_key))
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")

    # ---- KIT-RETAG (#269): the kit re-tagger, an ordinary system ---- #
    def test_validator_allows_exactly_the_known_systems(self):
        code = self.nodes_code()
        self.assertIn("const SYSTEMS = ['AC2-STOCK', 'AC2-ARAP', 'ENERGYGRID', 'MEMBER-SYNC', 'HEALTH', 'KIT-RETAG', "
                      "'MEMBER-POS', 'XT-CODES', 'AC2-SALES', 'XT-TILL', 'TC-NOTICE', "
                      "'CONSIGN-INV', 'SIMBA-INV', 'COURIER', 'NET-SALES', 'WEBSITE', 'ITEM-IMPORT', 'AUTO-SYNC'];", code)
        for system in ("KIT-RETAG ", "kit-retag", "KIT_RETAG", "KIT-RETAGGER", "SHOPIFY"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)

    def test_kit_retag_error_alerts_pass_and_stay_separate(self):
        # Hands-off (owner, 21 Nov 2026): the re-tagger sends plain-English ERROR alerts only.
        alert = request(system="KIT-RETAG", severity="ERROR", key="stopped_unusual_removals",
                        short="stopped_unusual_removals",
                        lines=["Kit tags on the website: tonight's run stopped itself because it planned to remove more "
                               "tags than normal. Nothing was changed. Ask Claude to check.",
                               "Detail for Claude: 30 of 30 tagged products would lose kit tags."])
        (out,) = self.validate(alert)
        self.assertEqual(out, {"valid": True, **alert})
        plan = self.decide([], {"valid": True, **alert})
        self.assertEqual(plan["mail"]["subject"], "[ Kit Tags ] Something Failed")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        failed = request(system="KIT-RETAG", severity="ERROR", key="some_updates_failed", short="some_updates_failed",
                         lines=["Kit tags on the website: tonight's run could not update some products.",
                                "- fake-product-handle-002 user_errors"])
        (out,) = self.validate(failed)
        self.assertEqual(out, {"valid": True, **failed})
        # It may not name another system, and no other system may name it.
        bodies = [request(system="KIT-RETAG", key="read_failed", short="read_failed", lines=["see AC2-STOCK"]),
                  request(lines=["see KIT-RETAG"]), request(system="MEMBER-SYNC", key="KIT-RETAG:x", short="x")]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)
        # HEALTH's reserved key stays reserved.
        (out,) = self.validate(request(system="KIT-RETAG", key="daily_health", short="FAIL 1 jobs 2026-11-19"))
        self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_KEY"})

    # ---- MEMBER-POS (#268): the monthly in-store member discount check, an ordinary system ---- #
    def test_member_pos_alerts_pass_and_stay_separate(self):
        for system in ("MEMBER-POS ", "member-pos", "MEMBER_POS", "MEMBER-POS-XR", "MEMBER-SYNC-POS"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)
        alert = request(system="MEMBER-POS", severity="WARN", key="exceptions:2026-11", short="exceptions_2026-11",
                        lines=["In-store member discounts, Nov 2026: 1 receipt(s) to check",
                               "- CS-T0001 | OUT01 | 2026-11-10 | 15% | registered, not qualified | member ***987"])
        (out,) = self.validate(alert)
        self.assertEqual(out, {"valid": True, **alert})
        plan = self.decide([], {"valid": True, **alert})
        self.assertEqual(plan["mail"]["subject"], "[ Member Discounts ] Needs a Look")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        bodies = [request(system="MEMBER-POS", key="run_failed:x", short="x", lines=["see MEMBER-SYNC"]),
                  request(system="MEMBER-SYNC", key="x", short="x", lines=["see MEMBER-POS"])]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)

    # ---- XT-CODES (#355): the daily XT trip discount codes, an ordinary system ---- #
    def test_xt_codes_error_alerts_pass_and_stay_separate(self):
        for system in ("XT-CODES ", "xt-codes", "XT_CODES", "XT-CODE", "XT"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)
        alert = request(system="XT-CODES", severity="ERROR", key="lookup_failed", short="lookup_failed",
                        lines=["XT trip discount codes: today's run had a problem. Ask Claude to check."])
        (out,) = self.validate(alert)
        self.assertEqual(out, {"valid": True, **alert})
        plan = self.decide([], {"valid": True, **alert})
        self.assertEqual(plan["mail"]["subject"], "[ XT Trip Codes ] Something Failed")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        bodies = [request(system="XT-CODES", key="x", short="x", lines=["see KIT-RETAG"]),
                  request(system="KIT-RETAG", key="x", short="x", lines=["see XT-CODES"])]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)

    # ---- XT-TILL (#355): the hourly XT till status tool, an ordinary system ---- #
    def test_xt_till_alerts_pass_and_stay_separate(self):
        for system in ("XT-TILL ", "xt-till", "XT_TILL", "XT-TILL-X", "XT-TIL"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)
        alert = request(system="XT-TILL", severity="WARN", key="alerts:pos_sync_stale", short="alerts:pos_sync_stale",
                        lines=["XT till status: the hourly run found 1 problem(s).",
                               "pos_sync_stale: a shop till has not synced for over 2 hours.", "Ask Claude to check."])
        (out,) = self.validate(alert)
        self.assertEqual(out, {"valid": True, **alert})
        plan = self.decide([], {"valid": True, **alert})
        self.assertEqual(plan["mail"]["subject"], "[ XT Till Status ] Needs a Look")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        bodies = [request(system="XT-TILL", key="x", short="x", lines=["see XT-CODES"]),
                  request(system="XT-CODES", key="x", short="x", lines=["see XT-TILL"])]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)

    def nodes_code(self):
        workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        return next(n for n in workflow["nodes"] if n["name"] == VALIDATE)["parameters"]["jsCode"]


    # ---- AC2-SALES (#246 S2): the nightly AC2 sales extract, an ordinary system ---- #
    def test_ac2_sales_error_alerts_pass_and_stay_separate(self):
        for system in ("AC2-SALES ", "ac2-sales", "AC2_SALES", "AC2-SALE", "SALES"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)
        alert = request(system="AC2-SALES", severity="ERROR", key="run_failed:source_error",
                        short="run_failed:source_error", lines=["AC2 sales extract: ERROR"])
        (out,) = self.validate(alert)
        self.assertEqual(out, {"valid": True, **alert})
        plan = self.decide([], {"valid": True, **alert})
        self.assertEqual(plan["mail"]["subject"], "[ Sales Extract ] Run Failed")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        bodies = [request(system="AC2-SALES", key="x", short="x", lines=["see AC2-ARAP"]),
                  request(system="AC2-ARAP", key="x", short="x", lines=["see AC2-SALES"])]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)

    # ---- TC-NOTICE (#117 A1): the Town Council notice intake, an ordinary system ---- #
    def test_town_council_notice_error_alerts_pass_and_stay_separate(self):
        for system in ("TC-NOTICE ", "tc-notice", "TC_NOTICE", "TC-NOTICES", "TOWN-COUNCIL"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)
        alert = request(system="TC-NOTICE", severity="ERROR", key="run_failed:drive_readback_mismatch",
                        short="run_failed:drive_readback_mismatch", lines=["Town Council notice intake stopped"])
        (out,) = self.validate(alert)
        self.assertEqual(out, {"valid": True, **alert})
        plan = self.decide([], {"valid": True, **alert})
        self.assertEqual(plan["mail"]["subject"], "[ Town Council Notices ] Run Failed")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        bodies = [request(system="TC-NOTICE", key="x", short="x", lines=["see AC2-SALES"]),
                  request(system="AC2-SALES", key="x", short="x", lines=["see TC-NOTICE"])]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)

    # ---- CONSIGN-INV (#117 B2): the consignment invoice check, an ordinary system ---- #
    def test_consign_inv_error_alerts_pass_and_stay_separate(self):
        for system in ("CONSIGN-INV ", "consign-inv", "CONSIGN_INV", "CONSIGN", "CONSIGN-INVOICE"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)
        alert = request(system="CONSIGN-INV", severity="ERROR", key="consign_drive_upload_failed",
                        short="consign_drive_upload_failed",
                        lines=["Consignment invoice check stopped: a file could not be uploaded to Google Drive.",
                               "Gmail message ending ...a1b, n8n execution 123."])
        (out,) = self.validate(alert)
        self.assertEqual(out, {"valid": True, **alert})
        plan = self.decide([], {"valid": True, **alert})
        self.assertEqual(plan["mail"]["subject"], "[ Consignment Check ] Run Failed")
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        bodies = [request(system="CONSIGN-INV", key="x", short="x", lines=["see AC2-SALES"]),
                  request(system="AC2-SALES", key="x", short="x", lines=["see CONSIGN-INV"])]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)

    # ---- SIMBA-INV (#117, #244): the SIMBA invoice intake, an ordinary system ---- #
    def test_simba_inv_alerts_pass_and_stay_separate(self):
        for system in ("SIMBA", "SIMBA-INV ", "simba-inv", "SIMBA_INV", "SIMBA-INVOICE"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)
        for alert in (request(system="SIMBA-INV", severity="WARN", key="needs_review_5f6", short="needs_review",
                              lines=["A SIMBA bill needs a person to check it.", "Reason: FORWARDED_COPY"]),
                      request(system="SIMBA-INV", severity="ERROR", key="after_filing_failed", short="after_filing_failed",
                              lines=["Failed after filing: label=1 archive=0 alert=0 trial=0; Gmail messages ...5f6."])):
            (out,) = self.validate(alert)
            self.assertEqual(out, {"valid": True, **alert})
            plan = self.decide([], {"valid": True, **alert})
            self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        bodies = [request(system="SIMBA-INV", key="x", short="x", lines=["see TC-NOTICE"]),
                  request(system="TC-NOTICE", key="x", short="x", lines=["see SIMBA-INV"])]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)

    # ---- COURIER (#342): the courier statement downloader's sign-in alert, an ordinary system ---- #
    def test_courier_alerts_pass_and_stay_separate(self):
        for system in ("COURIER ", "courier", "COURIERS", "COURIER-STATEMENTS"):
            (out,) = self.validate(request(system=system))
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SYSTEM"}, system)
        alert = request(system="COURIER", severity="WARN", key="sign_in:login_page:2026-12-06",
                        short="sign_in:login_page:2026-12-06",
                        lines=["- Courier sign-in | TO DO | Courier sent the bot to its sign-in page."])
        (out,) = self.validate(alert)
        self.assertEqual(out, {"valid": True, **alert})
        plan = self.decide([], {"valid": True, **alert})
        self.assertRegex(plan["mail"]["subject"], SUBJECT_RE)
        bodies = [request(system="COURIER", key="x", short="x", lines=["see SIMBA-INV"]),
                  request(system="SIMBA-INV", key="x", short="x", lines=["see COURIER"])]
        for body, out in zip(bodies, self.validate(*bodies)):
            self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"}, body)

    def test_daily_health_naming_the_simba_jobs_is_still_accepted(self):
        # The daily health email lists the job as "SIMBA intake" (xb_daily_health). The system is SIMBA-INV, not
        # SIMBA, so naming the job never makes this node refuse the HEALTH email as naming another system.
        health = request(system="HEALTH", severity="INFO", key="daily_health", short="OK 12 jobs 2026-12-08",
                         lines=["SIMBA intake: OK", "SIMBA error alert: OK"])
        (out,) = self.validate(health)
        self.assertEqual(out, {"valid": True, **health})
        labels = re.findall(r"label: '([^']+)'", json.dumps(json.loads(HEALTH_WORKFLOW.read_text(encoding="utf-8"))))
        names = re.findall(r"simba_intake: '([^']+)'", HEALTH_WORKFLOW.read_text(encoding="utf-8"))
        shown = [text for text in labels + names if "SIMBA" in text.upper()]
        self.assertTrue(shown)
        for text in shown:
            self.assertFalse([system for system in SYSTEMS if system in text], text)

    def nodes_code(self):
        workflow =json.loads(WORKFLOW.read_text(encoding="utf-8"))
        return next(n for n in workflow["nodes"] if n["name"] == VALIDATE)["parameters"]["jsCode"]

    # ---- Render Email (email format S1, tier 1) ---- #
    def render(self, plan, expect_ok=True):
        case = {"node": RENDER, "items": [{}], "now_ms": int(NOW.timestamp() * 1000), "nodes": {DECIDE: plan}}
        if not expect_ok:
            (result,) = self.run_cases([case], expect_ok=False)
            return result
        (out,) = self.run_cases([case])
        (item,) = out
        return item["json"]

    def fixtures(self):
        """Every kind of email this sender writes: alert, alert with a fold note, flood notice, daily, health."""
        return {
            "alert": self.decide([]),
            "fold": self.decide([row(90), row(50, outcome="folded"), row(20, outcome="folded")]),
            "flood": self.decide([row(m, key="k%d" % m) for m in range(1, 11)]),
            "daily": self.decide([], self.daily()),
            "health": self.decide([], {"valid": True, **self.health()}),
        }

    def parts(self, out):
        message = decode_raw(out["raw"])
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        text, html = message.iter_parts()
        self.assertEqual((text.get_content_type(), text.get_content_charset()), ("text/plain", "utf-8"))
        self.assertEqual((html.get_content_type(), html.get_content_charset()), ("text/html", "utf-8"))
        return message, text.get_payload(decode=True).decode("utf-8"), joined(html.get_payload(decode=True).decode("utf-8"))

    def test_every_email_keeps_its_text_exactly_and_gains_an_html_part(self):
        fixtures = self.fixtures()
        self.assertIn("(+2 folded since ", fixtures["fold"]["mail"]["text"])
        self.assertEqual(fixtures["flood"]["mail"]["subject"], "[ Stock Export ] Too Many Alerts, the Rest Are Held Back")
        for name, plan in fixtures.items():
            with self.subTest(email=name):
                out = self.render(plan)
                self.assertEqual(out, {"raw": out["raw"], "render_code": ""})
                message, text, html = self.parts(out)
                # The text part is the text Decide Fold Or Send built, byte for byte (CRLF line ends on the wire).
                self.assertNotIn("\n", text.replace("\r\n", ""))
                self.assertEqual(text.replace("\r\n", "\n"), plan["mail"]["text"])
                self.assertEqual(message["To"], RECIPIENT_PLACEHOLDER)
                self.assertEqual(message["Subject"], plan["mail"]["subject"])
                self.assertEqual(message["Date"], "Fri, 06 Nov 2026 06:30:00 +0000")
                self.assertIsNone(message["Cc"])
                self.assertIsNone(message["Reply-To"])
                self.assertTrue(html.startswith("<!doctype html>"))
                self.assertIn("<title>" + plan["mail"]["subject"] + "</title>", html)
                # One small-print line, no log table or contract paths (#117 email tables E1).
                small = plan["mail"]["text"].split("\n--\n")[-1]
                self.assertEqual(small.count("\n"), 0)
                self.assertIn(">" + small + "</div>", html)
                self.assertNotIn("xb_alert_email_log", small)

    def test_badge_band_time_and_next_box_follow_the_severity(self):
        expected = {  # email: (badge, badge colour, Next box, band line, title)
            "alert": ("FAIL", "#b3261e", True, "OPS ALERT", None),
            "fold": ("FAIL", "#b3261e", True, "OPS ALERT", None),
            "flood": ("WARN", "#8a5300", True, "OPS ALERT", "Stock Export: Too Many Alerts, the Rest Are Held Back"),
            "daily": ("OK", "#1f513f", False, "DAILY SUMMARY", "Member Sync: Daily Check OK, 7 Nov 2026"),
            "health": ("FAIL", "#b3261e", True, "DAILY HEALTH", None),
        }
        for name, plan in self.fixtures().items():
            badge, colour, next_box, band, title = expected[name]
            with self.subTest(email=name):
                _, text, html = self.parts(self.render(plan))
                self.assertIn('border:1px solid ' + colour + '">' + badge + "</span>", html)
                self.assertIn(">X-BOUNDARIES \u00b7 " + band + "</div>", html)
                self.assertIn(">6 Nov 2026 14:30 SGT</span>", html)
                if title:
                    self.assertIn(">" + title + "</div>", html)
                self.assertEqual(html.count(NEXT_BOX), 1 if next_box else 0)
                # The fixed box is HTML only.
                self.assertNotIn("orward this email to Claude", text)
                if next_box:
                    self.assertLess(html.index(NEXT_BOX), html.index("XB automation: "))
        # WARN and INFO alerts of an ordinary system follow the same map.
        _, _, warn_html = self.parts(self.render(self.decide([], validated(severity="WARN"))))
        _, _, info_html = self.parts(self.render(self.decide([], validated(severity="INFO"))))
        self.assertIn(">WARN</span>", warn_html)
        self.assertEqual(warn_html.count(NEXT_BOX), 1)
        self.assertIn(">OK</span>", info_html)
        self.assertEqual(info_html.count(NEXT_BOX), 0)

    def test_the_flood_email_names_the_system_in_plain_words(self):
        _, text, html = self.parts(self.render(self.fixtures()["flood"]))
        body = html[html.index("<body"):html.index("border-top:")]
        self.assertIn("10 Stock Export alert emails were sent", body)
        self.assertNotIn("AC2-STOCK", body)
        self.assertIn("10 AC2-STOCK alert emails were sent", text)

    def test_alert_text_lands_in_the_html_as_text_only(self):
        hostile = ["Export <script>alert(1)</script>", '- "><img src=x onerror=alert(1)>', "Hour: <b>14</b> & more",
                   "<!-- x --><style>*{display:none}</style>"]
        plan = self.decide([], validated(lines=hostile))
        _, text, html = self.parts(self.render(plan))
        self.assertEqual(text.replace("\r\n", "\n"), plan["mail"]["text"])
        for bad in ("<script", "<img", "<b>", "<!--", "<style"):
            self.assertNotIn(bad, html)
        self.assertIn("Export &lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&quot;&gt;&lt;img src=x onerror=alert(1)&gt;", html)

    def test_a_render_failure_sends_the_text_alone_and_logs_render_failed(self):
        plan = self.decide([])
        broken = {**plan, "mail_row": {**plan["mail_row"], "sent_at": "not a time"}}
        too_big = {**plan, "mail": {**plan["mail"], "text": "\n".join(["<&>" * 90] * 400)}}
        for name, case in (("render throws", broken), ("html over 80,000 characters", too_big)):
            with self.subTest(case=name):
                out = self.render(case)
                self.assertEqual(out["render_code"], "render_failed")
                message = decode_raw(out["raw"])
                self.assertEqual(message.get_content_type(), "text/plain")
                self.assertFalse(message.is_multipart())
                self.assertEqual(message.get_payload(decode=True).decode("utf-8").replace("\r\n", "\n"),
                                 case["mail"]["text"])
                self.assertEqual(message["Subject"], plan["mail"]["subject"])

    def test_a_message_that_cannot_be_built_fails_to_the_error_output(self):
        # Render Email continues on its error output to Choose Message, which sends the text plain, with a clean header
        # (tests/test_email_sender_whole_runs.py).
        plan = self.decide([])
        result = self.render({**plan, "mail": {**plan["mail"], "subject": "x\r\nBcc: someone"}}, expect_ok=False)
        self.assertEqual(result, {"ok": False, "error": "bad header Subject"})

    # ---- daily health path (#325 H1) ---- #
    def health(self, **overrides):
        value = {"system": "HEALTH", "severity": "ERROR", "key": "daily_health", "short": "FAIL 3 jobs 2026-11-19",
                 "lines": ["XB daily health check, Thu 19 Nov 2026 07:30 SGT: 3 of 10 watched jobs need a look.",
                           "", "FAIL  AC2 hourly stock export: no new run for 8 h (last 23:00), since 19 Nov."]}
        value.update(overrides)
        return value

    def test_daily_health_is_accepted_only_in_its_closed_form(self):
        for word, severity in (("OK", "INFO"), ("WARN", "WARN"), ("FAIL", "ERROR")):
            for count in ("1", "10", "999"):
                body = self.health(severity=severity, short="%s %s jobs 2026-11-23" % (word, count))
                (out,) = self.validate(body)
                self.assertEqual(out, {"valid": True, **body}, body["short"])
        bad = {
            # HEALTH and daily_health come only together.
            "OPS_ALERT_KEY": [self.health(key="run_failed"), self.health(key="daily_summary", short="CLEAN 2026-11-19"),
                              request(key="daily_health", short="FAIL 3 jobs 2026-11-19"),
                              request(system="MEMBER-SYNC", key="daily_health", short="OK 3 jobs 2026-11-19",
                                      severity="INFO")],
            "OPS_ALERT_SHORT": [self.health(short=s) for s in (
                "FAIL 3 jobs", "FAIL 0 jobs 2026-11-19", "FAIL 1000 jobs 2026-11-19", "fail 3 jobs 2026-11-19",
                "STOP 3 jobs 2026-11-19", "FAIL 3 job 2026-11-19", "FAIL  3 jobs 2026-11-19", "FAIL 03 jobs 2026-11-19",
                "FAIL 3 jobs 2026-11-19 x", "FAIL_3_jobs_2026-11-19", "CLEAN 2026-11-19")],
            # The severity follows the subject word, so the log row and the subject never disagree.
            "OPS_ALERT_SEVERITY": [self.health(severity="WARN"), self.health(severity="INFO"),
                                   self.health(short="OK 9 jobs 2026-11-23", severity="ERROR"),
                                   self.health(short="WARN 1 jobs 2026-11-23", severity="INFO")],
            # A health email names no other system code either.
            "OPS_ALERT_OTHER_SYSTEM": [self.health(lines=["see AC2-STOCK"]), self.health(lines=["MEMBER-SYNC late"])],
        }
        for reason, bodies in bad.items():
            for body, out in zip(bodies, self.validate(*bodies)):
                with self.subTest(reason=reason, short=body["short"], key=body["key"]):
                    self.assertEqual(out, {"valid": False, "reason": reason})
        # The other systems' alerts may not name HEALTH (one system per email, both ways).
        (out,) = self.validate(request(lines=["HEALTH check said so"]))
        self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_OTHER_SYSTEM"})

    def test_daily_health_subject_and_footer(self):
        plan = self.decide([], {"valid": True, **self.health()})
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Daily Health ] 3 Jobs Need a Look, 19 Nov 2026")
        self.assertEqual(plan["mail_row"], {"system": "HEALTH", "key": "daily_health", "severity": "ERROR",
                                            "folded_count": 0, "code": "", "sent_at": "2026-11-06T06:30:00.000Z"})
        text = plan["mail"]["text"]
        self.assertTrue(text.startswith("\n".join(self.health()["lines"]) + "\n\n--\n"), text)
        self.assertTrue(text.endswith("\n--\nHEALTH | Daily health check | XB automation: never folded"), text)
        plan = self.decide([], {"valid": True, **self.health(severity="INFO", short="OK 10 jobs 2026-11-23")})
        self.assertEqual(plan["mail"]["subject"], "[ Daily Health ] All 10 Jobs OK, 23 Nov 2026")

    def test_daily_health_is_never_folded_never_held_and_never_counted(self):
        same = [row(m, system="HEALTH", key="daily_health") for m in (1, 5, 30)]
        flood = [row(m, system="HEALTH", key="k%d" % m) for m in range(1, 12)]
        for rows in (same, flood, flood + [row(3, system="HEALTH", key="alert_flood")]):
            plan = self.decide(rows, {"valid": True, **self.health()})
            self.assertIsNone(plan["held_outcome"])
            self.assertEqual(plan["mail"]["subject"], "[ Daily Health ] 3 Jobs Need a Look, 19 Nov 2026")
            self.assertEqual(plan["mail_row"]["folded_count"], 0)
        # Health rows are their own system and never push another system's alerts into a flood.
        health_rows = [row(m, system="HEALTH", key="daily_health") for m in range(1, 12)]
        plan = self.decide(health_rows)
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")

    # ---- off-PC heartbeat (#325 row 5) ---- #
    def heartbeat(self, **overrides):
        value = {"system": "HEALTH", "severity": "INFO", "key": "heartbeat", "short": "OK 2026-12-21",
                 "lines": ["n8n is running on the server PC (Mon 21 Dec 2026, 07:00 SGT).",
                           "This email is for the off-PC check only: an Apps Script files it away."]}
        value.update(overrides)
        return value

    def test_heartbeat_is_accepted_only_in_its_closed_form(self):
        (out,) = self.validate(self.heartbeat())
        self.assertEqual(out, {"valid": True, **self.heartbeat()})
        bad = {
            # HEALTH's second reserved key, and only with HEALTH.
            "OPS_ALERT_KEY": [request(key="heartbeat", short="OK 2026-12-21", severity="INFO"),
                              request(system="KIT-RETAG", key="heartbeat", short="OK 2026-12-21", severity="INFO")],
            "OPS_ALERT_SHORT": [self.heartbeat(short=s) for s in (
                "OK", "OK 2026-12-2", "FAIL 2026-12-21", "OK 1 jobs 2026-12-21", "ok 2026-12-21", "OK  2026-12-21",
                "OK 2026-12-21 x", "OK_2026-12-21")],
            "OPS_ALERT_SEVERITY": [self.heartbeat(severity="WARN"), self.heartbeat(severity="ERROR")],
            # Lines only: a heartbeat carries no report.
            "OPS_ALERT_REPORT_TYPE": [self.heartbeat(report=brief())],
            "OPS_ALERT_LINES": [self.heartbeat(lines=[])],
            "OPS_ALERT_OTHER_SYSTEM": [self.heartbeat(lines=["AC2-STOCK is fine"])],
        }
        for reason, bodies in bad.items():
            for body, out in zip(bodies, self.validate(*bodies)):
                with self.subTest(reason=reason, short=body["short"], key=body["key"]):
                    self.assertEqual(out, {"valid": False, "reason": reason})
        # The daily health shape is not a heartbeat, and a heartbeat short is not a daily health short.
        (out,) = self.validate(self.health(short="OK 2026-12-21", severity="INFO"))
        self.assertEqual(out, {"valid": False, "reason": "OPS_ALERT_SHORT"})

    def test_heartbeat_subject_and_footer(self):
        plan = self.decide([], {"valid": True, **self.heartbeat()})
        self.assertIsNone(plan["held_outcome"])
        # The exact subject apps-script/xb_heartbeat_watch/Code.js searches for.
        self.assertEqual(plan["mail"]["subject"], "[ XB Heartbeat ] Server PC Is Running, 21 Dec 2026")
        self.assertIsNone(plan["mail"]["report"])
        self.assertEqual(plan["mail_row"], {"system": "HEALTH", "key": "heartbeat", "severity": "INFO",
                                            "folded_count": 0, "code": "", "sent_at": "2026-11-06T06:30:00.000Z"})
        self.assertTrue(plan["mail"]["text"].endswith("\n--\nHEALTH | Off-PC heartbeat | XB automation: never folded"),
                        plan["mail"]["text"])
        script = (ROOT / "apps-script" / "xb_heartbeat_watch" / "Code.js").read_text(encoding="utf-8")
        self.assertIn("const SUBJECT_TAG = '[ XB Heartbeat ]';", script)

    def test_heartbeat_is_never_folded_never_held_and_never_counted(self):
        same = [row(m, system="HEALTH", key="heartbeat") for m in (1, 5, 30)]
        flood = [row(m, system="HEALTH", key="k%d" % m) for m in range(1, 12)]
        for rows in (same, flood, flood + [row(3, system="HEALTH", key="alert_flood")]):
            plan = self.decide(rows, {"valid": True, **self.heartbeat()})
            self.assertIsNone(plan["held_outcome"])
            self.assertEqual(plan["mail"]["subject"], "[ XB Heartbeat ] Server PC Is Running, 21 Dec 2026")
        # Heartbeat rows are their own system and never push another system's alerts into a flood.
        plan = self.decide([row(m, system="HEALTH", key="heartbeat") for m in range(1, 12)])
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")

    # ---- table-first report input (email tables E1) ---- #
    def test_a_report_request_is_accepted_and_its_lines_may_be_empty(self):
        for body in (request(report=brief()), request(report=brief(), lines=[]),
                     request(severity="WARN", report=brief(status="TO DO")),
                     request(severity="INFO", report=brief(status="OK", next="Nothing to do.")),
                     self.health(report=brief(title="2 of 12 jobs need a look"))):
            (out,) = self.validate(body)
            self.assertEqual(out, {"valid": True, **body}, body["report"]["status"])
        # A null report is no report: the request leaves exactly as a lines request does.
        (out,) = self.validate(request(report=None))
        self.assertEqual(out, validated())
        self.assertNotIn("report", out)

    def test_a_bad_report_is_refused_with_a_fixed_code_and_no_email(self):
        def with_cells(cells):
            value = brief()
            value["sections"][0]["rows"][0]["cells"] = cells
            return value

        no_status = {k: v for k, v in brief().items() if k != "status"}
        no_status["sections"] = [{**brief()["sections"][0], "heading": "Checks"}]
        cases = {
            "OPS_ALERT_REPORT_TYPE": [request(report="a report"), request(report=[brief()]), request(report=brief(title=5))],
            "OPS_ALERT_REPORT_KEYS": [request(report=brief(html="<b>x</b>")),
                                      request(report=brief(to="someone@example.com"))],
            "OPS_ALERT_REPORT_TEXT": [request(report=brief(title="x" * 201)), request(report=brief(next="")),
                                      request(report=brief(headline="tab\there"))],
            "OPS_ALERT_REPORT_LIMIT": [request(report=brief(notes=["a", "b", "c"]))],
            "OPS_ALERT_REPORT_VALUE": [request(report=brief(status="DONE")),
                                       request(report=with_cells(["x", "SHIPPED", "-", "y"]))],
            # The header word must fit the severity, so the colour and the log row never disagree.
            "OPS_ALERT_REPORT_STATUS": [request(report=no_status), request(report=brief(status="OK")),
                                        request(report=brief(status="WARN")),
                                        request(severity="WARN", report=brief(status="FAIL")),
                                        request(severity="INFO", report=brief(status="WARN")),
                                        self.health(severity="INFO", short="OK 9 jobs 2026-11-23", report=brief())],
            # A report belongs to one system too: no string in it may name another.
            "OPS_ALERT_OTHER_SYSTEM": [request(report=brief(title="ENERGYGRID late")),
                                       request(report=with_cells(["see MEMBER-SYNC", "FAIL", "-", "y"])),
                                       request(report=brief(notes=["AC2-ARAP too"]))],
            # Without a report the lines stay required.
            "OPS_ALERT_LINES": [request(lines=[]), request(lines=[], report=None)],
            "OPS_ALERT_KEYS": [{**request(report=brief()), "note": CANARY}],
        }
        for reason, bodies in cases.items():
            for body, out in zip(bodies, self.validate(*bodies)):
                with self.subTest(reason=reason, body=json.dumps(body)[:90]):
                    self.assertEqual(out, {"valid": False, "reason": reason})

    def test_a_report_subject_is_the_outcome_after_the_same_tag(self):
        plan = self.decide([], validated(report=brief()))
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Ledger Check Failed")
        self.assertEqual(plan["mail"]["report"], brief())
        # The system code goes to the one small-print line.
        self.assertEqual(plan["mail"]["small"], "AC2-STOCK | ERROR | run_failed:ledger_mismatch | " + FOLD_RULE)
        # The text-only fallback: title, top line, the caller's lines, the small print.
        self.assertEqual(plan["mail"]["text"], "\n".join([brief()["title"], brief()["headline"], *request()["lines"], "",
                                                          "--", plan["mail"]["small"]]))
        daily = self.decide([], self.daily(report=brief(status="OK", title="Member sync: clean")))
        self.assertEqual(daily["mail"]["subject"], "[ Member Sync ] Clean")
        self.assertEqual(daily["mail"]["small"], "MEMBER-SYNC | Daily summary | XB automation: never folded")
        health = self.decide([], {"valid": True, **self.health(report=brief(title="2 of 12 jobs need a look"))})
        self.assertEqual(health["mail"]["subject"], "[ Daily Health ] 2 of 12 Jobs Need a Look")
        self.assertEqual(health["mail"]["small"], "HEALTH | Daily health check | XB automation: never folded")
        # A lines request keeps its subject and carries no report.
        lines_plan = self.decide([])
        self.assertEqual(lines_plan["mail"]["subject"], "[ Stock Export ] Run Failed")
        self.assertIsNone(lines_plan["mail"]["report"])

    def test_fold_flood_daily_and_health_rules_are_unchanged_for_a_report(self):
        req = validated(report=brief())
        self.assertEqual(self.decide([row(30)], req)["held_outcome"], "folded")
        # The fold note moves into the one small-print line.
        plan = self.decide([row(90, row_id=1), row(70, outcome="folded", row_id=2), row(40, outcome="folded", row_id=3)], req)
        self.assertEqual(plan["mail"]["small"],
                         "AC2-STOCK | ERROR | run_failed:ledger_mismatch | +2 folded since 13:00 | " + FOLD_RULE)
        self.assertEqual(plan["mail_row"]["folded_count"], 2)
        # A flood holds it back like any alert; the flood notice is the sender's own lines email.
        busy = [row(5 * i + 1, key="k%d" % i, row_id=100 + i) for i in range(10)]
        plan = self.decide(busy, req)
        self.assertEqual(plan["held_outcome"], "folded_flood")
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Too Many Alerts, the Rest Are Held Back")
        self.assertIsNone(plan["mail"]["report"])
        # Daily and health reports are never folded or held, and never counted.
        for rows, body in (([row(1, system="MEMBER-SYNC", key="daily_summary")] * 3,
                            self.daily(report=brief(status="OK", title="Member sync: clean"))),
                           ([row(m, system="HEALTH", key="k%d" % m) for m in range(1, 12)],
                            {"valid": True, **self.health(report=brief())})):
            plan = self.decide(rows, body)
            self.assertIsNone(plan["held_outcome"])
            self.assertEqual(plan["mail_row"]["folded_count"], 0)
        # A report never changes a decision or a log row.
        for name, rows in {"fresh": [], "fold": [row(30)], "flood": busy,
                           "fold note": [row(90, row_id=1), row(70, outcome="folded", row_id=2)]}.items():
            with self.subTest(scenario=name):
                with_report, without = self.decide(rows, req), self.decide(rows)
                self.assertEqual((with_report["held_outcome"], with_report["held_row"], with_report["mail_row"]),
                                 (without["held_outcome"], without["held_row"], without["mail_row"]))

    def test_a_report_email_is_built_from_the_report(self):
        out = self.render(self.decide([], validated(report=brief())))
        self.assertEqual(out["render_code"], "")
        message, text, html = self.parts(out)
        self.assertEqual(message["Subject"], "[ Stock Export ] Ledger Check Failed")
        lines = text.replace("\r\n", "\n").split("\n")
        # A blank period shows the sent time in SGT; ERROR without its own Next gets the fixed one.
        self.assertEqual(lines[:7], ["STOCK EXPORT: LEDGER CHECK FAILED", "FAIL | 6 Nov 2026 14:30 SGT", "",
                                     brief()["headline"], "", "What | Status | Count | Action",
                                     "- Ledger check | FAIL | - | Forward to Claude"])
        self.assertEqual(lines[-5:], ["Next: Forward this email to Claude.", "", "--", brief()["notes"][0],
                                      "AC2-STOCK | ERROR | run_failed:ledger_mismatch | " + FOLD_RULE])
        for fragment in (">X-BOUNDARIES · OPS ALERT</div>", ">Stock export: ledger check failed</div>",
                         'solid #b3261e">FAIL</span>', ">6 Nov 2026 14:30 SGT</span>",
                         "<strong>Next:</strong> Forward this email to Claude.</div>", ">Forward to Claude</td>",
                         ">AC2-STOCK | ERROR | run_failed:ledger_mismatch | " + FOLD_RULE + "</div>"):
            self.assertIn(fragment, html)
        self.assertEqual(html.count(NEXT_BOX), 1, "one Next box")
        # The caller's own period and Next are kept; an INFO report gets no Next; WARN gets the fixed one.
        own = self.render(self.decide([], validated(report=brief(period="Hour 14:00", next="Call the shop."))))
        _, own_text, own_html = self.parts(own)
        self.assertIn("\nFAIL | Hour 14:00\n", own_text.replace("\r\n", "\n"))
        self.assertIn("<strong>Next:</strong> Call the shop.</div>", own_html)
        self.assertNotIn("Forward this email to Claude", own_html)
        _, info_text, info_html = self.parts(self.render(self.decide([], validated(severity="INFO", report=brief(status="OK")))))
        self.assertNotIn("Next:", info_text)
        self.assertNotIn("<strong>Next:</strong>", info_html)
        _, _, warn_html = self.parts(self.render(self.decide([], validated(severity="WARN", report=brief(status="WARN")))))
        self.assertIn("<strong>Next:</strong> Forward this email to Claude.</div>", warn_html)

    def test_report_strings_land_in_the_email_as_text_only(self):
        hostile = brief(title=HOSTILE[0], headline=HOSTILE[1], period=HOSTILE[2], next=HOSTILE[3], notes=[HOSTILE[4]])
        section = hostile["sections"][0]
        section["heading"] = HOSTILE[5]
        section["columns"][3]["label"] = HOSTILE[6]
        section["rows"][0]["cells"] = [HOSTILE[7], "FAIL", HOSTILE[0], HOSTILE[1]]
        section["rows"][1]["sub"] = HOSTILE[2]
        section["rows"][1]["tag"] = HOSTILE[6]
        (checked,) = self.validate(request(report=hostile))
        self.assertIs(checked["valid"], True, checked)
        out = self.render(self.decide([], checked))
        self.assertEqual(out["render_code"], "")
        message, text, html = self.parts(out)
        text = text.replace("\r\n", "\n")
        body = html[html.index("<body"):]
        for bad in ("<script", "<img", "<b>", "<!--", "<style", "<a ", "<iframe"):
            self.assertNotIn(bad, body.lower())
        for value in HOSTILE:
            escaped = (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
                       .replace("'", "&#39;"))
            self.assertIn(escaped, html, value)
            self.assertTrue(value in text or value.upper() in text, value)
        self.assertEqual(message["Subject"], "[ Stock Export ] Export <script>alert(1)</script>")

    def test_a_report_render_failure_sends_the_fallback_text_alone(self):
        plan = self.decide([], validated(report=brief()))
        broken = {**plan, "mail_row": {**plan["mail_row"], "sent_at": "not a time"}}
        big_section = {"heading": "", "kind": "table", "columns": [{"label": "c", "align": "left"}] * 4,
                       "rows": [{"cells": ["<&>" * 40] * 4}] * 25}
        too_big = {**plan, "mail": {**plan["mail"], "report": brief(sections=[big_section] * 6)}}
        for name, case in (("render throws", broken), ("html over 80,000 characters", too_big)):
            with self.subTest(case=name):
                out = self.render(case)
                self.assertEqual(out["render_code"], "render_failed")
                message = decode_raw(out["raw"])
                self.assertEqual(message.get_content_type(), "text/plain")
                self.assertEqual(message.get_payload(decode=True).decode("utf-8").replace("\r\n", "\n"), plan["mail"]["text"])
                self.assertEqual(message["Subject"], plan["mail"]["subject"])

    def test_accounts_notice_rows_never_change_a_fold_or_flood_decision(self):
        # XB Accounts Notice Email (#321 B1) writes ACCOUNTS / ACCOUNTS-TEST rows into the same table, with
        # outcomes sent, held and send_failed, even under this request's own key. They must not count.
        accounts = [row(m, system=system, outcome=outcome, key=key)
                    for m in range(1, 40)
                    for system, outcome, key in (("ACCOUNTS", "sent", "run_failed:ledger_mismatch"),
                                                 ("ACCOUNTS-TEST", "sent", "AR_OVERDUE_WEEKLY:week:2026-11-30"),
                                                 ("ACCOUNTS", "held", "alert_flood"))]
        scenarios = {
            "fresh": [],
            "folded": [row(30)],
            "flood": [row(m, key="k%d" % m) for m in range(1, 11)],
            "flood_notice_sent": [row(m, key="k%d" % m) for m in range(1, 11)] + [row(2, key="alert_flood")],
            "fold_note": [row(90), row(50, outcome="folded"), row(20, outcome="folded_flood")],
        }
        for name, rows in scenarios.items():
            with self.subTest(scenario=name):
                self.assertEqual(self.decide(rows + accounts), self.decide(rows))
        # ...and a request of another system is never held back by ACCOUNTS volume.
        plan = self.decide(accounts)
        self.assertIsNone(plan["held_outcome"])
        self.assertEqual(plan["mail"]["subject"], "[ Stock Export ] Run Failed")


if __name__ == "__main__":
    unittest.main()
