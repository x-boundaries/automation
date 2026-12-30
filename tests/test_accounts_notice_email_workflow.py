"""Offline contract of the inactive shared "XB Accounts Notice Email" n8n sub-workflow (#321 B1, email format S2).

No n8n instance, Gmail account or Data Table is contacted. The committed Code nodes are executed
with the local Node runtime against synthetic requests, settings and log rows. Every value here is
fake (example.com addresses, made-up customers and amounts).
"""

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
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from email_alert_samples import joined  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "accounts_notice_email.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
ROOT_README = ROOT / "README.md"
RUNBOOK = ROOT / "docs" / "accounts_notice_email.md"
TABLE_DOC = ROOT / "docs" / "ops_alert_email_log.md"
TRIGGER = "When Called By Another Workflow"
SETTINGS = "Notice Settings"
VALIDATE = "Validate Notice Request"
READ = "Read Recent Notices"
FIND = "Find Same Notice"
DECIDE = "Decide Send Or Hold"
RENDER = "Render Email"
GMAIL = "Send Notice Email"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
TABLE_PLACEHOLDER = "REPLACE_WITH_ALERT_LOG_TABLE_ID"
SETTING_PLACEHOLDERS = {
    "test_recipient": "REPLACE_WITH_OPERATIONS_INBOX_EMAIL",
    "director": "REPLACE_WITH_DIRECTOR_EMAIL",
    "accounts_lead": "REPLACE_WITH_ACCOUNTS_LEAD_EMAIL",
    "accounts_inbox": "REPLACE_WITH_ACCOUNTS_INBOX_EMAIL",
    "sales_lead": "REPLACE_WITH_SALES_LEAD_EMAIL",
    "owner": "REPLACE_WITH_OWNER_EMAIL",
    "buying_lead": "REPLACE_WITH_BUYING_LEAD_EMAIL",
    "recipient_sheet": "REPLACE_WITH_RECIPIENT_LIST_SPREADSHEET_ID",
}
INPUT_FIELDS = [("kind", "string"), ("ref", "string"), ("short", "string"), ("lines", "array"), ("report", "object")]
LOG_COLUMNS = ["system", "key", "severity", "outcome", "code", "folded_count", "sent_at"]
LOG_NODES = ("Log Notice Sent", "Log Send Failed", "Log Not Sent", "Log Not Handled")
RETURN_NODES = ("Return Sent", "Return Send Failed", "Return Not Sent", "Return Rejected", "Return Internal Error")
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
    (TRIGGER, 0, SETTINGS),
    (SETTINGS, 0, VALIDATE),
    (VALIDATE, 0, "Request Is Valid"),
    (VALIDATE, 1, "Log Not Handled"),
    ("Request Is Valid", 0, READ),
    ("Request Is Valid", 1, "Request Was Refused"),
    ("Request Was Refused", 0, "Return Rejected"),
    ("Request Was Refused", 1, "Log Not Handled"),
    (READ, 0, FIND),
    (FIND, 0, DECIDE),
    (DECIDE, 0, "Send It"),
    (DECIDE, 1, "Log Not Handled"),
    ("Send It", 0, "Kind Has A List"),
    ("Kind Has A List", 0, "Read Recipient List"),
    ("Kind Has A List", 1, RENDER),
    ("Read Recipient List", 0, "Choose Recipients"),
    ("Choose Recipients", 0, RENDER),
    (RENDER, 0, "Email Was Written"),
    (RENDER, 1, "Log Not Handled"),
    ("Email Was Written", 0, GMAIL),
    ("Email Was Written", 1, "Log Not Handled"),
    ("Send It", 1, "Notice Was Held"),
    ("Notice Was Held", 0, "Log Not Sent"),
    ("Notice Was Held", 1, "Log Not Handled"),
    ("Log Not Handled", 0, "Return Internal Error"),
    (GMAIL, 0, "Log Notice Sent"),
    (GMAIL, 1, "Classify Send Error"),
    ("Log Notice Sent", 0, "Return Sent"),
    ("Classify Send Error", 0, "Try Sending Again"),
    ("Try Sending Again", 0, "Wait Before Next Try"),
    ("Try Sending Again", 1, "Log Send Failed"),
    ("Wait Before Next Try", 0, GMAIL),
    ("Log Send Failed", 0, "Return Send Failed"),
    ("Log Not Sent", 0, "Return Not Sent"),
}
# kind -> (name in the subject's bracket, subject words for short "2026-12-07", to roles, cc roles, Reply-To role,
# footer line in real mode)
ACCOUNTS = ("ACCOUNTS_INBOX", "Replies go to the accounts inbox.")
SALES = ("OWNER", "Replies go to the owner.")
KINDS = {
    "AR_OVERDUE_WEEKLY": ("Accounts", "Overdue Customers, Week of 7 Dec 2026", ["DIRECTOR"], ["ACCOUNTS_LEAD"]) + ACCOUNTS,
    "AP_DUE": ("Accounts", "Supplier Payments Due, 7 Dec 2026", ["DIRECTOR"], ["ACCOUNTS_LEAD"]) + ACCOUNTS,
    "CONSIGN_MATCH": ("Consignment Check", "2026-12-07", ["ACCOUNTS_INBOX"], []) + ACCOUNTS,
    "CONSIGN_REVIEW": ("Consignment Check", "2026-12-07", ["ACCOUNTS_INBOX"], ["DIRECTOR"]) + ACCOUNTS,
    # The weekly sales reports (#246 SW2): to the director and the sales lead, cc and replies to the owner.
    "SALES_WEEKLY_SHOPIFY": ("Weekly Sales", "2026-12-07", ["DIRECTOR", "SALES_LEAD"], ["OWNER"]) + SALES,
    "SALES_WEEKLY_MG": ("Weekly Sales", "2026-12-07", ["DIRECTOR", "SALES_LEAD"], ["OWNER"]) + SALES,
    "SALES_WEEKLY_JBM": ("Weekly Sales", "2026-12-07", ["DIRECTOR", "SALES_LEAD"], ["OWNER"]) + SALES,
    "SALES_WEEKLY_MARKETPLACE": ("Weekly Sales", "2026-12-07", ["DIRECTOR", "SALES_LEAD"], ["OWNER"]) + SALES,
    "SALES_WEEKLY_ALL": ("Weekly Sales", "2026-12-07", ["DIRECTOR", "SALES_LEAD"], ["OWNER"]) + SALES,
    # The monthly All channels report (#292), same roles.
    "SALES_MONTHLY_ALL": ("Monthly Sales", "2026-12-07", ["DIRECTOR", "SALES_LEAD"], ["OWNER"]) + SALES,
    # The monthly stock issue email (#197, #292): the owner only.
    "STOCK_ISSUES_MONTHLY": ("Monthly Stock Issues", "2026-12-07", ["OWNER"], []) + SALES,
    # The weekly restock email (#292): the buying lead only, replies to the owner.
    "RESTOCK_WEEKLY": ("Weekly Restock", "2026-12-07", ["BUYING_LEAD"], []) + SALES,
    # The item import (#546): the owner, or the addresses on its list (tests/test_item_results_mail_workflow.py).
    "ITEM_IMPORT": ("Item Import", "2026-12-07", ["OWNER"], []) + SALES,
}
SALES_KINDS = [k for k in KINDS if k.startswith("SALES_")]
ACCOUNT_KINDS = [k for k in KINDS if k not in SALES_KINDS]
TEST_INBOX = "ops-inbox@example.com"
ROLE_ADDRESS = {
    "DIRECTOR": "director@example.com",
    "ACCOUNTS_LEAD": "accounts-lead@example.com",
    "ACCOUNTS_INBOX": "accounts@example.com",
    "SALES_LEAD": "sales-lead@example.com",
    "OWNER": "owner@example.com",
    "BUYING_LEAD": "buying-lead@example.com",
}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
AMOUNT = "S$12,345.67"
CANARY = "CANARY-NOTE-0001-XYZ"
# 7 Dec 2026 09:30:00 SGT, a fixed clock for every Decide run.
NOW = datetime(2026, 12, 7, 1, 30, 0, tzinfo=timezone.utc)
NOW_ISO = "2026-12-07T01:30:00.000Z"

HARNESS = r"""
const fs = require('fs');
const [workflowPath, casesPath] = process.argv.slice(2);
const wf = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const codeOf = (name) => wf.nodes.find((n) => n.name === name).parameters.jsCode;
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const realNow = Date.now;
const results = cases.map((c) => {
  const $input = { all: () => c.raw || c.items.map((json) => ({ json })), first: () => ({ json: c.items[0] }) };
  const $ = (name) => {
    if (!(name in { ...c.nodes, ...c.raw_nodes })) throw new Error('unexpected node reference: ' + name);
    const list = (c.raw_nodes || {})[name] || c.nodes[name].map((json) => ({ json }));
    return { first: () => list[0], all: () => list };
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
        "kind": "AR_OVERDUE_WEEKLY",
        "ref": "week:2026-12-07",
        "short": "2026-12-07",
        "lines": ["Customers overdue: " + AMOUNT + " across 3 customers (+S$100.00 since last week)", "",
                  "- 300-T001 Example Customer Pte Ltd: " + AMOUNT + " overdue, oldest 45 days"],
    }
    value.update(overrides)
    return value


TRIAL_GMAIL_ID = "18f0a1b2c3d4e5f6"


def trial(source="TC", result="FILED", month="NOV 2026", invoice="...042",
          drive="https://drive.google.com/file/d/FILEID1234567/view", gmail=TRIAL_GMAIL_ID):
    """An INTAKE_TRIAL request as the intakes build it (#117 G1-T): fake ids only."""
    return {
        "kind": "INTAKE_TRIAL",
        "ref": "trial:" + source.lower() + "-" + gmail,
        "short": source + " " + result + " " + ("month unknown" if month == "unknown" else month),
        "lines": ["Source: " + source, "Result: " + result, "Month: " + month, "Invoice number: " + invoice,
                  "Drive file: " + drive, "Gmail message: ..." + gmail[-3:]],
    }


def settings(test_mode=True, **overrides):
    """Every role filled and every kind listed in live_kinds (the committed copy lists none)."""
    value = {
        "test_mode": test_mode,
        "live_kinds": ",".join(KINDS),
        "test_recipient": TEST_INBOX,
        "director": ROLE_ADDRESS["DIRECTOR"],
        "accounts_lead": ROLE_ADDRESS["ACCOUNTS_LEAD"],
        "accounts_inbox": ROLE_ADDRESS["ACCOUNTS_INBOX"],
        "sales_lead": ROLE_ADDRESS["SALES_LEAD"],
        "owner": ROLE_ADDRESS["OWNER"],
        "buying_lead": ROLE_ADDRESS["BUYING_LEAD"],
    }
    value.update(overrides)
    return value


def accepted(test_mode=True, **overrides):
    """A Validate output for Decide: only the fields Decide reads."""
    req = request(**overrides)
    return {"valid": True, "system": "ACCOUNTS-TEST" if test_mode else "ACCOUNTS", "kind": req["kind"],
            "ref": req["ref"], "key": req["kind"] + ":" + req["ref"]}


def row(minutes_ago, key="AR_OVERDUE_WEEKLY:week:2026-12-07", outcome="sent", system="ACCOUNTS-TEST", **extra):
    at = NOW - timedelta(minutes=minutes_ago)
    value = {"id": int(10_000_000 - minutes_ago), "system": system, "key": key, "severity": "INFO",
             "outcome": outcome, "code": "", "folded_count": 0,
             "sent_at": at.isoformat().replace("+00:00", "Z"), "createdAt": at.isoformat(),
             "updatedAt": at.isoformat()}
    value.update(extra)
    return value


def small_report(**overrides):
    """A valid tier 2 report with fake figures."""
    value = {
        "title": "Weekly AR/AP summary", "period": "Week of Mon 7 Dec 2026",
        "headline": "Customers owe " + AMOUNT + " overdue.",
        "kpis": [{"label": "Customers overdue", "value": AMOUNT, "delta": "+S$100.00 vs last week", "tone": "neg"}],
        "sections": [{"heading": "Customers overdue", "kind": "table",
                      "columns": [{"label": "Customer", "align": "left"}, {"label": "Overdue", "align": "right"}],
                      "rows": [{"cells": ["Example Customer Pte Ltd", AMOUNT], "tag": "300-T001", "bar": 100}]}],
        "notes": ["Fake data."],
    }
    value.update(overrides)
    return value


def brief_report(**overrides):
    """A valid table-first report (email tables E1): a status, a Next line, badge column, fake values only."""
    value = {
        "title": "3 invoices to approve", "status": "TO DO", "period": "Fri 11 Dec 2026",
        "headline": "3 supplier invoices wait for approval.",
        "kpis": [],
        "sections": [{"heading": "", "kind": "table",
                      "columns": [{"label": "Supplier", "align": "left"}, {"label": "Invoice", "align": "left"},
                                  {"label": "Dated", "align": "right"}, {"label": "Status", "align": "left", "badge": True}],
                      "rows": [{"cells": ["Example Supplies Pte Ltd", "...042", "2026-12-01", "WAITING"]},
                               {"cells": ["Sample Trading", "...317", "2026-12-03", "CHECK"], "tones": ["none", "none",
                                                                                                       "warn", "none"]},
                               {"cells": ["Test Outdoor Co", "...905", "2026-12-04", ""]}]}],
        "next": "Approve or reject each invoice on the approval page.",
        "notes": ["Totals and the invoice PDF are on the page and in the Sheet."],
    }
    value.update(overrides)
    return value


HOSTILE = ["Export <script>alert(1)</script>", '"><img src=x onerror=alert(1)>', "Hour: <b>14</b> & 'more'",
           "<!-- x --><style>*{display:none}</style>", '<a href="https://example.com/x">click</a>',
           "{{ $json.secret }} ${x} </td></tr></table>", "=cmd|calc & <iframe>", "&amp; &lt; literal"]


def decode_raw(raw):
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)


def text_of(part):
    return joined(part.get_content().replace("\r\n", "\n"))


DAY = 24 * 60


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


def edges_of(workflow):
    return {
        (source, index, link["node"])
        for source, outputs in workflow["connections"].items()
        for index, branch in enumerate(outputs["main"])
        for link in branch
    }


def reachable(edges, start):
    seen, todo = set(), [start]
    while todo:
        node = todo.pop()
        for source, _, target in edges:
            if source == node and target not in seen:
                seen.add(target)
                todo.append(target)
    return seen


def assignments(node):
    return {a["name"]: a["value"] for a in node["parameters"]["assignments"]["assignments"]}


class AccountsNoticeEmailShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load_workflow()
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}

    def test_inactive_hidden_saves_nothing_and_free_of_live_identity(self):
        self.assertEqual(self.workflow["name"], "XB Accounts Notice Email")
        self.assertIs(self.workflow["active"], False)
        settings_ = self.workflow["settings"]
        self.assertIs(settings_["availableInMCP"], False)
        self.assertEqual(settings_["callerPolicy"], "workflowsFromSameOwner")
        self.assertEqual(settings_["timezone"], "Asia/Singapore")
        # Lines carry customer and supplier amounts: no execution is kept, success or error.
        self.assertEqual(settings_["saveDataSuccessExecution"], "none")
        self.assertEqual(settings_["saveDataErrorExecution"], "none")
        self.assertIs(settings_["saveManualExecutions"], False)
        self.assertIs(settings_["saveExecutionProgress"], False)
        self.assertIsNone(self.workflow["staticData"])
        self.assertNotIn("pinData", self.workflow)
        for node in self.workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
            self.assertIn(node["type"], ALLOWED_TYPES, node["name"])

    def test_no_credential_id_address_or_staff_name_anywhere(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        for trail, key, _ in walk_keys(json.loads(text)):
            self.assertNotIn(key.lower(), ("credentials", "credentialid", "credential_id"), trail)
        self.assertEqual(EMAIL_RE.findall(text), [])
        for path in (README, RUNBOOK, TABLE_DOC):
            emails = [e for e in EMAIL_RE.findall(path.read_text(encoding="utf-8"))
                      if e.rpartition("@")[2].lower() != "example.com"]
            self.assertEqual(emails, [], path.name)

    def test_trigger_declares_exactly_the_closed_input(self):
        trigger = self.nodes[TRIGGER]
        self.assertEqual(trigger["type"], "n8n-nodes-base.executeWorkflowTrigger")
        params = trigger["parameters"]
        self.assertEqual(params["inputSource"], "workflowInputs")
        self.assertEqual([(v["name"], v["type"]) for v in params["workflowInputs"]["values"]], INPUT_FIELDS)
        triggers = [n for n in self.workflow["nodes"] if "trigger" in n["type"].lower() or n["type"].endswith("webhook")]
        self.assertEqual([n["name"] for n in triggers], [TRIGGER])

    def test_edges_are_exactly_the_reviewed_graph(self):
        edges = edges_of(self.workflow)
        self.assertEqual(edges, EXPECTED_EDGES)
        working = {name for name, node in self.nodes.items() if node["type"] != "n8n-nodes-base.stickyNote"}
        self.assertEqual(working, {e[0] for e in EXPECTED_EDGES} | {e[2] for e in EXPECTED_EDGES})
        # Every path ends in a Return node; nothing stops the caller with an error.
        self.assertEqual(working - {e[0] for e in EXPECTED_EDGES}, set(RETURN_NODES))
        for name in (VALIDATE, DECIDE, RENDER, GMAIL):
            self.assertEqual(self.nodes[name].get("onError"), "continueErrorOutput", name)
        # A rejected request can never reach Gmail or the log; one with no result at all never reaches Gmail.
        self.assertEqual({t for s, _, t in edges if s == "Return Rejected" or (s, _) == ("Request Was Refused", 0)}, {"Return Rejected"})
        self.assertEqual(reachable(edges, "Log Not Handled"), {"Return Internal Error"})
        # Gmail is reached only through the decision's "send" branch, then Render Email; again only after "no connection".
        # Between the two only a kind with a list of its own reads that list, and it goes on to Render Email in every case.
        self.assertEqual({(s, i) for s, i, t in edges if t == RENDER}, {("Kind Has A List", 1), ("Choose Recipients", 0)})
        self.assertEqual([(s, i) for s, i, t in edges if t == "Kind Has A List"], [("Send It", 0)])
        for name in ("Read Recipient List", "Choose Recipients"):
            self.assertEqual(self.nodes[name].get("onError"), "continueRegularOutput", name)
        self.assertEqual({(s, i) for s, i, t in edges if t == GMAIL}, {("Email Was Written", 0), ("Wait Before Next Try", 0)})
        send_it = self.nodes["Send It"]["parameters"]["conditions"]["conditions"]
        self.assertEqual([(c["leftValue"], c["rightValue"]) for c in send_it], [("={{ $json.send === true }}", True)])
        valid = self.nodes["Request Is Valid"]["parameters"]["conditions"]["conditions"]
        self.assertEqual([(c["leftValue"], c["rightValue"]) for c in valid], [("={{ $json.valid === true }}", True)])

    def test_a_failed_log_read_reaches_decide_once(self):
        read = self.nodes[READ]
        self.assertEqual(read.get("onError"), "continueRegularOutput")
        self.assertIs(read.get("alwaysOutputData"), True)
        self.assertEqual(self.workflow["connections"][READ], {"main": [[{"node": FIND, "type": "main", "index": 0}]]})
        params = read["parameters"]
        self.assertEqual((params["resource"], params["operation"]), ("row", "get"))
        self.assertEqual(params["dataTableId"], {"__rl": True, "value": TABLE_PLACEHOLDER, "mode": "id"})
        # Only this request's own system (ACCOUNTS or ACCOUNTS-TEST) is read.
        self.assertEqual(params["matchType"], "allConditions")
        self.assertEqual(params["filters"], {"conditions": [
            {"keyName": "system", "condition": "eq", "keyValue": "={{ $json.system }}"}]})
        self.assertEqual((params["returnAll"], params["limit"]), (False, 1000))
        self.assertEqual((params["orderBy"], params["orderByColumn"], params["orderByDirection"]), (True, "id", "DESC"))

    def test_the_log_is_asked_for_this_very_notice_too(self):
        find, read = self.nodes[FIND], self.nodes[READ]
        self.assertEqual({k: find[k] for k in ("onError", "alwaysOutputData", "executeOnce")},
                         {"onError": "continueRegularOutput", "alwaysOutputData": True, "executeOnce": True})  # up to 1,000 rows go in
        self.assertEqual(self.workflow["connections"][FIND], {"main": [[{"node": DECIDE, "type": "main", "index": 0}]]})
        request_ = "={{ $('Validate Notice Request').first().json.%s }}"
        self.assertEqual(find["parameters"], {**read["parameters"], "limit": 50, "filters": {"conditions": [
            {"keyName": "system", "condition": "eq", "keyValue": request_ % "system"},
            {"keyName": "key", "condition": "eq", "keyValue": request_ % "key"},
            {"keyName": "outcome", "condition": "eq", "keyValue": "sent"}]}})

    def test_settings_node_holds_only_placeholders_and_starts_in_test_mode(self):
        node = self.nodes[SETTINGS]
        self.assertEqual(node["type"], "n8n-nodes-base.set")
        self.assertFalse(node["parameters"].get("includeOtherFields", False))
        values = assignments(node)
        # Test mode, and no kind may reach staff even after test_mode is turned off (live_kinds empty).
        self.assertEqual(values, {"test_mode": True, "live_kinds": "", **SETTING_PLACEHOLDERS})
        types = {a["name"]: a["type"] for a in node["parameters"]["assignments"]["assignments"]}
        self.assertEqual((types["test_mode"], types["live_kinds"]), ("boolean", "string"))

    def test_send_posts_only_the_rendered_message_to_the_gmail_api(self):
        # The Gmail node cannot send a text part with HTML, so the send is the Gmail API messages.send call
        # (the same call the Gmail node makes) with the bound Gmail OAuth2 credential.
        node = self.nodes[GMAIL]
        self.assertEqual((node["type"], node["typeVersion"]), ("n8n-nodes-base.httpRequest", 4.2))
        self.assertEqual(node["parameters"], {
            "method": "POST",
            "url": GMAIL_SEND_URL,
            "authentication": "predefinedCredentialType",
            "nodeCredentialType": "gmailOAuth2",
            "sendBody": True,
            "contentType": "json",
            "specifyBody": "json",
            "jsonBody": "={{ JSON.stringify({ raw: $('Render Email').first().json.raw }) }}",
            "options": {"redirect": {"redirect": {"followRedirects": False}}, "timeout": 60000},
        })
        # No automatic retry: a retry after a timeout can double-send (same rule as the ops alert).
        self.assertIs(node.get("retryOnFail"), False)
        for key in ("maxTries", "waitBetweenTries", "continueOnFail", "alwaysOutputData"):
            self.assertNotIn(key, node)
        senders = [n["name"] for n in self.workflow["nodes"]
                   if n["type"] in ("n8n-nodes-base.gmail", "n8n-nodes-base.httpRequest")]
        # The other call only reads: the list of addresses of a kind that has one.
        self.assertEqual(senders, ["Read Recipient List", GMAIL])
        self.assertEqual(self.nodes["Read Recipient List"]["parameters"]["method"], "GET")
        # Recipients, subject and body reach the message only through Render Email, which reads them from
        # Validate Notice Request (fixed by kind) and never from the report.
        render = self.nodes[RENDER]["parameters"]["jsCode"]
        self.assertIn("xbBuildMime({ to, cc: req.cc, replyTo: req.reply_to, subject: mail.subject,", render)
        self.assertIn("const to = list.to || req.to;", render)
        self.assertNotIn("report.to", render)

    def test_every_accepted_outcome_is_logged_and_a_log_failure_never_blocks(self):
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
            if name == "Log Not Handled":  # no decision to take from: tests/test_email_sender_whole_runs.py checks its row
                continue
            # Every logged value comes from the decision's log row (keys and codes) or a fixed word.
            for column, value in columns["value"].items():
                self.assertTrue(value.startswith("={{ $('Decide Send Or Hold').first().json.log_row.")
                                or value in ("sent", "send_failed")
                                or value == "={{ $('Classify Send Error').first().json.send_code }}"
                                or value == "={{ $('Render Email').first().json.render_code }}",
                                (name, column, value))
            outcomes[name] = (columns["value"]["outcome"], columns["value"]["code"])
        self.assertEqual(outcomes["Log Notice Sent"], ("sent", "={{ $('Render Email').first().json.render_code }}"))
        self.assertEqual(outcomes["Log Send Failed"],
                         ("send_failed", "={{ $('Classify Send Error').first().json.send_code }}"))
        self.assertEqual(outcomes["Log Not Sent"][0], "={{ $('Decide Send Or Hold').first().json.log_row.outcome }}")

    def test_answers_are_closed_and_never_thrown(self):
        expected = {
            "Return Sent": {"outcome": "sent", "reason": "={{ $('Render Email').first().json.render_code }}"},
            "Return Send Failed": {"outcome": "send_failed",
                                   "reason": "={{ $('Classify Send Error').first().json.send_code }}"},
            "Return Not Sent": {"outcome": "={{ $('Decide Send Or Hold').first().json.log_row.outcome }}",
                                "reason": "={{ $('Decide Send Or Hold').first().json.log_row.code }}"},
            "Return Rejected": {"outcome": "rejected", "reason": "={{ $json.reason }}"},
            "Return Internal Error": {"outcome": "send_failed", "reason": "NOTICE_INTERNAL"},
        }
        for name in RETURN_NODES:
            node = self.nodes[name]
            self.assertEqual([a["name"] for a in node["parameters"]["assignments"]["assignments"]],
                             ["outcome", "reason"], name)
            self.assertFalse(node["parameters"].get("includeOtherFields", False), name)
            self.assertEqual(assignments(node), expected[name], name)
        types = {n["type"] for n in self.workflow["nodes"]}
        self.assertNotIn("n8n-nodes-base.stopAndError", types)

    def test_limits_are_named_settings(self):
        code = self.nodes[DECIDE]["parameters"]["jsCode"]
        for line in ("const DEDUPE_DAYS = 30;", "const KIND_CAP = 10;", "const TOTAL_CAP = 25;"):
            self.assertIn(line, code)
        validate = self.nodes[VALIDATE]["parameters"]["jsCode"]
        for line in ("const MAX_LINES = 40;", "const MAX_BODY = 6000;"):
            self.assertIn(line, validate)

    def test_notes_runbook_and_readmes(self):
        notes = "\n".join(
            n["parameters"]["content"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.stickyNote")
        self.assertIn("Required manual configuration", notes)
        for kind in list(KINDS) + ["INTAKE_TRIAL"]:
            self.assertIn(kind, notes)
        for text in ("Test mode", "NOTICE_DUPLICATE", "NOTICE_FLOOD", "xb_alert_email_log", "send_failed",
                     "Reply-To", "docs/accounts_notice_email.md", "live_kinds"):
            self.assertIn(text, notes)
        self.assertTrue(notes.isascii())
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### accounts_notice_email.workflow.json", readme)
        self.assertIn("XB Accounts Notice Email", readme)
        self.assertIn("XB Accounts Notice Email", ROOT_README.read_text(encoding="utf-8"))
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for text in list(KINDS) + list(SETTING_PLACEHOLDERS.values()) + [
                TABLE_PLACEHOLDER, "NOTICE_DUPLICATE", "NOTICE_FLOOD", "NOTICE_SETTINGS", "NOTICE_LOG_READ_FAILED",
                "NOTICE_INTERNAL", "Rollback", "test_mode", "live_kinds", "[ Accounts Test ]",
                "Sales Reports - Send", "INTAKE_TRIAL", "Intake trial copy", "trial:<source>-"]:
            self.assertIn(text, runbook)
        doc = TABLE_DOC.read_text(encoding="utf-8")
        for text in ("`ACCOUNTS`", "`ACCOUNTS-TEST`", "`held`", "NOTICE_DUPLICATE"):
            self.assertIn(text, doc)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class AccountsNoticeEmailCodeTests(unittest.TestCase):
    def run_cases(self, cases):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            cases_path = Path(tmp) / "cases.json"
            cases_path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(cases_path)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        results = json.loads(done.stdout)
        for result in results:
            self.assertTrue(result["ok"], result)
        return [result["out"] for result in results]

    def validate(self, *bodies, config=None, raw_items=None):
        config = settings() if config is None else config
        cases = [{"node": VALIDATE, "items": [config],
                  "nodes": {TRIGGER: raw_items if raw_items is not None else [b], SETTINGS: [config]}}
                 for b in bodies]
        return [out[0]["json"] for out in self.run_cases(cases)]

    def decide(self, rows, req=None, read_error=False, raw=None, same=None):
        """`rows`: the log, newest first, as the two reads find it. `raw`, `same`: what the first or the second read gives instead."""
        req = req or accepted()
        recent = raw or [{"json": item} for item in ([{"error": "Data table not found"}] if read_error else (rows[:1000] or [{}]))]
        if same is None:
            same = [{"json": item} for item in rows if (item.get("system"), item.get("key"), item.get("outcome")) == (req["system"], req["key"], "sent")][:50] or [{"json": {}}]
        case = {"node": DECIDE, "raw": same, "now_ms": int(NOW.timestamp() * 1000), "nodes": {VALIDATE: [req]}, "raw_nodes": {READ: recent}}
        (out,) = self.run_cases([case])
        (item,) = out
        return item["json"]

    def render(self, validated):
        (out,) = self.run_cases([{"node": RENDER, "items": [{}], "now_ms": int(NOW.timestamp() * 1000),
                                  "nodes": {VALIDATE: [validated]}}])
        (item,) = out
        self.assertEqual(set(item["json"]), {"raw", "render_code"})
        return decode_raw(item["json"]["raw"]), item["json"]["render_code"]

    # ---- the optional closed report ---- #
    def test_report_is_optional_and_checked_before_anything_is_sent(self):
        absent, null, given = self.validate(request(), {**request(), "report": None},
                                            {**request(), "report": small_report()})
        self.assertEqual((absent["valid"], absent["report"]), (True, None))
        self.assertEqual((null["valid"], null["report"]), (True, None))
        self.assertEqual((given["valid"], given["report"]), (True, small_report()))
        self.assertEqual(given["mail"]["text"], absent["mail"]["text"], "the lines text stays the fallback")
        bad = {
            "NOTICE_REPORT_TYPE": [{**request(), "report": []}, {**request(), "report": "html"}],
            "NOTICE_REPORT_KEYS": [{**request(), "report": small_report(to="spy@example.com")}],
            "NOTICE_REPORT_TEXT": [{**request(), "report": small_report(headline="<b>\nx</b>")}],
            "NOTICE_REPORT_LIMIT": [{**request(), "report": small_report(sections=[])}],
            "NOTICE_REPORT_VALUE": [{**request(), "report": small_report(kpis=[{"label": "a", "value": "b", "tone": "red"}])}],
            # The lines stay required with a report: they are the text-only fallback.
            "NOTICE_KEYS": [{"kind": "AR_OVERDUE_WEEKLY", "ref": "week:2026-12-07", "short": "x", "report": small_report()}],
        }
        for reason, bodies in bad.items():
            for body, out in zip(bodies, self.validate(*bodies)):
                with self.subTest(reason=reason):
                    self.assertEqual(out, {"valid": False, "reason": reason})

    # ---- Render Email and the message the Gmail API gets ---- #
    def test_a_lines_notice_keeps_its_exact_text_and_gains_an_html_part(self):
        lines = request()["lines"] + ["- 300-T002 <script>alert(1)</script> & Co: S$1.00"]
        (validated,) = self.validate(request(lines=lines))
        msg, code = self.render(validated)
        self.assertEqual(code, "")
        self.assertEqual((msg["To"], msg["Cc"], msg["Reply-To"]), (TEST_INBOX, None, TEST_INBOX))
        self.assertEqual(msg["Subject"], "[ Accounts Test ] Overdue Customers, Week of 7 Dec 2026")
        self.assertEqual(msg["Date"].datetime.isoformat(), "2026-12-07T01:30:00+00:00")
        text, html = list(msg.iter_parts())
        self.assertEqual((text.get_content_type(), html.get_content_type()), ("text/plain", "text/html"))
        self.assertEqual(text_of(text), validated["mail"]["text"])
        page = text_of(html)
        self.assertIn(">TEST: would go to DIRECTOR, cc ACCOUNTS_LEAD</td>", page)
        self.assertIn("300-T002 &lt;script&gt;alert(1)&lt;/script&gt; &amp; Co: S$1.00", page)
        self.assertNotIn("<script>", page)
        self.assertIn(">AR_OVERDUE_WEEKLY | week:2026-12-07 | Test mode: sent to the operations inbox only.</div>", page)
        self.assertTrue(text_of(text).endswith(
            "\n--\nAR_OVERDUE_WEEKLY | week:2026-12-07 | Test mode: sent to the operations inbox only."), text_of(text))
        self.assertNotIn("Automatic notice", page)
        for part in (">INFO</span>", ">Overdue customers</span>", ">Accounts Test: Overdue Customers, Week of "):
            self.assertIn(part, page)

    def test_a_report_notice_in_real_mode_goes_only_to_the_fixed_roles(self):
        body = {**request(), "report": small_report(notes=["Ask spy@example.com <x@example.com> first."])}
        (validated,) = self.validate(body, config=settings(test_mode=False))
        msg, code = self.render(validated)
        self.assertEqual(code, "")
        self.assertEqual((msg["To"], msg["Cc"], msg["Reply-To"]),
                         (ROLE_ADDRESS["DIRECTOR"], ROLE_ADDRESS["ACCOUNTS_LEAD"], ROLE_ADDRESS["ACCOUNTS_INBOX"]))
        self.assertIsNone(msg["Bcc"])
        self.assertEqual(msg["Subject"], "[ Accounts ] Overdue Customers, Week of 7 Dec 2026")
        text, html = (text_of(p) for p in msg.iter_parts())
        self.assertTrue(text.startswith("WEEKLY AR/AP SUMMARY\nWeek of Mon 7 Dec 2026\n\nCustomers owe " + AMOUNT), text)
        self.assertTrue(text.endswith("--\nAR_OVERDUE_WEEKLY | week:2026-12-07 | Replies go to the accounts inbox."), text)
        self.assertNotIn("TEST", text)
        self.assertIn("X-BOUNDARIES - ACCOUNTS</div>", html)
        self.assertIn("Ask spy@example.com &lt;x@example.com&gt; first.", html)

    def test_test_mode_report_shows_the_test_banner_in_both_parts(self):
        (validated,) = self.validate({**request(), "report": small_report()})
        msg, _ = self.render(validated)
        text, html = (text_of(p) for p in msg.iter_parts())
        self.assertTrue(text.startswith("TEST: would go to DIRECTOR, cc ACCOUNTS_LEAD\n\nWEEKLY AR/AP SUMMARY"), text)
        self.assertIn(">TEST: would go to DIRECTOR, cc ACCOUNTS_LEAD</td>", html)
        self.assertEqual(msg["To"], TEST_INBOX)

    def test_when_the_html_cannot_be_built_the_lines_text_is_sent_alone(self):
        # A report the renderer cannot read (only reachable if a check were wrong) and a valid report whose HTML
        # is over the 80,000-character cap both send the lines text, text-only, with render_failed.
        big = small_report(kpis=[], notes=[], sections=[
            {"heading": "Section %d" % s, "kind": "table",
             "columns": [{"label": "Column", "align": "left"}] * 4,
             "rows": [{"cells": ["c%02d%02d " % (s, r) + "x" * 50] * 4, "style": "none"} for r in range(25)]}
            for s in range(6)])
        (valid_big,) = self.validate({**request(), "report": big})
        self.assertIs(valid_big["valid"], True, "the big report passes the closed check")
        (validated,) = self.validate(request())
        for broken in ({**validated, "report": {"sections": "x"}}, valid_big):
            msg, code = self.render(broken)
            with self.subTest(report=str(broken["report"])[:40]):
                self.assertEqual(code, "render_failed")
                self.assertEqual(msg.get_content_type(), "text/plain")
                self.assertEqual(text_of(msg), broken["mail"]["text"])
                self.assertEqual(msg["To"], TEST_INBOX)

    # ---- the table-first report (email tables E1): status, next, one-line small print ---- #
    def test_a_table_first_report_is_accepted_and_a_bad_status_or_next_is_refused(self):
        bare = {k: v for k, v in brief_report().items() if k != "next"}
        good = [brief_report(), bare, brief_report(status="FAIL"), brief_report(status="OK", notes=["a", "b"]),
                brief_report(next="x" * 200)]
        for report, out in zip(good, self.validate(*({**request(), "report": r} for r in good))):
            with self.subTest(report=str(report)[:60]):
                self.assertIs(out["valid"], True, out)
                self.assertEqual(out["report"], report)
        column = brief_report()["sections"][0]["columns"]
        rows = brief_report()["sections"][0]["rows"]
        section = lambda **change: [{**brief_report()["sections"][0], **change}]  # noqa: E731
        bad = {
            "NOTICE_REPORT_TYPE": [brief_report(status=5), brief_report(next=["x"]),
                                   brief_report(sections=section(columns=[{**column[0], "badge": "yes"}] + column[1:]))],
            "NOTICE_REPORT_VALUE": [brief_report(status="PASS"), brief_report(status="fail"), brief_report(status="CHECK"),
                                    brief_report(sections=section(rows=[{"cells": ["a", "b", "c", "Approve now"]}])),
                                    brief_report(sections=section(rows=[{**rows[0], "tones": ["red"] * 4}]))],
            "NOTICE_REPORT_TEXT": [brief_report(next=""), brief_report(next="x" * 201), brief_report(next="a\nb"),
                                   brief_report(next=HOSTILE[0] + "é")],
            "NOTICE_REPORT_LIMIT": [brief_report(notes=["a", "b", "c"])],
            "NOTICE_REPORT_KEYS": [brief_report(status_note="x"),
                                   brief_report(sections=section(columns=[{**column[0], "wrap": True}] + column[1:]))],
        }
        for reason, reports in bad.items():
            for report, out in zip(reports, self.validate(*({**request(), "report": r} for r in reports))):
                with self.subTest(reason=reason, report=str(report)[:80]):
                    self.assertEqual(out, {"valid": False, "reason": reason})
        # The test-only and closed AP kinds still take no report at all.
        for body in (trial(), {**trial(), "report": brief_report()}):
            (out,) = self.validate(body)
            self.assertEqual(out["valid"], "report" not in body, out)

    def test_a_table_first_report_keeps_the_kind_subject_and_roles_and_ends_in_one_small_print_line(self):
        body = {**request(), "report": brief_report()}
        (validated,) = self.validate(body, config=settings(test_mode=False))
        msg, code = self.render(validated)
        self.assertEqual(code, "")
        self.assertEqual((msg["To"], msg["Cc"], msg["Reply-To"]),
                         (ROLE_ADDRESS["DIRECTOR"], ROLE_ADDRESS["ACCOUNTS_LEAD"], ROLE_ADDRESS["ACCOUNTS_INBOX"]))
        self.assertEqual(msg["Subject"], "[ Accounts ] Overdue Customers, Week of 7 Dec 2026", "the subject is the kind's")
        text, html = (text_of(p) for p in msg.iter_parts())
        self.assertEqual(text, "\n".join([
            "3 INVOICES TO APPROVE", "TO DO | Fri 11 Dec 2026", "", "3 supplier invoices wait for approval.", "",
            "Supplier | Invoice | Dated | Status",
            "- Example Supplies Pte Ltd | ...042 | 2026-12-01 | WAITING",
            "- Sample Trading | ...317 | 2026-12-03 | CHECK",
            "- Test Outdoor Co | ...905 | 2026-12-04 | ",
            "", "Next: Approve or reject each invoice on the approval page.",
            "", "--", "Totals and the invoice PDF are on the page and in the Sheet.",
            "AR_OVERDUE_WEEKLY | week:2026-12-07 | Replies go to the accounts inbox."]))
        self.assertIn("<strong>Next:</strong> Approve or reject each invoice on the approval page.</div>", html)
        self.assertIn(">TO DO</span>", html)
        self.assertIn(">WAITING</span>", html)
        self.assertIn(">AR_OVERDUE_WEEKLY | week:2026-12-07 | Replies go to the accounts inbox.</div>", html)
        self.assertNotIn("Automatic notice", html)
        self.assertNotIn("TEST", text)

    def test_a_table_first_report_in_test_mode_keeps_the_banner_and_the_test_note(self):
        (validated,) = self.validate({**request(kind="AP_DUE"), "report": brief_report(status="WARN")})
        msg, code = self.render(validated)
        self.assertEqual(code, "")
        self.assertEqual((msg["To"], msg["Cc"], msg["Reply-To"]), (TEST_INBOX, None, TEST_INBOX))
        self.assertEqual(msg["Subject"], "[ Accounts Test ] Supplier Payments Due, 7 Dec 2026")
        text, html = (text_of(p) for p in msg.iter_parts())
        self.assertTrue(text.startswith("TEST: would go to DIRECTOR, cc ACCOUNTS_LEAD\n\n3 INVOICES TO APPROVE\nWARN | "),
                        text)
        self.assertTrue(text.endswith("\nAP_DUE | week:2026-12-07 | Test mode: sent to the operations inbox only."), text)
        self.assertIn(">TEST: would go to DIRECTOR, cc ACCOUNTS_LEAD</td>", html)
        self.assertEqual(EMAIL_RE.findall(text), [], "roles only, never addresses")

    def test_table_first_report_strings_land_in_the_email_as_text_only(self):
        hostile = brief_report(title=HOSTILE[0], headline=HOSTILE[1], period=HOSTILE[2], next=HOSTILE[3],
                               notes=[HOSTILE[4]])
        section = hostile["sections"][0]
        section["heading"] = HOSTILE[5]
        section["columns"][0]["label"] = HOSTILE[6]
        section["rows"][0]["cells"] = [HOSTILE[7], HOSTILE[0], HOSTILE[1], "FAIL"]
        section["rows"][1]["sub"] = HOSTILE[2]
        section["rows"][1]["tag"] = HOSTILE[6]
        (validated,) = self.validate({**request(), "report": hostile})
        self.assertIs(validated["valid"], True, validated)
        msg, code = self.render(validated)
        self.assertEqual(code, "")
        text, html = (text_of(p) for p in msg.iter_parts())
        body = html[html.index("<body"):]
        for bad in ("<script", "<img", "<b>", "<!--", "<style", "<a ", "<iframe"):
            self.assertNotIn(bad, body.lower())
        for value in HOSTILE:
            escaped = (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
                       .replace("'", "&#39;"))
            self.assertIn(escaped, html, value)
            self.assertTrue(value in text or value.upper() in text, value)
        self.assertEqual(msg["Subject"], "[ Accounts Test ] Overdue Customers, Week of 7 Dec 2026", "never from the report")

    def test_a_table_first_report_that_cannot_render_sends_the_lines_text_alone(self):
        (validated,) = self.validate(request())
        msg, code = self.render({**validated, "report": {"status": "FAIL", "sections": "x"}})
        self.assertEqual(code, "render_failed")
        self.assertEqual(msg.get_content_type(), "text/plain")
        self.assertEqual(text_of(msg), validated["mail"]["text"])
        self.assertTrue(text_of(msg).endswith(
            "\n--\nAR_OVERDUE_WEEKLY | week:2026-12-07 | Test mode: sent to the operations inbox only."))

    # ---- closed input and fixed recipients ---- #
    def test_test_mode_sends_every_kind_only_to_the_test_recipient(self):
        bodies = [request(kind=kind) for kind in KINDS]
        for body, out in zip(bodies, self.validate(*bodies)):
            name, words, to_roles, cc_roles, _, _ = KINDS[body["kind"]]
            with self.subTest(kind=body["kind"]):
                self.assertIs(out["valid"], True)
                self.assertEqual(out["system"], "ACCOUNTS-TEST")
                self.assertEqual(out["key"], body["kind"] + ":week:2026-12-07")
                self.assertEqual((out["to"], out["cc"], out["reply_to"]), (TEST_INBOX, "", TEST_INBOX))
                self.assertEqual(out["mail"]["subject"], "[ %s Test ] %s" % (name, words))
                text = out["mail"]["text"]
                first = text.split("\n")[0]
                self.assertEqual(first, "TEST: would go to " + ", ".join(to_roles)
                                 + (", cc " + ", ".join(cc_roles) if cc_roles else ""))
                self.assertEqual(EMAIL_RE.findall(text), [], "roles only, never addresses")
                self.assertIn("\n".join(body["lines"]), text)
                self.assertTrue(text.endswith("\n--\n%s | week:2026-12-07 | Test mode: sent to the operations inbox only."
                                              % body["kind"]), text)

    def test_real_mode_sends_each_kind_to_its_fixed_roles(self):
        bodies = [request(kind=kind) for kind in KINDS]
        for body, out in zip(bodies, self.validate(*bodies, config=settings(test_mode=False))):
            name, words, to_roles, cc_roles, reply_role, replies = KINDS[body["kind"]]
            with self.subTest(kind=body["kind"]):
                self.assertIs(out["valid"], True)
                self.assertEqual(out["system"], "ACCOUNTS")
                self.assertEqual(out["to"], ", ".join(ROLE_ADDRESS[r] for r in to_roles))
                self.assertEqual(out["cc"], ", ".join(ROLE_ADDRESS[r] for r in cc_roles))
                self.assertEqual(out["reply_to"], ROLE_ADDRESS[reply_role])
                self.assertEqual(out["mail"]["subject"], "[ %s ] %s" % (name, words))
                text = out["mail"]["text"]
                self.assertTrue(text.startswith(body["lines"][0]), text)
                self.assertNotIn("TEST", text)
                self.assertEqual(EMAIL_RE.findall(text), [])
                self.assertTrue(text.endswith(replies), text)

    def test_live_kinds_lets_one_family_go_live_while_the_other_stays_in_test(self):
        # G0 6.2: with test_mode off, only the kinds listed in live_kinds reach their real roles.
        sales_live = settings(test_mode=False, live_kinds=",".join(SALES_KINDS))
        accounts_live = settings(test_mode=False, live_kinds=",".join(ACCOUNT_KINDS))
        nothing_live = settings(test_mode=False, live_kinds="")
        for config, live in ((sales_live, SALES_KINDS), (accounts_live, ACCOUNT_KINDS), (nothing_live, [])):
            bodies = [request(kind=kind) for kind in KINDS]
            for body, out in zip(bodies, self.validate(*bodies, config=config)):
                name = KINDS[body["kind"]][0]
                with self.subTest(live=config["live_kinds"][:20], kind=body["kind"]):
                    self.assertIs(out["valid"], True)
                    if body["kind"] in live:
                        self.assertEqual(out["system"], "ACCOUNTS")
                        self.assertNotEqual(out["to"], TEST_INBOX)
                        self.assertTrue(out["mail"]["subject"].startswith("[ %s ] " % name))
                    else:
                        self.assertEqual((out["system"], out["to"], out["cc"], out["reply_to"]),
                                         ("ACCOUNTS-TEST", TEST_INBOX, "", TEST_INBOX))
                        self.assertTrue(out["mail"]["subject"].startswith("[ %s Test ] " % name))
                        self.assertTrue(out["mail"]["text"].startswith("TEST: would go to "))
        # test_mode true still forces every kind to test, listed or not.
        bodies = [request(kind=kind) for kind in KINDS]
        for out in self.validate(*bodies, config=settings(test_mode=True)):
            self.assertEqual((out["system"], out["to"]), ("ACCOUNTS-TEST", TEST_INBOX))
        # A kind in test mode needs only the test recipient, even while another kind is live.
        (mg,) = self.validate(request(kind="SALES_WEEKLY_MG"), config=settings(
            test_mode=False, live_kinds="AP_DUE", sales_lead=SETTING_PLACEHOLDERS["sales_lead"],
            owner=SETTING_PLACEHOLDERS["owner"]))
        self.assertEqual((mg["valid"], mg["to"]), (True, TEST_INBOX))

    def test_a_sales_report_goes_to_the_sales_roles_and_replies_to_the_owner(self):
        body = {**request(kind="SALES_WEEKLY_ALL", ref="week:2026-12-06", short="All channels: week to Sun 6 Dec 2026"),
                "report": small_report(title="Weekly sales - all channels", period="Mon 30 Nov - Sun 6 Dec 2026")}
        (real,) = self.validate(body, config=settings(test_mode=False, live_kinds="SALES_WEEKLY_ALL"))
        msg, code = self.render(real)
        self.assertEqual(code, "")
        self.assertEqual((msg["To"], msg["Cc"], msg["Reply-To"]),
                         (ROLE_ADDRESS["DIRECTOR"] + ", " + ROLE_ADDRESS["SALES_LEAD"], ROLE_ADDRESS["OWNER"],
                          ROLE_ADDRESS["OWNER"]))
        self.assertIsNone(msg["Bcc"])
        self.assertEqual(msg["Subject"], "[ Weekly Sales ] All Channels: Week to Sun 6 Dec 2026")
        text, html = (text_of(p) for p in msg.iter_parts())
        self.assertTrue(text.endswith("--\nSALES_WEEKLY_ALL | week:2026-12-06 | Replies go to the owner."), text)
        self.assertIn("X-BOUNDARIES - SALES</div>", html)
        self.assertNotIn("ACCOUNTS", html)
        (test,) = self.validate(body, config=settings(test_mode=False, live_kinds="SALES_WEEKLY_MG"))
        msg, _ = self.render(test)
        self.assertEqual((msg["To"], msg["Cc"], msg["Reply-To"]), (TEST_INBOX, None, TEST_INBOX))
        self.assertEqual(msg["Subject"], "[ Weekly Sales Test ] All Channels: Week to Sun 6 Dec 2026")
        text, html = (text_of(p) for p in msg.iter_parts())
        self.assertTrue(text.startswith("TEST: would go to DIRECTOR, SALES_LEAD, cc OWNER\n"), text)
        self.assertIn(">TEST: would go to DIRECTOR, SALES_LEAD, cc OWNER</td>", html)
        self.assertEqual(EMAIL_RE.findall(text), [])

    def test_bad_input_is_rejected_with_a_fixed_code(self):
        cases = {
            "NOTICE_KIND": [request(kind="ALERT"), request(kind="ap_due"), request(kind=None),
                            request(kind="CONSIGN_RESULT"), request(kind="__proto__"), request(kind="toString")],
            # Recipients are never taken from the input: a `to` (or any extra) key is refused.
            "NOTICE_KEYS": [{**request(), "to": "someone@example.com"}, {**request(), "cc": "x@example.com"},
                            {**request(), "note": CANARY}, {k: v for k, v in request().items() if k != "ref"},
                            {k: v for k, v in request().items() if k != "lines"}],
            "NOTICE_REF": [request(ref=""), request(ref="a b"), request(ref="x" * 81), request(ref=7),
                           request(ref="week/2026"), request(ref=None)],
            "NOTICE_SHORT": [request(short=""), request(short="   "), request(short="x" * 101),
                             request(short="line\nbreak"), request(short="café"), request(short=5)],
            "NOTICE_LINES": [request(lines=[]), request(lines="one line"), request(lines=[1]),
                             request(lines=["tab\there"]), request(lines=["new\nline"]), request(lines=["x" * 301]),
                             request(lines=["ok"] * 41), request(lines=["S$1,000 café"]),
                             request(lines=["x" * 300] * 20 + ["y" * 6]), request(lines=None)],
            "NOTICE_INPUT": [None, [], "text"],
        }
        for reason, bodies in cases.items():
            for body, out in zip(bodies, self.validate(*bodies)):
                with self.subTest(reason=reason, body=str(body)[:60]):
                    self.assertEqual(out, {"valid": False, "reason": reason})
        # Limits are inclusive: 40 lines, 300 characters a line, 6,000 characters joined.
        at_limit = ["x" * 300] * 19 + ["y" * 281]
        self.assertEqual(len("\n".join(at_limit)), 6000)
        for body in (request(lines=["ok"] * 40), request(lines=["x" * 300]), request(lines=at_limit),
                     request(ref="x" * 80), request(short="x" * 100), request(lines=[""])):
            (out,) = self.validate(body)
            self.assertIs(out["valid"], True, str(body)[:80])
        (two,) = self.validate(request(), raw_items=[request(), request()])
        self.assertEqual(two, {"valid": False, "reason": "NOTICE_ITEM_COUNT"})

    def test_the_two_kinds_without_a_caller_are_gone(self):
        # Email tables E4: AP_NOT_KEYED and TC_MISSING were declared but no workflow ever sent them (the Town Council
        # intake reports a missing notice through XB Ops Alert Email). Both are now unknown kinds, and a live_kinds
        # that still lists one is refused for every call, so a stale setting is seen at once.
        for kind in ("AP_NOT_KEYED", "TC_MISSING"):
            with self.subTest(kind=kind):
                (out,) = self.validate(request(kind=kind))
                self.assertEqual({"valid": False, "reason": "NOTICE_KIND"}, out)
                (out,) = self.validate(request(), config=settings(test_mode=False, live_kinds="AP_DUE," + kind))
                self.assertEqual({"valid": False, "reason": "NOTICE_SETTINGS"}, out)

    def test_settings_problems_are_refused(self):
        bad = [
            settings(test_recipient="REPLACE_WITH_OPERATIONS_INBOX_EMAIL"),
            settings(test_recipient=""),
            settings(test_recipient="a@example.com,b@example.com"),
            settings(test_recipient="Ops <ops@example.com>"),
            settings(test_mode="false"),
            settings(test_mode=None),
            {**settings(), "extra": "x@example.com"},
            {k: v for k, v in settings().items() if k != "director"},
            {k: v for k, v in settings().items() if k != "live_kinds"},
            # live_kinds: kind names only, comma-separated, no spaces; a name that is no kind is refused.
            settings(live_kinds="AP_DUE, AR_OVERDUE_WEEKLY"),
            settings(live_kinds="AP_DUE,"),
            settings(live_kinds="SALES_WEEKLY_EVERYTHING"),
            settings(live_kinds="ap_due"),
            settings(live_kinds="__proto__"),
            settings(live_kinds=["AP_DUE"]),
            settings(live_kinds=None),
            # Real mode: every role the kind uses, plus ACCOUNTS_INBOX for Reply-To, must be one real address.
            settings(test_mode=False, director="REPLACE_WITH_DIRECTOR_EMAIL"),
            settings(test_mode=False, accounts_lead="REPLACE_WITH_ACCOUNTS_LEAD_EMAIL"),
            settings(test_mode=False, accounts_inbox="REPLACE_WITH_ACCOUNTS_INBOX_EMAIL"),
            settings(test_mode=False, director=""),
        ]
        for config in bad:
            (out,) = self.validate(request(), config=config)
            self.assertEqual(out, {"valid": False, "reason": "NOTICE_SETTINGS"}, config)
        # Test mode needs only the test recipient; the role placeholders may stay.
        (out,) = self.validate(request(), config=settings(**{k: v for k, v in SETTING_PLACEHOLDERS.items()
                                                              if k != "test_recipient"}))
        self.assertIs(out["valid"], True)
        # Real mode checks only the roles the kind uses (and ACCOUNTS_INBOX).
        config = settings(test_mode=False, director="REPLACE_WITH_DIRECTOR_EMAIL",
                          accounts_lead="REPLACE_WITH_ACCOUNTS_LEAD_EMAIL",
                          test_recipient="REPLACE_WITH_OPERATIONS_INBOX_EMAIL")
        (match,) = self.validate(request(kind="CONSIGN_MATCH"), config=config)
        self.assertEqual((match["valid"], match["to"], match["cc"]), (True, ROLE_ADDRESS["ACCOUNTS_INBOX"], ""))
        (weekly,) = self.validate(request(kind="AR_OVERDUE_WEEKLY"), config=config)
        self.assertEqual(weekly, {"valid": False, "reason": "NOTICE_SETTINGS"})
        # A sales kind in real mode needs DIRECTOR, SALES_LEAD and OWNER (cc and Reply-To), not the accounts roles.
        for role in ("director", "sales_lead", "owner"):
            (out,) = self.validate(request(kind="SALES_WEEKLY_MG"),
                                   config=settings(test_mode=False, **{role: SETTING_PLACEHOLDERS[role]}))
            self.assertEqual(out, {"valid": False, "reason": "NOTICE_SETTINGS"}, role)
        (sales,) = self.validate(request(kind="SALES_WEEKLY_MG"), config=settings(
            test_mode=False, accounts_lead=SETTING_PLACEHOLDERS["accounts_lead"],
            accounts_inbox=SETTING_PLACEHOLDERS["accounts_inbox"]))
        self.assertIs(sales["valid"], True)
        # The restock kind needs BUYING_LEAD and OWNER (Reply-To). An older live copy without the new setting refuses
        # every kind, so the setting and the code go live in one update.
        for role in ("buying_lead", "owner"):
            (out,) = self.validate(request(kind="RESTOCK_WEEKLY"),
                                   config=settings(test_mode=False, **{role: SETTING_PLACEHOLDERS[role]}))
            self.assertEqual(out, {"valid": False, "reason": "NOTICE_SETTINGS"}, role)
        (other,) = self.validate(request(), config=settings(
            test_mode=False, buying_lead=SETTING_PLACEHOLDERS["buying_lead"]))
        self.assertIs(other["valid"], True, "a placeholder buying lead holds back no other kind")
        older = settings()
        del older["buying_lead"]
        (out,) = self.validate(request(), config=older)
        self.assertEqual(out, {"valid": False, "reason": "NOTICE_SETTINGS"})
        # The list of addresses is optional: a live copy without that setting, or without a real id in it, works as before.
        for listed in ({k: v for k, v in settings(test_mode=False).items() if k != "recipient_sheet"}, settings(test_mode=False, recipient_sheet=""),
                       settings(test_mode=False, recipient_sheet="not an id")):
            (out,) = self.validate(request(kind="ITEM_IMPORT"), config=listed)
            self.assertEqual((out["valid"], out["to"], out["recipient_sheet"]), (True, ROLE_ADDRESS["OWNER"], ""))
            self.assertEqual(bool(out["recipient_note"]), listed.get("recipient_sheet") == "not an id")
            (out,) = self.validate(request(kind="RESTOCK_WEEKLY"), config=listed)
            self.assertFalse(out["recipient_note"], "a kind without a list says nothing about it")
        listed = "made-up-recipient-list-0001"
        for kind, mode, expected in (("ITEM_IMPORT", False, listed), ("ITEM_IMPORT", True, ""), ("RESTOCK_WEEKLY", False, "")):
            (out,) = self.validate(request(kind=kind), config=settings(test_mode=mode, recipient_sheet=listed))
            self.assertEqual(out["recipient_sheet"], expected, kind)
        # The committed settings themselves: test mode with the placeholder recipient is refused, not sent.
        committed = {"test_mode": True, "live_kinds": "", **SETTING_PLACEHOLDERS}
        (out,) = self.validate(request(), config=committed)
        self.assertEqual(out, {"valid": False, "reason": "NOTICE_SETTINGS"})

    # ---- INTAKE_TRIAL: the owner's trial copy of an intake run (#117 G1-T) ---- #
    def test_intake_trial_always_goes_to_the_test_recipient_even_in_real_mode(self):
        body = trial()
        configs = [settings(), settings(test_mode=False), settings(test_mode=False, live_kinds="")]
        for config in configs:
            (out,) = self.validate(body, config=config)
            with self.subTest(test_mode=config["test_mode"], live_kinds=config["live_kinds"][:20]):
                self.assertIs(out["valid"], True, out)
                self.assertEqual((out["to"], out["cc"], out["reply_to"], out["system"]),
                                 (TEST_INBOX, "", TEST_INBOX, "ACCOUNTS-TEST"))
                self.assertEqual(out["mail"]["subject"], "[ Town Council Notices Test ] Filed, Nov 2026")
                text = out["mail"]["text"]
                self.assertTrue(text.startswith("TEST: intake trial copy, always sent to the operations inbox only\n"))
                self.assertIn("\n".join(body["lines"]), text)
                self.assertIn("Test mode: sent to the operations inbox only.", text)
                self.assertNotIn("would go to", text)
                self.assertEqual(EMAIL_RE.findall(text), [])
        # It renders like any other lines notice, with the test banner.
        (out,) = self.validate(body, config=settings(test_mode=False))
        message, code = self.render(out)
        self.assertEqual(code, "")
        self.assertEqual(message["To"], TEST_INBOX)
        self.assertIsNone(message["Cc"])
        page = next(part for part in message.iter_parts() if part.get_content_type() == "text/html")
        self.assertIn("<strong>A copy of what the intake did with one email.</strong>", text_of(page))

    def test_intake_trial_may_not_be_listed_in_live_kinds(self):
        for live in ("INTAKE_TRIAL", "AP_DUE,INTAKE_TRIAL"):
            for kind_body in (trial(), request()):
                (out,) = self.validate(kind_body, config=settings(test_mode=False, live_kinds=live))
                self.assertEqual(out, {"valid": False, "reason": "NOTICE_SETTINGS"}, live)

    def test_intake_trial_accepts_each_source_and_its_own_results_only(self):
        good = [trial(), trial(source="TC", result="REVIEW", month="unknown", invoice="none", drive="none"),
                trial(source="SIMBA", result="FILED"), trial(source="SIMBA", result="REVIEW"),
                trial(source="CONSIGN", result="MATCH"), trial(source="CONSIGN", result="MISMATCH"),
                trial(source="CONSIGN", result="CANNOT_CHECK", invoice="...7")]
        for out in self.validate(*good):
            self.assertIs(out["valid"], True, out)
        bad_results = [trial(source="TC", result="MATCH"), trial(source="SIMBA", result="CANNOT_CHECK"),
                       trial(source="CONSIGN", result="FILED"), trial(result="filed")]
        for body, out in zip(bad_results, self.validate(*bad_results)):
            self.assertEqual(out, {"valid": False, "reason": "NOTICE_LINES"}, body)

    def test_intake_trial_lines_are_closed_so_no_amount_or_text_can_pass(self):
        base = trial()
        def with_line(index, value):
            lines = list(base["lines"])
            lines[index] = value
            return dict(base, lines=lines)
        cases = {
            "NOTICE_LINES": [
                dict(base, lines=base["lines"][:5]), dict(base, lines=base["lines"] + ["Total: " + AMOUNT]),
                with_line(0, "Source: EG"), with_line(0, "Source: CONSIGN"),
                with_line(2, "Month: Nov 2026"), with_line(2, "Month: NOV 2026 " + AMOUNT),
                with_line(3, "Invoice number: INV-0042"), with_line(3, "Invoice number: ...0042"),
                with_line(3, "Invoice number: ...-42"),
                with_line(4, "Drive file: https://example.com/file/d/FILEID1234567/view"),
                with_line(4, "Drive file: https://drive.google.com/file/d/FILEID1234567/view?x=" + CANARY),
                with_line(5, "Gmail message: ...abc"), with_line(5, "Gmail message: " + TRIAL_GMAIL_ID),
                with_line(1, "Result: FILED " + AMOUNT),
            ],
            "NOTICE_SHORT": [dict(base, short="TC FILED OCT 2026"), dict(base, short="TC FILED NOV 2026 " + AMOUNT),
                             dict(trial(month="unknown"), short="TC FILED unknown")],
            "NOTICE_REF": [dict(base, ref="trial:eg-" + TRIAL_GMAIL_ID), dict(base, ref="tc:" + TRIAL_GMAIL_ID),
                           dict(base, ref="trial:tc-" + TRIAL_GMAIL_ID.upper()), dict(base, ref="trial:tc-xyz123")],
            "NOTICE_KEYS": [dict(base, report=small_report())],
        }
        for reason, bodies in cases.items():
            for body, out in zip(bodies, self.validate(*bodies)):
                with self.subTest(reason=reason, body=str(body)[-80:]):
                    self.assertEqual(out, {"valid": False, "reason": reason})
        # A null report is the same as none.
        (out,) = self.validate(dict(base, report=None))
        self.assertIs(out["valid"], True)

    # ---- duplicates, flood and log ---- #
    def test_a_new_notice_is_sent_and_its_log_row_holds_codes_only(self):
        plan = self.decide([])
        self.assertEqual(plan, {"send": True, "log_row": {
            "system": "ACCOUNTS-TEST", "key": "AR_OVERDUE_WEEKLY:week:2026-12-07", "severity": "INFO",
            "outcome": "sent", "code": "", "folded_count": 0, "sent_at": NOW_ISO}})
        rendered = json.dumps(plan)
        for leak in (AMOUNT, "Example Customer", "@", CANARY):
            self.assertNotIn(leak, rendered)

    def test_the_same_kind_and_ref_within_30_days_is_held(self):
        held = {"send": False, "log_row": {
            "system": "ACCOUNTS-TEST", "key": "AR_OVERDUE_WEEKLY:week:2026-12-07", "severity": "INFO",
            "outcome": "held", "code": "NOTICE_DUPLICATE", "folded_count": 0, "sent_at": NOW_ISO}}
        self.assertEqual(self.decide([row(29 * DAY)]), held)
        self.assertEqual(self.decide([row(1)]), held)
        self.assertTrue(self.decide([row(31 * DAY)])["send"])
        # Only a `sent` row blocks: a held or failed attempt does not.
        for outcome in ("held", "send_failed"):
            self.assertTrue(self.decide([row(5, outcome=outcome)])["send"], outcome)
        # Another ref or kind does not block.
        self.assertTrue(self.decide([row(5, key="AR_OVERDUE_WEEKLY:week:2026-11-30")])["send"])
        self.assertTrue(self.decide([row(5, key="AP_DUE:week:2026-12-07")])["send"])

    def test_test_rows_never_block_real_notices(self):
        real = accepted(test_mode=False)
        plan = self.decide([row(5, system="ACCOUNTS-TEST")], real)
        self.assertEqual((plan["send"], plan["log_row"]["system"]), (True, "ACCOUNTS"))
        # ...and real rows never block test notices; any other system's rows are ignored too.
        self.assertTrue(self.decide([row(5, system="ACCOUNTS")])["send"])
        self.assertTrue(self.decide([row(5, system="AC2-ARAP")])["send"])
        self.assertFalse(self.decide([row(5, system="ACCOUNTS")], real)["send"])

    def test_flood_caps_per_kind_and_in_all(self):
        other_refs = [row(m, key="AR_OVERDUE_WEEKLY:week:x%d" % m) for m in range(1, 10)]
        self.assertTrue(self.decide(other_refs)["send"], "9 of a kind in 24 h: the 10th is sent")
        plan = self.decide(other_refs + [row(100, key="AR_OVERDUE_WEEKLY:week:x100")])
        self.assertEqual((plan["send"], plan["log_row"]["outcome"], plan["log_row"]["code"]),
                         (False, "held", "NOTICE_FLOOD"))
        # Older than 24 hours does not count.
        self.assertTrue(self.decide(other_refs + [row(DAY + 1, key="AR_OVERDUE_WEEKLY:week:old")])["send"])
        other_kinds = [row(m, key="%s:r%d" % (("AP_DUE", "CONSIGN_MATCH", "CONSIGN_REVIEW")[m % 3], m))
                       for m in range(1, 25)]
        self.assertTrue(self.decide(other_kinds)["send"], "24 in all: the 25th is sent")
        plan = self.decide(other_kinds + [row(200, key="CONSIGN_REVIEW:r200")])
        self.assertEqual((plan["send"], plan["log_row"]["code"]), (False, "NOTICE_FLOOD"))
        # The item import has a cap of its own, one email for each run that made items, and does not count in the total.
        imports = [row(m, key="ITEM_IMPORT:r%d" % m) for m in range(1, 41)]
        notice = accepted(kind="ITEM_IMPORT", ref="new")
        self.assertTrue(self.decide(other_kinds + imports[:39] + [row(200, key="CONSIGN_REVIEW:r200")], notice)["send"])
        self.assertEqual(self.decide(imports, notice)["log_row"]["code"], "NOTICE_FLOOD")
        self.assertTrue(self.decide(other_kinds + imports)["send"], "24 others in all: the 25th is sent")
        # A kind that only shares a prefix is not the same kind.
        prefix = [row(m, key="AP_DUE_X:r%d" % m) for m in range(1, 11)]
        self.assertTrue(self.decide(prefix, accepted(kind="AP_DUE", ref="apdue:2026-12-09"))["send"])

    def test_an_unreadable_log_sends_nothing(self):
        failed = {"send": False, "log_row": {
            "system": "ACCOUNTS-TEST", "key": "AR_OVERDUE_WEEKLY:week:2026-12-07", "severity": "INFO",
            "outcome": "send_failed", "code": "NOTICE_LOG_READ_FAILED", "folded_count": 0, "sent_at": NOW_ISO}}
        self.assertEqual(self.decide([], read_error=True), failed)
        self.assertEqual(self.decide([], raw=[{"json": {}, "error": {"message": "boom"}}]), failed)
        self.assertEqual(self.decide([], raw=[{"json": accepted()}]), failed)
        # The same three forms from the second read; it hands on the rows of the first one when n8n returns its input.
        other = row(5, key="AP_DUE:day:1")
        for same in ([{"json": {"error": "Data table not found"}}], [{"json": {}, "error": {"message": "boom"}}], [{"json": other}], [{"json": accepted()}]):
            self.assertEqual(self.decide([other], same=same), failed, same)

    def test_a_busy_month_never_hides_that_a_notice_went_already(self):
        busy = [row(DAY + n, key="ITEM_IMPORT:r%d" % n) for n in range(1200)]
        old = row(20 * DAY)
        plan = self.decide([*busy, old])
        self.assertEqual((plan["send"], plan["log_row"]["outcome"], plan["log_row"]["code"]), (False, "held", "NOTICE_DUPLICATE"))
        self.assertTrue(self.decide([*busy, row(31 * DAY)])["send"])
        self.assertTrue(self.decide([*busy, row(20 * DAY, outcome="send_failed")])["send"])
        # A flood is counted in the newest rows only, and never twice.
        nine = [row(m, key="AR_OVERDUE_WEEKLY:week:x%d" % m) for m in range(1, 10)]
        self.assertTrue(self.decide([*nine, *busy, row(31 * DAY)])["send"])

    def test_future_rows_and_junk_rows_are_ignored(self):
        self.assertTrue(self.decide([row(-60)])["send"])
        self.assertTrue(self.decide([row(5, sent_at="not a date"), row(5, key=None), {"id": 1}])["send"])

    def test_gmail_errors_become_a_code_without_message_text(self):
        expression = assignments(load_workflow()["nodes"][[n["name"] for n in load_workflow()["nodes"]].index(
            "Classify Send Error")])["send_code"]
        self.assertTrue(expression.startswith("={{ ") and expression.endswith(" }}"))
        body = expression[4:-3]
        script = "const out = [];\n" + "".join(
            "out.push(((json) => { const $json = json; return %s; })(%s));\n" % (body, json.dumps(case))
            for case in ({"error": "Request failed with status code 429 for user ops@example.com"},
                         {"error": {"httpCode": "503", "message": "Backend Error"}},
                         {"error": {"message": "Invalid To header for director@example.com"}},
                         {"error": {"httpCode": "EAI_AGAIN", "message": "The DNS server returned an error, perhaps the server is offline"}},
                         {"error": {"httpCode": "ECONNRESET", "message": "The connection to the server was closed unexpectedly"}},
                         {}))
        script += "process.stdout.write(JSON.stringify(out));"
        done = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), ["http_429", "http_503", "gmail_error", "no_connection", "no_answer", "gmail_error"])


if __name__ == "__main__":
    unittest.main()
