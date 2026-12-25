"""Offline contracts for the inactive Town Council notice intake export (#117 slice A1).

Node executes the committed Code-node JavaScript (and the two built expressions) against synthetic Gmail API
messages, attachment answers and mocked Google Drive answers. Every address, file name, reference and id
below is invented. Nothing imports, activates or executes an n8n workflow, and nothing contacts Gmail,
Google Drive or the Town Council.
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


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.n8n_code_runtime import RUNNER_JS  # noqa: E402

WORKFLOW = REPO_ROOT / "n8n-workflows" / "town_council_notice_intake.workflow.json"
OPS_ALERT = REPO_ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
RUNBOOK = REPO_ROOT / "docs" / "town_council_notice_intake.md"
CI_FILE = REPO_ROOT / ".github" / "workflows" / "town-council-notice-intake-tests.yml"

ALLOWED_TYPES = {
    "n8n-nodes-base.gmailTrigger", "n8n-nodes-base.set", "n8n-nodes-base.splitInBatches", "n8n-nodes-base.noOp",
    "n8n-nodes-base.httpRequest", "n8n-nodes-base.code", "n8n-nodes-base.if", "n8n-nodes-base.crypto",
    "n8n-nodes-base.executeWorkflow", "n8n-nodes-base.stopAndError", "n8n-nodes-base.stickyNote",
    "n8n-nodes-base.scheduleTrigger", "n8n-nodes-base.manualTrigger", "n8n-nodes-base.gmail",
}
LOOP = "One Email At A Time"
CLASSIFY = "Read And Classify Notice Email"
TURN = "Turn Attachment Into File"
KEEP = "Keep PDF With Fingerprint"
CHECK = "Check Notice PDF"
READY = "Ready For Duplicate Check"
SEARCH = "Look For Existing Copy In Drive"
DECIDE = "Decide Whether To Store"
PREPARE = "Prepare Drive File"
ATTACH = "Attach File For Upload"
VERIFY = "Verify Stored File"
FAILURE = "Build Failure Alert"
SEND = "Send Failure Alert"
STOP = "End Run As Failed"
MONTHLY = "Every Month On The 18th"
PLAN = "Plan Monthly Notice Check"
MONTH_SEARCH = "Look For This Month's Notice In Drive"
MONTH_CHECK = "Check Monthly Notice Search"
PLAN_LABELS = "Plan Gmail Labels"
REPORT_AFTER = "Report Problems After Filing"
CODE_NODES = (CLASSIFY, TURN, KEEP, CHECK, DECIDE, PREPARE, ATTACH, VERIFY, PLAN, MONTH_CHECK, PLAN_LABELS,
              "Plan Year Folder", "Pick Year Folder", "Build Waiting Alert", "Check Waiting Alert Sent",
              "Find Waiting Label", "Find Emails No Longer Waiting", "Oldest Email First")
# These serve the whole run, so their failure stops it at once. Every other step handles one email: its failure is
# noted and the next email is handled.
RUN_LEVEL = (PLAN, MONTH_CHECK, "Find Waiting Label", "Oldest Email First")
STOPPED = "Note Stopped Email"
# The year folder steps: tests/test_intake_year_folders.py.
YEAR_DRIVE_HTTP = {"Open Parent Folder": "GET", "Look For Year Folder": "GET"}
YEAR_GMAIL_HTTP = {"Make Waiting Label": "POST", "Read Labels For Waiting Bill": "GET", "Put On Waiting Label": "POST",
                   "List Labels For Daily Look": "GET", "Take Off Waiting Label": "POST"}
# Gmail labels and the trial copy after filing (#117 G1-T): tests/test_intake_after_filing_chain.py.
AFTER_FILING_HTTP = {"List Mailbox Labels": "GET", "Create Gmail Label": "POST", "Label And Archive Email": "POST"}
# 18 Dec 2026 09:00 SGT, when the monthly check runs.
CHECK_DAY_MS = 1797555600000
MONTH_QUERY = ("(properties has { key='tcStatus' and value='FILED' } or properties has { key='tcStatus' and "
               "value='REVIEW' }) and createdTime >= '2026-11-30T16:00:00' and trashed = false")

TC_SENDER = "notices@towncouncil.example.com"
FORWARDER = "frontdesk@example.com"
SETTINGS = {
    "tc_sender": TC_SENDER,
    "forwarder_addresses": f"{FORWARDER};\nstaff@example.com",
    "bills_parent_folder_id": "FOLDER_PARENT",
    "year_folder_path": "{YYYY}/Bills",
    "review_folder_id": "FOLDER_REVIEW",
    "gmail_label": "Automation/Town Council",
    "review_label": "Automation/Needs review",
    "waiting_label": "Automation/Town Council/Waiting for year folder",
    "trial_copy": True,
}
# Committed go-live values: not private (#117 G1-T).
COMMITTED = {"gmail_label": "Automation/Town Council", "review_label": "Automation/Needs review",
             "waiting_label": "Automation/Town Council/Waiting for year folder", "trial_copy": True}
# What "Pick Year Folder" answers once the folder of the notice's year is found.
YEAR_FOLDER = {"json": {"folder_ready": True, "folder_id": "FOLDER_YEAR_2026", "year": "2026"}}
PLACEHOLDERS = {
    "tc_sender": "REPLACE_WITH_TC_SENDER",
    "forwarder_addresses": "REPLACE_WITH_FORWARDER_ADDRESSES",
    "bills_parent_folder_id": "REPLACE_WITH_BILLS_PARENT_FOLDER_ID",
    "year_folder_path": "REPLACE_WITH_YEAR_FOLDER_PATH",
    "review_folder_id": "REPLACE_WITH_TC_REVIEW_FOLDER_ID",
}
SUBJECT = "Monthly E Notice from Tanjong Pagar Town Council"
PDF_NAME = "TPTS0000000000X.pdf"
GMAIL_ID = "18f0a1b2c3d4e5f6"
# 10 Nov 2026 12:16 SGT.
INTERNAL_DATE = "1794284160000"
CANARY = "CANARY-BODY-0001-XYZ"
TC_AUTH = ("mx.google.com;\r\n       dkim=pass header.i=@towncouncil.example.com header.s=s1 header.b=AbC1;\r\n"
           "       spf=pass (google.com: domain of bounce@towncouncil.example.com designates 192.0.2.1 as permitted"
           " sender) smtp.mailfrom=bounce@towncouncil.example.com;\r\n"
           "       dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=towncouncil.example.com")
FWD_AUTH = ("mx.google.com;\r\n       dkim=pass header.i=@example.com header.s=s1;\r\n"
            "       spf=pass smtp.mailfrom=frontdesk@example.com;\r\n       dmarc=pass (p=QUARANTINE) header.from=example.com")
PDF_BYTES = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj << /Encrypt 2 0 R >> endobj\n" + b"0" * 2048 + b"\ntrailer << >>\n%%EOF\n"
MIB = 1024 * 1024

HARNESS = RUNNER_JS + r"""
const fs = require('fs');
const [casesPath] = process.argv.slice(2);
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const workflows = {};
const load = (path) => (workflows[path] = workflows[path] || JSON.parse(fs.readFileSync(path, 'utf8')));
(async () => {
  const results = [];
  for (const testCase of cases) {
    const wf = load(testCase.workflow);
    const node = wf.nodes.find((n) => n.name === testCase.node);
    const refs = testCase.refs || {};
    const lookup = (name) => {
      // As in n8n: asking whether a step ran is always fine, reading one that did not run is an error.
      const read = () => {
        if (!(name in refs)) throw new Error('node not executed: ' + name);
        return refs[name];
      };
      return { first: () => [read()].flat()[0], all: () => [read()].flat(), isExecuted: name in refs };
    };
    const input = testCase.input || [];
    const realNow = Date.now;
    if (testCase.now_ms) Date.now = () => testCase.now_ms;
    try {
      let output;
      if (testCase.expression) {
        // An n8n expression field: "={{ <js> }}" evaluated with $json bound to the first input item.
        const text = testCase.expression.split('.').reduce((value, key) => value[key], node.parameters);
        const body = text.replace(/^=\{\{/, '').replace(/\}\}$/, '');
        output = new Function('$json', 'return (' + body + ');')(input[0].json);
      } else {
        const context = { helpers: { getBinaryDataBuffer: async (index, key) => Buffer.from(input[index].binary[key].data, 'base64') } };
        output = await runCodeStep(node.parameters.jsCode, { $input: { all: () => input, first: () => input[0] }, $: lookup, $execution: { id: '1' }, ...context },
          { now: testCase.now_ms });
      }
      results.push({ ok: true, output });
    } catch (error) {
      results.push({ ok: false, error: String(error && error.message || error) });
    } finally {
      Date.now = realNow;
    }
  }
  process.stdout.write(JSON.stringify(results));
})();
"""


def run_cases(cases: list[dict]) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        raise unittest.SkipTest("Node is required to execute the committed Code-node JavaScript")
    with tempfile.TemporaryDirectory() as temp:
        script = Path(temp) / "harness.js"
        script.write_text(HARNESS, encoding="utf-8")
        cases_path = Path(temp) / "cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        completed = subprocess.run([node, str(script), str(cases_path)], capture_output=True, text=True,
                                   timeout=120, check=False)
    if completed.returncode != 0:
        raise AssertionError(completed.stderr[-2000:])
    return json.loads(completed.stdout)


def run_one(node: str, input_items: list[dict], refs: dict | None = None, workflow: Path = WORKFLOW,
            now_ms: int | None = None) -> dict:
    case = {"workflow": str(workflow), "node": node, "input": input_items, "refs": refs or {}}
    if now_ms is not None:
        case["now_ms"] = now_ms
    return run_cases([case])[0]


def run_ok(node: str, input_items: list[dict], refs: dict | None = None) -> dict:
    result = run_one(node, input_items, refs)
    assert result["ok"], result
    return result["output"][0]


def expression(node: str, field: str, json_item: dict):
    result = run_cases([{"workflow": str(WORKFLOW), "node": node, "expression": field, "input": [{"json": json_item}]}])[0]
    assert result["ok"], result
    return result["output"]


def b64url(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def notice_text(month: str = "Nov 2026") -> str:
    return ("Dear Sir/Madam,\n"
            f"We attached the Tax Invoice for the month of {month} for your Service & Conservancy Charges (S&CC)"
            " of the HDB premises.\nYou must use a password to open it; it is emailed to you separately.\n"
            f"{CANARY}\n")


def attachment_part(name: str = PDF_NAME, mime: str = "application/pdf", size: int = len(PDF_BYTES),
                    attachment_id: str = "ANGjdJ8SYNTHETIC0") -> dict:
    return {"partId": "2", "mimeType": mime, "filename": name,
            "headers": [{"name": "Content-Disposition", "value": f'attachment; filename="{name}"'}],
            "body": {"size": size, "attachmentId": attachment_id}}


def inline_logo() -> dict:
    return {"partId": "3", "mimeType": "image/png", "filename": "image001.png",
            "headers": [{"name": "Content-ID", "value": "<image001.png@01DB0000.00000000>"},
                        {"name": "Content-Disposition", "value": 'inline; filename="image001.png"'}],
            "body": {"size": 4000, "attachmentId": "ANGjdJ8LOGO"}}


def message(headers: list[tuple[str, str]], plain: str | None = None, html: str | None = None,
            attachments: tuple[dict, ...] = (), message_id: str = GMAIL_ID) -> dict:
    parts = []
    if plain is not None:
        parts.append({"partId": "0", "mimeType": "text/plain", "filename": "", "headers": [],
                      "body": {"size": len(plain), "data": b64url(plain)}})
    if html is not None:
        parts.append({"partId": "1", "mimeType": "text/html", "filename": "", "headers": [],
                      "body": {"size": len(html), "data": b64url(html)}})
    parts.extend(attachments)
    return {"id": message_id, "threadId": message_id, "internalDate": INTERNAL_DATE, "payload": {
        "mimeType": "multipart/mixed", "filename": "", "body": {"size": 0}, "parts": parts,
        "headers": [{"name": name, "value": value} for name, value in headers]}}


def direct(auth: str | list[str] = TC_AUTH, sender: str = f"Tanjong Pagar Town Council <{TC_SENDER}>",
           subject: str = SUBJECT, month: str = "Nov 2026", attachments: tuple[dict, ...] | None = None,
           extra: list[tuple[str, str]] | None = None) -> dict:
    auths = auth if isinstance(auth, list) else [auth]
    headers = [("Delivered-To", "intake@example.com")]
    headers += [("Authentication-Results", value) for value in auths]
    headers += [("From", sender), ("To", "info@example.com"), ("Subject", subject),
                ("Message-ID", "<synthetic-0001@towncouncil.example.com>")]
    headers += extra or []
    return message(headers, plain=notice_text(month), html="<p>" + notice_text(month).replace("\n", "<br>") + "</p>",
                   attachments=(attachment_part(),) if attachments is None else attachments)


def forward(sender: str = f"Front Desk <{FORWARDER}>", auth: str = FWD_AUTH, prefix: str = "FW:",
            attachments: tuple[dict, ...] | None = None, month: str = "Nov 2026") -> dict:
    plain = ("Please file.\n\nFrom: Tanjong Pagar Town Council <" + TC_SENDER + ">\nSent: Monday\n"
             "Subject: " + SUBJECT + "\n\n" + notice_text(month))
    return message([("Authentication-Results", auth), ("From", sender), ("To", "intake@example.com"),
                    ("Subject", prefix + " " + SUBJECT), ("Message-ID", "<fwd-0001@example.com>")],
                   plain=plain, attachments=(attachment_part(), inline_logo()) if attachments is None else attachments)


def with_message_id(msg: dict, value: str) -> dict:
    headers = msg["payload"]["headers"]
    for header in headers:
        if header["name"] == "Message-ID":
            header["value"] = value
    return msg


def classify(msg: dict, settings: dict | None = None) -> dict:
    return run_one(CLASSIFY, [{"json": msg}], {"Intake Settings": {"json": settings or SETTINGS}})


def decision_for(msg: dict, settings: dict | None = None) -> dict:
    result = classify(msg, settings)
    assert result["ok"], result
    return result["output"][0]["json"]


def gmail_attachment(data: bytes, status: int = 200) -> dict:
    return {"json": {"statusCode": status, "body": {"size": len(data), "data": b64url(data)}, "headers": {}}}


def file_item(decision: dict, data: bytes = PDF_BYTES) -> dict:
    """Turn Attachment Into File, then the Crypto node (simulated: it only adds the SHA-256 field)."""
    turned = run_ok(TURN, [gmail_attachment(data)], {CLASSIFY: {"json": decision}})
    turned["json"] = dict(turned["json"], pdf_sha256=hashlib.sha256(data).hexdigest())
    return turned


def checked(decision: dict, data: bytes = PDF_BYTES) -> dict:
    return run_ok(CHECK, [file_item(decision, data)], {CLASSIFY: {"json": decision}})


def drive_search(files: list[dict], status: int = 200, incomplete: bool = False, next_page: bool = False) -> dict:
    body = {"files": files, "incompleteSearch": incomplete}
    if next_page:
        body["nextPageToken"] = "NEXT"
    return {"json": {"statusCode": status, "body": body, "headers": {}}}


def existing(key: str, status: str = "FILED", month: str | None = "2026-11", checksum: str = "a" * 64) -> dict:
    """A file in Drive. A filed PDF has its fingerprint; `checksum` is what Google says about the file as it is now."""
    properties = {"tcNoticeKey": key, "tcStatus": status}
    if month:
        properties["tcMonth"] = month
    if status == "FILED":
        properties["tcSha256"] = "a" * 64
    return {"id": "FILE1", "name": "x", "trashed": False, "properties": properties, "sha256Checksum": checksum}


def decide(ready: dict, search: dict) -> dict:
    return run_one(DECIDE, [search], {READY: ready})


def prepare(ready: dict, decided: dict) -> dict:
    return run_ok(PREPARE, [{"json": decided}], {"Intake Settings": {"json": SETTINGS}, READY: ready,
                                                 DECIDE: {"json": decided}, "Pick Year Folder": YEAR_FOLDER})


def pipeline(msg: dict, data: bytes = PDF_BYTES, files: list[dict] | None = None) -> dict:
    """The main path end to end, node by node, with Gmail and Drive answers mocked."""
    decision = decision_for(msg)
    if decision["route"] == "IGNORE":
        return {"route": "IGNORE"}
    ready = checked(decision, data) if decision["route"] == "FILE" else {"json": decision}
    decided_result = decide(ready, drive_search(files or []))
    assert decided_result["ok"], decided_result
    decided = decided_result["output"][0]["json"]
    if not decided["store"]:
        return {"route": decided["route"], "store": False, "skip_reason": decided["skip_reason"]}
    return prepare(ready, decided)


def failure_alert(error) -> dict:
    return run_ok(FAILURE, [{"json": {"error": error}}])["json"]["alert"]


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
        cls.connections = cls.workflow["connections"]

    def target(self, source: str, output: int = 0) -> list[str]:
        return [link["node"] for link in self.connections[source]["main"][output]]

    def test_inactive_mcp_disabled_and_free_of_bindings(self) -> None:
        workflow = self.workflow
        self.assertIs(False, workflow["active"])
        self.assertIs(False, workflow["settings"]["availableInMCP"])
        self.assertIsNone(workflow["staticData"])
        self.assertEqual({}, workflow["pinData"])
        # Failed runs are kept for repair; successful runs keep no email data.
        self.assertEqual(("none", "all", False), (workflow["settings"]["saveDataSuccessExecution"],
                                                 workflow["settings"]["saveDataErrorExecution"],
                                                 workflow["settings"]["saveManualExecutions"]))
        self.assertEqual("Asia/Singapore", workflow["settings"]["timezone"])
        self.assertNotIn("errorWorkflow", workflow["settings"])
        for node in workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
            self.assertIn(node["type"], ALLOWED_TYPES, node["name"])

    def test_export_carries_no_private_values(self) -> None:
        lowered = self.raw.lower()
        # The real sender's domain and the real password rule (its prefix and the reference number) stay private.
        for forbidden in ("x-boundaries", "secura", "tptc", "reference number"):
            self.assertNotIn(forbidden, lowered)
        self.assertEqual(set(), set(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", self.raw)))
        settings = self.nodes["Intake Settings"]["parameters"]["assignments"]["assignments"]
        self.assertEqual(dict(PLACEHOLDERS, **COMMITTED), {item["name"]: item["value"] for item in settings})
        self.assertEqual("REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
                         self.nodes[SEND]["parameters"]["workflowId"]["value"])
        self.assertEqual("REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID",
                         self.nodes["Send Trial Copy"]["parameters"]["workflowId"]["value"])
        self.assertTrue(all(ord(ch) < 128 for ch in self.raw))

    def test_trigger_polls_for_notices_with_attachments_only(self) -> None:
        trigger = self.nodes["Watch Mailbox For Town Council Notices"]
        self.assertEqual("n8n-nodes-base.gmailTrigger", trigger["type"])
        # v1.4 is what n8n 3.0 runs every older Gmail Trigger as (#332 slice C); it caps each poll at maxResults.
        self.assertEqual(1.4, trigger["typeVersion"])
        self.assertEqual(10, trigger["parameters"]["maxResults"])
        self.assertIs(True, trigger["parameters"]["simple"])
        self.assertEqual([{"mode": "everyMinute"}], trigger["parameters"]["pollTimes"]["item"])
        self.assertEqual({"q": 'subject:"' + SUBJECT + '" has:attachment'}, trigger["parameters"]["filters"])
        self.assertEqual(["Intake Settings"], self.target("Watch Mailbox For Town Council Notices"))

    def test_http_nodes_are_bounded_and_my_drive_only(self) -> None:
        http = {name: node for name, node in self.nodes.items() if node["type"] == "n8n-nodes-base.httpRequest"}
        self.assertEqual({"Fetch Full Email", "Fetch Notice Attachment", SEARCH, "Start Drive Upload",
                          "Upload File Bytes", "Read Back Stored File", MONTH_SEARCH}
                         | set(AFTER_FILING_HTTP) | set(YEAR_DRIVE_HTTP) | set(YEAR_GMAIL_HTTP), set(http))
        for name, node in http.items():
            params = node["parameters"]
            self.assertIs(False, params["options"]["redirect"]["redirect"]["followRedirects"], name)
            self.assertGreater(params["options"]["timeout"], 0, name)
            self.assertEqual("predefinedCredentialType", params["authentication"], name)
            # A transport failure must reach a checker node, never end the run silently. Create Gmail Label
            # passes its failure on as an item: Collect Created Labels checks it. Make Waiting Label may fail (the
            # label exists already): the next step reads the label either way.
            self.assertEqual("continueRegularOutput" if name in ("Create Gmail Label", "Make Waiting Label") else "continueErrorOutput",
                             node["onError"], name)
            for item in params.get("queryParameters", {}).get("parameters", []):
                if item["name"] in ("supportsAllDrives", "includeItemsFromAllDrives"):
                    self.assertEqual("false", item["value"], name)
        self.assertEqual({"Start Drive Upload": "POST", "Upload File Bytes": "PUT", "Create Gmail Label": "POST",
                          "Label And Archive Email": "POST", "Make Waiting Label": "POST",
                          "Put On Waiting Label": "POST", "Take Off Waiting Label": "POST"},
                         {name: node["parameters"]["method"] for name, node in http.items()
                          if node["parameters"]["method"] != "GET"})
        for name in ("Fetch Full Email", "Fetch Notice Attachment", *AFTER_FILING_HTTP, *YEAR_GMAIL_HTTP):
            self.assertEqual("gmailOAuth2", http[name]["parameters"]["nodeCredentialType"], name)
        for name in (SEARCH, "Start Drive Upload", "Upload File Bytes", "Read Back Stored File", MONTH_SEARCH, *YEAR_DRIVE_HTTP):
            self.assertEqual("googleDriveOAuth2Api", http[name]["parameters"]["nodeCredentialType"], name)
        for name in ("Start Drive Upload", "Upload File Bytes", "Create Gmail Label"):
            self.assertIs(False, http[name]["retryOnFail"], name)

    def test_read_back_asks_for_every_checked_field(self) -> None:
        fields = next(item["value"] for item in
                      self.nodes["Read Back Stored File"]["parameters"]["queryParameters"]["parameters"]
                      if item["name"] == "fields")
        self.assertEqual("id,name,parents,size,sha256Checksum,description,properties,trashed", fields)

    def test_built_urls_and_drive_query(self) -> None:
        url = expression("Fetch Notice Attachment", "url", {"gmail_message_id": GMAIL_ID, "attachment_id": "A/B+C"})
        self.assertEqual("https://gmail.googleapis.com/gmail/v1/users/me/messages/" + GMAIL_ID
                         + "/attachments/A%2FB%2BC", url)
        query = next(item for item in self.nodes[SEARCH]["parameters"]["queryParameters"]["parameters"]
                     if item["name"] == "q")
        file_q = expression(SEARCH, "queryParameters.parameters.0.value",
                            {"route": "FILE", "notice_key": "2026-11-0123456789abcdef", "month": "2026-11"})
        self.assertEqual("q", self.nodes[SEARCH]["parameters"]["queryParameters"]["parameters"][0]["name"])
        self.assertTrue(query["value"].startswith("={{"))
        self.assertEqual("(properties has { key='tcNoticeKey' and value='2026-11-0123456789abcdef' } or "
                         "properties has { key='tcMonth' and value='2026-11' }) and trashed = false", file_q)
        review_q = expression(SEARCH, "queryParameters.parameters.0.value",
                              {"route": "REVIEW", "notice_key": "review-" + GMAIL_ID, "month": None})
        self.assertEqual("(properties has { key='tcNoticeKey' and value='review-" + GMAIL_ID + "' }) and trashed = false",
                         review_q)

    def test_main_path_wiring(self) -> None:
        self.assertEqual(["New Email Or Daily Look"], self.target("Intake Settings"))
        self.assertEqual(["Oldest Email First"], self.target("New Email Or Daily Look", 0))
        self.assertEqual([LOOP], self.target("Oldest Email First", 0))
        self.assertEqual([REPORT_AFTER, "Find Emails No Longer Waiting"], self.target(LOOP, 0))
        self.assertEqual(["Fetch Full Email"], self.target(LOOP, 1))
        self.assertEqual(["Is Town Council Notice"], self.target(CLASSIFY))
        self.assertEqual(["Needs PDF Download"], self.target("Is Town Council Notice", 0))
        self.assertEqual([LOOP], self.target("Is Town Council Notice", 1))
        self.assertEqual(["Fetch Notice Attachment"], self.target("Needs PDF Download", 0))
        self.assertEqual([READY], self.target("Needs PDF Download", 1))
        self.assertEqual(["Fingerprint PDF"], self.target(TURN))
        # The Crypto step leaves the PDF behind (tests/test_n8n_code_step_runtime.py), so it is put back first.
        self.assertEqual([KEEP], self.target("Fingerprint PDF", 0))
        self.assertEqual([CHECK], self.target(KEEP, 0))
        self.assertEqual([READY], self.target(CHECK))
        self.assertEqual([SEARCH], self.target(READY))
        self.assertEqual(["Needs Storing"], self.target(DECIDE))
        self.assertEqual(["Goes To A Year Folder"], self.target("Needs Storing", 0))
        self.assertEqual(["Plan Year Folder"], self.target("Goes To A Year Folder", 0))
        self.assertEqual([PREPARE], self.target("Goes To A Year Folder", 1))
        self.assertEqual([PREPARE], self.target("Year Folder Ready", 0))
        # A notice that is in Drive already still gets its labels: an earlier run may not have got that far.
        self.assertEqual([PLAN_LABELS], self.target("Needs Storing", 1))
        self.assertEqual(["Start Drive Upload"], self.target(PREPARE))
        self.assertEqual(["Upload File Bytes"], self.target(ATTACH))
        self.assertEqual(["Read Back Stored File"], self.target("Upload File Bytes", 0))
        self.assertEqual([VERIFY], self.target("Read Back Stored File", 0))
        # A stored and read-back file goes on to its Gmail labels and trial copy, then back to the loop.
        self.assertEqual([PLAN_LABELS], self.target(VERIFY, 0))
        self.assertEqual([SEND], self.target(REPORT_AFTER))
        self.assertNotIn("All New Emails Handled", self.nodes)
        self.assertNotIn("Start Drive Upload", downstream(self.workflow, "Is Town Council Notice", 1))
        self.assertNotIn("Start Drive Upload", downstream(self.workflow, "Needs Storing", 1))

    def test_one_email_can_be_run_again_by_hand(self) -> None:
        self.assertEqual("n8n-nodes-base.manualTrigger", self.nodes["Run Again For One Email"]["type"])
        self.assertEqual(["Email To Run Again"], self.target("Run Again For One Email"))
        self.assertEqual(["Intake Settings"], self.target("Email To Run Again"))
        values = {a["name"]: a["value"] for a in self.nodes["Email To Run Again"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual({"id": "REPLACE_WITH_GMAIL_MESSAGE_ID"}, values)
        # Intake Settings passes the id on, and the full email is fetched by that id alone.
        self.assertIs(True, self.nodes["Intake Settings"]["parameters"]["includeOtherFields"])
        self.assertIn("$json.id", self.nodes["Fetch Full Email"]["parameters"]["url"])

    def test_http_failures_reach_a_checker_that_stops_the_run(self) -> None:
        # Both outputs of each HTTP node go to the node that checks its answer; that node throws a coded error.
        checkers = {"Fetch Full Email": CLASSIFY, "Fetch Notice Attachment": TURN, SEARCH: DECIDE,
                    "Start Drive Upload": ATTACH, "Upload File Bytes": VERIFY, "Read Back Stored File": VERIFY,
                    MONTH_SEARCH: MONTH_CHECK, "Open Parent Folder": "Look For Year Folder",
                    "Look For Year Folder": "Pick Year Folder", "Read Labels For Waiting Bill": "Build Waiting Alert",
                    "Put On Waiting Label": "Build Waiting Alert", "List Labels For Daily Look": "Find Waiting Label",
                    # These two run apart from any one email, so a step names the failure on the way to the alert.
                    "Take Off Waiting Label": "Waiting Label Stayed On", "List Waiting Emails": "Waiting Emails Not Listed"}
        for http, checker in checkers.items():
            with self.subTest(http):
                self.assertEqual([checker], self.target(http, 1))
        self.assertEqual([CLASSIFY], self.target("Fetch Full Email", 0))
        self.assertEqual([TURN], self.target("Fetch Notice Attachment", 0))
        self.assertEqual([DECIDE], self.target(SEARCH, 0))
        self.assertEqual([ATTACH], self.target("Start Drive Upload", 0))
        self.assertEqual([MONTH_CHECK], self.target(MONTH_SEARCH, 0))

    def test_every_failure_ends_in_one_alert_and_a_failed_run(self) -> None:
        for name in CODE_NODES + ("Fingerprint PDF",):
            with self.subTest(name):
                self.assertEqual("continueErrorOutput", self.nodes[name]["onError"])
                self.assertEqual(["Waiting Label Stayed On" if name == "Find Emails No Longer Waiting"
                                  else FAILURE if name in RUN_LEVEL else STOPPED], self.target(name, 1))
        self.assertEqual([[LOOP]], [[link["node"] for link in links] for links in self.connections[STOPPED]["main"]])
        self.assertNotIn("onError", self.nodes[STOPPED])
        self.assertEqual({SEND, STOP}, downstream(self.workflow, REPORT_AFTER))
        self.assertEqual([SEND], self.target(FAILURE))
        self.assertEqual([STOP], self.target(SEND))
        self.assertNotIn(STOP, self.connections)
        self.assertEqual("continueRegularOutput", self.nodes[SEND]["onError"])
        self.assertNotIn("onError", self.nodes[FAILURE])
        send = self.nodes[SEND]["parameters"]
        self.assertEqual("TC-NOTICE", send["workflowInputs"]["value"]["system"])
        self.assertEqual({"system", "severity", "key", "short", "lines"}, set(send["workflowInputs"]["value"]))
        self.assertIs(True, send["options"]["waitForSubWorkflow"])
        self.assertIn("TC-NOTICE", self.nodes[STOP]["parameters"]["errorMessage"])
        # Nothing on the failure path files, labels or sends anything else.
        self.assertEqual({SEND, STOP}, downstream(self.workflow, FAILURE))

    def test_canvas_documents_purpose_and_required_settings(self) -> None:
        note = self.nodes["Overview"]["parameters"]["content"]
        self.assertTrue(note.startswith("# Town Council notices: email to Google Drive"))
        self.assertIn("## Required manual configuration:", note)
        for key in list(PLACEHOLDERS) + list(COMMITTED) + ["REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
                                                            "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID"]:
            self.assertIn(key, note)
        self.assertIn("INTAKE_TRIAL", note)
        self.assertIn("Report Problems After Filing", self.nodes["Failures"]["parameters"]["content"])
        self.assertIn("password", note.lower())
        self.assertIn("TC-NOTICE", self.nodes["Failures"]["parameters"]["content"])
        self.assertIn("TC_NO_NOTICE_THIS_MONTH", self.nodes["Monthly Check"]["parameters"]["content"])
        self.assertIn("18th", note)

    def test_monthly_check_is_scheduled_and_wired_apart_from_the_mail_path(self) -> None:
        trigger = self.nodes[MONTHLY]
        self.assertEqual(("n8n-nodes-base.scheduleTrigger", 1.2), (trigger["type"], trigger["typeVersion"]))
        self.assertEqual([{"field": "months", "monthsInterval": 1, "triggerAtDayOfMonth": 18, "triggerAtHour": 9,
                           "triggerAtMinute": 0}], trigger["parameters"]["rule"]["interval"])
        self.assertEqual([PLAN], self.target(MONTHLY))
        self.assertEqual([MONTH_SEARCH], self.target(PLAN))
        self.assertEqual([MONTH_CHECK], self.target(MONTH_SEARCH, 1))
        # A notice found ends the run quietly; no answer from the check is an alert, never a quiet end. Nothing on the
        # monthly path files, reads mail or uploads.
        finished, unfinished = "Monthly Check Finished", "Monthly Check Not Finished"
        self.assertEqual([finished], self.target(MONTH_CHECK, 0))
        self.assertEqual("={{ typeof $json.found === 'number' }}",
                         self.nodes[finished]["parameters"]["conditions"]["conditions"][0]["leftValue"])
        self.assertEqual(([], [unfinished], [FAILURE]),
                         (self.target(finished, 0), self.target(finished, 1), self.target(unfinished)))
        self.assertEqual({PLAN, MONTH_SEARCH, MONTH_CHECK, finished, unfinished, FAILURE, SEND, STOP},
                         downstream(self.workflow, MONTHLY))
        search = self.nodes[MONTH_SEARCH]
        params = {item["name"]: item["value"] for item in search["parameters"]["queryParameters"]["parameters"]}
        self.assertEqual({"q": "={{ $json.query }}", "corpora": "user", "spaces": "drive", "supportsAllDrives": "false",
                          "includeItemsFromAllDrives": "false", "pageSize": "10",
                          "fields": "incompleteSearch,files(id,createdTime,properties,trashed)"}, params)
        self.assertEqual(("GET", "https://www.googleapis.com/drive/v3/files"),
                         (search["parameters"]["method"], search["parameters"]["url"]))
        self.assertEqual((True, 3, 5000), (search["retryOnFail"], search["maxTries"], search["waitBetweenTries"]))


class ClassifyTests(unittest.TestCase):
    def test_direct_notice_is_filed_with_its_month(self) -> None:
        decision = decision_for(direct())
        self.assertEqual(("FILE", "DIRECT_VERIFIED", []), (decision["route"], decision["kind"], decision["review_reasons"]))
        self.assertEqual(("2026-11", "Nov 2026", False),
                         (decision["month"], decision["month_label"], decision["month_from_email_date"]))
        self.assertEqual(("TPTS0000000000X", "ANGjdJ8SYNTHETIC0", "2026-11-10"),
                         (decision["attachment_name"], decision["attachment_id"], decision["received_date"]))
        self.assertNotIn(CANARY, json.dumps(decision))

    def test_internal_forward_with_dmarc_pass_is_filed(self) -> None:
        for prefix in ("FW:", "Fwd:", "FW: FW:"):
            with self.subTest(prefix):
                decision = decision_for(forward(prefix=prefix))
                self.assertEqual(("FILE", "FORWARD_VERIFIED", []),
                                 (decision["route"], decision["kind"], decision["review_reasons"]))
                self.assertEqual("2026-11", decision["month"])

    def test_listed_forwarder_is_case_insensitive(self) -> None:
        decision = decision_for(forward(sender="FRONTDESK@EXAMPLE.COM"))
        self.assertEqual("FILE", decision["route"])

    def test_password_email_and_unrelated_mail_are_ignored(self) -> None:
        password_email = direct(attachments=())
        with_logo_only = direct(attachments=(inline_logo(),))
        unrelated = direct(subject="Invitation to the residents' carnival")
        for label, msg in (("password email", password_email), ("logo only", with_logo_only), ("unrelated", unrelated)):
            with self.subTest(label):
                self.assertEqual("IGNORE", decision_for(msg)["route"])

    def test_attachment_problems_go_to_review(self) -> None:
        cases = {
            "SEVERAL_ATTACHMENTS": direct(attachments=(attachment_part(), attachment_part(name="TPTS0000000000Y.pdf"))),
            "NOT_A_PDF_ATTACHMENT": direct(attachments=(attachment_part(name="notice.docx", mime="application/msword"),)),
            "NOT_A_PDF_ATTACHMENT ": direct(attachments=(attachment_part(mime="application/octet-stream"),)),
            "PDF_SIZE_OUT_OF_RANGE": direct(attachments=(attachment_part(size=5 * MIB + 1),)),
            "PDF_SIZE_OUT_OF_RANGE ": direct(attachments=(attachment_part(size=1023),)),
        }
        for reason, msg in cases.items():
            with self.subTest(reason):
                decision = decision_for(msg)
                self.assertEqual(("REVIEW", [reason.strip()]), (decision["route"], decision["review_reasons"]))
                self.assertEqual(("review-" + GMAIL_ID, ""), (decision["notice_key"], decision["attachment_id"]))

    def test_inline_signature_image_does_not_count_as_an_attachment(self) -> None:
        decision = decision_for(direct(attachments=(inline_logo(), attachment_part())))
        self.assertEqual(("FILE", []), (decision["route"], decision["review_reasons"]))

    def test_forward_from_an_unlisted_or_unproven_address_goes_to_review(self) -> None:
        cases = {
            "not listed": (forward(sender="Someone <someone@example.com>"), "FORWARDER_NOT_LISTED"),
            "listed, dmarc fails": (forward(auth=FWD_AUTH.replace("dmarc=pass", "dmarc=fail")), "FORWARDER_NOT_VERIFIED"),
            "listed, dmarc for another domain": (forward(auth=FWD_AUTH.replace("header.from=example.com",
                                                                               "header.from=other.example.net")),
                                                 "FORWARDER_NOT_VERIFIED"),
            "listed, forged pass below Gmail's header": (
                message([("Authentication-Results", "mx.google.com; dmarc=fail header.from=example.com"),
                         ("Authentication-Results", FWD_AUTH), ("From", FORWARDER), ("Subject", "FW: " + SUBJECT)],
                        plain=notice_text(), attachments=(attachment_part(),)), "FORWARDER_NOT_VERIFIED"),
        }
        for label, (msg, reason) in cases.items():
            with self.subTest(label):
                decision = decision_for(msg)
                self.assertEqual(("REVIEW", [reason]), (decision["route"], decision["review_reasons"]))

    def test_town_council_sender_must_be_proven_by_gmails_own_top_header(self) -> None:
        failing = "mx.google.com; dkim=none; spf=softfail smtp.mailfrom=x@towncouncil.example.com; dmarc=fail header.from=towncouncil.example.com"
        cases = {
            "dmarc fails": direct(auth=failing),
            "forged pass below Gmail's header": direct(auth=[failing, TC_AUTH]),
            "other auth server": direct(auth=TC_AUTH.replace("mx.google.com", "mx.example.com", 1)),
            "no auth header": direct(auth=[]),
            "dmarc fail outvoted by an extra pass": direct(auth=TC_AUTH.replace(
                "dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=towncouncil.example.com",
                "dmarc=fail header.from=towncouncil.example.com; dmarc=pass header.from=towncouncil.example.com")),
            "dmarc pass followed by a fail": direct(auth=TC_AUTH.replace(
                "dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=towncouncil.example.com",
                "dmarc=pass header.from=towncouncil.example.com; dmarc=fail header.from=towncouncil.example.com")),
            "dmarc for a look-alike domain": direct(auth=TC_AUTH.replace("header.from=towncouncil.example.com",
                                                                         "header.from=towncouncil.example.com.evil.test")),
            "two From headers": direct(extra=[("From", TC_SENDER)]),
        }
        for label, msg in cases.items():
            with self.subTest(label):
                decision = decision_for(msg)
                self.assertEqual(("REVIEW", "UNVERIFIED", ["SENDER_NOT_VERIFIED"]),
                                 (decision["route"], decision["kind"], decision["review_reasons"]))

    def test_month_missing_goes_to_review_never_to_the_email_dates_year(self) -> None:
        for label, month in (("no month", "soon"), ("not a month", "Smarch 2026"), ("bad year", "Nov 1899")):
            with self.subTest(label):
                decision = decision_for(direct(month=month))
                self.assertEqual(("REVIEW", ["MONTH_NOT_CLEAR"], True),
                                 (decision["route"], decision["review_reasons"], decision["month_from_email_date"]))
        full_name = decision_for(direct(month="December 2026"))
        self.assertEqual(("2026-12", "Dec 2026", False),
                         (full_name["month"], full_name["month_label"], full_name["month_from_email_date"]))

    def test_two_different_months_go_to_review(self) -> None:
        msg = direct(month="Oct 2026")
        msg["payload"]["parts"][0]["body"]["data"] = b64url(notice_text("Oct 2026") + notice_text("Sep 2026"))
        decision = decision_for(msg)
        self.assertEqual(("REVIEW", ["MONTH_NOT_CLEAR"], True),
                         (decision["route"], decision["review_reasons"], decision["month_from_email_date"]))
        same = direct(month="Oct 2026")
        same["payload"]["parts"][0]["body"]["data"] = b64url(notice_text("Oct 2026") + notice_text("Oct 2026"))
        decision = decision_for(same)
        self.assertEqual(("2026-10", False), (decision["month"], decision["month_from_email_date"]))

    def test_unsafe_attachment_name_is_cleaned(self) -> None:
        decision = decision_for(direct(attachments=(attachment_part(name="../TPTS 01 /x.pdf"),)))
        self.assertEqual("FILE", decision["route"])
        self.assertRegex(decision["attachment_name"], r"^[A-Za-z0-9 ._()-]{1,80}$")
        self.assertNotIn("/", decision["attachment_name"])

    def test_placeholders_stop_the_run(self) -> None:
        for key in ("tc_sender", "bills_parent_folder_id", "year_folder_path", "review_folder_id"):
            with self.subTest(key):
                result = classify(direct(), dict(SETTINGS, **{key: PLACEHOLDERS[key]}))
                self.assertFalse(result["ok"])
                self.assertIn("TC_SETTINGS:", result["error"])
                self.assertIn(key, result["error"])
        everything = classify(direct(), PLACEHOLDERS)
        self.assertFalse(everything["ok"])
        self.assertIn("TC_SETTINGS:", everything["error"])

    def test_unset_forwarder_list_accepts_no_forward(self) -> None:
        settings = dict(SETTINGS, forwarder_addresses=PLACEHOLDERS["forwarder_addresses"])
        self.assertEqual(["FORWARDER_NOT_LISTED"], decision_for(forward(), settings)["review_reasons"])
        self.assertEqual("FILE", decision_for(direct(), settings)["route"])

    def test_bad_settings_stop_the_run(self) -> None:
        bad = {
            "review folder equals parent folder": dict(SETTINGS, review_folder_id=SETTINGS["bills_parent_folder_id"]),
            "sender not one address": dict(SETTINGS, tc_sender="a@example.com, b@example.com"),
            "forwarder list entry not an address": dict(SETTINGS, forwarder_addresses="frontdesk"),
            "label missing": {k: v for k, v in SETTINGS.items() if k != "gmail_label"},
            "label with a double slash": dict(SETTINGS, gmail_label="Automation//Town Council"),
            "label ends in a slash": dict(SETTINGS, review_label="Automation/"),
            "label not a name": dict(SETTINGS, gmail_label="Label_123<script>"),
            "labels the same in another case": dict(SETTINGS, review_label="automation/town council"),
            "waiting label same as the source label": dict(SETTINGS, waiting_label="automation/town council"),
            "trial_copy not a boolean": dict(SETTINGS, trial_copy="true"),
            "trial_copy missing": {k: v for k, v in SETTINGS.items() if k != "trial_copy"},
        }
        for label, settings in bad.items():
            with self.subTest(label):
                result = classify(direct(), settings)
                self.assertFalse(result["ok"])
                self.assertIn("TC_SETTINGS:", result["error"])
        for label in ("Automation/Town Council (TC)", "Town Council", "A/B/C", "Automation/Town Council & Co"):
            with self.subTest(label):
                self.assertTrue(classify(direct(), dict(SETTINGS, gmail_label=label))["ok"])
        self.assertTrue(classify(direct(), dict(SETTINGS, trial_copy=False))["ok"])

    def test_gmail_failure_stops_the_run(self) -> None:
        for item in ({"error": {"message": "socket hang up"}}, {"id": "not hex!", "payload": {}}, {}):
            with self.subTest(item=item):
                result = classify(item)
                self.assertFalse(result["ok"])
                self.assertIn("TC_GMAIL_READ_FAILED:", result["error"])


class PdfTests(unittest.TestCase):
    def test_attachment_becomes_the_pdf_file(self) -> None:
        decision = decision_for(direct())
        turned = run_ok(TURN, [gmail_attachment(PDF_BYTES)], {CLASSIFY: {"json": decision}})
        self.assertEqual(PDF_BYTES, base64.b64decode(turned["binary"]["data"]["data"]))
        self.assertEqual(("application/pdf", PDF_NAME), (turned["binary"]["data"]["mimeType"],
                                                        turned["binary"]["data"]["fileName"]))

    def test_gmail_attachment_failure_stops_the_run(self) -> None:
        decision = decision_for(direct())
        for item in ({"json": {"error": {"message": "timeout"}}}, gmail_attachment(PDF_BYTES, status=404),
                     {"json": {"statusCode": 200, "body": {}}}):
            with self.subTest(item=item):
                result = run_one(TURN, [item], {CLASSIFY: {"json": decision}})
                self.assertFalse(result["ok"])
                self.assertIn("TC_ATTACHMENT_READ_FAILED:", result["error"])

    def test_good_pdf_gets_its_month_and_hash_key(self) -> None:
        out = checked(decision_for(direct()))
        sha = hashlib.sha256(PDF_BYTES).hexdigest()
        self.assertEqual(("FILE", "2026-11-" + sha[:16], sha, len(PDF_BYTES)),
                         (out["json"]["route"], out["json"]["notice_key"], out["json"]["pdf_sha256"], out["json"]["pdf_size"]))
        self.assertIn("data", out["binary"])

    def test_bad_bytes_turn_the_filing_into_a_review_note(self) -> None:
        cases = {"PDF_CONTENT_NOT_VALID": b"<html>Please log in</html>" + b" " * 2048,
                 "PDF_SIZE_OUT_OF_RANGE": b"%PDF-1.7\n" + b"0" * (5 * MIB),
                 "PDF_SIZE_OUT_OF_RANGE ": b"%PDF-1.7\n%%EOF\n"}
        decision = decision_for(direct())
        for reason, data in cases.items():
            with self.subTest(reason):
                out = checked(decision, data)
                self.assertEqual(("REVIEW", [reason.strip()], "review-" + GMAIL_ID),
                                 (out["json"]["route"], out["json"]["review_reasons"], out["json"]["notice_key"]))
                self.assertNotIn("binary", out)

    def test_missing_checksum_stops_the_run(self) -> None:
        decision = decision_for(direct())
        item = file_item(decision)
        item["json"]["pdf_sha256"] = ""
        result = run_one(CHECK, [item], {CLASSIFY: {"json": decision}})
        self.assertFalse(result["ok"])
        self.assertIn("TC_INTERNAL:", result["error"])


class DuplicateTests(unittest.TestCase):
    def test_same_pdf_twice_is_filed_once(self) -> None:
        first = pipeline(direct())
        key = first["json"]["upload"]["properties"]["tcNoticeKey"]
        again = pipeline(forward(), files=[existing(key)])
        self.assertEqual({"route": "FILE", "store": False, "skip_reason": "ALREADY_FILED"}, again)

    def test_corrected_notice_for_the_same_month_is_a_second_copy(self) -> None:
        other = existing("2026-11-ffffffffffffffff")
        out = pipeline(direct(), files=[other])
        self.assertEqual("Nov 2026 - Town Council - S&CC Tax Invoice - TPTS0000000000X (2).pdf",
                         out["json"]["upload"]["name"])
        third = pipeline(direct(), files=[other, existing("2026-11-eeeeeeeeeeeeeeee"),
                                          existing("2026-10-dddddddddddddddd", month="2026-10"),
                                          existing("review-" + GMAIL_ID, status="REVIEW", month=None)])
        self.assertTrue(third["json"]["upload"]["name"].endswith("TPTS0000000000X (3).pdf"))

    def test_review_note_is_written_once_per_email(self) -> None:
        msg = forward(sender="someone@example.com")
        self.assertEqual("REVIEW", pipeline(msg)["json"]["route"])
        self.assertEqual({"route": "REVIEW", "store": False, "skip_reason": "ALREADY_IN_DRIVE"},
                         pipeline(msg, files=[existing("review-" + GMAIL_ID, status="REVIEW", month=None)]))

    def test_drive_search_problems_stop_the_run(self) -> None:
        ready = checked(decision_for(direct()))
        for search in (drive_search([], status=403), drive_search([], incomplete=True), drive_search([], next_page=True),
                       {"json": {"error": {"message": "ECONNRESET"}}}, {"json": {}}):
            with self.subTest(search=search):
                result = decide(ready, search)
                self.assertFalse(result["ok"])
                self.assertIn("TC_DRIVE_SEARCH_FAILED:", result["error"])


class StoreTests(unittest.TestCase):
    def test_direct_notice_makes_exactly_one_upload(self) -> None:
        out = pipeline(direct())
        upload = out["json"]["upload"]
        sha = hashlib.sha256(PDF_BYTES).hexdigest()
        self.assertEqual("FILE", out["json"]["route"])
        self.assertEqual("Nov 2026 - Town Council - S&CC Tax Invoice - TPTS0000000000X.pdf", upload["name"])
        self.assertEqual(("FOLDER_YEAR_2026", "application/pdf", len(PDF_BYTES), sha),
                         (upload["folder_id"], upload["mime_type"], upload["size"], upload["sha256"]))
        self.assertEqual({"tcNoticeKey": "2026-11-" + sha[:16], "tcStatus": "FILED", "tcGmailId": GMAIL_ID,
                          "tcSha256": sha, "tcMonth": "2026-11"}, upload["properties"])
        self.assertIn("Password-protected by the Town Council", upload["description"])
        self.assertEqual(PDF_BYTES, base64.b64decode(out["binary"]["file"]["data"]))

    def test_internal_forward_makes_the_same_upload(self) -> None:
        self.assertEqual(pipeline(direct())["json"]["upload"], pipeline(forward())["json"]["upload"])

    def test_a_notice_without_a_clear_month_gets_a_note_that_guesses_no_month(self) -> None:
        out = pipeline(direct(month="soon"))
        self.assertEqual(("REVIEW", "FOLDER_REVIEW", "text/plain"),
                         (out["json"]["route"], out["json"]["upload"]["folder_id"], out["json"]["upload"]["mime_type"]))
        note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
        self.assertIn("does not say clearly which month", note)
        self.assertIn('as "<month on the notice> - Town Council', note)
        self.assertNotIn("Nov 2026", note)

    def test_a_year_folder_that_is_the_review_folder_stops_the_run(self) -> None:
        ready = checked(decision_for(direct()))
        decided = decide(ready, drive_search([]))["output"][0]["json"]
        clash = {"json": dict(YEAR_FOLDER["json"], folder_id=SETTINGS["review_folder_id"])}
        result = run_one(PREPARE, [{"json": decided}], {"Intake Settings": {"json": SETTINGS}, READY: ready,
                                                        DECIDE: {"json": decided}, "Pick Year Folder": clash})
        self.assertFalse(result["ok"])
        self.assertIn("TC_SETTINGS:", result["error"])

    def test_review_note_explains_without_copying_the_email(self) -> None:
        out = pipeline(direct(attachments=(attachment_part(), attachment_part(name="TPTS0000000000Y.pdf"))))
        upload = out["json"]["upload"]
        self.assertEqual(("REVIEW", "Needs review - 2026-11-10 - Town Council notice.txt", "FOLDER_REVIEW", "text/plain"),
                         (out["json"]["route"], upload["name"], upload["folder_id"], upload["mime_type"]))
        self.assertEqual({"tcNoticeKey": "review-" + GMAIL_ID, "tcStatus": "REVIEW", "tcGmailId": GMAIL_ID},
                         upload["properties"])
        note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
        self.assertEqual(upload["size"], len(note.encode("utf-8")))
        self.assertIn("more than one attached file", note)
        self.assertIn("rfc822msgid:synthetic-0001@towncouncil.example.com", note)
        self.assertIn(GMAIL_ID, note)
        for leaked in (CANARY, "Service & Conservancy", "password to open", PDF_NAME):
            self.assertNotIn(leaked, note)

    def test_review_note_gives_the_name_a_filed_notice_would_have(self) -> None:
        filed = pipeline(direct())["json"]["upload"]["name"]
        self.assertTrue(filed.startswith("Nov 2026 - Town Council - S&CC Tax Invoice - "), filed)
        several = (attachment_part(), attachment_part(name="TPTS0000000000Y.pdf"))
        for month in ("Nov 2026", "Jan 2027"):
            with self.subTest(month):
                out = pipeline(direct(month=month, attachments=several))
                note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
                self.assertIn(f'as "{month} - Town Council - S&CC Tax Invoice - <file name>.pdf"', note)

    def test_review_note_keeps_only_a_strict_message_id(self) -> None:
        several = (attachment_part(), attachment_part(name="TPTS0000000000Y.pdf"))
        hostile = {
            "spaces and a link": "<see https://evil.example.com/pay now@example.com>",
            "too long": "<" + "a" * 260 + "@example.com>",
            "no brackets": "synthetic-0001@towncouncil.example.com",
            "no at sign": "<visit-evil.example.com>",
            "control character": "<a\u0007b@example.com>",
            "two ids": "<a@example.com> <b@example.com>",
        }
        for label, value in hostile.items():
            with self.subTest(label):
                out = pipeline(with_message_id(direct(attachments=several), value))
                note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
                self.assertIn("rfc822msgid:unknown", note)
                self.assertNotIn("evil.example.com", note)
                self.assertNotIn("aaaa", note)
        out = pipeline(with_message_id(direct(attachments=several), "<" + "b" * 230 + "@example.com>"))
        note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
        self.assertIn("rfc822msgid:" + "b" * 230 + "@example.com", note)

    def test_review_note_never_names_the_attachment(self) -> None:
        cases = {
            "unlisted sender": (forward(sender="someone@example.com"), PDF_BYTES),
            "bytes are not a PDF": (direct(), b"NOTAPDF" * 300),
        }
        for label, (msg, data) in cases.items():
            with self.subTest(label):
                self.assertEqual("TPTS0000000000X", decision_for(msg)["attachment_name"])
                out = pipeline(msg, data=data)
                self.assertEqual("REVIEW", out["json"]["route"])
                note = base64.b64decode(out["binary"]["file"]["data"]).decode("utf-8")
                self.assertNotIn("TPTS", note)
                self.assertNotIn("TPTS", out["json"]["upload"]["name"])

    def test_every_review_reason_has_plain_text(self) -> None:
        code = next(n for n in json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"] if n["name"] == PREPARE)
        reasons = ("SEVERAL_ATTACHMENTS", "NOT_A_PDF_ATTACHMENT", "PDF_SIZE_OUT_OF_RANGE", "PDF_CONTENT_NOT_VALID",
                   "SENDER_NOT_VERIFIED", "FORWARDER_NOT_LISTED", "FORWARDER_NOT_VERIFIED", "MONTH_NOT_CLEAR")
        for reason in reasons:
            self.assertIn(reason + ":", code["parameters"]["jsCode"], reason)

    def upload_refs(self) -> tuple[dict, dict]:
        prepared = pipeline(direct())
        return prepared, prepared["json"]["upload"]

    def test_attach_pairs_the_upload_address_with_the_file(self) -> None:
        prepared, _ = self.upload_refs()
        location = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id=SYNTH"
        attach = run_ok(ATTACH, [{"json": {"statusCode": 200, "headers": {"location": location}}}], {PREPARE: prepared})
        self.assertEqual(location, attach["json"]["upload_url"])
        self.assertIn("file", attach["binary"])
        for item in ({"json": {"statusCode": 403, "headers": {}}}, {"json": {"error": {"message": "timeout"}}},
                     {"json": {"statusCode": 200, "headers": {"location": "https://evil.example.com/upload"}}}):
            with self.subTest(item=item):
                refused = run_one(ATTACH, [item], {PREPARE: prepared})
                self.assertFalse(refused["ok"])
                self.assertIn("TC_DRIVE_UPLOAD_FAILED:", refused["error"])

    def test_verify_reads_back_every_field(self) -> None:
        prepared, upload = self.upload_refs()
        put = {"json": {"statusCode": 200, "body": {"id": "DRIVEFILE1"}}}
        stored = {"id": "DRIVEFILE1", "name": upload["name"], "parents": [upload["folder_id"]],
                  "size": str(upload["size"]), "sha256Checksum": upload["sha256"], "trashed": False,
                  "description": upload["description"], "properties": dict(upload["properties"])}
        refs = {PREPARE: prepared, "Upload File Bytes": put}
        ok = run_ok(VERIFY, [{"json": {"statusCode": 200, "body": stored}}], refs)
        self.assertEqual({"stored": True, "route": "FILE", "drive_file_id": "DRIVEFILE1", "name": upload["name"]},
                         ok["json"])
        for change in ({"sha256Checksum": "0" * 64}, {"parents": ["OTHER"]}, {"size": "1"}, {"name": "x.pdf"},
                       {"description": "changed"}, {"trashed": True}, {"id": "DRIVEFILE2"},
                       {"properties": {"tcNoticeKey": upload["properties"]["tcNoticeKey"]}}):
            with self.subTest(change=change):
                bad = run_one(VERIFY, [{"json": {"statusCode": 200, "body": dict(stored, **change)}}], refs)
                self.assertFalse(bad["ok"])
                self.assertIn("TC_DRIVE_READBACK_MISMATCH:", bad["error"])

    def test_failed_upload_or_read_back_stops_the_run(self) -> None:
        prepared, _ = self.upload_refs()
        cases = [
            ({"json": {"statusCode": 404, "body": {}}}, {"json": {"statusCode": 500, "body": {}}}),
            ({"json": {"error": {"message": "upload timed out"}}}, None),
            ({"json": {"error": {"message": "read-back timed out"}}}, {"json": {"statusCode": 200, "body": {"id": "D1"}}}),
            ({"json": {"statusCode": 404, "body": {}}}, {"json": {"statusCode": 200, "body": {"id": "D1"}}}),
        ]
        for read_back, put in cases:
            with self.subTest(read_back=read_back, put=put):
                refs = {PREPARE: prepared}
                if put is not None:
                    refs["Upload File Bytes"] = put
                result = run_one(VERIFY, [read_back], refs)
                self.assertFalse(result["ok"])
                self.assertIn("TC_DRIVE_UPLOAD_FAILED:", result["error"])


def month_file(status: str = "FILED", created: str = "2026-12-10T04:16:30.000Z", trashed: bool = False) -> dict:
    properties = {"tcNoticeKey": "k", "tcGmailId": GMAIL_ID}
    if status:
        properties["tcStatus"] = status
    return {"id": "FILE1", "createdTime": created, "trashed": trashed, "properties": properties}


class MonthlyCheckTests(unittest.TestCase):
    def plan(self, now_ms: int = CHECK_DAY_MS) -> dict:
        result = run_one(PLAN, [{"json": {}}], now_ms=now_ms)
        assert result["ok"], result
        return result["output"][0]["json"]

    def check(self, search: dict) -> dict:
        return run_one(MONTH_CHECK, [search], {PLAN: {"json": self.plan()}})

    def test_plan_searches_since_the_first_of_the_singapore_month(self) -> None:
        self.assertEqual({"month": "2026-12", "since": "2026-11-30T16:00:00", "query": MONTH_QUERY}, self.plan())
        # 1 Jan 2027 00:30 SGT is still 31 Dec in UTC: the Singapore month counts.
        self.assertEqual(("2027-01", "2026-12-31T16:00:00"),
                         tuple(self.plan(1798734600000)[key] for key in ("month", "since")))
        self.assertEqual(MONTH_QUERY, expression(MONTH_SEARCH, "queryParameters.parameters.0.value", self.plan()))

    def test_a_filed_notice_or_review_note_this_month_passes_quietly(self) -> None:
        for status in ("FILED", "REVIEW"):
            with self.subTest(status):
                result = self.check(drive_search([month_file(status)]))
                self.assertTrue(result["ok"], result)
                self.assertEqual({"month": "2026-12", "found": 1}, result["output"][0]["json"])

    def test_no_notice_this_month_stops_the_run_with_its_own_code(self) -> None:
        for label, files in {"nothing": [], "no status": [month_file(status="")], "other status": [month_file("OTHER")],
                             "trashed": [month_file(trashed=True)],
                             "last month": [month_file(created="2026-11-10T04:16:30.000Z")],
                             "no date": [month_file(created="")]}.items():
            with self.subTest(label):
                result = self.check(drive_search(files))
                self.assertFalse(result["ok"])
                self.assertTrue(result["error"].startswith("TC_NO_NOTICE_THIS_MONTH:"), result["error"])
                self.assertIn("2026-12", result["error"])

    def test_monthly_search_problems_stop_the_run(self) -> None:
        for search in (drive_search([], status=403), drive_search([month_file()], incomplete=True),
                       {"json": {"error": {"message": "ECONNRESET"}}}, {"json": {}},
                       {"json": {"statusCode": 200, "body": {"files": "x"}}}):
            with self.subTest(search=search):
                result = self.check(search)
                self.assertFalse(result["ok"])
                self.assertTrue(result["error"].startswith("TC_MONTHLY_CHECK_FAILED:"), result["error"])


class FailureAlertTests(unittest.TestCase):
    # One email could not be handled (Note Stopped Email).
    EMAIL_CODES = {
        "TC_SETTINGS": "settings",
        "TC_GMAIL_READ_FAILED": "gmail_read_failed",
        "TC_ATTACHMENT_READ_FAILED": "attachment_read_failed",
        "TC_DRIVE_SEARCH_FAILED": "drive_search_failed",
        "TC_DRIVE_UPLOAD_FAILED": "drive_upload_failed",
        "TC_DRIVE_READBACK_MISMATCH": "drive_readback_mismatch",
        "TC_WAITING_NOT_NOTED": "waiting_not_noted",
        "TC_NO_RESULT": "no_result",
        "TC_INTERNAL": "internal_fault",
    }
    # The whole run stopped (Build Failure Alert).
    RUN_CODES = {
        "TC_MONTHLY_CHECK_FAILED": "monthly_check_failed",
        "TC_WAITING_LOOK_FAILED": "waiting_look_failed",
    }

    def stopped(self, error, mail: str = GMAIL_ID) -> dict:
        return run_ok(STOPPED, [{"json": {"error": error}}], {LOOP: {"json": {"id": mail}}})["json"]

    def report(self, handled: list[dict], new_email: bool = True, label_stayed: bool = False,
               missing: tuple[str, ...] = ()) -> dict:
        refs = {"Intake Settings": {"json": dict(SETTINGS, **({"id": GMAIL_ID} if new_email else {}))},
                "Oldest Email First": [{"json": {"id": one}} for one in
                                       (*(one["gmail_message_id"] for one in handled if "gmail_message_id" in one), *missing)]}
        if label_stayed:
            refs["Waiting Label Stayed On"] = {"json": {"waiting_label_stayed_on": True}}
        alert = run_ok(REPORT_AFTER, [{"json": one} for one in handled], refs)["json"]["alert"]
        # The shared sender accepts it as a TC-NOTICE alert.
        self.assertIs(True, self.ops_validate(alert)["valid"], alert)
        # New emails are in the key, so the same cause in two runs gives two alerts; `short` stays the plain code.
        ends = re.fullmatch(re.escape(alert["short"]) + r"((?:[:_][0-9a-f]{3})*)", alert["key"])
        self.assertIsNotNone(ends, alert)
        self.assertEqual(new_email, bool(ends[1]), alert)
        self.assertNotIn(GMAIL_ID, json.dumps(alert))
        return alert

    def ops_validate(self, alert: dict) -> dict:
        request = {"system": "TC-NOTICE", **alert}
        result = run_one("Validate Alert Request", [{"json": request}], workflow=OPS_ALERT)
        assert result["ok"], result
        return result["output"][0]["json"]

    def test_each_coded_error_gives_its_own_fixed_alert(self) -> None:
        for token, code in {**self.EMAIL_CODES, **self.RUN_CODES}.items():
            for error in (token + ": " + CANARY + " [line 12]", {"message": "Error: " + token + ": " + CANARY}):
                with self.subTest(token=token, error=error):
                    alert = failure_alert(error) if token in self.RUN_CODES else self.report([self.stopped(error)])
                    mail = "" if token in self.RUN_CODES else ":" + GMAIL_ID[-3:]
                    self.assertEqual(("ERROR", "run_failed:" + code + mail, "run_failed:" + code),
                                     (alert["severity"], alert["key"], alert["short"]))
                    self.assertNotIn(CANARY, json.dumps(alert))
                    # The shared sender accepts it as a TC-NOTICE alert.
                    self.assertIs(True, self.ops_validate(alert)["valid"], alert)

    def test_missing_notice_alert_names_the_likely_causes(self) -> None:
        alert = failure_alert("TC_NO_NOTICE_THIS_MONTH: no notice since 2026-11-30T16:00:00 (month 2026-12).")
        self.assertEqual(("ERROR", "no_notice_this_month", "no_notice_this_month"),
                         (alert["severity"], alert["key"], alert["short"]))
        text = "\n".join(alert["lines"])
        for phrase in ("no Town Council notice", "Gmail", "forward", "docs/town_council_notice_intake.md (Missing notice)"):
            self.assertIn(phrase, text)
        self.assertNotIn("2026-11-30", text)
        self.assertTrue(all(len(line) <= 300 and line.isascii() for line in alert["lines"]))
        self.assertIs(True, self.ops_validate(alert)["valid"], alert)
        monthly = "\n".join(failure_alert("TC_MONTHLY_CHECK_FAILED: 403")["lines"])
        self.assertIn("monthly", monthly)
        self.assertNotIn("same check was not processed", monthly)

    def test_the_report_names_each_stopped_email_and_what_comes_next(self) -> None:
        settings = self.stopped("TC_SETTINGS: " + CANARY, "18f0a1b2c3d4eabc")
        drive = [self.stopped("TC_DRIVE_SEARCH_FAILED: x", "18f0a1b2c3d4e" + tail) for tail in ("001", "002")]
        alert = self.report([settings, *drive, {"route": "IGNORE"}])
        self.assertEqual("run_failed:several_causes:abc_001_002", alert["key"])
        text = "\n".join(alert["lines"])
        for words in ("Stopped: Gmail message(s) ending ...abc.\nCause: the Intake Settings",
                      "Stopped: Gmail message(s) ending ...001, ...002.\nCause: ", "run each stopped email again", "(Recovery)"):
            self.assertIn(words, text)
        daily = "\n".join(self.report(drive, new_email=False)["lines"])
        self.assertIn("the next morning tries them again by itself", daily)
        self.assertNotIn("(Recovery)", daily)
        # Every cause at once, with more emails than fit, still makes an alert the shared sender takes.
        everything = [self.stopped(token + ": x", "18f0a1b2c3d4e%03d" % (index * 20 + number))
                      for index, token in enumerate([*self.EMAIL_CODES, "x"]) for number in range(12)]
        self.report(everything + [{"gmail_message_id": GMAIL_ID, "label_problem": True, "trial_problem": True}],
                    new_email=False, label_stayed=True)
        self.report(everything, new_email=True)

    def test_an_email_that_did_not_come_back_is_named(self) -> None:
        # n8n could not run a step and handed its input on, so the email's own result never reached the report.
        alert = self.report([{"gmail_message_id": GMAIL_ID.upper(), "label_problem": False}, {"route": "FILE"}],
                            missing=("18f0a1b2c3d4eabc",))
        self.assertEqual("run_failed:no_result:abc", alert["key"])
        text = "\n".join(alert["lines"])
        self.assertIn("Stopped: Gmail message(s) ending ...abc.\nCause: a step gave no result.", text)
        self.assertNotIn("..." + GMAIL_ID[-3:], text)

    def test_a_label_problem_of_the_daily_look_is_put_right_the_next_morning(self) -> None:
        handled = [{"gmail_message_id": GMAIL_ID, "label_problem": True}]
        daily = "\n".join(self.report(handled, new_email=False)["lines"])
        self.assertIn("the next morning labels and archives them by itself", daily)
        self.assertNotIn("by hand", daily)
        self.assertIn("label those emails by hand", "\n".join(self.report(handled)["lines"]))
        # Only the trial copy failed: there is no label to put on.
        trial = "\n".join(self.report([{"gmail_message_id": GMAIL_ID, "trial_problem": True}])["lines"])
        self.assertNotIn("label those emails", trial)

    def test_a_daily_look_step_that_fails_says_what_really_happened(self) -> None:
        # The alert as it is really built: from the failed step, through the step that names the failure.
        workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        nodes = {node["name"]: node for node in workflow["nodes"]}
        cases = {
            "List Waiting Emails": ("waiting_look_failed", "stay labelled as waiting"),
            "Take Off Waiting Label": ("waiting_label_stayed", "every email was handled"),
            "Find Emails No Longer Waiting": ("waiting_label_stayed", "every email was handled"),
        }
        for step, (code, words) in cases.items():
            with self.subTest(step):
                (link,) = workflow["connections"][step]["main"][1]
                self.assertEqual("n8n-nodes-base.set", nodes[link["node"]]["type"])
                self.assertNotIn("onError", nodes[link["node"]])
                if code == "waiting_look_failed":
                    self.assertEqual([[FAILURE]], [[one["node"] for one in links]
                                                   for links in workflow["connections"][link["node"]]["main"]])
                    (field,) = nodes[link["node"]]["parameters"]["assignments"]["assignments"]
                    self.assertEqual("error", field["name"])
                    alert = failure_alert(field["value"])
                else:
                    # It ends no run by itself: the report after the last email sees that this step ran.
                    self.assertEqual("Waiting Label Stayed On", link["node"])
                    self.assertNotIn(link["node"], workflow["connections"])
                    alert = self.report([{"gmail_message_id": GMAIL_ID}], new_email=False, label_stayed=True)
                text = "\n".join(alert["lines"])
                self.assertEqual("run_failed:" + code, alert["key"])
                self.assertIn(words, text)
                self.assertIn("next morning", text)
                for wrong in ("Nothing more was filed", "was not processed", "run that"):
                    self.assertNotIn(wrong, text)
                self.assertIs(True, self.ops_validate(alert)["valid"], alert)

    def test_uncoded_error_is_a_generic_step_failure(self) -> None:
        for error in ("Cannot read properties of undefined", {"message": "socket hang up", "name": "NodeApiError"},
                      None, 42, "TC_UNKNOWN_THING: x"):
            with self.subTest(error=error):
                for alert in (failure_alert(error), self.report([self.stopped(error)])):
                    self.assertEqual("run_failed:step_failed", alert["short"])
                    self.assertIs(True, self.ops_validate(alert)["valid"])
                # The whole run stopped and no email is named: the execution number tells two such runs apart.
                self.assertEqual("run_failed:step_failed:1", failure_alert(error)["key"])

    def test_alert_lines_point_to_the_runbook_and_hold_no_business_data(self) -> None:
        lines = self.report([self.stopped("TC_DRIVE_READBACK_MISMATCH: name")])["lines"]
        text = "\n".join(lines)
        self.assertIn("docs/town_council_notice_intake.md", text)
        self.assertIn("failed execution", text)
        self.assertNotIn("@", text)
        self.assertTrue(all(len(line) <= 300 and line.isascii() for line in lines))


class DocsAndCiTests(unittest.TestCase):
    def test_runbook_and_readmes_describe_it(self) -> None:
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for phrase in ("TC-NOTICE", "REPLACE_WITH_BILLS_PARENT_FOLDER_ID", "REPLACE_WITH_YEAR_FOLDER_PATH",
                       "REPLACE_WITH_TC_REVIEW_FOLDER_ID",
                       "REPLACE_WITH_TC_SENDER", "REPLACE_WITH_FORWARDER_ADDRESSES",
                       "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "password", "Needs review"):
            self.assertIn(phrase, runbook)
        # After filing (#117 G1-T): labels, archive and the trial copy, and the go-live steps for them.
        for phrase in ("### After filing", "Automation/Town Council", "Automation/Needs review", "trial_copy",
                       "INTAKE_TRIAL", "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID", "run_failed:gmail_label_failed",
                       "run_failed:trial_copy_failed", "Label And Archive Email", "ALREADY_FILED"):
            self.assertIn(phrase, runbook)
        n8n_readme = (REPO_ROOT / "n8n-workflows" / "README.md").read_text(encoding="utf-8")
        self.assertIn("### town_council_notice_intake.workflow.json", n8n_readme)
        self.assertIn("docs/town_council_notice_intake.md", (REPO_ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn('"OK bind Town Council intake in daily health"', runbook)
        for phrase in ("TC_NO_NOTICE_THIS_MONTH", "no_notice_this_month", "18th", MONTH_SEARCH, "only logged",
                       "### Missing notice"):
            self.assertIn(phrase, runbook)
        n8n_readme_text = (REPO_ROOT / "n8n-workflows" / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("including a Gmail Trigger that cannot poll", n8n_readme_text)
        self.assertIn("TC_NO_NOTICE_THIS_MONTH", n8n_readme_text)
        self.assertIn("REPLACE_WITH_TC_NOTICE_WORKFLOW_ID", runbook)
        health_doc = (REPO_ROOT / "docs" / "daily_health_check.md").read_text(encoding="utf-8")
        self.assertIn("REPLACE_WITH_TC_NOTICE_WORKFLOW_ID", health_doc)
        section = health_doc.split("### Town Council notice intake", 1)[1].split("\n## ", 1)[0]
        self.assertIn("only logged", section)
        self.assertIn("monthly", section)
        self.assertNotIn("the Gmail Trigger cannot poll (for example", runbook)

    def test_daily_health_counts_this_workflows_failed_runs_once_bound(self) -> None:
        # Trigger-side failures (the Gmail credential stops refreshing) and a failed alert send never reach
        # TC-NOTICE; this workflow keeps failed executions, so the daily health check counts them.
        self.assertEqual("all", json.loads(WORKFLOW.read_text(encoding="utf-8"))["settings"]["saveDataErrorExecution"])
        health = json.loads((REPO_ROOT / "n8n-workflows" / "xb_daily_health.workflow.json").read_text(encoding="utf-8"))
        judge = next(n for n in health["nodes"] if n["name"] == "Judge And Build Email")["parameters"]["jsCode"]
        self.assertEqual(1, judge.count("{ id: 'REPLACE_WITH_TC_NOTICE_WORKFLOW_ID', label: 'Town Council notices', "
                                        "errors: true, bind_later: true },"))
        setup = next(n for n in health["nodes"] if n["name"] == "Setup")["parameters"]["content"]
        self.assertIn("Town Council notices", setup)

    def test_ci_job_runs_this_test_and_the_validator_on_owned_paths(self) -> None:
        text = CI_FILE.read_text(encoding="utf-8")
        paths = text.split("\non:\n", 1)[1].split("\n  workflow_dispatch:", 1)[0]
        listed = re.findall(r'^      - "([^"]+)"$', paths, re.MULTILINE)
        for path in ("n8n-workflows/town_council_notice_intake.workflow.json",
                     "n8n-workflows/ops_alert_email.workflow.json",
                     "tests/test_town_council_notice_intake_workflow.py", "docs/town_council_notice_intake.md",
                     "tests/test_intake_year_folders.py", "tests/test_intake_whole_runs.py", "tests/intake_whole_run.js",
                     "n8n-workflows/accounts_notice_email.workflow.json", "tests/test_intake_after_filing_chain.py",
                     "n8n-workflows/xb_daily_health.workflow.json",
                     "n8n-workflows/scripts/validate-n8n-workflows.cjs", "n8n-workflow-policy.json",
                     ".github/workflows/town-council-notice-intake-tests.yml"):
            self.assertEqual(1, listed.count(path), path)
        self.assertIn("run: node n8n-workflows/scripts/validate-n8n-workflows.cjs", text)
        self.assertIn("run: python -m unittest tests.test_town_council_notice_intake_workflow "
                      "tests.test_intake_after_filing_chain tests.test_intake_year_folders tests.test_intake_whole_runs -v", text)


if __name__ == "__main__":
    unittest.main()
