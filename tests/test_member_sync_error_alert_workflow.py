"""Offline contract of the inactive member sync error-alert n8n export (#155, owner 6 Dec 2026).

No n8n instance, Gmail account or VM is contacted. The committed Code node is executed with the
local Node runtime against events built by the real wrapper (xb_member_sync_alert.build_event),
and its output is checked against the committed Code node of the shared XB Ops Alert Email
sub-workflow. The workflow is a copy of the AC2 sales alert's shape (ac2_sales_alert.workflow.json);
the tests pin that the graph, settings and responses stay the same. Each accepted request also goes
through the sender's fold decision and renderer, so the subject and the table-first email (#117 email
tables E3b) are checked as the sender builds them. Every value here is synthetic.
"""

import base64
import email
import email.policy
import itertools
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
import xb_member_match as member_match  # noqa: E402
import xb_member_sync_alert as alert  # noqa: E402

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tests.email_alert_samples import joined  # noqa: E402
from tests.email_subjects import alert_subject  # noqa: E402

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
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
// The shared sender's own nodes, in order: check the request, decide on an empty log, render the email.
const runNode = (name, items, refs) => new Function('$input', '$', codeOf(subPath, name))(
  { all: () => items.map((json) => ({ json })) }, (ref) => ({ first: () => ({ json: refs[ref] }) }));
const sendThrough = (call) => {
  const [checked] = runNode('Validate Alert Request', [call], {});
  if (checked.json.valid !== true) return { checked: checked.json };
  const [plan] = runNode('Decide Fold Or Send', [{}], { 'Validate Alert Request': checked.json });
  const [mail] = runNode('Render Email', [], { 'Decide Fold Or Send': plan.json });
  return { checked: checked.json, subject: plan.json.mail.subject, raw: mail.json.raw, render_code: mail.json.render_code };
};
const results = cases.map((c) => {
  const body = c.body;
  const $input = { all: () => [{ json: { body, headers: { 'x-xb-alert-token': 'FAKE-SECRET-NOT-READ' } } }] };
  try {
    const out = new Function('$input', code)($input);
    let sub = null;
    if (out.length === 1 && out[0].json.valid === true) {
      const j = out[0].json;
      const call = { system: 'MEMBER-SYNC', severity: j.severity, key: j.key, short: j.short, lines: j.lines, report: j.report };
      if (c.mutate === 'status_ok') call.report = { ...call.report, status: 'OK' };
      sub = sendThrough(call);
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


def mail_parts(raw):
    """(html, text) of the base64url MIME message the sender's Render Email node builds."""
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)
    return joined(message.get_body(("html",)).get_content()), message.get_body(("plain",)).get_content()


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
        self.assertIn("'%s'" % alert.MISSED_EVENT_SCHEMA, code)
        self.assertIn("'%s'" % alert.MISSED_EVENT_NAME, code)
        self.assertIn("const MM_CASES_MAX = %d;" % alert.MISSED_CASES_MAX, code)
        for name, values in {"KEYS": alert.EVENT_KEYS, "CODES": alert.ALERT_CODES, "MM_KEYS": alert.MISSED_EVENT_KEYS,
                             "MM_CASE_KEYS": alert.MISSED_CASE_KEYS, "MM_CODES": alert.MISSED_CODES}.items():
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
            cases = [case if isinstance(case, dict) and "body" in case else {"body": case} for case in cases]
            cases_path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SUB_WORKFLOW), str(cases_path)],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_real_wrapper_events_render_a_closed_email_request(self):
        # (event, key, short, title, table rows as "what [code] | status | count | detail")
        cases = [
            (event("sync_refused"), "sync_refused:sync_config_unreadable", "sync_refused:sync_config_unreadable",
             "Member sync refused to run",
             ["- Sync refused to run [sync_refused] | FAIL | - | Reason: sync_config_unreadable. Tries again in 15 minutes"]),
            (event("sync_crashed", sync_crashed=-1073741510), "sync_crashed", "sync_crashed", "Member sync ended on an error",
             ["- Run ended on an unexpected error [sync_crashed] | FAIL | - | Exit code -1073741510"]),
            (event("runs_unfinished", "uncertain_writes"), "runs_unfinished", "runs_unfinished+1",
             "Member sync runs did not finish",
             ["- Runs in the last hour that did not finish [runs_unfinished] | FAIL | 2 | ",
              "- Uncertain writes [uncertain_writes] | FAIL | 3 | Each holds its customer until checked"]),
            (event("sync_refused", sync_refused=LOGIN_REJECTED), "sync_refused:bridge_read_failed:autocount_login_rejected",
             "sync_refused:bridge_read_failed:autocount_login_rejected", "Member sync refused to run",
             ["- Sync refused to run [sync_refused] | FAIL | - | Reason: bridge_read_failed:autocount_login_rejected. "
              "Tries again in 15 minutes"]),
            (event("possible_duplicate_member", "shopify_write", "alert_unexpected",
                   alert_unexpected=["created_time_missing", "member_linked_to_other_customer"]),
             "possible_duplicate_member", "possible_duplicate_member+2", "Member sync found a possible duplicate member",
             ["- Possible duplicate member [possible_duplicate_member] | FAIL | - | ",
              "- Shopify customer create while creates are off [shopify_write] | FAIL | - | Or a create is uncertain",
              "- Run alert that is not a staff matter [alert_unexpected] | FAIL | - | created_time_missing",
              "- Run alert that is not a staff matter [alert_unexpected] | FAIL | - | member_linked_to_other_customer"]),
            (event("alert_unexpected"), "alert_unexpected:changelog_id_reset_detected",
             "alert_unexpected:changelog_id_reset_detected", "Member sync raised an unexpected alert",
             ["- Run alert that is not a staff matter [alert_unexpected] | FAIL | - | changelog_id_reset_detected"]),
        ]
        results = self.run_cases([body for body, *_ in cases])
        for (body, key, short, title, rows), result in zip(cases, results):
            with self.subTest(short=short):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertEqual(set(item["json"]), {"valid", "severity", "key", "short", "lines", "report"})
                self.assertEqual((item["json"]["severity"], item["json"]["key"], item["json"]["short"]), ("ERROR", key, short))
                report = item["json"]["report"]
                self.assertEqual((report["title"], report["status"], report["period"]), (title, "FAIL", "7 Dec 2026, 09:05 SGT"))
                self.assertEqual(report["next"], "Forward this email to Claude.")
                # At most one small-print note (G2 L2): the sender adds its own line.
                self.assertEqual(report["notes"], ['Runbook: docs/autocount2-automation/member_sync_phase1.md, section "Error alerts"'])
                # One `lines` entry per table row, then the Next line: the text-only fallback (G2 L3).
                self.assertEqual(item["json"]["lines"], rows + ["Next: Forward this email to Claude."])
                self.assertEqual(report["headline"], "A member sync run had a problem to fix." if len(rows) == 1
                                 else "A member sync run had %d problems to fix." % len(rows))
                for leak in ("FAKE-SECRET",) + OTHER_SYSTEMS:
                    self.assertNotIn(leak, json.dumps(item))
                self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
                self.assertEqual(result["sub"]["subject"], alert_subject("MEMBER-SYNC", title))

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
                rows = item["json"]["report"]["sections"][0]["rows"]
                self.assertEqual(len(rows), len(body["codes"]) + extra)
                self.assertEqual(len(item["json"]["lines"]), len(rows) + 1)
                for line in item["json"]["lines"]:
                    self.assertRegex(line, LINE_RE)
                self.assertRegex(item["json"]["key"], r"^[A-Za-z0-9_:+.-]{1,120}$")
                self.assertRegex(item["json"]["short"], r"^[A-Za-z0-9_:+.-]{1,120}$")
                sub = result["sub"]
                self.assertIs(sub["checked"]["valid"], True, sub)
                self.assertEqual(sub["render_code"], "", sub)

    def test_each_first_code_has_its_own_stable_subject(self):
        # #117 email tables: the subject is the outcome of the first problem (decision 1A), never a time or a count,
        # so a repeat of the same problem threads in Gmail. Pinned word for word.
        subjects = {
            "sync_refused": "Member sync refused to run",
            "sync_timed_out": "Member sync run took too long",
            "sync_crashed": "Member sync ended on an error",
            "sync_no_answer": "Member sync run gave no result",
            "runs_unfinished": "Member sync runs did not finish",
            "uncertain_writes": "Member sync has uncertain writes",
            "possible_duplicate_member": "Member sync found a possible duplicate member",
            "member_type_unknown": "Member sync: member type missing in AutoCount",
            "shopify_write": "Member sync: unexpected Shopify customer create",
            "alert_unexpected": "Member sync raised an unexpected alert",
            "digest_failed": "Member sync run log not readable",
            "missed_matches_failed": "Member sync missed-match list not readable",
        }
        self.assertEqual(set(subjects), set(alert.ALERT_CODES))
        cases = [event(code) for code in subjects] + [event("uncertain_writes", uncertain_writes=7),
                                                       event("runs_unfinished", "digest_failed", runs_unfinished=9)]
        expected = list(subjects.values()) + [subjects["uncertain_writes"], subjects["runs_unfinished"]]
        for body, title, result in zip(cases, expected, self.run_cases(cases)):
            with self.subTest(codes=body["codes"]):
                self.assertEqual(result["sub"]["subject"], alert_subject("MEMBER-SYNC", title))

    def test_the_email_renders_the_table_and_its_text_part(self):
        body = event("sync_refused", "uncertain_writes", sync_refused=LOGIN_REJECTED, uncertain_writes=4)
        (result,) = self.run_cases([body])
        sub = result["sub"]
        self.assertEqual(sub["render_code"], "")
        html, text = mail_parts(sub["raw"])
        self.assertIn(">Member sync refused to run<", html)
        self.assertTrue(text.startswith("MEMBER SYNC REFUSED TO RUN\r\nFAIL | 7 Dec 2026, 09:05 SGT"), text)
        for part in ("Reason: bridge_read_failed:autocount_login_rejected", "Uncertain writes",
                     "7 Dec 2026, 09:05 SGT", "Forward this email to Claude.", "member_sync_phase1.md"):
            self.assertIn(part, html)
            self.assertIn(part, text)
        self.assertIn("What | Status | Count | Detail", text)
        self.assertIn("MEMBER-SYNC | ERROR | sync_refused:bridge_read_failed:autocount_login_rejected", text)
        self.assertLessEqual(len(html), 80000)

    def test_a_refused_report_still_answers_an_error_to_the_vm(self):
        # The "email failed" path: when the sender refuses this caller's report it answers `rejected`, and the
        # workflow answers 500 (never 200), so the VM records the failure and tries again.
        (result,) = self.run_cases([{"body": event("digest_failed"), "mutate": "status_ok"}])
        self.assertEqual(result["sub"]["checked"], {"valid": False, "reason": "OPS_ALERT_REPORT_STATUS"})
        workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        nodes = nodes_of(workflow)
        edges = edges_of(workflow)
        handled = nodes["Email Was Handled"]["parameters"]["conditions"]["conditions"][0]["leftValue"]
        failed = nodes["Email Send Failed"]["parameters"]["conditions"]["conditions"][0]["leftValue"]
        self.assertEqual(handled, "={{ ['sent', 'folded', 'folded_flood'].includes($json.outcome) }}")
        self.assertEqual(failed, "={{ $json.outcome === 'send_failed' }}")
        self.assertIn(("Email Was Handled", 1, "Email Send Failed"), edges)
        self.assertIn(("Email Send Failed", 1, "Respond Internal Error"), edges)
        self.assertIn((CALL_NODE, 1, "Respond Internal Error"), edges)
        self.assertEqual(nodes["Respond Internal Error"]["parameters"]["options"]["responseCode"], 500)
        call = nodes[CALL_NODE]
        self.assertEqual(call["onError"], "continueErrorOutput")
        self.assertEqual(call["parameters"]["workflowInputs"]["value"]["report"], "={{ $json.report }}")
        self.assertEqual([(f["id"], f["type"]) for f in call["parameters"]["workflowInputs"]["schema"]],
                         [("system", "string"), ("severity", "string"), ("key", "string"), ("short", "string"),
                          ("lines", "array"), ("report", "object")])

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


def mm_case(n, code="memberno_exists_outside_window", member_created_day="2026-12-05", names_match=True):
    """One missed-match case as ``xb_member_sync.py missed-matches`` prints it (#268 row 23; synthetic)."""

    return {"case_ref": "c-%020x" % n, "member_ref": "m-%020x" % (n + 1000), "customer_masked": "***%03d" % n,
            "member_no_masked": "*******%03d" % n, "code": code, "signed_up_day": "2026-12-03",
            "member_created_day": member_created_day, "names_match": names_match, "found_day": "2026-12-06"}


def mm_event(kind="new", cases=None, more=0, open_count=None):
    cases = cases if cases is not None else [mm_case(1)]
    return alert.build_missed_event(kind, cases, more=more, open_count=len(cases) + more if open_count is None else open_count, now=NOW)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code node")
class MissedMatchEmailTests(unittest.TestCase):
    """#268 row 23 (owner INT-AUT268-008, 22 Dec 2026): the missed-match event, built by the real
    wrapper, through the committed Code node and the shared sender."""

    run_cases = WorkflowCodeExecutionTests.run_cases  # the same harness, without running those tests twice

    def test_a_new_case_renders_a_decision_email_the_sender_accepts(self):
        (result,) = self.run_cases([mm_event()])
        self.assertTrue(result["ok"], result)
        (item,) = result["out"]
        j = item["json"]
        self.assertEqual((j["valid"], j["severity"], j["key"], j["short"]),
                         (True, "WARN", "missed_match_new:" + mm_case(1)["case_ref"], "missed_match_new:" + mm_case(1)["case_ref"]))
        self.assertEqual((j["report"]["title"], j["report"]["status"]), ("Member sync: same mobile number, not linked", "TO DO"))
        self.assertEqual(j["lines"], [
            "- Member *******001, sign-up ***001 [memberno_exists_outside_window] | TO DO | Signed up 3 Dec 2026; member made 5 Dec 2026; "
            "names partly match: yes | LINK %s %s or NOT SAME %s" % (mm_case(1)["case_ref"], mm_case(1)["member_ref"], mm_case(1)["case_ref"]),
            "Next: Reply LINK (same person) or NOT SAME for each pair, with its codes, or forward this email to Claude."])
        self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
        self.assertEqual(result["sub"]["subject"], "[ Member Sync ] Same Mobile Number, Not Linked")
        self.assertEqual(result["sub"]["render_code"], "")
        html, text = mail_parts(result["sub"]["raw"])
        for part in ("LINK " + mm_case(1)["case_ref"], "names partly match: yes", "Missed matches", "Dates and names"):
            self.assertIn(part, html)
            self.assertIn(part, text)

    def test_monday_reminder_conflict_unknown_date_and_more(self):
        cases = [mm_case(1), mm_case(2, code="memberno_conflict", names_match=False),
                 mm_case(3, code="created_time_missing", member_created_day=None)]
        (result,) = self.run_cases([mm_event("monday", cases, more=4)])
        j = result["out"][0]["json"]
        self.assertEqual((j["key"], j["report"]["title"]), ("missed_match_monday:2026-12-07", "Member sync: missed matches still open (Monday reminder)"))
        self.assertTrue(j["report"]["headline"].startswith("7 open:"))
        cells = [row["cells"] for row in j["report"]["sections"][0]["rows"]]
        self.assertEqual(cells[1][3], "Two members have this mobile: fix AutoCount first, or NOT SAME " + mm_case(2)["case_ref"])
        self.assertIn("member made unknown", cells[2][2])
        self.assertEqual(j["report"]["notes"][1], "4 more open pairs are in the next email")
        self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
        self.assertEqual(result["sub"]["subject"], "[ Member Sync ] Missed Matches Still Open (Monday Reminder)")

    def test_a_number_one_slip_away_has_its_own_wording_and_never_offers_link(self):
        near = "memberno_one_slip_away"
        events = [mm_event(cases=[mm_case(1, code=near)]), mm_event(cases=[mm_case(1, code=near), mm_case(2, code=near)]),
                  mm_event(cases=[mm_case(1), mm_case(2, code=near)]), mm_event("monday", [mm_case(1, code=near)])]
        one, two, mixed, monday = self.run_cases(events)
        for result in (one, two, mixed, monday):
            self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
            self.assertEqual(result["sub"]["render_code"], "")
        report = one["out"][0]["json"]["report"]
        self.assertEqual(report["title"], "Member sync: almost the same mobile number, not linked")
        self.assertEqual(report["headline"], "A new AutoCount member has almost the same mobile number as a sign-up (one digit wrong, or two digits "
                                             "swapped). No second member is made while this is open.")
        reply = "Same person: correct the number in AutoCount and they link by themselves. If not: NOT SAME " + mm_case(1)["case_ref"]
        self.assertEqual(report["sections"][0]["rows"][0]["cells"][3], reply)
        self.assertEqual(report["next"], "Correct the wrong number, or reply NOT SAME with the code, or forward this email to Claude.")
        self.assertNotIn("LINK ", "".join(one["out"][0]["json"]["lines"]))
        self.assertTrue(two["out"][0]["json"]["report"]["headline"].startswith("2 new AutoCount members have almost the same"))
        mixed_report = mixed["out"][0]["json"]["report"]
        self.assertEqual(mixed_report["title"], "Member sync: same mobile number, not linked")
        self.assertEqual(mixed_report["headline"], "The sync found 2 sign-ups with the same or almost the same mobile number as an AutoCount member "
                                                   "but did not link them.")
        self.assertEqual([row["cells"][3].startswith("LINK ") for row in mixed_report["sections"][0]["rows"]], [True, False])
        self.assertIn("the same or almost the same mobile number", monday["out"][0]["json"]["report"]["headline"])

    def test_a_replaced_near_case_is_never_folded_into_the_email_before_it(self):
        """The sender holds back a repeat of the same system and key for 60 minutes: the near case and
        the same-number case that replaces it carry the same case ref, so the keys must differ."""

        near, right = self.run_cases([mm_event(cases=[mm_case(1, code="memberno_one_slip_away")]), mm_event(cases=[mm_case(1)])])
        self.assertEqual([r["out"][0]["json"]["key"] for r in (near, right)],
                         ["missed_match_near:" + mm_case(1)["case_ref"], "missed_match_new:" + mm_case(1)["case_ref"]])
        self.assertEqual([r["sub"]["checked"]["key"] for r in (near, right)], [r["out"][0]["json"]["key"] for r in (near, right)])
        self.assertEqual(near["sub"]["subject"], "[ Member Sync ] Almost the Same Mobile Number, Not Linked")

    def test_each_question_of_the_matching_rule_says_what_fits_and_what_to_reply(self):  # row 82
        why = {
            "match_other_mobile": "Same email, another mobile number",
            "match_near_mobile_other_name": "Same email, mobile one digit off, name not the same",
            "match_name_unsure": "Same email, a mobile is missing, names unclear",
            "match_same_mobile_other_name": "Same mobile, an email is missing, name not the same",
            "match_same_mobile_other_email": "Same mobile, another email",
            "match_near_mobile": "Same name, mobile one digit off, email not the same",
            "match_other_birthday": "Same mobile and name, another birthday month",
            "match_email_unclear": "The shop record does not hold one clear email",
            "match_second_candidate": "They fit, but so does another record",
            "match_record_not_active": "Shop record inactive or of another type",
            "match_record_ours": "The sync made a record for one of them before",
            "match_linked_record_gone": "The record one is linked to is inactive or gone",
        }
        self.assertEqual(tuple(why), member_match.QUESTION_CODES)
        first = {"match_record_not_active": "Same person: staff correct the shop record first. If not: ",
                 "match_linked_record_gone": "Same person: forward to Claude, the old link goes first. If not: "}
        ref, member_ref = mm_case(1)["case_ref"], mm_case(1)["member_ref"]
        for code, result in zip(why, self.run_cases([mm_event(cases=[mm_case(1, code=code)]) for code in why])):
            with self.subTest(code=code):
                self.assertTrue(result["ok"], result)
                j = result["out"][0]["json"]
                self.assertEqual((j["valid"], j["severity"], j["key"]), (True, "WARN", "missed_match_new:" + ref))
                self.assertEqual((j["report"]["title"], j["report"]["headline"]),
                                 ("Member sync: maybe the same person, not linked",
                                  "An online customer and an AutoCount member may be the same person. The sync did not link them."))
                (row,) = j["report"]["sections"][0]["rows"]
                self.assertEqual((row["cells"], row["tag"]), ([
                    "Member *******001, online ***001", "TO DO",
                    why[code] + ". Online 3 Dec 2026, shop 5 Dec 2026, names partly match: yes",
                    first.get(code, "LINK %s %s or " % (ref, member_ref)) + "NOT SAME " + ref], code))
                self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
                self.assertEqual((result["sub"]["subject"], result["sub"]["render_code"]), ("[ Member Sync ] Maybe the Same Person, Not Linked", ""))
                html, text = mail_parts(result["sub"]["raw"])
                for part in (why[code], "NOT SAME " + ref):
                    self.assertIn(part, html)
                    self.assertIn(part, text)

    def test_questions_beside_older_cases_ten_of_them_and_on_monday(self):  # row 82
        codes = member_match.QUESTION_CODES
        ask = mm_case(2, code="match_near_mobile", names_match=False)
        wide = [{**mm_case(n, code=code), "signed_up_day": "2026-12-30", "member_created_day": "2026-12-30", "member_no_masked": "*" * 17 + "%03d" % n}
                for n, code in enumerate(codes, start=1)]
        mixed, monday, *tens = self.run_cases([mm_event(cases=[mm_case(1), ask, mm_case(3, code="memberno_one_slip_away")]), mm_event("monday", [mm_case(1), ask]),
                                               mm_event(cases=wide[:10], more=990), mm_event(cases=wide[2:], more=990)])
        for result in (mixed, monday, *tens):
            self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
            self.assertEqual(result["sub"]["render_code"], "")
        report = mixed["out"][0]["json"]["report"]
        self.assertEqual((report["title"], report["headline"]), (
            "Member sync: maybe the same person, not linked",
            "3 pairs of an online customer and an AutoCount member may be the same person. The sync did not link them."))
        cells = [row["cells"] for row in report["sections"][0]["rows"]]
        (alone,) = self.run_cases([mm_event(cases=[mm_case(1)])])
        self.assertEqual(cells[0], alone["out"][0]["json"]["report"]["sections"][0]["rows"][0]["cells"])  # an older case reads as before
        self.assertIn("names partly match: no", cells[1][2])
        self.assertTrue(cells[2][3].startswith("Same person: correct the number"))
        report = monday["out"][0]["json"]["report"]
        self.assertEqual((report["title"], report["headline"]), (
            "Member sync: missed matches still open (Monday reminder)",
            "2 open: online customers and AutoCount members that may be the same person wait for your decision."))

    def test_a_sign_up_without_a_member_says_who_acts_and_is_never_a_pair_to_link(self):  # row 83
        alone, other = mm_case(1, code="sign_up_without_member"), mm_case(2, code="sign_up_without_member", member_created_day=None)
        ref, pair = alone["case_ref"], mm_case(3, code="match_near_mobile")
        do = "Do what the row says, or reply DONE with its code, or forward this email to Claude."
        mix = "Do what each row says, or reply with the words and codes of its last column, or forward this email to Claude."
        title, monday = "Member sync: sign-up without a member", "Member sync: missed matches still open (Monday reminder)"
        cases = [
            (mm_event(cases=[alone]), title, "A sign-up got no member, because the mobile is on another member.", do),
            (mm_event(cases=[alone, other]), title, "2 sign-ups got no member, because the mobile is on another member.", do),
            (mm_event(cases=[alone, pair]), "Member sync: maybe the same person, not linked",
             "An online customer and an AutoCount member may be the same person. The sync did not link them. "
             "A sign-up got no member, because the mobile is on another member.", mix),
            (mm_event(cases=[mm_case(4), alone, other]), "Member sync: same mobile number, not linked",
             "The sync found a sign-up and an AutoCount member with the same mobile number but did not link them. "
             "2 sign-ups got no member, because the mobile is on another member.", mix),
            (mm_event("monday", [alone, other]), monday, "2 open: sign-ups without a member, because the mobile is on another member.", do),
            (mm_event("monday", [alone, pair]), monday, "2 open: sign-ups without a member, and pairs that wait for your decision.", mix),
            (mm_event("monday", [alone], more=3), monday, "4 open: sign-ups without a member, and pairs that wait for your decision.", do)]
        for (body, title, headline, last), result in zip(cases, self.run_cases([body for body, *_ in cases])):
            with self.subTest(codes=[c["code"] for c in body["cases"]], kind=body["kind"]):
                self.assertTrue(result["ok"], result)
                report = result["out"][0]["json"]["report"]
                self.assertEqual((report["title"], report["headline"], report["next"]), (title, headline, last))
                row = next(row for row in report["sections"][0]["rows"] if row["cells"][3].endswith(ref))
                self.assertEqual((row["cells"], row["tag"]), ([
                    "Sign-up ***001, number on member *******001", "TO DO", "Signed up 3 Dec 2026. No member was made: the mobile is on another member",
                    "Staff: free the number, key their own member (same number: forward to Claude). Not needed: DONE " + ref], "sign_up_without_member"))
                self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
                self.assertEqual((result["sub"]["subject"], result["sub"]["render_code"]), (alert_subject("MEMBER-SYNC", title), ""))
                self.assertIn("DONE " + ref, mail_parts(result["sub"]["raw"])[1])

    def test_a_linked_member_that_was_deleted_is_named_and_is_never_a_pair_to_link(self):  # row 151
        gone, other = (dict(mm_case(n, code="linked_member_deleted", member_created_day=None), signed_up_day=None) for n in (1, 2))
        ref, alone, pair = gone["case_ref"], mm_case(3, code="sign_up_without_member"), mm_case(4, code="match_near_mobile")
        do = "Do what the row says, or reply DONE with its code, or forward this email to Claude."
        mix = "Do what each row says, or reply with the words and codes of its last column, or forward this email to Claude."
        title, monday = "Member sync: linked member deleted in AutoCount", "Member sync: missed matches still open (Monday reminder)"
        one = "A member that is linked to an online customer is gone from AutoCount."
        maybe = "An online customer and an AutoCount member may be the same person. The sync did not link them."
        no_member = "A sign-up got no member, because the mobile is on another member."
        also = "Linked members gone from AutoCount: 1."
        cases = [
            (mm_event(cases=[gone]), title, one, do),
            (mm_event(cases=[gone, other]), title, "2 members that are linked to an online customer are gone from AutoCount.", do),
            (mm_event(cases=[alone, gone]), "Member sync: sign-up without a member", no_member + " " + also, do),
            (mm_event(cases=[pair, gone]), "Member sync: maybe the same person, not linked", maybe + " " + also, mix),
            (mm_event(cases=[pair, alone, gone]), "Member sync: maybe the same person, not linked", maybe + " Also: sign-ups without a member: 1, linked members gone from AutoCount: 1.", mix),
            (mm_event("monday", [pair, gone]), monday,
             "2 open: online customers and AutoCount members that may be the same person wait for your decision. " + also, mix),
            (mm_event("monday", [alone, gone]), monday, "2 open: sign-ups without a member, because the mobile is on another member. " + also, do)]
        for (body, title, headline, last), result in zip(cases, self.run_cases([body for body, *_ in cases])):
            with self.subTest(codes=[c["code"] for c in body["cases"]], kind=body["kind"]):
                self.assertTrue(result["ok"], result)
                report = result["out"][0]["json"]["report"]
                self.assertEqual((report["title"], report["headline"], report["next"]), (title, headline, last))
                row = next(row for row in report["sections"][0]["rows"] if row["cells"][3].endswith(ref))
                self.assertEqual((row["cells"], row["tag"]), ([
                    "Member *******001, online ***001", "TO DO", "Deleted in AutoCount, or its number was changed. The customer is still linked to it",
                    "Forward to Claude: the link goes to the record that was kept. No record kept: DONE " + ref], "linked_member_deleted"))
                self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
                self.assertEqual((result["sub"]["subject"], result["sub"]["render_code"]), (alert_subject("MEMBER-SYNC", title), ""))

    def test_no_mix_of_cases_makes_an_email_the_sender_refuses(self):  # row 151: one headline over 200 characters and nobody is told
        kinds = ("memberno_exists_outside_window", "memberno_one_slip_away", "match_other_mobile", "sign_up_without_member", "linked_member_deleted")
        events = [mm_event(kind, [mm_case(n, code=code) for n, code in enumerate((*mix * 5, *mix[:1] * 5)[:10], 1)], more=900000)
                  for size in range(1, 6) for mix in itertools.combinations(kinds, size) for kind in ("new", "monday")]
        for event, result in zip(events, self.run_cases(events)):
            with self.subTest(kind=event["kind"], codes=sorted({c["code"] for c in event["cases"]})):
                self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])

    def test_the_last_line_asks_for_a_link_only_when_a_row_offers_one(self):  # row 98
        blocked = [mm_case(1, code="match_record_not_active"), mm_case(2, code="match_linked_record_gone")]
        near = mm_case(3, code="memberno_one_slip_away")
        link = "Reply LINK (same person) or NOT SAME for each pair, with its codes, or forward this email to Claude."
        none = "Do what each row says first, or reply NOT SAME with its code, or forward this email to Claude."
        for cases, wanted in ((blocked, none), (blocked[:1], none), (blocked[1:], none), ([*blocked, near], none), ([*blocked, mm_case(4)], link),
                              ([*blocked, mm_case(4, code="match_other_mobile")], link), ([mm_case(4, code="memberno_conflict")], none),
                              ([mm_case(4, code="memberno_conflict"), mm_case(5, code="memberno_one_slip_away")], none),
                              ([mm_case(4, code="memberno_conflict"), mm_case(5)], link)):
            for kind in ("new", "monday"):
                with self.subTest(codes=[c["code"] for c in cases], kind=kind):
                    (result,) = self.run_cases([mm_event(kind, cases)])
                    j = result["out"][0]["json"]
                    self.assertEqual((j["report"]["next"], j["lines"][-1]), (wanted, "Next: " + wanted))
                    self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])

    def test_a_member_number_with_nothing_to_show_is_all_stars(self):
        (result,) = self.run_cases([mm_event(cases=[dict(mm_case(1, code="match_other_mobile"), member_no_masked="***")])])
        self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
        self.assertEqual(result["out"][0]["json"]["report"]["sections"][0]["rows"][0]["cells"][0], "Member ***, online ***001")

    def test_the_runbook_section_the_email_names_exists(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for heading in ("### Missed matches", "### Linking a skipped pair"):
            self.assertIn(heading, runbook)
        readme = README.read_text(encoding="utf-8")
        self.assertIn(alert.MISSED_EVENT_SCHEMA, readme)

    def test_ten_cases_fit_the_sender(self):
        (result,) = self.run_cases([mm_event(cases=[mm_case(n) for n in range(1, 11)], more=990)])
        self.assertIs(result["sub"]["checked"]["valid"], True, result["sub"])
        self.assertEqual(result["sub"]["render_code"], "")

    def test_every_departure_from_the_missed_match_contract_is_rejected(self):
        base = mm_event()
        one = base["cases"][0]
        bad_cases = [dict(one, name="Alpha Tester"), {k: v for k, v in one.items() if k != "found_day"},
                     dict(one, case_ref="gid://shopify/Customer/700001"), dict(one, member_ref=one["case_ref"]),
                     dict(one, member_no_masked="65" + "8000" + "0001"), dict(one, customer_masked="700001"),
                     dict(one, code="memberno_and_created_time_match"), dict(one, names_match="yes"),
                     dict(one, code="match_something_else"), dict(one, code="side_already_linked"), dict(one, code="toString"),
                     dict(one, code="match_other_mobile", member_no_masked="65" + "8000" + "0001"),
                     dict(one, member_no_masked="*******0 W"), dict(one, member_no_masked="***01"), dict(one, member_no_masked="**001"),
                     dict(one, member_no_masked="*" * 18 + "001"),
                     dict(one, code="match_other_mobile", customer_masked="65" + "8000" + "0001"),
                     dict(one, signed_up_day="3 Dec"), dict(one, found_day=None), dict(one, member_created_day="2026-13-01")]
        cases = [{**base, "cases": [c]} for c in bad_cases] + [
            {**base, "cases": []}, {**base, "cases": [one, one]}, {**base, "cases": [mm_case(n) for n in range(11)]},
            {**base, "kind": "daily"}, {**base, "event": "member_sync_error_alert"}, {**base, "phone": "FAKE"},
            {k: v for k, v in base.items() if k != "more"}, {**base, "more": -1}, {**base, "open_count": 0}, {**base, "more": 1},
            {**base, "run_day_local": "2026-12-07T09:05"}, {**base, "run_time_local": "24:00"}, {**base, "open_count": "1"},
        ]
        for case, result in zip(cases, self.run_cases(cases)):
            with self.subTest(case=str(case)[:120]):
                self.assertTrue(result["ok"], result)
                (item,) = result["out"]
                self.assertEqual(item["json"]["valid"], False)
                self.assertRegex(item["json"]["reason"], r"^MEMBER_SYNC_MISSED_[A-Z_]+$")
                self.assertIsNone(result["sub"])


if __name__ == "__main__":
    unittest.main()
