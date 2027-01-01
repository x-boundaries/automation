"""Offline contract of the inactive "XB Daily Health" n8n workflow (#325 H1), and the golden email.

No n8n instance, n8n API, Data Table or Gmail is contacted. The committed Code nodes are
executed with the local Node runtime against events made by the real checker code
(scripts/xb_daily_health.py) from fake observations, and against synthetic n8n reads. The golden
email is then passed through the committed XB Ops Alert Email Code nodes. Every value here is fake.
"""

import atexit
import base64
import email
import email.policy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import xb_daily_health as health  # noqa: E402
from test_xb_daily_health import (MISSING, POSTER_REASON_STATUS, courier_copy_status, courier_judge,  # noqa: E402
                                  courier_status, healthy_obs, marketplace_status, poster_failed, poster_judge, poster_status,
                                  auto_sync_status, item_poster_status, member_watch_status, monthly_files_status, sales_checks_status,
                                  proof_raw, proof_status, quiet_judge, record, removals_judge, removals_on,
                                  removals_status, report_judge, settings, unread)

WORKFLOW = ROOT / "n8n-workflows" / "xb_daily_health.workflow.json"
SENDER = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
RUNBOOK = ROOT / "docs" / "daily_health_check.md"
VALIDATE = "Validate Health Event"
JUDGE = "Judge And Build Email"
DEADMAN = "Decide Dead-Man"
BROKEN = "Build Broken-Check Email"
SGT = health.SGT
NOW = datetime(2026, 11, 19, 7, 30, tzinfo=SGT)
NOW_MS = int(NOW.timestamp() * 1000)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ALLOWED_TYPES = {
    "n8n-nodes-base.webhook", "n8n-nodes-base.if", "n8n-nodes-base.respondToWebhook", "n8n-nodes-base.code",
    "n8n-nodes-base.n8n", "n8n-nodes-base.dataTable", "n8n-nodes-base.scheduleTrigger", "n8n-nodes-base.noOp",
    "n8n-nodes-base.executeWorkflow", "n8n-nodes-base.set", "n8n-nodes-base.stickyNote",
}
EXPECTED_EDGES = {
    ("Health Check Webhook", 0, "Request Came Through Proxy"),
    ("Request Came Through Proxy", 0, "Respond Not Found"),
    ("Request Came Through Proxy", 1, VALIDATE),
    (VALIDATE, 0, "Event Is Valid"),
    (VALIDATE, 1, "Respond Internal Error"),
    ("Event Is Valid", 0, "Respond Event Accepted"),
    ("Event Is Valid", 1, "Respond Event Rejected"),
    ("Respond Event Accepted", 0, "List Workflows"),
    ("List Workflows", 0, "List Error Runs"),
    ("List Error Runs", 0, "Read Failed Alert Emails"),
    ("Read Failed Alert Emails", 0, "Read Monitor Error Log"),
    ("Read Monitor Error Log", 0, "Read Kit Re-tagger Errors"),
    ("Read Kit Re-tagger Errors", 0, "Read XT Code Errors"),
    ("Read XT Code Errors", 0, "Read Text-Only Emails"),
    ("Read Text-Only Emails", 0, "Read Website Checks"),
    ("Read Website Checks", 0, "Read Item Email State"),
    ("Read Item Email State", 0, "Read Health Runs"),
    ("Read Health Runs", 0, JUDGE),
    (JUDGE, 0, "Email Plan"),
    (JUDGE, 1, BROKEN),
    ("Dead-Man Check 08:15", 0, "Read Today Runs"),
    ("Read Today Runs", 0, DEADMAN),
    (DEADMAN, 0, "Email Plan"),
    (DEADMAN, 1, BROKEN),
    (BROKEN, 0, "Email Plan"),
    ("Email Plan", 0, "Email Is Due"),
    ("Email Is Due", 0, "Send Health Email"),
    ("Email Is Due", 1, "Collect Send Outcome"),
    ("Send Health Email", 0, "Collect Send Outcome"),
    ("Send Health Email", 1, "Collect Send Outcome"),
    ("Collect Send Outcome", 0, "Log Health Run"),
}
READ_NODES = ("List Workflows", "List Error Runs", "Read Failed Alert Emails", "Read Monitor Error Log",
              "Read Kit Re-tagger Errors", "Read XT Code Errors", "Read Text-Only Emails", "Read Website Checks",
              "Read Item Email State", "Read Health Runs", "Read Today Runs")
SEND_FAILURES = ["send_failed", "rejected", "error", "call_failed", "unknown"]
RUN_COLUMNS = ["date", "kind", "verdict", "watched", "problems", "fail_jobs", "warn_jobs", "email", "code", "logged_at"]

HARNESS = r"""
const fs = require('fs');
const [casesPath] = process.argv.slice(2);
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const cache = {};
const codeOf = (path, name) => {
  cache[path] = cache[path] || JSON.parse(fs.readFileSync(path, 'utf8'));
  return cache[path].nodes.find((n) => n.name === name).parameters.jsCode;
};
const asItems = (value) => (Array.isArray(value) ? value.map((json) => ({ json })) : value.raw);
const realNow = Date.now;
const results = cases.map((c) => {
  const $input = { all: () => asItems(c.items) };
  const $ = (name) => {
    if (!(name in (c.nodes || {}))) throw new Error('unexpected node reference: ' + name);
    const items = asItems(c.nodes[name]);
    return { first: () => items[0], all: () => items };
  };
  Date.now = () => c.now_ms;
  try {
    return { ok: true, out: new Function('$input', '$', codeOf(c.workflow, c.node))($input, $) };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  } finally {
    Date.now = realNow;
  }
});
process.stdout.write(JSON.stringify(results));
"""

# The golden problem-day email (design section 6.1, rebuilt from fake records by the real code; table-first
# since #117 email tables E2: the subject carries the date, the report is the email, the lines its fallback).
GOLDEN_SUBJECT = "[ Daily Health ] 2 of 12 Jobs Need a Look, Thu 19 Nov"
GOLDEN_REPORT = None  # filled below the class definitions
GOLDEN_REPORT_TEXT = None
GOLDEN_TEXT = None
RULE = "No [ Daily Health ] email on a Monday by 09:00 means the checker is down: tell Claude."
FORWARD = "Forward this email to Claude."
ROW_RE = re.compile(r"^- [^|]+ \| (FAIL|WARN|OK|INFO) \| [^|]+ \| ")


def load(path=WORKFLOW):
    return json.loads(path.read_text(encoding="utf-8"))


def edges_of(workflow):
    return {(source, index, link["node"]) for source, outputs in workflow["connections"].items()
            for index, branch in enumerate(outputs["main"]) for link in branch}


def run_cases(cases):
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "harness.js"
        harness.write_text(HARNESS, encoding="utf-8")
        path = Path(tmp) / "cases.json"
        path.write_text(json.dumps(cases), encoding="utf-8")
        done = subprocess.run([shutil.which("node"), str(harness), str(path)], capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def checker_event(obs=None, records=None, now=NOW, **overrides):
    return health.judge(settings(**overrides), obs or healthy_obs(), records or {}, now)


def validate(*bodies, now_ms=NOW_MS):
    results = run_cases([{"workflow": str(WORKFLOW), "node": VALIDATE, "items": [{"body": body}], "now_ms": now_ms}
                         for body in bodies])
    outs = []
    for result in results:
        assert result["ok"], result
        (item,) = result["out"]
        outs.append(item["json"])
    return outs


WORKFLOWS_OK = [{"id": "wfStockAlert01", "name": "fake", "active": True},
                {"id": "wfOpsEmail0001", "name": "fake", "active": True}]
# The n8n API list carries each workflow's settings (n8n 2.48.5 workflows.public.controller.ts, getWorkflows).
MONITOR_LINKED = {"errorWorkflow": "wfEgErrorLog01", "saveDataErrorExecution": "none",
                  "saveDataSuccessExecution": "none", "executionOrder": "v1"}
WORKFLOWS_ALL = WORKFLOWS_OK + [{"id": "wfEgMonitor001", "name": "fake", "active": True, "settings": MONITOR_LINKED},
                                {"id": "wfEgErrorLog01", "name": "fake", "active": True}]


def judge_reads(workflows=None, error_runs=None, runs=None, failed_alerts=None, error_log=None,
                kit_errors=None, xt_errors=None, text_only=None, website=None, item_emails=None):
    return {
        "List Workflows": WORKFLOWS_ALL if workflows is None else workflows,
        "List Error Runs": [{}] if error_runs is None else error_runs,
        "Read Failed Alert Emails": [{}] if failed_alerts is None else failed_alerts,
        "Read Monitor Error Log": [{}] if error_log is None else error_log,
        "Read Kit Re-tagger Errors": [{}] if kit_errors is None else kit_errors,
        "Read XT Code Errors": [{}] if xt_errors is None else xt_errors,
        "Read Text-Only Emails": [{}] if text_only is None else text_only,
        "Read Website Checks": [{}] if website is None else website,
        "Read Item Email State": [{}] if item_emails is None else item_emails,
        "Read Health Runs": [{}] if runs is None else runs,
    }


def configured_workflow(watch_ids):
    """A copy of the export with the WATCH placeholders replaced, written to a temp file."""

    workflow = load()
    node = next(n for n in workflow["nodes"] if n["name"] == JUDGE)
    code = node["parameters"]["jsCode"]
    for placeholder, value in watch_ids.items():
        code = code.replace("'%s'" % placeholder, "'%s'" % value)
    node["parameters"]["jsCode"] = code
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    with handle:
        json.dump(workflow, handle)
    return handle.name


CONFIGURED = {
    "REPLACE_WITH_STOCK_ALERT_WORKFLOW_ID": "wfStockAlert01",
    "REPLACE_WITH_ARAP_ALERT_WORKFLOW_ID": "",
    "REPLACE_WITH_ENERGYGRID_MONITOR_WORKFLOW_ID": "wfEgMonitor001",
    "REPLACE_WITH_ENERGYGRID_MONITOR_ERROR_LOG_WORKFLOW_ID": "wfEgErrorLog01",
    "REPLACE_WITH_ENERGYGRID_OWNER_EMAIL_WORKFLOW_ID": "",
    "REPLACE_WITH_ENERGYGRID_DRIVE_VERIFY_WORKFLOW_ID": "",
    "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID": "wfOpsEmail0001",
    "REPLACE_WITH_DAILY_HEALTH_WORKFLOW_ID": "",
    "REPLACE_WITH_SIMBA_INTAKE_WORKFLOW_ID": "wfSimbaIntake1",
    "REPLACE_WITH_SIMBA_ERROR_ALERT_WORKFLOW_ID": "",
    "REPLACE_WITH_WEBSITE_CHECKS_WORKFLOW_ID": "wfWebsiteChk01",
}


BLANK_ID = "not watched, its workflow ID is blank: orders without stock"

_CONFIGURED_PATH = []


def configured_path():
    if not _CONFIGURED_PATH:
        path = configured_workflow(CONFIGURED)
        atexit.register(lambda: Path(path).unlink(missing_ok=True))
        _CONFIGURED_PATH.append(path)
    return _CONFIGURED_PATH[0]


def judge_plan(event, reads=None, workflow=None, now_ms=NOW_MS):
    """The Judge node's plan. By default the export with its WATCH IDs set (CONFIGURED), as at L3."""

    (validated,) = validate(event, now_ms=now_ms)
    assert validated["valid"] is True, validated
    nodes = dict(reads or judge_reads())
    nodes[VALIDATE] = [validated]
    (result,) = run_cases([{"workflow": workflow or configured_path(), "node": JUDGE,
                            "items": nodes["Read Health Runs"], "nodes": nodes, "now_ms": now_ms}])
    assert result["ok"], result
    (item,) = result["out"]
    return item["json"]


def through_sender(plan):
    """The plan's request (with its report, when it has one) through the committed sender's Validate and
    Decide Code nodes."""

    request = {"system": "HEALTH", "severity": plan["mail"]["severity"], "key": "daily_health",
               "short": plan["mail"]["short"], "lines": plan["mail"]["lines"]}
    if "report" in plan["mail"]:
        request["report"] = plan["mail"]["report"]
    (validated,) = run_cases([{"workflow": str(SENDER), "node": "Validate Alert Request", "items": [request],
                               "now_ms": NOW_MS}])
    assert validated["ok"], validated
    checked = validated["out"][0]["json"]
    if not checked["valid"]:
        return checked, None
    (decided,) = run_cases([{"workflow": str(SENDER), "node": "Decide Fold Or Send", "items": [{}],
                             "nodes": {"Validate Alert Request": [checked]}, "now_ms": NOW_MS}])
    assert decided["ok"], decided
    return checked, decided["out"][0]["json"]


def rendered(decided):
    """The sender's committed Render Email node on a decided plan: (render_code, text part, HTML part)."""

    (result,) = run_cases([{"workflow": str(SENDER), "node": "Render Email", "items": [{}],
                            "nodes": {"Decide Fold Or Send": [decided]}, "now_ms": NOW_MS}])
    assert result["ok"], result
    out = result["out"][0]["json"]
    raw = out["raw"]
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)),
                                       policy=email.policy.default)
    text = message.get_body(preferencelist=("plain",)).get_content().replace("\r\n", "\n").rstrip("\n")
    html_part = message.get_body(preferencelist=("html",))
    return out["render_code"], text, html_part.get_content() if html_part is not None else ""


def job_lines(plan, label):
    """The text-only fallback lines of one job's table row: '- <job> | <status> | <since> | <what is wrong>'."""

    return [line for line in plan["mail"]["lines"] if line.startswith("- %s | " % label)]


def table_rows(plan):
    return [row["cells"] for row in plan["mail"]["report"]["sections"][0]["rows"]]


def golden_inputs():
    """Problem day, Thu 19 Nov 2026 07:30 SGT: stock stopped at 23:30, Drive mirror FETCH_FAILED since
    Monday; everything else fine."""

    obs = healthy_obs()
    obs["stock_status"] = dict(obs["stock_status"], started_at="2026-11-18T23:27:00+08:00",
                               finished_at="2026-11-18T23:30:00+08:00")
    obs["tasks"] = [dict(t, last_result=4) if t["name"].startswith("XB Drive Mirror") else t for t in obs["tasks"]]
    records = {d: record(d, {"drive_mirror": "WARN"}) for d in ("2026-11-16", "2026-11-17", "2026-11-18")}
    return health.judge(settings(), obs, records, NOW)


class ShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load()
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}

    def test_inactive_mcp_hidden_no_saved_data_and_free_of_live_identity(self):
        self.assertEqual(self.workflow["name"], "XB Daily Health")
        self.assertIs(self.workflow["active"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        s = self.workflow["settings"]
        self.assertIs(s["availableInMCP"], False)
        self.assertEqual(s["timezone"], "Asia/Singapore")
        # The webhook item holds the Header Auth secret: nothing is saved, success or error.
        self.assertEqual((s["saveDataSuccessExecution"], s["saveDataErrorExecution"]), ("none", "none"))
        self.assertIs(s["saveManualExecutions"], False)
        self.assertIs(s["saveExecutionProgress"], False)
        for node in self.workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
            self.assertIn(node["type"], ALLOWED_TYPES, node["name"])
        types = {n["type"] for n in self.workflow["nodes"]}
        for forbidden in ("n8n-nodes-base.gmail", "n8n-nodes-base.httpRequest", "n8n-nodes-base.executeCommand",
                          "n8n-nodes-base.readWriteFile"):
            self.assertNotIn(forbidden, types)

    def test_no_address_token_or_live_id_anywhere(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(EMAIL_RE.findall(text), [])
        self.assertNotRegex(text, r"bot[0-9]{6,}:|[0-9]{8,}:[A-Za-z0-9_-]{30,}")
        self.assertNotRegex(text, r'"chatId": "-?[0-9]')
        for path in (README, RUNBOOK):
            emails = [e for e in EMAIL_RE.findall(path.read_text(encoding="utf-8")) if not e.endswith("example.com")]
            self.assertEqual(emails, [], path.name)

    def test_edges_are_exactly_the_reviewed_graph(self):
        self.assertEqual(edges_of(self.workflow), EXPECTED_EDGES)
        working = {name for name, node in self.nodes.items() if node["type"] != "n8n-nodes-base.stickyNote"}
        self.assertEqual(working, {e[0] for e in EXPECTED_EDGES} | {e[2] for e in EXPECTED_EDGES})
        triggers = sorted(n["name"] for n in self.workflow["nodes"]
                          if n["type"] in ("n8n-nodes-base.webhook", "n8n-nodes-base.scheduleTrigger"))
        self.assertEqual(triggers, ["Dead-Man Check 08:15", "Health Check Webhook"])

    def test_every_fallible_node_has_its_error_path(self):
        for name in (VALIDATE, JUDGE, DEADMAN, "Send Health Email"):
            self.assertEqual(self.nodes[name].get("onError"), "continueErrorOutput", name)
        # Reads continue on their one regular output (the sender's G2 H1 lesson: a wired error output
        # too would run the next node twice). The judge turns a failed read into a WARN line.
        for name in READ_NODES:
            node = self.nodes[name]
            self.assertEqual((node.get("onError"), node.get("alwaysOutputData"), node.get("executeOnce")),
                             ("continueRegularOutput", True, True), name)
            self.assertEqual(len(self.workflow["connections"][name]["main"]), 1, name)
        log = self.nodes["Log Health Run"]
        self.assertEqual((log.get("onError"), log.get("alwaysOutputData")), ("continueRegularOutput", True))
        self.assertNotIn("Log Health Run", self.workflow["connections"], "the row is the last step")
        # #288 T2: a broken Judge or Dead-Man step ends in the fixed broken-check email, not a Telegram line.
        for name in (JUDGE, DEADMAN):
            self.assertEqual(self.workflow["connections"][name]["main"][1],
                             [{"node": BROKEN, "type": "main", "index": 0}], name)
        broken = self.nodes[BROKEN]
        self.assertEqual((broken["type"], broken["typeVersion"]), ("n8n-nodes-base.set", 3.4))
        for key in ("onError", "retryOnFail", "alwaysOutputData", "executeOnce"):
            self.assertNotIn(key, broken)

    def test_webhook_is_header_auth_with_a_placeholder_path_and_refuses_proxied_requests(self):
        params = self.nodes["Health Check Webhook"]["parameters"]
        self.assertEqual((params["httpMethod"], params["authentication"], params["responseMode"]),
                         ("POST", "headerAuth", "responseNode"))
        self.assertEqual(params["path"], "REPLACE_WITH_DAILY_HEALTH_WEBHOOK_PATH")
        condition = self.nodes["Request Came Through Proxy"]["parameters"]["conditions"]["conditions"][0]["leftValue"]
        for header in ("cf-ray", "cf-connecting-ip", "x-forwarded-for", "x-real-ip"):
            self.assertIn("'%s'" % header, condition)
        self.assertEqual(self.nodes["Respond Not Found"]["parameters"],
                         {"respondWith": "noData", "options": {"responseCode": 404}})
        # The Code nodes never read request headers.
        for name in (VALIDATE, JUDGE, DEADMAN):
            self.assertNotIn("headers", self.nodes[name]["parameters"]["jsCode"], name)
        codes = {name: self.nodes[name]["parameters"]["options"]["responseCode"] for name in
                 ("Respond Event Accepted", "Respond Event Rejected", "Respond Internal Error")}
        self.assertEqual(codes, {"Respond Event Accepted": 200, "Respond Event Rejected": 400,
                                 "Respond Internal Error": 500})

    def test_n8n_api_nodes_only_read(self):
        workflows = self.nodes["List Workflows"]["parameters"]
        self.assertEqual((workflows["resource"], workflows["operation"]), ("workflow", "getAll"))
        runs = self.nodes["List Error Runs"]["parameters"]
        self.assertEqual((runs["resource"], runs["operation"], runs["filters"]), ("execution", "getAll",
                                                                                  {"status": "error"}))
        api_nodes = [n["name"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.n8n"]
        self.assertEqual(sorted(api_nodes), ["List Error Runs", "List Workflows"])

    def test_data_table_nodes(self):
        for name in ("Read Health Runs", "Read Today Runs", "Log Health Run"):
            self.assertEqual(self.nodes[name]["parameters"]["dataTableId"],
                             {"__rl": True, "value": "REPLACE_WITH_HEALTH_RUNS_TABLE_ID", "mode": "id"}, name)
        insert = self.nodes["Log Health Run"]["parameters"]
        self.assertEqual((insert["resource"], insert["operation"]), ("row", "insert"))
        self.assertEqual([c["id"] for c in insert["columns"]["schema"]], RUN_COLUMNS)
        self.assertEqual(set(insert["columns"]["value"]), set(RUN_COLUMNS))
        failed = self.nodes["Read Failed Alert Emails"]["parameters"]
        self.assertEqual((failed["resource"], failed["operation"], failed["dataTableId"]["value"]),
                         ("row", "get", "REPLACE_WITH_ALERT_LOG_TABLE_ID"))
        self.assertEqual(failed["filters"]["conditions"], [
            {"keyName": "outcome", "condition": "eq", "keyValue": "send_failed"}])
        self.assertEqual((failed["orderByColumn"], failed["orderByDirection"], failed["limit"]), ("id", "DESC", 250))
        tables = {n["parameters"]["dataTableId"]["value"] for n in self.workflow["nodes"]
                  if n["type"] == "n8n-nodes-base.dataTable"}
        self.assertEqual(tables, {"REPLACE_WITH_ALERT_LOG_TABLE_ID", "REPLACE_WITH_HEALTH_RUNS_TABLE_ID",
                                  "REPLACE_WITH_MONITOR_ERROR_LOG_TABLE_ID",
                                  "REPLACE_WITH_WEBSITE_CHECK_RUNS_TABLE_ID", "REPLACE_WITH_ITEM_EMAIL_STATE_TABLE_ID"})
        # #546 row 64: the one row that the item import emails keep, read only.
        self.assertEqual(self.nodes["Read Item Email State"]["parameters"], {**self.nodes["Read Failed Alert Emails"]["parameters"], "limit": 10,
            "dataTableId": {"__rl": True, "value": "REPLACE_WITH_ITEM_EMAIL_STATE_TABLE_ID", "mode": "id"},
            "filters": {"conditions": [{"keyName": "name", "condition": "eq", "keyValue": "item_import"}]}})
        # #325 row 49: the newest runs of all website checks, read only; the judge takes the newest one of each check.
        website = self.nodes["Read Website Checks"]["parameters"]
        self.assertEqual(website, {"resource": "row", "operation": "get", "dataTableId": {
            "__rl": True, "value": "REPLACE_WITH_WEBSITE_CHECK_RUNS_TABLE_ID", "mode": "id"}, "returnAll": False,
            "limit": 250, "orderBy": True, "orderByColumn": "id", "orderByDirection": "DESC"})
        # #288 option (c): the run monitor's failure rows, newest first, read only; the judge filters by workflow.
        error_log = self.nodes["Read Monitor Error Log"]["parameters"]
        self.assertEqual(error_log, {"resource": "row", "operation": "get", "dataTableId": {
            "__rl": True, "value": "REPLACE_WITH_MONITOR_ERROR_LOG_TABLE_ID", "mode": "id"}, "returnAll": False,
            "limit": 250, "orderBy": True, "orderByColumn": "id", "orderByDirection": "DESC"})
        # #341 fix1 LATER (b): KIT-RETAG ERROR rows of xb_alert_email_log, newest first, read only.
        kit = self.nodes["Read Kit Re-tagger Errors"]["parameters"]
        self.assertEqual(kit, dict(failed, filters={"conditions": [
            {"keyName": "system", "condition": "eq", "keyValue": "KIT-RETAG"},
            {"keyName": "severity", "condition": "eq", "keyValue": "ERROR"}]}))
        # #355: XT-CODES ERROR rows of xb_alert_email_log, the same read for the XT trip discount codes.
        xt = self.nodes["Read XT Code Errors"]["parameters"]
        self.assertEqual(xt, dict(failed, filters={"conditions": [
            {"keyName": "system", "condition": "eq", "keyValue": "XT-CODES"},
            {"keyName": "severity", "condition": "eq", "keyValue": "ERROR"}]}))
        # #117 email tables E2: render_failed rows of xb_alert_email_log (every system: an email sent text-only).
        text_only = self.nodes["Read Text-Only Emails"]["parameters"]
        self.assertEqual(text_only, dict(failed, filters={"conditions": [
            {"keyName": "code", "condition": "eq", "keyValue": "render_failed"}]}))
        writes =[n["name"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.dataTable"
                  and n["parameters"]["operation"] != "get"]
        self.assertEqual(writes, ["Log Health Run"], "the alert log is only read")

    def test_sender_call_pins_health_and_never_retries(self):
        node = self.nodes["Send Health Email"]
        params = node["parameters"]
        self.assertEqual(params["workflowId"], {"__rl": True, "value": "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
                                                "mode": "id"})
        value = params["workflowInputs"]["value"]
        self.assertEqual((value["system"], value["key"]), ("HEALTH", "daily_health"))
        sender = load(SENDER)
        trigger = next(n for n in sender["nodes"] if n["type"] == "n8n-nodes-base.executeWorkflowTrigger")
        # Every sender input, the table-first `report` too (#117 email tables E2): the plan's report goes as it is;
        # the dead-man and broken-check plans have none, so they reach the sender as a lines-only request.
        self.assertEqual([(v["name"], v["type"]) for v in trigger["parameters"]["workflowInputs"]["values"]],
                         [(f["id"], f["type"]) for f in params["workflowInputs"]["schema"]])
        self.assertEqual(value["report"], "={{ $json.mail.report }}")
        self.assertEqual(set(value), {"system", "severity", "key", "short", "lines", "report"})
        for key in ("retryOnFail", "maxTries", "waitBetweenTries", "continueOnFail", "alwaysOutputData"):
            self.assertNotIn(key, node)
        self.assertIs(params["options"]["waitForSubWorkflow"], True)

    def test_email_only_no_telegram_node_credential_or_placeholder(self):
        # #288 T2 (owner 19 Nov 2026: email only). The repo-wide guard is tests/test_no_telegram_nodes.py.
        self.assertNotIn("n8n-nodes-base.telegram", {n["type"] for n in self.workflow["nodes"]})
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("telegramApi", text)
        self.assertNotIn("TELEGRAM", text)
        self.assertNotIn("chatId", text)
        self.assertEqual([n for n in self.nodes if "telegram" in n.lower()], [])

    def test_dead_man_runs_at_0815_sgt(self):
        rule = self.nodes["Dead-Man Check 08:15"]["parameters"]["rule"]["interval"]
        self.assertEqual(rule, [{"field": "days", "daysInterval": 1, "triggerAtHour": 8, "triggerAtMinute": 15}])

    def test_notes_and_readme(self):
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"]
                          if n["type"] == "n8n-nodes-base.stickyNote")
        self.assertIn("Required manual configuration", notes)
        for placeholder in sorted(set(re.findall(r"REPLACE_WITH_[A-Z_]+", WORKFLOW.read_text(encoding="utf-8")))):
            if placeholder.endswith("_WORKFLOW_ID") and placeholder != "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID":
                continue  # the WATCH IDs are covered by one line naming REPLACE_WITH_..._WORKFLOW_ID
            self.assertIn(placeholder, notes)
        self.assertIn("REPLACE_WITH_..._WORKFLOW_ID", notes)
        self.assertIn("Read Failed Alert Emails", notes)
        self.assertIn("Read Text-Only Emails", notes)
        self.assertIn("render_failed", notes)
        self.assertNotIn("Telegram check", notes)
        watcher = self.nodes["Who Watches The Watcher"]["parameters"]["content"]
        for phrase in ("Monday only", "retried once", "nothing arrives at all", "up to 7 days"):
            self.assertIn(phrase, watcher)
        # #340 G2 L8 (folded into #341 fix2): the runbook text of fix1 L2, L3 and the M5 rollout note.
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for phrase in ("**Link check (fix1 L2).**",
                       "the judge checks that the monitor has `errorWorkflow` = the error log's `WATCH` ID and "
                       "`saveDataErrorExecution` = `none`",
                       "FAIL `n8n workflows: EnergyGrid monitor is no longer linked to its error log; ask Claude to check`",
                       "so it cannot fire before M5",
                       "Fix: re-apply M4 (the monitor's two settings), then read back.",
                       "a count of **250 means 250 or more** (fix1 L3)",
                       "Read back that the live monitor already has the M4 settings, or the first check will FAIL "
                       "`error_log_unlinked`."):
            self.assertIn(phrase, runbook)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### xb_daily_health.workflow.json", readme)
        self.assertIn("[XB health]", readme)
        self.assertIn("daily_health_check.md", readme)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class ValidateTests(unittest.TestCase):
    def test_events_made_by_the_real_checker_are_accepted(self):
        events = [checker_event(), golden_inputs()]
        obs = healthy_obs()
        obs["tasks"] = None
        obs["drive_root_ok"] = False
        obs["stock_status"] = None
        events.append(checker_event(obs, pauses=[{"job": "arap_export", "until": "2026-11-20T18:00",
                                                 "reason_code": "vm_work"}]))
        obs = healthy_obs()
        obs["stock_status"]["finished_at"] = "2026-11-18T23:30:00+08:00"
        obs["arap_status"]["finished_at"] = "2026-11-18T23:01:00+08:00"
        events.append(checker_event(obs))
        self.assertEqual(events[-1]["notes"], ["vm_or_drive_down"])
        for event, out in zip(events, validate(*events)):
            self.assertIs(out["valid"], True, out)
            self.assertEqual(out["event"], event)

    def test_every_departure_from_the_contract_is_rejected(self):
        base = checker_event()

        def changed(mutate):
            event = json.loads(json.dumps(base))
            mutate(event)
            return event

        def job(event, name):
            return next(e for e in event["jobs"] if e["job"] == name)

        cases = {
            "HEALTH_BODY": [None, [], "text"],
            "HEALTH_KEYS": [changed(lambda e: e.update(host="EXAMPLE-PC")), changed(lambda e: e.pop("notes"))],
            "HEALTH_SCHEMA": [changed(lambda e: e.update(schema="xb.daily_health.v2"))],
            "HEALTH_DATE": [changed(lambda e: e.update(date="2026-02-30"))],
            "HEALTH_CHECKED_AT": [changed(lambda e: e.update(checked_at="2026-11-19T07:30:00+08:00")),
                                  changed(lambda e: e.update(checked_at="2026-11-18T07:30+08:00"))],
            "HEALTH_NOTES": [changed(lambda e: e.update(notes=["free text"])),
                             changed(lambda e: e.update(notes=["vm_or_drive_down", "vm_or_drive_down"]))],
            "HEALTH_JOBS": [changed(lambda e: e["jobs"].pop()), changed(lambda e: e.update(jobs={}))],
            "HEALTH_ENTRY_KEYS": [changed(lambda e: job(e, "checker").update(task_name="XB-DailyHealth")),
                                  changed(lambda e: job(e, "checker").pop("count"))],
            "HEALTH_JOB": [changed(lambda e: e["jobs"].reverse()),
                           changed(lambda e: e["jobs"][0].update(job="shopify_sync"))],
            "HEALTH_STATE": [changed(lambda e: job(e, "checker").update(state="ON"))],
            "HEALTH_FIGURES": [changed(lambda e: job(e, "checker").update(age_min=-1)),
                               changed(lambda e: job(e, "checker").update(exit=1.5)),
                               changed(lambda e: job(e, "checker").update(count="2")),
                               changed(lambda e: job(e, "checker").update(exit=2 ** 32)),
                               # G2 F3 (mutation M7): each upper bound, one past it.
                               changed(lambda e: job(e, "checker").update(count=10001)),
                               changed(lambda e: job(e, "checker").update(age_min=1000001))],
            "HEALTH_REASONS": [changed(lambda e: job(e, "checker").update(reasons=["free text note"],
                                                                           verdict="WARN", since="2026-11-19")),
                               changed(lambda e: job(e, "checker").update(reasons=["folder_missing"],
                                                                           verdict="FAIL", since="2026-11-19")),
                               changed(lambda e: job(e, "checker").update(reasons="previous_send_failed"))],
            "HEALTH_VERDICT": [changed(lambda e: job(e, "checker").update(verdict="WARN")),
                               changed(lambda e: job(e, "checker").update(reasons=["previous_send_failed"],
                                                                           verdict="FAIL", since="2026-11-19")),
                               changed(lambda e: job(e, "n8n_workflows").update(verdict="OK")),
                               changed(lambda e: job(e, "simba_intake").update(verdict="OK")),
                               changed(lambda e: job(e, "member_tags").update(reasons=["x"]))],
            "HEALTH_SINCE": [changed(lambda e: job(e, "checker").update(reasons=["previous_send_failed"],
                                                                         verdict="WARN", since=None)),
                             changed(lambda e: job(e, "checker").update(reasons=["previous_send_failed"],
                                                                         verdict="WARN", since="2026-11-20")),
                             changed(lambda e: job(e, "checker").update(since="2026-11-19"))],
            "HEALTH_PAUSE": [changed(lambda e: job(e, "checker").update(until="2026-11-20T18:00")),
                             changed(lambda e: job(e, "checker").update(state="paused", verdict="NA",
                                                                         until="2026-11-30T18:00",
                                                                         pause_reason="sitting")),
                             changed(lambda e: job(e, "checker").update(state="paused", verdict="NA",
                                                                         until="2026-11-19T07:00",
                                                                         pause_reason="sitting")),
                             changed(lambda e: job(e, "checker").update(state="paused", verdict="NA",
                                                                         until="2026-11-20T18:00",
                                                                         pause_reason="because"))],
        }
        flat = [(reason, body) for reason, bodies in cases.items() for body in bodies]
        for (reason, body), out in zip(flat, validate(*[b for _, b in flat])):
            with self.subTest(reason=reason, body=str(body)[:80]):
                self.assertEqual(out, {"valid": False, "reason": reason})
        # A replayed or delayed event is refused.
        (late,) = validate(base, now_ms=NOW_MS + 61 * 60 * 1000)
        self.assertEqual(late, {"valid": False, "reason": "HEALTH_STALE"})
        (results,) = run_cases([{"workflow": str(WORKFLOW), "node": VALIDATE, "now_ms": NOW_MS,
                                 "items": [{"body": base}, {"body": base}]}])
        self.assertEqual(results["out"][0]["json"], {"valid": False, "reason": "HEALTH_ITEM_COUNT"})


# The not-yet-proven list (#268): a check morning with three switched-on write tools, dated in November so the
# event's dates stay on or before its check day.
NOV_PROOF = {"member_core": {"switched_on": "2026-11-18T23:07", "proof_from": None},
             "xt_till": {"switched_on": "2026-11-18T22:27", "proof_from": "2026-11-18T22:28"}}


def nov_proof_status(**tools):
    base = {"member_core": {"actions": {"upgrade": ["2026-11-18T23:07"]}},
            "member_tags": {"actions": {"add": ["2026-11-10T10:0%d" % n for n in range(10)]}},
            "xt_till": {"actions": {"limit_lowered": ["2026-11-18T22:27"]}}}
    for tool, changes in tools.items():
        base[tool] = dict(base.get(tool, {}), **changes)
    return proof_status(written_at="2026-11-19T07:25:03+08:00", **base)


def proof_check_event(status, obs=None, **tools):
    obs = dict(obs or healthy_obs(), proof_status=status)
    merged = {tool: dict(NOV_PROOF.get(tool, {}), **tools.get(tool, {})) for tool in set(NOV_PROOF) | set(tools)}
    return health.judge(settings(proof=proof_raw(**merged)), obs, {}, NOW)


PROOF_LABEL = {"member_core": "Member core", "member_tags": "Member tags", "member_removals": "Member removals",
               "xt_till": "XT till limits"}


def proof_rows(plan):
    return [row for row in table_rows(plan) if row[0].startswith("Not yet proven: ")]


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class WriteProofEmailTests(unittest.TestCase):
    def test_events_with_the_list_are_accepted_as_made(self):
        events = [proof_check_event(nov_proof_status()), proof_check_event(None),
                  proof_check_event(nov_proof_status(member_core={"book": "test"})),
                  proof_check_event(nov_proof_status(member_core={"actions": {"upgrade": [
                      "2026-11-18T23:07", "2026-11-18T23:22", "2026-11-18T23:37"]}}))]
        self.assertEqual([len(e["proof"]) for e in events], [3, 4, 3, 2])
        for event, out in zip(events, validate(*events)):
            self.assertIs(out["valid"], True, out)
            self.assertEqual(out["event"], event)

    def test_an_unread_file_with_every_hand_check_done_still_sends(self):
        # G2 L1 (PR 536): every tool keeps at least one writes rule, so with every hand check done and the proof
        # file unreadable each listed tool still has a need, and the n8n workflow accepts the event.
        done = {"rules": [{"kinds": ["add"], "min": 1}, {"check": "tags_t4_normal_cap"},
                          {"check": "seven_clean_days"}],
                "checks_done": ["tags_t4_normal_cap", "seven_clean_days"]}
        for status in (None, dict(nov_proof_status(), schema="x")):
            event = proof_check_event(status, member_tags=done)
            entry = next(e for e in event["proof"] if e["tool"] == "member_tags")
            self.assertEqual(entry["needs"], [{"kinds": ["add"], "min": 1, "have": None}])
            (out,) = validate(event)
            self.assertIs(out["valid"], True, out)
            self.assertIs(judge_plan(event)["send"], True)
        with self.assertRaises(health.SettingsError) as caught:
            proof_check_event(None, member_tags={"rules": [{"check": "seven_clean_days"}],
                                                 "checks_done": ["seven_clean_days"]})
        self.assertEqual(caught.exception.code, "settings_proof_rule_invalid")

    def test_the_list_departs_from_the_contract_is_rejected(self):
        base = proof_check_event(nov_proof_status())

        def changed(mutate):
            event = json.loads(json.dumps(base))
            mutate(event)
            return event

        bad = [
            changed(lambda e: e.update(proof={})),
            changed(lambda e: e["proof"].append(dict(e["proof"][0]))),               # a tool twice
            changed(lambda e: e["proof"].reverse()),                                  # out of order
            changed(lambda e: e["proof"][0].update(tool="member_sync")),
            changed(lambda e: e["proof"][0].update(read="proven")),
            changed(lambda e: e["proof"][0].update(note="free text")),
            changed(lambda e: e["proof"][0].update(needs=[])),
            changed(lambda e: e["proof"][0]["needs"][0].update(have=3)),              # met: never listed
            changed(lambda e: e["proof"][0]["needs"][0].update(kinds=["add"])),       # not a core kind
            changed(lambda e: e["proof"][0]["needs"][0].update(min=21)),
            changed(lambda e: e["proof"][1]["needs"][0].update(check="Check T5 by hand")),
            changed(lambda e: e["proof"][1]["needs"][0].update(check="member_6590001234")),
            changed(lambda e: e["proof"][0].update(read="file_missing")),             # unread with a count and a last
            changed(lambda e: e["proof"][0].update(last_at="2026-11-20")),            # after the check day
            changed(lambda e: e["proof"][0].update(last_kind="add")),
            changed(lambda e: e["proof"][0].update(days=None)),
            changed(lambda e: e["proof"][0].update(since="18 Nov")),
        ]
        for body, out in zip(bad, validate(*bad)):
            with self.subTest(body=json.dumps(body.get("proof"))[:160]):
                self.assertEqual(out, {"valid": False, "reason": "HEALTH_PROOF"})

    def test_ok_weekday_with_the_list_is_sent_with_info_rows(self):
        plan = judge_plan(proof_check_event(nov_proof_status()))
        self.assertIs(plan["send"], True)
        self.assertEqual((plan["row"]["verdict"], plan["mail"]["severity"]), ("OK", "INFO"))
        report = plan["mail"]["report"]
        self.assertEqual(report["title"], "All 12 jobs OK, 3 write tools not yet proven, Thu 19 Nov")
        self.assertEqual(report["headline"], "All 12 watched jobs are OK. Not yet proven: Member core, Member tags, "
                                             "XT till limits.")
        self.assertNotIn("next", report)  # nothing for the owner to forward on an OK day
        rows = proof_rows(plan)
        self.assertEqual([row[:3] for row in rows], [["Not yet proven: Member core", "INFO", "18 Nov"],
                                                    ["Not yet proven: Member tags", "INFO", "10 Nov"],
                                                    ["Not yet proven: XT till limits", "INFO", "18 Nov"]])
        self.assertEqual(rows[0][3], "Still needs 3 real upgrades or extends (1 so far); last real write upgrade on "
                                     "18 Nov; day 1 since switch-on")
        self.assertEqual(job_lines(plan, "Not yet proven: Member tags"), [
            "- Not yet proven: Member tags | INFO | 10 Nov | Still needs the T4 normal cap step, the T5 segment size "
            "check, 1 real tag removal (0 so far); last real write tag add on 10 Nov; day 9 since switch-on"])
        self.assertEqual(rows[2][3], "Still needs 1 real lowered limit (0 so far); last real write lowered limit on "
                                     "18 Nov; day 1 since switch-on")
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        render_code, text, html = rendered(decided)
        self.assertEqual(render_code, None) if render_code is None else self.assertNotEqual(render_code, "render_failed")
        self.assertIn("Not yet proven: Member core", text)
        self.assertIn("Not yet proven: Member core", html)

    def test_every_kind_and_read_code_has_its_words(self):
        # A kind or read code without words would break the whole email (the broken-check FAIL instead).
        for tool, kinds in health.PROOF_KINDS.items():
            for kind in kinds:
                with self.subTest(tool=tool, kind=kind):
                    actions = {other: [] for other in kinds}
                    actions[kind] = ["2026-11-18T23:30"]
                    status = nov_proof_status(**{tool: {"write_switch": True, "actions": actions}})
                    event = proof_check_event(status, **{tool: {"switched_on": "2026-11-18T23:00",
                                                                "rules": [{"kinds": [kind], "min": 2}]}})
                    entry = next(e for e in event["proof"] if e["tool"] == tool)
                    self.assertEqual(entry["last_kind"], kind)
                    plan = judge_plan(event)
                    row = next(r for r in proof_rows(plan) if r[0].endswith(PROOF_LABEL[tool]))
                    self.assertIn("last real write ", row[3])
                    self.assertNotIn("undefined", row[3])
        base = nov_proof_status()
        for code in sorted(health.PROOF_READS):
            with self.subTest(code=code):
                if code in health.PROOF_FILE_READS:
                    continue
                if code == "test_book":
                    status = nov_proof_status(member_core={"book": "test"})
                else:
                    status = nov_proof_status(member_core=unread(base["tools"]["member_core"], code))
                row = proof_rows(judge_plan(proof_check_event(status)))[0]
                self.assertTrue(row[3].startswith("Can't read its proof: "), row)
                self.assertNotIn("undefined", row[3])
        for status, code in ((None, "file_missing"), (dict(base, written_at="2026-11-18T07:25:03+08:00"), "file_stale"),
                             (dict(base, schema="x"), "file_invalid")):
            row = proof_rows(judge_plan(proof_check_event(status)))[0]
            self.assertNotIn("undefined", row[3], code)

    def test_cant_read_never_says_proven(self):
        plan = judge_plan(proof_check_event(None))
        rows = proof_rows(plan)
        self.assertEqual(len(rows), 4)
        self.assertEqual(job_lines(plan, "Not yet proven: Member core"), [
            "- Not yet proven: Member core | INFO | 18 Nov | Can't read its proof: the proof file from the VM is "
            "missing; still needs 3 real upgrades or extends; day 1 since switch-on"])
        self.assertLessEqual(len(rows[0][3]), 120)
        self.assertEqual(rows[2][2], "-")  # removals: no switch-on date set
        self.assertIs(plan["send"], True)
        plan = judge_plan(proof_check_event(nov_proof_status(member_core={"book": "test"})))
        self.assertIn("its ledger is for the AutoCount test book", proof_rows(plan)[0][3])

    def test_the_list_sends_monday_to_friday_and_a_weekend_only_on_a_problem(self):
        # Owner INT-AUT268-006 (19 Dec 2026): while the list is not empty the email goes out Monday to Friday
        # (the Singapore day) even when all is OK; on Saturday and Sunday only on a problem (a WARN or FAIL, or
        # yesterday's email not sent). The rows ride on every email that is sent.
        def on_day(event, day):
            moved = json.loads(json.dumps(event).replace("2026-11-19", day))
            at = datetime.fromisoformat(day + "T07:30:00+08:00")
            return moved, int(at.timestamp() * 1000)

        thursday = proof_check_event(nov_proof_status())
        cases = {"2026-11-20": True, "2026-11-21": False, "2026-11-22": False, "2026-11-23": True,
                 "2026-11-24": True, "2026-11-25": True}
        for day, sends in cases.items():
            with self.subTest(day=day):
                event, now_ms = on_day(thursday, day)
                plan = judge_plan(event, now_ms=now_ms)
                self.assertEqual(plan["row"]["verdict"], "OK")
                self.assertIs(plan["send"], sends)
                self.assertEqual(len(proof_rows(plan)), 3)
        # An empty list keeps the old rule: Monday only.
        proven = nov_proof_status(member_core={"actions": {"upgrade": ["2026-11-18T23:07", "2026-11-18T23:22",
                                                                       "2026-11-18T23:37"]}})
        empty = proof_check_event(proven, member_tags={"checks_done": ["tags_t4_normal_cap", "tags_t5_segment_check"],
                                                       "rules": [{"kinds": ["add"], "min": 1},
                                                                 {"check": "tags_t4_normal_cap"},
                                                                 {"check": "tags_t5_segment_check"}]},
                                  xt_till={"proof_from": None})
        self.assertEqual(empty["proof"], [])
        for day, sends in (("2026-11-20", False), ("2026-11-21", False), ("2026-11-23", True)):
            with self.subTest(day=day, list="empty"):
                event, now_ms = on_day(empty, day)
                self.assertIs(judge_plan(event, now_ms=now_ms)["send"], sends)
        # A weekend problem day sends, with the rows after the problem rows.
        obs = healthy_obs()
        obs["drive_root_ok"] = False
        event, now_ms = on_day(proof_check_event(nov_proof_status(), obs=obs), "2026-11-21")
        plan = judge_plan(event, now_ms=now_ms)
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("FAIL", True))
        self.assertEqual(len(proof_rows(plan)), 3)
        # A weekend after a day whose email was not sent also sends.
        event, now_ms = on_day(thursday, "2026-11-22")
        runs = [{"date": "2026-11-21", "kind": "check", "verdict": "OK", "email": "send_failed", "fail_jobs": "",
                 "warn_jobs": ""}]
        plan = judge_plan(event, judge_reads(runs=runs), now_ms=now_ms)
        self.assertIs(plan["send"], True)
        # Can't-read rows alone are not a problem: an OK Sunday with every tool unread stays silent.
        event, now_ms = on_day(proof_check_event(None), "2026-11-22")
        plan = judge_plan(event, now_ms=now_ms)
        self.assertEqual((plan["row"]["verdict"], plan["send"], len(proof_rows(plan))), ("OK", False, 4))

    def test_a_proven_tool_leaves_and_an_empty_list_sends_nothing_on_an_ok_weekday(self):
        status = nov_proof_status(member_core={"actions": {"upgrade": ["2026-11-18T23:07", "2026-11-18T23:22",
                                                                       "2026-11-18T23:37"]}})
        plan = judge_plan(proof_check_event(status))
        self.assertEqual([row[0] for row in proof_rows(plan)], ["Not yet proven: Member tags",
                                                                "Not yet proven: XT till limits"])
        event = proof_check_event(status, member_tags={"checks_done": ["tags_t4_normal_cap", "tags_t5_segment_check"],
                                                       "rules": [{"kinds": ["add"], "min": 1},
                                                                 {"check": "tags_t4_normal_cap"},
                                                                 {"check": "tags_t5_segment_check"}]},
                                  xt_till={"proof_from": None})
        self.assertEqual(event["proof"], [])
        plan = judge_plan(event)
        self.assertEqual((proof_rows(plan), plan["send"]), ([], False))
        self.assertEqual(plan["mail"]["report"]["title"], "All 12 jobs OK, Thu 19 Nov")

    def test_problem_day_keeps_its_rows_first_and_the_list_after(self):
        obs = healthy_obs()
        obs["drive_root_ok"] = False
        plan = judge_plan(proof_check_event(nov_proof_status(), obs=obs))
        statuses = [row[1] for row in table_rows(plan)]
        self.assertEqual(statuses[0], "FAIL")
        self.assertEqual(statuses[-3:], ["INFO", "INFO", "INFO"])
        self.assertEqual(plan["mail"]["report"]["title"],
                         "1 of 12 jobs needs a look, 3 write tools not yet proven, Thu 19 Nov")
        self.assertEqual(plan["row"]["verdict"], "FAIL")
        self.assertEqual(plan["mail"]["report"]["next"], FORWARD)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class JudgeTests(unittest.TestCase):
    def test_golden_problem_day_email(self):
        plan = judge_plan(golden_inputs())
        self.assertIs(plan["send"], True)
        self.assertEqual(plan["row"], {"date": "2026-11-19", "kind": "check", "verdict": "FAIL", "watched": 12,
                                       "problems": 2, "fail_jobs": "ac2_stock_export", "warn_jobs": "drive_mirror"})
        # #117 email tables E2: the email is a table-first report; the sender accepts it as it is.
        self.assertEqual(plan["mail"]["report"], GOLDEN_REPORT)
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertEqual(checked["report"], GOLDEN_REPORT)
        self.assertEqual(decided["mail"]["subject"], GOLDEN_SUBJECT)
        # The text-only fallback (`text`) keeps every row (G2 L3).
        self.assertEqual(decided["mail"]["text"], GOLDEN_TEXT)
        self.assertRegex(decided["mail"]["text"], r"^[\x20-\x7E\n]+$")
        self.assertEqual(EMAIL_RE.findall(decided["mail"]["text"]), [])
        # The sender's own Render Email builds both parts from the report: no render_failed.
        code, text, html = rendered(decided)
        self.assertEqual(code, "")
        self.assertEqual(text, GOLDEN_REPORT_TEXT)
        for label in ("Job", "Status", "Since", "What is wrong", "10 other jobs", "Drive mirror", "X-BOUNDARIES"):
            self.assertIn(label, html)
        self.assertIn("<strong>Next:</strong> Forward this email to Claude.", html)
        self.assertNotIn("<script", html)

    def test_report_rows_and_fallback_lines_match_and_fit_the_contract(self):
        # G2 L3 (#117 E1): one `lines` entry per table row, in the same order, so a text-only email keeps them.
        obs = healthy_obs()
        obs["arap_status"]["alert_status"] = "send_failed"
        runs = [{"date": "2026-11-18", "kind": "check", "verdict": "WARN", "email": "send_failed", "fail_jobs": "",
                 "warn_jobs": ""}]
        workflows = [dict(w, active=False) if w["id"] == "wfStockAlert01" else w for w in WORKFLOWS_ALL]
        for plan in (judge_plan(golden_inputs()), judge_plan(checker_event(obs), judge_reads(workflows=workflows,
                                                                                         runs=runs))):
            rows = table_rows(plan)
            row_lines = [line for line in plan["mail"]["lines"] if ROW_RE.match(line)]
            self.assertEqual(plan["mail"]["lines"][0], "Job | Status | Since | What is wrong")
            self.assertEqual(len(row_lines), len(rows), plan["mail"]["lines"])
            for cells, line in zip(rows, row_lines):
                job, status, since, what = line[2:].split(" | ", 3)
                self.assertEqual([job, status, since], cells[:3])
                self.assertTrue(what.startswith(cells[3].rstrip(".")[:60]), (what, cells[3]))
            report = plan["mail"]["report"]
            self.assertEqual(report["sections"][0]["columns"], [
                {"label": "Job", "align": "left"}, {"label": "Status", "align": "left", "badge": True},
                {"label": "Since", "align": "right"}, {"label": "What is wrong", "align": "left"}])
            for cells in rows:
                for cell in cells:
                    self.assertLessEqual(len(cell), 120)
                    self.assertRegex(cell, r"^[\x20-\x7E]*$")
            self.assertEqual(plan["mail"]["lines"].count("Next: " + FORWARD), 1)
            self.assertEqual(report["next"], FORWARD)
            self.assertIs(through_sender(plan)[0]["valid"], True)
        # Rows: problems (FAIL first), the OK jobs in one row, then the INFO rows.
        self.assertEqual([cells[:3] for cells in rows], [
            ["n8n workflows", "FAIL", "19 Nov"], ["AR/AP alert route", "WARN", "19 Nov"], ["10 other jobs", "OK", "-"],
            ["Yesterday's email", "INFO", "-"]])

    def test_subject_carries_the_date_for_every_verdict(self):
        # G2 L1 (#117 E1): a report subject is made from the report title, so the title carries the date (the #288 rule:
        # a FAIL never hides in an old OK thread).
        problem = judge_plan(golden_inputs())
        obs = healthy_obs()
        obs["arap_status"]["alert_status"] = "send_failed"
        one = judge_plan(checker_event(obs))
        runs = [{"date": "2026-11-18", "kind": "check", "verdict": "OK", "email": "send_failed", "fail_jobs": "",
                 "warn_jobs": ""}]
        ok = judge_plan(checker_event(), judge_reads(runs=runs))
        cases = ((problem, "[ Daily Health ] 2 of 12 Jobs Need a Look, Thu 19 Nov", "FAIL", "ERROR"),
                 (one, "[ Daily Health ] 1 of 12 Jobs Needs a Look, Thu 19 Nov", "WARN", "WARN"),
                 (ok, "[ Daily Health ] All 12 Jobs OK, Thu 19 Nov", "OK", "INFO"))
        for plan, subject, status, severity in cases:
            with self.subTest(subject=subject):
                self.assertIs(plan["send"], True)
                self.assertEqual((plan["mail"]["report"]["status"], plan["mail"]["severity"]), (status, severity))
                self.assertEqual(plan["mail"]["report"]["period"], "Thu 19 Nov 2026, 07:30 SGT")
                checked, decided = through_sender(plan)
                self.assertIs(checked["valid"], True, checked)
                self.assertEqual(decided["mail"]["subject"], subject)
                # The short stays the closed `<VERDICT> <n> jobs <date>` the sender and the run log check.
                self.assertRegex(plan["mail"]["short"], r"^(OK|WARN|FAIL) [1-9][0-9]{0,2} jobs 2026-11-19$")
        self.assertNotIn("next", ok["mail"]["report"])
        self.assertNotIn("Next: " + FORWARD, ok["mail"]["lines"])

    def test_small_print_is_one_note_with_the_monday_rule(self):
        # G2 L2 (#117 E1): the sender adds one small-print line, so the report carries at most one note. It holds
        # the paused and not-watched jobs and the Monday rule; over 200 characters the names drop their detail,
        # then become counts, and the rule is always whole.
        plan = judge_plan(golden_inputs())
        self.assertEqual(plan["mail"]["report"]["notes"], [GOLDEN_NOTE])
        self.assertEqual([line for line in plan["mail"]["lines"] if line.startswith("Not watched")], NOT_LIVE_LINES)
        pauses = [{"job": "drive_mirror", "until": "2026-11-20T18:00", "reason_code": "sitting"}]
        (note,) = judge_plan(checker_event(pauses=pauses))["mail"]["report"]["notes"]
        # Ten jobs not live yet (#325 added four VM jobs and the n8n backup): the paused name stays, the others are counted.
        self.assertEqual(note, "Paused: Drive mirror. Not watched: 22 jobs. " + RULE)
        many = [{"job": job, "until": "2026-11-20T18:00", "reason_code": "maintenance"}
                for job in ("drive_mirror", "arap_export", "energygrid_retention", "ac2_sales_export")]
        plan = judge_plan(checker_event(pauses=many))
        (note,) = plan["mail"]["report"]["notes"]
        self.assertEqual(note, "Paused: AR/AP export, AC2 nightly sales export, EnergyGrid retention, Drive mirror. "
                               "Not watched: 22 jobs. " + RULE)
        more = many + [{"job": job, "until": "2026-11-20T18:00", "reason_code": "maintenance"}
                       for job in ("ac2_stock_export", "stock_alert_route", "arap_alert_route")]
        (counted,) = judge_plan(checker_event(pauses=more))["mail"]["report"]["notes"]
        self.assertEqual(counted, "Paused: 7 jobs. Not watched: 22 jobs. " + RULE)
        # The fallback lines keep the full detail, in watch order.
        self.assertIn("Paused: AR/AP export until 20 Nov 18:00 (maintenance); AC2 nightly sales export until 20 Nov "
                      "18:00 (maintenance); EnergyGrid retention until 20 Nov 18:00 (maintenance); Drive mirror until "
                      "20 Nov 18:00 (maintenance).", plan["mail"]["lines"])
        self.assertEqual(plan["mail"]["lines"][-1], RULE)
        for case in (golden_inputs(), checker_event(), checker_event(pauses=many), checker_event(pauses=more)):
            report = judge_plan(case)["mail"]["report"]
            self.assertEqual(len(report["notes"]), 1)
            self.assertLessEqual(len(report["notes"][0]), 200)
            self.assertTrue(report["notes"][0].endswith(RULE))

    def test_ok_weekday_sends_nothing_and_monday_sends_the_heartbeat(self):
        plan = judge_plan(checker_event(), judge_reads())
        self.assertIs(plan["send"], False)
        self.assertEqual(plan["mail"]["short"], "OK 12 jobs 2026-11-19")
        self.assertEqual(plan["row"]["verdict"], "OK")
        monday = datetime(2026, 11, 23, 7, 30, tzinfo=SGT)
        monday_ms = int(monday.timestamp() * 1000)
        obs = healthy_obs()
        for status in ("stock_status", "arap_status", "sales_status"):
            for key in ("started_at", "finished_at"):
                obs[status][key] = obs[status][key].replace("2026-11-19", "2026-11-23")
        obs["sales_manifest"]["as_of_local"] = obs["sales_manifest"]["as_of_local"].replace("2026-11-19", "2026-11-23")
        obs["stock_manifest"]["finished_at"] = obs["stock_status"]["finished_at"]
        obs["tasks"] = [dict(t, last_run=t["last_run"].replace("2026-11-18", "2026-11-22").replace("2026-11-19",
                        "2026-11-23").replace("2026-11-15", "2026-11-22")) for t in obs["tasks"]]
        event = health.judge(settings(), obs, {}, monday)
        runs = [{"date": "2026-11-%d" % d, "kind": "check", "verdict": "OK", "email": "not_due" if d != 20 else
                 "send_failed", "fail_jobs": "", "warn_jobs": ""} for d in (17, 18, 19, 20, 21, 22)]
        plan = judge_plan(event, judge_reads(runs=runs), now_ms=monday_ms)
        self.assertIs(plan["send"], True)
        self.assertEqual(plan["mail"]["severity"], "INFO")
        self.assertEqual(plan["mail"]["short"], "OK 12 jobs 2026-11-23")
        report = plan["mail"]["report"]
        self.assertEqual((report["title"], report["status"], report["headline"]),
                         ("All 12 jobs OK, Mon 23 Nov", "OK", "All 12 watched jobs are OK."))
        self.assertEqual([cells[:3] for cells in table_rows(plan)], [["12 jobs", "OK", "-"],
                                                                     ["Checks this week", "INFO", "-"]])
        self.assertEqual(job_lines(plan, "Checks this week"),
                         ["- Checks this week | INFO | - | 7 of 7 daily checks ran; 1 send failure(s)"])
        self.assertEqual([line for line in plan["mail"]["lines"] if line.startswith("Not watched")], NOT_LIVE_LINES)
        self.assertEqual(plan["mail"]["lines"][-1], RULE)
        checked, decided = through_sender(plan)
        self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] All 12 Jobs OK, Mon 23 Nov")
        self.assertEqual(rendered(decided)[0], "")
        # Two missed days: 5 of 7.
        plan = judge_plan(event, judge_reads(runs=[r for r in runs if r["date"] not in ("2026-11-18", "2026-11-21")]),
                          now_ms=monday_ms)
        self.assertEqual(job_lines(plan, "Checks this week"),
                         ["- Checks this week | INFO | - | 5 of 7 daily checks ran; 1 send failure(s)"])

    def test_member_sync_summary_is_no_longer_watched(self):
        # Owner, 6 Dec 2026: the member-sync daily summary is out of the health check. Neither the judge nor
        # the email reads or names it, and a MEMBER-SYNC daily_summary row (or its absence) changes nothing.
        text = json.dumps(load())
        for gone in ("member_sync_summary", "MEMBER_SYNC_SUMMARY", "Member sync daily summary", "Read Alert Log",
                     "daily_summary", "summary_missing", "summary_send_failed", "'log_read_failed'"):
            self.assertNotIn(gone, text, gone)
        plan = judge_plan(checker_event(), judge_reads())
        self.assertEqual((plan["row"]["verdict"], plan["row"]["fail_jobs"], plan["row"]["warn_jobs"]), ("OK", "", ""))
        # #325 row 3: "Member sync" is now the VM task's did-it-run job; the daily summary stays gone.
        self.assertNotIn("summary", "\n".join(plan["mail"]["lines"]))
        # The other n8n-judged jobs are still reported.
        workflows = [dict(w, active=False) if w["id"] == "wfStockAlert01" else w for w in WORKFLOWS_ALL]
        plan = judge_plan(checker_event(), judge_reads(workflows=workflows))
        self.assertEqual(plan["row"]["fail_jobs"], "n8n_workflows")
        self.assertTrue(job_lines(plan, "n8n workflows")[0].startswith("- n8n workflows | FAIL | 19 Nov | Inactive: "
                                                                       "stock alert"), plan["mail"]["lines"])
        self.assertNotIn("summary", json.dumps(plan["mail"]["report"]))
        # An event that still carries the job (a checker from before this change) is refused, not half-read.
        event = checker_event()
        event["jobs"].insert(0, {"job": "member_sync_summary", "state": "on", "verdict": "N8N", "reasons": [],
                                 "since": None, "until": None, "pause_reason": None, "age_min": None, "exit": None,
                                 "count": None})
        (out,) = validate(event)
        self.assertEqual(out, {"valid": False, "reason": "HEALTH_JOBS"})

    def test_n8n_workflow_rules(self):
        workflow = configured_path()
        event = checker_event()

        def n8n_line(**reads):
            plan = judge_plan(event, judge_reads(**reads), workflow=workflow)
            return plan, job_lines(plan, "n8n workflows")

        plan, lines = n8n_line()
        self.assertEqual((plan["row"]["verdict"], lines), ("OK", []))
        plan, lines = n8n_line(workflows=[{"id": "wfStockAlert01", "active": False}, {"id": "wfOpsEmail0001",
                                                                                      "active": True}])
        self.assertTrue(lines[0].startswith("- n8n workflows | FAIL | 19 Nov | Inactive: stock alert; not found: "
                                            "EnergyGrid run monitor, EnergyGrid monitor error log"), lines)
        # #288 option (c): the run monitor saves no failed executions, so saved error runs are not counted for
        # it (`errors: false`); its error workflow's rows in energygrid_monitor_error_log are.
        errors = [{"id": "e%d" % n, "workflowId": "wfEgMonitor001", "status": "error",
                   "startedAt": "2026-11-18T%02d:00:00.000Z" % n} for n in (1, 2, 3)]
        errors.append({"id": "other", "workflowId": "wfStockAlert01", "status": "error",
                       "startedAt": "2026-11-18T22:00:00.000Z"})
        plan, lines = n8n_line(error_runs=errors)
        self.assertEqual((plan["row"]["verdict"], lines), ("OK", []))

        def row(at, workflow_id="wfEgMonitor001", code="EG_MONITOR_SCHEMA"):
            return {"id": 1, "workflow_id": workflow_id, "execution_id": "4711", "failed_node": "Validate Both Streams "
                    "and Classify", "code": code, "mode": "webhook", "failed_at": at, "createdAt": at, "updatedAt": at}

        log = [row("2026-11-18T%02d:00:00.000Z" % n) for n in (1, 2)]
        log += [row("2026-11-18T03:05:00.000Z", code="EG_MONITOR_TRIGGER_FAILED"),
                row("2026-11-17T20:00:00.000Z"),  # older than 24 h before the 07:30 check
                # L1: the table is the monitor's alone, so every row in the window counts, whatever its workflow_id
                # (the reducer writes 'unknown' when the ID failed its shape check).
                row("2026-11-18T22:00:00.000Z", workflow_id="unknown"),
                row("2026-11-18T22:30:00.000Z", workflow_id="wfStockAlert01"),
                row("not a date")]
        plan, lines = n8n_line(error_log=log, error_runs=errors)
        self.assertTrue(lines[0].startswith("- n8n workflows | WARN | 19 Nov | 5 failed run(s) in the last 24 h"),
                        lines)
        self.assertEqual(plan["row"]["warn_jobs"], "n8n_workflows")
        self.assertNotIn("EG_MONITOR", json.dumps(plan["mail"]), "only a count reaches the email")
        plan, lines = n8n_line(error_log={"raw": [{"json": {"error": "table not found"}}]})
        self.assertTrue(lines[0].startswith("- n8n workflows | WARN | 19 Nov | The monitor error log could not be read"),
                        lines)
        # SIMBA keeps its failed executions (`errors: true`): those are still counted from the n8n API.
        simba = [{"id": "s1", "workflowId": "wfSimbaIntake1", "status": "error", "startedAt": "2026-11-18T22:00:00.000Z"}]
        plan = judge_plan(checker_event(expected=dict(json.loads((ROOT / "config" / "daily_health.example.json")
                                                             .read_text(encoding="utf-8"))["expected"],
                                                      simba_intake="on")),
                          judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfSimbaIntake1", "active": True}],
                                      error_runs=simba), workflow=workflow)
        line = job_lines(plan, "SIMBA intake")[0]
        self.assertTrue(line.startswith("- SIMBA intake | WARN | 19 Nov | 1 failed run(s) in the last 24 h"), line)
        plan, lines = n8n_line(workflows={"raw": [{"json": {"error": "401 unauthorized"}}]})
        self.assertIn("The n8n API could not be read", lines[0])
        # The unconfigured export says so instead of guessing.
        plan = judge_plan(event, workflow=str(WORKFLOW))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | WARN | 19 Nov | Some workflow IDs are not set in XB Daily Health"), line)
        self.assertNotIn("no longer linked", line)  # L2 is gated on the error log's WATCH ID being set
        # 250 rows (the read's limit) are shown as 250: the runbook says that means 250 or more (L3).
        many = [row("2026-11-18T%02d:%02d:00.000Z" % (n // 60, n % 60)) for n in range(250)]
        plan, lines = n8n_line(error_log=many)
        self.assertTrue(lines[0].startswith("- n8n workflows | WARN | 19 Nov | 250 failed run(s) in the last 24 h"), lines)

    def test_monitor_link_drift_is_an_error_once_the_error_log_is_bound(self):
        # G2 L2 (gap 3(c)): a re-import or an editor change can clear the monitor's errorWorkflow, or turn
        # failed-run saving back on; then failures leave no row and health would stay OK. The n8n API list
        # health already reads carries each workflow's settings, so the Judge checks them.
        event = checker_event()
        unlinked = ("- n8n workflows | FAIL | 19 Nov | EnergyGrid monitor is no longer linked to its error log; ask Claude "
                    "to check")

        def plan_for(settings, workflow=None, **reads):
            monitor = {"id": "wfEgMonitor001", "name": "fake", "active": True}
            if settings is not None:
                monitor["settings"] = settings
            workflows = WORKFLOWS_OK + [monitor, {"id": "wfEgErrorLog01", "name": "fake", "active": True}]
            return judge_plan(event, judge_reads(workflows=workflows, **reads), workflow=workflow or configured_path())

        plan = plan_for(MONITOR_LINKED)
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        drifts = {
            "errorWorkflow cleared": {k: v for k, v in MONITOR_LINKED.items() if k != "errorWorkflow"},
            "errorWorkflow elsewhere": dict(MONITOR_LINKED, errorWorkflow="wfSomethingEl1"),
            "failed runs saved again": dict(MONITOR_LINKED, saveDataErrorExecution="all"),
            "save setting cleared (n8n default all)": {k: v for k, v in MONITOR_LINKED.items()
                                                       if k != "saveDataErrorExecution"},
            "no settings at all": None,
            "settings not an object": "x",
        }
        for name, settings in drifts.items():
            with self.subTest(name):
                plan = plan_for(settings)
                lines = job_lines(plan, "n8n workflows")
                self.assertEqual((plan["row"]["verdict"], plan["row"]["fail_jobs"], plan["send"]),
                                 ("FAIL", "n8n_workflows", True))
                self.assertEqual(lines, [unlinked])
                self.assertEqual(plan["mail"]["severity"], "ERROR")
                self.assertIs(through_sender(plan)[0]["valid"], True)
        # Gated: nothing fires while the error log's WATCH ID is '' or still its placeholder (before M5) ...
        for value in ("", "REPLACE_WITH_ENERGYGRID_MONITOR_ERROR_LOG_WORKFLOW_ID"):
            with self.subTest(error_log_id=value):
                path = configured_workflow(dict(CONFIGURED, REPLACE_WITH_ENERGYGRID_MONITOR_ERROR_LOG_WORKFLOW_ID=value))
                self.addCleanup(Path(path).unlink, missing_ok=True)
                plan = plan_for(None, workflow=path)
                self.assertNotIn("no longer linked", json.dumps(plan["mail"]))
                self.assertNotIn("n8n_workflows", plan["row"]["fail_jobs"])
        # ... nor when the monitor itself is missing (that is workflow_missing) or the API failed.
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_OK + [{"id": "wfEgErrorLog01", "active": True}]))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Not found: EnergyGrid run monitor"), line)
        self.assertNotIn("no longer linked", line)
        plan = judge_plan(event, judge_reads(workflows={"raw": [{"json": {"error": "401"}}]}))
        self.assertNotIn("no longer linked", json.dumps(plan["mail"]))

    def test_kit_retagger_watch_waits_for_its_id_then_watches_it(self):
        # #341 fix1 LATER (a): the entry ships as a placeholder that is skipped, not reported, until the owner
        # binds it at the kits live step; then it is watched like any other workflow.
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        self.assertIn("{ id: 'REPLACE_WITH_KIT_RETAGGER_WORKFLOW_ID', label: 'kit re-tagger', errors: false, "
                      "bind_later: true },", code)
        self.assertNotIn("REPLACE_WITH_KIT_RETAGGER_WORKFLOW_ID", CONFIGURED)
        event = checker_event()
        plan = judge_plan(event)  # every other ID set, the kit re-tagger still its placeholder
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        path = configured_workflow(dict(CONFIGURED, REPLACE_WITH_KIT_RETAGGER_WORKFLOW_ID="wfKitRetag0001"))
        self.addCleanup(Path(path).unlink, missing_ok=True)
        plan = judge_plan(event, workflow=path)
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Not found: kit re-tagger"), line)
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfKitRetag0001", "active": False}]),
                          workflow=path)
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Inactive: kit re-tagger"), line)
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfKitRetag0001", "active": True}]),
                          workflow=path)
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        # bind_later covers the placeholder only: any other entry left as a placeholder still says not_configured.
        path = configured_workflow(dict(CONFIGURED, REPLACE_WITH_STOCK_ALERT_WORKFLOW_ID="REPLACE_WITH_STOCK_ALERT_WORKFLOW_ID"))
        self.addCleanup(Path(path).unlink, missing_ok=True)
        line = job_lines(judge_plan(event, workflow=path), "n8n workflows")[0]
        self.assertIn("Some workflow IDs are not set in XB Daily Health", line)

    def test_kit_retagger_error_alerts_are_counted_as_a_warn(self):
        # #341 fix1 LATER (b): each kit re-tagger error path sends exactly one KIT-RETAG ERROR alert; the rows of
        # the 24 h before the check are counted under the n8n workflows job, as a WARN, never named.
        def row(at, system="KIT-RETAG", severity="ERROR", outcome="sent"):
            return {"system": system, "key": "could_not_sign_in", "severity": severity, "outcome": outcome,
                    "code": "", "folded_count": 0, "sent_at": at}

        rows = [row("2026-11-18T23:00:00.000Z"),                       # 07:00 SGT today: counted
                row("2026-11-18T00:00:00.000Z", outcome="send_failed"),  # an error that could not be mailed: counted
                row("2026-11-17T23:29:00.000Z"),                       # 24 h 1 min before: not counted
                row("2026-11-18T22:00:00.000Z", severity="WARN"),      # not an error
                row("2026-11-18T22:00:00.000Z", system="AC2-STOCK"),   # not the kit re-tagger
                row("not a date")]
        plan = judge_plan(checker_event(), judge_reads(kit_errors=rows))
        self.assertEqual((plan["row"]["verdict"], plan["row"]["warn_jobs"], plan["send"]), ("WARN", "n8n_workflows", True))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | WARN | 19 Nov | 2 kit re-tagger error alert(s) in the last "
                                        "24 h (see xb_alert_email_log)"), line)
        self.assertNotIn("could_not_sign_in", json.dumps(plan["mail"]), "only a count reaches the email")
        self.assertIs(through_sender(plan)[0]["valid"], True)
        # Nothing in the window: OK; an unreadable log: the alert-log WARN, never a silent OK, and only once.
        plan = judge_plan(checker_event(), judge_reads(kit_errors=[row("2026-11-17T20:00:00.000Z")]))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        broken = {"raw": [{"json": {"error": "Data table not found"}}]}
        plan = judge_plan(checker_event(), judge_reads(kit_errors=broken))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | WARN | 19 Nov | The alert email log could not be read"), line)
        plan = judge_plan(checker_event(), judge_reads(kit_errors=broken, failed_alerts=broken))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertEqual(line.lower().count("the alert email log could not be read"), 1, line)
        self.assertNotIn("more)", line)
        # Only under n8n_workflows: with that job off, kit errors change nothing.
        expected = dict(json.loads((ROOT / "config" / "daily_health.example.json").read_text(encoding="utf-8"))
                        ["expected"], n8n_workflows="off")
        plan = judge_plan(checker_event(expected=expected), judge_reads(kit_errors=rows))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))

    def test_xt_codes_watch_waits_for_its_id_then_watches_it(self):
        # #355: like the kit re-tagger, the XT trip discount codes entry ships as a skipped placeholder until the
        # owner binds it at that workflow's activation step; then an inactive or missing workflow is a FAIL.
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        self.assertIn("{ id: 'REPLACE_WITH_XT_CODES_WORKFLOW_ID', label: 'XT trip codes', errors: false, "
                      "bind_later: true },", code)
        self.assertNotIn("REPLACE_WITH_XT_CODES_WORKFLOW_ID", CONFIGURED)
        event = checker_event()
        plan = judge_plan(event)
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        path = configured_workflow(dict(CONFIGURED, REPLACE_WITH_XT_CODES_WORKFLOW_ID="wfXtCodes00001"))
        self.addCleanup(Path(path).unlink, missing_ok=True)
        line = job_lines(judge_plan(event, workflow=path), "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Not found: XT trip codes"), line)
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfXtCodes00001", "active": False}]),
                          workflow=path)
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Inactive: XT trip codes"), line)
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfXtCodes00001", "active": True}]),
                          workflow=path)
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))

    def test_town_council_watch_waits_for_its_id_then_counts_its_failed_runs(self):
        # #117 A1: the Town Council notice intake keeps its failed executions (a Gmail trigger that cannot poll,
        # an alert that could not be sent), so its entry has `errors: true`. It ships as a skipped placeholder
        # until the owner binds it after activation; then failed runs are a WARN and inactive or missing a FAIL.
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        self.assertIn("{ id: 'REPLACE_WITH_TC_NOTICE_WORKFLOW_ID', label: 'Town Council notices', errors: true, "
                      "bind_later: true },", code)
        self.assertNotIn("REPLACE_WITH_TC_NOTICE_WORKFLOW_ID", CONFIGURED)
        event = checker_event()
        runs = [{"id": "t%d" % n, "workflowId": "wfTcNotice0001", "status": "error",
                 "startedAt": "2026-11-18T%02d:00:00.000Z" % n} for n in (20, 21)]
        # Unbound: skipped, so its runs are not counted and no not_configured WARN appears.
        plan = judge_plan(event, judge_reads(error_runs=runs))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        path = configured_workflow(dict(CONFIGURED, REPLACE_WITH_TC_NOTICE_WORKFLOW_ID="wfTcNotice0001"))
        self.addCleanup(Path(path).unlink, missing_ok=True)
        line = job_lines(judge_plan(event, workflow=path), "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Not found: Town Council notices"), line)
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfTcNotice0001", "active": False}]),
                          workflow=path)
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Inactive: Town Council notices"), line)
        active = WORKFLOWS_ALL + [{"id": "wfTcNotice0001", "active": True}]
        plan = judge_plan(event, judge_reads(workflows=active), workflow=path)
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        plan = judge_plan(event, judge_reads(workflows=active, error_runs=runs), workflow=path)
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | WARN | 19 Nov | 2 failed run(s) in the last 24 h"), line)
        self.assertIs(through_sender(plan)[0]["valid"], True)

    def test_consignment_check_watch_waits_for_its_id_then_counts_its_failed_runs(self):
        # #117 G1-T: the consignment invoice check keeps its failed executions (a run fails after a Gmail label
        # or trial copy problem too), so its entry has `errors: true`. It ships as a skipped placeholder until
        # the owner binds it after activation; then failed runs are a WARN and inactive or missing a FAIL.
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        self.assertEqual(1, code.count("{ id: 'REPLACE_WITH_CONSIGN_CHECK_WORKFLOW_ID', label: 'consignment invoice "
                                       "check', errors: true, bind_later: true },"))
        self.assertNotIn("REPLACE_WITH_CONSIGN_CHECK_WORKFLOW_ID", CONFIGURED)
        event = checker_event()
        runs = [{"id": "c%d" % n, "workflowId": "wfConsignChk01", "status": "error",
                 "startedAt": "2026-11-18T%02d:00:00.000Z" % n} for n in (20, 21, 22)]
        plan = judge_plan(event, judge_reads(error_runs=runs))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        path = configured_workflow(dict(CONFIGURED, REPLACE_WITH_CONSIGN_CHECK_WORKFLOW_ID="wfConsignChk01"))
        self.addCleanup(Path(path).unlink, missing_ok=True)
        line = job_lines(judge_plan(event, workflow=path), "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Not found: consignment invoice check"), line)
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfConsignChk01", "active": False}]),
                          workflow=path)
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | FAIL | 19 Nov | Inactive: consignment invoice check"), line)
        active = WORKFLOWS_ALL + [{"id": "wfConsignChk01", "active": True}]
        self.assertEqual(("OK", False), (lambda p: (p["row"]["verdict"], p["send"]))(
            judge_plan(event, judge_reads(workflows=active), workflow=path)))
        plan = judge_plan(event, judge_reads(workflows=active, error_runs=runs), workflow=path)
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | WARN | 19 Nov | 3 failed run(s) in the last 24 h"), line)
        self.assertIs(through_sender(plan)[0]["valid"], True)
        setup = next(n for n in load()["nodes"] if n["name"] == "Setup")["parameters"]["content"]
        self.assertIn("`consignment invoice check`", setup)

    def test_xt_code_error_alerts_are_counted_as_a_warn(self):
        # #355: XT trip discount codes emails each problem key at most once a day (one XT-CODES ERROR alert); the rows of
        # the 24 h before the check are counted under the n8n workflows job, as a WARN, never named.
        def row(at, system="XT-CODES", severity="ERROR", outcome="sent"):
            return {"system": system, "key": "lookup_failed", "severity": severity, "outcome": outcome,
                    "code": "", "folded_count": 0, "sent_at": at}

        rows = [row("2026-11-18T23:00:00.000Z"),
                row("2026-11-18T00:00:00.000Z", outcome="send_failed"),
                row("2026-11-17T23:29:00.000Z"),
                row("2026-11-18T22:00:00.000Z", severity="WARN"),
                row("2026-11-18T22:00:00.000Z", system="KIT-RETAG"),
                row("not a date")]
        plan = judge_plan(checker_event(), judge_reads(xt_errors=rows))
        self.assertEqual((plan["row"]["verdict"], plan["row"]["warn_jobs"], plan["send"]), ("WARN", "n8n_workflows", True))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | WARN | 19 Nov | 2 XT trip code error alert(s) in the last "
                                        "24 h (see xb_alert_email_log)"), line)
        self.assertNotIn("lookup_failed", json.dumps(plan["mail"]), "only a count reaches the email")
        self.assertIs(through_sender(plan)[0]["valid"], True)
        # Both kinds at once: one line, both counts, kit first.
        kit = [dict(r, system="KIT-RETAG") for r in rows[:2]]
        plan = judge_plan(checker_event(), judge_reads(kit_errors=kit, xt_errors=rows))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertIn("2 kit re-tagger error alert(s) in the last 24 h (see xb_alert_email_log); 2 XT trip code error "
                      "alert(s)", line)
        plan = judge_plan(checker_event(), judge_reads(xt_errors=[row("2026-11-17T20:00:00.000Z")]))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        broken = {"raw": [{"json": {"error": "Data table not found"}}]}
        plan = judge_plan(checker_event(), judge_reads(xt_errors=broken, kit_errors=broken, failed_alerts=broken))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertEqual(line.lower().count("the alert email log could not be read"), 1, line)
        plan = judge_plan(checker_event(), judge_reads(xt_errors=broken))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | WARN | 19 Nov | The alert email log could not be read"), line)

    def test_the_website_checks_say_when_their_last_run_is_old_or_did_not_check(self):
        """#325 row 49. NOW is 19 Nov 07:30 Singapore time; the check runs every hour."""
        expected = dict(settings()["expected"], website_checks="on")
        live = WORKFLOWS_ALL + [{"id": "wfWebsiteChk01", "name": "fake", "active": True}]

        def run(ran_at, result="ok", code=""):
            return [{"id": 9, "check_name": "no_stock", "ran_at": ran_at, "day": "2026-11-19", "result": result,
                     "found": 0, "looked_at": 3, "code": code, "emailed": False}]

        fresh = "2026-11-18T23:20:00.000Z"
        echoed = [{"system": "FAKE", "code": "render_failed", "sent_at": fresh}]  # a failed read hands its input on
        for name, website, workflows, wrong in [
                ("ok", run(fresh), live, None),
                ("found something", run(fresh, "found"), live, None),
                ("three hours old", run("2026-11-18T20:30:00.000Z"), live, None),
                ("older", run("2026-11-18T19:20:00.000Z"), live, "WARN | 19 Nov | Orders without stock: no new run for 4 h (last 03:20)"),
                ("never", [{}], live, "WARN | 19 Nov | Orders without stock: no run found"),
                ("did not run", run(fresh, "did_not_run", "shop_busy"), live,
                 "WARN | 19 Nov | The last run could not check orders without stock (shop_busy)"),
                ("strange words", run(fresh, "fine", "A b"), live,
                 "WARN | 19 Nov | The last run could not check orders without stock (unknown)"),
                ("unreadable", {"raw": [{"json": {"error": "Data table not found"}}]}, live,
                 "WARN | 19 Nov | The list of its runs in n8n could not be read"),
                ("input handed on", echoed, live, "WARN | 19 Nov | The list of its runs in n8n could not be read"),
                ("no time", run("soon"), live, "WARN | 19 Nov | The list of its runs in n8n could not be read"),
                ("switched off", run(fresh), WORKFLOWS_ALL + [dict(live[-1], active=False)],
                 "FAIL | 19 Nov | Inactive: website checks"),
        ]:
            with self.subTest(name):
                event = checker_event(expected=expected)
                self.assertEqual(next(e for e in event["jobs"] if e["job"] == "website_checks")["verdict"], "N8N")
                plan = judge_plan(event, judge_reads(workflows=workflows, website=website))
                self.assertEqual(job_lines(plan, "Website checks"), [] if wrong is None else ["- Website checks | " + wrong])
                self.assertEqual(plan["row"]["verdict"], "OK" if wrong is None else wrong[:4])
                if wrong:
                    self.assertIs(through_sender(plan)[0]["valid"], True)
        # Not switched on yet: an unreadable or empty table changes nothing.
        for website in ([{}], {"raw": [{"json": {"error": "x"}}]}):
            plan = judge_plan(checker_event(), judge_reads(website=website))
            self.assertEqual((plan["row"]["verdict"], job_lines(plan, "Website checks")), ("OK", []))

    def test_every_website_check_counts_once_its_workflow_is_bound(self):
        """#325 row 49, PR 2: the order and checkout checks have their own workflow, which goes live on its own day."""
        event = checker_event(expected=dict(settings()["expected"], website_checks="on"))
        first, second = "wfWebsiteChk01", "wfWebsiteChk02"
        live = WORKFLOWS_ALL + [{"id": name, "name": "fake", "active": True} for name in (first, second)]
        bound = configured_workflow({**CONFIGURED, "REPLACE_WITH_ORDERS_CHECKOUTS_WORKFLOW_ID": second})
        self.addCleanup(lambda: Path(bound).unlink(missing_ok=True))
        fresh, old = "2026-11-18T23:20:00.000Z", "2026-11-18T19:20:00.000Z"

        def rows(**checks):
            return [{"id": 9 - i, "check_name": name, "ran_at": ran_at, "day": "2026-11-19", "result": result, "found": 0,
                     "looked_at": 3, "code": code, "emailed": False} for i, (name, (ran_at, result, code)) in enumerate(checks.items())]

        good = (fresh, "ok", "")
        for name, website, workflows, wrong in [
                ("all good", rows(no_stock=good, high_risk=good, checkouts=(fresh, "found", "")), live, None),
                ("one switched off on purpose", rows(no_stock=good, high_risk=good, checkouts=(fresh, "off", "")), live, None),
                ("one did not run", rows(no_stock=good, high_risk=good, checkouts=(fresh, "did_not_run", "no_visitors")), live,
                 "WARN | 19 Nov | The last run could not check checkouts (no_visitors)"),
                ("an older good row does not help", rows(no_stock=good, high_risk=(fresh, "did_not_run", "shop_busy"), checkouts=good) + rows(high_risk=good), live,
                 "WARN | 19 Nov | The last run could not check high-risk orders (shop_busy)"),
                ("only the first runs", rows(no_stock=good), live, "WARN | 19 Nov | High-risk orders: no run found; checkouts: no run found"),
                ("only the second runs", rows(high_risk=good, checkouts=good, no_stock=(old, "ok", "")), live,
                 "WARN | 19 Nov | Orders without stock: no new run for 4 h (last 03:20)"),
                ("the second is switched off", rows(no_stock=good, high_risk=good, checkouts=good), live[:-1] + [dict(live[-1], active=False)],
                 "FAIL | 19 Nov | Inactive: order and checkout checks")]:
            with self.subTest(name):
                plan = judge_plan(event, judge_reads(workflows=workflows, website=website), workflow=bound)
                self.assertEqual(job_lines(plan, "Website checks"), [] if wrong is None else ["- Website checks | " + wrong])
        # Until the second workflow is bound, its rows and its absence change nothing.
        for website in (rows(no_stock=good), rows(no_stock=good, high_risk=(fresh, "did_not_run", "shop_busy"))):
            plan = judge_plan(event, judge_reads(workflows=live, website=website))
            self.assertEqual((plan["row"]["verdict"], job_lines(plan, "Website checks")), ("OK", []))

    def test_a_website_check_that_runs_once_a_day_is_judged_by_its_last_start(self):
        """#268 row 171: the price check starts at 07:10. One morning without a run shows the same day at 07:30, and a check that is
        switched off shows too. Here the ID of the check for orders without stock is blank, which the row says each morning (row 183)."""
        third = "wfWebsiteChk03"
        expected = dict(settings()["expected"], website_checks="on")
        live = WORKFLOWS_ALL + [{"id": third, "name": "fake", "active": True}]
        prices_id = {"REPLACE_WITH_PRODUCT_PRICES_WORKFLOW_ID": third}
        alone = configured_workflow({**CONFIGURED, **prices_id, "REPLACE_WITH_WEBSITE_CHECKS_WORKFLOW_ID": ""})
        both = configured_workflow({**CONFIGURED, **prices_id})
        nothing = configured_workflow({**CONFIGURED, "REPLACE_WITH_WEBSITE_CHECKS_WORKFLOW_ID": ""})
        for path in (alone, both, nothing):
            self.addCleanup(lambda path=path: Path(path).unlink(missing_ok=True))

        def row(ran_at, result="ok", code="", check="small_markdowns"):
            return {"id": 9, "check_name": check, "ran_at": ran_at, "day": "2026-11-19", "result": result, "found": 0, "looked_at": 3,
                    "code": code, "emailed": False, "told": ""}

        def line(website, workflows=live, workflow=alone, now="07:30"):
            clock = "2026-11-19T%s+08:00" % now
            now_ms = int(datetime.fromisoformat(clock).timestamp() * 1000)
            event = dict(checker_event(expected=expected), checked_at=clock)
            plan = judge_plan(event, judge_reads(workflows=workflows, website=website), workflow=workflow, now_ms=now_ms)
            return job_lines(plan, "Website checks")

        today, yesterday = "2026-11-18T23:10:00.400Z", "2026-11-17T23:10:00.400Z"
        stale = "- Website checks | WARN | 19 Nov | Small markdowns: no new run for %s (last %s)"
        fine = "- Website checks | WARN | 19 Nov | " + BLANK_ID.capitalize().replace("workflow id", "workflow ID")  # nothing else is wrong
        for name, website, wrong in [
                ("this morning", [row(today)], None),
                ("found something", [row(today, "found")], None),
                ("this morning was left out", [row(yesterday)], stale % ("24 h", "18 Nov 07:10")),
                ("this morning was left out, after a run by hand yesterday", [row("2026-11-18T09:00:00.000Z")], stale % ("15 h", "18 Nov 17:00")),
                ("by hand this morning, a little late", [row("2026-11-18T23:25:00.000Z")], None),
                ("two mornings", [row("2026-11-16T23:10:00.000Z")], stale % ("2 days", "17 Nov 07:10")),
                ("never, or pushed out of the list by the hourly checks", [row(today, check="no_stock")], "- Website checks | WARN | 19 Nov | Small markdowns: no run found"),
                ("could not check", [row(today, "did_not_run", "shop_busy"), row(yesterday)],
                 "- Website checks | WARN | 19 Nov | The last run could not check small markdowns (shop_busy)"),
                ("list unreadable", {"raw": [{"json": {"error": "x"}}]}, "- Website checks | WARN | 19 Nov | The list of its runs in n8n could not be read")]:
            with self.subTest(name):
                self.assertEqual(line(website), [fine if wrong is None else wrong + "; " + BLANK_ID])
        with self.subTest("switched off"):
            self.assertEqual(line([row(today)], workflows=live[:-1] + [dict(live[-1], active=False)]), ["- Website checks | FAIL | 19 Nov | Inactive: product price check; " + BLANK_ID])
        with self.subTest("the health check at another hour"):
            # Until the run of today had time to write its row, the one of yesterday counts.
            for now, ran_at, right in (("07:12", yesterday, True), ("07:24", yesterday, True), ("07:25", yesterday, False), ("06:00", yesterday, True),
                                       ("06:00", "2026-11-16T23:10:00Z", False), ("20:00", today, True), ("20:00", yesterday, False)):
                self.assertEqual(line([row(ran_at)], now=now) == [fine], right, (now, ran_at))
        with self.subTest("an hourly check keeps its three hours"):
            self.assertEqual(line([row(today), row(yesterday, check="no_stock")], workflows=live + [{"id": "wfWebsiteChk01", "name": "fake", "active": True}], workflow=both),
                             ["- Website checks | WARN | 19 Nov | Orders without stock: no new run for 24 h (last 18 Nov 07:10)"])
        with self.subTest("before its live step"):
            self.assertEqual(line([row(today, check="no_stock")], workflows=WORKFLOWS_ALL + [{"id": "wfWebsiteChk01", "name": "fake", "active": True}], workflow=None), [])
        with self.subTest("switched on in the settings, and no workflow named"):
            self.assertEqual(line([row(today)], workflow=nothing), ["- Website checks | WARN | 19 Nov | Some workflow IDs are not set in XB Daily Health; " + BLANK_ID])

    def test_a_website_check_with_a_blank_id_is_named_and_never_fine(self):
        """#268 row 183: a blank ID is left out of what is judged, so a forgotten one must be named every morning."""
        event = checker_event(expected=dict(settings()["expected"], website_checks="on"))
        names = {"REPLACE_WITH_WEBSITE_CHECKS_WORKFLOW_ID": ("wfWebsiteChk01", ["no_stock"], "orders without stock"),
                 "REPLACE_WITH_ORDERS_CHECKOUTS_WORKFLOW_ID": ("wfWebsiteChk02", ["high_risk", "checkouts"], "high-risk orders, checkouts"),
                 "REPLACE_WITH_SITE_UP_WORKFLOW_ID": ("wfWebsiteChk03", ["site_up"], "whether the website is up"),
                 "REPLACE_WITH_PRODUCT_PRICES_WORKFLOW_ID": ("wfWebsiteChk04", ["small_markdowns"], "small markdowns")}
        live = WORKFLOWS_ALL + [{"id": one, "name": "fake", "active": True} for one, _, _ in names.values()]
        fresh = {"id": 9, "ran_at": "2026-11-18T23:20:00.000Z", "day": "2026-11-19", "result": "ok", "found": 0, "looked_at": 3, "code": "", "emailed": False}
        stopped = {**fresh, "ran_at": "2026-11-16T22:20:00.000Z"}

        def lines(blank, website, workflows=live):
            path = configured_workflow({**CONFIGURED, **{key: "" if key in blank else one for key, (one, _, _) in names.items()}})
            self.addCleanup(lambda: Path(path).unlink(missing_ok=True))
            plan = judge_plan(event, judge_reads(workflows=workflows, website=website), workflow=path)
            self.assertIs(through_sender(plan)[0]["valid"], True)
            return plan, job_lines(plan, "Website checks")

        good = [{**fresh, "check_name": check} for _, checks, _ in names.values() for check in checks]
        plan, said = lines((), good)
        self.assertEqual((plan["row"]["verdict"], said), ("OK", []))
        for key, (_, checks, words) in names.items():
            with self.subTest(blank=words):
                plan, said = lines((key,), [{**row, **(stopped if row["check_name"] in checks else {}), "check_name": row["check_name"]} for row in good])
                self.assertEqual((plan["send"], said), (True, ["- Website checks | WARN | 19 Nov | " + BLANK_ID.replace("orders without stock", words).replace("not", "Not", 1)]))
        three = [key for key in names if "PRICES" not in key]
        _, said = lines(three, good)
        self.assertEqual(said, ["- Website checks | WARN | 19 Nov | Not watched, its workflow ID is blank: orders without stock, high-risk orders, checkouts, whether the website is up"])
        # Beside another fault, and when the list of runs cannot be read.
        _, said = lines(three[:1], [row for row in good if row["check_name"] != "site_up"])
        self.assertEqual(said, ["- Website checks | WARN | 19 Nov | Whether the website is up: no run found; " + BLANK_ID])
        _, said = lines(three[:1], {"raw": [{"json": {"error": "x"}}]})
        self.assertEqual(said, ["- Website checks | WARN | 19 Nov | The list of its runs in n8n could not be read; " + BLANK_ID])

    def test_a_website_check_that_waits_for_its_own_live_step_says_nothing(self):
        """#268 row 188: the price check goes live before the check for orders without stock. While that one still has its placeholder it is
        off on purpose, so a good morning is OK, and a warning is about the check that stopped. All four checks are treated alike."""
        event = checker_event(expected=dict(settings()["expected"], website_checks="on"))
        names = {"REPLACE_WITH_WEBSITE_CHECKS_WORKFLOW_ID": ["no_stock"], "REPLACE_WITH_ORDERS_CHECKOUTS_WORKFLOW_ID": ["high_risk", "checkouts"],
                 "REPLACE_WITH_SITE_UP_WORKFLOW_ID": ["site_up"], "REPLACE_WITH_PRODUCT_PRICES_WORKFLOW_ID": ["small_markdowns"]}
        fresh = {"id": 9, "ran_at": "2026-11-18T23:20:00.000Z", "day": "2026-11-19", "result": "ok", "found": 0, "looked_at": 3, "code": "", "emailed": False}
        live = WORKFLOWS_ALL + [{"id": "wfWebsiteChk09", "name": "fake", "active": True}]

        def verdict_and_lines(bound, website, workflows=live):
            path = configured_workflow({**CONFIGURED, **{key: key for key in names}, **bound})
            self.addCleanup(lambda: Path(path).unlink(missing_ok=True))
            plan = judge_plan(event, judge_reads(workflows=workflows, website=website), workflow=path)
            return plan["row"]["verdict"], job_lines(plan, "Website checks")

        for key, checks in names.items():
            with self.subTest(only=checks):
                self.assertEqual(verdict_and_lines({key: "wfWebsiteChk09"}, [{**fresh, "check_name": check} for check in checks]), ("OK", []))
                verdict, said = verdict_and_lines({key: "wfWebsiteChk09"}, [])
                self.assertEqual((verdict, len(said), said[0].count("no run found")), ("WARN", 1, len(checks)))
                verdict, said = verdict_and_lines({key: "wfWebsiteChk09"}, [{**fresh, "check_name": check} for check in checks], live[:-1] + [dict(live[-1], active=False)])
                self.assertEqual((verdict, len(said)), ("FAIL", 1))
        # Switched on in the settings while every check still waits: nobody looks at anything, and that is never fine.
        self.assertEqual(verdict_and_lines({}, [{**fresh, "check_name": "no_stock"}]),
                         ("WARN", ["- Website checks | WARN | 19 Nov | Some workflow IDs are not set in XB Daily Health"]))

    def test_the_output_of_the_steps_is_read_the_same_on_every_computer(self):
        """#268 row 194: Node writes UTF-8, and a Windows PC with the usual text setting read these letters wrong or not at all."""
        said = "caf\u00e9 \u2192 \u4e2d \u010f"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fake.workflow.json"
            path.write_text(json.dumps({"nodes": [{"name": "Say", "parameters": {"jsCode": "return [{ json: { said: %s } }];" % json.dumps(said)}}]}), encoding="utf-8")
            (result,) = run_cases([{"workflow": str(path), "node": "Say", "items": [], "now_ms": NOW_MS}])
        self.assertEqual(result, {"ok": True, "out": [{"json": {"said": said}}]})

    def test_the_daily_start_is_the_one_of_the_workflow(self):
        """#268 row 171: who moves the start of the price check moves it here too, else a missed morning is seen a day late or never."""
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        prices = json.loads((ROOT / "n8n-workflows" / "xb_website_checks_product_prices.workflow.json").read_text(encoding="utf-8"))
        rule, = next(n for n in prices["nodes"] if n["name"] == "Every Morning")["parameters"]["rule"]["interval"]
        self.assertIn("{ small_markdowns: %(triggerAtHour)d * 60 + %(triggerAtMinute)d }" % rule, code)
        self.assertEqual((rule["field"], rule["daysInterval"], prices["settings"]["timezone"]), ("days", 1, "Asia/Singapore"))

    def test_the_site_check_counts_once_its_workflow_is_bound(self):
        """#325 row 49, PR 3: a look every ten minutes that writes a row an hour while all is well."""
        event = checker_event(expected=dict(settings()["expected"], website_checks="on"))
        ids = ["wfWebsiteChk01", "wfWebsiteChk03"]
        live = WORKFLOWS_ALL + [{"id": name, "name": "fake", "active": True} for name in ids]
        bound = configured_workflow({**CONFIGURED, "REPLACE_WITH_SITE_UP_WORKFLOW_ID": ids[1]})
        self.addCleanup(lambda: Path(bound).unlink(missing_ok=True))
        other = {"id": 1, "check_name": "no_stock", "ran_at": "2026-11-18T23:20:00.000Z", "day": "2026-11-19", "result": "ok", "found": 0, "looked_at": 3, "code": "", "emailed": False}

        def row(ran_at, result, code="", found=0):
            return {**other, "id": 9, "check_name": "site_up", "ran_at": ran_at, "result": result, "code": code, "found": found, "looked_at": 2}

        fresh = "2026-11-18T23:20:00.000Z"
        for name, website, workflows, wrong in [
                ("all good", [row(fresh, "ok"), other], live, None),
                ("an outage has its own email", [row(fresh, "found", found=2), other], live, None),
                ("the last look did not work", [row(fresh, "did_not_run", "check_blocked"), other], live,
                 "WARN | 19 Nov | The last run could not check whether the website is up (check_blocked)"),
                ("it stopped", [other, row("2026-11-18T19:20:00.000Z", "ok")], live, "WARN | 19 Nov | Whether the website is up: no new run for 4 h (last 03:20)"),
                ("it is switched off", [row(fresh, "ok"), other], live[:-1] + [dict(live[-1], active=False)], "FAIL | 19 Nov | Inactive: site check")]:
            with self.subTest(name):
                plan = judge_plan(event, judge_reads(workflows=workflows, website=website), workflow=bound)
                self.assertEqual(job_lines(plan, "Website checks"), [] if wrong is None else ["- Website checks | " + wrong])
        self.assertEqual(job_lines(judge_plan(event, judge_reads(workflows=live, website=[other])), "Website checks"), [], "not bound yet")

    def test_the_rows_of_a_day_stay_in_sight_during_a_long_outage(self):
        """The site check then writes a row every ten minutes, beside three hourly ones and one of the price check. At 07:30 the row
        of 07:10 must still be there, and so must the one of the morning before, else "no run found" hides when it last ran."""
        read = next(n for n in load()["nodes"] if n["name"] == "Read Website Checks")["parameters"]
        site = json.loads((ROOT / "n8n-workflows" / "xb_website_checks_site_up.workflow.json").read_text(encoding="utf-8"))
        rule, = next(n for n in site["nodes"] if n["name"] == "Every Ten Minutes")["parameters"]["rule"]["interval"]
        an_hour = 3 + 60 // rule["minutesInterval"]
        self.assertGreater(read["limit"], an_hour * (24 + 20 / 60) + 1)
        guide = (ROOT / "docs" / "daily_health_check.md").read_text(encoding="utf-8")
        self.assertIn("about %d hours during a long outage" % (read["limit"] / an_hour), guide)

    def test_since_for_n8n_jobs_comes_from_the_run_log(self):
        runs = [{"date": d, "kind": "check", "verdict": "FAIL", "fail_jobs": "n8n_workflows,checker",
                 "warn_jobs": "", "email": "sent"} for d in ("2026-11-17", "2026-11-18")]
        runs.append({"date": "2026-11-16", "kind": "deadman", "verdict": "FAIL", "fail_jobs": "n8n_workflows",
                     "warn_jobs": "", "email": "sent"})
        workflows = [dict(w, active=False) if w["id"] == "wfStockAlert01" else w for w in WORKFLOWS_ALL]
        plan = judge_plan(checker_event(), judge_reads(workflows=workflows, runs=runs))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertIn(" | FAIL | 17 Nov | ", line)

    def test_paused_and_vm_down_lines(self):
        obs = healthy_obs()
        obs["stock_status"]["finished_at"] = "2026-11-18T23:30:00+08:00"
        obs["arap_status"]["finished_at"] = "2026-11-18T23:01:00+08:00"
        event = checker_event(obs, pauses=[{"job": "drive_mirror", "until": "2026-11-20T18:00",
                                            "reason_code": "sitting"}])
        plan = judge_plan(event)
        lines = plan["mail"]["lines"]
        # The VM-or-Drive note leads the top line; the paused job is in the small print and the fallback lines.
        self.assertEqual(plan["mail"]["report"]["headline"],
                         "The AC2 VM or its Google Drive sync looks down (stock and AR/AP exports both stopped). "
                         "AC2 hourly stock export, AR/AP export failed.")
        self.assertIn("Paused: Drive mirror until 20 Nov 18:00 (sitting).", lines)
        self.assertTrue(plan["mail"]["report"]["notes"][0].startswith("Paused: Drive mirror"))
        self.assertEqual(plan["mail"]["short"], "FAIL 2 jobs 2026-11-19")
        self.assertTrue(through_sender(plan)[0]["valid"])

    def test_every_reason_renders_inside_the_sender_limits(self):
        # Every checker-side reason at once, at its largest figures, on every job: still one valid request.
        event = checker_event()
        for e in event["jobs"]:
            if e["job"] in health.REASONS and e["state"] == "on":
                e["reasons"] = list(health.REASONS[e["job"]])[:6]
                e["verdict"] = "FAIL" if any(health.REASONS[e["job"]][r] == "FAIL" for r in e["reasons"]) else "WARN"
                e["since"] = "2026-11-05"
                e.update(age_min=1000000, exit=4294967295, count=10000)
        event["notes"] = ["vm_or_drive_down"]
        runs = [{"date": "2026-11-18", "kind": "check", "verdict": "FAIL", "email": "send_failed", "fail_jobs": "",
                 "warn_jobs": ""}, {"date": "2026-11-18", "kind": "retry", "verdict": "FAIL", "email": "call_failed",
                                    "fail_jobs": "", "warn_jobs": ""}]
        plan = judge_plan(event, judge_reads(workflows={"raw": [{"json": {"error": "x"}}]},
                                             failed_alerts={"raw": [{"json": {"error": "x"}}]},
                                             error_log={"raw": [{"json": {"error": "x"}}]},
                                             kit_errors={"raw": [{"json": {"error": "x"}}]},
                                             xt_errors={"raw": [{"json": {"error": "x"}}]},
                                             text_only={"raw": [{"json": {"error": "x"}}]},
                                             website={"raw": [{"json": {"error": "x"}}]}, runs=runs))
        self.assertEqual(job_lines(plan, "Yesterday's email"),
                         ["- Yesterday's email | INFO | - | Could not be sent (send_failed at 07:30, call_failed at 08:15)"])
        self.assertLessEqual(len(plan["mail"]["lines"]), 30)
        for line in plan["mail"]["lines"]:
            self.assertLessEqual(len(line), 300)
            self.assertRegex(line, r"^[\x20-\x7E]*$")
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertRegex(decided["mail"]["subject"], r"^\[ Daily Health \] [0-9]+ of [0-9]+ Jobs Need a Look, Thu 19 Nov$")
        self.assertEqual(rendered(decided)[0], "")

    def test_ap_lists_that_were_not_updated_are_one_warn_row(self):
        """#197 row 26: the checker's event for a failed list step passes the closed event check and reads plainly."""
        obs = healthy_obs()
        obs["arap_status"]["ap_lists_status"] = "not_usable"
        event = checker_event(obs)
        (out,) = validate(event)
        self.assertIs(out["valid"], True, out)
        plan = judge_plan(event)
        (line,) = job_lines(plan, "AR/AP export")
        self.assertIn("| WARN |", line)
        # #197 row 30: a list on the drive can be damaged after a failed copy, and the table cell says so in full.
        text = "he AP approvals lists were not updated; if the drive copy failed, a list there can be damaged until the next good run"
        self.assertIn(text, line)
        self.assertIn("T" + text, [cell for row in table_rows(plan) for cell in row])

    def test_a_long_held_xt_till_ledger_is_one_warn_row(self):
        """#325 row 8: the checker's event for four busy XT till runs in a row passes the closed event check."""
        expected = dict(settings()["expected"], xt_till_status="on")
        obs = healthy_obs()
        obs["xt_till_status_status"].update(result="busy", busy_since="2026-11-18T19:20:11+08:00")
        event = checker_event(obs, expected=expected)
        (out,) = validate(event)
        self.assertIs(out["valid"], True, out)
        self.assertEqual(job_lines(judge_plan(event), "XT till status"),
                         ["- XT till status | WARN | 19 Nov | Another command has kept it from running for 3 h"])

    def test_a_broken_backup_zip_reads_as_no_finished_backup(self):
        # #325 row 11: a zip may be there, but only the broken one of a run that failed partway.
        plan = judge_plan(checker_event(dict(healthy_obs(), n8n_backup_newest=None),
                                        expected=dict(settings()["expected"], n8n_backup="on")))
        self.assertEqual(problem_lines(plan), ["- n8n backup | WARN | 19 Nov | No finished n8n backup zip was found in "
                                               "the backup folder"])

    def test_every_reason_has_a_sentence_and_every_job_a_label(self):
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        for job, reasons in health.REASONS.items():
            for reason in reasons:
                self.assertRegex(code, r"\n  %s: " % reason, reason)
        for reason in ("workflow_inactive", "workflow_missing", "error_runs", "n8n_api_failed", "not_configured", "alert_email_failed",
                       "alert_log_read_failed", "error_log_read_failed", "error_log_unlinked", "kit_retag_errors",
                       "xt_code_errors", "email_text_only", "website_runs_read_failed", "website_check_old",
                       "website_check_not_run"):
            self.assertRegex(code, r"\n  %s: " % reason, reason)
        for job in health.JOBS:
            self.assertIn(" %s: '" % job, code, job)


    def test_validate_and_checker_hold_the_same_closed_job_and_reason_lists(self):
        # #321 L3: the checker event changed, so both closed lists change together.
        code = next(n for n in load()["nodes"] if n["name"] == VALIDATE)["parameters"]["jsCode"]
        jobs = code[code.index("const JOBS = ["):code.index("];", code.index("const JOBS = ["))]
        self.assertEqual(re.findall(r"'([a-z0-9_]+)'", jobs), list(health.JOBS))
        n8n_jobs = code[code.index("const N8N_JOBS = ["):code.index("];", code.index("const N8N_JOBS = ["))]
        self.assertEqual(re.findall(r"'([a-z0-9_]+)'", n8n_jobs), list(health.N8N_JOBS))
        block = code[code.index("const REASONS = {"):code.index("};", code.index("const REASONS = {"))]
        found = {}
        for job, body in re.findall(r"\n  ([a-z0-9_]+): \{([^}]*)\}", block):
            found[job] = {reason: {"F": "FAIL", "W": "WARN"}[level] for reason, level in re.findall(r"([a-z_]+): ([FW])", body)}
        self.assertEqual(found, health.REASONS)

    def test_ap_alert_route_line(self):
        obs = healthy_obs()
        obs["arap_status"]["alert_status"] = "send_failed"
        plan = judge_plan(checker_event(obs))
        self.assertIs(plan["send"], True)
        self.assertEqual(plan["row"]["warn_jobs"], "arap_alert_route")
        self.assertEqual(job_lines(plan, "AR/AP alert route"),
                         ["- AR/AP alert route | WARN | 19 Nov | The last alert could not be delivered to n8n"])
        checked, _ = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertIn("label: 'AR/AP alert'", next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"])

    def test_alert_email_failed_counts_send_failed_rows_of_every_system_in_the_last_24_h(self):
        # #288 Q4: under the n8n workflows job; counted, never named (no system name reaches the line).
        def row(system, at, outcome="send_failed"):
            return {"system": system, "key": "k", "outcome": outcome, "code": "gmail_error", "sent_at": at}

        rows = [row("AC2-STOCK", "2026-11-18T23:00:00.000Z"),          # 07:00 SGT today: counted
                row("AC2-ARAP", "2026-11-18T00:00:00.000Z"),           # 08:00 SGT yesterday: counted
                row("ENERGYGRID", "2026-11-17T23:29:00.000Z"),         # 24 h 1 min before: not counted
                row("HEALTH", "2026-11-18T08:00:00.000Z"),             # yesterday's failed health email: counted
                # #321 accounts notices H: a failed accounts notice (weekly or AP due) counts the same way.
                row("ACCOUNTS", "2026-11-18T01:30:00.000Z"),           # 09:30 SGT yesterday: counted
                row("ACCOUNTS", "2026-11-18T02:30:00.000Z", "held"),   # a held notice is not a failure
                row("MEMBER-SYNC", "2026-11-18T22:40:00.000Z", "sent"),  # not a failure
                row("AC2-STOCK", "not a date")]
        plan = judge_plan(checker_event(), judge_reads(failed_alerts=rows))
        self.assertIs(plan["send"], True)
        self.assertEqual((plan["row"]["verdict"], plan["row"]["warn_jobs"]), ("WARN", "n8n_workflows"))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertTrue(line.startswith("- n8n workflows | WARN | 19 Nov | 4 alert email(s) could not be sent in the last "
                                        "24 h (see xb_alert_email_log)"), line)
        checked, _ = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        # No failed row in the window: nothing; an unreadable log: its own WARN, never a silent OK.
        plan = judge_plan(checker_event(), judge_reads(failed_alerts=[row("AC2-STOCK", "2026-11-17T20:00:00.000Z")]))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        plan = judge_plan(checker_event(), judge_reads(failed_alerts={"raw": [{"json": {"error": "Data table not found"}}]}))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertIn("The alert email log could not be read", line)
        # Only under n8n_workflows: with that job off, a failed alert changes nothing.
        expected = dict(json.loads((ROOT / "config" / "daily_health.example.json").read_text(encoding="utf-8"))
                        ["expected"], n8n_workflows="off")
        plan = judge_plan(checker_event(expected=expected), judge_reads(failed_alerts=rows))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))

    def test_emails_sent_text_only_are_counted_as_a_warn(self):
        # #117 email tables E2: a sender that cannot build an email's HTML sends it text-only and logs render_failed on
        # its `sent` row (both senders, any system). The rows of the 24 h before the check are one WARN under the n8n
        # workflows job, so a broken layout is seen within a day. Counted, never named.
        def row(at, system="AC2-STOCK", code="render_failed", outcome="sent"):
            return {"system": system, "key": "run_failed:ledger_mismatch", "severity": "ERROR", "outcome": outcome,
                    "code": code, "folded_count": 0, "sent_at": at}

        rows = [row("2026-11-18T23:00:00.000Z"),                         # 07:00 SGT today: counted
                row("2026-11-18T01:30:00.000Z", system="ACCOUNTS-TEST"),  # an accounts notice: counted
                row("2026-11-18T00:00:00.000Z", system="HEALTH"),         # yesterday's health email: counted
                row("2026-11-17T23:29:00.000Z"),                         # 24 h 1 min before: not counted
                row("2026-11-18T22:00:00.000Z", code="log_read_failed"),  # not a layout failure
                row("2026-11-18T22:00:00.000Z", outcome="send_failed"),   # not sent at all (counted elsewhere)
                row("not a date")]
        plan = judge_plan(checker_event(), judge_reads(text_only=rows))
        self.assertEqual((plan["row"]["verdict"], plan["row"]["warn_jobs"], plan["send"]), ("WARN", "n8n_workflows", True))
        self.assertEqual(job_lines(plan, "n8n workflows"), [
            "- n8n workflows | WARN | 19 Nov | 3 email(s) went out text-only in the last 24 h: the layout could not be built "
            "(see xb_alert_email_log)"])
        self.assertNotIn("ledger_mismatch", json.dumps(plan["mail"]), "only a count reaches the email")
        self.assertNotIn("ACCOUNTS", json.dumps(plan["mail"]))
        self.assertIs(through_sender(plan)[0]["valid"], True)
        # Nothing in the window: OK and silent; an unreadable log: the alert-log WARN, never a silent OK, and once.
        plan = judge_plan(checker_event(), judge_reads(text_only=[row("2026-11-17T20:00:00.000Z")]))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
        broken = {"raw": [{"json": {"error": "Data table not found"}}]}
        plan = judge_plan(checker_event(), judge_reads(text_only=broken))
        self.assertEqual(job_lines(plan, "n8n workflows"),
                         ["- n8n workflows | WARN | 19 Nov | The alert email log could not be read"])
        plan = judge_plan(checker_event(), judge_reads(text_only=broken, failed_alerts=broken))
        line = job_lines(plan, "n8n workflows")[0]
        self.assertEqual(line.lower().count("the alert email log could not be read"), 1, line)
        # With other counts: the text-only count is one more reason of the same row.
        plan = judge_plan(checker_event(), judge_reads(text_only=rows[:1], kit_errors=[dict(
            row("2026-11-18T23:00:00.000Z", system="KIT-RETAG", code=""))]))
        self.assertTrue(job_lines(plan, "n8n workflows")[0].endswith(
            "; 1 email(s) went out text-only in the last 24 h: the layout could not be built (see xb_alert_email_log)"))
        # Only under n8n_workflows: with that job off, nothing changes.
        expected = dict(json.loads((ROOT / "config" / "daily_health.example.json").read_text(encoding="utf-8"))
                        ["expected"], n8n_workflows="off")
        plan = judge_plan(checker_event(expected=expected), judge_reads(text_only=rows))
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))

    def yesterday_plan(self, rows, event=None):
        return judge_plan(event or checker_event(), judge_reads(runs=rows))

    def test_yesterdays_unsent_email_forces_todays_email_with_one_line(self):
        def r(kind, email, day="2026-11-18"):
            return {"date": day, "kind": kind, "verdict": "WARN", "email": email, "fail_jobs": "", "warn_jobs": "drive_mirror"}

        cases = [
            ([r("check", "send_failed"), r("retry", "send_failed")],
             "- Yesterday's email | INFO | - | Could not be sent (send_failed at 07:30 and 08:15)"),
            ([r("check", "send_failed")],
             "- Yesterday's email | INFO | - | Could not be sent (send_failed at 07:30; the 08:15 retry did not run)"),
            ([r("check", "rejected"), r("retry", "send_failed")],
             "- Yesterday's email | INFO | - | Could not be sent (rejected at 07:30, send_failed at 08:15)"),
            ([r("check", "call_failed"), r("retry", "Free <b>text</b>")],
             "- Yesterday's email | INFO | - | Could not be sent (call_failed at 07:30, unknown at 08:15)"),
        ]
        for rows, line in cases:
            with self.subTest(line=line):
                plan = self.yesterday_plan(rows)
                # An OK Thursday: sent anyway, with one INFO row right after the OK row.
                self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", True))
                self.assertEqual(job_lines(plan, "Yesterday's email"), [line])
                self.assertEqual([cells[0] for cells in table_rows(plan)], ["12 jobs", "Yesterday's email"])
                self.assertNotIn("<b>", json.dumps(plan["mail"]))
                self.assertTrue(through_sender(plan)[0]["valid"])
        # A problem day carries it after the problem rows and the OK row.
        plan = self.yesterday_plan(cases[0][0], golden_inputs())
        self.assertEqual([cells[0] for cells in table_rows(plan)],
                         ["AC2 hourly stock export", "Drive mirror", "10 other jobs", "Yesterday's email"])
        self.assertEqual(job_lines(plan, "Yesterday's email"), [cases[0][1]])

    def test_no_yesterday_line_when_it_went_out_or_was_not_due(self):
        def r(kind, email, day="2026-11-18"):
            return {"date": day, "kind": kind, "verdict": "OK", "email": email, "fail_jobs": "", "warn_jobs": ""}

        quiet = [
            [],                                                    # no row for yesterday
            [r("check", "not_due")],                               # an OK weekday
            [r("check", "sent")],
            [r("check", "send_failed"), r("retry", "sent")],       # the retry worked
            [r("check", "send_failed", day="2026-11-17")],         # the day before yesterday
            [r("deadman", "send_failed")],                         # not the due 07:30 email
        ]
        for rows in quiet:
            with self.subTest(rows=rows):
                plan = self.yesterday_plan(rows)
                self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))
                self.assertEqual(job_lines(plan, "Yesterday's email"), [])
                self.assertNotIn("Yesterday", json.dumps(plan["mail"]))
        # An unreadable run log gives no line (and no guess).
        plan = self.yesterday_plan({"raw": [{"json": {"error": "x"}}]})
        self.assertNotIn("Yesterday", json.dumps(plan["mail"]))

    def test_ok_email_stays_monday_only(self):
        # Owner Q3 = (i), 20 Nov 2026: no daily OK heartbeat. Every weekday of a healthy week but Monday is silent.
        sends = {}
        for day in range(17, 24):
            now = datetime(2026, 11, day, 7, 30, tzinfo=SGT)
            obs = healthy_obs()
            for status in ("stock_status", "arap_status", "sales_status"):
                for key in ("started_at", "finished_at"):
                    obs[status][key] = obs[status][key].replace("2026-11-19", now.strftime("%Y-%m-%d"))
            obs["stock_manifest"]["finished_at"] = obs["stock_status"]["finished_at"]
            obs["arap_manifest"]["finished_at"] = obs["arap_status"]["finished_at"]
            obs["sales_manifest"]["as_of_local"] = now.strftime("%Y-%m-%d") + "T02:40:02"
            previous = (now - timedelta(days=1)).strftime("%Y-%m-%d")
            obs["tasks"] = [dict(t, last_run=previous + t["last_run"][10:]) if t["name"] != "XB-DailyHealth"
                            else dict(t, last_run=now.strftime("%Y-%m-%d") + "T07:30") for t in obs["tasks"]]
            event = health.judge(settings(), obs, {}, now)
            plan = judge_plan(event, now_ms=int(now.timestamp() * 1000))
            self.assertEqual(plan["row"]["verdict"], "OK", (day, plan["mail"]["lines"]))
            sends[now.strftime("%a")] = plan["send"]
        self.assertEqual(sends, {"Tue": False, "Wed": False, "Thu": False, "Fri": False, "Sat": False, "Sun": False,
                                 "Mon": True})


def sales_event(status_changes=None, manifest_changes=None, status=True, expected=None):
    obs = healthy_obs()
    if status:
        obs["sales_status"].update(status_changes or {})
    else:
        obs["sales_status"] = None
    obs["sales_manifest"].update(manifest_changes or {})
    return checker_event(obs, **({"expected": expected} if expected else {}))


def problem_lines(plan):
    """The fallback lines of the FAIL and WARN table rows."""
    return [line for line in plan["mail"]["lines"] if re.match(r"^- [^|]+ \| (FAIL|WARN) \| ", line)]


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class SalesNightTests(unittest.TestCase):
    """#246 L8-D: the nightly AC2 sales extract through the real checker, Validate and Judge, and the sender."""

    def test_a_good_night_is_silent(self):
        plan = judge_plan(sales_event())
        self.assertEqual((plan["send"], plan["row"]["verdict"], plan["row"]["problems"]), (False, "OK", 0))

    def test_a_stale_manifest_is_exactly_one_line_in_one_email(self):
        cases = (
            # Last night's run is missing (VM off or task disabled): the figures are from the night before.
            ({}, {"as_of_local": "2026-11-18T02:40:00"}, "WARN",
             "- AC2 nightly sales export | WARN | 19 Nov | The sales figures are 29 h old (read 18 Nov 02:40)"),
            # Two nights missing.
            ({}, {"as_of_local": "2026-11-17T02:40:00"}, "FAIL",
             "- AC2 nightly sales export | FAIL | 19 Nov | The sales figures are 2 days old (read 17 Nov 02:40)"),
            # The run failed: nothing was published, so the figures are a day old and the run is named.
            ({"status": "failed", "failure_class": "build_failed", "delivery_status": "skipped_failed_run"},
             {"as_of_local": "2026-11-18T02:40:00"}, "WARN",
             "- AC2 nightly sales export | WARN | 19 Nov | The sales figures are 29 h old (read 18 Nov 02:40); the "
             "last run failed (the previous good export is still in place)"),
            # No manifest data time at all.
            ({}, {"as_of_local": None}, "FAIL",
             "- AC2 nightly sales export | FAIL | 19 Nov | Its manifest is missing or has no data time, so the sales "
             "figures cannot be dated"),
        )
        for status_changes, manifest_changes, verdict, line in cases:
            plan = judge_plan(sales_event(status_changes, manifest_changes))
            self.assertIs(plan["send"], True)
            self.assertEqual((plan["row"]["verdict"], plan["row"]["problems"]), (verdict, 1))
            self.assertEqual(plan["row"]["fail_jobs" if verdict == "FAIL" else "warn_jobs"], "ac2_sales_export")
            self.assertEqual(problem_lines(plan), [line])
            self.assertEqual(plan["mail"]["short"], "%s 1 jobs 2026-11-19" % verdict)
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 of 12 Jobs Needs a Look, Thu 19 Nov")
        # A missing status file: the existing sentence, one line.
        plan = judge_plan(sales_event(status=False))
        self.assertEqual(problem_lines(plan), ["- AC2 nightly sales export | FAIL | 19 Nov | Its status file is "
                                               "missing or unreadable"])

    def test_sales_alert_route_line_once_switched_on(self):
        on = dict(json.loads((ROOT / "config" / "daily_health.example.json").read_text(encoding="utf-8"))["expected"],
                  sales_alert_route="on")
        plan = judge_plan(sales_event({"alert_status": "secret_unavailable"}, expected=on))
        self.assertEqual(problem_lines(plan), ["- Sales alert route | WARN | 19 Nov | The alert secret could not be "
                                               "read on the VM"])
        plan = judge_plan(sales_event(expected=on))
        self.assertEqual((plan["send"], plan["row"]["watched"]), (False, 13))

    def test_validate_accepts_every_sales_reason_from_the_checker_and_refuses_others(self):
        on = dict(json.loads((ROOT / "config" / "daily_health.example.json").read_text(encoding="utf-8"))["expected"],
                  sales_alert_route="on")
        event = sales_event(expected=on)
        for job in ("ac2_sales_export", "sales_alert_route"):
            e = next(x for x in event["jobs"] if x["job"] == job)
            for reason, level in health.REASONS[job].items():
                e.update(reasons=[reason], verdict=level, since="2026-11-19")
                (out,) = validate(event)
                self.assertIs(out["valid"], True, (job, reason, out))
            # A stock-only reason on the sales job is refused.
            e.update(reasons=["run_too_slow"], verdict="FAIL", since="2026-11-19")
            (out,) = validate(event)
            self.assertEqual(out, {"valid": False, "reason": "HEALTH_REASONS"})
            e.update(reasons=[], verdict="OK", since=None)
        # An event from a checker before this change (13 jobs) is refused, not half-read.
        old = sales_event()
        old["jobs"] = [e for e in old["jobs"] if e["job"] not in ("ac2_sales_export", "sales_alert_route")]
        (out,) = validate(old)
        self.assertEqual(out, {"valid": False, "reason": "HEALTH_JOBS"})

    def test_sales_alert_watch_waits_for_its_id_then_watches_it(self):
        # Bound only at health step HS2, after the sales runbook's step E5; until then it is skipped (no not_configured WARN).
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        self.assertIn("{ id: 'REPLACE_WITH_SALES_ALERT_WORKFLOW_ID', label: 'AC2 sales alert', errors: false, "
                      "bind_later: true },", code)
        event = sales_event()
        self.assertEqual(judge_plan(event)["row"]["verdict"], "OK")
        path = configured_workflow(dict(CONFIGURED, REPLACE_WITH_SALES_ALERT_WORKFLOW_ID="wfSalesAlert01"))
        self.addCleanup(Path(path).unlink, missing_ok=True)
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfSalesAlert01", "active": False}]),
                          workflow=path)
        self.assertEqual(problem_lines(plan), ["- n8n workflows | FAIL | 19 Nov | Inactive: AC2 sales alert"])
        plan = judge_plan(event, judge_reads(workflows=WORKFLOWS_ALL + [{"id": "wfSalesAlert01", "active": True}]),
                          workflow=path)
        self.assertEqual((plan["row"]["verdict"], plan["send"]), ("OK", False))

    def test_dead_man_retry_names_the_sales_jobs(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "FAIL", "watched": 12, "problems": 2,
               "fail_jobs": "ac2_sales_export", "warn_jobs": "sales_alert_route", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row],
                                "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        lines = result["out"][0]["json"]["mail"]["lines"]
        self.assertIn("FAIL  AC2 nightly sales export. Next: forward this email to Claude.", lines)
        self.assertIn("WARN  Sales alert route. Next: forward this email to Claude.", lines)


OLD = "2026-11-10T09:00:00"


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class SiteGiantOrdersEmailTests(unittest.TestCase):
    """#520 row 11a: the SiteGiant orders job from the real checker, through Validate, Judge and the sender."""

    def test_validate_accepts_every_event_from_the_checker(self):
        pause = {"job": "sitegiant_orders", "until": "2026-11-18T07:30", "reason_code": "maintenance"}
        events = [quiet_judge(), quiet_judge(expected="not_installed", shopee=OLD), quiet_judge(shopee=OLD),
                  quiet_judge(lazada=OLD), quiet_judge(shopify=OLD), quiet_judge(shopee=OLD, lazada=OLD, shopify=OLD),
                  quiet_judge(block=None), quiet_judge(shopee=OLD, shopify=None), quiet_judge(as_of="2026-11-18T01:30:00"),
                  quiet_judge(pauses=[pause], shopee=OLD),
                  quiet_judge(pauses=[dict(pause, until="2026-11-20T18:00")], shopee=OLD)]
        for event, out in zip(events, validate(*events)):
            self.assertIs(out["valid"], True, out)
            self.assertEqual(out["event"], event)
        self.assertEqual({r for e in events for r in next(j for j in e["jobs"] if j["job"] == "sitegiant_orders")["reasons"]},
                         set(health.REASONS["sitegiant_orders"]))

    def test_validate_refuses_anything_else(self):
        def changed(base, mutate):
            event = json.loads(json.dumps(base))
            mutate(event, next(j for j in event["jobs"] if j["job"] == "sitegiant_orders"))
            return event

        quiet = quiet_judge(lazada=OLD)
        cases = {
            "HEALTH_REASONS": [changed(quiet, lambda e, j: j.update(reasons=["tiktok_quiet"]))],
            "HEALTH_KEYS": [changed(quiet, lambda e, j: e.pop("quiet_channels"))],
            # A checker before this change (22 jobs) is refused, not half-read.
            "HEALTH_JOBS": [changed(quiet, lambda e, j: e["jobs"].remove(j))],
            "HEALTH_QUIET": [
                changed(quiet, lambda e, j: e.update(quiet_channels=None)),
                changed(quiet, lambda e, j: e.update(quiet_channels=[])),
                changed(quiet, lambda e, j: e.update(quiet_channels="lazada")),
                changed(quiet, lambda e, j: e["quiet_channels"][0].update(channel="shopee")),
                changed(quiet, lambda e, j: e["quiet_channels"][0].update(hours="9 days")),
                changed(quiet, lambda e, j: e["quiet_channels"][0].update(hours=-1)),
                changed(quiet, lambda e, j: e["quiet_channels"][0].update(last_on="FAKE free text")),
                changed(quiet, lambda e, j: e["quiet_channels"][0].update(last_on="2026-11-20")),
                changed(quiet, lambda e, j: e["quiet_channels"][0].update(note="FAKE free text")),
                changed(quiet_judge(), lambda e, j: e.update(quiet_channels=quiet["quiet_channels"])),
                changed(quiet_judge(expected="not_installed"), lambda e, j: e.update(quiet_channels=[])),
            ],
        }
        for reason, events in cases.items():
            for out in validate(*events):
                self.assertEqual(out, {"valid": False, "reason": reason})

    def test_the_email_line_per_case(self):
        row = "- Marketplace orders (SiteGiant) | %s | 19 Nov | "
        cases = (
            (dict(lazada="2026-11-15T01:40:00"), "WARN",
             "No new Lazada invoice reached AutoCount for 4 days (last one 15 Nov): check SiteGiant"),
            (dict(shopee="2026-11-17T01:40:00"), "WARN",
             "No new Shopee invoice reached AutoCount for 2 days (last one 17 Nov): check SiteGiant"),
            (dict(shopee="2026-11-15T01:40:00", lazada="2026-11-14T01:40:00", shopify="2026-11-13T01:40:00"), "WARN",
             "No new invoice reached AutoCount from Shopee for 4 days, Lazada for 5 days, Shopify for 6 days: check "
             "SiteGiant"),
            (dict(block=None), "WARN",
             "The sales export has no usable time for a sales channel's newest invoice, so it cannot be checked"),
            (dict(shopify="2026-12-25T09:00:00"), "WARN",
             "The sales export has no usable time for a sales channel's newest invoice, so it cannot be checked"),
            (dict(shopee="2026-11-15T01:40:00", shopify=None, pauses=[
                {"job": "sitegiant_orders", "until": "2026-11-18T07:30", "reason_code": "maintenance"}]), "FAIL",
             "Its pause has run out but it is still not healthy; no new Shopee invoice reached AutoCount for 4 days "
             "(last one 15 Nov): check SiteGiant (+1 more)"),
        )
        for changes, verdict, text in cases:
            plan = judge_plan(quiet_judge(**changes))
            self.assertIs(plan["send"], True)
            self.assertEqual(problem_lines(plan), [row % verdict + text])
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 of 13 Jobs Needs a Look, Thu 19 Nov")
            if verdict == "WARN":  # the whole sentence fits the email's table cell
                self.assertEqual(table_rows(plan)[0][3], text)

    def test_stale_sales_data_shows_the_job_as_not_checked(self):
        plan = judge_plan(quiet_judge(as_of="2026-11-18T01:30:00", shopee=OLD))
        self.assertEqual([line.split(" | ")[0] for line in problem_lines(plan)], ["- AC2 nightly sales export"])
        (ok_line,) = [line for line in plan["mail"]["lines"] if " | OK | " in line]
        self.assertIn("Marketplace orders (SiteGiant) (not checked)", ok_line)
        plan = judge_plan(quiet_judge(lazada=None))
        (ok_line,) = [line for line in plan["mail"]["lines"] if " | OK | " in line]
        self.assertNotIn("not checked", ok_line)

    def test_a_paused_sales_export_shows_the_job_as_paused_not_ok(self):
        # #520 row 15, on a day that sends an email anyway (a quiet drive mirror).
        pause = {"job": "ac2_sales_export", "until": "2026-11-20T18:00", "reason_code": "vm_work"}
        event = quiet_judge(pauses=[pause], shopee=OLD)
        (out,) = validate(event)
        self.assertEqual(out, {"valid": True, "event": event})
        plan = judge_plan(event)
        lines = plan["mail"]["lines"]
        (paused,) = [line for line in lines if line.startswith("Paused: ")]
        self.assertIn("AC2 nightly sales export until 20 Nov 18:00", paused)
        self.assertIn("Marketplace orders (SiteGiant) until 20 Nov 18:00", paused)
        (ok_line,) = [line for line in lines if " | OK | " in line]
        self.assertNotIn("SiteGiant", ok_line)

    def test_a_half_done_update_is_refused_for_its_keys(self):
        """#520 row 18: the event before this job had no `quiet_channels` key and 22 jobs. The keys are read first."""

        old = quiet_judge()
        old["jobs"] = [e for e in old["jobs"] if e["job"] != "sitegiant_orders"]
        old.pop("quiet_channels")
        self.assertEqual(validate(old), [{"valid": False, "reason": "HEALTH_KEYS"}])
        section = (ROOT / "docs" / "daily_health_check.md").read_text(encoding="utf-8")
        section = section.split("### Marketplace orders (SiteGiant)")[1].split("### ")[0]
        self.assertIn("`HEALTH_KEYS` 400", section)
        self.assertNotIn("HEALTH_JOBS", section)

    def test_dead_man_retry_names_the_job(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "WARN", "watched": 13, "problems": 1,
               "fail_jobs": "", "warn_jobs": "sitegiant_orders", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("WARN  Marketplace orders (SiteGiant). Next: forward this email to Claude.",
                      result["out"][0]["json"]["mail"]["lines"])


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class ReportJobEmailTests(unittest.TestCase):
    """#292 row 52: a report job that did not run, from the real checker through Validate, Judge and the sender."""

    NEVER = {"last_run": "1999-11-30T00:00", "last_result": 0x41303}
    WEEKLY_OFF = {"sales_weekly": {"last_run": "2026-11-09T12:00"}}

    def test_validate_accepts_every_event_from_the_checker(self):
        pause = {"job": "sales_weekly", "until": "2026-11-18T07:30", "reason_code": "maintenance"}
        gone = {"last_run": "2026-11-17T06:15"}
        events = [report_judge(), report_judge(self.WEEKLY_OFF), report_judge(self.WEEKLY_OFF, pauses=[pause]),
                  report_judge({"sales_weekly": self.NEVER, "stock_issues_monthly": gone, "restock_list": gone}),
                  report_judge({"restock_list": {"last_result": 4}}), report_judge({"restock_list": {"last_result": 1}}),
                  report_judge({"sales_weekly": {"state": "Disabled"}}, gone=["restock_list"])]
        for event, out in zip(events, validate(*events)):
            self.assertEqual(out, {"valid": True, "event": event})

    def test_validate_refuses_anything_else(self):
        def changed(mutate, base=None):
            event = json.loads(json.dumps(base or report_judge(self.WEEKLY_OFF)))
            mutate(event)
            return event

        due = "2026-11-16T09:00"
        lists = (None, [], "sales_weekly", [{"job": "restock_list", "due": due}], [{"job": "sales_weekly"}],
                 [{"job": "sales_weekly", "due": due, "note": "FAKE free text"}],
                 [{"job": "sales_weekly", "due": due}] * 2, ["sales_weekly"],
                 *([{"job": "sales_weekly", "due": bad}] for bad in
                   (None, 5, "FAKE free text", "2026-11-16", "2026-02-30T09:00", "2026-11-16T25:00", "2026-11-19T07:31")))
        events = [changed(lambda e, v=value: e.update(missed_runs=v)) for value in lists]
        events.append(changed(lambda e: e.update(missed_runs=[{"job": "sales_weekly", "due": due}]), report_judge()))
        for out in validate(*events):
            self.assertEqual(out, {"valid": False, "reason": "HEALTH_MISSED"})
        # The checker and the workflow change together: the event from before this job is refused, not half-read.
        old = changed(lambda e: e.pop("missed_runs"), report_judge())
        old["jobs"] = [e for e in old["jobs"] if e["job"] not in ("sales_weekly", "stock_issues_monthly", "restock_list")]
        self.assertEqual(validate(old), [{"valid": False, "reason": "HEALTH_KEYS"}])

    def test_the_email_names_the_job_the_time_and_what_to_do(self):
        labels = {"sales_weekly": "Weekly sales report", "stock_issues_monthly": "Monthly stock issue report",
                  "restock_list": "Restock list"}
        cases = (
            (self.WEEKLY_OFF, "FAIL", "It did not run when due, Mon 16 Nov 09:00 (last run 9 Nov 12:00)"),
            ({"sales_weekly": self.NEVER}, "FAIL", "It did not run when due, Mon 16 Nov 09:00 (it has never run)"),
            ({"sales_weekly": {"state": "Disabled", "last_run": "2026-11-09T12:00"}}, "FAIL",
             "Its scheduled task is disabled; it did not run when due, Mon 16 Nov 09:00 (last run 9 Nov 12:00)"),
            ({"sales_weekly": {"last_result": 3}}, "WARN", "The run of 16 Nov 12:00 ended with an error (code 3)"),
            ({"sales_weekly": {"last_result": 0x41301}}, "WARN", "The run of 16 Nov 12:00 was cut off before it ended"),
            ({"stock_issues_monthly": {"last_run": "2026-11-17T12:00"}}, "FAIL",
             "It did not run when due, Wed 18 Nov 09:00 (last run 17 Nov 12:00)"),
            ({"restock_list": {"last_run": "2026-11-18T22:15"}}, "FAIL",
             "It runs every hour, and its last run was 18 Nov 22:15"),
            ({"restock_list": self.NEVER}, "FAIL", "It runs every hour, and it has never run"),
            ({"restock_list": {"last_result": 1}}, "WARN", "The run of 07:15 ended with an error (code 1)"),
            ({"restock_list": {"last_result": 4}}, "FAIL",
             "It did not run on the morning of Mon 16 Nov, so that week's restock email did not go out"),
        )
        for changes, verdict, text in cases:
            (job,) = changes
            plan = judge_plan(report_judge(changes))
            self.assertIs(plan["send"], True)
            self.assertEqual(problem_lines(plan), ["- %s | %s | 19 Nov | %s" % (labels[job], verdict, text)])
            self.assertEqual(table_rows(plan)[0][3], text, "the whole sentence fits the email's table cell")
            self.assertEqual(plan["mail"]["report"]["next"], FORWARD)
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 of 15 Jobs Needs a Look, Thu 19 Nov")

    def test_three_missed_jobs_are_one_email(self):
        plan = judge_plan(report_judge(dict.fromkeys(("sales_weekly", "stock_issues_monthly", "restock_list"), self.NEVER)))
        self.assertEqual(len(problem_lines(plan)), 3)
        self.assertEqual(plan["row"]["fail_jobs"], "sales_weekly,stock_issues_monthly,restock_list")

    def test_a_late_run_clears_it_and_a_job_that_is_not_live_yet_sends_nothing(self):
        self.assertIs(judge_plan(report_judge({"sales_weekly": {"last_run": "2026-11-18T14:05"}}))["send"], False)
        off = dict.fromkeys(("sales_weekly", "stock_issues_monthly", "restock_list"), "not_installed")
        self.assertIs(judge_plan(report_judge(dict.fromkeys(off, self.NEVER), expected=off))["send"], False)

    def test_a_missed_monday_seen_after_the_next_monday_began_names_the_right_monday(self):
        """The PC went off on Sunday after a run that still owed last Monday's email: 23 Nov is not the missed day."""

        now = datetime(2026, 11, 23, 7, 30, tzinfo=SGT)
        event = report_judge({"restock_list": {"last_result": 4, "last_run": "2026-11-22T23:15"}}, now=now)
        plan = judge_plan(event, now_ms=int(now.timestamp() * 1000))
        self.assertIn("; it did not run on the morning of Mon 16 Nov, so", job_lines(plan, "Restock list")[0])

    def test_dead_man_retry_names_the_jobs(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "FAIL", "watched": 15, "problems": 3,
               "fail_jobs": "sales_weekly,stock_issues_monthly,restock_list", "warn_jobs": "", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("FAIL  Weekly sales report, Monthly stock issue report, Restock list. Next: forward this email to "
                      "Claude.", result["out"][0]["json"]["mail"]["lines"])


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class StopFileEmailTests(unittest.TestCase):
    """#325 row 13: a job whose STOP file ended its last run, from the real checker through to the sender."""

    LABELS = {"member_sync": "Member sync", "member_core": "Member core", "member_tags": "Member tags",
              "member_removals": "Member removals", "xt_till_status": "XT till status"}

    def test_the_job_shows_as_paused(self):
        for job, label in self.LABELS.items():
            with self.subTest(job=job):
                obs = healthy_obs()
                obs[job + "_status"]["run_stopped"] = "stop_file_present"
                expected = dict(settings()["expected"], **{job: "on"})
                event = checker_event(obs, expected=expected)
                (out,) = validate(event)
                self.assertEqual(out, {"valid": True, "event": event})
                plan = judge_plan(event)
                self.assertIs(plan["send"], True)
                text = "Paused by its STOP file: no changes are made until that file is removed"
                self.assertEqual(problem_lines(plan), ["- %s | WARN | 19 Nov | %s" % (label, text)])
                self.assertEqual(table_rows(plan)[0][3], text)
                self.assertIs(through_sender(plan)[0]["valid"], True)


REMOVALS_REASON_STATUS = {
    # Each member removals reason (#268 R2), as the checker judges it from the R1 status file.
    "status_missing": MISSING,
    "last_run_too_old": removals_status(finished_at="2026-11-18T05:29:00+08:00"),
    "run_refused": removals_status(result="refused", exit=2, refusal_code="removal_uncertain_unresolved"),
    "run_crashed": removals_status(result="stopped_at_limit", exit=1),
    "writes_open": removals_status(open__uncertain=1),
    "last_run_old": removals_status(finished_at="2026-11-19T04:29:00+08:00"),
    "needs_person": removals_status(alerts_24h__revoke_needs_person=2),
    "run_problems": removals_status(alerts_24h__unknown=1),
    "removal_surge": removals_status(alerts_24h__removal_surge=1),
    "paused_by_stop_file": removals_status(run_stopped="stop_file_present"),
}
REMOVALS_FAIL_STATUS = removals_status(result="refused", exit=2, refusal_code="removal_uncertain_unresolved",
                                       open__uncertain=1)
REMOVALS_FAIL_RECORDS = {d: record(d, {"member_removals": "FAIL"}) for d in ("2026-11-17", "2026-11-18")}
REMOVALS_FAIL_SENTENCE = ("The last run was refused (removal_uncertain_unresolved); a removal write is unclear or held "
                          "(writes stop until resolved)")
REMOVALS_OK_JOBS = ("Member removals, AC2 hourly stock export, Stock alert route, AR/AP export, AR/AP alert route, AC2 "
                    "nightly sales export, EnergyGrid daily bills, EnergyGrid retention, Drive mirror, n8n workflows, "
                    "Server task list, Health checker, Drive folder")
REMOVALS_NOTE = "Not watched: 21 jobs. " + RULE


def monday_obs():
    """healthy_obs() moved to Mon 23 Nov 2026 (every job OK at 07:30), the removals file at 07:10."""

    obs = healthy_obs()
    for status in ("stock_status", "arap_status", "sales_status"):
        for key in ("started_at", "finished_at"):
            obs[status][key] = obs[status][key].replace("2026-11-19", "2026-11-23")
    obs["sales_manifest"]["as_of_local"] = obs["sales_manifest"]["as_of_local"].replace("2026-11-19", "2026-11-23")
    obs["stock_manifest"]["finished_at"] = obs["stock_status"]["finished_at"]
    obs["tasks"] = [dict(t, last_run=t["last_run"].replace("2026-11-18", "2026-11-22").replace("2026-11-19",
                    "2026-11-23").replace("2026-11-15", "2026-11-22")) for t in obs["tasks"]]
    obs["member_removals_status"] = removals_status(finished_at="2026-11-23T07:10:04+08:00")
    return obs


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class MemberRemovalsEmailTests(unittest.TestCase):
    """#268 R2: the member removals job from the real checker, through Validate, Judge and the sender."""

    def test_validate_accepts_every_removals_event_from_the_checker(self):
        events = [removals_judge(), removals_judge(expected=json.loads(json.dumps(settings()["expected"])))]
        events += [removals_judge(status) for status in REMOVALS_REASON_STATUS.values()]
        events.append(removals_judge(REMOVALS_FAIL_STATUS, records=REMOVALS_FAIL_RECORDS))
        events.append(removals_judge(REMOVALS_FAIL_STATUS, pauses=[{"job": "member_removals", "until": "2026-11-20T18:00",
                                                                    "reason_code": "vm_work"}]))
        # The worst case: 7 reasons cut to 6, the FAIL ones first, so the refusal keeps its code.
        events.append(removals_judge(removals_status(
            finished_at="2026-11-18T01:00:00+08:00", result="refused", exit=2, refusal_code="removal_held_rows_present",
            open__held=1, alerts_24h__revoke_link_voided=1, alerts_24h__unknown=1, alerts_24h__removal_surge=1),
            pauses=[{"job": "member_removals", "until": "2026-11-18T18:00", "reason_code": "vm_work"}]))
        self.assertEqual(len(events[0]["jobs"]), 34)
        for event, out in zip(events, validate(*events)):
            self.assertIs(out["valid"], True, out)
            self.assertEqual(out["event"], event)
        self.assertEqual({r for e in events for r in next(j for j in e["jobs"] if j["job"] == "member_removals")["reasons"]},
                         set(health.REASONS["member_removals"]))

    def test_unknown_reasons_old_events_and_bad_details_are_refused(self):
        refused = removals_judge(REMOVALS_REASON_STATUS["run_refused"])

        def changed(base, mutate):
            event = json.loads(json.dumps(base))
            mutate(event)
            return event

        def job(event, name="member_removals"):
            return next(e for e in event["jobs"] if e["job"] == name)

        base = removals_judge()
        cases = {
            # The event before this change (15 jobs, no member_removals) and an entry without `detail`.
            "HEALTH_JOBS": [changed(base, lambda e: e["jobs"].remove(job(e)))],
            "HEALTH_ENTRY_KEYS": [changed(base, lambda e: job(e, "checker").pop("detail")),
                                  changed(base, lambda e: job(e).pop("detail"))],
            # An unknown reason, or another job's reason, gets 400.
            "HEALTH_REASONS": [changed(base, lambda e: job(e).update(reasons=["removal_exploded"], verdict="FAIL",
                                                                     since="2026-11-19")),
                               changed(base, lambda e: job(e).update(reasons=["data_old"], verdict="WARN",
                                                                     since="2026-11-19")),
                               changed(base, lambda e: job(e, "checker").update(reasons=["run_refused"], verdict="FAIL",
                                                                                since="2026-11-19"))],
            "HEALTH_DETAIL": [
                changed(refused, lambda e: job(e).update(detail=None)),                       # refusal without its code
                changed(refused, lambda e: job(e).update(detail="Removal refused")),          # free text
                changed(refused, lambda e: job(e).update(detail="member_12345678")),          # 4 digits in a row
                changed(refused, lambda e: job(e).update(detail="x" * 81)),
                changed(refused, lambda e: job(e).update(detail="")),
                changed(refused, lambda e: job(e).update(detail=7)),
                changed(base, lambda e: job(e).update(detail="removal_uncertain_unresolved")),   # OK job
                changed(removals_judge(REMOVALS_REASON_STATUS["writes_open"]),
                        lambda e: job(e).update(detail="removal_uncertain_unresolved")),         # not run_refused
                changed(base, lambda e: job(e, "checker").update(detail="removal_uncertain_unresolved")),
                changed(base, lambda e: job(e, "member_tags").update(detail="x")),           # not_installed
            ],
        }
        flat = [(reason, body) for reason, bodies in cases.items() for body in bodies]
        for (reason, body), out in zip(flat, validate(*[b for _, b in flat])):
            with self.subTest(reason=reason, body=str(body)[:80]):
                self.assertEqual(out, {"valid": False, "reason": reason})
        (ok,) = validate(changed(refused, lambda e: job(e).update(detail="bridge_failed:login.timeout-x")))
        self.assertIs(ok["valid"], True)

    def test_golden_fail_day(self):
        # Thu 19 Nov: an unclear write since Tue, so every write run since is refused. One row, FAIL, since 17 Nov.
        plan = judge_plan(removals_judge(REMOVALS_FAIL_STATUS, records=REMOVALS_FAIL_RECORDS))
        report = plan["mail"]["report"]
        self.assertEqual((report["title"], report["status"], report["headline"], report["next"], report["notes"]),
                         ("1 of 13 jobs needs a look, Thu 19 Nov", "FAIL", "Member removals failed.", FORWARD,
                          [REMOVALS_NOTE]))
        self.assertEqual(table_rows(plan), [
            ["Member removals", "FAIL", "17 Nov", REMOVALS_FAIL_SENTENCE],
            ["12 other jobs", "OK", "-", "AC2 hourly stock export, Stock alert route, AR/AP export, AR/AP alert route, "
                                         "AC2 nightly sales export and 7 more"],
        ])
        self.assertEqual(problem_lines(plan), ["- Member removals | FAIL | 17 Nov | " + REMOVALS_FAIL_SENTENCE])
        self.assertEqual((plan["mail"]["severity"], plan["mail"]["short"], plan["send"]), ("ERROR", "FAIL 1 jobs 2026-11-19", True))
        self.assertEqual(plan["row"]["fail_jobs"], "member_removals")
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 of 13 Jobs Needs a Look, Thu 19 Nov")
        code, text, html = rendered(decided)
        self.assertEqual(code, "")
        self.assertIn("- Member removals | FAIL | 17 Nov | " + REMOVALS_FAIL_SENTENCE, text.split("\n"))
        self.assertIn("removal_uncertain_unresolved", html)
        self.assertIn("Member removals", html)

    def test_golden_warn_day(self):
        # Two new members the tool will not touch: one WARN row, on this morning only.
        plan = judge_plan(removals_judge(removals_status(alerts_24h__revoke_needs_person=1,
                                                         alerts_24h__expiry_unreadable=1)))
        report = plan["mail"]["report"]
        self.assertEqual((report["title"], report["status"], report["headline"]),
                         ("1 of 13 jobs needs a look, Thu 19 Nov", "WARN", "Member removals needs a look."))
        self.assertEqual(table_rows(plan)[0],
                         ["Member removals", "WARN", "19 Nov", "2 member(s) need a hand check (new in the last 24 h)"])
        self.assertEqual(problem_lines(plan),
                         ["- Member removals | WARN | 19 Nov | 2 member(s) need a hand check (new in the last 24 h)"])
        self.assertEqual(plan["row"]["warn_jobs"], "member_removals")
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 of 13 Jobs Needs a Look, Thu 19 Nov")
        code, text, _ = rendered(decided)
        self.assertEqual(code, "")
        self.assertIn("- Member removals | WARN | 19 Nov | 2 member(s) need a hand check (new in the last 24 h)",
                      text.split("\n"))
        # The next morning the cases are no longer new: no row, and an OK weekday sends nothing.
        plan = judge_plan(removals_judge())
        self.assertIs(plan["send"], False)
        self.assertEqual(problem_lines(plan), [])

    def test_monday_ok_counts_member_removals_among_the_ok_jobs(self):
        monday = datetime(2026, 11, 23, 7, 30, tzinfo=SGT)
        monday_ms = int(monday.timestamp() * 1000)
        event = health.judge(settings(expected=removals_on()), monday_obs(), {}, monday)
        runs = [{"date": "2026-11-%d" % d, "kind": "check", "verdict": "OK", "email": "not_due", "fail_jobs": "",
                 "warn_jobs": ""} for d in (17, 18, 19, 20, 21, 22)]
        plan = judge_plan(event, judge_reads(runs=runs), now_ms=monday_ms)
        self.assertIs(plan["send"], True)
        report = plan["mail"]["report"]
        self.assertEqual((report["title"], report["status"], report["headline"], report["notes"]),
                         ("All 13 jobs OK, Mon 23 Nov", "OK", "All 13 watched jobs are OK.", [REMOVALS_NOTE]))
        self.assertEqual([cells[:3] for cells in table_rows(plan)], [["13 jobs", "OK", "-"],
                                                                     ["Checks this week", "INFO", "-"]])
        self.assertEqual(job_lines(plan, "13 jobs"), ["- 13 jobs | OK | - | " + REMOVALS_OK_JOBS])
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] All 13 Jobs OK, Mon 23 Nov")
        code, text, _ = rendered(decided)
        self.assertEqual(code, "")
        self.assertIn("Member removals", text)

    def test_every_removals_reason_renders_inside_the_sender_limits(self):
        event = removals_judge()
        e = next(j for j in event["jobs"] if j["job"] == "member_removals")
        reasons = list(health.REASONS["member_removals"])
        for start in range(0, len(reasons), 3):
            chosen = reasons[start:start + 3] + (["run_refused"] if "run_refused" not in reasons[start:start + 3] else [])
            e.update(reasons=sorted(chosen, key=lambda r: (health.REASONS["member_removals"][r] != "FAIL", reasons.index(r))),
                     verdict="FAIL", since="2026-11-05", age_min=1000000, exit=None, count=10000, detail="x" * 80)
            plan = judge_plan(event)
            for line in plan["mail"]["lines"]:
                self.assertLessEqual(len(line), 300)
                self.assertRegex(line, r"^[\x20-\x7E]*$")
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, (chosen, checked))
            self.assertEqual(rendered(decided)[0], "")

    def test_dead_man_retry_names_member_removals(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "FAIL", "watched": 13, "problems": 1,
               "fail_jobs": "member_removals", "warn_jobs": "", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("FAIL  Member removals. Next: forward this email to Claude.",
                      result["out"][0]["json"]["mail"]["lines"])


COURIER_REASON_STATUS = {
    # Each courier statements reason (#342 S2), as the checker judges it from the downloader's status file.
    "status_missing": MISSING,
    "last_run_too_old": courier_status(finished_at="2026-11-17T05:29:00+08:00"),
    "run_stopped": courier_status(code="LL_LAYOUT_DRIFT", action="download", exit=30),
    "statement_missing": courier_status(last_filed_month="2026-09"),
    "last_run_old": courier_status(finished_at="2026-11-18T05:29:00+08:00"),
    "sign_in_needed": courier_status(code="LL_SIGN_IN_NEEDED", action="latched", exit=20),
    "months_missed": courier_status(missed_months=2),
    "copy_failed": courier_copy_status(1, code="LL_COPY_FAILED", action="download", exit=30),
}
COURIER_FAIL_STATUS = courier_status(code="LL_LAYOUT_DRIFT", action="download", exit=30, last_filed_month="2026-09")
COURIER_FAIL_RECORDS = {d: record(d, {"courier_statements": "FAIL"}) for d in ("2026-11-17", "2026-11-18")}
COURIER_FAIL_SENTENCE = ("The last run stopped without filing (ll_layout_drift); last month's statement is still not "
                         "filed after the 12th")
COURIER_SIGN_IN_SENTENCE = "The courier portal needs the owner to sign in again (the bot stopped visiting)"
COURIER_NOTE = "Not watched: 21 jobs. " + RULE


def marketplace_event(records=None, **changes):
    """The real checker's event with the marketplace job `on` and its status file changed."""

    obs = dict(healthy_obs(), marketplace_net_sales_status=marketplace_status(**changes))
    return checker_event(obs, records=records, expected=dict(settings()["expected"], marketplace_net_sales="on"))


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class MarketplaceNetSalesEmailTests(unittest.TestCase):
    """#520 row 90: the marketplace job from the real checker, through Validate, Judge and the sender."""

    CASES = {
        "The last run failed (rows_differ) and is tried again every morning": {"code": "rows_differ", "exit": 1, "failed_mornings": 1},
        "SiteGiant needs the owner to sign in again": {"sign_in_needed": True},
        "An email about it could not be sent yet (it is tried again every morning)": {"emails_waiting": 1},
        "Copies of files with buyers' names that are too old could not be deleted": {"old_files_left": True},
        "The last good set of SiteGiant files is 9 days old": {"good_set_of": "2026-11-10"},
        "The last good set of SiteGiant files is 16 days old": {"good_set_of": "2026-11-03"},
        "No new run for 25 h (last 18 Nov 06:15)": {"finished_at": "2026-11-18T06:15:00+08:00"},
        "No new run for 2 days (last 17 Nov 06:15)": {"finished_at": "2026-11-17T06:15:00+08:00"},
        "Its status file is missing or unreadable": {"schema": "x"},
    }

    def test_every_reason_reaches_the_email_in_plain_words(self):
        events = [marketplace_event(**changes) for changes in self.CASES.values()]
        for event, out in zip(events, validate(*events)):
            self.assertEqual((out["valid"], out.get("event")), (True, event), out)
        seen = {r for event in events for e in event["jobs"] if e["job"] == "marketplace_net_sales" for r in e["reasons"]}
        self.assertEqual(seen | {"pause_expired"}, set(health.REASONS["marketplace_net_sales"]))
        for words, event in zip(self.CASES, events):
            plan = judge_plan(event)
            verdict = next(e["verdict"] for e in event["jobs"] if e["job"] == "marketplace_net_sales")
            self.assertEqual(problem_lines(plan), ["- Marketplace net sales | %s | 19 Nov | %s" % (verdict, words)])
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(rendered(decided)[0], "")

    def test_a_normal_morning_is_not_mentioned(self):
        self.assertEqual(problem_lines(judge_plan(marketplace_event())), [])

    def test_a_failed_run_must_say_its_code(self):
        event = marketplace_event(code="rows_differ", exit=1)
        for detail in (None, "Rows differ", "order 2611"):
            next(e for e in event["jobs"] if e["job"] == "marketplace_net_sales")["detail"] = detail
            self.assertEqual(validate(event), [{"valid": False, "reason": "HEALTH_DETAIL"}])

    def test_dead_man_retry_names_the_marketplace_job(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "WARN", "watched": 14, "problems": 1,
               "fail_jobs": "", "warn_jobs": "marketplace_net_sales", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("WARN  Marketplace net sales. Next: forward this email to Claude.",
                      result["out"][0]["json"]["mail"]["lines"])


def sales_checks_event(records=None, **changes):
    """The real checker's event with the sales checks `on` and their status file changed."""

    obs = dict(healthy_obs(), sales_checks_status=sales_checks_status(**changes))
    return checker_event(obs, records=records, expected=dict(settings()["expected"], sales_checks="on"))


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class SalesChecksEmailTests(unittest.TestCase):
    """#520 rows 98 and 168: the sales checks from the real checker, through Validate, Judge and the sender."""

    CASES = {
        "The last run failed (does_not_add_up); the last good list stays": {"code": "does_not_add_up", "exit": 1, "list_of": "2026-11-18"},
        "Shopify does not let the job read orders: the app's access to protected customer data is missing; the last good list stays":
            {"code": "shopify_orders_refused", "exit": 1, "list_of": "2026-11-18"},
        "The Shopify key has other rights than the two it needs, so no order was read; the last good list stays":
            {"code": "shopify_rights_differ", "exit": 1, "list_of": "2026-11-18"},
        "Shopify did not answer; the last good list stays": {"code": "shopify_not_reached", "exit": 1, "list_of": "2026-11-18"},
        "Shopify's answer was not whole, so it was not used; the last good list stays": {"code": "shopify_cut_short", "exit": 1, "list_of": "2026-11-18"},
        "Shopify did not answer; the Performance Hub has no list, so it shows AutoCount's own Shopify sales": {"code": "shopify_not_reached", "exit": 1, "list_of": None, "no_list_since": "2026-11-17"},
        "The Performance Hub has had no list for more than 3 days, so it shows AutoCount's own Shopify sales; Shopify did not answer":
            {"code": "shopify_not_reached", "exit": 1, "list_of": None, "no_list_since": "2026-11-12"},
        "The last good list is 5 days old, so the Performance Hub shows AutoCount's own Shopify sales; Shopify did not answer":
            {"code": "shopify_not_reached", "exit": 1, "list_of": "2026-11-14"},
        "2 new Shopify order(s) differ from AutoCount and the check does not know why": {"new_not_explained": 2, "not_explained": 2},
        "The last good list is 4 days old, so the Performance Hub shows AutoCount's own Shopify sales": {"list_of": "2026-11-15"},
        "No new run for 26 h (last 18 Nov 05:45)": {"finished_at": "2026-11-18T05:45:00+08:00"},
        "No new run for 2 days (last 17 Nov 05:45)": {"finished_at": "2026-11-17T05:45:00+08:00"},
        "Its status file is missing or unreadable": {"schema": "x"},
    }

    def test_every_reason_reaches_the_email_in_plain_words(self):
        events = [sales_checks_event(**changes) for changes in self.CASES.values()]
        for event, out in zip(events, validate(*events)):
            self.assertEqual((out["valid"], out.get("event")), (True, event), out)
        seen = {r for event in events for e in event["jobs"] if e["job"] == "sales_checks" for r in e["reasons"]}
        self.assertEqual(seen | {"pause_expired"}, set(health.REASONS["sales_checks"]))
        for words, event in zip(self.CASES, events):
            plan = judge_plan(event)
            verdict = next(e["verdict"] for e in event["jobs"] if e["job"] == "sales_checks")
            self.assertEqual(problem_lines(plan), ["- Sales checks | %s | 19 Nov | %s" % (verdict, words)])
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(rendered(decided)[0], "")

    def test_new_orders_with_a_known_reason_are_a_count_and_no_problem(self):
        for count, words in ((1, "1 new order to put right in AutoCount"), (3, "3 new orders to put right in AutoCount")):
            plan = judge_plan(sales_checks_event(new_to_put_right=count))
            self.assertEqual((problem_lines(plan), plan["mail"]["report"]["status"]), ([], "OK"))
            self.assertEqual(job_lines(plan, "Shopify sales"), ["- Shopify sales | INFO | - | " + words])
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(rendered(decided)[0], "")

    def test_a_normal_morning_is_not_mentioned(self):
        plan = judge_plan(sales_checks_event())
        self.assertEqual((problem_lines(plan), job_lines(plan, "Shopify sales")), ([], []))
        self.assertIs(plan["send"], False)

    def test_a_failed_run_must_say_its_code(self):
        event = sales_checks_event(code="does_not_add_up", exit=1)
        for detail in (None, "Does not add up", "order 2611"):
            next(e for e in event["jobs"] if e["job"] == "sales_checks")["detail"] = detail
            self.assertEqual(validate(event), [{"valid": False, "reason": "HEALTH_DETAIL"}])

    def test_dead_man_retry_names_the_sales_checks(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "WARN", "watched": 14, "problems": 1,
               "fail_jobs": "", "warn_jobs": "sales_checks", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("WARN  Sales checks. Next: forward this email to Claude.",
                      result["out"][0]["json"]["mail"]["lines"])


def monthly_files_event(records=None, **changes):
    """The real checker's event with the month job `on` and its status file changed."""

    obs = dict(healthy_obs(), monthly_files_status=monthly_files_status(**changes))
    return checker_event(obs, records=records, expected=dict(settings()["expected"], monthly_files="on"))


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class MonthlyFilesEmailTests(unittest.TestCase):
    """#520 row 224: the month job from the real checker, through Validate, Judge and the sender."""

    CASES = {
        "The last look at the monthly files of Shopee and Lazada failed (pc_problem) and is tried again every few minutes": {"code": "pc_problem", "exit": 2},
        "The email about missing files could not be sent yet (it is tried again every few minutes)": {"unsent_of": "2026-11-18"},
        "No new run for 70 min (last 06:20)": {"finished_at": "2026-11-19T06:20:00+08:00"},
        "No new run for 2 days (last 17 Nov 07:20)": {"finished_at": "2026-11-17T07:20:00+08:00"},
        "Its status file is missing or unreadable": {"schema": "x"},
    }

    def test_every_reason_reaches_the_email_in_plain_words(self):
        events = [monthly_files_event(**changes) for changes in self.CASES.values()]
        for event, out in zip(events, validate(*events)):
            self.assertEqual((out["valid"], out.get("event")), (True, event), out)
        seen = {r for event in events for e in event["jobs"] if e["job"] == "monthly_files" for r in e["reasons"]}
        self.assertEqual(seen | {"pause_expired"}, set(health.REASONS["monthly_files"]))
        for words, event in zip(self.CASES, events):
            plan = judge_plan(event)
            verdict = next(e["verdict"] for e in event["jobs"] if e["job"] == "monthly_files")
            self.assertEqual(problem_lines(plan), ["- Monthly files | %s | 19 Nov | %s" % (verdict, words)])
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(rendered(decided)[0], "")

    def test_a_normal_morning_with_files_missing_is_not_mentioned(self):
        plan = judge_plan(monthly_files_event())
        self.assertEqual(problem_lines(plan), [])
        self.assertIs(plan["send"], False)

    def test_a_failed_run_must_say_its_code(self):
        event = monthly_files_event(code="stopped", exit=2)
        next(e for e in event["jobs"] if e["job"] == "monthly_files")["detail"] = None
        self.assertEqual(validate(event), [{"valid": False, "reason": "HEALTH_DETAIL"}])

    def test_dead_man_retry_names_the_monthly_files(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "WARN", "watched": 14, "problems": 1,
               "fail_jobs": "", "warn_jobs": "monthly_files", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("WARN  Monthly files. Next: forward this email to Claude.",
                      result["out"][0]["json"]["mail"]["lines"])


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class ItemPosterEmailTests(unittest.TestCase):
    """#546 row 64: the item poster from the real checker, through Validate, Judge and the sender."""

    CASES = {
        "Its last run had a problem (rows_file_too_old)": {"result": "attention", "code": "rows_file_too_old"},
        "Its STOP file is on, so it makes no items": {"result": "stopped"},
        "No new run for 50 min (last 06:40)": {"finished_at": "2026-11-19T06:40:00+08:00"},
        "No new run for 3 h (last 04:30)": {"finished_at": "2026-11-19T04:30:00+08:00"},
        "Its status file is missing or unreadable": {"schema": "x"},
    }

    @staticmethod
    def event(**changes):
        return checker_event(dict(healthy_obs(), item_poster_status=item_poster_status(**changes)), expected=dict(settings()["expected"], item_poster="on"))

    def test_every_reason_reaches_the_email_in_plain_words(self):
        events = [self.event(**changes) for changes in self.CASES.values()]
        for event, out in zip(events, validate(*events)):
            self.assertEqual((out["valid"], out.get("event")), (True, event), out)
        seen = {r for event in events for e in event["jobs"] if e["job"] == "item_poster" for r in e["reasons"]}
        self.assertEqual(seen | {"pause_expired"}, set(health.REASONS["item_poster"]))
        for words, event in zip(self.CASES, events):
            plan = judge_plan(event)
            verdict = next(e["verdict"] for e in event["jobs"] if e["job"] == "item_poster")
            self.assertEqual(problem_lines(plan), ["- Item poster | %s | 19 Nov | %s" % (verdict, words)])
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(rendered(decided)[0], "")

    def test_a_good_morning_is_not_mentioned(self):
        plan = judge_plan(self.event())
        self.assertEqual((problem_lines(plan), plan["send"]), ([], False))

    def test_a_problem_must_say_its_code(self):
        event = self.event(result="attention", code="rows_file_too_old")
        for detail in (None, "Rows too old", "item_10042"):
            next(e for e in event["jobs"] if e["job"] == "item_poster")["detail"] = detail
            self.assertEqual(validate(event), [{"valid": False, "reason": "HEALTH_DETAIL"}])


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class AutoSyncListEmailTests(unittest.TestCase):
    """#546 rows 3, 82 and 85: the auto-sync list from the real checker, through Validate, Judge and the sender."""

    FAILED = {"code": "source_error", "exit": 1, "email": "run_failed", "source": None, "in_stock": None, "no_stock": None, "no_item": None}
    CASES = {
        "The last run failed (source_error); the last good list is 1 day(s) old": {**FAILED, "list_of": "2026-11-18"},
        "The last run failed (source_error); there is no list yet": {**FAILED, "list_of": None},
        "The last run failed (write_failed)": {"code": "write_failed", "exit": 1, "email": "run_failed"},
        "Its email could not be sent (it is tried again every morning)": {"email": "send_failed"},
        "No new run for 25 h (last 18 Nov 06:55)": {"finished_at": "2026-11-18T06:55:00+08:00", "list_of": "2026-11-18"},
        "No new run for 2 days (last 17 Nov 06:55)": {"finished_at": "2026-11-17T06:55:00+08:00", "list_of": "2026-11-17"},
        "Its status file is missing or unreadable": {"schema": "x"},
    }

    @staticmethod
    def event(**changes):
        return checker_event(dict(healthy_obs(), auto_sync_list_status=auto_sync_status(**changes)), expected=dict(settings()["expected"], auto_sync_list="on"))

    def test_every_reason_reaches_the_email_in_plain_words(self):
        events = [self.event(**changes) for changes in self.CASES.values()]
        for event, out in zip(events, validate(*events)):
            self.assertEqual((out["valid"], out.get("event")), (True, event), out)
        seen = {r for event in events for e in event["jobs"] if e["job"] == "auto_sync_list" for r in e["reasons"]}
        self.assertEqual(seen | {"pause_expired"}, set(health.REASONS["auto_sync_list"]))
        for words, event in zip(self.CASES, events):
            plan = judge_plan(event)
            verdict = next(e["verdict"] for e in event["jobs"] if e["job"] == "auto_sync_list")
            self.assertEqual(problem_lines(plan), ["- Auto-sync list | %s | 19 Nov | %s" % (verdict, words)])
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, checked)
            self.assertEqual(rendered(decided)[0], "")

    def test_a_good_morning_is_not_mentioned(self):
        plan = judge_plan(self.event())
        self.assertEqual((problem_lines(plan), plan["send"]), ([], False))

    def test_a_failed_run_must_say_its_code(self):
        event = self.event(**self.FAILED)
        for detail in (None, "Read failed", "item_10042"):
            next(e for e in event["jobs"] if e["job"] == "auto_sync_list")["detail"] = detail
            self.assertEqual(validate(event), [{"valid": False, "reason": "HEALTH_DETAIL"}])

    def test_dead_man_retry_names_the_job(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "WARN", "watched": 14, "problems": 1,
               "fail_jobs": "", "warn_jobs": "auto_sync_list", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("WARN  Auto-sync list.", "\n".join(result["out"][0]["json"]["mail"]["lines"]))


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class MemberWatchTests(unittest.TestCase):
    """#268 rows 145, 185 and 91: the members a person has to look at, in the first email after the weekly check."""

    MONDAY = datetime(2026, 11, 16, 7, 30, tzinfo=SGT)
    AT = int(MONDAY.timestamp() * 1000)

    @classmethod
    def event(cls, now=MONDAY, **changes):
        obs = dict(monday_obs(), member_watch_status=member_watch_status(**changes))
        return checker_event(obs, now=now, expected=dict(settings()["expected"], member_watch="on"))

    def plan(self, event):
        plan = judge_plan(event, now_ms=int(datetime.fromisoformat(event["checked_at"]).timestamp() * 1000))
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        code, text, html = rendered(decided)
        self.assertEqual(code, "")
        return plan, text, html

    def test_the_monday_email_lists_them(self):
        plan, text, html = self.plan(self.event())
        report = plan["mail"]["report"]
        self.assertTrue(plan["send"])
        self.assertEqual((report["status"], report["title"]), ("OK", "All 13 jobs OK, Mon 16 Nov"))  # not a problem of a job
        self.assertEqual(report["headline"], "All 13 watched jobs are OK. 8 members to look at, listed below.")
        self.assertEqual(report["next"], FORWARD)
        self.assertEqual([(s["heading"], [c["label"] for c in s["columns"]], [r["cells"] for r in s["rows"]]) for s in report["sections"][1:]], [
            ("3 linked members whose details no longer match", ["Online, last 3 digits", "Shop, last 3 digits", "What is not the same"],
             [["001", "101", "Phone"], ["002", "102", "Phone, email"], ["003", "-", "Another record fits as well"]]),
            ("5 online customers without a clear member record", ["Why", "Customers"],
             [["No phone", "3"], ["Older sign-up that was never linked", "1"], ["Linked to more than one record", "1"]])])
        for words in ("Phone, email", "Older sign-up that was never linked"):
            self.assertIn(words, text)
            self.assertIn(words, html)
        fallback = "\n".join(plan["mail"]["lines"])
        self.assertIn("3 linked members whose details no longer match: 001 | 101 | Phone; 002 | 102 | Phone, email", fallback)
        self.assertIn("Next: " + FORWARD, fallback)

    def test_nobody_to_look_at_adds_nothing(self):
        good = member_watch_status()
        event = self.event(pairs=dict(good["pairs"], to_look_at=0, listed=[]), count=dict(good["count"], to_look_at=0, classes={}, linked_twice=0))
        self.assertEqual(event["member_watch"], {"pairs": 0, "listed": [], "customers": 0, "linked_twice": 0, "classes": []})
        plan, _text, _html = self.plan(event)
        self.assertEqual((len(plan["mail"]["report"]["sections"]), "next" in plan["mail"]["report"]), (1, False))
        self.assertNotIn("look at", plan["mail"]["report"]["headline"])

    def test_more_than_ten_pairs_every_reason_and_a_problem_on_the_same_day(self):
        good = member_watch_status()
        pair = {"customer": "007", "member": "107", "differs": ["phone", "email"]}
        rules = health.MemberWatchRules
        differs = [{**pair, "differs": [code]} for code in rules.differs]
        event = self.event(pairs=dict(good["pairs"], to_look_at=14, listed=differs + [pair] * 4),
                           count=dict(good["count"], to_look_at=len(rules.classes), classes=dict.fromkeys(rules.classes, 1), linked_twice=0))
        next(j for j in event["jobs"] if j["job"] == "drive_folder").update(verdict="FAIL", reasons=["folder_missing"], since="2026-11-16")
        plan, _text, html = self.plan(event)
        report = plan["mail"]["report"]
        self.assertEqual(report["next"], FORWARD)
        self.assertEqual(report["sections"][1]["rows"][-1]["cells"], ["and 4 more", "", ""])
        self.assertEqual(len(report["sections"][1]["rows"]), 11)
        cells = [row["cells"] for section in report["sections"][1:] for row in section["rows"]]
        self.assertFalse([row for row in cells if "undefined" in " ".join(row)])
        self.assertEqual(sum(int(number) for _why, number in cells[11:]), len(rules.classes))  # two codes share one reason
        self.assertIn("and 4 more", html)
        self.assertEqual(plan["mail"]["lines"][-1], RULE)

    def test_the_reasons_of_the_job_in_plain_words(self):
        good = member_watch_status()
        cases = {
            "The members could not be counted or compared (shopify_transport_failed)": dict(count=None, count_code="shopify_transport_failed"),
            "The 05:00 look has not compared the linked members since the day before yesterday, so that list may be out of date":
                dict(pairs=dict(good["pairs"], compared_at="2026-11-13T05:00")),
            "No new run for 7 days (last 9 Nov 06:22)": dict(finished_at="2026-11-09T06:21:40+08:00", pairs=dict(good["pairs"], compared_at="2026-11-09T05:00")),
            "No new run for 14 days (last 2 Nov 06:22)": dict(finished_at="2026-11-02T06:21:40+08:00", pairs=dict(good["pairs"], compared_at="2026-11-02T05:00")),
            "Its status file is missing or unreadable": {"schema": "x"},
        }
        seen = {"pause_expired"}
        for words, changes in cases.items():
            event = self.event(**changes)
            verdict, reasons = next((e["verdict"], e["reasons"]) for e in event["jobs"] if e["job"] == "member_watch")
            seen.update(reasons)
            self.assertEqual(problem_lines(self.plan(event)[0]), ["- Weekly member check | %s | 16 Nov | %s" % (verdict, words)])
        self.assertEqual(seen, set(health.REASONS["member_watch"]))

    def test_a_late_run_is_told_on_tuesday_and_never_again(self):
        late = dict(finished_at="2026-11-16T10:05:00+08:00")
        tuesday, wednesday = (self.event(now=self.MONDAY + timedelta(days=days), **late) for days in (1, 2))
        self.assertTrue(self.plan(tuesday)[0]["send"])
        self.assertNotIn("member_watch", wednesday)
        self.assertFalse(self.plan(wednesday)[0]["send"])

    def test_only_the_closed_shape_is_taken(self):
        event = self.event()
        (out,) = validate(event, now_ms=self.AT)
        self.assertEqual((out["valid"], out["event"]), (True, event))

        def broken(change):
            body = json.loads(json.dumps(event))
            change(body["member_watch"])
            return body
        bad = [broken(change) for change in (
            lambda w: w.update(name="Alpha"), lambda w: w.pop("classes"), lambda w: w.update(pairs=2), lambda w: w.update(pairs="3"), lambda w: w.update(linked_twice=-1),
            lambda w: w["listed"][0].update(customer="1001"), lambda w: w["listed"][0].update(member="12345678"), lambda w: w["listed"][0].update(member="<b>"),
            lambda w: w["listed"][0].update(differs=[]), lambda w: w["listed"][1].update(differs=["email", "phone"]), lambda w: w["listed"][0].update(differs=["alpha@example.com"]),
            lambda w: w["listed"][0].update(ref="c-1"), lambda w: w.update(customers=5), lambda w: w["classes"].reverse(), lambda w: w["classes"][0].update(code="other"),
            lambda w: w["classes"].append({"code": "gap", "count": 0}))]
        bad += [{**event, "member_watch": None}, {**event, "member_watch": []},
                {**checker_event(monday_obs(), now=self.MONDAY), "member_watch": event["member_watch"]}]  # the job is not on
        self.assertEqual(validate(*bad, now_ms=self.AT), [{"valid": False, "reason": "HEALTH_WATCH"}] * len(bad))


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class ItemImportWorkflowsTests(unittest.TestCase):
    """#546 row 64: the item import's three workflows. They keep no failed run, so what counts is: are they on, does each name
    its error workflow, and when did the emails last run through?"""

    READER, EMAILS, ALERT = "wfItemReader01", "wfItemEmails01", "wfItemAlert001"
    IDS = {"REPLACE_WITH_ITEM_SHEET_READER_WORKFLOW_ID": READER, "REPLACE_WITH_ITEM_IMPORT_EMAILS_WORKFLOW_ID": EMAILS,
           "REPLACE_WITH_ITEM_IMPORT_ERROR_ALERT_WORKFLOW_ID": ALERT}
    LINKED = {"errorWorkflow": ALERT, "saveDataErrorExecution": "none"}
    FRESH = [{"id": 1, "name": "item_import", "checked_at": "2026-11-18T23:23:00.000Z"}]

    def setUp(self):
        self.bound = configured_workflow({**CONFIGURED, **self.IDS})
        self.addCleanup(lambda: Path(self.bound).unlink(missing_ok=True))

    def live(self, **changes):
        """The n8n list: reader, emails and error alert as they should be; `None` takes one out."""
        three = {self.READER: {"active": True, "settings": self.LINKED}, self.EMAILS: {"active": True, "settings": self.LINKED}, self.ALERT: {"active": True}}
        for name, change in changes.items():
            key = getattr(self, name)
            three[key] = None if change is None else {**three[key], **change}
        return WORKFLOWS_ALL + [{"id": key, "name": "fake", **one} for key, one in three.items() if one is not None]

    def plan(self, workflows=None, item_emails=None, state="on", workflow=None, **reads):
        event = checker_event(expected=dict(settings()["expected"], item_import=state))
        reads = judge_reads(workflows=self.live() if workflows is None else workflows, item_emails=self.FRESH if item_emails is None else item_emails, **reads)
        return judge_plan(event, reads, workflow=workflow or self.bound)

    def test_each_thing_that_is_wrong(self):
        unlinked = "FAIL | 19 Nov | No alert comes when a run breaks off, the error workflow is not set: "
        unread = "WARN | 19 Nov | The time of its last email check could not be read"
        at = lambda time: [{**self.FRESH[0], "checked_at": time}]  # noqa: E731
        for name, changes, wrong in (
                ("all good", {}, None),
                ("an hour old", {"item_emails": at("2026-11-18T22:30:00.000Z")}, None),
                ("older", {"item_emails": at("2026-11-18T22:23:00.000Z")}, "WARN | 19 Nov | The emails workflow has not run through for 67 min (last 06:23)"),
                ("never", {"item_emails": [{}]}, "WARN | 19 Nov | The emails workflow has not run yet"),
                ("unreadable", {"item_emails": {"raw": [{"json": {"error": "Data table not found"}}]}}, unread),
                ("input handed on", {"item_emails": [{"check_name": "no_stock", "ran_at": "2026-11-18T23:20:00.000Z"}]}, unread),
                ("no time", {"item_emails": at(None)}, unread),
                ("reader off", {"workflows": self.live(READER={"active": False})}, "FAIL | 19 Nov | Inactive: sheet reader"),
                ("emails gone", {"workflows": self.live(EMAILS=None)}, "FAIL | 19 Nov | Not found: emails"),
                ("alert off", {"workflows": self.live(ALERT={"active": False})}, "FAIL | 19 Nov | Inactive: error alert"),
                ("link cleared", {"workflows": self.live(EMAILS={"settings": {"saveDataErrorExecution": "none"}})}, unlinked + "emails"),
                ("link elsewhere", {"workflows": self.live(READER={"settings": {**self.LINKED, "errorWorkflow": "wfOther"}})}, unlinked + "sheet reader"),
                ("failed runs kept again", {"workflows": self.live(READER={"settings": {**self.LINKED, "saveDataErrorExecution": "all"}}, EMAILS={"settings": None})},
                 unlinked + "sheet reader, emails")):
            with self.subTest(name):
                plan = self.plan(**changes)
                self.assertEqual(job_lines(plan, "Item import"), [] if wrong is None else ["- Item import | " + wrong])
                self.assertEqual(plan["row"]["verdict"], "OK" if wrong is None else wrong[:4])
                if wrong:
                    self.assertIs(through_sender(plan)[0]["valid"], True)

    def test_nothing_is_said_before_the_switch_on(self):
        # The export as it is: no ID filled in, no table, and the checker's settings say `not_installed`.
        for state in ("not_installed", "off"):
            for item_emails in ([{}], {"raw": [{"json": {"error": "Data table not found"}}]}):
                plan = self.plan(workflows=WORKFLOWS_ALL, item_emails=item_emails, state=state, workflow=configured_path())
                self.assertEqual((plan["row"]["verdict"], plan["send"], problem_lines(plan)), ("OK", False, []))
        # Switched on without its IDs: never a silent OK.
        self.assertEqual(job_lines(self.plan(workflow=configured_path()), "Item import"),
                         ["- Item import | WARN | 19 Nov | Some workflow IDs are not set in XB Daily Health"])

    def test_the_exports_have_what_is_asked_of_them(self):
        folder = ROOT / "n8n-workflows"
        for name in ("item_sheet_reader", "item_results_mail"):
            own = load(folder / (name + ".workflow.json"))["settings"]
            self.assertEqual({k: own[k] for k in self.LINKED}, {**self.LINKED, "errorWorkflow": "REPLACE_WITH_ITEM_IMPORT_ERROR_ALERT_WORKFLOW_ID"})
        emails = load(folder / "item_results_mail.workflow.json")
        (saved,) = [n["parameters"]["columns"]["value"] for n in emails["nodes"] if n["name"] == "Save Before Sending"]
        self.assertIn("checked_at", saved)

    def test_dead_man_retry_names_both_jobs(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "FAIL", "watched": 14, "problems": 2,
               "fail_jobs": "item_import", "warn_jobs": "item_poster", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        lines = "\n".join(result["out"][0]["json"]["mail"]["lines"])
        for words in ("FAIL  Item import.", "WARN  Item poster."):
            self.assertIn(words, lines)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class CourierStatementsEmailTests(unittest.TestCase):
    """#342 S2: the courier statements job from the real checker, through Validate, Judge and the sender."""

    def test_validate_accepts_every_courier_event_from_the_checker(self):
        events = [courier_judge(), courier_judge(expected=json.loads(json.dumps(settings()["expected"])))]
        events += [courier_judge(status) for status in COURIER_REASON_STATUS.values()]
        events.append(courier_judge(COURIER_FAIL_STATUS, records=COURIER_FAIL_RECORDS))
        events.append(courier_judge(COURIER_FAIL_STATUS, pauses=[{"job": "courier_statements",
                                                                  "until": "2026-11-20T18:00",
                                                                  "reason_code": "maintenance"}]))
        # The worst case: every FAIL reason with its detail, and the count.
        events.append(courier_judge(courier_status(
            finished_at="2026-11-16T09:31:07+08:00", code="LL_GUARD_BLOCKED", action="download", exit=30,
            last_filed_month=None, missed_months=120),
            pauses=[{"job": "courier_statements", "until": "2026-11-18T18:00", "reason_code": "maintenance"}]))
        self.assertEqual(len(events[0]["jobs"]), 34)
        for event, out in zip(events, validate(*events)):
            self.assertIs(out["valid"], True, out)
            self.assertEqual(out["event"], event)
        self.assertEqual({r for e in events for r in next(j for j in e["jobs"]
                                                          if j["job"] == "courier_statements")["reasons"]},
                         set(health.REASONS["courier_statements"]))

    def test_unknown_reasons_old_events_and_bad_details_are_refused(self):
        stopped = courier_judge(COURIER_REASON_STATUS["run_stopped"])

        def changed(base, mutate):
            event = json.loads(json.dumps(base))
            mutate(event)
            return event

        def job(event, name="courier_statements"):
            return next(e for e in event["jobs"] if e["job"] == name)

        base = courier_judge()
        cases = {
            # The event before this change (16 jobs, no courier_statements).
            "HEALTH_JOBS": [changed(base, lambda e: e["jobs"].remove(job(e)))],
            # An unknown reason, or another job's reason, gets 400.
            "HEALTH_REASONS": [changed(base, lambda e: job(e).update(reasons=["courier_exploded"], verdict="FAIL",
                                                                     since="2026-11-19")),
                               changed(base, lambda e: job(e).update(reasons=["run_refused"], verdict="FAIL",
                                                                     since="2026-11-19", detail="ll_layout_drift")),
                               changed(base, lambda e: job(e, "drive_mirror").update(
                                   reasons=["statement_missing"], verdict="FAIL", since="2026-11-19"))],
            "HEALTH_DETAIL": [
                changed(stopped, lambda e: job(e).update(detail=None)),                 # a stop without its code
                changed(stopped, lambda e: job(e).update(detail="LL_LAYOUT_DRIFT")),    # not the code form
                changed(stopped, lambda e: job(e).update(detail="drift at 2026")),
                changed(base, lambda e: job(e).update(detail="ll_layout_drift")),       # OK job
                changed(courier_judge(COURIER_REASON_STATUS["sign_in_needed"]),
                        lambda e: job(e).update(detail="ll_sign_in_needed")),           # not run_stopped
            ],
        }
        flat = [(reason, body) for reason, bodies in cases.items() for body in bodies]
        for (reason, body), out in zip(flat, validate(*[b for _, b in flat])):
            with self.subTest(reason=reason, body=str(body)[:80]):
                self.assertEqual(out, {"valid": False, "reason": reason})

    def test_golden_fail_day(self):
        # Thu 19 Nov: the portal page changed on Tue, so October's statement was never fetched. One row, FAIL,
        # since 17 Nov, with the stop code.
        plan = judge_plan(courier_judge(COURIER_FAIL_STATUS, records=COURIER_FAIL_RECORDS))
        report = plan["mail"]["report"]
        self.assertEqual((report["title"], report["status"], report["headline"], report["next"], report["notes"]),
                         ("1 of 13 jobs needs a look, Thu 19 Nov", "FAIL", "Courier statements failed.", FORWARD,
                          [COURIER_NOTE]))
        self.assertEqual(table_rows(plan)[0], ["Courier statements", "FAIL", "17 Nov", COURIER_FAIL_SENTENCE])
        self.assertEqual(problem_lines(plan), ["- Courier statements | FAIL | 17 Nov | " + COURIER_FAIL_SENTENCE])
        self.assertEqual((plan["mail"]["severity"], plan["mail"]["short"], plan["send"]),
                         ("ERROR", "FAIL 1 jobs 2026-11-19", True))
        self.assertEqual(plan["row"]["fail_jobs"], "courier_statements")
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 of 13 Jobs Needs a Look, Thu 19 Nov")
        code, text, html = rendered(decided)
        self.assertEqual(code, "")
        self.assertIn("- Courier statements | FAIL | 17 Nov | " + COURIER_FAIL_SENTENCE, text.split("\n"))
        self.assertIn("ll_layout_drift", html)

    def test_golden_sign_in_and_missed_month_rows(self):
        plan = judge_plan(courier_judge(COURIER_REASON_STATUS["sign_in_needed"]))
        report = plan["mail"]["report"]
        self.assertEqual((report["title"], report["status"], report["headline"]),
                         ("1 of 13 jobs needs a look, Thu 19 Nov", "WARN", "Courier statements needs a look."))
        self.assertEqual(problem_lines(plan), ["- Courier statements | WARN | 19 Nov | " + COURIER_SIGN_IN_SENTENCE])
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertEqual(rendered(decided)[0], "")
        plan = judge_plan(courier_judge(COURIER_REASON_STATUS["months_missed"]))
        self.assertEqual(problem_lines(plan), ["- Courier statements | WARN | 19 Nov | 2 older statement month(s) are "
                                               "no longer listed and were not filed"])
        plan = judge_plan(courier_judge(COURIER_REASON_STATUS["copy_failed"]))
        self.assertEqual(problem_lines(plan), ["- Courier statements | WARN | 19 Nov | A filed statement is not in the "
                                               "shared drive folder yet (each daily run tries again)"])
        # A normal morning: no row, and an OK weekday sends nothing.
        plan = judge_plan(courier_judge())
        self.assertIs(plan["send"], False)
        self.assertEqual(problem_lines(plan), [])

    def test_every_courier_reason_renders_inside_the_sender_limits(self):
        event = courier_judge()
        e = next(j for j in event["jobs"] if j["job"] == "courier_statements")
        reasons = list(health.REASONS["courier_statements"])
        for start in range(0, len(reasons), 3):
            chosen = reasons[start:start + 3] + (["run_stopped"] if "run_stopped" not in reasons[start:start + 3] else [])
            e.update(reasons=sorted(chosen, key=lambda r: (health.REASONS["courier_statements"][r] != "FAIL",
                                                           reasons.index(r))),
                     verdict="FAIL", since="2026-11-05", age_min=1000000, exit=None, count=10000, detail="x" * 80)
            plan = judge_plan(event)
            for line in plan["mail"]["lines"]:
                self.assertLessEqual(len(line), 300)
                self.assertRegex(line, r"^[\x20-\x7E]*$")
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, (chosen, checked))
            self.assertEqual(rendered(decided)[0], "")

    def test_dead_man_retry_names_courier_statements(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "WARN", "watched": 13, "problems": 1,
               "fail_jobs": "", "warn_jobs": "courier_statements", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("WARN  Courier statements. Next: forward this email to Claude.",
                      result["out"][0]["json"]["mail"]["lines"])


POSTER_FAIL_RECORDS = {d: record(d, {"ap_poster": "FAIL"}) for d in ("2026-11-17", "2026-11-18")}
POSTER_NIGHT_SENTENCE = ("AutoCount refused the login at the night retry (2 night(s)): licence full, or AutoCount left "
                         "open overnight")
POSTER_NOTE = "Not watched: 21 jobs. " + RULE
# The fixed sentence of each AP poster reason (G0 plan 4.4; #117 AUTOPOST S3), as the owner reads it.
POSTER_SENTENCES = {
    "status_missing": "Its status file is missing or unreadable",
    "last_run_too_old": "No new run for 2 h (last 05:29)",
    "run_failed": "A run failed and stopped in the last 24 h (the approvals wait in the queue)",
    "login_refused_night": "AutoCount refused the login at the night retry (1 night(s)): licence full, or AutoCount "
                           "left open overnight",
    "login_hold_overnight": "An AutoCount login refused on an earlier day was not retried at night (the night run "
                            "failed first, or did not run)",
    "readback_mismatch": "A posted or undone PI did not read back as expected in AutoCount: check it by hand",
    "posted_after_bridge_error": "A PI was posted although AutoCount answered with an error: check it by hand",
    "more_than_one_pi_with_marker": "More than one PI carries the same poster marker (a possible double post)",
    "undo_failed": "An undo could not be made in AutoCount",
    "last_run_old": "No new run for 56 min (last 06:34)",
    "stopped": "Its STOP file is on, so it posts nothing",
    "poster_locked": "The last run found another run still holding the lock",
    "poster_problems": "An AutoCount call or an undo had a problem in the last 24 h (no answer, time-out, unclear "
                       "answer, unknown AutoCount build or code)",
}


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class ApPosterEmailTests(unittest.TestCase):
    """#117 AUTOPOST S3: the AP poster job from the real checker, through Validate, Judge and the sender."""

    def test_validate_accepts_every_poster_event_from_the_checker(self):
        events = [poster_judge(), poster_judge(expected=json.loads(json.dumps(settings()["expected"])))]
        events += [poster_judge(status) for status in POSTER_REASON_STATUS.values()]
        events.append(poster_judge(POSTER_REASON_STATUS["login_refused_night"], records=POSTER_FAIL_RECORDS))
        events.append(poster_judge(poster_failed(), pauses=[{"job": "ap_poster", "until": "2026-11-20T18:00",
                                                             "reason_code": "vm_work"}]))
        # The worst case: an expired pause, six reasons and the largest count.
        events.append(poster_judge(poster_status(
            finished_at="2026-11-18T07:00:00+08:00", exit=2, result="attention", attention__readback_mismatch=1,
            attention__undo_failed=1, attention__bridge_timeout=1,
            login_hold={"since": "2026-10-01", "night_failures": 10 ** 6}),
            pauses=[{"job": "ap_poster", "until": "2026-11-18T18:00", "reason_code": "maintenance"}]))
        self.assertEqual(len(events[0]["jobs"]), 34)
        for event, out in zip(events, validate(*events)):
            self.assertIs(out["valid"], True, out)
            self.assertEqual(out["event"], event)
        self.assertEqual({r for e in events for r in next(j for j in e["jobs"] if j["job"] == "ap_poster")["reasons"]},
                         set(health.REASONS["ap_poster"]))

    def test_unknown_reasons_old_events_and_details_are_refused(self):
        def changed(base, mutate):
            event = json.loads(json.dumps(base))
            mutate(event)
            return event

        def job(event, name="ap_poster"):
            return next(e for e in event["jobs"] if e["job"] == name)

        base = poster_judge()
        night = poster_judge(POSTER_REASON_STATUS["login_refused_night"])
        cases = {
            # The event before this change (17 jobs, no ap_poster): the live checker until the one-step update.
            "HEALTH_JOBS": [changed(base, lambda e: e["jobs"].remove(job(e)))],
            # The job in the wrong place.
            "HEALTH_JOB": [changed(base, lambda e: e["jobs"].insert(0, e["jobs"].pop(e["jobs"].index(job(e)))))],
            # An unknown reason, the plain attention code, or another job's reason gets 400.
            "HEALTH_REASONS": [changed(base, lambda e: job(e).update(reasons=["poster_exploded"], verdict="FAIL",
                                                                     since="2026-11-19")),
                               changed(base, lambda e: job(e).update(reasons=["ac2_login_refused"], verdict="WARN",
                                                                     since="2026-11-19")),
                               changed(base, lambda e: job(e).update(reasons=["run_refused"], verdict="FAIL",
                                                                     since="2026-11-19")),
                               changed(base, lambda e: job(e, "drive_mirror").update(
                                   reasons=["login_refused_night"], verdict="FAIL", since="2026-11-19"))],
            # The poster job carries no detail code.
            "HEALTH_DETAIL": [changed(night, lambda e: job(e).update(detail="ac2_login_refused"))],
        }
        flat = [(reason, body) for reason, bodies in cases.items() for body in bodies]
        for (reason, body), out in zip(flat, validate(*[b for _, b in flat])):
            with self.subTest(reason=reason, body=str(body)[:80]):
                self.assertEqual(out, {"valid": False, "reason": reason})

    def test_golden_night_refusal_day(self):
        # Thu 19 Nov: the night retries on Wed and Thu were refused (seats full). One row, FAIL, since 17 Nov.
        status = poster_status(exit=2, result="attention", attention__ac2_login_refused=1,
                               login_hold={"since": "2026-11-17", "night_failures": 2}, rows__waiting_login=3)
        plan = judge_plan(poster_judge(status, records=POSTER_FAIL_RECORDS))
        report = plan["mail"]["report"]
        self.assertEqual((report["title"], report["status"], report["headline"], report["next"], report["notes"]),
                         ("1 of 13 jobs needs a look, Thu 19 Nov", "FAIL", "AP poster failed.", FORWARD, [POSTER_NOTE]))
        self.assertEqual(table_rows(plan)[0], ["AP poster", "FAIL", "17 Nov", POSTER_NIGHT_SENTENCE])
        self.assertEqual(problem_lines(plan), ["- AP poster | FAIL | 17 Nov | " + POSTER_NIGHT_SENTENCE])
        self.assertEqual((plan["mail"]["severity"], plan["mail"]["short"], plan["send"]),
                         ("ERROR", "FAIL 1 jobs 2026-11-19", True))
        self.assertEqual(plan["row"]["fail_jobs"], "ap_poster")
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 of 13 Jobs Needs a Look, Thu 19 Nov")
        code, text, _ = rendered(decided)
        self.assertEqual(code, "")
        self.assertIn("- AP poster | FAIL | 17 Nov | " + POSTER_NIGHT_SENTENCE, text.split("\n"))

    def test_a_daytime_hold_sends_nothing(self):
        # Owner rule (email only on errors to fix): a refused login by day waits for the night retry, no email.
        status = poster_status(exit=2, result="attention", attention__ac2_login_refused=3,
                               login_hold={"since": "2026-11-19", "night_failures": 0}, rows__waiting_login=3)
        plan = judge_plan(poster_judge(status))
        self.assertIs(plan["send"], False)
        self.assertEqual(problem_lines(plan), [])

    def test_every_reason_has_its_fixed_sentence(self):
        self.assertEqual(set(POSTER_SENTENCES), set(health.REASONS["ap_poster"]) - {"pause_expired"})
        for reason, status in POSTER_REASON_STATUS.items():
            with self.subTest(reason=reason):
                plan = judge_plan(poster_judge(status))
                verdict = health.REASONS["ap_poster"][reason]
                self.assertEqual(problem_lines(plan), ["- AP poster | %s | 19 Nov | %s" % (verdict,
                                                                                            POSTER_SENTENCES[reason])])
        # The AP poster's run_failed reads as the poster's; the exports keep their own sentence.
        obs = healthy_obs()
        obs["stock_status"]["status"] = "failed"
        plan = judge_plan(checker_event(obs))
        self.assertEqual(problem_lines(plan), ["- AC2 hourly stock export | WARN | 19 Nov | The last run failed (the "
                                               "previous good export is still in place)"])

    def test_every_poster_reason_renders_inside_the_sender_limits(self):
        event = poster_judge()
        e = next(j for j in event["jobs"] if j["job"] == "ap_poster")
        reasons = list(health.REASONS["ap_poster"])
        for start in range(0, len(reasons), 2):
            chosen = reasons[start:start + 2]
            e.update(reasons=sorted(chosen, key=lambda r: (health.REASONS["ap_poster"][r] != "FAIL", reasons.index(r))),
                     verdict="FAIL" if any(health.REASONS["ap_poster"][r] == "FAIL" for r in chosen) else "WARN",
                     since="2026-11-05", age_min=1000000, exit=None, count=10000, detail=None)
            plan = judge_plan(event)
            for line in plan["mail"]["lines"]:
                self.assertLessEqual(len(line), 300)
                self.assertRegex(line, r"^[\x20-\x7E]*$")
            checked, decided = through_sender(plan)
            self.assertIs(checked["valid"], True, (chosen, checked))
            self.assertEqual(rendered(decided)[0], "")

    def test_dead_man_retry_names_the_ap_poster(self):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "FAIL", "watched": 13, "problems": 1,
               "fail_jobs": "ap_poster", "warn_jobs": "", "email": "send_failed", "code": ""}
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": [row], "now_ms": DeadManTests.AT}])
        self.assertTrue(result["ok"], result)
        self.assertIn("FAIL  AP poster. Next: forward this email to Claude.", result["out"][0]["json"]["mail"]["lines"])


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class DeadManTests(unittest.TestCase):
    AT = int(datetime(2026, 11, 20, 8, 15, tzinfo=SGT).timestamp() * 1000)

    def decide(self, items):
        (result,) = run_cases([{"workflow": str(WORKFLOW), "node": DEADMAN, "items": items, "now_ms": self.AT}])
        self.assertTrue(result["ok"], result)
        return result["out"]

    def test_a_check_row_for_today_means_silence(self):
        self.assertEqual(self.decide([{"date": "2026-11-20", "kind": "check", "verdict": "OK"}]), [])

    def test_no_report_today_mails_one_fail(self):
        for items in ([{}], [{"date": "2026-11-19", "kind": "check"}], [{"date": "2026-11-20", "kind": "deadman"}]):
            (item,) = self.decide(items)
            plan = item["json"]
            self.assertEqual(plan["mail"]["short"], "FAIL 1 jobs 2026-11-20")
            self.assertEqual(plan["mail"]["lines"][2], "FAIL  Health checker: it did not report today (server task, PC "
                             "asleep, or webhook), since 20 Nov. Next: forward this email to Claude.")
            self.assertEqual(plan["row"], {"date": "2026-11-20", "kind": "deadman", "verdict": "FAIL", "watched": 1,
                                           "problems": 1, "fail_jobs": "checker", "warn_jobs": ""})
            checked, decided = through_sender(plan)
            self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 Job Needs a Look, 20 Nov 2026")

    def test_an_unreadable_run_log_still_mails(self):
        (item,) = self.decide({"raw": [{"json": {"error": "Data table not found"}}]})
        self.assertIn("could not be read", item["json"]["mail"]["lines"][2])

    @staticmethod
    def check(email, **changes):
        row = {"date": "2026-11-20", "kind": "check", "verdict": "FAIL", "watched": 11, "problems": 3,
               "fail_jobs": "ac2_stock_export,energygrid_daily_bills", "warn_jobs": "drive_mirror", "email": email}
        row.update(changes)
        return row

    def test_a_failed_0730_email_is_retried_once_at_0815(self):
        # #288 T2: the retry fires exactly when today's due email did not go out.
        for email in SEND_FAILURES:
            with self.subTest(email=email):
                (item,) = self.decide([self.check(email)])
                plan = item["json"]
                self.assertIs(plan["send"], True)
                self.assertEqual(plan["mail"], {"severity": "ERROR", "short": "FAIL 3 jobs 2026-11-20", "lines": [
                    "The 07:30 health email could not be sent (%s). This is the 08:15 retry." % email,
                    "",
                    "FAIL  AC2 hourly stock export, EnergyGrid daily bills. Next: forward this email to Claude.",
                    "WARN  Drive mirror. Next: forward this email to Claude.",
                    "",
                    "Full detail: health_2026-11-20.json on the server PC.",
                    "No [ Daily Health ] email on a Monday by 09:00 means the checker is down: tell Claude.",
                ]})
                self.assertEqual(plan["row"], {"date": "2026-11-20", "kind": "retry", "verdict": "FAIL", "watched": 11,
                                               "problems": 3, "fail_jobs": "ac2_stock_export,energygrid_daily_bills",
                                               "warn_jobs": "drive_mirror"})
                checked, decided = through_sender(plan)
                self.assertIs(checked["valid"], True, checked)
                self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 3 Jobs Need a Look, 20 Nov 2026")

    def test_a_row_from_before_the_member_summary_removal_retries_without_it(self):
        # A check row written before 6 Dec 2026 can still name member_sync_summary: the retry drops the
        # unknown id (closed labels) and keeps the rest.
        (item,) = self.decide([self.check("send_failed", fail_jobs="member_sync_summary,ac2_stock_export")])
        plan = item["json"]
        self.assertIn("FAIL  AC2 hourly stock export. Next: forward this email to Claude.", plan["mail"]["lines"])
        self.assertEqual(plan["row"]["fail_jobs"], "ac2_stock_export")
        self.assertNotIn("ember sync", "\n".join(plan["mail"]["lines"]))

    def test_never_for_sent_or_not_due_and_never_twice(self):
        quiet = [
            [self.check("sent")],
            [self.check("not_due", verdict="OK", problems=0, fail_jobs="", warn_jobs="")],
            [self.check("folded")],
            # A re-run that went out after a failed one.
            [self.check("sent"), self.check("send_failed")],
            # Already retried today (whatever its outcome): never twice.
            [{"date": "2026-11-20", "kind": "retry", "email": "send_failed"}, self.check("send_failed")],
            [{"date": "2026-11-20", "kind": "retry", "email": "sent"}, self.check("send_failed")],
        ]
        for rows in quiet:
            with self.subTest(rows=[(r["kind"], r["email"]) for r in rows]):
                self.assertEqual(self.decide(rows), [])
        # Yesterday's failed email is the Judge's next-morning line, not an 08:15 retry today.
        (item,) = self.decide([self.check("send_failed", date="2026-11-19")])
        self.assertEqual(item["json"]["row"]["kind"], "deadman")

    def test_the_retry_of_a_monday_heartbeat_and_of_a_broken_check(self):
        (item,) = self.decide([self.check("send_failed", verdict="OK", watched=11, problems=0, fail_jobs="",
                                          warn_jobs="")])
        plan = item["json"]
        self.assertEqual((plan["mail"]["severity"], plan["mail"]["short"]), ("INFO", "OK 11 jobs 2026-11-20"))
        self.assertEqual(plan["mail"]["lines"][2], "OK    all 11 watched jobs, Fri 20 Nov 2026 08:15 SGT.")
        self.assertTrue(through_sender(plan)[0]["valid"])
        (item,) = self.decide([self.check("send_failed", watched=1, problems=1, fail_jobs="checker", warn_jobs="")])
        self.assertEqual(item["json"]["mail"]["short"], "FAIL 1 jobs 2026-11-20")
        self.assertIn("FAIL  Health checker. Next: forward this email to Claude.", item["json"]["mail"]["lines"])

    def test_row_values_reach_the_retry_only_as_closed_labels_and_counts(self):
        (item,) = self.decide([self.check("send_failed", verdict="<b>BAD</b>", watched="12", problems=-4,
                                          fail_jobs="ac2_stock_export,Free Text Here", warn_jobs=None)])
        plan = item["json"]
        self.assertEqual(plan["mail"]["short"], "FAIL 1 jobs 2026-11-20")
        self.assertEqual(plan["row"], {"date": "2026-11-20", "kind": "retry", "verdict": "FAIL", "watched": 0,
                                       "problems": 0, "fail_jobs": "ac2_stock_export", "warn_jobs": ""})
        text = "\n".join(plan["mail"]["lines"])
        self.assertNotIn("Free Text", text)
        self.assertNotIn("<b>", text)
        self.assertTrue(through_sender(plan)[0]["valid"])
        # A verdict with no readable job ids still says how many.
        (item,) = self.decide([self.check("send_failed", fail_jobs="", warn_jobs="")])
        self.assertIn("FAIL  3 job(s). Next: forward this email to Claude.", item["json"]["mail"]["lines"])
        self.assertNotIn("see the record", json.dumps(load()))


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to evaluate the expressions")
class ExpressionTests(unittest.TestCase):
    def evaluate(self, node, name, cases):
        workflow = load()
        params = next(n for n in workflow["nodes"] if n["name"] == node)["parameters"]
        expression = next(a["value"] for a in params["assignments"]["assignments"] if a["name"] == name)
        self.assertTrue(expression.startswith("={{ ") and expression.endswith(" }}"))
        script = "const cases = %s; process.stdout.write(JSON.stringify(cases.map(($json) => (%s))));" % (
            json.dumps(cases), expression[4:-3])
        done = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_collect_send_outcome_is_closed(self):
        cases = [{"ok": True, "outcome": "sent", "code": ""}, {"ok": False, "outcome": "send_failed", "code": "gmail_error"},
                 {"ok": False, "outcome": "rejected", "code": "OPS_ALERT_SHORT"}, {"error": "Workflow does not exist"},
                 {"send": False, "mail": {}, "row": {}}, {"outcome": "Something <b>odd</b>", "code": "Free Text!"},
                 {"ok": False, "outcome": "error", "code": "x" * 41}]
        self.assertEqual(self.evaluate("Collect Send Outcome", "outcome", cases),
                         ["sent", "send_failed", "rejected", "call_failed", "not_due", "unknown", "error"])
        # G2 L1: the sender's uppercase OPS_ALERT_* codes are kept; free text and over-long codes are not.
        self.assertEqual(self.evaluate("Collect Send Outcome", "code", cases),
                         ["", "gmail_error", "OPS_ALERT_SHORT", "", "", "", ""])

    def broken_check(self, previous, now):
        """Evaluate the Build Broken-Check Email assignments with $prevNode and the clock stubbed."""

        params = next(n for n in load()["nodes"] if n["name"] == BROKEN)["parameters"]
        values = {a["name"]: a for a in params["assignments"]["assignments"]}
        self.assertEqual({name: a["type"] for name, a in values.items()},
                         {"send": "boolean", "mail": "object", "row": "object"})
        self.assertIs(values["send"]["value"], True)
        out = {"send": True}
        for name in ("mail", "row"):
            expression = values[name]["value"]
            self.assertTrue(expression.startswith("={{ ") and expression.endswith(" }}"), name)
            self.assertNotIn("$json", expression)
            script = ("Date.now = () => %d; const $prevNode = { name: %s };"
                      " process.stdout.write(JSON.stringify((%s)));") % (
                int(now.timestamp() * 1000), json.dumps(previous), expression[4:-3])
            done = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            out[name] = json.loads(done.stdout)
        return out

    def test_broken_check_email_is_fixed_and_passes_the_sender(self):
        # #288 T2: replaces the old "Telegram Check Broken" line. Row kind `check` from the 07:30 path (so the
        # 08:15 dead-man does not mail twice), `deadman` from the 08:15 path.
        at_0730 = datetime(2026, 11, 20, 7, 30, tzinfo=SGT)
        plan = self.broken_check(JUDGE, at_0730)
        self.assertEqual(plan["mail"], {"severity": "ERROR", "short": "FAIL 1 jobs 2026-11-20", "lines": [
            "XB daily health check, Fri 20 Nov 2026: the health check could not be built today.",
            "",
            "FAIL  Health checker: n8n XB Daily Health failed before the email. Next: forward this email to Claude.",
            "",
            "No [ Daily Health ] email on a Monday by 09:00 means the checker is down: tell Claude.",
        ]})
        self.assertEqual(plan["row"], {"date": "2026-11-20", "kind": "check", "verdict": "FAIL", "watched": 1,
                                       "problems": 1, "fail_jobs": "checker", "warn_jobs": ""})
        checked, decided = through_sender(plan)
        self.assertIs(checked["valid"], True, checked)
        self.assertEqual(decided["mail"]["subject"], "[ Daily Health ] 1 Job Needs a Look, 20 Nov 2026")
        plan = self.broken_check(DEADMAN, datetime(2026, 11, 2, 8, 15, tzinfo=SGT))
        self.assertEqual(plan["row"]["kind"], "deadman")
        self.assertEqual(plan["mail"]["short"], "FAIL 1 jobs 2026-11-02")
        self.assertEqual(plan["mail"]["lines"][0],
                         "XB daily health check, Mon 2 Nov 2026: the health check could not be built today.")
        # The SGT date, not the UTC one, just after midnight SGT.
        plan = self.broken_check(JUDGE, datetime(2026, 11, 21, 0, 5, tzinfo=SGT))
        self.assertEqual(plan["row"]["date"], "2026-11-21")

    def test_the_run_ends_at_the_row_for_every_outcome(self):
        # No fallback node after the row: a failed email is retried by the 08:15 path instead.
        inputs = [{"ok": True, "outcome": "sent", "code": ""}, {"ok": False, "outcome": "send_failed", "code": "gmail_error"},
                  {"error": "Workflow does not exist"}, {"send": False, "mail": {}, "row": {}}]
        self.assertEqual(self.evaluate("Collect Send Outcome", "outcome", inputs),
                         ["sent", "send_failed", "call_failed", "not_due"])
        self.assertEqual(load()["connections"]["Collect Send Outcome"],
                         {"main": [[{"node": "Log Health Run", "type": "main", "index": 0}]]})
        self.assertNotIn("Log Health Run", load()["connections"])


class OwnerNextTests(unittest.TestCase):
    """#288 (22 Nov 2026): the owner's only action is to tell Claude. Every WARN and FAIL email the owner reads
    carries the same fixed Next (#117 E2: once, in the Next box and one fallback line, not on every row); no line
    sends the owner to n8n, the server PC, the VM or a runbook."""

    FORWARD = "Next: forward this email to Claude."  # the dead-man and broken-check lines (lines-only emails)

    @unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
    def test_every_problem_email_carries_the_one_fixed_next(self):
        obs = healthy_obs()
        obs["arap_status"]["alert_status"] = "send_failed"
        # An n8n-judged row too (the member-sync summary line it used to come from is gone, 6 Dec 2026).
        workflows = [dict(w, active=False) if w["id"] == "wfStockAlert01" else w for w in WORKFLOWS_ALL]
        for plan in (judge_plan(checker_event(obs), judge_reads(workflows=workflows)), judge_plan(golden_inputs())):
            self.assertEqual(plan["mail"]["report"]["next"], FORWARD)
            self.assertEqual(sum(1 for line in plan["mail"]["lines"] if "Next:" in line), 1)
            self.assertIn("Next: " + FORWARD, plan["mail"]["lines"])
            self.assertGreaterEqual(len(problem_lines(plan)), 2)
            self.assertNotIn("Next", "".join(cell for cells in table_rows(plan) for cell in cells))
        self.assertEqual(GOLDEN_TEXT.count("Next: " + FORWARD), 1)

    def test_every_job_gets_the_same_next(self):
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        self.assertIn("const NEXT = 'Forward this email to Claude.';", code)
        self.assertIn("const next = verdict === 'OK' && !watchTables.length ? '' : NEXT;", code)
        self.assertIn("lines.push('', 'Next: ' + next);", code)
        self.assertNotIn("NEXT[", code)

    def test_no_next_sends_the_owner_anywhere_else(self):
        text = json.dumps(load())
        nexts = re.findall(r"Next: [^'\\\"]*", text)
        self.assertEqual(sorted(set(nexts)), ["Next: ", self.FORWARD])
        # Decide Dead-Man (the 08:15 dead-man line and, #288 fix 1, the retry's FAIL, WARN and count lines)
        # and Build Broken-Check Email.
        self.assertEqual(text.count(self.FORWARD), 5)
        for stale in ("open n8n", "Next: check", "Next: nothing", "Next: see", "Next: add"):
            self.assertNotIn(stale, text)

    def test_runbook_keeps_claudes_first_look(self):
        doc = (ROOT / "docs" / "daily_health_check.md").read_text(encoding="utf-8")
        start = doc.index("## When the owner forwards a health email")
        section = doc[start:doc.index("\n## ", start + 1)]
        self.assertIn("`Next: forward this email to Claude.`", section)
        code = next(n for n in load()["nodes"] if n["name"] == JUDGE)["parameters"]["jsCode"]
        labels = code[code.index("const LABELS = {"):code.index("};", code.index("const LABELS = {"))]
        jobs = re.findall(r"(\w+): '", labels)
        self.assertEqual(jobs, list(health.JOBS))
        self.assertNotIn("member_sync_summary", section)
        for job in jobs:
            self.assertIn("| `%s` |" % job, section)


# #325 rows 3 and 4: ten jobs are not live in the example settings, so the note counts them and the text
# fallback names them all, in watch order (with their "(not live yet)" detail the line would pass 300 characters).
# Too many names for one line of the fallback text: two lines, so that no name is cut off.
NOT_LIVE_LINES = [
    "Not watched: Member sync, Member core, Member tags, Member removals, XT till status, Weekly member check, Sales alert route, "
    "Marketplace orders (SiteGiant), AP poster, Item poster, Auto-sync list.",
    "Not watched: Weekly sales report, Monthly stock issue report, Restock list, Marketplace net sales, Sales checks, Monthly files, Courier statements, "
    "n8n backup, SIMBA intake, Item import, Website checks."]
GOLDEN_OK_JOBS = ("Stock alert route, AR/AP export, AR/AP alert route, AC2 nightly sales export, EnergyGrid daily bills, "
                  "EnergyGrid retention, n8n workflows, Server task list, Health checker, Drive folder")
GOLDEN_NOTE = "Not watched: 22 jobs. " + RULE
GOLDEN_REPORT = {
    "title": "2 of 12 jobs need a look, Thu 19 Nov",
    "status": "FAIL",
    "period": "Thu 19 Nov 2026, 07:30 SGT",
    "headline": "AC2 hourly stock export failed. Drive mirror needs a look.",
    "kpis": [],
    "sections": [{"heading": "", "kind": "table",
                  "columns": [{"label": "Job", "align": "left"}, {"label": "Status", "align": "left", "badge": True},
                              {"label": "Since", "align": "right"}, {"label": "What is wrong", "align": "left"}],
                  "rows": [{"cells": ["AC2 hourly stock export", "FAIL", "19 Nov", "No new run for 8 h (last 18 Nov 23:30)"]},
                           {"cells": ["Drive mirror", "WARN", "16 Nov",
                                      "The last weekly run could not reach GitHub (FETCH_FAILED)"]},
                           {"cells": ["10 other jobs", "OK", "-", "Stock alert route, AR/AP export, AR/AP alert route, AC2 "
                                      "nightly sales export, EnergyGrid daily bills and 5 more"]}]}],
    "notes": [GOLDEN_NOTE],
    "next": "Forward this email to Claude.",
}
# The sender's text part of that report (xbBriefText), and its text-only fallback (`text`: title, top line, lines).
GOLDEN_REPORT_TEXT = "\n".join([
    "2 OF 12 JOBS NEED A LOOK, THU 19 NOV",
    "FAIL | Thu 19 Nov 2026, 07:30 SGT",
    "",
    "AC2 hourly stock export failed. Drive mirror needs a look.",
    "",
    "Job | Status | Since | What is wrong",
    "- AC2 hourly stock export | FAIL | 19 Nov | No new run for 8 h (last 18 Nov 23:30)",
    "- Drive mirror | WARN | 16 Nov | The last weekly run could not reach GitHub (FETCH_FAILED)",
    "- 10 other jobs | OK | - | Stock alert route, AR/AP export, AR/AP alert route, AC2 nightly sales export, EnergyGrid "
    "daily bills and 5 more",
    "",
    "Next: Forward this email to Claude.",
    "",
    "--",
    GOLDEN_NOTE,
    "HEALTH | Daily health check | XB automation: never folded",
])
GOLDEN_TEXT = "\n".join([
    "2 of 12 jobs need a look, Thu 19 Nov",
    "AC2 hourly stock export failed. Drive mirror needs a look.",
    "Job | Status | Since | What is wrong",
    "- AC2 hourly stock export | FAIL | 19 Nov | No new run for 8 h (last 18 Nov 23:30)",
    "- Drive mirror | WARN | 16 Nov | The last weekly run could not reach GitHub (FETCH_FAILED)",
    "- 10 other jobs | OK | - | " + GOLDEN_OK_JOBS,
    "",
    "Next: Forward this email to Claude.",
    "",
    *NOT_LIVE_LINES,
    RULE,
    "",
    "--",
    "HEALTH | Daily health check | XB automation: never folded",
])


if __name__ == "__main__":
    unittest.main()
