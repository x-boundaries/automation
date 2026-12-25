"""Offline contracts for the inactive SIMBA invoice intake export (#244).

Node executes the committed Code-node JavaScript against synthetic Gmail API messages and mocked Google
Drive answers. Every address, invoice number, link and amount below is invented. Nothing imports,
activates or executes an n8n workflow, and nothing contacts Gmail, Google Drive, SIMBA or the PDF host.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import quote


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.n8n_code_runtime import RUNNER_JS  # noqa: E402

WORKFLOW = REPO_ROOT / "n8n-workflows" / "simba_invoice_intake.workflow.json"
ERROR_WORKFLOW = REPO_ROOT / "n8n-workflows" / "simba_invoice_intake_error_alert.workflow.json"
OPS_ALERT_WORKFLOW = REPO_ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
NOTICE_WORKFLOW = REPO_ROOT / "n8n-workflows" / "accounts_notice_email.workflow.json"
SYSTEM = "SIMBA-INV"

ALLOWED_TYPES = {
    "n8n-nodes-base.gmailTrigger", "n8n-nodes-base.set", "n8n-nodes-base.splitInBatches", "n8n-nodes-base.noOp",
    "n8n-nodes-base.httpRequest", "n8n-nodes-base.code", "n8n-nodes-base.if", "n8n-nodes-base.crypto",
    "n8n-nodes-base.stickyNote", "n8n-nodes-base.gmail", "n8n-nodes-base.extractFromFile",
    "n8n-nodes-base.scheduleTrigger", "n8n-nodes-base.executeWorkflow",
}
LOOP = "One Email At A Time"
# The year folder steps, checked in tests/test_intake_year_folders.py.
YEAR_HTTP = {"Open Parent Folder", "Look For Year Folder", "Make Waiting Label", "Read Labels For Waiting Bill",
             "Put On Waiting Label", "List Labels For Daily Look", "Take Off Waiting Label"}

INTAKE_ADDR = "intake@example.com"
# Invented account numbers in an invented format; real ones live only in n8n.
BROADBAND_ACCT = "BB0000000001"
MOBILE_ACCT = "MB0000000002"
SETTINGS = {
    "bills_parent_folder_id": "FOLDER_PARENT",
    "year_folder_path": "{YYYY}/Bills",
    "review_folder_name": "SIMBA Needs Review",
    "intake_recipients": INTAKE_ADDR,
    "source_label_name": "Automation/SIMBA",
    "review_label_name": "Automation/Needs review",
    "waiting_label_name": "Automation/SIMBA/Waiting for year folder",
    "broadband_account_numbers": BROADBAND_ACCT,
    "mobile_account_numbers": "MB-000-000-0002, MB0000000099",
    "trial_copy": True,
}
# Settings with a shipped, non-private default (everything else ships as a REPLACE_WITH_ placeholder).
DEFAULTS = {"review_folder_name": "SIMBA Needs Review", "source_label_name": "Automation/SIMBA",
            "review_label_name": "Automation/Needs review",
            "waiting_label_name": "Automation/SIMBA/Waiting for year folder", "trial_copy": True}
# What "Pick Year Folder" answers once the folder of the bill's year is found (tests/test_intake_year_folders.py).
YEAR_FOLDER = {"json": {"folder_ready": True, "folder_id": "FOLDER_YEAR_2026", "year": "2026"}}
INVOICE = "S0000012345"
PDF_URL = "https://billing-invoice-pdf.amdocs-dbs.com/v1/invoices/SYNTHETICTOKEN123/pdf"
TRACKER = ("https://abcd1234.r.ap-southeast-1.awstrack.me/L0/" + quote(PDF_URL, safe="")
           + "/1/0100018f-synthetic-0000/AbCdEfSynthetic=123")
GOOD_AUTH = ("mx.google.com;\r\n       dkim=pass header.i=@my.simba.sg header.s=s1 header.b=AbC1;\r\n"
             "       dkim=pass header.i=@amazonses.com header.s=6gbrjp header.b=XyZ2;\r\n"
             "       spf=pass (google.com: domain of 0108018f@ap-southeast-1.amazonses.com designates 192.0.2.1"
             " as permitted sender) smtp.mailfrom=0108018f@ap-southeast-1.amazonses.com;\r\n"
             "       dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=my.simba.sg")
PDF_BYTES = b"%PDF-1.7\n% synthetic invoice\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n"

HARNESS = RUNNER_JS + r"""
const fs = require('fs');
const [workflowPath, casesPath] = process.argv.slice(2);
const wf = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const byName = Object.fromEntries(wf.nodes.map((node) => [node.name, node]));
(async () => {
  const results = [];
  for (const testCase of cases) {
    const node = byName[testCase.node];
    const refs = testCase.refs || {};
    const lookup = (name) => {
      // As in n8n: asking whether a step ran is always fine, reading one that did not run is an error.
      const list = () => {
        if (!(name in refs)) throw new Error('node not executed: ' + name);
        return Array.isArray(refs[name]) ? refs[name] : [refs[name]];
      };
      return { first: () => list()[0], all: () => list(), isExecuted: name in refs };
    };
    const input = testCase.input || [];
    if (testCase.param) {
      // A single-expression parameter "={{ ... }}", evaluated with $json and $ as n8n does.
      const body = node.parameters[testCase.param].replace(/^=\{\{\s*/, '').replace(/\s*\}\}$/, '');
      try {
        results.push({ ok: true, output: new Function('$json', '$', 'return (' + body + ');')(input[0].json, lookup) });
      } catch (error) {
        results.push({ ok: false, error: String(error && error.message || error) });
      }
      continue;
    }
    const context = { helpers: { getBinaryDataBuffer: async (index, key) => Buffer.from(input[index].binary[key].data, 'base64') } };
    try {
      const output = await runCodeStep(node.parameters.jsCode, { $input: { all: () => input, first: () => input[0] }, $: lookup, ...context });
      results.push({ ok: true, output });
    } catch (error) {
      results.push({ ok: false, error: String(error && error.message || error) });
    }
  }
  process.stdout.write(JSON.stringify(results));
})();
"""


def run_nodes(cases: list[dict], workflow: Path = WORKFLOW) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        raise unittest.SkipTest("Node is required to execute the committed Code-node JavaScript")
    with tempfile.TemporaryDirectory() as temp:
        script = Path(temp) / "harness.js"
        script.write_text(HARNESS, encoding="utf-8")
        cases_path = Path(temp) / "cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        completed = subprocess.run([node, str(script), str(workflow), str(cases_path)], capture_output=True, text=True,
                                   timeout=60, check=False)
    if completed.returncode != 0:
        raise AssertionError(completed.stderr[-2000:])
    return json.loads(completed.stdout)


def run_one(node: str, input_items: list[dict], refs: dict | None = None, workflow: Path = WORKFLOW) -> dict:
    return run_nodes([{"node": node, "input": input_items, "refs": refs or {}}], workflow)[0]


def b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def body_text(invoice: str = INVOICE, issued: str = "15-Oct-2026", amount: str = "12.34", link: str = TRACKER) -> str:
    return ("Dear CUSTOMER NAME\n15-Oct-2026\n"
            f"Your SIMBA invoice {invoice} <{link}> for the current period is ready.\n"
            f"Issued On:\u00a0{issued}\nAmount Due: $ {amount}\nRegards, SIMBA Telecom\n")


def body_html(invoice: str = INVOICE, issued: str = "15-Oct-2026", link: str = TRACKER) -> str:
    return (f"<p>Your SIMBA invoice <a href=\"{link.replace('&', '&amp;')}\">{invoice}</a> is ready.</p>"
            f"<p>Issued On: {issued}</p><img src=\"https://simba.example.com/logo.png\">")


def message(headers: list[tuple[str, str]], plain: str | None = None, html: str | None = None,
            attachments: tuple[str, ...] = (), message_id: str = "18f0a1b2c3d4e5f6") -> dict:
    parts = []
    if plain is not None:
        parts.append({"partId": "0", "mimeType": "text/plain", "filename": "", "headers": [],
                      "body": {"size": len(plain), "data": b64url(plain)}})
    if html is not None:
        parts.append({"partId": "1", "mimeType": "text/html", "filename": "", "headers": [],
                      "body": {"size": len(html), "data": b64url(html)}})
    for index, name in enumerate(attachments):
        parts.append({"partId": str(2 + index), "mimeType": "application/pdf", "filename": name, "headers": [],
                      "body": {"size": 100, "attachmentId": "ATT" + str(index)}})
    return {"id": message_id, "threadId": message_id, "internalDate": "1792130892000", "payload": {
        "mimeType": "multipart/alternative", "filename": "", "body": {"size": 0}, "parts": parts,
        "headers": [{"name": name, "value": value} for name, value in headers]}}


def direct(to: str = INTAKE_ADDR, auth: str | list[str] = GOOD_AUTH,
           sender: str = "Simba Mobile <bills@my.simba.sg>", extra: list[tuple[str, str]] | None = None,  # personal-data-guard: allow SIMBA's published billing sender address, not a person
           subject: str = "Your SIMBA Invoice", **body) -> dict:
    auths = auth if isinstance(auth, list) else [auth]
    headers = [("Delivered-To", INTAKE_ADDR)]
    headers += [("Authentication-Results", value) for value in auths]
    headers += [("From", sender), ("To", to), ("Subject", subject),
                ("Message-ID", "<0100018f-synthetic@ap-southeast-1.amazonses.com>")]
    headers += extra or []
    html_body = {key: value for key, value in body.items() if key != "amount"}
    return message(headers, plain=body_text(**body), html=body_html(**html_body))


def forwarded(quoted_to: str = "customer@example.com", prefix: str = "Fwd:", attachments: tuple[str, ...] = (), **body) -> dict:
    plain = ("This is another invoice from SIMBA.\n\nBegin forwarded message:\n\n"
             "> From: Simba Mobile <bills@my.simba.sg>\n> Subject: Your SIMBA Invoice\n"
             f"> To: CUSTOMER NAME <{quoted_to}>\n>\n> " + body_text(**body).replace("\n", "\n> "))
    auth = "mx.google.com;\r\n dkim=pass header.i=@example.com; spf=pass smtp.mailfrom=forwarder@example.com; dmarc=pass header.from=example.com"
    return message([("Authentication-Results", auth), ("From", "Forwarder <forwarder@example.com>"),
                    ("To", INTAKE_ADDR), ("Subject", prefix + " Your SIMBA Invoice")], plain=plain, attachments=attachments)


def classify(msg: dict, settings: dict | None = None) -> dict:
    return run_one("Read And Classify Invoice Email", [{"json": msg}], {"Intake Settings": {"json": settings or SETTINGS}})


def decision_for(msg: dict) -> dict:
    result = classify(msg)
    assert result["ok"], result
    return result["output"][0]["json"]


def drive_search(files: list[dict], status: int = 200, incomplete: bool = False) -> dict:
    return {"json": {"statusCode": status, "body": {"files": files, "incompleteSearch": incomplete}, "headers": {}}}


def existing(status: str, key: str = INVOICE, checksum: str | None = "a" * 64, gmail_id: str = "18f0a1b2c3d4e5f6") -> dict:
    """A PDF in Drive with its fingerprint and the email it came from; `checksum` is what Google says about the file now."""
    file = {"id": "FILE1", "name": "x", "trashed": False,
            "properties": {"simbaIntakeKey": key, "simbaStatus": status, "simbaSha256": "a" * 64,
                           "simbaGmailId": gmail_id}}
    return file if checksum is None else dict(file, sha256Checksum=checksum)


def downstream(workflow: dict, start: str, output: int | None = None) -> set[str]:
    connections = workflow["connections"]
    frontier = []
    for index, links in enumerate(connections.get(start, {}).get("main", [])):
        if output is None or index == output:
            frontier.extend(link["node"] for link in links)
    seen: set[str] = set()
    while frontier:
        name = frontier.pop()
        if name in seen or name == LOOP:
            seen.add(name)
            continue
        seen.add(name)
        for links in connections.get(name, {}).get("main", []):
            frontier.extend(link["node"] for link in links)
    return seen


class StaticContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.raw = WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = json.loads(cls.raw)
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}

    def test_inactive_mcp_disabled_and_free_of_bindings(self) -> None:
        workflow = self.workflow
        self.assertIs(False, workflow["active"])
        self.assertIs(False, workflow["settings"]["availableInMCP"])
        self.assertIsNone(workflow["staticData"])
        self.assertEqual({}, workflow["pinData"])
        # Failed runs are kept so a lost email is visible; successful runs keep no email data.
        self.assertEqual(("none", "all", False), (workflow["settings"]["saveDataSuccessExecution"],
                                                 workflow["settings"]["saveDataErrorExecution"],
                                                 workflow["settings"]["saveManualExecutions"]))
        for node in workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
            self.assertIn(node["type"], ALLOWED_TYPES, node["name"])
        self.assertNotIn("errorWorkflow", workflow["settings"])

    def test_export_carries_no_private_values(self) -> None:
        lowered = self.raw.lower()
        for forbidden in ("x-boundaries", "amount due"):
            self.assertNotIn(forbidden, lowered)
        self.assertIsNone(re.search(r"S\d{10}", self.raw))
        settings = self.nodes["Intake Settings"]["parameters"]["assignments"]["assignments"]
        self.assertEqual(set(SETTINGS), {item["name"] for item in settings})
        for item in settings:
            if item["name"] in DEFAULTS:
                self.assertEqual(DEFAULTS[item["name"]], item["value"], item["name"])  # non-private defaults
            else:
                self.assertRegex(item["value"], r"^REPLACE_WITH_[A-Z_]+$")
        self.assertEqual("boolean", next(item["type"] for item in settings if item["name"] == "trial_copy"))
        # The two sub-workflow ids are bound at import; nothing else names a workflow id.
        called = {node["name"]: node["parameters"]["workflowId"]["value"] for node in self.workflow["nodes"]
                  if node["type"] == "n8n-nodes-base.executeWorkflow"}
        self.assertEqual({"Send Review Alert": "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
                          "Send Waiting Alert": "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
                          "Send Trial Copy": "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID"}, called)
        self.assertNotIn("telegram", lowered)
        self.assertNotIn(BROADBAND_ACCT, self.raw)
        emails = set(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", self.raw))
        self.assertEqual({"bills@my.simba.sg"}, {email for email in emails if not email.endswith("@example.com")})

    def test_trigger_polls_for_direct_mail_and_forwards(self) -> None:
        trigger = self.nodes["Watch Mailbox For SIMBA Emails"]
        self.assertEqual("n8n-nodes-base.gmailTrigger", trigger["type"])
        # v1.4 is what n8n 3.0 runs every older Gmail Trigger as (#332); it caps each poll at maxResults.
        self.assertEqual(1.4, trigger["typeVersion"])
        self.assertEqual(10, trigger["parameters"]["maxResults"])
        # Simplified output (format=metadata); Fetch Full Email reads the full message itself.
        self.assertIs(True, trigger["parameters"]["simple"])
        self.assertEqual([{"mode": "everyMinute"}], trigger["parameters"]["pollTimes"]["item"])
        query = trigger["parameters"]["filters"]["q"]
        self.assertIn("from:bills@my.simba.sg", query)
        self.assertIn('subject:"SIMBA Invoice"', query)
        # Keep -in:sent: v1.4 only skips sent mail that is not also in INBOX; the mailbox's own replies are skipped.
        self.assertTrue(query.endswith(" -in:sent"), query)

    def test_http_nodes_are_bounded_and_never_call_the_tracker(self) -> None:
        http = {name: node for name, node in self.nodes.items() if node["type"] == "n8n-nodes-base.httpRequest"}
        self.assertEqual({"Fetch Full Email", "Look For Existing Copy In Drive", "Download Invoice PDF",
                          "Start Drive Upload", "Upload File Bytes", "Read Back Stored File", "Check Mailbox Access",
                          "Find Review Folder", "Create Review Folder"} | YEAR_HTTP, set(http))
        for name, node in http.items():
            params = node["parameters"]
            self.assertIs(False, params["options"]["redirect"]["redirect"]["followRedirects"], name)
            self.assertGreater(params["options"]["timeout"], 0, name)
            self.assertNotIn("awstrack", json.dumps(params), name)
            self.assertNotIn("amdocs", json.dumps(params), name)
        self.assertEqual({"Start Drive Upload": "POST", "Upload File Bytes": "PUT", "Create Review Folder": "POST",
                          "Make Waiting Label": "POST", "Put On Waiting Label": "POST", "Take Off Waiting Label": "POST"},
                         {name: node["parameters"]["method"] for name, node in http.items()
                          if node["parameters"]["method"] != "GET"})
        download = http["Download Invoice PDF"]["parameters"]
        self.assertEqual("={{ $json.pdf_url }}", download["url"])
        self.assertNotIn("authentication", download)
        self.assertEqual("file", download["options"]["response"]["response"]["responseFormat"])
        for name in ("Fetch Full Email", "Check Mailbox Access"):
            self.assertEqual("gmailOAuth2", http[name]["parameters"]["nodeCredentialType"], name)
        for name in ("Look For Existing Copy In Drive", "Start Drive Upload", "Upload File Bytes", "Read Back Stored File",
                     "Find Review Folder", "Create Review Folder"):
            self.assertEqual("googleDriveOAuth2Api", http[name]["parameters"]["nodeCredentialType"], name)
        for name in ("Start Drive Upload", "Upload File Bytes", "Create Review Folder"):
            self.assertIs(False, http[name]["retryOnFail"], name)

    def test_tracker_host_appears_only_as_a_pattern_in_the_classifier(self) -> None:
        holders = [node["name"] for node in self.workflow["nodes"] if "awstrack" in json.dumps(node)]
        self.assertEqual(["Read And Classify Invoice Email"], holders)

    def test_every_path_returns_to_the_loop_and_pdf_failures_reach_review(self) -> None:
        connections = self.workflow["connections"]
        self.assertEqual("Report Failures", connections[LOOP]["main"][0][0]["node"])
        self.assertEqual("Fetch Full Email", connections[LOOP]["main"][1][0]["node"])
        self.assertEqual(LOOP, connections["Is SIMBA Invoice Email"]["main"][1][0]["node"])
        for name in ("Download Invoice PDF", "Fingerprint PDF", "Keep PDF With Fingerprint"):
            self.assertEqual("continueErrorOutput", self.nodes[name]["onError"], name)
            self.assertEqual("Prepare Drive File", connections[name]["main"][1][0]["node"], name)
        self.assertEqual("Prepare Drive File", connections["Has PDF Link"]["main"][1][0]["node"])
        self.assertNotIn("Start Drive Upload", downstream(self.workflow, "Is SIMBA Invoice Email", 1))
        self.assertNotIn("Start Drive Upload", downstream(self.workflow, "Needs Storing", 1))
        self.assertEqual("Something To Store", connections["Prepare Drive File"]["main"][0][0]["node"])
        self.assertEqual("Is Review Upload", connections["Something To Store"]["main"][0][0]["node"])

    def test_pdf_text_is_read_only_from_a_safe_pdf(self) -> None:
        connections = self.workflow["connections"]
        self.assertEqual("PDF Safe To Read", connections["Check Downloaded PDF"]["main"][0][0]["node"])
        self.assertEqual("={{ $json.pdf_check === 'OK' }}",
                         self.nodes["PDF Safe To Read"]["parameters"]["conditions"]["conditions"][0]["leftValue"])
        self.assertEqual(["Read PDF Text", "Prepare Drive File"],
                         [links[0]["node"] for links in connections["PDF Safe To Read"]["main"]])
        reader = self.nodes["Read PDF Text"]
        self.assertEqual(("n8n-nodes-base.extractFromFile", "pdf", "data", "continueErrorOutput"),
                         (reader["type"], reader["parameters"]["operation"], reader["parameters"]["binaryPropertyName"],
                          reader["onError"]))
        self.assertNotIn("password", reader["parameters"]["options"])
        # Both the text and an extraction error go to the content check, which sends failures to review.
        self.assertEqual(["Check Invoice PDF", "Check Invoice PDF"],
                         [links[0]["node"] for links in connections["Read PDF Text"]["main"]])
        self.assertEqual("Prepare Drive File", connections["Check Invoice PDF"]["main"][0][0]["node"])
        # Nothing reads the email or PDF with a model: no AI, LangChain or OpenAI node types at all.
        self.assertFalse([n["type"] for n in self.workflow["nodes"] if re.search(r"langchain|openAi|anthropic", n["type"], re.I)])

    def test_daily_mailbox_check_fails_loudly_into_the_error_workflow(self) -> None:
        # The Gmail Trigger only logs its own poll errors, so a separate daily read with the same Gmail
        # credential type must fail its run (no error output) for the error workflow to alert.
        schedule = self.nodes["Daily Mailbox Check"]
        self.assertEqual("n8n-nodes-base.scheduleTrigger", schedule["type"])
        self.assertEqual([{"field": "days", "daysInterval": 1, "triggerAtHour": 8, "triggerAtMinute": 0}],
                         schedule["parameters"]["rule"]["interval"])
        check = self.nodes["Check Mailbox Access"]
        # Once the mailbox answers, the same run looks for emails that wait for their year folder.
        self.assertEqual({"Daily Mailbox Check": ["Check Mailbox Access"], "Check Mailbox Access": ["Intake Settings"]},
                         {name: [link["node"] for links in self.workflow["connections"][name]["main"] for link in links]
                          for name in ("Daily Mailbox Check", "Check Mailbox Access")})
        self.assertNotIn("onError", check)
        self.assertNotIn("continueOnFail", check)
        self.assertNotIn("alwaysOutputData", check)
        params = check["parameters"]
        self.assertEqual(("GET", "https://gmail.googleapis.com/gmail/v1/users/me/profile", "predefinedCredentialType",
                          "gmailOAuth2"),
                         (params["method"], params["url"], params["authentication"], params["nodeCredentialType"]))
        self.assertEqual([{"name": "fields", "value": "messagesTotal"}], params["queryParameters"]["parameters"])
        self.assertNotIn("response", params["options"])
        self.assertEqual("gmailTrigger", self.nodes["Watch Mailbox For SIMBA Emails"]["type"].split(".")[-1])
        runbook = (REPO_ROOT / "docs" / "simba_invoice_intake.md").read_text(encoding="utf-8")
        self.assertIn("A failed Gmail Trigger poll creates no execution and no alert", runbook)
        self.assertIn("**Daily mailbox check**", runbook)
        self.assertNotIn("Any Gmail read or Drive failure (credential expired", runbook)

    def test_gmail_step_comes_after_drive_and_never_blocks_filing(self) -> None:
        connections = self.workflow["connections"]
        gmail = {n["name"]: n for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.gmail"}
        # The only Gmail writes here: create a missing label, add labels, remove INBOX (archive). No send, reply,
        # delete, trash or read-mark. The waiting label has its own steps (tests/test_intake_year_folders.py).
        self.assertEqual("getAll", gmail.pop("List Waiting Emails")["parameters"]["operation"])
        self.assertEqual({"List Gmail Labels": ("label", "getAll"), "Create Gmail Label": ("label", "create"),
                          "Label SIMBA Email": ("message", "addLabels"), "Archive SIMBA Email": ("message", "removeLabels")},
                         {name: (n["parameters"]["resource"], n["parameters"]["operation"]) for name, n in gmail.items()})
        self.assertEqual("={{ ['INBOX'] }}", gmail["Archive SIMBA Email"]["parameters"]["labelIds"])
        self.assertEqual("={{ $('Collect Label Ids').first().json.label_ids }}", gmail["Label SIMBA Email"]["parameters"]["labelIds"])
        self.assertEqual({"resource", "operation", "messageId", "labelIds"}, set(gmail["Label SIMBA Email"]["parameters"]))
        self.assertEqual({"resource", "operation", "messageId", "labelIds"}, set(gmail["Archive SIMBA Email"]["parameters"]))
        self.assertEqual({"resource": "label", "operation": "getAll", "returnAll": True}, gmail["List Gmail Labels"]["parameters"])
        self.assertEqual({"resource": "label", "operation": "create", "name": "={{ $json.name }}", "options": {}},
                         gmail["Create Gmail Label"]["parameters"])
        for name in ("Label SIMBA Email", "Archive SIMBA Email", "List Gmail Labels"):
            node = gmail[name]
            self.assertEqual((True, 3, 5000), (node["retryOnFail"], node["maxTries"], node["waitBetweenTries"]), name)
        # A create is not retried: a retry after a lost answer would only hit "already exists"; the next run finds it.
        self.assertIs(False, gmail["Create Gmail Label"]["retryOnFail"])
        self.assertEqual(("continueRegularOutput", True), (gmail["List Gmail Labels"]["onError"],
                                                           gmail["List Gmail Labels"]["alwaysOutputData"]))
        self.assertEqual("continueRegularOutput", gmail["Create Gmail Label"]["onError"])
        # Labelling happens only once Drive holds the file: after the verified upload, or for a copy already stored.
        feeders = sorted((name, index) for name, node in connections.items()
                         for index, links in enumerate(node["main"]) for link in links if link["node"] == "Choose Label")
        self.assertEqual([("Needs Storing", 1), ("Something To Store", 1), ("Verify Stored File", 0)], feeders)
        self.assertNotIn("Choose Label", downstream(self.workflow, "Is SIMBA Invoice Email", 1))
        # The steps that can stop hand their error to Note Stopped Email (tests/test_intake_year_folders.py), left out here.
        wiring = {name: [[link["node"] for link in links] for links in connections[name]["main"]
                         if [link["node"] for link in links] != ["Note Stopped Email"]] for name in (
            "Choose Label", "List Gmail Labels", "Match Label Names", "Label Missing", "Create Gmail Label",
            "Collect Label Ids", "Labels Found", "Label SIMBA Email", "Note Label Failure", "Archive Needed",
            "Archive SIMBA Email", "Note Archive Failure", "Mailbox Done", "Alert Needed", "Send Review Alert",
            "Trial Copy Needed", "Build Trial Copy", "Send Trial Copy", "Email Done")}
        self.assertEqual({
            "Choose Label": [["List Gmail Labels"]],
            "List Gmail Labels": [["Match Label Names"]],
            "Match Label Names": [["Label Missing"]],
            "Label Missing": [["Create Gmail Label"], ["Collect Label Ids"]],
            "Create Gmail Label": [["Collect Label Ids"]],
            "Collect Label Ids": [["Labels Found"]],
            "Labels Found": [["Label SIMBA Email"], ["Note Label Failure"]],
            # Archive only after the labels are on: a label failure skips the archive (the email stays in the inbox).
            "Label SIMBA Email": [["Archive Needed"], ["Note Label Failure"]],
            "Note Label Failure": [["Mailbox Done"]],
            "Archive Needed": [["Archive SIMBA Email"], ["Mailbox Done"]],
            "Archive SIMBA Email": [["Mailbox Done"], ["Note Archive Failure"]],
            "Note Archive Failure": [["Mailbox Done"]],
            "Mailbox Done": [["Alert Needed"]],
            "Alert Needed": [["Send Review Alert"], ["Trial Copy Needed"]],
            "Send Review Alert": [["Trial Copy Needed"]],
            "Trial Copy Needed": [["Build Trial Copy"], ["Email Done"]],
            "Build Trial Copy": [["Send Trial Copy"]],
            "Send Trial Copy": [["Email Done"]],
            "Email Done": [[LOOP]],
        }, wiring)
        for name in ("Label SIMBA Email", "Archive SIMBA Email"):
            self.assertEqual("continueErrorOutput", gmail[name]["onError"], name)
        self.assertEqual("={{ $('Choose Label').first().json.archive === true }}",
                         self.nodes["Archive Needed"]["parameters"]["conditions"]["conditions"][0]["leftValue"])
        self.assertEqual("={{ $('Choose Label').first().json.alert !== null }}",
                         self.nodes["Alert Needed"]["parameters"]["conditions"]["conditions"][0]["leftValue"])
        self.assertEqual("={{ $('Intake Settings').first().json.trial_copy === true }}",
                         self.nodes["Trial Copy Needed"]["parameters"]["conditions"]["conditions"][0]["leftValue"])
        self.assertNotIn("Report Failures", connections)

    def test_alerts_and_trial_copy_call_the_shared_email_workflows(self) -> None:
        alert = self.nodes["Send Review Alert"]
        params = alert["parameters"]
        self.assertEqual(("continueRegularOutput", "database", "once", True),
                         (alert["onError"], params["source"], params["mode"], params["options"]["waitForSubWorkflow"]))
        self.assertNotIn("retryOnFail", alert)
        self.assertEqual({"system": SYSTEM, "severity": "={{ $('Choose Label').first().json.alert.severity }}",
                          "key": "={{ $('Choose Label').first().json.alert.key }}",
                          "short": "={{ $('Choose Label').first().json.alert.short }}",
                          "lines": "={{ $('Choose Label').first().json.alert.lines }}"}, params["workflowInputs"]["value"])
        trial = self.nodes["Send Trial Copy"]
        self.assertEqual(("continueRegularOutput", "once", True),
                         (trial["onError"], trial["parameters"]["mode"], trial["parameters"]["options"]["waitForSubWorkflow"]))
        self.assertEqual({"kind": "={{ $json.kind }}", "ref": "={{ $json.ref }}", "short": "={{ $json.short }}",
                          "lines": "={{ $json.lines }}"}, trial["parameters"]["workflowInputs"]["value"])
        for node in (alert, trial):
            self.assertEqual({"defineBelow"}, {node["parameters"]["workflowInputs"]["mappingMode"]})
            self.assertEqual(sorted(node["parameters"]["workflowInputs"]["value"]),
                             sorted(field["id"] for field in node["parameters"]["workflowInputs"]["schema"]))

    def test_canvas_documents_purpose_and_required_settings(self) -> None:
        note = self.nodes["Overview"]["parameters"]["content"]
        self.assertTrue(note.startswith("# SIMBA invoices: email to Google Drive"))
        self.assertIn("## Required manual configuration:", note)
        for key in SETTINGS:
            self.assertIn("`" + key + "`", note)
        self.assertIn("`Error workflow`: SIMBA Invoices - Error Alert", note)
        required = note[note.index("## Required manual configuration:"):]
        # The settings with defaults are described, but not listed as required configuration.
        for key in DEFAULTS:
            self.assertNotIn(key, required)
        for name in ("**Send Review Alert**", "**Send Trial Copy**", "XB Ops Alert Email", "XB Accounts Notice Email"):
            self.assertIn(name, required)
        notes = "\n".join(n["parameters"]["content"] for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.stickyNote")
        self.assertNotIn("Telegram", notes)
        for word in ("Automation/SIMBA", "Automation/Needs review", "archived", "INTAKE_TRIAL", SYSTEM):
            self.assertIn(word, notes)
        self.assertTrue(all(ord(ch) < 128 for ch in self.raw))


class ClassifyTests(unittest.TestCase):
    def test_genuine_invoice_to_the_intake_mailbox_is_filed(self) -> None:
        decision = decision_for(direct())
        self.assertEqual(("FILE", "DIRECT_VERIFIED", []), (decision["route"], decision["kind"], decision["review_reasons"]))
        self.assertEqual((INVOICE, "2026-10-15", PDF_URL, INVOICE),
                         (decision["invoice_number"], decision["issue_date"], decision["pdf_url"], decision["intake_key"]))
        self.assertNotIn("service", decision)
        self.assertNotIn("amount", json.dumps(decision).lower())
        for to in ("Accounts <" + INTAKE_ADDR.upper() + ">, colleague@example.com",
                   '"Doe, Jane" <someone@example.com>, ' + INTAKE_ADDR, '"Accounts (SG)" <' + INTAKE_ADDR + ">"):
            with self.subTest(to=to):
                self.assertEqual("FILE", decision_for(direct(to=to))["route"])

    def test_bill_addressed_to_someone_else_goes_to_review(self) -> None:
        # A genuine SIMBA bill for another customer, resent to us, must never be filed among our invoices.
        stranger = "Customer <someone@example.com>"
        probes = {
            "To someone else": (direct(to=stranger), "NOT_SENT_TO_INTAKE"),
            "X-Original-To added": (direct(to=stranger, extra=[("X-Original-To", INTAKE_ADDR)]), "NOT_SENT_TO_INTAKE"),
            "Delivered-To added": (direct(to=stranger, extra=[("Delivered-To", INTAKE_ADDR)]), "NOT_SENT_TO_INTAKE"),
            "Cc added": (direct(to=stranger, extra=[("Cc", INTAKE_ADDR)]), "NOT_SENT_TO_INTAKE"),
            "second To": (direct(to=stranger, extra=[("To", INTAKE_ADDR)]), "RECIPIENT_HEADERS_UNCLEAR"),
            "two Cc": (direct(extra=[("Cc", "a@example.com"), ("Cc", "b@example.com")]), "RECIPIENT_HEADERS_UNCLEAR"),
            "plus alias not listed": (direct(to="intake+simba@example.com"), "NOT_SENT_TO_INTAKE"),
            # Only the mailbox address counts, never a display name that looks like our address.
            "quoted display name": (direct(to=f'"{INTAKE_ADDR}" <someone@example.com>'), "NOT_SENT_TO_INTAKE"),
            "bare display name": (direct(to=f"{INTAKE_ADDR} <someone@example.com>"), "NOT_SENT_TO_INTAKE"),
            "comment": (direct(to=f"someone@example.com ({INTAKE_ADDR})"), "NOT_SENT_TO_INTAKE"),
        }
        for label, (msg, reason) in probes.items():
            with self.subTest(label):
                decision = decision_for(msg)
                self.assertEqual(("REVIEW", [reason]), (decision["route"], decision["review_reasons"]))
                self.assertEqual(PDF_URL, decision["pdf_url"])

    def test_extra_intake_address_is_a_settings_edit_only(self) -> None:
        # For example the forwarder's own address, if SIMBA mail reaches us by Gmail auto-forwarding.
        settings = dict(SETTINGS, intake_recipients=f"{INTAKE_ADDR},\n forwarder@example.com; ")
        for to in (INTAKE_ADDR, "forwarder@example.com"):
            with self.subTest(to=to):
                self.assertEqual("FILE", classify(direct(to=to), settings)["output"][0]["json"]["route"])

    def test_subject_must_name_a_simba_invoice(self) -> None:
        cases = {
            "other subject": direct(subject="Your SIMBA payment receipt"),
            "two subjects": direct(extra=[("Subject", "Something else")]),
        }
        for label, msg in cases.items():
            with self.subTest(label):
                decision = decision_for(msg)
                self.assertEqual(("REVIEW", ["NOT_AN_INVOICE_SUBJECT"]), (decision["route"], decision["review_reasons"]))
        self.assertEqual("FILE", decision_for(direct(subject="Your simba invoice for October"))["route"])

    def test_bad_intake_recipients_stop_the_run(self) -> None:
        for value in ("not an address", "intake@example.com = BROADBAND", ",;"):
            with self.subTest(value=value):
                result = classify(direct(), dict(SETTINGS, intake_recipients=value))
                self.assertFalse(result["ok"])
                self.assertIn("intake_recipients", result["error"])

    def test_bad_account_numbers_stop_the_run(self) -> None:
        for key, value in (("broadband_account_numbers", "1234"), ("mobile_account_numbers", "MB 000/1"),
                           ("mobile_account_numbers", ",;"), ("mobile_account_numbers", "bb-0000000001")):
            with self.subTest(key=key, value=value):
                result = classify(direct(), dict(SETTINGS, **{key: value}))
                self.assertFalse(result["ok"])
                self.assertIn("account number", result["error"])

    def test_missing_settings_stop_the_run(self) -> None:
        for key in SETTINGS:
            with self.subTest(key=key):
                result = classify(direct(), dict(SETTINGS, **{key: "REPLACE_WITH_" + key.upper()}))
                self.assertFalse(result["ok"])
                self.assertIn(key, result["error"])

    def test_folder_settings_and_labels_are_checked(self) -> None:
        for value in ("a/b", 'quote"d', " padded ", "x" * 101, "line\nbreak"):
            with self.subTest(review_folder_name=value):
                result = classify(direct(), dict(SETTINGS, review_folder_name=value))
                self.assertFalse(result["ok"])
                self.assertIn("review_folder_name", result["error"])
        self.assertTrue(classify(direct(), dict(SETTINGS, review_folder_name="SIMBA - to check (Oct)"))["ok"])
        for key in ("source_label_name", "review_label_name", "waiting_label_name"):
            for value in ("/Automation", "Automation/", "Automation//SIMBA", " padded", "x" * 101, "Caf\u00e9", "tab\there", ""):
                with self.subTest(key=key, value=value):
                    result = classify(direct(), dict(SETTINGS, **{key: value}))
                    self.assertFalse(result["ok"])
                    self.assertIn(key, result["error"])
        for key in ("review_label_name", "waiting_label_name"):
            same = classify(direct(), dict(SETTINGS, **{key: "automation/simba"}))
            self.assertFalse(same["ok"])
            self.assertIn("must be different Gmail labels", same["error"])
        self.assertTrue(classify(direct(), dict(SETTINGS, source_label_name="Bills/SIMBA (auto)"))["ok"])
        for value in ("true", 1, None):
            with self.subTest(trial_copy=value):
                result = classify(direct(), dict(SETTINGS, trial_copy=value))
                self.assertFalse(result["ok"])
                self.assertIn("trial_copy must be true or false", result["error"])
        self.assertTrue(classify(direct(), dict(SETTINGS, trial_copy=False))["ok"])

    def test_sender_must_be_proven_by_gmails_own_top_header(self) -> None:
        failing = "mx.google.com; dkim=none; spf=softfail smtp.mailfrom=bills@my.simba.sg; dmarc=fail header.from=my.simba.sg"
        cases = {
            "dmarc fails": direct(auth=failing),
            "forged pass below Gmail's header": direct(auth=[failing, GOOD_AUTH]),
            "other auth server": direct(auth=GOOD_AUTH.replace("mx.google.com", "mx.example.com", 1)),
            "no SES evidence": direct(auth="mx.google.com; dkim=pass header.i=@my.simba.sg; spf=pass smtp.mailfrom=bills@my.simba.sg; dmarc=pass header.from=my.simba.sg"),
            "SES only, not SIMBA's domain": direct(auth="mx.google.com; dkim=pass header.i=@amazonses.com; spf=pass smtp.mailfrom=x@eu-west-1.amazonses.com; dmarc=fail header.from=my.simba.sg"),
            "look-alike SES domain": direct(auth="mx.google.com; dkim=pass header.i=@my.simba.sg; dkim=pass header.i=@notamazonses.com; dmarc=pass header.from=my.simba.sg"),
            "no auth header": direct(auth=[]),
            "two From headers": direct(extra=[("From", "bills@my.simba.sg")]),
            "dmarc fail outvoted by an extra pass": direct(auth=GOOD_AUTH.replace(
                "dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=my.simba.sg",
                "dmarc=fail header.from=my.simba.sg; dmarc=pass header.from=my.simba.sg")),
            "no dmarc result": direct(auth="mx.google.com; dkim=pass header.d=my.simba.sg; dkim=pass header.d=amazonses.com; spf=pass smtp.mailfrom=x@ap-southeast-1.amazonses.com"),
            "dmarc none": direct(auth="mx.google.com; dkim=pass header.d=my.simba.sg; dkim=pass header.d=amazonses.com; spf=pass smtp.mailfrom=x@ap-southeast-1.amazonses.com; dmarc=none header.from=my.simba.sg"),
        }
        for label, msg in cases.items():
            with self.subTest(label):
                decision = decision_for(msg)
                self.assertEqual(("REVIEW", "DIRECT_UNVERIFIED"), (decision["route"], decision["kind"]))
                self.assertIn("SENDER_NOT_VERIFIED", decision["review_reasons"])

    def test_gmail_auto_forwarded_bill_still_files(self) -> None:
        # A Gmail server-side forward from another of our mailboxes keeps the message and SIMBA's DKIM signatures,
        # but SPF now fails for SES. DMARC passes on the aligned my.simba.sg DKIM, and To still names our address.
        forwarded_auth = ("mx.google.com; dkim=pass header.i=@my.simba.sg header.s=s1; dkim=pass header.i=@amazonses.com;"
                          " spf=pass smtp.mailfrom=accounts+caf_=intake=example.com@example.com;"
                          " dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=my.simba.sg")
        settings = dict(SETTINGS, intake_recipients="accounts@example.com, " + INTAKE_ADDR)
        result = classify(direct(to="accounts@example.com", auth=[forwarded_auth, GOOD_AUTH]), settings)
        self.assertEqual(("FILE", "DIRECT_VERIFIED"), (result["output"][0]["json"]["route"], result["output"][0]["json"]["kind"]))
        # If the forward broke SIMBA's DKIM, DMARC fails and the bill goes to review instead.
        broken = forwarded_auth.replace("dkim=pass header.i=@my.simba.sg", "dkim=fail header.i=@my.simba.sg").replace(
            "dkim=pass header.i=@amazonses.com", "dkim=fail header.i=@amazonses.com").replace("dmarc=pass", "dmarc=fail")
        self.assertEqual(["SENDER_NOT_VERIFIED"], classify(direct(to="accounts@example.com", auth=broken), settings)["output"][0]["json"]["review_reasons"])

    def test_ses_proof_by_spf_alone_is_enough(self) -> None:
        auth = ("mx.google.com; dkim=pass header.d=my.simba.sg; spf=pass smtp.mailfrom=x@ap-southeast-1.amazonses.com;"
                " dmarc=pass header.from=my.simba.sg")
        self.assertEqual("FILE", decision_for(direct(auth=auth))["route"])

    def test_forwards_always_go_to_review(self) -> None:
        for prefix, quoted_to in (("Fwd:", INTAKE_ADDR), ("FW:", "someone@example.com")):
            with self.subTest(prefix=prefix):
                decision = decision_for(forwarded(quoted_to, prefix=prefix))
                self.assertEqual(("REVIEW", "FORWARDED_COPY", ["FORWARDED_COPY"]),
                                 (decision["route"], decision["kind"], decision["review_reasons"]))
                self.assertEqual((INVOICE, PDF_URL), (decision["invoice_number"], decision["pdf_url"]))

    def test_unrelated_internal_reply_is_ignored(self) -> None:
        msg = message([("From", "Colleague <colleague@example.com>"), ("Subject", "RE: FW: Your SIMBA Invoice")],
                      plain="Got it, thanks.\n")
        decision = decision_for(msg)
        self.assertEqual(("IGNORE", "NOT_SIMBA", ""), (decision["route"], decision["kind"], decision["pdf_url"]))

    def test_a_colleagues_reply_that_quotes_a_bill_is_ignored(self) -> None:
        quoted = ("Thanks, paid.\n\n> From: Simba Mobile <bills@my.simba.sg>\n> Subject: Your SIMBA Invoice\n> "  # personal-data-guard: allow SIMBA's published billing sender address, not a person
                  + body_text().replace("\n", "\n> "))
        def reply(sender="Colleague <colleague@example.com>", subject="Re: Your SIMBA Invoice", files=(), extra=()):
            msg = message([("From", sender), ("Subject", subject), *extra], plain=quoted)
            for mime in files:
                msg["payload"]["parts"].append({"mimeType": mime, "filename": "file", "body": {"attachmentId": "A1", "size": 10}})
            return decision_for(msg)
        for label, decision in (("reply", reply()), ("reply to a forward", reply(subject="RE: FW: Your SIMBA Invoice")),
                                ("signature logo", reply(files=("image/png",)))):
            with self.subTest(label):
                self.assertEqual(("IGNORE", "OWN_REPLY", [], ""),
                                 (decision["route"], decision["kind"], decision["review_reasons"], decision["pdf_url"]))
        # Everything else that quotes SIMBA still goes to a person.
        for label, decision in (("a forward", reply(subject="Fwd: Your SIMBA Invoice")),
                                ("a reply from outside", reply(sender="Someone <someone@outside.example.org>")),
                                ("a look-alike domain", reply(sender="Someone <someone@notexample.example>")),
                                ("a reply with a file", reply(files=("application/pdf",))),
                                ("a reply with a logo and a file", reply(files=("image/png", "application/pdf"))),
                                ("two senders", reply(sender="A <a@example.com>, B <b@example.com>")),
                                ("two subject lines", reply(extra=[("Subject", "Fwd: Your SIMBA Invoice")])),
                                ("a fake SIMBA sender", reply(sender="Simba Mobile <bills@my.simba.sg>"))):  # personal-data-guard: allow SIMBA's published billing sender address, not a person
            with self.subTest(label):
                self.assertEqual("REVIEW", decision["route"])

    def test_a_github_notice_that_quotes_a_bill_is_ignored(self) -> None:
        # GitHub mails an issue's title and comments, which can name SIMBA and its sender; they are never a bill.
        def notice(sender):
            return decision_for(message([("From", sender), ("Subject", "Re: [example/repo] SIMBA Invoice")],
                                        plain="From: Simba Mobile <bills@my.simba.sg>\n" + body_text()))  # personal-data-guard: allow SIMBA's published billing sender address, not a person
        decision = notice("Someone <notifications@github.com>")  # personal-data-guard: allow GitHub's notification sender, not a person; pii-guard: allow (GitHub's notification sender)
        self.assertEqual(("IGNORE", "GITHUB_NOTICE", [], ""),
                         (decision["route"], decision["kind"], decision["review_reasons"], decision["pdf_url"]))
        for sender in ("Someone <someone@github.com.example>", "Someone <someone@notgithub.example>"):
            with self.subTest(sender):
                self.assertEqual("REVIEW", notice(sender)["route"])

    def test_unclear_content_goes_to_review(self) -> None:
        cases = {
            "SEVERAL_INVOICE_NUMBERS": direct(invoice=INVOICE + " and S0000054321"),
            "NO_INVOICE_NUMBER": direct(invoice="S12345"),
            "NO_ISSUE_DATE": direct(issued="soon"),
            "ISSUE_DATE_UNCLEAR": direct(issued="31-Feb-2026"),
        }
        for reason, msg in cases.items():
            with self.subTest(reason):
                decision = decision_for(msg)
                self.assertEqual("REVIEW", decision["route"])
                self.assertIn(reason, decision["review_reasons"])
        no_number = decision_for(direct(invoice="no number"))
        self.assertEqual("gmail-18f0a1b2c3d4e5f6", no_number["intake_key"])

    def test_only_https_pdf_host_links_are_accepted(self) -> None:
        bad_links = {
            "tracker to another host": TRACKER.replace(quote("billing-invoice-pdf.amdocs-dbs.com", safe=""), "evil.example.com"),
            "plain http": PDF_URL.replace("https://", "http://"),
            "not a pdf path": PDF_URL.replace("/pdf", "/view"),
            "look-alike host": PDF_URL.replace("amdocs-dbs.com", "amdocs-dbs.com.example.com"),
        }
        for label, link in bad_links.items():
            with self.subTest(label):
                msg = direct(link=link)
                msg["payload"]["parts"] = msg["payload"]["parts"][:1]
                decision = decision_for(msg)
                self.assertEqual("", decision["pdf_url"])
                self.assertIn("NO_PDF_LINK", decision["review_reasons"])
        direct_link = direct(link=PDF_URL + "?lang=en&amp;x=1")
        direct_link["payload"]["parts"] = direct_link["payload"]["parts"][:1]
        self.assertTrue(decision_for(direct_link)["pdf_url"].startswith(PDF_URL))

    def link_in(self, *links: str) -> str:
        """The PDF link the classifier takes from an email whose text holds exactly these links."""
        msg = direct(link=links[0])
        msg["payload"]["parts"] = msg["payload"]["parts"][1:]
        html = "".join('<a href="%s">x</a>' % link.replace("&", "&amp;") for link in links)
        msg["payload"]["parts"][0]["body"]["data"] = b64url("<p>Your SIMBA invoice " + INVOICE + "</p><p>Issued On: 15-Oct-2026</p>" + html)
        decision = decision_for(msg)
        self.assertEqual("FILE" if decision["pdf_url"] else "REVIEW", decision["route"])
        return decision["pdf_url"]

    def test_links_are_read_without_the_url_helper(self) -> None:
        # n8n's Code steps have no URL (24 Dec 2026): the link is taken apart as text, by the same strict rules.
        host = "https://billing-invoice-pdf.amdocs-dbs.com"
        tracked = "https://abcd1234.r.ap-southeast-1.awstrack.me/L0/%s/1/0100018f-synthetic-0000/AbCdEfSynthetic=123"
        for link, expected in {
            PDF_URL: PDF_URL,
            PDF_URL + "#page=1": PDF_URL,
            PDF_URL + "?lang=en&x=1": PDF_URL + "?lang=en&x=1",
            PDF_URL.replace(host, "HTTPS://Billing-Invoice-PDF.amdocs-dbs.com:443"): PDF_URL,
            host + "/v1/A.b_c~d%2Be=/PDF": host + "/v1/A.b_c~d%2Be=/PDF",
            tracked % quote(PDF_URL, safe=""): PDF_URL,
            tracked % quote(PDF_URL, safe=":"): PDF_URL,
        }.items():
            with self.subTest(accepted=link):
                self.assertEqual(expected, self.link_in(link))
        for label, link in {
            "a login name": PDF_URL.replace("https://", "https://user@"),
            "a login name and password": PDF_URL.replace("https://", "https://user:pass@"),
            "the host only as a login name": PDF_URL.replace("dbs.com/", "dbs.com@evil.example.com/"),
            "another port": PDF_URL.replace("dbs.com/", "dbs.com:8443/"),
            "a sub-domain": PDF_URL.replace("https://", "https://evil."),
            "a trailing dot": PDF_URL.replace("dbs.com/", "dbs.com./"),
            "a backslash": PDF_URL.replace("dbs.com/", "dbs.com\\evil.example.com/"),
            "a space": PDF_URL.replace("/v1/", "/v1 /"),
            "a line break": PDF_URL.replace("/v1/", "/v1\n/"),
            "a broken percent code": PDF_URL.replace("/v1/", "/v1%zz/"),
            "a step up": host + "/v1/../x/pdf",
            "a hidden step up": host + "/v1/%2E%2e/x/pdf",
            "pdf only in the query": host + "/v1/view?x=/pdf",
            "pdf only after the hash": host + "/v1/view#/pdf",
            "no path": host,
            "another scheme": PDF_URL.replace("https://", "ftp://"),
            "a tracker of a tracker": tracked % quote(tracked % quote(PDF_URL, safe=""), safe=""),
            "a tracker link to a login": tracked % quote(PDF_URL.replace("https://", "https://user@"), safe=""),
            "a tracker link that does not decode": tracked % "https%3A%2F%2F%FF",
            "a tracker look-alike": (tracked % quote(PDF_URL, safe="")).replace("awstrack.me", "awstrack.me.example.com"),
        }.items():
            with self.subTest(refused=label):
                self.assertEqual("", self.link_in(link))

    def test_one_pdf_link_written_in_several_ways_is_one_link(self) -> None:
        self.assertEqual(PDF_URL, self.link_in(PDF_URL, TRACKER, PDF_URL.replace("dbs.com/", "DBS.com:443/"), PDF_URL + "#a"))
        self.assertEqual("", self.link_in(PDF_URL, PDF_URL.replace("TOKEN123", "TOKEN456")))

    def test_numbers_inside_links_are_not_invoice_numbers(self) -> None:
        link = TRACKER.replace("AbCdEfSynthetic", "S0000099999")
        decision = decision_for(direct(link=link))
        self.assertEqual(INVOICE, decision["invoice_number"])

    def test_amount_never_changes_the_decision(self) -> None:
        first = decision_for(direct(amount="12.34"))
        second = decision_for(direct(amount="999.00"))
        self.assertEqual(first, second)

    def test_attachments_are_unexpected(self) -> None:
        msg = direct()
        msg["payload"]["parts"].append({"mimeType": "application/pdf", "filename": "invoice.pdf",
                                        "body": {"attachmentId": "A1", "size": 10}})
        self.assertIn("UNEXPECTED_ATTACHMENT", decision_for(msg)["review_reasons"])

    def test_only_pictures_are_no_attached_file_to_compare(self) -> None:
        for kind, name, other in (("image/png", "logo.png", False), ("application/pdf", "bill.pdf", True), ("image/png", "Bill.PDF", True),
                                  ("application/octet-stream", "bill.pdf", True), ("application/zip", "bills.zip", True), ("", "bill", True)):
            with self.subTest(kind=kind, name=name):
                msg = forwarded()
                msg["payload"]["parts"].append({"mimeType": kind, "filename": name, "body": {"attachmentId": "A1", "size": 10}})
                self.assertIs(other, decision_for(msg)["other_file"])
        self.assertIs(False, decision_for(forwarded())["other_file"])

    def test_a_file_without_a_name_is_an_attached_file(self) -> None:
        # Gmail need not give a name or an id. Only text, a container and a picture are no file.
        for kind, other in (("application/pdf", True), ("message/rfc822", True), ("application/octet-stream", True), ("", True),
                            ("image/png", False), ("text/calendar", False), ("multipart/mixed", False)):
            with self.subTest(kind=kind):
                msg = direct()
                msg["payload"]["parts"].append({"mimeType": kind, "filename": "", "body": {"size": 9}})
                decision = decision_for(msg)
                self.assertEqual((other, other), (decision["other_file"], "UNEXPECTED_ATTACHMENT" in decision["review_reasons"]))

    def test_a_part_too_deep_to_read_is_an_attached_file(self) -> None:
        # Even as a picture or text: nobody read what is in it.
        for levels, kind, other in ((11, "text/plain", False), (12, "text/plain", True), (11, "image/png", False), (12, "image/png", True)):
            with self.subTest(levels=levels, kind=kind):
                msg, part = direct(), {"mimeType": kind, "filename": "", "body": {"size": 2, "data": b64url("hi")}}
                for _ in range(levels):
                    part = {"mimeType": "multipart/mixed", "filename": "", "body": {"size": 0}, "parts": [part]}
                msg["payload"]["parts"].append(part)
                self.assertIs(other, decision_for(msg)["other_file"])

    def test_crafted_entity_never_stops_the_batch(self) -> None:
        for entity in ("&#x110000;", "&#99999999999;", "&#1114112;"):
            with self.subTest(entity=entity):
                msg = message([("From", "Someone <someone@example.com>"), ("Subject", "Re: SIMBA Invoice")],
                              html="<p>hello " + entity + " world</p>")
                result = classify(msg)
                self.assertTrue(result["ok"], result)
                self.assertEqual("IGNORE", result["output"][0]["json"]["route"])
        genuine = direct()
        genuine["payload"]["parts"][1]["body"]["data"] = b64url(body_html() + "<p>&#x110000;</p>")
        self.assertEqual("FILE", decision_for(genuine)["route"])

    def test_unreadable_message_stops_the_run(self) -> None:
        self.assertFalse(classify({"id": "not hex!", "payload": {}})["ok"])


class DecideTests(unittest.TestCase):
    def decide(self, decision: dict, search: dict) -> dict:
        return run_one("Decide Whether To Store", [search], {"Read And Classify Invoice Email": {"json": decision}})

    def test_duplicate_rules(self) -> None:
        file_route = decision_for(direct())
        review_route = decision_for(direct(to="other@example.com"))
        cases = [
            (file_route, [], True, False),
            (file_route, [existing("REVIEW")], True, False),
            (file_route, [existing("FILED")], False, True),
            # Filed from another email with the same number: downloaded, so its PDF decides (a corrected bill, or the same one).
            (file_route, [existing("FILED", gmail_id="18f0a1b2c3d4e777")], True, True),
            (file_route, [existing("FILED", key="S0000000001")], True, False),
            (review_route, [], True, False),
            (review_route, [existing("REVIEW")], False, False),
            (review_route, [existing("FILED")], False, True),
            # An email that cannot be filed by itself: its PDF is compared with the bill filed from another email.
            (review_route, [existing("FILED", gmail_id="18f0a1b2c3d4e777")], True, True),
            (review_route, [existing("FILED", gmail_id="18f0a1b2c3d4e777"), existing("REVIEW")], True, True),
        ]
        for decision, files, store, already_filed in cases:
            with self.subTest(route=decision["route"], files=files):
                result = self.decide(decision, drive_search(files))
                self.assertTrue(result["ok"], result)
                self.assertEqual((store, already_filed), (result["output"][0]["json"]["store"],
                                                          result["output"][0]["json"]["already_filed"]))

    def test_an_email_that_was_not_classified_stops(self) -> None:
        # "Read And Classify Invoice Email" could not run: n8n handed its input (the raw email) on as if it were the answer.
        result = self.decide({"id": "18f0a1b2c3d4e5f6", "payload": {}}, drive_search([]))
        self.assertFalse(result["ok"])
        self.assertIn("not classified", result["error"])

    def test_drive_problems_stop_the_run(self) -> None:
        decision = decision_for(direct())
        for search in (drive_search([], status=403), drive_search([], incomplete=True), {"json": {}}):
            self.assertFalse(self.decide(decision, search)["ok"])


def pdf_text(invoice: str = INVOICE, account: str = BROADBAND_ACCT) -> str:
    return ("SIMBA Telecom Pte Ltd\nTax Invoice\nInvoice No: " + invoice + "\nAccount No: " + account
            + "\nIssued On: 15-Oct-2026\nTotal Due: S$ 12.34\n")


class PdfAndUploadTests(unittest.TestCase):
    def check(self, data: bytes | None) -> dict:
        item = {"json": {"pdf_sha256": hashlib.sha256(data or b"").hexdigest()}}
        if data is not None:
            item["binary"] = {"data": {"data": base64.b64encode(data).decode("ascii"), "mimeType": "application/pdf"}}
        return run_one("Check Downloaded PDF", [item])

    def test_pdf_check(self) -> None:
        good = self.check(PDF_BYTES)["output"][0]
        self.assertEqual(("OK", len(PDF_BYTES)), (good["json"]["pdf_check"], good["json"]["pdf_size"]))
        self.assertIn("data", good["binary"])
        self.assertEqual("NOT_A_PDF", self.check(b"<html>Please log in</html>")["output"][0]["json"]["pdf_problem"])
        # No file here means the step before did not run, which says nothing about the bill: the email stops.
        self.assertFalse(self.check(None)["ok"])
        big = b"%PDF-1.7\n" + b"0" * (10 * 1024 * 1024)
        self.assertEqual("TOO_LARGE", self.check(big)["output"][0]["json"]["pdf_problem"])

    def test_active_content_is_refused(self) -> None:
        # Synthetic fragments only; nothing here is a working exploit.
        risky = {
            "JavaScript": b"<< /S /JavaScript /JS (app.alert(1)) >>",
            "JS only": b"<< /JS 12 0 R >>",
            "Launch": b"<< /S /Launch /F (calc) >>",
            "embedded file": b"<< /Type /EmbeddedFile >>",
            "embedded files tree": b"<< /EmbeddedFiles 9 0 R >>",
            "automatic action": b"<< /AA << /O 7 0 R >> >>",
            "open action": b"<< /OpenAction 7 0 R >>",
            "open action dictionary": b"<< /OpenAction << /S /GoTo >> >>",
            "hex-escaped name": b"<< /S /J#61vaScript >>",
            "XFA form": b"<< /AcroForm << /XFA 5 0 R >> >>",
            "rich media": b"<< /Subtype /RichMedia >>",
            "remote go-to": b"<< /S /GoToR /F (other.pdf) >>",
            "embedded go-to": b"<< /S /GoToE >>",
            "submit form": b"<< /S /SubmitForm >>",
            "import data": b"<< /S /ImportData >>",
            "key outside a stream": b"4 0 obj << /Length 4 >>\nstream\nabcd\nendstream\nendobj\n<< /S /JavaScript >>",
        }
        for label, fragment in risky.items():
            with self.subTest(label):
                out = self.check(PDF_BYTES[:-6] + fragment + b"\n%%EOF\n")["output"][0]
                self.assertEqual(("FAILED", "ACTIVE_CONTENT"), (out["json"]["pdf_check"], out["json"]["pdf_problem"]))
                self.assertNotIn("binary", out)
        benign = {
            "open view only": b"<< /OpenAction [3 0 R /Fit] >>",
            "longer name": b"<< /JSONData 1 /AAPL 2 /JBIG2Decode 3 >>",
            # Stream data (page content, images) is skipped: its bytes can look like a key by chance.
            "key-like bytes inside a stream": b"4 0 obj << /Length 20 >>\nstream\nx\x9c/JS /Launch\x00\xff\nendstream\nendobj",
            "key-like bytes inside a CRLF stream": b"4 0 obj << /Length 8 >>\nstream\r\n/AA /JS \r\nendstream\nendobj",
        }
        for label, fragment in benign.items():
            with self.subTest(label):
                self.assertEqual("OK", self.check(PDF_BYTES[:-6] + fragment + b"\n%%EOF\n")["output"][0]["json"]["pdf_check"])

    def content(self, text: str | None, decision: dict | None = None, settings: dict | None = None,
                error: str | None = None) -> dict:
        checked = self.check(PDF_BYTES)["output"][0]
        extracted = {"error": error} if error else {"numpages": 1, "text": text}
        result = run_one("Check Invoice PDF", [{"json": extracted}], {
            "Intake Settings": {"json": settings or SETTINGS},
            "Decide Whether To Store": {"json": decision or decision_for(direct())},
            "Check Downloaded PDF": checked,
        })
        self.assertTrue(result["ok"], result)
        return result["output"][0]

    def test_pdf_content_check_finds_our_account_and_bill_type(self) -> None:
        broadband = self.content(pdf_text())
        self.assertEqual(("OK", "BROADBAND", None), (broadband["json"]["invoice_check"], broadband["json"]["service"],
                                                     broadband["json"]["pdf_problem"]))
        self.assertIn("data", broadband["binary"])
        # Spaces and dashes are ignored, and any listed number counts.
        mobile = self.content(pdf_text(account="MB 0000 0000 02"))
        self.assertEqual(("OK", "MOBILE"), (mobile["json"]["invoice_check"], mobile["json"]["service"]))
        spaced = self.content(pdf_text(invoice="S 00000 12345", account="MB0000000099"))
        self.assertEqual("MOBILE", spaced["json"]["service"])

    def test_pdf_content_problems_go_to_review(self) -> None:
        cases = {
            "PDF_ACCOUNT_NOT_OURS": self.content(pdf_text(account="ZZ0000000003")),
            "PDF_ACCOUNT_UNCLEAR": self.content(pdf_text(account=BROADBAND_ACCT + " / " + MOBILE_ACCT)),
            "PDF_INVOICE_NUMBER_MISMATCH": self.content(pdf_text(invoice="S0000099999")),
            "PDF_TEXT_UNREADABLE": self.content(""),
            "PDF_TEXT_UNREADABLE (extraction error)": self.content(None, error="Invalid PDF structure"),
        }
        # A longer number that merely contains our account number is not our account.
        cases["PDF_ACCOUNT_NOT_OURS (longer number)"] = self.content(pdf_text(account="9" + BROADBAND_ACCT + "9"))
        for label, out in cases.items():
            with self.subTest(label):
                self.assertEqual(("FAILED", label.split(" ")[0], None),
                                 (out["json"]["invoice_check"], out["json"]["pdf_problem"], out["json"]["service"]))
                self.assertIn("data", out["binary"])

    def prepare(self, decision: dict, input_item: dict, existing_copies: int = 0) -> dict:
        decided = dict(decision, store=True, skip_reason=None, existing_copies=existing_copies)
        result = run_one("Prepare Drive File", [input_item],
                         {"Intake Settings": {"json": SETTINGS}, "Decide Whether To Store": {"json": decided}})
        self.assertTrue(result["ok"], result)
        return result["output"][0]

    def pdf_item(self, text: str | None = None, decision: dict | None = None) -> dict:
        checked = self.content(pdf_text() if text is None else text, decision)
        return {"json": checked["json"], "binary": checked["binary"]}

    def test_filed_invoice_name_folder_and_properties(self) -> None:
        out = self.prepare(decision_for(direct()), self.pdf_item())
        upload = out["json"]["upload"]
        self.assertEqual("FILE", out["json"]["route"])
        self.assertEqual("Oct 2026 - SIMBA Broadband Invoice " + INVOICE + ".pdf", upload["name"])
        # The folder is only known once "Ready To Upload" has it from the year folder lookup.
        self.assertNotIn("folder_id", upload)
        self.assertEqual(("application/pdf", len(PDF_BYTES)), (upload["mime_type"], upload["size"]))
        self.assertEqual({"simbaIntakeKey": INVOICE, "simbaStatus": "FILED", "simbaGmailId": "18f0a1b2c3d4e5f6",
                          "simbaBillType": "BROADBAND", "simbaSha256": hashlib.sha256(PDF_BYTES).hexdigest()},
                         upload["properties"])
        self.assertIn("file", out["binary"])
        self.assertNotIn(BROADBAND_ACCT, json.dumps(out["json"]))

    def test_the_note_about_a_filed_bill_says_to_compare_first(self) -> None:
        # Row 33: the note says what the runbook says, so nobody files the same bill twice.
        runbook = (REPO_ROOT / "docs" / "simba_invoice_intake.md").read_text(encoding="utf-8")
        self.assertIn("compare it with the filed bill first, and file it only when it is a corrected one", runbook)
        for filed, compare in ((["b" * 64], True), ([], False)):
            with self.subTest(filed=bool(filed)):
                out = self.prepare(dict(decision_for(forwarded()), filed_sha256=filed, review_sha256=[]), {"json": {"error": "403"}})
                note = " ".join(base64.b64decode(out["binary"]["file"]["data"]).decode("ascii").split())
                self.assertIn("What to do: open the email", note)
                self.assertEqual(compare, "compare it with the filed bill first. File it only when it is a corrected one" in note, note)
                self.assertEqual(not compare, "for us, save the invoice PDF in the folder of the bill's own year, then delete this note." in note)
                self.assertTrue(note.endswith("delete this note."), note)

    def test_two_bills_in_one_month_are_two_files(self) -> None:
        second_decision = decision_for(direct(invoice="S0000054321"))
        first = self.prepare(decision_for(direct()), self.pdf_item())["json"]["upload"]
        second = self.prepare(second_decision, self.pdf_item(pdf_text("S0000054321", MOBILE_ACCT), second_decision))
        second = second["json"]["upload"]
        self.assertEqual(("Oct 2026 - SIMBA Broadband Invoice " + INVOICE + ".pdf",
                          "Oct 2026 - SIMBA Mobile Invoice S0000054321.pdf"), (first["name"], second["name"]))
        self.assertNotEqual(first["properties"]["simbaIntakeKey"], second["properties"]["simbaIntakeKey"])

    def test_failed_content_check_files_the_pdf_in_review(self) -> None:
        out = self.prepare(decision_for(direct()), self.pdf_item(pdf_text(account="ZZ0000000003")))
        upload = out["json"]["upload"]
        self.assertEqual(("REVIEW", ["PDF_ACCOUNT_NOT_OURS"]), (out["json"]["route"], out["json"]["review_reasons"]))
        self.assertEqual("Needs review - Oct 2026 - SIMBA Invoice " + INVOICE + ".pdf", upload["name"])
        self.assertEqual(("application/pdf", "REVIEW"),
                         (upload["mime_type"], upload["properties"]["simbaStatus"]))
        self.assertNotIn("simbaBillType", upload["properties"])

    def test_unsafe_pdf_becomes_a_note_never_an_upload(self) -> None:
        unsafe = self.check(PDF_BYTES[:-6] + b"<< /S /JavaScript >>\n%%EOF\n")["output"][0]
        out = self.prepare(decision_for(direct()), {"json": unsafe["json"]})
        upload = out["json"]["upload"]
        self.assertEqual(("REVIEW", "text/plain", ["PDF_ACTIVE_CONTENT"]),
                         (out["json"]["route"], upload["mime_type"], out["json"]["review_reasons"]))
        note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
        self.assertIn("active content", note)

    def test_review_pdf_name_and_properties(self) -> None:
        decision = decision_for(forwarded())
        out = self.prepare(decision, self.pdf_item(decision=decision))
        upload = out["json"]["upload"]
        self.assertEqual("Needs review - Oct 2026 - SIMBA Broadband Invoice " + INVOICE + ".pdf", upload["name"])
        self.assertEqual(("REVIEW", ["FORWARDED_COPY"]),
                         (upload["properties"]["simbaStatus"], out["json"]["review_reasons"]))

    def test_failed_download_turns_a_filing_into_a_review_note(self) -> None:
        decision = decision_for(direct())
        for input_item in ({"json": {"error": "403 Forbidden"}}, {"json": {"pdf_check": "FAILED", "pdf_problem": "NOT_A_PDF"}}):
            with self.subTest(input_item=input_item):
                out = self.prepare(decision, input_item)
                upload = out["json"]["upload"]
                self.assertEqual(("REVIEW", ["PDF_NOT_AVAILABLE"]), (out["json"]["route"], out["json"]["review_reasons"]))
                self.assertEqual("Needs review - Oct 2026 - SIMBA Invoice " + INVOICE + ".txt", upload["name"])
                self.assertEqual(("text/plain", "REVIEW"),
                                 (upload["mime_type"], upload["properties"]["simbaStatus"]))
                note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
                self.assertEqual(upload["size"], len(note.encode("utf-8")))
                self.assertIn("could not be downloaded", note)
                self.assertIn("rfc822msgid:0100018f-synthetic@ap-southeast-1.amazonses.com", note)
                self.assertNotIn("SYNTHETICTOKEN", note)
                self.assertNotIn("http", note)
                self.assertNotIn("12.34", note)
                self.assertIn("Needs review label", note)
                self.assertNotIn("Account:", note)

    def test_failed_filing_adds_no_second_review_copy(self) -> None:
        out = self.prepare(decision_for(direct()), {"json": {"error": "403 Forbidden"}}, existing_copies=1)
        self.assertEqual({"store": False, "skip_reason": "REVIEW_COPY_EXISTS", "route": "REVIEW",
                          "review_reasons": ["PDF_NOT_AVAILABLE"]}, out["json"])
        self.assertNotIn("binary", out)
        stored = self.prepare(decision_for(direct()), self.pdf_item(), existing_copies=1)
        self.assertEqual((True, "FILE"), (stored["json"]["store"], stored["json"]["route"]))

    def test_no_link_note_explains_reasons(self) -> None:
        msg = direct(link="https://example.com/nothing")
        msg["payload"]["parts"] = msg["payload"]["parts"][:1]
        decision = decision_for(msg)
        out = self.prepare(decision, {"json": dict(decision, store=True)})
        note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
        self.assertIn("No link to the invoice PDF was found.", note)
        self.assertIn("Invoice PDF link in the email: no", note)

    def test_attach_and_verify(self) -> None:
        prepared = self.prepare(decision_for(direct()), self.pdf_item())
        location = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id=SYNTH"
        attach = run_one("Attach File For Upload", [{"json": {"statusCode": 200, "headers": {"location": location}}}],
                         {"Ready To Upload": prepared})
        self.assertEqual(location, attach["output"][0]["json"]["upload_url"])
        self.assertIn("file", attach["output"][0]["binary"])
        refused = run_one("Attach File For Upload", [{"json": {"statusCode": 403, "headers": {}}}],
                          {"Ready To Upload": prepared})
        self.assertFalse(refused["ok"])

        ready = run_one("Ready To Upload", [YEAR_FOLDER], {"Intake Settings": {"json": SETTINGS}, "Prepare Drive File": prepared,
                                                            "Pick Year Folder": YEAR_FOLDER})
        self.assertTrue(ready["ok"], ready)
        ready = ready["output"][0]
        upload = ready["json"]["upload"]
        self.assertEqual("FOLDER_YEAR_2026", upload["folder_id"])
        put = {"json": {"statusCode": 200, "body": {"id": "DRIVEFILE1"}}}
        stored = {"id": "DRIVEFILE1", "name": upload["name"], "parents": [upload["folder_id"]],
                  "size": str(upload["size"]), "sha256Checksum": upload["sha256"], "trashed": False,
                  "properties": dict(upload["properties"])}
        refs = {"Ready To Upload": ready, "Upload File Bytes": put}
        ok = run_one("Verify Stored File", [{"json": {"statusCode": 200, "body": stored}}], refs)
        self.assertEqual({"stored": True, "route": "FILE", "review_reasons": [], "drive_file_id": "DRIVEFILE1",
                          "name": upload["name"]}, ok["output"][0]["json"])
        for change in ({"sha256Checksum": "0" * 64}, {"parents": ["OTHER"]}, {"size": "1"},
                       {"properties": {"simbaIntakeKey": INVOICE}}):
            with self.subTest(change=change):
                bad = run_one("Verify Stored File", [{"json": {"statusCode": 200, "body": dict(stored, **change)}}], refs)
                self.assertFalse(bad["ok"])
        failed_put = run_one("Verify Stored File", [{"json": {"statusCode": 404, "body": {}}}],
                             {"Ready To Upload": ready, "Upload File Bytes": {"json": {"statusCode": 500, "body": {}}}})
        self.assertFalse(failed_put["ok"])


class ReviewFolderTests(unittest.TestCase):
    """The review folder sits inside the parent folder and is found or created, so it can be deleted after review."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}

    def review_prepared(self) -> dict:
        decision = dict(decision_for(forwarded()), store=True, skip_reason=None, existing_copies=0)
        result = run_one("Prepare Drive File", [{"json": {"error": "403 Forbidden"}}],
                         {"Intake Settings": {"json": SETTINGS}, "Decide Whether To Store": {"json": decision}})
        self.assertTrue(result["ok"], result)
        return result["output"][0]

    def pick(self, files: list[dict], status: int = 200, incomplete: bool = False) -> dict:
        return run_one("Pick Review Folder",
                       [{"json": {"statusCode": status, "body": {"files": files, "incompleteSearch": incomplete}}}],
                       {"Intake Settings": {"json": SETTINGS}})

    def ready(self, prepared: dict, input_json: dict) -> dict:
        return run_one("Ready To Upload", [{"json": input_json}],
                       {"Intake Settings": {"json": SETTINGS}, "Prepare Drive File": prepared,
                        "Pick Year Folder": YEAR_FOLDER})

    @staticmethod
    def folder(folder_id: str, created: str, parent: str = "FOLDER_PARENT") -> dict:
        return {"id": folder_id, "name": "SIMBA Needs Review", "mimeType": "application/vnd.google-apps.folder",
                "parents": [parent], "trashed": False, "createdTime": created}

    def test_wiring_only_review_items_look_for_the_folder(self) -> None:
        connections = self.workflow["connections"]
        self.assertEqual("Is Review Upload", connections["Something To Store"]["main"][0][0]["node"])
        self.assertEqual("={{ $json.route === 'REVIEW' }}",
                         self.nodes["Is Review Upload"]["parameters"]["conditions"]["conditions"][0]["leftValue"])
        self.assertEqual(["Find Review Folder", "Plan Year Folder"],
                         [links[0]["node"] for links in connections["Is Review Upload"]["main"]])
        # A filed invoice never searches for or creates the review folder.
        filed_path = downstream(self.workflow, "Is Review Upload", 1)
        self.assertNotIn("Find Review Folder", filed_path)
        self.assertNotIn("Create Review Folder", filed_path)
        # Only the search's own "there is none" makes a folder; a search that did not run never does.
        self.assertEqual("={{ $json.review_folder_found === false }}",
                         self.nodes["Review Folder Missing"]["parameters"]["conditions"]["conditions"][0]["leftValue"])
        self.assertEqual(["Create Review Folder", "Ready To Upload"],
                         [links[0]["node"] for links in connections["Review Folder Missing"]["main"]])
        self.assertEqual("Ready To Upload", connections["Create Review Folder"]["main"][0][0]["node"])
        self.assertEqual("Start Drive Upload", connections["Ready To Upload"]["main"][0][0]["node"])
        for name in ("Find Review Folder", "Create Review Folder"):
            self.assertEqual(("continueErrorOutput", ["Note Stopped Email"]),
                             (self.nodes[name]["onError"], [link["node"] for link in connections[name]["main"][1]]), name)

    def test_search_and_create_requests(self) -> None:
        find = self.nodes["Find Review Folder"]["parameters"]
        query = {item["name"]: item["value"] for item in find["queryParameters"]["parameters"]}
        self.assertIn("in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false "
                      "and appProperties has { key='simbaReviewFolder' and value='1' }", query["q"])
        self.assertIn("$('Intake Settings').first().json.bills_parent_folder_id", query["q"])
        self.assertEqual(("createdTime", "false", "false", "user"),
                         (query["orderBy"], query["supportsAllDrives"], query["includeItemsFromAllDrives"], query["corpora"]))
        create = self.nodes["Create Review Folder"]["parameters"]
        self.assertEqual(("POST", "https://www.googleapis.com/drive/v3/files"), (create["method"], create["url"]))
        body = run_nodes([{"node": "Create Review Folder", "param": "jsonBody", "input": [{"json": {}}],
                           "refs": {"Intake Settings": {"json": SETTINGS}}}])[0]
        self.assertTrue(body["ok"], body)
        self.assertEqual({"name": "SIMBA Needs Review", "mimeType": "application/vnd.google-apps.folder",
                          "parents": ["FOLDER_PARENT"], "appProperties": {"simbaReviewFolder": "1"}},
                         json.loads(body["output"]))

    def test_pick_uses_the_oldest_of_ours(self) -> None:
        none = self.pick([])
        self.assertEqual({"review_folder_found": False, "review_folder_id": None}, none["output"][0]["json"])
        several = self.pick([self.folder("NEWER", "2026-10-21T00:00:00.000Z"), self.folder("OLDEST", "2026-10-01T00:00:00.000Z"),
                             self.folder("ELSEWHERE", "2026-01-01T00:00:00.000Z", parent="OTHER_FOLDER")])
        self.assertEqual({"review_folder_found": True, "review_folder_id": "OLDEST"}, several["output"][0]["json"])
        for bad in (self.pick([], status=403), self.pick([], incomplete=True)):
            self.assertFalse(bad["ok"])
            self.assertIn("review folder", bad["error"])

    def test_more_pages_without_a_match_never_creates_a_folder(self) -> None:
        paged = run_one("Pick Review Folder",
                        [{"json": {"statusCode": 200, "body": {"files": [], "nextPageToken": "NEXT"}}}],
                        {"Intake Settings": {"json": SETTINGS}})
        self.assertFalse(paged["ok"])
        self.assertIn("more than one page", paged["error"])
        # A match on the first page is the oldest (orderBy createdTime), so more pages don't matter then.
        found = run_one("Pick Review Folder",
                        [{"json": {"statusCode": 200, "body": {"files": [self.folder("OLDEST", "2026-10-01T00:00:00.000Z")],
                                                              "nextPageToken": "NEXT"}}}],
                        {"Intake Settings": {"json": SETTINGS}})
        self.assertEqual({"review_folder_found": True, "review_folder_id": "OLDEST"}, found["output"][0]["json"])

    def test_ready_puts_review_items_in_the_found_or_created_folder(self) -> None:
        prepared = self.review_prepared()
        found = self.ready(prepared, {"review_folder_found": True, "review_folder_id": "REVIEWFOLDER1"})
        self.assertEqual("REVIEWFOLDER1", found["output"][0]["json"]["upload"]["folder_id"])
        self.assertIn("file", found["output"][0]["binary"])
        created_body = {"id": "REVIEWFOLDER2", "name": "SIMBA Needs Review", "mimeType": "application/vnd.google-apps.folder",
                        "parents": ["FOLDER_PARENT"], "appProperties": {"simbaReviewFolder": "1"}}
        created = self.ready(prepared, {"statusCode": 200, "body": created_body})
        self.assertEqual("REVIEWFOLDER2", created["output"][0]["json"]["upload"]["folder_id"])
        for label, response in {
            "refused": {"statusCode": 403, "body": {"error": {"message": "insufficientFilePermissions"}}},
            "not a folder": {"statusCode": 200, "body": dict(created_body, mimeType="application/pdf")},
            "wrong parent": {"statusCode": 200, "body": dict(created_body, parents=["OTHER_FOLDER"])},
            "unmarked": {"statusCode": 200, "body": dict(created_body, appProperties={})},
        }.items():
            with self.subTest(label):
                failed = self.ready(prepared, response)
                self.assertFalse(failed["ok"])
                self.assertIn("could not create the SIMBA review folder", failed["error"])

    def test_filed_invoice_goes_to_the_folder_of_its_year(self) -> None:
        helper = PdfAndUploadTests()
        prepared = helper.prepare(decision_for(direct()), helper.pdf_item())
        result = self.ready(prepared, YEAR_FOLDER["json"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(("FILE", "FOLDER_YEAR_2026"), (result["output"][0]["json"]["route"],
                                                       result["output"][0]["json"]["upload"]["folder_id"]))


class LabelAndAlertTests(unittest.TestCase):
    DECISION = {"gmail_message_id": "18f0a1b2c3d4e5f6", "kind": "DIRECT_VERIFIED", "invoice_number": INVOICE,
                "issue_date": "2026-10-15"}

    def choose(self, item_json: dict, kind: str = "DIRECT_VERIFIED", invoice: str | None = INVOICE) -> dict:
        decision = dict(self.DECISION, kind=kind, invoice_number=invoice)
        result = run_one("Choose Label", [{"json": item_json}],
                         {"Intake Settings": {"json": SETTINGS}, "Read And Classify Invoice Email": {"json": decision}})
        self.assertTrue(result["ok"], result)
        return result["output"][0]["json"]

    def test_labels_and_archive_match_what_happened(self) -> None:
        filed, review = ["Automation/SIMBA"], ["Automation/SIMBA", "Automation/Needs review"]
        cases = {
            "filed and verified": ({"stored": True, "route": "FILE", "review_reasons": [], "drive_file_id": "DRIVEFILE1"},
                                   "DIRECT_VERIFIED", filed),
            "review copy stored": ({"stored": True, "route": "REVIEW", "review_reasons": ["PDF_ACCOUNT_NOT_OURS"],
                                    "drive_file_id": "DRIVEFILE2"}, "DIRECT_VERIFIED", review),
            "already filed by an earlier run": ({"route": "FILE", "store": False, "skip_reason": "ALREADY_FILED", "review_reasons": []},
                                                "DIRECT_VERIFIED", filed),
            "forward of an invoice already filed": ({"route": "REVIEW", "store": False, "already_filed": True, "skip_reason": "ALREADY_IN_DRIVE",
                                                     "review_reasons": ["FORWARDED_COPY"]}, "FORWARDED_COPY", filed),
            # A spoof quoting a filed invoice number must not get the reassuring label or be archived.
            "unverified email quoting a filed invoice": ({"route": "REVIEW", "store": False, "already_filed": True, "skip_reason": "ALREADY_IN_DRIVE",
                                                          "review_reasons": ["SENDER_NOT_VERIFIED"]}, "DIRECT_UNVERIFIED", review),
            "review copy already stored": ({"route": "REVIEW", "store": False, "already_filed": False, "skip_reason": "ALREADY_IN_DRIVE",
                                            "review_reasons": ["FORWARDED_COPY"]}, "FORWARDED_COPY", review),
            "filing fell back, review copy exists": ({"store": False, "skip_reason": "REVIEW_COPY_EXISTS", "route": "REVIEW",
                                                      "review_reasons": ["PDF_NOT_AVAILABLE"]}, "DIRECT_VERIFIED", review),
        }
        for label, (item_json, kind, expected) in cases.items():
            with self.subTest(label):
                chosen = self.choose(item_json, kind)
                self.assertEqual(expected, chosen["label_names"])
                is_filed = expected == filed
                self.assertEqual(("FILED" if is_filed else "REVIEW", is_filed, is_filed),
                                 (chosen["result"], chosen["archive"], chosen["alert"] is None))
                self.assertEqual(item_json.get("drive_file_id"), chosen["drive_file_id"])
        evaluated = run_nodes([{"node": name, "param": param, "input": [{"json": {}}],
                                "refs": {"Collect Label Ids": {"json": {"label_ids": ["Label_1", "Label_2"]}},
                                         "Read And Classify Invoice Email": {"json": self.DECISION}}}
                               for name, param in (("Label SIMBA Email", "labelIds"), ("Label SIMBA Email", "messageId"),
                                                   ("Archive SIMBA Email", "labelIds"), ("Archive SIMBA Email", "messageId"))])
        self.assertEqual([["Label_1", "Label_2"], "18f0a1b2c3d4e5f6", ["INBOX"], "18f0a1b2c3d4e5f6"],
                         [result["output"] for result in evaluated])

    def test_an_email_without_a_result_gets_no_label(self) -> None:
        # What a step hands on when n8n could not run it: its input, never a result of its own.
        decision = decision_for(direct())
        for item in (decision, dict(decision, store=True), {"route": "FILE", "store": False}, {"statusCode": 200, "body": {}}):
            result = run_one("Choose Label", [{"json": item}],
                             {"Intake Settings": {"json": SETTINGS}, "Read And Classify Invoice Email": {"json": decision}})
            self.assertFalse(result["ok"], item)
            self.assertIn("not labelled", result["error"])

    def test_review_alert_is_bounded_and_accepted_by_xb_ops_alert_email(self) -> None:
        chosen = self.choose({"stored": True, "route": "REVIEW", "review_reasons": ["NOT_SENT_TO_INTAKE", "PDF_NOT_AVAILABLE"],
                              "drive_file_id": "DRIVEFILE2"})
        self.assertEqual({"severity": "WARN", "key": "needs_review_5f6", "short": "needs_review", "lines": [
            "A SIMBA bill needs a person to check it.",
            "Reason: NOT_SENT_TO_INTAKE, PDF_NOT_AVAILABLE",
            "Invoice: ...345, month 2026-10",
            "Drive: review copy stored in the review folder",
            "Gmail: message ...5f6, labelled Automation/SIMBA and Automation/Needs review, left in the inbox.",
            'What to do: docs/simba_invoice_intake.md, "Needs review".',
        ]}, chosen["alert"])
        unknown = self.choose({"route": "REVIEW", "store": False, "skip_reason": "ALREADY_IN_DRIVE", "review_reasons": ["<b>x</b>"]},
                              "DIRECT_UNVERIFIED", None)
        self.assertIn("Reason: ALREADY_IN_DRIVE", unknown["alert"]["lines"])
        self.assertIn("Invoice: not found, month 2026-10", unknown["alert"]["lines"])
        self.assertIn("Drive: nothing new stored", unknown["alert"]["lines"])
        text = json.dumps([chosen["alert"], unknown["alert"]])
        for leaked in ("@", INVOICE, "18f0a1b2c3d4e5f6", "http", "<"):
            self.assertNotIn(leaked, text)
        # The request the workflow sends must pass XB Ops Alert Email's own closed validator unchanged.
        for alert in (chosen["alert"], unknown["alert"]):
            request = dict(alert, system=SYSTEM)
            out = run_one("Validate Alert Request", [{"json": request}], workflow=OPS_ALERT_WORKFLOW)
            self.assertTrue(out["ok"], out)
            self.assertEqual(dict(request, valid=True), out["output"][0]["json"])

    def match(self, labels: list[dict], names: list[str]) -> list[dict]:
        result = run_one("Match Label Names", [{"json": label} for label in labels],
                         {"Choose Label": {"json": {"label_names": names}}})
        self.assertTrue(result["ok"], result)
        return [item["json"] for item in result["output"]]

    def test_labels_are_found_by_name_or_created(self) -> None:
        names = ["Automation/SIMBA", "Automation/Needs review"]
        listed = [{"id": "INBOX", "name": "INBOX", "type": "system"}, {"id": "Label_7", "name": "automation/simba", "type": "user"},
                  {"id": "Label_8", "name": "Automation/Needs review", "type": "user"}]
        self.assertEqual([{"create": False, "labels_ok": True, "label_ids": ["Label_7", "Label_8"]}], self.match(listed, names))
        missing = self.match(listed[:2], names)
        self.assertEqual([{"create": True, "name": "Automation/Needs review", "found": {"Automation/SIMBA": "Label_7"}}], missing)
        both = self.match(listed[:1], names)
        self.assertEqual(["Automation/SIMBA", "Automation/Needs review"], [item["name"] for item in both])
        for label, labels, code in (
            ("list failed", [{"error": "Request failed with status code 403"}], "label_list_failed"),
            ("nothing listed", [], "label_list_failed"),
            ("two labels match", listed + [{"id": "Label_9", "name": "AUTOMATION/SIMBA", "type": "user"}], "label_name_unclear"),
            ("a system label", [{"id": "INBOX", "name": "Automation/SIMBA", "type": "system"}], "label_name_is_system"),
        ):
            with self.subTest(label):
                self.assertEqual([{"create": False, "labels_ok": False, "label_error": code}], self.match(labels, names))
        evaluated = run_nodes([{"node": "Create Gmail Label", "param": "name", "input": [{"json": missing[0]}]}])[0]
        self.assertEqual("Automation/Needs review", evaluated["output"])

    def collect(self, rows: list[dict], asked: list[dict], names: list[str]) -> dict:
        result = run_one("Collect Label Ids", [{"json": row} for row in rows],
                         {"Choose Label": {"json": {"label_names": names}},
                          "Match Label Names": [{"json": item} for item in asked]})
        self.assertTrue(result["ok"], result)
        self.assertEqual(1, len(result["output"]))
        return result["output"][0]["json"]

    def test_collect_label_ids_checks_every_create(self) -> None:
        names = ["Automation/SIMBA", "Automation/Needs review"]
        found = {"create": False, "labels_ok": True, "label_ids": ["Label_7", "Label_8"]}
        self.assertEqual(found, self.collect([found], [found], names))
        failed_list = {"create": False, "labels_ok": False, "label_error": "label_list_failed"}
        self.assertEqual(failed_list, self.collect([failed_list], [failed_list], names))
        asked = [{"create": True, "name": "Automation/Needs review", "found": {"Automation/SIMBA": "Label_7"}}]
        made = {"id": "Label_10", "name": "Automation/Needs review", "type": "user"}
        self.assertEqual({"labels_ok": True, "label_ids": ["Label_7", "Label_10"]}, self.collect([made], asked, names))
        for label, rows in (("create failed", [{"error": "Label name exists or conflicts"}]),
                            ("another name", [dict(made, name="Automation/Other")]),
                            ("no id", [dict(made, id="")]),
                            ("answers missing", [])):
            with self.subTest(label):
                self.assertEqual({"labels_ok": False, "label_error": "label_create_failed"},
                                 self.collect(rows or [{}], asked if rows else asked * 2, names))

    def test_gmail_failures_never_undo_filing_and_are_checked_against_gmails_answer(self) -> None:
        noted = run_one("Note Label Failure", [{"json": {"error": "Request failed with status code 403"}}])["output"][0]["json"]
        self.assertEqual({"label_failed": True, "archive_failed": False, "mailbox_code": "label_add_failed"}, noted)
        listed = run_one("Note Label Failure", [{"json": {"labels_ok": False, "label_error": "label_list_failed"}}])
        self.assertEqual("label_list_failed", listed["output"][0]["json"]["mailbox_code"])
        archive = run_one("Note Archive Failure", [{"json": {"error": "x"}}])["output"][0]["json"]
        self.assertEqual({"label_failed": False, "archive_failed": True, "mailbox_code": "archive_failed"}, archive)

        def done(answer: dict, archive_wanted: bool) -> dict:
            result = run_one("Mailbox Done", [{"json": answer}],
                             {"Choose Label": {"json": {"archive": archive_wanted}},
                              "Collect Label Ids": {"json": {"label_ids": ["Label_7", "Label_8"]}}})
            self.assertTrue(result["ok"], result)
            return result["output"][0]["json"]

        ok = {"label_failed": False, "archive_failed": False, "mailbox_code": ""}
        self.assertEqual(dict(ok, archived=True), done({"id": "m", "labelIds": ["Label_7", "Label_8", "UNREAD"]}, True))
        self.assertEqual(dict(ok, archived=False), done({"id": "m", "labelIds": ["INBOX", "Label_7", "Label_8"]}, False))
        self.assertEqual("label_not_confirmed", done({"id": "m", "labelIds": ["Label_7"]}, False)["mailbox_code"])
        self.assertEqual("label_not_confirmed", done({"id": "m"}, False)["mailbox_code"])
        self.assertEqual({"label_failed": False, "archive_failed": True, "archived": False, "mailbox_code": "archive_not_confirmed"},
                         done({"id": "m", "labelIds": ["INBOX", "Label_7", "Label_8"]}, True))
        self.assertEqual(dict(noted, archived=False), done(noted, True))
        self.assertEqual(dict(archive, archived=False), done(archive, True))

    def trial(self, choose: dict, mailbox: dict) -> dict:
        result = run_one("Build Trial Copy", [{"json": mailbox}], {"Choose Label": {"json": choose}, "Mailbox Done": {"json": mailbox}})
        self.assertTrue(result["ok"], result)
        return result["output"][0]["json"]

    def test_trial_copy_has_fixed_facts_only(self) -> None:
        chosen = self.choose({"stored": True, "route": "FILE", "review_reasons": [], "drive_file_id": "DRIVEFILE1"})
        mailbox = {"label_failed": False, "archive_failed": False, "archived": True, "mailbox_code": ""}
        request = self.trial(chosen, mailbox)
        # The shape is the INTAKE_TRIAL contract of XB Accounts Notice Email (lane G1-T, 8 Dec 2026).
        self.assertEqual({"kind": "INTAKE_TRIAL", "ref": "trial:simba-18f0a1b2c3d4e5f6", "short": "SIMBA FILED OCT 2026",
                          "lines": ["Source: SIMBA", "Result: FILED", "Month: OCT 2026", "Invoice number: ...345",
                                    "Drive file: https://drive.google.com/file/d/DRIVEFILE1/view",
                                    "Gmail message: ...5f6"]}, request)
        review = self.choose({"route": "REVIEW", "store": False, "skip_reason": "ALREADY_IN_DRIVE",
                              "review_reasons": ["FORWARDED_COPY"]}, "FORWARDED_COPY")
        failed = self.trial(review, {"label_failed": True, "archive_failed": False, "archived": False, "mailbox_code": "x"})
        self.assertEqual("SIMBA REVIEW OCT 2026", failed["short"])
        self.assertEqual("Drive file: none", failed["lines"][4])
        unknown = self.trial(dict(chosen, month="unknown", invoice_tail="not found", drive_file_id="short",
                                  gmail_message_id="18F0A1B2C3D4E5F6"), mailbox)
        self.assertEqual(("trial:simba-18f0a1b2c3d4e5f6", "SIMBA FILED month unknown"), (unknown["ref"], unknown["short"]))
        self.assertEqual(["Month: unknown", "Invoice number: none", "Drive file: none", "Gmail message: ...5f6"],
                         unknown["lines"][2:])
        for value in (request, failed, unknown):
            self.assertEqual(6, len(value["lines"]))
            self.assertNotIn(INVOICE, json.dumps(value))
            self.assertNotIn("@", json.dumps(value))

    def test_trial_copy_fits_xb_accounts_notice_email(self) -> None:
        # The real trial request passes XB Accounts Notice Email's closed INTAKE_TRIAL check unchanged. (It was also
        # run under TC_MISSING before INTAKE_TRIAL existed; email tables E4 removed that kind, which had no caller.)
        chosen = self.choose({"stored": True, "route": "FILE", "review_reasons": [], "drive_file_id": "DRIVEFILE1"})
        request = self.trial(chosen, {"label_failed": False, "archive_failed": False, "archived": True, "mailbox_code": ""})
        notice_code = next(n for n in json.loads(NOTICE_WORKFLOW.read_text(encoding="utf-8"))["nodes"]
                           if n["name"] == "Validate Notice Request")["parameters"]["jsCode"]
        settings = {"accounts_inbox": "accounts@example.com", "accounts_lead": "lead@example.com",
                    "director": "director@example.com", "live_kinds": "", "owner": "owner@example.com",
                    "buying_lead": "buying@example.com",
                    "sales_lead": "sales@example.com", "test_mode": True, "test_recipient": "ops@example.com"}
        self.assertIn("INTAKE_TRIAL:", notice_code)
        for kind in ["INTAKE_TRIAL"]:
            with self.subTest(kind=kind):
                out = run_one("Validate Notice Request", [], {"When Called By Another Workflow": {"json": dict(request, kind=kind)},
                                                             "Notice Settings": {"json": settings}}, workflow=NOTICE_WORKFLOW)
                self.assertTrue(out["ok"], out)
                self.assertIs(True, out["output"][0]["json"]["valid"], out["output"][0]["json"])
                self.assertEqual("ops@example.com", out["output"][0]["json"]["to"])

    def email_done(self, choose: dict, trial_answer: dict, alert_answer: dict | None = None, trial_copy: bool = True,
                   mailbox: dict | None = None) -> dict:
        refs = {"Intake Settings": {"json": dict(SETTINGS, trial_copy=trial_copy)}, "Choose Label": {"json": choose},
                "Mailbox Done": {"json": mailbox or {"label_failed": False, "archive_failed": False, "archived": True,
                                                     "mailbox_code": ""}}}
        if alert_answer is not None:
            refs["Send Review Alert"] = {"json": alert_answer}
        result = run_one("Email Done", [{"json": trial_answer}], refs)
        self.assertTrue(result["ok"], result)
        return result["output"][0]["json"]

    def test_email_done_reads_the_sub_workflow_answers(self) -> None:
        filed = {"result": "FILED", "alert": None, "gmail_message_id": "18f0a1b2c3d4e5f6"}
        review = {"result": "REVIEW", "alert": {"key": "needs_review_5f6"}, "gmail_message_id": "18f0a1b2c3d4e5f6"}
        clean = self.email_done(filed, {"outcome": "sent", "reason": ""})
        self.assertEqual({"gmail_message_id": "18f0a1b2c3d4e5f6", "result": "FILED", "archived": True, "label_failed": False,
                          "archive_failed": False, "mailbox_code": "", "alert_failed": False, "alert_code": "",
                          "trial_failed": False, "trial_code": ""}, clean)
        self.assertFalse(self.email_done(filed, {"outcome": "held", "reason": "NOTICE_DUPLICATE"})["trial_failed"])
        for answer in ({"outcome": "rejected", "reason": "NOTICE_KIND"}, {"outcome": "send_failed", "reason": "http_500"},
                       {"error": "Workflow does not exist"}, {"outcome": "held", "reason": "NOTICE_FLOOD"}):
            with self.subTest(answer=answer):
                self.assertTrue(self.email_done(filed, answer)["trial_failed"])
        self.assertEqual("rejected:NOTICE_KIND", self.email_done(filed, {"outcome": "rejected", "reason": "NOTICE_KIND"})["trial_code"])
        # trial_copy false: no trial copy was asked for, so its answer is never read.
        self.assertFalse(self.email_done(filed, {"anything": 1}, trial_copy=False)["trial_failed"])
        for answer, failed in (({"ok": True, "outcome": "sent", "code": ""}, False), ({"ok": True, "outcome": "folded", "code": ""}, False),
                               ({"ok": False, "outcome": "rejected", "code": "OPS_ALERT_SYSTEM"}, True),
                               ({"error": "Workflow does not exist"}, True)):
            with self.subTest(alert=answer):
                self.assertEqual(failed, self.email_done(review, {"outcome": "sent"}, answer)["alert_failed"])
        mailbox = {"label_failed": True, "archive_failed": False, "archived": False, "mailbox_code": "label_list_failed"}
        self.assertEqual((True, "label_list_failed"),
                         tuple(self.email_done(filed, {"outcome": "sent"}, mailbox=mailbox)[k] for k in ("label_failed", "mailbox_code")))

    def test_email_done_needs_the_label_result(self) -> None:
        # "Mailbox Done" could not run and handed Gmail's answer on: whether the labels are right is not known.
        result = run_one("Email Done", [{"json": {"outcome": "sent"}}], {
            "Intake Settings": {"json": SETTINGS}, "Mailbox Done": {"json": {"id": "18f0a1b2c3d4e5f6", "labelIds": ["INBOX"]}},
            "Choose Label": {"json": {"result": "FILED", "alert": None, "gmail_message_id": "18f0a1b2c3d4e5f6"}}})
        self.assertFalse(result["ok"])
        self.assertIn("not confirmed", result["error"])

    def test_gmail_alert_or_trial_failures_fail_the_run_at_the_end(self) -> None:
        handled = [{"json": {"gmail_message_id": "18f0a1b2c3d4e5f7", "label_failed": False, "archive_failed": False,
                             "alert_failed": False, "trial_failed": False}},
                   {"json": {"gmail_message_id": "18f0a1b2c3d4e000", "route": "IGNORE"}}]
        emails = {"Oldest Email First": [{"json": {"id": "18f0a1b2c3d4" + tail}} for tail in ("e5f7", "e000")]}
        new_email = {"Intake Settings": {"json": dict(SETTINGS, id="18f0a1b2c3d4e5f7")}, **emails}
        clean = run_one("Report Failures", handled, new_email)
        self.assertEqual({"emails_handled": 2, "label_failures": 0, "archive_failures": 0, "alert_failures": 0,
                          "trial_failures": 0}, clean["output"][0]["json"])
        bad = [{"json": {"gmail_message_id": "18f0a1b2c3d4e5f6", "label_failed": True}},
               {"json": {"gmail_message_id": "18f0a1b2c3d4eabc", "archive_failed": True, "trial_failed": True}},
               {"json": {"gmail_message_id": "18f0a1b2c3d4e999", "alert_failed": True}}]
        failed = run_one("Report Failures", handled + bad, new_email)
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["error"].startswith("SIMBA_AFTER_FILING_FAILED: label=1 archive=1 alert=1 trial=1 "
                                                   "gmail=...5f6,...abc,...999. The invoices are in Google Drive"), failed["error"])
        self.assertNotIn("18f0a1b2c3d4", failed["error"])
        # In the daily look the next morning labels and archives them again.
        daily = run_one("Report Failures", handled + bad, {"Intake Settings": {"json": SETTINGS}, **emails})
        self.assertIn("...999. SIMBA_NEXT_MORNING_TRIES_AGAIN. The invoices are in Google Drive", daily["error"])


class ErrorAlertWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.raw = ERROR_WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = json.loads(cls.raw)
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}

    def build(self, payload: dict) -> dict:
        result = run_one("Build Error Alert", [{"json": payload}], workflow=ERROR_WORKFLOW)
        self.assertTrue(result["ok"], result)
        return result["output"][0]["json"]

    def assert_accepted(self, alert: dict) -> None:
        request = dict(alert, system=SYSTEM)
        out = run_one("Validate Alert Request", [{"json": request}], workflow=OPS_ALERT_WORKFLOW)
        self.assertTrue(out["ok"], out)
        self.assertEqual(dict(request, valid=True), out["output"][0]["json"])

    def test_error_trigger_to_one_ops_alert_email(self) -> None:
        workflow = self.workflow
        self.assertEqual(("SIMBA Invoices - Error Alert", False, False, None, {}),
                         (workflow["name"], workflow["active"], workflow["settings"]["availableInMCP"],
                          workflow["staticData"], workflow["pinData"]))
        self.assertNotIn("errorWorkflow", workflow["settings"])
        self.assertEqual({"n8n-nodes-base.errorTrigger", "n8n-nodes-base.code", "n8n-nodes-base.executeWorkflow",
                          "n8n-nodes-base.stickyNote"}, {node["type"] for node in workflow["nodes"]})
        for node in workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
        self.assertEqual({"SIMBA Intake Failed": "Build Error Alert", "Build Error Alert": "Send Error Alert",
                          "Send Error Alert": "Check Alert Sent"},
                         {name: links["main"][0][0]["node"] for name, links in workflow["connections"].items()})
        send = self.nodes["Send Error Alert"]
        # A failed alert must fail this workflow visibly, never be swallowed.
        self.assertNotIn("onError", send)
        self.assertEqual(("REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "once", True),
                         (send["parameters"]["workflowId"]["value"], send["parameters"]["mode"],
                          send["parameters"]["options"]["waitForSubWorkflow"]))
        self.assertEqual({"system": SYSTEM, "severity": "={{ $json.severity }}", "key": "={{ $json.key }}",
                          "short": "={{ $json.short }}", "lines": "={{ $json.lines }}"},
                         send["parameters"]["workflowInputs"]["value"])
        self.assertTrue(all(ord(ch) < 128 for ch in self.raw))
        self.assertNotIn("telegram", self.raw.lower())

    def test_runbook_and_note_require_the_error_workflow_to_be_published(self) -> None:
        # n8n runs only the published version of an error workflow; an unpublished one sends no alert.
        runbook = (REPO_ROOT / "docs" / "simba_invoice_intake.md").read_text(encoding="utf-8")
        self.assertNotRegex(runbook, r"(?i)(does not|doesn't|need not|needn't)\s+(need\s+to\s+)?be\s+(active|published)")
        self.assertIn("**The error workflow must be published (active):**", runbook)
        setup = runbook[runbook.index("## Setup"):runbook.index("## Acceptance checks")]
        # Publish the error workflow first, select it in the main workflow's settings, then publish the main one.
        published = setup.index("publish `SIMBA Invoices - Error Alert` first (or together with the main workflow)")
        selected = setup.index("set **Error workflow** to `SIMBA Invoices - Error Alert`")
        self.assertLess(published, selected)
        self.assertLess(selected, setup.index("publish `SIMBA Invoices - Email To Drive`"))
        self.assertEqual(1, setup.count("set **Error workflow** to `SIMBA Invoices - Error Alert`, and publish"))
        self.assertIn("until one SIMBA-INV failure alert email arrives", setup)
        self.assertNotIn("Telegram", setup)
        note = self.nodes["Overview"]["parameters"]["content"]
        self.assertIn("Must be published (active)", note)

    def test_alert_carries_no_error_message_or_email_content(self) -> None:
        payload = {"execution": {"id": "1234", "url": "https://n8n.example.com/workflow/abc/executions/1234",
                                 "lastNodeExecuted": "Look For Existing Copy In Drive", "mode": "trigger",
                                 "error": {"name": "NodeApiError", "message": "Invoice " + INVOICE + " for someone@example.com"}},
                   "workflow": {"id": "abc", "name": "SIMBA Invoices - Email To Drive <b>"}}
        alert = self.build(payload)
        self.assertEqual(("ERROR", "run_stopped_look_for_existing_copy_in_drive_1234", "run_stopped"),
                         (alert["severity"], alert["key"], alert["short"]))
        self.assertEqual(["SIMBA invoice intake failed.", "Workflow: SIMBA Invoices - Email To Drive b",
                          "Stopped at: Look For Existing Copy In Drive", "Execution: 1234",
                          "Open: https://n8n.example.com/workflow/abc/executions/1234"], alert["lines"][:5])
        self.assertRegex(alert["lines"][5], r"^Time: \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} SGT$")
        text = json.dumps(alert)
        for leaked in (INVOICE, "someone@example.com", "NodeApiError", "<"):
            self.assertNotIn(leaked, text)
        self.assert_accepted(alert)
        bare = self.build({})
        self.assertEqual(["SIMBA invoice intake failed.", "Workflow: unknown", "Stopped at: unknown", "Execution: unknown"],
                         bare["lines"][:4])
        self.assertFalse(any(line.startswith("Open:") for line in bare["lines"]))
        self.assertEqual("run_stopped_unknown", bare["key"])
        self.assert_accepted(bare)
        # The longest names n8n could give still make a key the shared sender takes.
        long = self.build({"execution": {"id": "9-" * 40, "lastNodeExecuted": "Step " * 40}})
        self.assertTrue(long["key"].endswith("_" + "9" * 20), long["key"])
        self.assert_accepted(long)
        daily = self.build({"execution": {"id": "9", "lastNodeExecuted": "Check Mailbox Access"}})
        self.assertIn("The daily mailbox check could not read the intake mailbox: check its Gmail credential.", daily["lines"])
        self.assert_accepted(daily)

    def test_a_failure_after_filing_names_counts_and_gmail_endings_only(self) -> None:
        handled = [{"json": {"gmail_message_id": "18f0a1b2c3d4e5f6", "label_failed": True}},
                   {"json": {"gmail_message_id": "18f0a1b2c3d4eabc", "trial_failed": True}}]
        thrown = run_one("Report Failures", handled, {"Intake Settings": {"json": dict(SETTINGS, id="18f0a1b2c3d4e5f6")}, "Oldest Email First": []})["error"]
        alert = self.build({"execution": {"id": "77", "lastNodeExecuted": "Report Failures", "error": {"message": thrown}},
                            "workflow": {"name": "SIMBA Invoices - Email To Drive"}})
        self.assertEqual(("after_filing_failed_5f6_abc", "after_filing_failed"), (alert["key"], alert["short"]))
        self.assertEqual("SIMBA invoice intake: the invoices are in Google Drive, but a step after filing failed.", alert["lines"][0])
        self.assertIn("Failed after filing: label=1 archive=0 alert=0 trial=1; Gmail messages ...5f6,...abc.", alert["lines"])
        self.assert_accepted(alert)
        # Anything that only looks like the code, or carries more than the pattern allows, is not quoted.
        for message in ("SIMBA_AFTER_FILING_FAILED: label=1 archive=0 alert=0 trial=0 gmail=someone@example.com. x",
                        "x SIMBA_AFTER_FILING_FAILED: label=1 archive=0 alert=0 trial=0 gmail=...abc. x"):
            with self.subTest(message=message):
                other = self.build({"execution": {"lastNodeExecuted": "Report Failures", "error": {"message": message}}})
                self.assertEqual("run_stopped_report_failures", other["key"])
                self.assertNotIn("example.com", json.dumps(other))

    def report(self, handled: list[dict], new_email: bool, label_stayed: bool = False, missing: tuple[str, ...] = ()) -> dict:
        """The alert for a run whose emails ended as given: Report Failures' own error, through the error workflow."""
        refs = {"Intake Settings": {"json": dict(SETTINGS, **({"id": handled[0]["gmail_message_id"]} if new_email else {}))},
                "Oldest Email First": [{"json": {"id": one}} for one in
                                       (*(one["gmail_message_id"] for one in handled if "gmail_message_id" in one), *missing)]}
        if label_stayed:
            refs["Waiting Label Stayed On"] = {"json": {"waiting_label_stayed_on": True}}
        failed = run_one("Report Failures", [{"json": one} for one in handled], refs)
        self.assertFalse(failed["ok"])
        # n8n adds the line of the throw to the message.
        alert = self.build({"execution": {"id": "77", "lastNodeExecuted": "Report Failures", "error": {"message": failed["error"] + " [line 32]"}},
                            "workflow": {"name": "SIMBA Invoices - Email To Drive"}})
        self.assert_accepted(alert)
        self.assertNotIn("18f0a1b2c3d4", json.dumps(alert))
        return alert

    def test_stopped_emails_are_named_with_their_step(self) -> None:
        def stop(tail: str, step: str) -> dict:
            return {"gmail_message_id": "18f0a1b2c3d4e" + tail, "stopped": True, "stopped_at": step}
        one = self.report([stop("5f6", "Upload File Bytes"), {"route": "IGNORE"}], new_email=True)
        self.assertEqual(("run_stopped_upload_file_bytes_5f6", "run_stopped"), (one["key"], one["short"]))
        self.assertIn("Stopped at: Upload File Bytes", one["lines"])
        self.assertIn("Not handled: Gmail message ...5f6, stopped at Upload File Bytes.", one["lines"])
        self.assertIn("hand these emails in again", one["lines"][-1])
        daily = self.report([stop("5f6", "Upload File Bytes")], new_email=False)
        self.assertIn("the next morning tries them again by itself", daily["lines"][-1])
        self.assertEqual("run_stopped_upload_file_bytes", daily["key"])
        two = self.report([stop("5f6", "Fetch Full Email"), stop("abc", "Start Drive Upload"),
                           {"gmail_message_id": "18f0a1b2c3d4e777", "label_failed": True}], new_email=False, label_stayed=True)
        self.assertEqual("run_stopped_several_steps", two["key"])
        text = "\n".join(two["lines"])
        for words in ("...5f6, stopped at Fetch Full Email.", "...abc, stopped at Start Drive Upload.",
                      "Failed after filing: label=1 archive=0 alert=0 trial=0; Gmail messages ...777.",
                      "keep the waiting label, and the next morning does it by itself", "A waiting label could not be taken off"):
            self.assertIn(words, text)
        # A full mailbox of stopped emails still makes an alert the shared sender takes.
        many = self.report([stop("%03d" % number, "Look For Existing Copy In Drive") for number in range(100)], new_email=False)
        self.assertIn("And 90 more: see the execution.", many["lines"])
        # The longest key: ten new emails at the step with the longest name, labels missing too.
        longest = max((node["name"] for node in json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]), key=len)
        self.report([stop("%03d" % number, longest) for number in range(10)], new_email=True)

    def test_an_email_that_did_not_come_back_is_named(self) -> None:
        alert = self.report([{"gmail_message_id": "18F0A1B2C3D4E5F6"}, {"route": "FILE"}], new_email=False,
                            missing=("18f0a1b2c3d4eabc",))
        self.assertEqual("run_stopped_an_unknown_step", alert["key"])
        self.assertEqual(["Not handled: Gmail message ...abc, stopped at an unknown step."],
                         [line for line in alert["lines"] if line.startswith("Not handled")])

    def test_a_waiting_label_that_stayed_on_is_its_own_alert(self) -> None:
        alert = self.report([{"gmail_message_id": "18f0a1b2c3d4e5f6"}], new_email=False, label_stayed=True)
        self.assertEqual(("waiting_label_stayed", "waiting_label_stayed"), (alert["key"], alert["short"]))
        self.assertIn("The next morning takes it off by itself", alert["lines"][-1])

    def test_text_that_only_looks_like_a_report_is_never_quoted(self) -> None:
        for message in ("SIMBA_EMAILS_STOPPED: 1: ...5f6 at someone@example.com. x",
                        "x SIMBA_EMAILS_STOPPED: 1: ...5f6 at Fetch Full Email. x",
                        "SIMBA_EMAILS_STOPPED: 1: 18f0a1b2c3d4e5f6 at Fetch Full Email. x",
                        "SIMBA_EMAILS_STOPPED: 1: ...5f6 at Fetch Full Email; see https://example.com. x"):
            with self.subTest(message=message):
                other = self.build({"execution": {"lastNodeExecuted": "Report Failures", "error": {"message": message}}})
                self.assertEqual("run_stopped_report_failures", other["key"])
                self.assertNotIn("example.com", json.dumps(other))

    def test_a_lost_alert_fails_the_error_workflow(self) -> None:
        for answer in ({"ok": True, "outcome": "sent", "code": ""}, {"ok": True, "outcome": "folded", "code": ""}):
            self.assertTrue(run_one("Check Alert Sent", [{"json": answer}], workflow=ERROR_WORKFLOW)["ok"])
        for answer in ({"ok": False, "outcome": "rejected", "code": "OPS_ALERT_LINES"}, {"ok": False, "outcome": "send_failed",
                                                                                         "code": "http_500"}, {}):
            with self.subTest(answer=answer):
                result = run_one("Check Alert Sent", [{"json": answer}], workflow=ERROR_WORKFLOW)
                self.assertFalse(result["ok"])
                self.assertIn("SIMBA-INV alert email was not sent", result["error"])


class CiTriggerTests(unittest.TestCase):
    """#316 G2 L1: the offline validator job reads the repo-root n8n-workflow-policy.json, so a pull
    request that changes only that file must run this workflow (a narrowed or invalid policy would
    otherwise go green here and turn main red later). Files only."""

    def test_the_policy_file_and_the_validator_trigger_the_job(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "simba-invoice-intake-tests.yml").read_text(encoding="utf-8")
        paths = text.split("\non:\n", 1)[1].split("\n  workflow_dispatch:", 1)[0]
        listed = re.findall(r'^      - "([^"]+)"$', paths, re.MULTILINE)
        for path in ("n8n-workflow-policy.json", "n8n-workflows/scripts/validate-n8n-workflows.cjs"):
            self.assertEqual(listed.count(path), 1, path)
        self.assertIn("run: node n8n-workflows/scripts/validate-n8n-workflows.cjs", text)


if __name__ == "__main__":
    unittest.main()
