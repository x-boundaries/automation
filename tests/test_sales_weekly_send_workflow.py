"""Offline contract of the inactive "Sales Reports - Send" n8n workflow (#246 SW2, #292).

No n8n instance, Gmail account, Data Table or webhook is contacted. The committed Code nodes run in the
local Node runtime. The events are the real ones the weekly sales task builds and POSTs
(scripts/sales_weekly.py on the fake S2 files of tests/test_sales_weekly.py), and each accepted event is
passed on, through the call node's own mapping, to the real validators of XB Accounts Notice Email and
XB Ops Alert Email. Every value here is fake (example.com addresses, made-up figures).
"""

import base64
import copy
import email
import email.policy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from email_alert_samples import joined  # noqa: E402
import test_sales_weekly as tsw  # noqa: E402  (fake S2 files and the real sales_weekly module)

sw = tsw.sw
WORKFLOW = ROOT / "n8n-workflows" / "sales_weekly_send.workflow.json"
SENDER = ROOT / "n8n-workflows" / "accounts_notice_email.workflow.json"
OPS_ALERT = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
GENERATOR = ROOT / "n8n-workflows" / "scripts" / "generate_email_render.py"
README = ROOT / "n8n-workflows" / "README.md"
ROOT_README = ROOT / "README.md"
RUNBOOK = ROOT / "docs" / "sales_weekly.md"
SENDER_RUNBOOK = ROOT / "docs" / "accounts_notice_email.md"
TABLE_DOC = ROOT / "docs" / "ops_alert_email_log.md"
WEBHOOK = "Sales Weekly Webhook"
VALIDATE = "Validate Sales Event"
REPORT_CALL = "Send Weekly Report"
HELD_CALL = "Send Held Alert"
JUDGE = "Judge Send Outcome"
LOG = "Log Send Problem"
RESPONDS = ("Respond Not Found", "Respond Event Rejected", "Respond Internal Error", "Respond Send Outcome")
ALLOWED_TYPES = {
    "n8n-nodes-base.webhook", "n8n-nodes-base.if", "n8n-nodes-base.respondToWebhook", "n8n-nodes-base.code",
    "n8n-nodes-base.executeWorkflow", "n8n-nodes-base.dataTable", "n8n-nodes-base.stickyNote",
}
EXPECTED_EDGES = {
    (WEBHOOK, 0, "Request Came Through Proxy"),
    ("Request Came Through Proxy", 0, "Respond Not Found"),
    ("Request Came Through Proxy", 1, VALIDATE),
    (VALIDATE, 0, "Event Is Valid"),
    (VALIDATE, 1, "Respond Internal Error"),
    ("Event Is Valid", 0, "Report Or Held"),
    ("Event Is Valid", 1, "Respond Event Rejected"),
    ("Report Or Held", 0, REPORT_CALL),
    ("Report Or Held", 1, HELD_CALL),
    (REPORT_CALL, 0, JUDGE),
    (REPORT_CALL, 1, JUDGE),
    (HELD_CALL, 0, JUDGE),
    (HELD_CALL, 1, JUDGE),
    (JUDGE, 0, "Needs A Log Row"),
    (JUDGE, 1, "Respond Internal Error"),
    ("Needs A Log Row", 0, LOG),
    ("Needs A Log Row", 1, "Respond Send Outcome"),
    (LOG, 0, "Respond Send Outcome"),
}
PLACEHOLDERS = {
    WEBHOOK: "REPLACE_WITH_SALES_WEEKLY_WEBHOOK_PATH",
    REPORT_CALL: "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID",
    HELD_CALL: "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
    LOG: "REPLACE_WITH_ALERT_LOG_TABLE_ID",
}
LOG_COLUMNS = ["system", "key", "severity", "outcome", "code", "folded_count", "sent_at"]
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TEST_INBOX = "ops-inbox@example.com"
SENDER_TEST = {"test_mode": True, "live_kinds": "", "test_recipient": TEST_INBOX,
               "director": "director@example.com", "accounts_lead": "accounts-lead@example.com",
               "accounts_inbox": "accounts@example.com", "sales_lead": "sales-lead@example.com",
               "owner": "owner@example.com", "buying_lead": "buying-lead@example.com"}
SENDER_LIVE = dict(SENDER_TEST, test_mode=False, live_kinds=",".join(sw.KINDS))
# Monday 7 Dec 2026, 09:30 SGT (the task's first attempt is 09:00): the week to Sun 6 Dec is 1 day old.
NOW = datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
DAY_MS = 24 * 60 * 60 * 1000

HARNESS = r"""
const fs = require('fs');
const [workflowPath, senderPath, opsPath, casesPath] = process.argv.slice(2);
const load = (p) => JSON.parse(fs.readFileSync(p, 'utf8'));
const wf = load(workflowPath);
const sender = load(senderPath);
const ops = load(opsPath);
const node = (w, name) => w.nodes.find((n) => n.name === name);
const codeOf = (w, name) => node(w, name).parameters.jsCode;
const realNow = Date.now;
// "={{ ... }}" values of a node parameter, evaluated against the outputs of named nodes.
const evaluate = (value, outputs) => {
  if (typeof value !== 'string' || !value.startsWith('={{')) return value;
  const $ = (name) => {
    if (!(name in outputs)) throw new Error('unexpected node reference: ' + name);
    return { first: () => ({ json: outputs[name] }) };
  };
  return new Function('$', 'return (' + value.slice(3, -2) + ');')($);
};
const run = (code, input, refs) => new Function('$input', '$', code)(
  { all: () => input.map((json) => ({ json })), first: () => ({ json: input[0] }) },
  (name) => {
    if (!(name in refs)) throw new Error('unexpected node reference: ' + name);
    return { first: () => ({ json: refs[name][0] }), all: () => refs[name].map((json) => ({ json })) };
  });
const results = load(casesPath).map((c) => {
  Date.now = () => c.now_ms;
  try {
    if (c.judge) {
      return { ok: true, judge: run(codeOf(wf, 'Judge Send Outcome'), [c.answer],
        { 'Validate Sales Event': [c.checked] })[0].json };
    }
    const items = (c.bodies || [c.body]).map((body) => ({ body, headers: { 'x-fake-auth': 'FAKE-SECRET-NOT-READ' } }));
    const out = run(codeOf(wf, 'Validate Sales Event'), items, {});
    const checked = out.length === 1 ? out[0].json : null;
    let call = null;
    let accepted = null;
    let raw = null;
    if (checked && checked.valid === true) {
      const callNode = node(wf, checked.outcome === 'send' ? 'Send Weekly Report' : 'Send Held Alert');
      const pinned = callNode.parameters.workflowInputs.value;
      call = Object.fromEntries(Object.entries(pinned).map(([k, v]) => [k, evaluate(v, { 'Validate Sales Event': checked })]));
      if (checked.outcome === 'send') {
        accepted = run(codeOf(sender, 'Validate Notice Request'), [call],
          { 'When Called By Another Workflow': [call], 'Notice Settings': [c.settings] })[0].json;
        if (c.render && accepted.valid) {
          raw = run(codeOf(sender, 'Render Email'), [{}], { 'Validate Notice Request': [accepted] })[0].json;
        }
      } else {
        accepted = run(codeOf(ops, 'Validate Alert Request'), [call], {})[0].json;
      }
    }
    return { ok: true, out, call, accepted, raw };
  } catch (error) {
    return { ok: false, error: String(error.stack || error.message) };
  } finally {
    Date.now = realNow;
  }
});
process.stdout.write(JSON.stringify(results));
"""


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def edges_of(workflow):
    return {(source, index, link["node"]) for source, outputs in workflow["connections"].items()
            for index, branch in enumerate(outputs["main"]) for link in branch}


def js_array(code, name):
    """The string literals of `const NAME = [...]` in a Code node."""
    m = re.search(r"const %s = \[(.*?)\];" % name, code, re.DOTALL)
    return re.findall(r"'([^']*)'", m.group(1))


def decode_raw(raw):
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)


class SalesWeeklySendShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load(WORKFLOW)
        cls.nodes = {n["name"]: n for n in cls.workflow["nodes"]}

    def test_inactive_hidden_saves_nothing_and_free_of_live_identity(self):
        self.assertEqual(self.workflow["name"], "Sales Reports - Send")
        self.assertIs(self.workflow["active"], False)
        s = self.workflow["settings"]
        self.assertIs(s["availableInMCP"], False)
        self.assertEqual(s["timezone"], "Asia/Singapore")
        # The webhook item holds the Header Auth secret and the report holds sales figures: nothing is kept.
        self.assertEqual((s["saveDataSuccessExecution"], s["saveDataErrorExecution"]), ("none", "none"))
        self.assertIs(s["saveManualExecutions"], False)
        self.assertIs(s["saveExecutionProgress"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for n in self.workflow["nodes"]:
            self.assertNotIn("credentials", n, n["name"])
            self.assertNotIn("webhookId", n, n["name"])
            self.assertIn(n["type"], ALLOWED_TYPES, n["name"])
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(EMAIL_RE.findall(text), [], "no address: recipients live only in the sender")
        self.assertTrue(text.isascii())
        ids = [n["id"] for n in self.workflow["nodes"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_webhook_is_header_auth_and_answers_from_a_respond_node(self):
        params = self.nodes[WEBHOOK]["parameters"]
        self.assertEqual(params, {"httpMethod": "POST", "path": PLACEHOLDERS[WEBHOOK], "authentication": "headerAuth",
                                  "responseMode": "responseNode", "options": {}})
        triggers = [n["name"] for n in self.workflow["nodes"]
                    if "trigger" in n["type"].lower() or n["type"].endswith("webhook")]
        self.assertEqual(triggers, [WEBHOOK])

    def test_edges_are_exactly_the_reviewed_graph(self):
        edges = edges_of(self.workflow)
        self.assertEqual(edges, EXPECTED_EDGES)
        working = {name for name, n in self.nodes.items() if n["type"] != "n8n-nodes-base.stickyNote"}
        self.assertEqual(working, {e[0] for e in edges} | {e[2] for e in edges})
        # Every path ends in a Respond node, so the task always gets an answer.
        self.assertEqual(working - {e[0] for e in edges}, set(RESPONDS))
        for name in (VALIDATE, REPORT_CALL, HELD_CALL, JUDGE):
            self.assertEqual(self.nodes[name].get("onError"), "continueErrorOutput", name)
        proxy = self.nodes["Request Came Through Proxy"]["parameters"]["conditions"]["conditions"][0]["leftValue"]
        for header in ("cf-ray", "cf-connecting-ip", "x-forwarded-for", "x-real-ip"):
            self.assertIn("'%s'" % header, proxy)
        conditions = {name: [(c["leftValue"], c["rightValue"]) for c in
                             self.nodes[name]["parameters"]["conditions"]["conditions"]]
                      for name in ("Event Is Valid", "Report Or Held", "Needs A Log Row")}
        self.assertEqual(conditions, {"Event Is Valid": [("={{ $json.valid === true }}", True)],
                                      "Report Or Held": [("={{ $json.outcome === 'send' }}", True)],
                                      "Needs A Log Row": [("={{ $json.log === true }}", True)]})

    def test_answers(self):
        params = {name: self.nodes[name]["parameters"] for name in RESPONDS}
        self.assertEqual(params["Respond Not Found"], {"respondWith": "noData", "options": {"responseCode": 404}})
        self.assertEqual(params["Respond Event Rejected"]["options"], {"responseCode": 400})
        self.assertEqual(params["Respond Internal Error"]["options"], {"responseCode": 500})
        judge = "$('Judge Send Outcome').first().json"
        self.assertEqual(params["Respond Send Outcome"], {
            "respondWith": "json",
            "responseBody": "={{ { ok: %s.ok, outcome: %s.outcome, reason: %s.reason } }}" % (judge, judge, judge),
            "options": {"responseCode": "={{ %s.status }}" % judge}})

    def test_calls_pin_the_route_and_take_everything_else_from_the_checked_event(self):
        v = "$('Validate Sales Event').first().json"
        report = self.nodes[REPORT_CALL]["parameters"]
        held = self.nodes[HELD_CALL]["parameters"]
        for name, params in ((REPORT_CALL, report), (HELD_CALL, held)):
            self.assertEqual((params["source"], params["mode"], params["options"]),
                             ("database", "once", {"waitForSubWorkflow": True}), name)
            self.assertEqual(params["workflowId"], {"__rl": True, "value": PLACEHOLDERS[name], "mode": "id"}, name)
            self.assertEqual(params["workflowInputs"]["mappingMode"], "defineBelow", name)
            self.assertIs(params["workflowInputs"]["attemptToConvertTypes"], False, name)
        self.assertEqual(report["workflowInputs"]["value"], {f: "={{ %s.notice.%s }}" % (v, f)
                                                             for f in ("kind", "ref", "short", "lines", "report")})
        self.assertEqual([c["id"] for c in report["workflowInputs"]["schema"]], ["kind", "ref", "short", "lines", "report"])
        self.assertEqual(held["workflowInputs"]["value"], {
            "system": "AC2-SALES", "severity": "ERROR", "key": "={{ %s.key }}" % v,
            "short": "={{ %s.alert.short }}" % v, "lines": "={{ %s.alert.lines }}" % v})
        # This workflow sends nothing itself: no Gmail, no HTTP Request.
        self.assertFalse([n for n in self.workflow["nodes"] if n["type"] in ("n8n-nodes-base.gmail",
                                                                          "n8n-nodes-base.httpRequest")])

    def test_only_what_the_senders_never_log_is_logged_here(self):
        n = self.nodes[LOG]
        params = n["parameters"]
        self.assertEqual((params["resource"], params["operation"]), ("row", "insert"))
        self.assertEqual(params["dataTableId"], {"__rl": True, "value": PLACEHOLDERS[LOG], "mode": "id"})
        self.assertEqual(params["columns"]["value"],
                         {c: "={{ $('Judge Send Outcome').first().json.log_row.%s }}" % c for c in LOG_COLUMNS})
        self.assertEqual([c["id"] for c in params["columns"]["schema"]], LOG_COLUMNS)
        self.assertEqual(n.get("onError"), "continueRegularOutput")
        self.assertIs(n.get("alwaysOutputData"), True)

    def test_the_code_never_reads_request_headers(self):
        for name in (VALIDATE, JUDGE):
            code = self.nodes[name]["parameters"]["jsCode"]
            self.assertIsNone(re.search(r"\.headers|\[\s*['\"]headers", code), name)
            self.assertNotIn("$env", code, name)

    def test_the_check_mirrors_the_task_contract(self):
        code = self.nodes[VALIDATE]["parameters"]["jsCode"]
        self.assertEqual(js_array(code, "KINDS"), list(sw.KINDS))
        self.assertEqual(js_array(code, "HELD_CHANNELS"), list(sw.HELD_CHANNELS))
        self.assertEqual(sorted(re.findall(r"^  ([a-z_]+): '", code.split("const HELD_WHY = {")[1].split("};")[0],
                                           re.MULTILINE)), sorted(sw.HOLD_CODES))
        self.assertIn("body.schema !== '%s'" % sw.EVENT_SCHEMA, code)
        self.assertIn("body.schema === '%s'" % sw.MONTHLY_EVENT_SCHEMA, code)
        self.assertIn("const MONTHLY_KIND = '%s';" % sw.KIND_MONTHLY, code)
        for line in ("const MAX_LINES = 40;", "const MAX_BODY = 6000;", "const MAX_WEEK_AGE_DAYS = 8;",
                     "const MAX_EVENT_CHARS = 80000;"):
            self.assertIn(line, code)
        # The report check is the shared renderer's, copied in by the generator.
        generated = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True,
                                   timeout=60)
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        self.assertIn("sales_weekly_send.workflow.json", generated.stdout)

    def test_notes_readmes_and_runbooks(self):
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"]
                          if n["type"] == "n8n-nodes-base.stickyNote")
        self.assertTrue(notes.isascii())
        self.assertIn("Required manual configuration", notes)
        for text in list(PLACEHOLDERS.values()) + ["XB Accounts Notice Email", "XB Ops Alert Email", "AC2-SALES",
                                                   "SALES-WEEKLY", "xb_alert_email_log", "docs/sales_weekly.md"]:
            self.assertIn(text, notes)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### sales_weekly_send.workflow.json", readme)
        self.assertIn("Sales Reports - Send", ROOT_README.read_text(encoding="utf-8"))
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for text in list(PLACEHOLDERS.values()) + ["Sales Reports - Send", "A held week", "A held month", "live_kinds",
                                                   "[ Weekly Sales Test ]", "SALES-WEEKLY"]:
            self.assertIn(text, runbook)
        self.assertIn("Sales Reports - Send", SENDER_RUNBOOK.read_text(encoding="utf-8"))
        self.assertIn("`SALES-WEEKLY`", TABLE_DOC.read_text(encoding="utf-8"))
        for path in (README, RUNBOOK, SENDER_RUNBOOK, TABLE_DOC):
            emails = [e for e in EMAIL_RE.findall(path.read_text(encoding="utf-8"))
                      if e.rpartition("@")[2].lower() != "example.com"]
            self.assertEqual(emails, [], path.name)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class SalesWeeklySendCodeTests(tsw.Base):
    """The weekly task's real events through the committed Code nodes and on into the real senders."""

    def run_cases(self, cases):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SENDER), str(OPS_ALERT),
                                   str(path)], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        results = json.loads(done.stdout)
        for r in results:
            self.assertTrue(r["ok"], r.get("error"))
        return results

    def check(self, *bodies, now_ms=NOW_MS, settings=SENDER_TEST, render=False):
        return self.run_cases([{"body": b, "now_ms": now_ms, "settings": settings, "render": render} for b in bodies])

    def task_events(self):
        """What the task POSTs on Monday 7 Dec 09:00 with sending on: one event per report, in send order."""
        posted = []

        def poster(url, headers, body, timeout):
            posted.append(json.loads(body))
            return 200

        run = sw.SalesWeeklyRun(self.f.settings(channel_emails=True), tsw.NOW, poster=poster,
                                cred_reader=lambda target: "FAKE-SECRET")
        code, summary = run.run()
        self.assertEqual((code, summary["outcome"], summary["sent"]), (sw.EXIT_OK, "send", list(sw.KINDS)))
        return posted

    def held_event(self, code, channel):
        run = sw.SalesWeeklyRun(self.f.settings(), tsw.NOW, run_id="sw-20261207T120000-abc123")
        return run.event("held", hold=sw.Hold(code, channel))

    def monthly_event(self):
        """What the task POSTs for November, after the weekly report, on the first Monday from the 3rd."""
        posted = []
        run = sw.SalesWeeklyRun(self.f.settings(monthly_from_day=3), tsw.NOW, cred_reader=lambda target: "FAKE-SECRET",
                                poster=lambda url, headers, body, timeout: posted.append(json.loads(body)) or 200)
        self.assertEqual(run.run()[0], sw.EXIT_OK)
        self.assertEqual([e["schema"] for e in posted], [sw.EVENT_SCHEMA, sw.MONTHLY_EVENT_SCHEMA])
        return posted[1]

    def held_month(self, code, channel):
        run = sw.SalesWeeklyRun(self.f.settings(), tsw.NOW, run_id="sw-20261207T120000-abc123", month="2026-11")
        return run.event("held", hold=sw.Hold(code, channel), edition=run.editions[0])

    # ---- the real events ---- #
    def test_the_real_monthly_event_becomes_one_sales_notice_in_test_mode(self):
        event = self.monthly_event()
        # The weekly kinds are live here: the monthly one still goes to the owner's inbox until it is listed too.
        (r,) = self.check(event, settings=SENDER_LIVE, render=True)
        notice = event["notices"][0]
        self.assertEqual({k: v for k, v in r["out"][0]["json"].items() if k != "notice"},
                         {"valid": True, "outcome": "send", "key": "SALES_MONTHLY_ALL:month:2026-11"})
        self.assertEqual(r["call"], {k: notice[k] for k in ("kind", "ref", "short", "lines", "report")})
        self.assertEqual((r["accepted"]["valid"], r["accepted"]["system"], r["accepted"]["to"]),
                         (True, "ACCOUNTS-TEST", TEST_INBOX))
        self.assertEqual(r["raw"]["render_code"], "")
        msg = decode_raw(r["raw"]["raw"])
        self.assertRegex(msg["Subject"], r"^\[ Monthly Sales Test \] All Channels Nov 2026: S\$[0-9,]+ Net Sales")
        text, html = (part.get_content().replace("\r\n", "\n") for part in msg.iter_parts())
        self.assertIn("\nINFO | Nov 2026 - S$ ex-GST - AutoCount - compared with Oct 2026\n", text)
        # The email shows the drawing, and the text part keeps the tables with every figure.
        for heading in ("Where sales came from", "Month by month", "Top brands"):
            self.assertIn(heading, joined(html))
        for heading in ("BY CHANNEL", "MONTH BY MONTH SINCE OCT 2026", "BY BRAND"):
            self.assertIn("\n%s\n" % heading, text)

    def test_every_held_month_becomes_one_ops_alert_and_no_staff_email(self):
        cases = list(zip(sw.HOLD_CODES, reversed(sw.HELD_CHANNELS)))
        for (code, channel), r in zip(cases, self.check(*[self.held_month(*c) for c in cases])):
            with self.subTest(code=code):
                out = r["out"][0]["json"]
                self.assertEqual((out["valid"], out["outcome"], out["key"]), (True, "held", "sales_monthly_held:" + code))
                self.assertEqual((r["call"]["system"], r["call"]["key"]), ("AC2-SALES", "sales_monthly_held:" + code))
                self.assertIs(r["accepted"]["valid"], True, r["accepted"])
                lines = r["call"]["lines"]
                self.assertTrue(lines[0].startswith("The monthly sales email for 2026-11 was not sent: "), lines[0])
                self.assertIn("Code: %s | Part: %s | Run: sm-20261207T120000-abc123" % (code, channel), lines)
                self.assertIn('docs/sales_weekly.md, "A held month"', "\n".join(lines))
                self.assertNotIn("week ", " ".join(lines))

    def test_a_monthly_event_outside_its_contract_is_rejected(self):
        good = self.monthly_event()
        (self.f.record / sw.STATE_FILE).unlink()  # as if nothing was sent, so the weekly events are built again
        weekly = self.task_events()[-1]

        def send(**over):
            return dict(copy.deepcopy(good), **over)

        def notice(**over):
            e = copy.deepcopy(good)
            e["notices"][0].update(over)
            return e

        both = send(week_end="2026-12-06")
        cases = {
            "SALES_KEYS": [both, {k: v for k, v in good.items() if k != "month"}, dict(weekly, schema=good["schema"]),
                           dict(good, schema=weekly["schema"])],
            "SALES_EVENT": [send(event="sales_weekly")],
            "SALES_RUN_ID": [send(run_id=weekly["run_id"])],
            "SALES_MONTH": [send(month="2026-13"), send(month="2026-1"), send(month="2026-11-30"), send(month=None),
                            send(month="2026-11\n")],
            "SALES_STALE": [send(month="2026-10"), send(month="2026-12"), send(month="2025-11")],
            "SALES_KIND": [notice(kind="SALES_WEEKLY_ALL"), notice(kind="AP_DUE")],
            "SALES_REF": [notice(ref="month:2026-10"), notice(ref="week:2026-12-06")],
            "SALES_HOLD": [send(held_channel="brands")],
            "SALES_NOTICES": [send(notices=[])],
        }
        weekly_with_monthly_kind = copy.deepcopy(weekly)
        weekly_with_monthly_kind["notices"][0]["kind"] = "SALES_MONTHLY_ALL"
        cases["SALES_KIND"].append(weekly_with_monthly_kind)
        flat = [(reason, body) for reason, bodies in cases.items() for body in bodies]
        for (reason, body), r in zip(flat, self.check(*[b for _, b in flat])):
            with self.subTest(reason=reason, body=str(body)[:80]):
                self.assertEqual(r["out"], [{"json": {"valid": False, "reason": reason}}])
                self.assertIsNone(r["call"])

    def test_the_month_just_closed_is_accepted_on_any_day_of_the_next(self):
        # Singapore days: 1 Dec 00:30 SGT is still November in UTC, 1 Jan 00:30 SGT is still December.
        good = self.monthly_event()
        for utc, ok in (("2026-11-30T15:30:00Z", False), ("2026-11-30T16:30:00Z", True), ("2026-12-31T15:30:00Z", True),
                        ("2026-12-31T16:30:00Z", False)):
            (r,) = self.check(good, now_ms=int(datetime.fromisoformat(utc.replace("Z", "+00:00")).timestamp() * 1000))
            with self.subTest(utc=utc):
                self.assertEqual(r["out"][0]["json"]["valid"], ok, r["out"])
        # December's report in January: the year turns too.
        december = json.loads(json.dumps(good).replace('"2026-11"', '"2026-12"').replace("month:2026-11", "month:2026-12"))
        (r,) = self.check(december, now_ms=int(datetime(2027, 1, 4, 1, 0, tzinfo=timezone.utc).timestamp() * 1000))
        self.assertIs(r["out"][0]["json"]["valid"], True, r["out"])

    def test_each_real_report_event_becomes_one_sales_notice_in_test_mode(self):
        events = self.task_events()
        self.assertEqual([e["notices"][0]["kind"] for e in events], list(sw.KINDS))
        for event, r in zip(events, self.check(*events)):
            notice = event["notices"][0]
            (out,) = r["out"]
            with self.subTest(kind=notice["kind"]):
                self.assertEqual(out["json"]["valid"], True, out["json"])
                self.assertEqual((out["json"]["outcome"], out["json"]["key"]), ("send", notice["kind"] + ":week:2026-12-06"))
                self.assertEqual(r["call"], {k: notice[k] for k in ("kind", "ref", "short", "lines", "report")})
                acc = r["accepted"]
                self.assertIs(acc["valid"], True, acc)
                self.assertEqual((acc["system"], acc["to"], acc["cc"], acc["reply_to"]),
                                 ("ACCOUNTS-TEST", TEST_INBOX, "", TEST_INBOX))
                self.assertEqual(acc["mail"]["subject"].lower(), "[ weekly sales test ] " + notice["short"].lower())
                self.assertTrue(acc["mail"]["text"].startswith("TEST: would go to DIRECTOR, SALES_LEAD, cc OWNER\n"))

    def test_a_live_sales_kind_goes_to_the_fixed_roles_with_both_mime_parts(self):
        event = self.task_events()[-1]  # SALES_WEEKLY_ALL
        (r,) = self.check(event, settings=SENDER_LIVE, render=True)
        acc = r["accepted"]
        self.assertEqual((acc["system"], acc["to"], acc["cc"], acc["reply_to"]),
                         ("ACCOUNTS", "director@example.com, sales-lead@example.com", "owner@example.com",
                          "owner@example.com"))
        msg = decode_raw(r["raw"]["raw"])
        self.assertEqual(r["raw"]["render_code"], "")
        self.assertRegex(msg["Subject"], r"^\[ Weekly Sales \] All Channels Week to 6 Dec: S\$[0-9,]+ Net Sales")
        text, html = list(msg.iter_parts())
        self.assertEqual((text.get_content_type(), html.get_content_type()), ("text/plain", "text/html"))
        self.assertIn("X-BOUNDARIES - SALES</div>", html.get_content())
        self.assertTrue(text.get_content().replace("\r\n", "\n").endswith("Replies go to the owner."))

    def test_each_email_states_the_outcome_and_is_table_first(self):
        # Email tables E5 (decisions 1A, 2A): the subject names the channel, the week and the result; the
        # rendered email has the INFO status, S$ amounts, one note in the small print and no "What happened".
        events = self.task_events()
        subject_re = re.compile(r"^\[ Weekly Sales Test \] (Shopify|MG Store|JBM Store|Shopee and Lazada|"
                                r"All Channels) Week to 6 Dec: (S\$[0-9,]+ Net Sales(, ([+-][0-9.]+%|0\.0%|New))?|No Sales)$")
        for event, r in zip(events, self.check(*events, render=True)):
            notice = event["notices"][0]
            with self.subTest(kind=notice["kind"]):
                self.assertEqual(r["raw"]["render_code"], "")
                msg = decode_raw(r["raw"]["raw"])
                self.assertRegex(msg["Subject"], subject_re)
                text, html = (part.get_content().replace("\r\n", "\n") for part in msg.iter_parts())
                self.assertIn("\nINFO | Week to Sun 6 Dec 2026 - S$ ex-GST", text)
                self.assertIn("\n--\n%s\n" % notice["report"]["notes"][0], text)
                if notice["kind"] == sw.KIND_ALL:
                    self.assertIn("Where sales came from", html)
                    self.assertIn("Before GST, from AutoCount.", html)
                else:
                    self.assertIn("Definitions: sales_weekly.md", html)
                for gone in ("SGD", "What happened", "WHAT HAPPENED"):
                    self.assertNotIn(gone, text)
                    self.assertNotIn(gone, html)

    def test_a_sender_without_the_drawing_refuses_the_email_whole(self):
        # The live order (docs/sales_weekly.md): both workflows first, then the task. The other way round nothing half drawn goes out.
        event = self.monthly_event()
        self.assertIn("board", event["notices"][0]["report"])
        old = {path: re.sub(r"(?<!function )xbNoticeReportProblem\(", "xbReportProblem(", path.read_text(encoding="utf-8")) for path in (WORKFLOW, SENDER)}
        with tempfile.TemporaryDirectory() as tmp:
            for (name, code), outcome in zip((("WORKFLOW", old[WORKFLOW]), ("SENDER", old[SENDER])), ("SALES_REPORT", "NOTICE_REPORT_KEYS")):
                path = Path(tmp) / (name + ".json")
                path.write_text(code, encoding="utf-8")
                with self.subTest(old=name), unittest.mock.patch.dict(globals(), {name: path}):
                    (r,) = self.check(event)
                    out = r["out"][0]["json"] if name == "WORKFLOW" else r["accepted"]
                    self.assertEqual((out["valid"], out["reason"]), (False, outcome))

    def test_every_hold_becomes_one_ops_alert_and_no_staff_email(self):
        cases = [(code, channel) for code, channel in zip(sw.HOLD_CODES, sw.HELD_CHANNELS)]
        events = [self.held_event(code, channel) for code, channel in cases]
        for (code, channel), r in zip(cases, self.check(*events)):
            out = r["out"][0]["json"]
            with self.subTest(code=code):
                self.assertEqual((out["valid"], out["outcome"], out["key"]), (True, "held", "sales_weekly_held:" + code))
                self.assertEqual(r["call"]["system"], "AC2-SALES")
                self.assertEqual((r["call"]["severity"], r["call"]["key"], r["call"]["short"]),
                                 ("ERROR", "sales_weekly_held:" + code, "sales_weekly_held:" + code))
                self.assertIs(r["accepted"]["valid"], True, r["accepted"])
                lines = r["call"]["lines"]
                self.assertTrue(lines[0].startswith("The weekly sales emails for the week to 2026-12-06 were not sent: "))
                self.assertIn("Code: %s | Part: %s | Run: sw-20261207T120000-abc123" % (code, channel), lines)
                self.assertIn('docs/sales_weekly.md, "A held week"', "\n".join(lines))

    # ---- refusals ---- #
    def test_every_departure_from_the_contract_is_rejected(self):
        good = self.task_events()[1]  # SALES_WEEKLY_MG
        held = self.held_event("stale_data", "files")

        def send(**over):
            e = copy.deepcopy(good)
            e.update(over)
            return e

        def notice(**over):
            e = copy.deepcopy(good)
            e["notices"][0].update(over)
            return e

        def without(key):
            e = copy.deepcopy(good)
            del e[key]
            return e

        cases = {
            "SALES_BODY": [None, [], "text", 7],
            "SALES_KEYS": [without("run_id"), without("notices"), send(to="spy@example.com"),
                           send(recipients=["spy@example.com"]), send(test_mode=False)],
            "SALES_SCHEMA": [send(schema="xb.sales_weekly.v2"), send(schema=None)],
            "SALES_EVENT": [send(event="ac2_arap_weekly_summary")],
            "SALES_RUN_ID": [send(run_id=""), send(run_id="sw-2026-12-07"), send(run_id="sw-20261207T090000-ABCDEF"),
                             send(run_id="sw-20261207T090000-abc123\n"), send(run_id=7)],
            "SALES_WEEK": [send(week_end="2026-12-05"), send(week_end="2026-02-30"), send(week_end="06/12/2026"),
                           send(week_end=None)],
            "SALES_OUTCOME": [send(outcome="sent"), send(outcome=None)],
            "SALES_HOLD": [send(hold_code="stale_data"), send(held_channel="files"),
                           dict(held, hold_code="disk_full"), dict(held, held_channel="HEALTH"),
                           dict(held, hold_code=None)],
            "SALES_NOTICES": [send(notices=[]), send(notices=good["notices"] * 2), send(notices={}),
                              dict(held, notices=good["notices"])],
            "SALES_NOTICE_KEYS": [notice(to="spy@example.com"), send(notices=["x"]),
                                  send(notices=[{k: v for k, v in good["notices"][0].items() if k != "report"}])],
            # Only the five sales kinds: an accounts kind can never be sent from here.
            "SALES_KIND": [notice(kind="AR_OVERDUE_WEEKLY"), notice(kind="sales_weekly_mg"), notice(kind=None)],
            "SALES_REF": [notice(ref="week:2026-11-29"), notice(ref="2026-12-06")],
            "SALES_SHORT": [notice(short=""), notice(short="   "), notice(short="x" * 101), notice(short="café"),
                            notice(short="a\nb")],
            "SALES_LINES": [notice(lines=[]), notice(lines="one"), notice(lines=["ok"] * 41),
                            notice(lines=["x" * 301]), notice(lines=["tab\there"]), notice(lines=[1])],
            "SALES_REPORT": [notice(report=None), notice(report={"title": "x"}),
                             notice(report=dict(good["notices"][0]["report"], headline="<b>\nhi</b>"))],
            "SALES_SIZE": [notice(lines=["x"] * 40, report=dict(good["notices"][0]["report"],
                                                                 notes=["n" * 200] * 4, padding="p" * 80000))],
        }
        flat = [(reason, body) for reason, bodies in cases.items() for body in bodies]
        for (reason, body), r in zip(flat, self.check(*[b for _, b in flat])):
            with self.subTest(reason=reason, body=str(body)[:80]):
                self.assertEqual(r["out"], [{"json": {"valid": False, "reason": reason}}])
                self.assertIsNone(r["call"])
        (two,) = self.run_cases([{"bodies": [good, good], "now_ms": NOW_MS, "settings": SENDER_TEST}])
        self.assertEqual(two["out"], [{"json": {"valid": False, "reason": "SALES_ITEM_COUNT"}}])

    def test_only_last_complete_week_is_accepted(self):
        good = self.task_events()[0]
        # Sun 6 Dec is 1 day old on Monday 7 Dec; a by-hand run on Sat 12 Dec is 6 days, Mon 14 Dec 8 days.
        for days, ok in ((0, False), (1, True), (6, True), (8, True), (9, False), (-1, False)):
            now = NOW_MS + (days - 1) * DAY_MS
            (r,) = self.check(good, now_ms=now)
            with self.subTest(days=days):
                self.assertEqual(r["out"][0]["json"]["valid"], ok, r["out"])
                if not ok:
                    self.assertEqual(r["out"][0]["json"]["reason"], "SALES_STALE")
        # The day is Singapore's (G2 round 1 L4): Monday 00:30 SGT is still Sunday 16:30 UTC, and the week to
        # that Sunday is already 1 day old; Sunday 23:30 SGT is not.
        for utc, ok in (("2026-12-06T16:30:00Z", True), ("2026-12-06T15:30:00Z", False)):
            now = int(datetime.fromisoformat(utc.replace("Z", "+00:00")).timestamp() * 1000)
            (r,) = self.check(good, now_ms=now)
            with self.subTest(utc=utc):
                self.assertEqual(r["out"][0]["json"]["valid"], ok, r["out"])

    # ---- the answer the task reads ---- #
    def test_each_sender_answer_gets_its_http_answer_and_log_decision(self):
        send = {"valid": True, "outcome": "send", "key": "SALES_WEEKLY_MG:week:2026-12-06"}
        held = {"valid": True, "outcome": "held", "key": "sales_weekly_held:stale_data"}
        table = [
            (send, {"outcome": "sent", "reason": ""}, 200, "sent", "", False),
            (send, {"outcome": "sent", "reason": "render_failed"}, 200, "sent", "render_failed", False),
            (send, {"outcome": "held", "reason": "NOTICE_DUPLICATE"}, 200, "held", "NOTICE_DUPLICATE", False),
            # The sender logged these itself (send_failed or held rows): the task retries next hour.
            (send, {"outcome": "send_failed", "reason": "gmail_error"}, 503, "send_failed", "gmail_error", False),
            (send, {"outcome": "held", "reason": "NOTICE_FLOOD"}, 503, "held", "NOTICE_FLOOD", False),
            # The sender never logs these: one SALES-WEEKLY send_failed row from here.
            (send, {"outcome": "rejected", "reason": "NOTICE_SETTINGS"}, 422, "rejected", "NOTICE_SETTINGS", True),
            (send, {"outcome": "maybe", "reason": "x"}, 502, "unknown", "", True),
            (send, {"error": {"message": "Workflow is not active"}}, 502, "call_failed", "", True),
            (held, {"ok": True, "outcome": "sent", "code": ""}, 200, "sent", "", False),
            (held, {"ok": True, "outcome": "folded", "code": ""}, 200, "folded", "", False),
            (held, {"ok": False, "outcome": "send_failed", "code": "http_503"}, 503, "send_failed", "http_503", False),
            (held, {"ok": False, "outcome": "rejected", "code": "OPS_ALERT_LINES"}, 422, "rejected", "OPS_ALERT_LINES", True),
            (held, {"ok": False, "outcome": "error", "code": ""}, 502, "error", "", True),
            (held, {"ok": False, "outcome": "sent", "code": ""}, 502, "unknown", "", True),
            (held, {"error": {"message": "boom"}}, 502, "call_failed", "", True),
        ]
        results = self.run_cases([{"judge": True, "checked": c, "answer": a, "now_ms": NOW_MS} for c, a, *_ in table])
        for (checked, answer, status, outcome, reason, log), r in zip(table, results):
            j = r["judge"]
            with self.subTest(route=checked["outcome"], answer=answer):
                self.assertEqual((j["status"], j["ok"], j["outcome"], j["reason"], j["log"]),
                                 (status, status == 200, outcome, reason, log))
                self.assertEqual(j["log_row"], {"system": "SALES-WEEKLY", "key": checked["key"], "severity": "ERROR",
                                                "outcome": "send_failed", "code": outcome, "folded_count": 0,
                                                "sent_at": "2026-12-07T01:30:00.000Z"})
        # A reason outside the closed code shape never reaches the answer.
        (r,) = self.run_cases([{"judge": True, "checked": send, "now_ms": NOW_MS,
                                "answer": {"outcome": "rejected", "reason": "ask spy@example.com"}}])
        self.assertEqual(r["judge"]["reason"], "")

    def test_the_task_marks_a_report_sent_only_on_a_2xx_answer(self):
        # The task's side of the contract (scripts/sales_weekly.py post): 503, 502 and 422 mean try again.
        statuses = iter([200, 503, 502, 422, 200])
        run = sw.SalesWeeklyRun(self.f.settings(channel_emails=True), tsw.NOW, poster=lambda *a: next(statuses),
                                cred_reader=lambda t: "FAKE")
        code, summary = run.run()
        self.assertEqual(code, sw.EXIT_POST_FAILED)
        self.assertEqual(summary["sent"], [sw.KINDS[0], sw.KINDS[4]])
        self.assertEqual(summary["failed"], list(sw.KINDS[1:4]))


if __name__ == "__main__":
    unittest.main()
