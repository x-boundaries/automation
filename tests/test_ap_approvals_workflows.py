"""Offline contracts for the AP approval workflows (#117 G1-AP1).

A consignment invoice filed as MATCH gets one row in the `AP approvals` Sheet (AP Approvals - Add Row). A person
ticks Approve; every 15 minutes AP Approvals - Sync Ticks And Results writes approved/<row_id>.json (or
undo/<row_id>.json) for the AutoCount AP poster and copies the poster's results/<row_id>.json back into the row.
AP Approvals - Daily Notices tells accounts what waits and what was posted. AP Approvals - Save Queue File stores
one queue file and reads it back.

Node executes the committed Code-node JavaScript of the exports against synthetic Sheets and Drive answers. The
queue files are checked against the AutoCount AP poster's file contract (autocount-ap-poster/README.md, "The file
contract", PR #444 head 55c6d0d), the notices go through the real Validate Notice Request of XB Accounts Notice
Email and the alerts through the real Validate Alert Request of XB Ops Alert Email. Every supplier, number, id
and address here is invented. Nothing imports, activates or executes an n8n workflow, and nothing contacts
Google, Gmail or AutoCount.
"""

from __future__ import annotations

import base64
import datetime as dt
import email
import email.policy
import functools
import hashlib
import itertools
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock

from tests import test_autocount_ap_poster as poster_tests
from tests import test_consignment_invoice_check_workflow as consign


ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / "n8n-workflows"
ADD = WF / "ap_approvals_add_row.workflow.json"
SAVE = WF / "ap_approvals_save_queue_file.workflow.json"
SYNC = WF / "ap_approvals_sync.workflow.json"
NOTICES = WF / "ap_approvals_daily_notices.workflow.json"
LISTS = WF / "ap_approvals_refresh_lists.workflow.json"
CONSIGN = WF / "consignment_invoice_check.workflow.json"
STOCK_DRAFTS = WF / "stock_bill_drafts.workflow.json"
STOCK_CHECK = WF / "stock_bill_check.workflow.json"
ACCOUNTS = WF / "accounts_notice_email.workflow.json"
OPS = WF / "ops_alert_email.workflow.json"
GENERATOR = WF / "scripts" / "generate_ap_approvals_code.py"
NEW_EXPORTS = (ADD, SAVE, SYNC, NOTICES, LISTS)

HEADERS = ["row_id", "supplier", "invoice_no", "invoice_date", "due_date", "total", "check_result", "pdf_link",
           "check_note_link", "approve", "undo", "status", "status_at", "ac2_doc_no", "note",
           "creditor_code", "account_code", "tax_code", "check_flags"]
V1_HEADERS = HEADERS[:15]
CODES = ["creditor_code", "account_code", "tax_code"]
SUPPLIER_HEADERS = ["source", "match_value", "supplier_label", "handling", "creditor_code", "account_code", "tax_code",
                    "nontax_code", "note"]
LISTS_HEADERS = ["creditor_code", "creditor_name", "creditor_active", "account_code", "account_name", "account_type",
                 "account_active", "tax_code", "tax_rate", "tax_description", "as_at"]
AUTOMATION = ["status", "status_at", "ac2_doc_no", "note"]
SHEET_ID = "SHEET_ID_EXAMPLE_0001"
FOLDERS = {"pending": "FOLDER_PENDING_0001", "approved": "FOLDER_APPROVED_001", "undo": "FOLDER_UNDO_000001",
           "results": "FOLDER_RESULTS_0001"}
SUPPLIER = "Example Consignor"
PDF_ID = "PDF_FILE_ID_0001"
NOTE_ID = "NOTE_FILE_ID_0001"
PDF_SHA = "ab" * 32
SGT = dt.timezone(dt.timedelta(hours=8))
NOW_MS = int(dt.datetime(2026, 12, 1, 12, 0, tzinfo=SGT).timestamp() * 1000)

# The AutoCount AP poster's file contract (autocount-ap-poster/README.md and xb_ap_poster.py, PR #444 head 55c6d0d).
POSTER_ROW_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{7,63}$")
POSTER_SUPPLIER_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
POSTER_QTY_RE = re.compile(r"^[0-9]{1,9}(?:\.[0-9]{1,4})?$")
POSTER_MONEY_RE = re.compile(r"^[0-9]{1,9}(?:\.[0-9]{1,2})?$")
POSTER_PAYLOAD_KEYS = {"supplier", "creditor_name", "invoice_no", "invoice_date", "due_date", "currency", "check_result",
                       "lines", "subtotal", "tax", "total", "pdf_sha256", "drive_link"}
POSTER_REQUIRED = {"supplier", "invoice_no", "invoice_date", "currency", "check_result", "lines", "subtotal", "tax", "total"}
POSTER_LINE_KEYS = {"item_code", "description", "qty", "unit_cost"}


def canonical_sha(payload: dict) -> str:
    """The poster's payload_sha256: SHA-256 of the canonical JSON (keys sorted, no whitespace, UTF-8)."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def assert_poster_accepts_payload(test: unittest.TestCase, payload: dict) -> None:
    test.assertTrue(set(payload) <= POSTER_PAYLOAD_KEYS, payload.keys())
    test.assertTrue(POSTER_REQUIRED <= set(payload), payload.keys())
    test.assertRegex(payload["supplier"], POSTER_SUPPLIER_KEY_RE)
    test.assertEqual("SGD", payload["currency"])
    test.assertEqual("MATCH", payload["check_result"])
    for field in ("subtotal", "tax", "total"):
        test.assertRegex(payload[field], POSTER_MONEY_RE)
    test.assertTrue(1 <= len(payload["lines"]) <= 100)
    for line in payload["lines"]:
        test.assertTrue(set(line) <= POSTER_LINE_KEYS and {"item_code", "qty", "unit_cost"} <= set(line), line)
        test.assertRegex(line["qty"], POSTER_QTY_RE)
        test.assertRegex(line["unit_cost"], POSTER_QTY_RE)
    for value in json.dumps(payload):
        test.assertTrue(" " <= value <= "~", "payload is printable ASCII")


def assert_poster_accepts_approved(test: unittest.TestCase, approved: dict) -> None:
    test.assertEqual({"schema", "row_id", "approved_at", "payload", "payload_sha256"}, set(approved))
    test.assertEqual("xb.ap_posting.approved.v1", approved["schema"])
    test.assertRegex(approved["row_id"], POSTER_ROW_ID_RE)
    test.assertRegex(approved["approved_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    test.assertEqual(canonical_sha(approved["payload"]), approved["payload_sha256"])
    assert_poster_accepts_payload(test, approved["payload"])


# What n8n's HTTP Request step (4.2) hands to the next step, from n8n's source at tag n8n@3.6.4. A test only says what
# Google answers ({ statusCode, body }); the committed step's own response settings decide which field it lands in.
# - The request (legacy-request.ts, axios/legacy.ts, axios 1.20.0 lib/adapters/http.js and lib/defaults/index.js): for a
#   text response as for a JSON one, the answer is read as UTF-8 without its byte-order mark and parsed when it is JSON;
#   an empty answer is undefined. Never Error keeps an error status as an ordinary answer.
# - The step (HttpRequestV3.node.ts, execute): a text response goes into the field `outputPropertyName` names, `data`
#   when it is not set, and never into `body`; a parsed JSON text is written out again (toText), so spacing and the last
#   line break are not the file's own. A JSON response goes into `body`, and text that is not JSON is an error.
# Every AP step asks for text or JSON, the full response and Never Error; any other setting stops the test.
HTTP_ANSWER = r"""
const httpItem = ({ params, reply }) => {
  const { responseFormat, fullResponse, neverError, outputPropertyName = 'data' } = params.options.response.response;
  if (!['text', 'json'].includes(responseFormat) || fullResponse !== true || neverError !== true || params.contentType === 'raw') {
    throw new Error('response settings this pretend HTTP step does not know');
  }
  const rest = { headers: {}, statusCode: reply.statusCode, statusMessage: '' };
  let body = reply.text.replace(/^\uFEFF/, '');
  try { body = JSON.parse(body); } catch (error) { /* not JSON: it stays text */ }
  if (body === '') body = undefined;
  if (responseFormat === 'text') {
    return { json: { [outputPropertyName]: typeof body === 'object' && body !== null ? JSON.stringify(body) : body, ...rest } };
  }
  if (typeof body === 'string') {
    if (body.trim() !== '') return { json: { error: 'Response body is not valid JSON. Change "Response Format" to "Text"' } };
    body = {};
  }
  return { json: { body, ...rest } };
};
const received = (item) => (item && item.http ? httpItem(item.http) : item);
"""

HARNESS = HTTP_ANSWER + r"""
const fs = require('fs');
const [casesPath] = process.argv.slice(2);
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const workflows = {};
const load = (path) => (workflows[path] = workflows[path] || JSON.parse(fs.readFileSync(path, 'utf8')));
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const RealDate = Date;
(async () => {
  const results = [];
  for (const c of cases) {
    const node = load(c.workflow).nodes.find((n) => n.name === c.node);
    const refs = Object.fromEntries(Object.entries(c.refs || {}).map(([name, items]) => [name, items.map(received)]));
    const $ = (name) => {
      if (!(name in refs)) throw new Error('node not executed: ' + name);
      return { first: () => refs[name][0], all: () => refs[name] };
    };
    const input = (c.input || []).map(received);
    if (c.now_ms) {
      globalThis.Date = class extends RealDate {
        constructor(...args) { if (args.length === 0) super(c.now_ms); else super(...args); }
        static now() { return c.now_ms; }
      };
    }
    try {
      const output = await new AsyncFunction('$input', '$', node.parameters.jsCode)(
        { all: () => input, first: () => input[0] }, $);
      results.push({ ok: true, output });
    } catch (error) {
      results.push({ ok: false, error: String(error && error.message || error) });
    } finally {
      globalThis.Date = RealDate;
    }
  }
  process.stdout.write(JSON.stringify(results));
})();
"""


def run_cases(cases: list[dict]) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        raise AssertionError("Node is required to execute the committed Code-node JavaScript")
    with tempfile.TemporaryDirectory() as temp:
        script = Path(temp) / "harness.js"
        script.write_text(HARNESS, encoding="utf-8")
        cases_path = Path(temp) / "cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        done = subprocess.run([node, str(script), str(cases_path)], capture_output=True, encoding="utf-8",
                              timeout=120, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-2000:])
    return json.loads(done.stdout)


def j(value) -> dict:
    return {"json": value}


def run_items(workflow: Path, node: str, items: list[dict], refs: dict, now_ms: int | None = NOW_MS) -> dict:
    """One Code node on whole n8n items: { json, binary }."""
    return run_cases([{"workflow": str(workflow), "node": node, "input": items, "refs": refs, "now_ms": now_ms}])[0]


@functools.lru_cache(maxsize=None)
def export(workflow: Path) -> dict:
    return json.loads(workflow.read_text(encoding="utf-8"))


def http_steps(workflow: Path) -> dict[str, dict]:
    """The parameters of the workflow's HTTP Request steps, by name."""
    return {n["name"]: n["parameters"] for n in export(workflow)["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"}


def http_before(workflow: Path, node: str) -> str | None:
    """The HTTP Request step whose answer the node gets as its input, if there is one."""
    steps = http_steps(workflow)
    found = [name for name, links in export(workflow)["connections"].items() if name in steps
             and any(link["node"] == node for link in links["main"][0])]
    assert len(found) <= 1, (node, found)
    return found[0] if found else None


def declared(workflow: Path) -> list[str]:
    """The fields the start step of a called workflow declares; none when no other workflow calls it."""
    return [field["name"] for node in export(workflow)["nodes"] if node["type"] == "n8n-nodes-base.executeWorkflowTrigger"
            for field in node["parameters"]["workflowInputs"]["values"]]


def as_called(workflow: Path, request: dict) -> dict:
    """What the start step hands on (ExecuteWorkflowTrigger.node.ts, execute, at n8n@3.6.4): every declared field, null when
    the caller does not send it. A field that is sent but not declared is dropped without a word."""
    return {name: request.get(name) for name in declared(workflow)}


def step_item(workflow: Path, step: str | None, value: dict) -> dict:
    """One item of a step. Google's answer { statusCode, body } becomes what the committed HTTP step makes of it, and a
    caller's request becomes what the start step makes of it."""
    if step == "When Called By Another Workflow":
        return j(as_called(workflow, value))
    if "statusCode" not in value:
        return j(value)
    assert step in http_steps(workflow) and set(value) == {"statusCode", "body"}, (step, "is not an HTTP step's answer")
    text = value["body"] if isinstance(value["body"], str) else json.dumps(value["body"])
    return {"http": {"params": http_steps(workflow)[step], "reply": {"statusCode": value["statusCode"], "text": text}}}


def run(workflow: Path, node: str, input_items=None, refs=None, now_ms: int | None = NOW_MS) -> dict:
    before = http_before(workflow, node)
    return run_items(workflow, node, [step_item(workflow, before, i) for i in input_items or []],
                     {k: [step_item(workflow, k, i) for i in v] for k, v in (refs or {}).items()}, now_ms)


def out(workflow: Path, node: str, input_items=None, refs=None, now_ms: int | None = NOW_MS) -> list[dict]:
    result = run(workflow, node, input_items, refs, now_ms)
    assert result["ok"], result
    return [item["json"] for item in result["output"]]


def error(workflow: Path, node: str, input_items=None, refs=None, now_ms: int | None = NOW_MS) -> str:
    result = run(workflow, node, input_items, refs, now_ms)
    assert not result["ok"], result
    return result["error"]


def sgt(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, SGT).replace(tzinfo=None).isoformat(timespec="seconds") + "+08:00"


def iso_z(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


MINUTE = 60 * 1000


# ------------------------------------------------------------------------------------------------ Add Row inputs
def row_request(**overrides) -> dict:
    request = {"source": "CONSIGN", "intake_key": "Example Consignor-INV-0042", "supplier_name": SUPPLIER,
               "invoice_no": "INV-0042", "invoice_date": "2026-11-05", "due_date": "2026-11-12",
               "subtotal": "318.50", "tax": "0.00", "total": "318.50", "check_result": "MATCH",
               "lines": [{"item_code": "XB-TENT-2P-001", "description": "Example Tent 2 person", "qty": "2", "unit_cost": "100"},
                         {"item_code": "XB-STOVE-01", "description": "Example Stove", "qty": "3", "unit_cost": "25.5"},
                         {"item_code": "XB-MUG-300", "description": "Example Mug", "qty": "10", "unit_cost": "4.2"}],
               "pdf_sha256": PDF_SHA, "pdf_file_id": PDF_ID, "check_note_file_id": NOTE_ID}
    request.update(overrides)
    return request


ADD_SETTINGS = {"spreadsheet_id": SHEET_ID, "sheet_tab": "Approvals", "suppliers_tab": "Suppliers", "lists_tab": "Lists",
                "pending_folder_id": FOLDERS["pending"]}


def validate_row(request: dict, settings: dict | None = None) -> dict:
    return run(ADD, "Validate Row Request", [request],
               {"Approval Settings": [settings or ADD_SETTINGS], "When Called By Another Workflow": [request]})


def sheet(rows: list[dict], headers: list[str] = HEADERS) -> dict:
    """A Sheets values.get answer (UNFORMATTED_VALUE): row 1 headers, then each row's cells in header order."""
    return {"statusCode": 200, "body": value_range("Approvals", table(headers, rows))}


def sheet_row(row_id: str, status: str = "WAITING", status_at: str | None = None, approve=False, undo=False,
              ac2_doc_no: str = "", note: str = "", **cells) -> dict:
    row = {"row_id": row_id, "supplier": SUPPLIER, "invoice_no": "INV-" + row_id[-4:], "invoice_date": "2026-11-05",
           "due_date": "2026-11-12", "total": "318.50", "check_result": "MATCH",
           "pdf_link": "https://drive.google.com/file/d/" + PDF_ID + "/view",
           "check_note_link": "https://drive.google.com/file/d/" + NOTE_ID + "/view",
           "approve": approve, "undo": undo, "status": status, "status_at": status_at or sgt(NOW_MS - 60 * MINUTE),
           "ac2_doc_no": ac2_doc_no, "note": note, "creditor_code": "", "account_code": "", "tax_code": "",
           "check_flags": ""}
    row.update(cells)
    return row


def table(headers: list[str], rows: list[dict]) -> list[list]:
    return [list(headers)] + [[row.get(name, "") for name in headers] for row in rows]


def value_range(tab: str, values: list[list]) -> dict:
    """A Sheets ValueRange. Google leaves out the empty cells at the end of a row, the empty rows at the end of the
    range, and `values` itself when the range is empty."""
    rows = [list(row) for row in values]
    for row in rows:
        while row and row[-1] == "":
            row.pop()
    while rows and not rows[-1]:
        rows.pop()
    return {"range": tab + "!A1:Z1000", "majorDimension": "ROWS", **({"values": rows} if rows else {})}


def batch(rows: list[dict], headers: list[str] = HEADERS, suppliers: list[dict] | None = None,
          lists: list[dict] | None = None, tab_values: dict | None = None) -> dict:
    """A Sheets values.batchGet answer of the Approvals, Suppliers and Lists tabs (Add Row and Sync read all three).
    tab_values replaces a tab's raw values (a damaged header)."""
    raw = tab_values or {}
    return {"statusCode": 200, "body": {"spreadsheetId": SHEET_ID, "valueRanges": [
        value_range("Approvals", table(headers, rows)),
        value_range("Suppliers", raw.get("Suppliers", table(SUPPLIER_HEADERS, suppliers or []))),
        value_range("Lists", raw.get("Lists", table(LISTS_HEADERS, lists or [])))]}}


class GeneratedCodeTests(unittest.TestCase):
    def test_shared_blocks_in_every_code_node_are_current(self) -> None:
        done = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True, check=False)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)

    def test_ci_runs_on_every_file_these_tests_read(self) -> None:
        ci = (ROOT / ".github" / "workflows" / "ap-approvals-tests.yml").read_text(encoding="utf-8")
        for path in (*NEW_EXPORTS, CONSIGN, ACCOUNTS, OPS, GENERATOR, WF / "shared" / "xb_ap_approvals.js",
                     ROOT / "tests" / "test_ap_approvals_workflows.py", ROOT / "tests" / "test_consignment_invoice_check_workflow.py",
                     ROOT / "docs" / "ap_approvals.md", ROOT / "autocount-ap-poster" / "xb_ap_poster.py",
                     ROOT / "tests" / "test_autocount_ap_poster.py"):
            self.assertIn('- "' + path.relative_to(ROOT).as_posix() + '"', ci)
        self.assertIn("python n8n-workflows/scripts/generate_ap_approvals_code.py --check", ci)
        self.assertIn("python -m unittest tests.test_ap_approvals_workflows", ci)


class ExportShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflows = {path: json.loads(path.read_text(encoding="utf-8")) for path in NEW_EXPORTS}

    @staticmethod
    def nodes(workflow: dict) -> dict:
        return {node["name"]: node for node in workflow["nodes"]}

    def test_exports_are_inactive_and_carry_no_credentials_or_private_values(self) -> None:
        for path, workflow in self.workflows.items():
            with self.subTest(path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIs(False, workflow["active"])
                self.assertTrue(text.isascii())
                self.assertNotIn("x-boundaries", text.lower())
                self.assertEqual([], re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text))
                for node in workflow["nodes"]:
                    self.assertNotIn("credentials", node, node["name"])
                settings = workflow["settings"]
                self.assertEqual("Asia/Singapore", settings["timezone"])
                self.assertEqual("none", settings["saveDataSuccessExecution"])
                self.assertEqual("all", settings["saveDataErrorExecution"])
                self.assertNotIn("availableInMCP", settings)
                called = path in (ADD, SAVE)
                self.assertEqual("workflowsFromSameOwner" if called else None, settings.get("callerPolicy"))

    def test_settings_are_placeholders(self) -> None:
        values = {path: {a["name"]: a["value"] for a in self.nodes(w)["Approval Settings"]["parameters"]["assignments"]["assignments"]}
                  for path, w in self.workflows.items() if path != SAVE}
        tabs = {"suppliers_tab": "Suppliers", "lists_tab": "Lists"}
        self.assertEqual({"spreadsheet_id": "REPLACE_WITH_AP_APPROVALS_SPREADSHEET_ID", "sheet_tab": "Approvals", **tabs,
                          "pending_folder_id": "REPLACE_WITH_AP_PENDING_FOLDER_ID"}, values[ADD])
        self.assertEqual({"spreadsheet_id": "REPLACE_WITH_AP_APPROVALS_SPREADSHEET_ID", "sheet_tab": "Approvals", **tabs,
                          "pending_folder_id": "REPLACE_WITH_AP_PENDING_FOLDER_ID",
                          "approved_folder_id": "REPLACE_WITH_AP_APPROVED_FOLDER_ID",
                          "undo_folder_id": "REPLACE_WITH_AP_UNDO_FOLDER_ID",
                          "results_folder_id": "REPLACE_WITH_AP_RESULTS_FOLDER_ID"}, values[SYNC])
        self.assertEqual({"spreadsheet_id": "REPLACE_WITH_AP_APPROVALS_SPREADSHEET_ID", "sheet_tab": "Approvals",
                          "page_url": "REPLACE_WITH_AP_APPROVALS_PAGE_URL"}, values[NOTICES])
        self.assertEqual({"spreadsheet_id": "REPLACE_WITH_AP_APPROVALS_SPREADSHEET_ID", "lists_tab": "Lists",
                          "ac2_folder_id": "REPLACE_WITH_AC2_ARAP_LATEST_FOLDER_ID"}, values[LISTS])
        calls = {(path.name, n["name"]): n["parameters"]["workflowId"]["value"] for path, w in self.workflows.items()
                 for n in w["nodes"] if n["type"] == "n8n-nodes-base.executeWorkflow"}
        self.assertEqual({
            ("ap_approvals_add_row.workflow.json", "Save Pending File"): "REPLACE_WITH_AP_APPROVALS_SAVE_QUEUE_FILE_WORKFLOW_ID",
            ("ap_approvals_sync.workflow.json", "Save Queue File"): "REPLACE_WITH_AP_APPROVALS_SAVE_QUEUE_FILE_WORKFLOW_ID",
            ("ap_approvals_sync.workflow.json", "Send Ops Alert"): "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
            ("ap_approvals_daily_notices.workflow.json", "Send Accounts Notice"): "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID",
            ("ap_approvals_daily_notices.workflow.json", "Send Ops Alert"): "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
            ("ap_approvals_refresh_lists.workflow.json", "Send Ops Alert"): "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
        }, calls)

    def test_every_failure_reaches_the_failure_path(self) -> None:
        for path, workflow in self.workflows.items():
            nodes = self.nodes(workflow)
            target = "Return Failed" if path in (ADD, SAVE) else "Build Error Alert"
            with self.subTest(path.name):
                for node in workflow["nodes"]:
                    if node.get("onError") == "continueErrorOutput":
                        outputs = workflow["connections"][node["name"]]["main"]
                        self.assertEqual(2, len(outputs), node["name"])
                        # No Code or HTTP step is the last one: a step that could not run would end the run well (row 114).
                        self.assertTrue(outputs[0], node["name"])
                        self.assertEqual([{"node": target, "type": "main", "index": 0}], outputs[1], node["name"])
                    elif node["type"] in ("n8n-nodes-base.code", "n8n-nodes-base.httpRequest"):
                        self.fail(node["name"] + " has no error output")
                if target == "Build Error Alert":
                    self.assertEqual("Send Ops Alert", workflow["connections"]["Build Error Alert"]["main"][0][0]["node"])
                    self.assertEqual("End Run As Failed", workflow["connections"]["Send Ops Alert"]["main"][0][0]["node"])
                    self.assertEqual("CONSIGN-INV", nodes["Send Ops Alert"]["parameters"]["workflowInputs"]["value"]["system"])
                    self.assertEqual("n8n-nodes-base.stopAndError", nodes["End Run As Failed"]["type"])

    def test_http_calls_only_reach_sheets_and_drive(self) -> None:
        allowed = {
            ADD: {("GET", "sheets"), ("PUT", "sheets"), ("GET", "drive")},
            SAVE: {("GET", "drive"), ("POST", "drive"), ("PATCH", "upload")},
            SYNC: {("GET", "sheets"), ("POST", "sheets"), ("GET", "drive")},
            NOTICES: {("GET", "sheets")},
            LISTS: {("GET", "sheets"), ("PUT", "sheets"), ("GET", "drive")},
        }
        prefixes = {"sheets": "https://sheets.googleapis.com/v4/spreadsheets/",
                    "drive": "https://www.googleapis.com/drive/v3/files",
                    "upload": "https://www.googleapis.com/upload/drive/v3/files/"}
        for path, workflow in self.workflows.items():
            seen = set()
            for node in workflow["nodes"]:
                if node["type"] != "n8n-nodes-base.httpRequest":
                    continue
                params = node["parameters"]
                self.assertEqual("googleDriveOAuth2Api", params["nodeCredentialType"], node["name"])
                self.assertIs(True, params["options"]["response"]["response"]["neverError"], node["name"])
                self.assertIs(False, params["options"]["redirect"]["redirect"]["followRedirects"], node["name"])
                host = next(k for k, p in prefixes.items() if p in params["url"])
                seen.add((params["method"], host))
                if host == "sheets" and params["method"] in ("PUT", "POST"):
                    body = params.get("jsonBody", "")
                    query = {q["name"]: q["value"] for q in params.get("queryParameters", {}).get("parameters", [])}
                    self.assertTrue(query.get("valueInputOption") == "RAW" or "batchUpdate" in params["url"], node["name"])
            with self.subTest(path.name):
                self.assertEqual(allowed[path], seen)
        self.assertNotIn("DELETE", json.dumps(list(self.workflows.values())))

    def test_every_drive_call_includes_shared_drives(self) -> None:
        # The queue folders and the AR/AP export folder may be in a shared drive (#538): without these flags Google
        # leaves their files out of a search and answers 404 for them everywhere else.
        searches = {(ADD, "Look For Pending File"), (SAVE, "Find File By Name"), (SYNC, "List Queue Files"),
                    (LISTS, "Find AC2 Files")}
        others = {(ADD, "Download Pending File"), (SAVE, "Create Empty File"), (SAVE, "Write File Content"),
                  (SAVE, "Read File Back"), (SYNC, "Download Queue File"), (LISTS, "Download AC2 File")}
        seen = set()
        for path, workflow in self.workflows.items():
            for node in workflow["nodes"]:
                params = node["parameters"]
                if node["type"] != "n8n-nodes-base.httpRequest" or "/drive/v3/files" not in params["url"]:
                    continue
                seen.add((path, node["name"]))
                pairs = [(q["name"], q["value"]) for q in params["queryParameters"]["parameters"]]
                query = dict(pairs)
                with self.subTest(path.name + ": " + node["name"]):
                    self.assertEqual(len(pairs), len(query), "a parameter is sent twice")
                    self.assertEqual("true", query.get("supportsAllDrives"))
                    is_search = (path, node["name"]) in searches
                    self.assertEqual("true" if is_search else None, query.get("includeItemsFromAllDrives"))
                    self.assertEqual("allDrives" if is_search else None, query.get("corpora"))
                    if is_search:
                        self.assertTrue(query["fields"].startswith("nextPageToken,incompleteSearch,files("), query["fields"])
        self.assertEqual(searches | others, seen)

    def test_schedules(self) -> None:
        sync = self.nodes(self.workflows[SYNC])["Every 15 Minutes"]["parameters"]
        self.assertEqual({"rule": {"interval": [{"field": "minutes", "minutesInterval": 15}]}}, sync)
        notices = self.nodes(self.workflows[NOTICES])["Every Day At 9am"]["parameters"]
        self.assertEqual({"rule": {"interval": [{"field": "days", "triggerAtHour": 9}]}}, notices)
        # Hourly at :45, after the AR/AP export's hourly run (section 3.1 of the #197 plan: "refreshed hourly").
        lists = self.nodes(self.workflows[LISTS])["Every Hour At 45"]["parameters"]
        self.assertEqual({"rule": {"interval": [{"field": "hours", "triggerAtMinute": 45}]}}, lists)


# What Add Row and Sync say about a consignment invoice whose number AutoCount cannot hold (#197 row 162).
NUMBER_TOO_LONG = ("the supplier invoice number has more than 30 characters, the most AutoCount takes, so the poster can never post it."
                   " Ask accounts to key this bill into AutoCount by hand, then ask the automation owner to drop this row.")


class AddRowTests(unittest.TestCase):
    def test_a_match_becomes_a_waiting_row_and_a_pending_file_the_poster_accepts(self) -> None:
        (item,) = out(ADD, "Validate Row Request", [row_request()],
                      {"Approval Settings": [ADD_SETTINGS], "When Called By Another Workflow": [row_request()]})
        row_id = "consign-" + hashlib.sha256(b"Example Consignor-INV-0042").hexdigest()[:16]
        self.assertTrue(item["valid"])
        self.assertEqual(row_id, item["row_id"])
        self.assertRegex(row_id, POSTER_ROW_ID_RE)
        pending = json.loads(item["pending_content"])
        self.assertEqual({"schema", "row_id", "created_at", "payload", "payload_sha256"}, set(pending))
        self.assertEqual("xb.ap_posting.pending.v1", pending["schema"])
        self.assertEqual(canonical_sha(pending["payload"]), pending["payload_sha256"])
        self.assertEqual(pending["payload_sha256"], item["payload_sha256"])
        assert_poster_accepts_payload(self, pending["payload"])
        self.assertEqual({"supplier": "example-consignor", "creditor_name": SUPPLIER, "invoice_no": "INV-0042",
                          "invoice_date": "2026-11-05", "due_date": "2026-11-12", "currency": "SGD",
                          "check_result": "MATCH", "lines": row_request()["lines"], "subtotal": "318.50", "tax": "0.00",
                          "total": "318.50", "pdf_sha256": PDF_SHA,
                          "drive_link": "https://drive.google.com/file/d/" + PDF_ID + "/view"}, pending["payload"])
        self.assertEqual(row_id + ".json", item["pending_name"])
        row = item["sheet_row"]
        self.assertEqual(HEADERS, list(row))
        self.assertEqual(("WAITING", False, False, "", ""), (row["status"], row["approve"], row["undo"], row["ac2_doc_no"], row["note"]))
        self.assertEqual("318.50", row["total"])
        self.assertNotIn("lines", json.dumps(row))

    def test_a_number_over_30_characters_is_marked_before_anyone_ticks_it(self) -> None:
        """#197 row 162: AutoCount takes 30 characters, so accounts key such a bill by hand."""
        for length in (30, 31, 40):
            with self.subTest(length=length):
                request = row_request(invoice_no="N" * length)
                (item,) = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS], "When Called By Another Workflow": [request]})
                assert_poster_accepts_payload(self, json.loads(item["pending_content"])["payload"])
                (found,) = out(ADD, "Find Existing Row", [batch([])], {"Validate Row Request": [item]})
                written = dict(zip(HEADERS, found["row_values"]))
                want = ("number_too_long", "Do not approve: " + NUMBER_TOO_LONG) if length > 30 else ("", "")
                self.assertEqual(("WAITING", False, *want), tuple(written[k] for k in ("status", "approve", "check_flags", "note")))

    def test_no_due_date_leaves_it_out_of_the_payload(self) -> None:
        (item,) = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                         "When Called By Another Workflow": [row_request(due_date="")]})
        self.assertNotIn("due_date", json.loads(item["pending_content"])["payload"])

    def test_the_same_invoice_always_gets_the_same_row_id(self) -> None:
        first = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                       "When Called By Another Workflow": [row_request()]})[0]
        again = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                       "When Called By Another Workflow": [row_request(subtotal="318.51", total="318.51")]})[0]
        self.assertEqual(first["row_id"], again["row_id"])
        self.assertNotEqual(first["payload_sha256"], again["payload_sha256"])

    def test_bad_requests_are_rejected_with_a_fixed_code(self) -> None:
        line = {"item_code": "XB-TENT-2P-001", "qty": "2", "unit_cost": "100"}
        cases = {
            "AP_ROW_KEYS": row_request(sender="billing@example.com"),
            "AP_ROW_SOURCE": row_request(source="SIMBA"),
            "AP_ROW_NOT_MATCH": row_request(check_result="MISMATCH"),
            "AP_ROW_SUPPLIER": row_request(supplier_name="Bad<Name>"),
            "AP_ROW_INVOICE_NO": row_request(invoice_no=" INV-1"),
            "AP_ROW_DATE": row_request(invoice_date="2026-02-30"),
            "AP_ROW_AMOUNT": row_request(total="-1.00"),
            "AP_ROW_PDF_SHA256": row_request(pdf_sha256="AB" * 32),
            "AP_ROW_LINKS": row_request(pdf_file_id="short"),
            "AP_ROW_LINES": row_request(lines=[dict(line, qty="2.12345")]),
            "AP_ROW_LINES_NOT_SUBTOTAL": row_request(lines=[line]),
            "AP_ROW_TOTAL": row_request(total="318.52"),
        }
        bad_code = row_request(lines=[dict(line, item_code="")])
        cases_list = list(cases.items()) + [("AP_ROW_LINES", bad_code), ("AP_ROW_LINES", row_request(lines=[]))]
        for reason, request in cases_list:
            with self.subTest(reason):
                (item,) = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                                 "When Called By Another Workflow": [request]})
                self.assertEqual({"valid": False, "reason": reason}, item)

    def test_placeholder_settings_stop_the_run(self) -> None:
        message = error(ADD, "Validate Row Request", [], {
            "Approval Settings": [dict(ADD_SETTINGS, spreadsheet_id="REPLACE_WITH_AP_APPROVALS_SPREADSHEET_ID!")],
            "When Called By Another Workflow": [row_request()]})
        self.assertTrue(message.startswith("AP_SETTINGS_INVALID"), message)

    def valid(self) -> dict:
        return out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                      "When Called By Another Workflow": [row_request()]})[0]

    def test_a_new_row_goes_under_the_last_row_in_header_order(self) -> None:
        req = self.valid()
        rest = [h for h in HEADERS if h != "note"]
        moved = ["note", *rest, "my own column"]  # columns moved and one added by a person
        answer = batch([sheet_row("consign-aaaaaaaaaaaa0001"), sheet_row("consign-aaaaaaaaaaaa0002")], moved)
        (found,) = out(ADD, "Find Existing Row", [answer], {"Validate Row Request": [req]})
        self.assertFalse(found["row_exists"])
        self.assertEqual(4, found["target_row"])
        # The write covers the approval columns only: the person's own column (T) is never written.
        self.assertEqual("'Approvals'!A4:S4", found["target_range"])
        self.assertEqual("", found["row_values"][0])  # note
        self.assertEqual([req["sheet_row"][h] for h in rest], found["row_values"][1:])

    def test_the_same_invoice_again_finds_its_row(self) -> None:
        req = self.valid()
        (found,) = out(ADD, "Find Existing Row", [batch([sheet_row(req["row_id"])])], {"Validate Row Request": [req]})
        self.assertTrue(found["row_exists"])
        self.assertEqual("name = '" + req["row_id"] + ".json' and '" + FOLDERS["pending"] + "' in parents and trashed = false",
                         found["drive_query"])

    def test_sheet_problems_stop_before_any_write(self) -> None:
        req = self.valid()
        cases = {
            "AP_SHEET_DUPLICATE_ROW": batch([sheet_row(req["row_id"]), sheet_row(req["row_id"])]),
            "AP_SHEET_COLUMNS": batch([], [h for h in HEADERS if h != "undo"]),
            "AP_SHEET_TARGET_NOT_EMPTY": batch([sheet_row("consign-aaaaaaaaaaaa0001"), {"row_id": "", "supplier": "someone typed here"}]),
            "AP_SHEET_READ_FAILED": {"statusCode": 403, "body": {}},
        }
        for code, answer in cases.items():
            with self.subTest(code):
                self.assertTrue(error(ADD, "Find Existing Row", [answer], {"Validate Row Request": [req]}).startswith(code))

    def test_an_existing_row_is_never_changed(self) -> None:
        req = self.valid()
        found = out(ADD, "Find Existing Row", [batch([sheet_row(req["row_id"])])], {"Validate Row Request": [req]})[0]
        same = json.loads(req["pending_content"])
        changed = json.loads(json.dumps(same))
        changed["payload"]["total"] = "999.00"
        changed["payload_sha256"] = canonical_sha(changed["payload"])
        refs = {"Find Existing Row": [found], "Pick Pending File": [{"file_id": "FILE_PENDING_01"}]}
        self.assertEqual([{"outcome": "exists", "reason": "", "row_id": req["row_id"]}],
                         out(ADD, "Compare Pending File", [{"statusCode": 200, "body": json.dumps(same)}], refs))
        self.assertEqual([{"outcome": "held", "reason": "AP_ROW_PAYLOAD_CHANGED", "row_id": req["row_id"]}],
                         out(ADD, "Compare Pending File", [{"statusCode": 200, "body": json.dumps(changed)}], refs))
        damaged = dict(same, payload_sha256="0" * 64)
        self.assertTrue(error(ADD, "Compare Pending File", [{"statusCode": 200, "body": json.dumps(damaged)}], refs)
                        .startswith("AP_PENDING_INVALID"))
        self.assertTrue(error(ADD, "Pick Pending File", [{"statusCode": 200, "body": {"files": []}}], refs)
                        .startswith("AP_PENDING_MISSING"))

    def test_the_row_is_written_only_after_the_pending_file_is_saved(self) -> None:
        req = self.valid()
        found = out(ADD, "Find Existing Row", [batch([])], {"Validate Row Request": [req]})[0]
        refs = {"Find Existing Row": [found]}
        for answer in ({"outcome": "failed", "reason": "AP_DRIVE_VERIFY_FAILED", "file_id": ""},
                       {"outcome": "rejected", "reason": "AP_SAVE_CONTENT", "file_id": ""}):
            self.assertTrue(error(ADD, "Check Pending Saved", [answer], refs).startswith("AP_PENDING_NOT_SAVED: "))
        (passed,) = out(ADD, "Check Pending Saved", [{"outcome": "saved", "reason": "", "file_id": "FILE_X_00001"}], refs)
        self.assertEqual(found, passed)

    def test_the_new_row_must_read_back_exactly(self) -> None:
        req = self.valid()
        found = out(ADD, "Find Existing Row", [batch([])], {"Validate Row Request": [req]})[0]
        put = {"statusCode": 200, "body": {"updatedRows": 1, "updatedCells": 19}}
        refs = {"Find Existing Row": [found], "Write Approval Row": [put]}
        cells = list(found["row_values"])
        while cells and cells[-1] == "":
            cells.pop()  # the Sheets API leaves out empty cells at the end of a row
        self.assertEqual([{"outcome": "added", "reason": "", "row_id": req["row_id"]}],
                         out(ADD, "Check Row Added", [{"statusCode": 200, "body": {"values": [cells]}}], refs))
        raced = list(cells)
        raced[0] = "consign-ffffffffffff0000"
        self.assertTrue(error(ADD, "Check Row Added", [{"statusCode": 200, "body": {"values": [raced]}}], refs)
                        .startswith("AP_SHEET_WRITE_NOT_READ_BACK"))


class SaveQueueFileTests(unittest.TestCase):
    def request(self, **overrides) -> dict:
        request = {"folder_id": FOLDERS["approved"], "file_name": "consign-0123456789abcdef.json",
                   "content": json.dumps({"schema": "xb.ap_posting.undo.v1"}) + "\n"}
        request.update(overrides)
        return request

    def validate(self, request: dict) -> dict:
        return out(SAVE, "Validate Save Request", [], {"When Called By Another Workflow": [request]})[0]

    def test_a_good_request_carries_size_sha256_and_an_exact_query(self) -> None:
        item = self.validate(self.request())
        content = self.request()["content"].encode("utf-8")
        self.assertTrue(item["valid"])
        self.assertEqual(len(content), item["size"])
        self.assertEqual(hashlib.sha256(content).hexdigest(), item["sha256"])
        self.assertEqual("name = 'consign-0123456789abcdef.json' and '" + FOLDERS["approved"]
                         + "' in parents and trashed = false", item["drive_query"])

    def test_bad_requests_write_nothing(self) -> None:
        cases = {
            "AP_SAVE_FOLDER": self.request(folder_id="x' or '1"),
            "AP_SAVE_NAME": self.request(file_name="../evil.json"),
            "AP_SAVE_CONTENT": self.request(content="not json"),
        }
        for reason, request in [*cases.items(), ("AP_SAVE_CONTENT", self.request(content="[1]")),
                                ("AP_SAVE_CONTENT", self.request(content='{"a":"café"}'))]:
            with self.subTest(reason):
                self.assertEqual({"valid": False, "reason": reason}, self.validate(request))

    def test_create_or_replace_and_the_read_back(self) -> None:
        req = self.validate(self.request())
        refs = {"Validate Save Request": [req]}
        one = {"id": "FILE_EXISTING_01", "name": req["file_name"]}
        self.assertIsNone(out(SAVE, "Decide Create Or Update", [{"statusCode": 200, "body": {"files": []}}], refs)[0]["file_id"])
        self.assertEqual("FILE_EXISTING_01", out(SAVE, "Decide Create Or Update",
                                                 [{"statusCode": 200, "body": {"files": [one]}}], refs)[0]["file_id"])
        self.assertTrue(error(SAVE, "Decide Create Or Update", [{"statusCode": 200, "body": {"files": [one, dict(one, id="FILE_OTHER_0002")]}}],
                              refs).startswith("AP_QUEUE_FILE_DUPLICATE"))
        put = {"statusCode": 200, "body": {"id": "FILE_EXISTING_01"}}
        back = {"id": "FILE_EXISTING_01", "name": req["file_name"], "parents": [FOLDERS["approved"]], "size": str(req["size"]),
                "trashed": False, "sha256Checksum": req["sha256"]}
        refs = {"Validate Save Request": [req], "Write File Content": [put]}
        self.assertEqual([{"outcome": "saved", "reason": "", "file_id": "FILE_EXISTING_01"}],
                         out(SAVE, "Check File Saved", [{"statusCode": 200, "body": back}], refs))
        self.assertIn("checksum", error(SAVE, "Check File Saved", [{"statusCode": 200, "body": dict(back, sha256Checksum="0" * 64)}], refs))

    def test_a_read_back_without_a_checksum_is_refused(self) -> None:
        # Google may answer without sha256Checksum: the stored bytes are then not proven, so the file is not "saved".
        class LeavesOutTheChecksum(FakeDrive):
            answer: dict = {}

            def request(self, method: str, url: str, query: dict, body: bytes | None) -> dict:
                reply = super().request(method, url, query, body)
                if "sha256Checksum" in query.get("fields", ""):
                    del reply["body"]["sha256Checksum"]
                    reply["body"].update(self.answer)
                return reply

        request = self.request()
        for label, answer in (("no field", {}), ("null", {"sha256Checksum": None}), ("empty", {"sha256Checksum": ""})):
            with self.subTest(label):
                drive = LeavesOutTheChecksum({FOLDERS["approved"]: False})
                drive.answer = answer
                end, (item,) = run_branch(SAVE, "Validate Save Request", [request],
                                          {"When Called By Another Workflow": [request]}, drive)
                self.assertEqual(("Return Failed", "failed", "AP_DRIVE_VERIFY_FAILED"), (end, item["outcome"], item["reason"]))


# ------------------------------------------------------------------------------------------------ Sync
SYNC_SETTINGS = {"spreadsheet_id": SHEET_ID, "sheet_tab": "Approvals", "suppliers_tab": "Suppliers", "lists_tab": "Lists",
                 **{k + "_folder_id": v for k, v in FOLDERS.items()}}


def queue_file(kind: str, row_id: str, modified_ms: int, file_id: str | None = None) -> dict:
    return {"id": file_id or ("F_" + kind + "_" + row_id[-6:]), "name": row_id + ".json", "parents": [FOLDERS[kind]],
            "modifiedTime": iso_z(modified_ms), "size": "947"}


def pending_for(row_id: str) -> dict:
    request = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                    "When Called By Another Workflow": [row_request()]})[0]
    pending = json.loads(request["pending_content"])
    pending["row_id"] = row_id
    return pending


def result_file(row_id: str, status: str, at_ms: int, reason: str = "", doc: str = "", would: str | None = None,
                approved_at: str | None = None, requested_at: str | None = None, retry: str | None = "") -> dict:
    """A result file as the AutoCount poster writes it: an approval's answer echoes that approval's approved_at, an
    undo's answer (CANCELLED, or POSTED with an undo_* reason) the undo's requested_at. None: an older poster that
    echoes nothing. A HELD answer says retry "auto" (a guard hold, tried again on every run) or "new_tick" (AutoCount
    or the bridge refused it: only a new tick tries again): a HELD result must name it, because which one depends on
    the poster's reason (G2 #444 R2-6: a default let tests build results the poster never writes). retry=None leaves
    the field out (an invalid file)."""
    if status == "HELD" and retry == "":
        raise ValueError("a HELD result needs retry='auto', retry='new_tick' or retry=None")
    result = {"schema": "xb.ap_posting.result.v1", "row_id": row_id, "status": status, "ac2_doc_no": doc or None,
              "reason": reason or None, "book": "TEST BOOK", "dry_run": status == "DRY_RUN", "payload_sha256": "0" * 64,
              "at": sgt(at_ms)}
    if status == "HELD" and retry is not None:
        result["retry"] = retry
    if would:
        result["would"] = would
    if approved_at is not None:
        result["approved_at"] = approved_at
    if requested_at is not None:
        result["requested_at"] = requested_at
    return result


def approved_file(row_id: str, approved_ms: int) -> dict:
    pending = pending_for(row_id)
    return {"schema": "xb.ap_posting.approved.v1", "row_id": row_id, "approved_at": sgt(approved_ms),
            "payload": pending["payload"], "payload_sha256": pending["payload_sha256"]}


def undo_file(row_id: str, requested_ms: int) -> dict:
    return {"schema": "xb.ap_posting.undo.v1", "row_id": row_id, "requested_at": sgt(requested_ms)}


class SyncRound:
    """Runs one sync the way the workflow does: Plan Sync, the downloads, Decide Changes, the file writes (all saved
    unless told otherwise), Build Sheet Update."""

    def __init__(self, rows: list[dict], files: list[dict], contents: dict, headers: list[str] = HEADERS,
                 saved: bool = True, now_ms: int = NOW_MS, suppliers: list[dict] | None = None,
                 lists: list[dict] | None = None, tab_values: dict | None = None) -> None:
        self.answer = sheet(rows, headers)
        listing = {"statusCode": 200, "body": {"files": files}}
        refs = {"Approval Settings": [SYNC_SETTINGS],
                "Read Approval Sheet": [batch(rows, headers, suppliers, lists, tab_values)]}
        (self.plan,) = out(SYNC, "Plan Sync", [listing], refs, now_ms)
        downloads = out(SYNC, "One Item Per Download", [self.plan], now_ms=now_ms)
        answers = [{"statusCode": 200, "body": json.dumps(contents[d["file_id"]])} if d.get("file_id") in contents
                   else {"statusCode": 404, "body": ""} for d in downloads] if not downloads[0].get("none") else downloads
        refs.update({"Plan Sync": [self.plan], "One Item Per Download": downloads})
        (self.decided,) = out(SYNC, "Decide Changes", answers, refs, now_ms)
        writes = out(SYNC, "One Item Per File Write", [self.decided], now_ms=now_ms)
        saves = writes if writes[0].get("none") else [
            {"outcome": "saved" if saved else "failed", "reason": "" if saved else "AP_DRIVE_VERIFY_FAILED", "file_id": "X"}
            for _ in writes]
        (self.built,) = out(SYNC, "Build Sheet Update", saves, {"Decide Changes": [self.decided],
                                                                "One Item Per File Write": writes}, now_ms)
        self.writes = [] if writes[0].get("none") else writes

    def update(self, row_id: str) -> dict | None:
        """The values this run writes for a row, by automation column name, or None."""
        found = [u for u in self.built["check"] if u["row_id"] == row_id]
        return found[0]["set"] if found else None

    def codes(self) -> list[str]:
        return sorted(p["code"] for p in self.built["problems"])


class SyncTests(unittest.TestCase):
    ROW = "consign-0123456789ab0001"

    def test_an_approve_tick_writes_the_approved_file_the_poster_accepts(self) -> None:
        pending = pending_for(self.ROW)
        files = [queue_file("pending", self.ROW, NOW_MS - 90 * MINUTE)]
        sync = SyncRound([sheet_row(self.ROW, approve=True)], files, {files[0]["id"]: pending})
        self.assertEqual([{"purpose": "pending", "row_id": self.ROW, "file_id": files[0]["id"]}], self.plan_downloads(sync))
        (write,) = sync.writes
        self.assertEqual(("approved", FOLDERS["approved"], self.ROW + ".json"), (write["kind"], write["folder_id"], write["file_name"]))
        approved = json.loads(write["content"])
        assert_poster_accepts_approved(self, approved)
        self.assertEqual(pending["payload"], approved["payload"])
        self.assertEqual(pending["payload_sha256"], approved["payload_sha256"])
        self.assertEqual(sgt(NOW_MS), approved["approved_at"])
        self.assertEqual({"status": "APPROVED", "status_at": sgt(NOW_MS), "ac2_doc_no": "",
                          "note": "Approved: the poster picks it up on its next run."}, sync.update(self.ROW))
        self.assertEqual([], sync.codes())

    @staticmethod
    def plan_downloads(sync: SyncRound) -> list[dict]:
        return sync.plan["downloads"]

    def test_an_approved_file_already_written_is_reused_not_rewritten(self) -> None:
        files = [queue_file("pending", self.ROW, NOW_MS - 90 * MINUTE), queue_file("approved", self.ROW, NOW_MS - 20 * MINUTE)]
        sync = SyncRound([sheet_row(self.ROW, approve=True, status_at=sgt(NOW_MS - 30 * MINUTE))], files, {
            files[0]["id"]: pending_for(self.ROW), files[1]["id"]: approved_file(self.ROW, NOW_MS - 20 * MINUTE)})
        self.assertEqual(["approved", "pending"], sorted(d["purpose"] for d in sync.plan["downloads"]))
        self.assertEqual([], sync.writes)
        self.assertEqual({"status": "APPROVED", "status_at": sgt(NOW_MS - 20 * MINUTE), "ac2_doc_no": "",
                          "note": "Approved: the poster picks it up on its next run."}, sync.update(self.ROW))

    def test_a_status_is_not_written_when_its_file_was_not_saved(self) -> None:
        files = [queue_file("pending", self.ROW, NOW_MS - 90 * MINUTE)]
        sync = SyncRound([sheet_row(self.ROW, approve=True)], files, {files[0]["id"]: pending_for(self.ROW)}, saved=False)
        self.assertIsNone(sync.update(self.ROW))
        self.assertEqual(["AP_QUEUE_FILE_NOT_SAVED"], sync.codes())

    def test_a_missing_or_damaged_pending_file_is_never_approved(self) -> None:
        sync = SyncRound([sheet_row(self.ROW, approve=True)], [], {})
        self.assertEqual([], sync.writes)
        self.assertEqual("WAITING", sync.update(self.ROW)["status"])
        self.assertEqual(["AP_PENDING_MISSING"], sync.codes())
        damaged = pending_for(self.ROW)
        damaged["payload"]["total"] = "1.00"
        files = [queue_file("pending", self.ROW, NOW_MS - 90 * MINUTE)]
        sync = SyncRound([sheet_row(self.ROW, approve=True)], files, {files[0]["id"]: damaged})
        self.assertEqual([], sync.writes)
        self.assertEqual(["AP_PENDING_INVALID"], sync.codes())

    def test_both_boxes_or_a_late_tick_do_nothing_but_a_note(self) -> None:
        sync = SyncRound([sheet_row(self.ROW, approve=True, undo=True),
                          sheet_row("consign-0123456789ab0002", undo=True),
                          sheet_row("consign-0123456789ab0003", status="APPROVED", approve=True, undo=True)], [], {})
        self.assertEqual([], sync.writes)
        self.assertEqual("Approve and Undo are both ticked: clear Undo to approve.", sync.update(self.ROW)["note"])
        self.assertEqual("Undo works only on a posted invoice: clear Undo.", sync.update("consign-0123456789ab0002")["note"])
        self.assertIsNone(sync.update("consign-0123456789ab0003"))
        self.assertEqual([], sync.codes())

    def test_poster_results_are_copied_into_the_row(self) -> None:
        rows, files, contents, expected = [], [], {}, {}
        cases = [
            ("POSTED", {"doc": "PI-00123"}, ("POSTED", "PI-00123", "Posted into AutoCount.")),
            ("HELD", {"reason": "supplier_not_mapped,item_not_found", "retry": "auto"},
             ("HELD", "", "Held (supplier_not_mapped,item_not_found): the poster tries it again on every run and posts it"
                      " once the cause is fixed. No need to tick again.")),
            # VM proof r10: AutoCount refuses a number a cancelled PI holds, so the note says what to do instead of "fix it"
            ("HELD", {"reason": "item_not_found,supplier_invoice_no_used_by_cancelled", "retry": "auto"},
             ("HELD", "", "Held (item_not_found,supplier_invoice_no_used_by_cancelled): a cancelled PI in AutoCount still holds this"
                      " supplier invoice number, so it cannot be posted again under the same number. Ask accounts to key it into"
                      " AutoCount by hand with a suffix on the supplier invoice number (for example -R1), then ask the automation"
                      " owner to drop this row.")),
            # #197 row 162: the number never gets shorter, so the note never promises a post
            ("HELD", {"reason": "invoice_no_too_long,supplier_not_mapped", "retry": "auto"},
             ("HELD", "", "Held (invoice_no_too_long,supplier_not_mapped): " + NUMBER_TOO_LONG)),
            # G2 #444 F1: AutoCount or the bridge refused it, so the poster never tries this approval again
            ("HELD", {"reason": "ac2_refused_other", "retry": "new_tick"},
             ("HELD", "", "Not posted (ac2_refused_other): the poster does not try this approval again by itself. Fix the cause"
                      " (ask accounts if unsure), then clear Approve in the Sheet: the row goes back to WAITING and can be"
                      " approved again.")),
            ("DRY_RUN", {"would": "post"}, ("DRY_RUN", "", "Dry run: would post. Nothing was posted.")),
            ("DRY_RUN", {"would": "hold", "reason": "total_mismatch"},
             ("DRY_RUN", "", "Dry run: would hold (total_mismatch). Nothing was posted.")),
            ("POSTED", {"doc": "PI-00124", "reason": "pdf_attach_failed"},
             ("POSTED", "PI-00124", "Posted, but check this PI in AutoCount (pdf_attach_failed).")),
        ]
        for index, (status, extra, want) in enumerate(cases):
            row_id = "consign-0123456789ab%04d" % (index + 10)
            rows.append(sheet_row(row_id, status="APPROVED", approve=True, status_at=sgt(NOW_MS - 40 * MINUTE)))
            files.append(queue_file("approved", row_id, NOW_MS - 40 * MINUTE))
            contents[files[-1]["id"]] = approved_file(row_id, NOW_MS - 40 * MINUTE)
            files.append(queue_file("results", row_id, NOW_MS - 10 * MINUTE))
            contents[files[-1]["id"]] = result_file(row_id, status, NOW_MS - 10 * MINUTE, approved_at=sgt(NOW_MS - 40 * MINUTE),
                                                    **extra)
            expected[row_id] = want
        sync = SyncRound(rows, files, contents)
        for row_id, (status, doc, note) in expected.items():
            with self.subTest(row_id):
                self.assertEqual({"status": status, "status_at": sgt(NOW_MS), "ac2_doc_no": doc, "note": note},
                                 sync.update(row_id))
        self.assertEqual([], sync.codes())

    def test_an_old_result_is_not_read_again(self) -> None:
        files = [queue_file("results", self.ROW, NOW_MS - 60 * MINUTE)]
        sync = SyncRound([sheet_row(self.ROW, status="HELD", approve=True, status_at=sgt(NOW_MS - 50 * MINUTE))], files, {})
        self.assertEqual([], sync.plan["downloads"])
        self.assertIsNone(sync.update(self.ROW))

    def test_a_cancelled_row_stays_cancelled(self) -> None:
        # G2 #444 L2: AutoCount keeps the supplier invoice number on the cancelled PI, so a new Approve would only be
        # held (supplier_invoice_no_used_by_cancelled): the row is never offered as "ready to approve again".
        for approve in (False, True):
            with self.subTest(approve=approve):
                sync = SyncRound([sheet_row(self.ROW, status="CANCELLED", approve=approve, note="x", ac2_doc_no="PI-1")], [], {})
                self.assertIsNone(sync.update(self.ROW))
                self.assertEqual([], sync.writes)

    def test_a_held_result_must_say_whether_the_poster_retries(self) -> None:
        files = [queue_file("approved", self.ROW, NOW_MS - 40 * MINUTE), queue_file("results", self.ROW, NOW_MS - 10 * MINUTE)]
        for retry in (None, "later"):
            with self.subTest(retry=retry):
                contents = {files[0]["id"]: approved_file(self.ROW, NOW_MS - 40 * MINUTE),
                            files[1]["id"]: result_file(self.ROW, "HELD", NOW_MS - 10 * MINUTE, reason="ac2_refused_other",
                                                        approved_at=sgt(NOW_MS - 40 * MINUTE), retry=retry)}
                sync = SyncRound([sheet_row(self.ROW, status="APPROVED", approve=True, status_at=sgt(NOW_MS - 40 * MINUTE))],
                                 files, contents)
                self.assertIsNone(sync.update(self.ROW))
                self.assertEqual(["AP_RESULT_FILE_INVALID"], sync.codes())

    def test_a_refused_approval_can_be_ticked_again(self) -> None:
        # G2 #444 F1: a HELD row the poster never tries again (retry "new_tick") goes back to WAITING once Approve is
        # cleared, and the next Approve writes a new approved file with a new approved_at.
        t1 = NOW_MS - 30 * MINUTE
        pending = pending_for(self.ROW)
        files = [queue_file("pending", self.ROW, NOW_MS - 90 * MINUTE), queue_file("approved", self.ROW, t1),
                 queue_file("results", self.ROW, NOW_MS - 10 * MINUTE)]
        contents = {files[0]["id"]: pending, files[1]["id"]: approved_file(self.ROW, t1),
                    files[2]["id"]: result_file(self.ROW, "HELD", NOW_MS - 10 * MINUTE, reason="ac2_refused_other",
                                                approved_at=sgt(t1), retry="new_tick")}
        held = SyncRound([sheet_row(self.ROW, status="APPROVED", status_at=sgt(t1), approve=True)], files, contents)
        note = held.update(self.ROW)["note"]
        self.assertTrue(note.startswith("Not posted (ac2_refused_other): "), note)
        self.assertNotIn("No need to tick again", note)
        # Approve still ticked: the row stays HELD and nothing is written.
        later = sgt(NOW_MS - 5 * MINUTE)
        ticked = SyncRound([sheet_row(self.ROW, status="HELD", status_at=later, approve=True, note=note)], files, contents)
        self.assertEqual(([], None), (ticked.writes, ticked.update(self.ROW)))
        # Approve cleared: back to WAITING.
        cleared = SyncRound([sheet_row(self.ROW, status="HELD", status_at=later, note=note)], files, contents)
        self.assertEqual({"status": "WAITING", "status_at": sgt(NOW_MS), "ac2_doc_no": "",
                          "note": "Ready to approve again (last try not posted: ac2_refused_other): tick Approve once the cause is fixed."}, cleared.update(self.ROW))
        self.assertEqual([], cleared.writes)
        # Approve ticked again on the WAITING row: a new approved file with a new approved_at.
        again = SyncRound([sheet_row(self.ROW, status="WAITING", status_at=sgt(NOW_MS - 2 * MINUTE), approve=True,
                                     note="Ready to approve again (last try not posted: ac2_refused_other): tick Approve once the cause is fixed.")], files, contents)
        (write,) = again.writes
        approved = json.loads(write["content"])
        self.assertEqual(sgt(NOW_MS), approved["approved_at"])
        self.assertNotEqual(sgt(t1), approved["approved_at"])
        assert_poster_accepts_approved(self, approved)
        self.assertEqual("APPROVED", again.update(self.ROW)["status"])
        self.assertEqual([], again.codes())

    def test_a_refusal_on_a_row_already_cleared_keeps_its_reason(self) -> None:
        # G2 #444 R2-4: Approve cleared on an APPROVED row, then the refusal arrives: the same run copies the HELD note
        # and moves the row to WAITING. The reason codes must stay in the note (no alert is raised for a refusal).
        t1 = NOW_MS - 30 * MINUTE
        files = [queue_file("approved", self.ROW, t1), queue_file("results", self.ROW, NOW_MS - 10 * MINUTE)]
        contents = {files[0]["id"]: approved_file(self.ROW, t1),
                    files[1]["id"]: result_file(self.ROW, "HELD", NOW_MS - 10 * MINUTE, reason="ac2_refused_other,period_closed",
                                                approved_at=sgt(t1), retry="new_tick")}
        sync = SyncRound([sheet_row(self.ROW, status="APPROVED", status_at=sgt(t1))], files, contents)
        self.assertEqual({"status": "WAITING", "status_at": sgt(NOW_MS), "ac2_doc_no": "",
                          "note": "Ready to approve again (last try not posted: ac2_refused_other,period_closed): tick"
                                  " Approve once the cause is fixed."}, sync.update(self.ROW))
        self.assertEqual(([], []), (sync.writes, sync.codes()))
        # A note edited by hand that still starts "Not posted (" is offered again, with the plain note.
        edited = SyncRound([sheet_row(self.ROW, status="HELD", status_at=sgt(NOW_MS - 5 * MINUTE),
                                      note="Not posted (see accounts)")], [], {})
        self.assertEqual("Ready to approve again: tick Approve once the cause is fixed.", edited.update(self.ROW)["note"])

    def test_a_held_row_stays_held_and_a_new_tick_writes_nothing(self) -> None:
        # A guard hold (retry "auto"): the poster keeps the approval and tries it again on every run, so the row is
        # never offered for a second approval (G2 #449 finding 3: a second approved file could post after an Undo).
        files = [queue_file("pending", self.ROW, NOW_MS - 90 * MINUTE), queue_file("approved", self.ROW, NOW_MS - 60 * MINUTE)]
        contents = {files[0]["id"]: pending_for(self.ROW)}
        for approve in (False, True):
            with self.subTest(approve=approve):
                sync = SyncRound([sheet_row(self.ROW, status="HELD", approve=approve, note="Held (x)",
                                            status_at=sgt(NOW_MS - 50 * MINUTE))], files, contents)
                self.assertEqual([], sync.plan["downloads"])
                self.assertEqual([], sync.writes)
                self.assertIsNone(sync.update(self.ROW))
                self.assertEqual([], sync.codes())

    def test_a_retick_on_a_row_back_to_waiting_writes_a_new_approved_file(self) -> None:
        # G2 #449 finding 2 (mutant M06): the approved file left from the earlier (refused) approval is older than the
        # row's WAITING status, so it is not reused: a new file with a new approved_at is written.
        old = NOW_MS - 120 * MINUTE
        pending = pending_for(self.ROW)
        files = [queue_file("pending", self.ROW, NOW_MS - 200 * MINUTE), queue_file("approved", self.ROW, old)]
        sync = SyncRound([sheet_row(self.ROW, approve=True, status_at=sgt(NOW_MS - 30 * MINUTE),
                                    note="Ready to approve again (last try not posted: ac2_refused_other): tick Approve once the cause is fixed.")],
                         files, {files[0]["id"]: pending, files[1]["id"]: approved_file(self.ROW, old)})
        self.assertEqual([{"purpose": "pending", "row_id": self.ROW, "file_id": files[0]["id"]}], sync.plan["downloads"])
        self.assertEqual({}, sync.plan["approved_since"])
        (write,) = sync.writes
        approved = json.loads(write["content"])
        self.assertEqual(sgt(NOW_MS), approved["approved_at"])
        self.assertNotEqual(sgt(old), approved["approved_at"])
        assert_poster_accepts_approved(self, approved)
        self.assertEqual(("APPROVED", sgt(NOW_MS)), (sync.update(self.ROW)["status"], sync.update(self.ROW)["status_at"]))

    def test_a_waiting_row_takes_no_result_and_a_new_pi_raises_an_alert(self) -> None:
        files = [queue_file("approved", self.ROW, NOW_MS - 120 * MINUTE), queue_file("results", self.ROW, NOW_MS - 10 * MINUTE)]
        row = sheet_row(self.ROW, status="WAITING", status_at=sgt(NOW_MS - 12 * MINUTE))
        approval = sgt(NOW_MS - 120 * MINUTE)
        contents = {files[0]["id"]: approved_file(self.ROW, NOW_MS - 120 * MINUTE)}
        held = SyncRound([row], files, dict(contents, **{files[1]["id"]: result_file(
            self.ROW, "HELD", NOW_MS - 10 * MINUTE, reason="x_y", approved_at=approval, retry="auto")}))
        self.assertIsNone(held.update(self.ROW))
        self.assertEqual([], held.codes())
        posted = SyncRound([row], files, dict(contents, **{files[1]["id"]: result_file(
            self.ROW, "POSTED", NOW_MS - 10 * MINUTE, doc="PI-9", approved_at=approval)}))
        self.assertIsNone(posted.update(self.ROW))
        self.assertEqual(["AP_RESULT_POSTED_AFTER_UNDO"], posted.codes())

    def test_trace_a_a_reapproval_held_again_is_copied_only_for_its_own_key(self) -> None:
        # G2 #449 trace A: a second approval (K2) held for the same reason as the first (K1). The poster's answer
        # to K2 echoes K2 and is copied; an answer that echoes K1, or nothing (an older poster), is never copied.
        k1, k2 = NOW_MS - 300 * MINUTE, NOW_MS - 40 * MINUTE
        files = [queue_file("approved", self.ROW, k2), queue_file("results", self.ROW, NOW_MS - 10 * MINUTE)]
        row = sheet_row(self.ROW, status="APPROVED", approve=True, status_at=sgt(k2), note="Approved: the poster picks it up on its next run.")
        contents = {files[0]["id"]: approved_file(self.ROW, k2)}

        def answered(**echo) -> SyncRound:
            result = result_file(self.ROW, "HELD", NOW_MS - 10 * MINUTE, reason="supplier_not_mapped", retry="auto", **echo)
            return SyncRound([row], files, dict(contents, **{files[1]["id"]: result}))

        own = answered(approved_at=sgt(k2))
        self.assertEqual(["approved", "result"], sorted(d["purpose"] for d in own.plan["downloads"]))
        self.assertEqual("HELD", own.update(self.ROW)["status"])
        self.assertEqual([], own.codes())
        for name, echo in (("first approval", {"approved_at": sgt(k1)}), ("older poster", {}),
                           ("undo key only", {"requested_at": sgt(k2)})):
            with self.subTest(name):
                other = answered(**echo)
                self.assertIsNone(other.update(self.ROW))
                self.assertEqual(["AP_RESULT_KEY_MISMATCH"], other.codes())
        bad = answered(approved_at="not a time")
        self.assertIsNone(bad.update(self.ROW))
        self.assertEqual(["AP_RESULT_FILE_INVALID"], bad.codes())
        # The approved file gone or unreadable: no current approval, so nothing is copied.
        gone = SyncRound([row], [files[1]], {files[1]["id"]: result_file(self.ROW, "HELD", NOW_MS - 10 * MINUTE,
                                                                          reason="x", approved_at=sgt(k2), retry="auto")})
        self.assertIsNone(gone.update(self.ROW))
        self.assertEqual(["AP_RESULT_KEY_MISMATCH"], gone.codes())
        keyless = SyncRound([row], [files[1]], {files[1]["id"]: result_file(self.ROW, "HELD", NOW_MS - 10 * MINUTE, reason="x", retry="auto")})
        self.assertIsNone(keyless.update(self.ROW))
        self.assertEqual(["AP_RESULT_KEY_MISMATCH"], keyless.codes())

    def test_a_reapproved_row_waits_past_the_last_cancel_answer(self) -> None:
        # After a cancel and a new approval (K2), the result file still holds the cancel answer to U1 until the
        # poster answers K2: the row stays APPROVED, with no alert.
        k2, u1 = NOW_MS - 12 * MINUTE, NOW_MS - 100 * MINUTE
        for status in ("APPROVED", "WAITING", "HELD"):
            with self.subTest(status):
                # A WAITING row has no new approval: its file is still the first one. (One as new as the row was sent: row 50 of #197.)
                approval = u1 - 20 * MINUTE if status == "WAITING" else k2
                files = [queue_file("approved", self.ROW, approval), queue_file("undo", self.ROW, u1),
                         queue_file("results", self.ROW, NOW_MS - 14 * MINUTE)]
                contents = {files[0]["id"]: approved_file(self.ROW, approval), files[1]["id"]: undo_file(self.ROW, u1),
                            files[2]["id"]: result_file(self.ROW, "CANCELLED", NOW_MS - 14 * MINUTE, doc="PI-EX101", requested_at=sgt(u1))}
                sync = SyncRound([sheet_row(self.ROW, status=status, approve=status != "WAITING", status_at=sgt(k2))], files, contents)
                self.assertIn("result", [d["purpose"] for d in sync.plan["downloads"]])
                self.assertIsNone(sync.update(self.ROW))
                self.assertEqual([], sync.codes())

    def test_trace_c_a_posting_after_an_undo_is_never_copied_over_the_row(self) -> None:
        # G2 #449 trace C: K1 posted PI-EX101 while a second approval K2 was written. The row (APPROVED for K2)
        # never takes K1's POSTED answer; once PI-EX101 is cancelled, a POSTED PI-EX102 for K2 is not copied onto the
        # CANCELLED row: it raises an alert.
        k1, k2, u1 = NOW_MS - 300 * MINUTE, NOW_MS - 200 * MINUTE, NOW_MS - 100 * MINUTE
        approved = queue_file("approved", self.ROW, k2)
        undo = queue_file("undo", self.ROW, u1)
        result = queue_file("results", self.ROW, NOW_MS - 10 * MINUTE)
        contents = {approved["id"]: approved_file(self.ROW, k2), undo["id"]: undo_file(self.ROW, u1)}
        waiting_k2 = sheet_row(self.ROW, status="APPROVED", approve=True, status_at=sgt(k2))
        first = SyncRound([waiting_k2], [approved, result], dict(contents, **{result["id"]: result_file(
            self.ROW, "POSTED", NOW_MS - 10 * MINUTE, doc="PI-EX101", approved_at=sgt(k1))}))
        self.assertIsNone(first.update(self.ROW))
        self.assertEqual(["AP_RESULT_KEY_MISMATCH"], first.codes())
        cancelled = sheet_row(self.ROW, status="CANCELLED", approve=True, undo=True, ac2_doc_no="PI-EX101",
                              status_at=sgt(NOW_MS - 30 * MINUTE), note="Cancelled in AutoCount.")
        second = SyncRound([cancelled], [approved, undo, result], dict(contents, **{result["id"]: result_file(
            self.ROW, "POSTED", NOW_MS - 10 * MINUTE, doc="PI-EX102", approved_at=sgt(k2))}))
        self.assertEqual(["AP_RESULT_POSTED_AFTER_UNDO"], second.codes())
        self.assertIsNone(second.update(self.ROW))
        # The cancel answer itself, repeated, changes nothing.
        again = SyncRound([cancelled], [approved, undo, result], dict(contents, **{result["id"]: result_file(
            self.ROW, "CANCELLED", NOW_MS - 10 * MINUTE, doc="PI-EX101", requested_at=sgt(u1))}))
        self.assertEqual([], again.codes())
        self.assertEqual("CANCELLED", (again.update(self.ROW) or cancelled)["status"])

    def test_trace_d_a_retried_undo_refused_again_is_copied_for_its_own_key(self) -> None:
        # G2 #449 trace D: a second undo (U2) refused for the same reason as the first (U1).
        u1, u2 = NOW_MS - 200 * MINUTE, NOW_MS - 20 * MINUTE
        undo = queue_file("undo", self.ROW, u2)
        result = queue_file("results", self.ROW, NOW_MS - 10 * MINUTE)
        asked = sheet_row(self.ROW, status="UNDO_REQUESTED", approve=True, undo=True, ac2_doc_no="PI-00123",
                          status_at=sgt(u2), note="Undo asked: the poster cancels the PI on its next run.")
        contents = {undo["id"]: undo_file(self.ROW, u2)}

        def answered(requested_at: str | None) -> SyncRound:
            return SyncRound([asked], [undo, result], dict(contents, **{result["id"]: result_file(
                self.ROW, "POSTED", NOW_MS - 10 * MINUTE, doc="PI-00123", reason="undo_paid", requested_at=requested_at)}))

        own = answered(sgt(u2))
        self.assertEqual(["result", "undo"], sorted(d["purpose"] for d in own.plan["downloads"]))
        self.assertTrue(own.update(self.ROW)["note"].startswith("Undo refused (undo_paid)"))
        self.assertEqual([], own.codes())
        for name, key in (("first undo", sgt(u1)), ("older poster", None)):
            with self.subTest(name):
                other = answered(key)
                self.assertIsNone(other.update(self.ROW))
                self.assertEqual(["AP_RESULT_KEY_MISMATCH"], other.codes())

    def test_a_stored_invoice_must_be_this_rows_matched_invoice(self) -> None:
        # G2 #449 finding 4: the stored invoice is re-checked before an approved file is written.
        files = [queue_file("pending", self.ROW, NOW_MS - 90 * MINUTE)]
        good = pending_for(self.ROW)
        self.assertEqual("MATCH", good["payload"]["check_result"])
        not_match = json.loads(json.dumps(good))
        not_match["payload"]["check_result"] = "MISMATCH"
        not_match["payload_sha256"] = canonical_sha(not_match["payload"])
        cases = {"check result": not_match, "row id": dict(good, row_id="consign-0123456789ab0099"),
                 "schema": dict(good, schema="xb.ap_posting.pending.v2")}
        for name, pending in cases.items():
            with self.subTest(name):
                sync = SyncRound([sheet_row(self.ROW, approve=True)], files, {files[0]["id"]: pending})
                self.assertEqual([], sync.writes)
                self.assertEqual(["AP_PENDING_INVALID"], sync.codes())

    def test_undo_flow(self) -> None:
        posted = sheet_row(self.ROW, status="POSTED", ac2_doc_no="PI-00123", note="Posted into AutoCount.", approve=True)
        # Undo ticked: undo file, then UNDO_REQUESTED.
        sync = SyncRound([dict(posted, undo=True)], [], {})
        (write,) = sync.writes
        undo = json.loads(write["content"])
        self.assertEqual({"schema": "xb.ap_posting.undo.v1", "row_id": self.ROW, "requested_at": sgt(NOW_MS)}, undo)
        self.assertEqual((FOLDERS["undo"], "UNDO_REQUESTED", "PI-00123"),
                         (write["folder_id"], sync.update(self.ROW)["status"], sync.update(self.ROW)["ac2_doc_no"]))
        # UNDO_REQUESTED waits past the old POSTED answer, takes CANCELLED or a refusal for its own undo.
        k1, u1 = NOW_MS - 60 * MINUTE, NOW_MS - 12 * MINUTE
        asked = sheet_row(self.ROW, status="UNDO_REQUESTED", status_at=sgt(u1), ac2_doc_no="PI-00123",
                          approve=True, undo=True)
        files = [queue_file("results", self.ROW, NOW_MS - 10 * MINUTE), queue_file("approved", self.ROW, k1),
                 queue_file("undo", self.ROW, u1)]
        keys = {files[1]["id"]: approved_file(self.ROW, k1), files[2]["id"]: undo_file(self.ROW, u1)}
        old = SyncRound([asked], files, dict(keys, **{files[0]["id"]: result_file(
            self.ROW, "POSTED", NOW_MS - 15 * MINUTE, doc="PI-00123", approved_at=sgt(k1))}))
        self.assertIsNone(old.update(self.ROW))
        self.assertEqual([], old.codes())
        done = SyncRound([asked], files, dict(keys, **{files[0]["id"]: result_file(
            self.ROW, "CANCELLED", NOW_MS - 10 * MINUTE, doc="PI-00123", requested_at=sgt(u1))}))
        self.assertEqual(("CANCELLED", "Cancelled in AutoCount. AutoCount keeps this supplier invoice number on the cancelled PI and"
                                       " refuses it again, so a new Approve is held: to re-enter the invoice, ask accounts to key it"
                                       " in by hand with a suffix on the number."),
                         (done.update(self.ROW)["status"], done.update(self.ROW)["note"]))
        refused = SyncRound([asked], files, dict(keys, **{files[0]["id"]: result_file(
            self.ROW, "POSTED", NOW_MS - 10 * MINUTE, doc="PI-00123", reason="undo_paid", requested_at=sgt(u1))}))
        note = refused.update(self.ROW)["note"]
        self.assertTrue(note.startswith("Undo refused (undo_paid)"), note)
        self.assertEqual([], refused.writes)  # no second undo file while Undo stays ticked
        # Undo cleared: the note goes back; ticking it again asks again.
        cleared = SyncRound([dict(posted, note=note)], [], {})
        self.assertEqual("Posted into AutoCount.", cleared.update(self.ROW)["note"])

    def test_problems_skip_their_row_and_raise_one_alert(self) -> None:
        dup = "consign-0123456789ab0009"
        bad = "consign-0123456789ab0008"
        files = [queue_file("results", bad, NOW_MS - 10 * MINUTE)]
        sync = SyncRound([sheet_row(dup, approve=True), sheet_row(dup), sheet_row("Not An Id"),
                          sheet_row(bad, status="APPROVED", status_at=sgt(NOW_MS - 20 * MINUTE)),
                          sheet_row("consign-0123456789ab0007", status="DONE?")],
                         files, {files[0]["id"]: {"schema": "xb.ap_posting.result.v1", "row_id": bad, "status": "POSTED"}})
        self.assertEqual(["AP_RESULT_FILE_INVALID", "AP_ROW_ID_INVALID", "AP_ROW_STATUS_UNKNOWN", "AP_SHEET_DUPLICATE_ROW"],
                         sync.codes())
        self.assertEqual([], sync.writes)
        self.assertEqual([], sync.built["check"])
        (alert,) = out(SYNC, "Report Problems", [sync.built])
        text = json.dumps(alert)
        for private in (SUPPLIER, "INV-", "318.50", dup, bad):
            self.assertNotIn(private, text)
        self.assertIn("rows ending ...009", text)
        accepted = run(OPS, "Validate Alert Request", [dict(alert["alert"], system="CONSIGN-INV")])
        self.assertTrue(accepted["ok"], accepted)
        self.assertTrue(accepted["output"][0]["json"].get("valid", True), accepted)
        self.assertEqual([], out(SYNC, "Report Problems", [{"problems": []}]))

    def test_two_rows_told_once_within_an_hour_are_both_named_to_a_person(self) -> None:
        """#197 row 124: these problems are told once per row, and XB Ops Alert Email holds back the same key for 60 minutes."""
        def alert(*problems: tuple[str, str]) -> dict:
            return out(SYNC, "Report Problems", [{"problems": [{"code": c, "row": r} for c, r in problems]}])[0]["alert"]

        for code in ("AP_APPROVED_FILE_UNREADABLE", "AP_CHANGED_AFTER_SEND", "AP_SHEET_ROW_MOVED", "AP_SHEET_WRITE_NOT_READ_BACK"):
            with self.subTest(code):
                first, second = alert((code, "...0a1")), alert((code, "...0b2"))
                self.assertTrue(emailed(first, second))
                self.assertIn("0b2", " ".join(second["lines"]))
                self.assertFalse(emailed(first, alert((code, "...0a1"))), "the same row again is a repeat")
                # Also beside a problem that comes back on every run.
                lasting = ("AP_PENDING_MISSING", "...0c3")
                self.assertTrue(emailed(alert(lasting), alert(lasting, (code, "...0a1"))))
        self.assertFalse(emailed(alert(("AP_PENDING_MISSING", "...0a1")), alert(("AP_PENDING_MISSING", "...0b2"))))
        many = alert(*(("AP_CHANGED_AFTER_SEND", "...%03d" % n) for n in range(60)))
        self.assertTrue(emailed(alert(("AP_CHANGED_AFTER_SEND", "...000")), many))

    def test_the_alert_for_a_missing_or_damaged_stored_file_gives_advice_that_works(self) -> None:
        """#538 row 21: Add Row changes nothing while the row is there, so running the email again is never the first
        step, and a row that is approved or posted must stay."""
        lines = {}
        for code in ("AP_PENDING_MISSING", "AP_PENDING_INVALID"):
            # Eleven rows: the longest list of row ids still fits the alert's line limit.
            (alert,) = out(SYNC, "Report Problems", [{"problems": [{"code": code, "row": "...%03d" % n} for n in range(11)]}])
            accepted = run(OPS, "Validate Alert Request", [dict(alert["alert"], system="CONSIGN-INV")])
            self.assertTrue(accepted["output"][0]["json"]["valid"], accepted)
            lines[code] = " ".join(alert["alert"]["lines"])
            self.assertIn("running the email again changes nothing while the row is there", lines[code])
        missing, invalid = lines["AP_PENDING_MISSING"], lines["AP_PENDING_INVALID"]
        self.assertLess(missing.index("check the row status"), missing.index("Delete a row only when"))
        self.assertIn("pending_folder_id", missing)
        self.assertIn("approved or posted row must stay", missing)
        self.assertIn("Delete nothing at first: after a passing Google error the next run", invalid)

    def test_the_alert_for_a_poster_result_says_to_wait_for_the_next_run_first(self) -> None:
        """#538 row 25: one passing Google error gives both codes, so the email says what the runbook says: wait for the
        next run, and look at the poster only when the alert comes back."""
        for code, then in (("AP_RESULT_FILE_INVALID", "check the poster on the AutoCount server"),
                           ("AP_RESULT_KEY_MISMATCH", "check that PI in AutoCount and the poster version")):
            with self.subTest(code):
                (alert,) = out(SYNC, "Report Problems", [{"problems": [{"code": code, "row": "...%03d" % n} for n in range(11)]}])
                accepted = run(OPS, "Validate Alert Request", [dict(alert["alert"], system="CONSIGN-INV")])
                self.assertTrue(accepted["output"][0]["json"]["valid"], accepted)
                text = " ".join(alert["alert"]["lines"])
                wait = "Do nothing at first: after a passing Google error the next run (15 minutes)"
                self.assertIn(wait, text)
                self.assertIn("If the alert comes back, " + then, text)
                self.assertEqual(1, text.count(then))
                self.assertLess(text.index(wait), text.index(then))

    def test_an_alert_with_every_problem_at_once_is_still_sent(self) -> None:
        """XB Ops Alert Email refuses more than 4000 characters or 30 lines, and then no email goes out at all."""
        (step,) = [n for n in export(SYNC)["nodes"] if n["name"] == "Report Problems"]
        codes = re.findall(r"^  (AP_[A-Z_]+):", step["parameters"]["jsCode"], re.MULTILINE)
        self.assertIn("AP_RESULT_KEY_MISMATCH", codes)

        def alert(some: list[str]) -> dict:
            problems = [{"code": code, "row": "...%03d" % n} for code in some for n in range(11)]
            return out(SYNC, "Report Problems", [{"problems": problems}])[0]["alert"]

        longest_first = sorted(codes, key=lambda code: -len("\n".join(alert([code])["lines"])))
        for count in (1, 4, 8, 9, len(codes)):
            with self.subTest(problems=count):
                sent = alert(longest_first[:count])
                accepted = run(OPS, "Validate Alert Request", [dict(sent, system="CONSIGN-INV")])
                self.assertTrue(accepted["output"][0]["json"]["valid"], len("\n".join(sent["lines"])))
                for code in longest_first[:count]:
                    self.assertIn(code + " (rows ending ...000, ", " ".join(sent["lines"]))

    def test_only_automation_cells_are_written_wherever_the_columns_are(self) -> None:
        moved = ["approve", "undo", "note", "row_id", "supplier", "invoice_no", "invoice_date", "due_date", "total",
                 "check_result", "pdf_link", "check_note_link", "ac2_doc_no", "status", "status_at", *HEADERS[15:]]
        rows = [sheet_row("consign-0123456789ab0001"),
                sheet_row(self.ROW.replace("0001", "0002"), status="HELD", note="Not posted (ac2_refused_other): x")]
        sync = SyncRound(rows, [], {}, headers=moved)
        ranges = [d["range"] for d in sync.built["body"]["data"]]
        self.assertEqual(["'Approvals'!N3", "'Approvals'!O3", "'Approvals'!M3", "'Approvals'!C3"], ranges)
        self.assertEqual("RAW", sync.built["body"]["valueInputOption"])
        # Read back: a row moved between the read and the write is reported, not written over again.
        put = {"statusCode": 200, "body": {"totalUpdatedCells": 4}}
        refs = {"Build Sheet Update": [sync.built], "Update Approval Sheet": [put]}
        after = json.loads(json.dumps(sync.answer))
        after["body"]["values"][2][moved.index("status")] = "WAITING"
        after["body"]["values"][2][moved.index("status_at")] = sgt(NOW_MS)
        after["body"]["values"][2][moved.index("note")] = "Ready to approve again (last try not posted: ac2_refused_other): tick Approve once the cause is fixed."
        self.assertEqual([{"problems": []}], out(SYNC, "Check Sheet Updated", [after], refs))
        swapped = json.loads(json.dumps(after))
        swapped["body"]["values"][1], swapped["body"]["values"][2] = swapped["body"]["values"][2], swapped["body"]["values"][1]
        (checked,) = out(SYNC, "Check Sheet Updated", [swapped], refs)
        self.assertEqual(["AP_SHEET_ROW_MOVED"], [p["code"] for p in checked["problems"]])

    def test_settings_and_reads_must_be_real(self) -> None:
        listing = {"statusCode": 200, "body": {"files": []}}
        refs = {"Approval Settings": [dict(SYNC_SETTINGS, undo_folder_id=FOLDERS["approved"])],
                "Read Approval Sheet": [batch([])]}
        self.assertTrue(error(SYNC, "Plan Sync", [listing], refs).startswith("AP_SETTINGS_INVALID"))
        refs["Approval Settings"] = [SYNC_SETTINGS]
        many = {"statusCode": 200, "body": {"files": [], "nextPageToken": "more"}}
        self.assertTrue(error(SYNC, "Plan Sync", [many], refs).startswith("AP_QUEUE_TOO_MANY_FILES"))
        refs["Read Approval Sheet"] = [{"statusCode": 500, "body": {}}]
        self.assertTrue(error(SYNC, "Plan Sync", [listing], refs).startswith("AP_SHEET_READ_FAILED"))


# ------------------------------------------------------------------------------------------------ Daily notices
NOTICE_SETTINGS = {"spreadsheet_id": SHEET_ID, "sheet_tab": "Approvals", "page_url": "https://claude.ai/artifact/example-page"}


def emailed(sent: dict, now: dict) -> bool:
    """Does XB Ops Alert Email send the alert `now` when it sent the alert `sent` 15 minutes before?"""
    (valid,) = out(OPS, "Validate Alert Request", [dict(now, system="CONSIGN-INV")])
    assert valid["valid"], valid
    log = {"id": 1, "system": "CONSIGN-INV", "key": sent["key"], "severity": "ERROR", "outcome": "sent", "code": "",
           "folded_count": 0, "sent_at": iso_z(NOW_MS - 15 * MINUTE)}
    (plan,) = out(OPS, "Decide Fold Or Send", [log], {"Validate Alert Request": [valid]})
    assert plan["mail"] is None or plan["mail"]["subject"].startswith("[ AP Approvals ] "), plan
    return plan["mail"] is not None


def notice_accepted(request: dict) -> dict:
    config = {"test_mode": False, "live_kinds": "AP_APPROVE,AP_POSTED", "test_recipient": "ops-inbox@example.com",
              "director": "director@example.com", "accounts_lead": "accounts-lead@example.com",
              "accounts_inbox": "accounts@example.com", "sales_lead": "sales-lead@example.com", "owner": "owner@example.com",
              "buying_lead": "buying-lead@example.com"}
    return out(ACCOUNTS, "Validate Notice Request", [config],
               {"When Called By Another Workflow": [request], "Notice Settings": [config]})[0]


class DailyNoticeTests(unittest.TestCase):
    """Email tables E4: each notice is one table-first report (Supplier / Invoice / Dated / Status), and XB Accounts
    Notice Email accepts only what Build Daily Notices builds (it rebuilds the request from its own facts)."""

    PAGE = NOTICE_SETTINGS["page_url"]
    COLUMNS = [{"label": "Supplier", "align": "left"}, {"label": "Invoice", "align": "left"},
               {"label": "Dated", "align": "left"}]

    def build(self, rows: list[dict], settings: dict = NOTICE_SETTINGS) -> list[dict]:
        return out(NOTICES, "Build Daily Notices", [sheet(rows)], {"Approval Settings": [settings]})

    def refused(self, request: dict) -> str:
        answer = notice_accepted(request)
        self.assertFalse(answer["valid"], request)
        return answer["reason"]

    def test_waiting_and_answered_rows_become_two_table_first_notices_without_amounts(self) -> None:
        rows = [sheet_row("consign-0123456789ab0001"),
                sheet_row("consign-0123456789ab0002", status="POSTED", ac2_doc_no="PI-00123", status_at=sgt(NOW_MS - 3600000)),
                sheet_row("consign-0123456789ab0003", status="HELD", note="Held (item_not_found): fix it.",
                          status_at=sgt(NOW_MS - 7200000)),
                sheet_row("consign-0123456789ab0005", status="DRY_RUN", note="Dry run: would hold (no_creditor).",
                          status_at=sgt(NOW_MS - 7200000)),
                sheet_row("consign-0123456789ab0006", status="CANCELLED", status_at=sgt(NOW_MS - 7200000)),
                sheet_row("consign-0123456789ab0004", status="POSTED", ac2_doc_no="PI-00099", status_at=sgt(NOW_MS - 3 * 24 * 60 * MINUTE))]
        approve, posted = self.build(rows)
        page_next = 'Tick Approve on the approval page or in the "AP approvals" Sheet: ' + self.PAGE
        self.assertEqual({"kind": "AP_APPROVE", "ref": "apapprove:2026-12-01", "short": "1 waiting", "lines": [
            "1 invoice to approve (TO DO, Tue 1 Dec 2026, 12:00 SGT)",
            "Nothing posts into AutoCount until someone ticks Approve. Totals and PDFs are in the Sheet.",
            "Supplier | Invoice | Dated | Status",
            "- Example Consignor | ...001 | 5 Nov 2026 | WAITING",
            "Next: " + page_next],
            "report": {"title": "1 invoice to approve", "status": "TO DO", "period": "Tue 1 Dec 2026, 12:00 SGT",
                       "headline": "Nothing posts into AutoCount until someone ticks Approve. Totals and PDFs are in the Sheet.",
                       "kpis": [], "notes": [], "next": page_next,
                       "sections": [{"heading": "", "kind": "table",
                                     "columns": [*self.COLUMNS, {"label": "Status", "align": "left", "badge": True}],
                                     "rows": [{"cells": ["Example Consignor", "...001", "5 Nov 2026", "WAITING"]}]}]}},
            approve)
        self.assertEqual("1 posted, 1 held, 0 not posted, 1 cancelled, 1 dry run", posted["short"])
        report = posted["report"]
        self.assertEqual(("Invoice posting, last 24 hours", "TO DO", "Tue 1 Dec 2026, 12:00 SGT",
                          "In the last 24 hours: 1 posted, 1 held, 0 not posted, 1 cancelled, 1 dry run.", [], []),
                         (report["title"], report["status"], report["period"], report["headline"], report["kpis"],
                          report["notes"]))
        self.assertEqual("Check posted invoices in AutoCount. Notes are on the approval page or in the"
                         ' "AP approvals" Sheet: ' + self.PAGE, report["next"])
        (section,) = report["sections"]
        self.assertEqual([*self.COLUMNS, {"label": "Status", "align": "left"}], section["columns"])
        self.assertEqual([
            {"cells": ["Example Consignor", "...002", "5 Nov 2026", "Posted"], "sub": "AutoCount PI-00123",
             "tones": ["none", "none", "none", "pos"]},
            {"cells": ["Example Consignor", "...003", "5 Nov 2026", "Held"], "sub": "Tried again by itself (item_not_found)",
             "tones": ["none", "none", "none", "warn"]},
            {"cells": ["Example Consignor", "...005", "5 Nov 2026", "Dry run"], "sub": "Would hold",
             "tones": ["none", "none", "none", "muted"]},
            {"cells": ["Example Consignor", "...006", "5 Nov 2026", "Cancelled"], "tones": ["none", "none", "none", "muted"]}],
            section["rows"])
        self.assertEqual(["- Example Consignor | ...002 | 5 Nov 2026 | Posted: AutoCount PI-00123",
                          "- Example Consignor | ...003 | 5 Nov 2026 | Held: Tried again by itself (item_not_found)"],
                         posted["lines"][3:5])
        for request in (approve, posted):
            with self.subTest(request["kind"]):
                self.assertNotIn("318", json.dumps(request))
                self.assertNotIn("INV-", json.dumps(request))
                accepted = notice_accepted(request)
                self.assertTrue(accepted["valid"], accepted)
                self.assertEqual(request["report"], accepted["report"])
                self.assertEqual(("accounts@example.com", "director@example.com, accounts-lead@example.com"),
                                 (accepted["to"], accepted["cc"]))

    def test_only_cancelled_and_dry_run_rows_are_information(self) -> None:
        rows = [sheet_row("consign-0123456789ab0001", status="CANCELLED", status_at=sgt(NOW_MS - MINUTE)),
                sheet_row("consign-0123456789ab0002", status="DRY_RUN", note="Dry run: would post.", status_at=sgt(NOW_MS - MINUTE))]
        (posted,) = self.build(rows)
        self.assertEqual("INFO", posted["report"]["status"])
        self.assertEqual("Would post", posted["report"]["sections"][0]["rows"][1]["sub"])
        self.assertTrue(notice_accepted(posted)["valid"])

    def test_the_notice_is_one_table_in_both_parts_of_the_email(self) -> None:
        # The accepted notice through the real Render Email: the table-first layout, the WAITING badge, the Next box
        # and a text part with one line per row. No amount anywhere.
        (approve,) = self.build([sheet_row("consign-0123456789ab0001"), sheet_row("consign-0123456789ab0002")])
        (rendered,) = out(ACCOUNTS, "Render Email", [], {"Validate Notice Request": [notice_accepted(approve)]})
        self.assertEqual("", rendered["render_code"])
        message = email.message_from_bytes(base64.urlsafe_b64decode(rendered["raw"] + "=" * (-len(rendered["raw"]) % 4)),
                                           policy=email.policy.default)
        text = message.get_body(("plain",)).get_content().replace("\r\n", "\n")
        html = message.get_body(("html",)).get_content()
        self.assertIn("2 INVOICES TO APPROVE\nTO DO | Tue 1 Dec 2026, 12:00 SGT\n", text)
        self.assertIn("Supplier | Invoice | Dated | Status\n- Example Consignor | ...001 | 5 Nov 2026 | WAITING\n"
                      "- Example Consignor | ...002 | 5 Nov 2026 | WAITING\n", text)
        self.assertIn("\nNext: Tick Approve on the approval page", text)
        self.assertTrue(text.endswith("--\nAP_APPROVE | apapprove:2026-12-01 | Replies go to the accounts inbox."), text)
        self.assertEqual(2, html.count(">WAITING<"))
        self.assertIn("<strong>Next:</strong> Tick Approve", html)
        for part in (text, html):
            self.assertNotIn("318", part)

    def test_a_refused_approval_is_listed_as_not_posted_with_how_to_retry(self) -> None:
        # G2 #444 R2-1: the email said every held invoice posts by itself once its cause is fixed, but an approval
        # AutoCount refused (result retry "new_tick", Sheet note "Not posted (...)") is never tried again by itself.
        # The notes come from the real Sync, as the Sheet holds them.
        t1 = NOW_MS - 40 * MINUTE
        rows, files, contents = [], [], {}
        for index, (reason, retry) in enumerate((("item_not_found", "auto"), ("ac2_refused_other", "new_tick"))):
            row_id = "consign-0123456789ab%04d" % (index + 1)
            rows.append(sheet_row(row_id, status="APPROVED", approve=True, status_at=sgt(t1)))
            files += [queue_file("approved", row_id, t1), queue_file("results", row_id, NOW_MS - 10 * MINUTE)]
            contents[files[-2]["id"]] = approved_file(row_id, t1)
            contents[files[-1]["id"]] = result_file(row_id, "HELD", NOW_MS - 10 * MINUTE, reason=reason, approved_at=sgt(t1),
                                                    retry=retry)
        sync = SyncRound(rows, files, contents)
        held = [sheet_row(r["row_id"], status="HELD", approve=True, status_at=sgt(NOW_MS - MINUTE),
                          note=sync.update(r["row_id"])["note"]) for r in rows]
        held.append(sheet_row("consign-0123456789ab0003", status="HELD", status_at=sgt(NOW_MS - MINUTE), note="Checked by accounts"))
        (posted,) = self.build(held)
        self.assertEqual("0 posted, 2 held, 1 not posted, 0 cancelled, 0 dry run", posted["short"])
        self.assertEqual([("Held", "Tried again by itself (item_not_found)"),
                          ("Not posted", "Fix the cause, clear Approve and tick it again (ac2_refused_other)"),
                          ("Held", "Tried again by itself (see the note in the Sheet)")],
                         [(r["cells"][3], r["sub"]) for r in posted["report"]["sections"][0]["rows"]])
        self.assertNotIn("posts by itself", json.dumps(posted))
        self.assertTrue(notice_accepted(posted)["valid"], posted)
        # The shared sender's closed check: the old count, the old lines-only shape and a promise of a retry are
        # refused.
        old_short = dict(posted, short="0 posted, 3 held, 0 cancelled, 0 dry run")
        lines_only = {k: v for k, v in posted.items() if k != "report"}
        rows_out = posted["report"]["sections"][0]["rows"]
        promise = dict(posted, report=dict(posted["report"], sections=[dict(posted["report"]["sections"][0], rows=[
            rows_out[0], dict(rows_out[1], sub="Posts by itself once its cause is fixed (ac2_refused_other)"), rows_out[2]])]))
        self.assertEqual("NOTICE_SHORT", self.refused(old_short))
        self.assertEqual("NOTICE_KEYS", self.refused(lines_only))
        self.assertEqual("NOTICE_REPORT_VALUE", self.refused(promise))

    def test_an_approval_held_by_a_refused_autocount_login_waits_for_tonight(self) -> None:
        # #117 S4 (Controller decision D1 A): after a refused AutoCount login every approval waits for the poster's
        # night run, so neither the Sheet note nor the daily email may say "tried again on every run". The note comes
        # from the real Sync, as the Sheet holds it; a guard hold keeps the general wording.
        t1 = NOW_MS - 40 * MINUTE
        rows, files, contents = [], [], {}
        for index, reason in enumerate(("ac2_login_refused", "item_not_found")):
            row_id = "consign-0123456789ab%04d" % (index + 1)
            rows.append(sheet_row(row_id, status="APPROVED", approve=True, status_at=sgt(t1)))
            files += [queue_file("approved", row_id, t1), queue_file("results", row_id, NOW_MS - 10 * MINUTE)]
            contents[files[-2]["id"]] = approved_file(row_id, t1)
            contents[files[-1]["id"]] = result_file(row_id, "HELD", NOW_MS - 10 * MINUTE, reason=reason, approved_at=sgt(t1),
                                                    retry="auto")
        sync = SyncRound(rows, files, contents)
        notes = [sync.update(r["row_id"])["note"] for r in rows]
        self.assertEqual("Held (ac2_login_refused): AutoCount refused the poster's login (no free seat, or the login"
                         " failed). The poster tries it again by itself tonight, after midnight. No need to tick again.",
                         notes[0])
        self.assertNotIn("every run", notes[0])
        self.assertTrue(notes[1].startswith("Held (item_not_found): the poster tries it again on every run"), notes[1])
        held = [sheet_row(r["row_id"], status="HELD", approve=True, status_at=sgt(NOW_MS - MINUTE), note=note)
                for r, note in zip(rows, notes)]
        (posted,) = self.build(held)
        self.assertEqual("0 posted, 2 held, 0 not posted, 0 cancelled, 0 dry run", posted["short"])
        tonight = "Tried again tonight by itself, no action needed (ac2_login_refused)"
        self.assertEqual([("Held", tonight), ("Held", "Tried again by itself (item_not_found)")],
                         [(r["cells"][3], r["sub"]) for r in posted["report"]["sections"][0]["rows"]])
        self.assertEqual(["- Example Consignor | ...001 | 5 Nov 2026 | Held: " + tonight,
                          "- Example Consignor | ...002 | 5 Nov 2026 | Held: Tried again by itself (item_not_found)"],
                         posted["lines"][3:5])
        self.assertNotIn("every run", json.dumps(posted))
        accepted = notice_accepted(posted)
        self.assertTrue(accepted["valid"], accepted)
        self.assertEqual(posted["report"], accepted["report"])
        # The sender rebuilds each line from its codes: the general line for a refused login, or the tonight line
        # for a guard hold, is refused.
        rows_out = posted["report"]["sections"][0]["rows"]
        for first, second in ((dict(rows_out[0], sub="Tried again by itself (ac2_login_refused)"), rows_out[1]),
                              (rows_out[0], dict(rows_out[1], sub="Tried again tonight by itself, no action needed"
                                                                  " (item_not_found)"))):
            forged = dict(posted, report=dict(posted["report"], sections=[dict(posted["report"]["sections"][0],
                                                                               rows=[first, second])]))
            self.assertEqual("NOTICE_REPORT_VALUE", self.refused(forged))

    def test_a_bill_that_accounts_key_by_hand_is_not_promised_another_try(self) -> None:
        # #197 row 184: the poster can never post these two, but the email said "Tried again by itself". Notes from the real Sync.
        t1 = NOW_MS - 40 * MINUTE
        by_hand = "Accounts key it into AutoCount by hand (%s)"
        suffix = "Accounts key it by hand, with a suffix on the number such as -R1 (%s)"
        many = "creditor_inactive,invoice_date_in_future,invoice_no_too_long,item_not_found,pc_line_not_found,pc_qty_not_enough,total_mismatch"
        self.assertGreater(len(many), 120)  # too long for the email, which then names the reason that counts
        longest = "supplier_invoice_no_used_by_cancelled," + "c" * 64 + "," + "d" * 17
        self.assertEqual(120, len(longest))
        cases = [("invoice_no_too_long", by_hand % "invoice_no_too_long"),
                 ("supplier_invoice_no_used_by_cancelled", suffix % "supplier_invoice_no_used_by_cancelled"),
                 ("item_not_found,supplier_invoice_no_used_by_cancelled", suffix % "item_not_found,supplier_invoice_no_used_by_cancelled"),
                 ("invoice_no_too_long,supplier_invoice_no_used_by_cancelled", by_hand % "invoice_no_too_long,supplier_invoice_no_used_by_cancelled"),
                 (many, by_hand % "invoice_no_too_long"), (longest, suffix % longest),
                 ("item_not_found", "Tried again by itself (item_not_found)")]
        rows, files, contents = [], [], {}
        for index, (reason, _) in enumerate(cases):
            row_id = "consign-0123456789ab%04d" % (index + 1)
            rows.append(sheet_row(row_id, status="APPROVED", approve=True, status_at=sgt(t1)))
            files += [queue_file("approved", row_id, t1), queue_file("results", row_id, NOW_MS - 10 * MINUTE)]
            contents[files[-2]["id"]] = approved_file(row_id, t1)
            contents[files[-1]["id"]] = result_file(row_id, "HELD", NOW_MS - 10 * MINUTE, reason=reason, approved_at=sgt(t1), retry="auto")
        sync = SyncRound(rows, files, contents)
        (posted,) = self.build([sheet_row(r["row_id"], status="HELD", approve=True, status_at=sgt(NOW_MS - MINUTE),
                                          note=sync.update(r["row_id"])["note"]) for r in rows])
        table_rows = posted["report"]["sections"][0]["rows"]
        self.assertEqual([("Held", sub) for _, sub in cases], [(r["cells"][3], r["sub"]) for r in table_rows])
        accepted = notice_accepted(posted)
        self.assertTrue(accepted["valid"], accepted)
        self.assertEqual(posted["report"], accepted["report"])
        # The sender knows the words too: the old promise for such a bill, or the new words for another, is refused.
        for index, sub in ((0, "Tried again by itself (invoice_no_too_long)"), (6, by_hand % "item_not_found")):
            forged = json.loads(json.dumps(posted))
            forged["report"]["sections"][0]["rows"][index]["sub"] = sub
            self.assertEqual("NOTICE_REPORT_VALUE", self.refused(forged))

    BY_HAND_INTRO = ("Do not tick these: the invoice number is too long for AutoCount. Ask accounts to key them into AutoCount by hand,"
                     " then ask the automation owner to drop the rows.")

    def marked(self, row_id: str) -> dict:
        return sheet_row(row_id, note="Do not approve: " + NUMBER_TOO_LONG, check_flags="number_too_long")

    def test_a_marked_invoice_stands_in_its_own_table_and_not_under_tick_approve(self) -> None:
        # #197 row 184: a row that Add Row marked "Do not approve" was one of the "invoices to approve".
        (approve,) = self.build([self.marked("consign-0123456789ab0001"), sheet_row("consign-0123456789ab0002"),
                                 bill_row("energygrid-0123456789ab0003", status="NO_SUPPLIER", invoice_no="EB-0003",
                                          note="No matching supplier (no_mapping): x")])
        report = approve["report"]
        self.assertEqual(("1 waiting, 1 to key by hand, 1 no supplier", "1 to approve, 1 to key by hand, 1 with no matching supplier"),
                         (approve["short"], report["title"]))
        first, second = report["sections"]
        self.assertEqual([["...003", "CHECK"], ["...002", "WAITING"]], [r["cells"][1::2] for r in first["rows"]])
        self.assertEqual({"heading": "Do not approve", "intro": self.BY_HAND_INTRO, "kind": "table",
                          "columns": [*self.COLUMNS, {"label": "Status", "align": "left"}],
                          "rows": [{"cells": ["Example Consignor", "...001", "5 Nov 2026", "By hand"], "tones": ["none", "none", "none", "warn"]}]},
                         second)
        self.assertEqual("Tick Approve on the WAITING rows only, on the approval page or in the \"AP approvals\" Sheet: " + self.PAGE, report["next"])
        self.assertEqual(["Do not approve", self.BY_HAND_INTRO, "- Example Consignor | ...001 | 5 Nov 2026 | By hand", "Next: " + report["next"]],
                         approve["lines"][-4:])
        accepted = notice_accepted(approve)
        self.assertTrue(accepted["valid"], accepted)
        self.assertEqual(report, accepted["report"])
        (rendered,) = out(ACCOUNTS, "Render Email", [], {"Validate Notice Request": [accepted]})
        self.assertEqual("", rendered["render_code"])
        # A marked row among those to approve, or a waiting row among the marked ones, is refused.
        for a, b in ((0, 1), (1, 0)):
            forged = json.loads(json.dumps(approve))
            forged["report"]["sections"][b]["rows"].append(forged["report"]["sections"][a]["rows"].pop())
            self.assertFalse(notice_accepted(forged)["valid"])

    def test_only_marked_invoices_never_say_tick_approve(self) -> None:
        (approve,) = self.build([self.marked("consign-0123456789ab0001")])
        report = approve["report"]
        self.assertEqual(("0 waiting, 1 to key by hand", "1 invoice to key by hand", ["Do not approve"]),
                         (approve["short"], report["title"], [s["heading"] for s in report["sections"]]))
        self.assertEqual("The automation cannot post these into AutoCount. Totals and PDFs are in the Sheet.", report["headline"])
        self.assertEqual('Key them into AutoCount by hand. They are on the approval page or in the "AP approvals" Sheet: ' + self.PAGE, report["next"])
        self.assertNotIn("Tick Approve", json.dumps(approve))
        self.assertTrue(notice_accepted(approve)["valid"])

    def test_many_marked_and_waiting_invoices_still_fit(self) -> None:
        page = "https://claude.ai/" + "p" * 80
        name = "Example Consignor With A Long Name Ltd X"
        rows = [dict(self.marked("consign-0123456789ab%04d" % i), supplier=name) for i in range(13)]
        rows += [sheet_row("consign-0123456789ac%04d" % i, supplier=name) for i in range(3)]
        rows += [bill_row("energygrid-0123456789ad%04d" % i, status="NO_SUPPLIER", supplier=name, note="x") for i in range(20)]
        (approve,) = self.build(rows, dict(NOTICE_SETTINGS, page_url=page))
        self.assertEqual([(21, "And 3 more"), (11, "And 3 more")],
                         [(len(s["rows"]), s["rows"][-1]["cells"][0]) for s in approve["report"]["sections"]])
        self.assertTrue(notice_accepted(approve)["valid"], notice_accepted(approve))
        self.assertLessEqual(len(approve["report"]["next"]), 200)

    def test_more_than_twenty_and_no_page_link(self) -> None:
        rows = [sheet_row("consign-0123456789ab%04d" % i) for i in range(23)]
        (approve,) = self.build(rows, dict(NOTICE_SETTINGS, page_url=""))
        table = approve["report"]["sections"][0]["rows"]
        self.assertEqual(21, len(table))
        self.assertEqual({"cells": ["And 3 more", "", "", ""], "style": "muted"}, table[20])
        self.assertEqual('Tick Approve in the "AP approvals" Sheet (Google Drive, Shared with me).', approve["report"]["next"])
        self.assertEqual(["And 3 more.", "Next: " + approve["report"]["next"]], approve["lines"][-2:])
        self.assertTrue(notice_accepted(approve)["valid"])
        # The rows past the 20th are not listed, so the sender cannot check their states; it still refuses a 21st.
        extra = dict(approve, report=dict(approve["report"], sections=[dict(approve["report"]["sections"][0],
                                                                             rows=[*table[:20], table[0], table[20]])]))
        self.assertEqual("NOTICE_REPORT_VALUE", self.refused(extra))

    def test_nothing_to_tell_sends_nothing(self) -> None:
        self.assertEqual([], self.build([sheet_row("consign-0123456789ab0001", status="APPROVED")]))

    def test_the_longest_names_codes_and_page_link_still_fit(self) -> None:
        # 20 rows at every length cap (supplier 40, codes 120, AutoCount number 30, page path 80) pass the shared report
        # check and the lines caps; a page link one character longer stops the run (AP_SETTINGS_INVALID).
        page = "https://claude.ai/" + "p" * 80
        codes = ",".join(["c" * 23] * 5)
        self.assertEqual(119, len(codes))
        name = "Example Consignor With A Long Name Ltd X"
        self.assertEqual(40, len(name))
        rows = [sheet_row("consign-0123456789ab%04d" % i, supplier=name, status="HELD", status_at=sgt(NOW_MS - MINUTE),
                          note="Not posted (" + codes + "): fix it.") for i in range(25)]
        rows += [sheet_row("consign-0123456789ac%04d" % i, supplier=name) for i in range(25)]
        approve, posted = self.build(rows, dict(NOTICE_SETTINGS, page_url=page))
        for request in (approve, posted):
            with self.subTest(request["kind"]):
                self.assertTrue(notice_accepted(request)["valid"], request["kind"])
                self.assertLessEqual(len("\n".join(request["lines"])), 6000)
                self.assertTrue(request["report"]["next"].endswith(page))
        self.assertIn("Approval Settings", error(NOTICES, "Build Daily Notices", [sheet(rows)],
                                                 {"Approval Settings": [dict(NOTICE_SETTINGS, page_url=page + "p")]}))

    def test_the_notice_validator_refuses_anything_else(self) -> None:
        (approve,) = self.build([sheet_row("consign-0123456789ab0001"), sheet_row("consign-0123456789ab0002")])
        (posted,) = self.build([sheet_row("consign-0123456789ab0003", status="POSTED", ac2_doc_no="PI-00123",
                                          status_at=sgt(NOW_MS - MINUTE))])
        self.assertTrue(notice_accepted(approve)["valid"] and notice_accepted(posted)["valid"])

        def with_rows(request: dict, rows: list[dict], **section) -> dict:
            first = dict(request["report"]["sections"][0], rows=rows, **section)
            return dict(request, report=dict(request["report"], sections=[first]))

        def cell(request: dict, index: int, value: str) -> dict:
            row = request["report"]["sections"][0]["rows"][0]
            cells = list(row["cells"])
            cells[index] = value
            return with_rows(request, [dict(row, cells=cells), *request["report"]["sections"][0]["rows"][1:]])

        report = approve["report"]
        bad = {
            "NOTICE_REF": [dict(approve, ref="apapprove:today"), dict(approve, ref="apposted:2026-12-01"),
                           dict(approve, ref="apapprove:2026-02-30")],
            "NOTICE_SHORT": [dict(approve, short="2 waiting, total 318.50"), dict(approve, short="0 waiting")],
            "NOTICE_KEYS": [{k: v for k, v in approve.items() if k != "report"}, dict(approve, report=None)],
            "NOTICE_LINES": [dict(approve, lines=[*approve["lines"][:3], "- Example Consignor | ...001 | S$318.50 | WAITING",
                                                  *approve["lines"][4:]]),
                             dict(approve, lines=approve["lines"][:-1])],
            "NOTICE_REPORT_VALUE": [
                cell(approve, 2, "S$318.50"),                      # an amount instead of the date
                cell(approve, 1, "...0001"),                       # more than the last 3 characters
                cell(approve, 1, "INV-0001"),                      # the whole invoice number
                cell(approve, 0, "Click here now!"),               # free text as a supplier
                cell(approve, 2, "2026-11-05"),                    # not day-first
                cell(approve, 2, "31 Nov 2026"),                   # not a real date
                cell(approve, 3, "OK"),                            # another status word
                cell(posted, 3, "WAITING"),                        # a waiting row in the posting notice
                with_rows(approve, report["sections"][0]["rows"][:1]),  # fewer rows than the count
                with_rows(approve, [dict(r, sub="Total S$318.50") for r in report["sections"][0]["rows"]]),
                with_rows(approve, report["sections"][0]["rows"], heading="Invoices"),
                with_rows(approve, report["sections"][0]["rows"], columns=[*self.COLUMNS, {"label": "Total", "align": "right"}]),
                with_rows(posted, [dict(posted["report"]["sections"][0]["rows"][0], sub="AutoCount PI-00123 S$318.50")]),
                dict(approve, report=dict(report, notes=["Total S$318.50"])),
                dict(approve, report=dict(report, headline="2 invoices, S$637.00 in all.")),
                dict(approve, report=dict(report, title="2 invoices to approve today")),
                dict(approve, report=dict(report, status="INFO")),
                dict(approve, report=dict(report, period="Tue 1 Dec 2026, 25:00 SGT")),
                dict(approve, report=dict(report, period="Mon 1 Dec 2026, 12:00 SGT")),
                dict(approve, report=dict(report, next=report["next"].replace("example-page", "other-page") + "!")),
                dict(approve, report=dict(report, next="Tick Approve on https://example.com/phish")),
                dict(approve, report=dict(report, kpis=[{"label": "Total", "value": "S$637.00", "tone": "none"}])),
            ],
        }
        for reason, requests in bad.items():
            for n, request in enumerate(requests):
                with self.subTest(reason=reason, case=n):
                    self.assertEqual(reason, self.refused(request))

    def test_sent_or_held_as_duplicate_counts_as_done(self) -> None:
        asked = {"Build Daily Notices": [{"kind": "AP_APPROVE"}, {"kind": "AP_POSTED"}]}
        self.assertEqual([{"sent": 2}], out(NOTICES, "Check Notices Sent", [
            {"outcome": "sent", "reason": "RENDER_OK"}, {"outcome": "held", "reason": "NOTICE_DUPLICATE"}], asked))
        self.assertEqual("AP_NOTICE_FAILED: send_failed:GMAIL_500", error(NOTICES, "Check Notices Sent", [
            {"outcome": "sent", "reason": ""}, {"outcome": "send_failed", "reason": "GMAIL_500"}], asked))

    def test_the_report_reaches_the_sender(self) -> None:
        # Send Accounts Notice passes the report next to kind, ref, short and lines (the sender's trigger declares it).
        workflow = json.loads(NOTICES.read_text(encoding="utf-8"))
        send = next(n for n in workflow["nodes"] if n["name"] == "Send Accounts Notice")["parameters"]["workflowInputs"]
        self.assertEqual({"kind": "={{ $json.kind }}", "ref": "={{ $json.ref }}", "short": "={{ $json.short }}",
                          "lines": "={{ $json.lines }}", "report": "={{ $json.report }}"}, send["value"])
        self.assertEqual([("kind", "string"), ("ref", "string"), ("short", "string"), ("lines", "array"), ("report", "object")],
                         [(s["id"], s["type"]) for s in send["schema"]])


# ------------------------------------------------------------------------------------------------ Poster to Sync
class PosterResultIntoRealSyncTests(poster_tests.PosterCase):
    """G2 #444 R2-6: the real AutoCount AP poster (fake book and bridge, tests/test_autocount_ap_poster.py) writes
    results/<row_id>.json; the real Decide Changes reads it and the real Build Daily Notices reports the row. No
    hand-built result file."""

    ROW = "consign-ex000001"
    APPROVED_AT = "2027-01-09T09:00:00+08:00"
    SYNC_NOW_MS = int(dt.datetime(2027, 1, 10, 10, 5, tzinfo=SGT).timestamp() * 1000)

    def sync(self, row: dict, result: dict, now_ms: int = SYNC_NOW_MS) -> SyncRound:
        approved_ms = int(dt.datetime.fromisoformat(self.APPROVED_AT).timestamp() * 1000)
        files = [queue_file("approved", self.ROW, approved_ms), queue_file("results", self.ROW, now_ms - 5 * MINUTE)]
        contents = {files[0]["id"]: poster_tests.approved(), files[1]["id"]: result}
        return SyncRound([row], files, contents, now_ms=now_ms)

    def quarter(self, row: dict, settings, cut: bool = False, gone: bool = False) -> SyncRound:
        """A quarter of an hour later the poster runs, with its copy of the approved file whole, cut short or gone, and five
        minutes after it Sync, for which Drive has the file whole. `row` takes what Sync writes."""
        self.now += dt.timedelta(minutes=15)
        file = self.tmp / "queue" / "approved" / (self.ROW + ".json")
        file.write_text(json.dumps(poster_tests.approved())[:100 if cut else None], encoding="utf-8")
        if gone:
            file.unlink()
        self.run_poster(settings)
        said = self.sync(row, self.result(), int(self.now.timestamp() * 1000) + 5 * MINUTE)
        row.update(said.update(self.ROW) or {})
        return said

    def approved_row(self, approve: bool = True) -> dict:
        return sheet_row(self.ROW, status="APPROVED", approve=approve, status_at=self.APPROVED_AT,
                         note="Approved: the poster picks it up on its next run.")

    def notice(self, note: str) -> dict:
        row = sheet_row(self.ROW, status="HELD", status_at=sgt(self.SYNC_NOW_MS), note=note)
        (posted,) = out(NOTICES, "Build Daily Notices", [sheet([row])], {"Approval Settings": [NOTICE_SETTINGS]},
                        self.SYNC_NOW_MS + MINUTE)
        self.assertTrue(notice_accepted(posted)["valid"], posted)
        return posted

    def test_a_refusal_is_not_posted_and_can_be_ticked_again(self) -> None:
        self.put(poster_tests.approved())
        self.bridge.post = lambda fence, deadline, payload, claims: {
            "error": "ac2_refused_other", "stage": "save", "exception_type": "AutoCount.AppException"}
        self.run_poster(self.posting())
        result = self.result()
        self.assertEqual(("HELD", "new_tick"), (result["status"], result["retry"]))
        held = self.sync(self.approved_row(), result)
        note = held.update(self.ROW)["note"]
        self.assertEqual("HELD", held.update(self.ROW)["status"])
        self.assertTrue(note.startswith("Not posted (ac2_refused_other): "), note)
        self.assertEqual([], held.codes())
        posted = self.notice(note)
        self.assertEqual("0 posted, 0 held, 1 not posted, 0 cancelled, 0 dry run", posted["short"])
        (row,) = posted["report"]["sections"][0]["rows"]
        self.assertEqual(("Not posted", "Fix the cause, clear Approve and tick it again (ac2_refused_other)"),
                         (row["cells"][3], row["sub"]))
        cleared = self.sync(self.approved_row(approve=False), result)
        self.assertEqual(("WAITING", "Ready to approve again (last try not posted: ac2_refused_other): tick Approve once"
                                     " the cause is fixed."),
                         (cleared.update(self.ROW)["status"], cleared.update(self.ROW)["note"]))

    def test_a_guard_hold_is_held_and_tried_again(self) -> None:
        self.put(poster_tests.approved(body=poster_tests.payload(invoice_date="2027-01-20")))
        self.run_poster(self.posting())
        result = self.result()
        self.assertEqual(("HELD", "auto"), (result["status"], result["retry"]))
        held = self.sync(self.approved_row(approve=False), result)
        self.assertEqual("HELD", held.update(self.ROW)["status"])  # a cleared Approve does not offer it again
        note = held.update(self.ROW)["note"]
        self.assertTrue(note.startswith("Held (invoice_date_in_future): the poster tries it again on every run"), note)
        self.assertEqual("0 posted, 1 held, 0 not posted, 0 cancelled, 0 dry run", self.notice(note)["short"])

    def test_a_number_autocount_cannot_hold_says_that_accounts_key_the_bill(self) -> None:
        body = poster_tests.payload(invoice_no="N" * 31)
        self.put(poster_tests.approved(body=body))
        self.run_poster(self.posting())
        held = self.sync(self.approved_row(), self.result())
        self.assertEqual(("HELD", "Held (invoice_no_too_long): " + NUMBER_TOO_LONG),
                         tuple(held.update(self.ROW)[k] for k in ("status", "note")))
        self.assertEqual([], held.codes())

    def test_an_approved_file_cut_short_for_a_run_keeps_the_first_reason_and_raises_no_alert(self) -> None:
        # #197 row 161: the answer then named no tick, so Sync never copied the first reason (AP_RESULT_KEY_MISMATCH).
        self.put(poster_tests.approved())
        self.bridge.mode = "refused"
        self.run_poster(self.posting())
        file = self.tmp / "queue" / "approved" / (self.ROW + ".json")
        file.write_text(file.read_text(encoding="utf-8")[:100], encoding="utf-8")
        self.run_poster(self.posting())
        held = self.sync(self.approved_row(), self.result())
        self.assertEqual([], held.codes())
        self.assertTrue(held.update(self.ROW)["note"].startswith("Not posted (ac2_refused_duplicate): "))

    def test_a_first_approved_file_cut_short_for_a_run_raises_no_alert_and_from_the_second_run_one(self) -> None:
        # #197 row 182: one bad moment of the very first file already gave AP_RESULT_KEY_MISMATCH.
        file = self.tmp / "queue" / "approved" / (self.ROW + ".json")
        file.write_text(json.dumps(poster_tests.approved())[:100], encoding="utf-8")
        self.run_poster(self.posting())
        self.assertFalse((self.tmp / "queue" / "results" / (self.ROW + ".json")).exists())  # so Sync has nothing to read
        self.assertEqual(["approval_shape_invalid"], self.run_poster(self.posting())[1].summary.attention)
        said = self.sync(self.approved_row(), self.result())  # #197 row 186: the row says it too, and the alert has its own words
        self.assertEqual((["AP_APPROVED_FILE_UNREADABLE"], "HELD", self.UNREAD),
                         (said.codes(), said.update(self.ROW)["status"], said.update(self.ROW)["note"]))
        self.put(poster_tests.approved())
        self.run_poster(self.posting())
        posted = self.sync(self.approved_row(), self.result())
        self.assertEqual(([], "POSTED"), (posted.codes(), posted.update(self.ROW)["status"]))

    UNREAD = ("Held (approved_file_unreadable): the AutoCount poster cannot read the file of this approval, so nothing was posted. It"
              " tries again on every run and posts the invoice once it can read the file. No need to tick again. The automation owner was alerted.")

    def test_a_second_approved_file_that_never_reads_is_said_on_the_row_until_it_reads(self) -> None:
        # #197 row 186: AutoCount refused the bill, a person ticked it again, and the row stayed "Approved" with no alert that names it.
        file = self.tmp / "queue" / "approved" / (self.ROW + ".json")
        self.put(poster_tests.approved())
        self.bridge.mode = "refused"
        self.run_poster(self.posting())
        self.bridge.mode = "ok"
        tick = poster_tests.approved(approved_at="2027-01-10T10:10:00+08:00")
        clock = [self.now]

        def sync(row: dict) -> SyncRound:
            """Sync, five minutes after the poster's last run, with the files as they are now. Drive has the approved file whole."""
            now_ms = int(clock[0].timestamp() * 1000) + 5 * MINUTE
            wrote_ms = int(dt.datetime.fromisoformat(self.result()["at"]).timestamp() * 1000)
            files = [queue_file("approved", self.ROW, int(dt.datetime.fromisoformat(tick["approved_at"]).timestamp() * 1000)),
                     queue_file("results", self.ROW, wrote_ms)]
            return SyncRound([row], files, {files[0]["id"]: tick, files[1]["id"]: self.result()}, now_ms=now_ms)

        def poster() -> list[str]:
            clock[0] += dt.timedelta(minutes=15)
            self.now = clock[0]
            return self.run_poster(self.posting())[1].summary.attention

        row = sheet_row(self.ROW, status="APPROVED", approve=True, status_at=tick["approved_at"], note="Approved: the poster picks it up on its next run.")
        file.write_text(json.dumps(tick)[:100], encoding="utf-8")
        self.assertEqual([], poster())
        first = sync(row)
        self.assertEqual(([], None), (first.codes(), first.update(self.ROW)))  # one bad moment
        self.assertEqual(["approval_shape_invalid"], poster())
        said = sync(row)
        self.assertEqual((["AP_APPROVED_FILE_UNREADABLE"], [], "HELD", self.UNREAD),
                         (said.codes(), said.writes, said.update(self.ROW)["status"], said.update(self.ROW)["note"]))
        row = dict(row, **said.update(self.ROW))
        for approve in (True, False):  # told once; a cleared box changes nothing, as on every hold that is tried again
            poster()
            again = sync(dict(row, approve=approve))
            self.assertEqual(([], [], None), (again.codes(), again.writes, again.update(self.ROW)))
        self.assertEqual("0 posted, 1 held, 0 not posted, 0 cancelled, 0 dry run", self.notice(row["note"])["short"])
        # Whole again, but this run posts other bills first: the row says what is true, without an alert.
        self.put(tick)
        with mock.patch.object(poster_tests.ap.Poster, "_ac2_gate", lambda _self: poster_tests.ap.RUN_BUDGET):
            self.assertEqual([], poster())
        waits = sync(row)
        self.assertEqual(([], "APPROVED", "Approved: the poster picks it up on its next run."),
                         (waits.codes(), waits.update(self.ROW)["status"], waits.update(self.ROW)["note"]))
        for start in (row, dict(row, **waits.update(self.ROW))):
            self.assertEqual([], poster())
            posted = sync(start)
            self.assertEqual(([], "POSTED"), (posted.codes(), posted.update(self.ROW)["status"]))
        self.assertEqual(2, len(self.bridge.posts))

    def test_a_file_that_could_not_be_read_says_nothing_about_a_later_tick_or_a_final_answer(self) -> None:
        self.put(poster_tests.approved())
        self.bridge.mode = "refused"
        self.run_poster(self.posting())
        marked = {**self.result(), "approved_file_unreadable": "approval_shape_invalid"}
        final = self.sync(self.approved_row(), marked)  # the answer to this very tick is final
        self.assertEqual([], final.codes())
        self.assertTrue(final.update(self.ROW)["note"].startswith("Not posted (ac2_refused_duplicate): "))
        early = self.sync(self.approved_row(), {**marked, "at": "2027-01-09T08:59:00+08:00", "approved_at": "2027-01-08T09:00:00+08:00"})
        self.assertEqual((["AP_RESULT_KEY_MISMATCH"], None), (early.codes(), early.update(self.ROW)))  # as before: last tried before this tick
        for bad in ("", 5, True, "Has Spaces", ["approval_shape_invalid"]):
            with self.subTest(bad=bad):
                refused = self.sync(self.approved_row(), {**marked, "approved_file_unreadable": bad})
                self.assertEqual((["AP_RESULT_FILE_INVALID"], None), (refused.codes(), refused.update(self.ROW)))

    def test_a_trial_run_row_says_that_its_file_cannot_be_read(self) -> None:
        # #197 row 189: "Dry run: would post" is no longer true once the poster cannot read the file.
        row, trial = self.approved_row(), self.settings()
        would = "Dry run: would post. Nothing was posted."
        for cut, codes, status, note in ((False, [], "DRY_RUN", would), (True, [], "DRY_RUN", would),  # one bad moment
                                         (True, ["AP_APPROVED_FILE_UNREADABLE"], "HELD", self.UNREAD), (True, [], "HELD", self.UNREAD),
                                         (False, [], "DRY_RUN", would)):
            said = self.quarter(row, trial, cut)
            self.assertEqual((codes, status, note), (said.codes(), row["status"], row["note"]))
        self.assertEqual([], self.bridge.posts)

    def test_the_codes_a_bill_was_sent_with_stay_on_the_row_while_its_file_cannot_be_read(self) -> None:
        # #197 row 189: the approval page reads this sentence, and shows the codes that the bill was sent with.
        sent_with = " It was sent with account_code 6100-000, not with what this row shows now."
        self.bridge.mode = "login_refused"  # held and tried again, so the row still waits once its file reads
        row = self.approved_row()
        row["note"] += sent_with
        for cut, alerts, start in ((False, [], "Held (ac2_login_refused): "), (True, [], "Held (ac2_login_refused): "),
                                   (True, ["AP_APPROVED_FILE_UNREADABLE"], self.UNREAD), (True, [], self.UNREAD),
                                   (False, [], "Held (ac2_login_refused): ")):
            said = self.quarter(row, self.posting(), cut)
            self.assertEqual((alerts, "HELD"), (said.codes(), row["status"]))
            self.assertTrue(row["note"].startswith(start) and row["note"].endswith(sent_with), row["note"])
            self.assertEqual(1, row["note"].count("It was sent with"))

    def test_a_row_stays_held_when_its_unreadable_file_is_then_gone_from_the_posters_folder(self) -> None:
        # #197 row 188: the row went back to "Approved: the poster picks it up on its next run.", with no further alert.
        for before in ("first file", "refused under an earlier tick", "stopped in the middle of the post"):
            with self.subTest(before=before):
                self.setUp()
                row = self.approved_row()
                if before == "refused under an earlier tick":
                    self.bridge.mode = "refused"
                    self.put(poster_tests.approved(approved_at="2027-01-08T09:00:00+08:00"))
                    self.run_poster(self.posting())
                elif before == "stopped in the middle of the post":
                    self.bridge.mode = "killed_before_save"
                    self.put(poster_tests.approved())
                    with self.assertRaises(KeyboardInterrupt):
                        self.run_poster(self.posting())
                    self.now += dt.timedelta(minutes=15)
                self.bridge.mode = "ok"
                file = self.tmp / "queue" / "approved" / (self.ROW + ".json")
                file.write_text(json.dumps(poster_tests.approved())[:100], encoding="utf-8")
                self.run_poster(self.posting())  # one bad moment
                told = [self.quarter(row, self.posting(), cut=True).codes()]
                for _ in range(4):
                    told.append(self.quarter(row, self.posting(), gone=True).codes())
                    self.assertEqual(("HELD", self.UNREAD), (row["status"], row["note"]))
                self.assertEqual([["AP_APPROVED_FILE_UNREADABLE"], [], [], [], []], told)  # one alert for the bill
                self.assertEqual([], self.quarter(row, self.posting()).codes())
                self.assertEqual(("POSTED", 1), (row["status"], len(self.book.pis)))

    def test_a_post_is_copied_with_its_pi_number(self) -> None:
        self.put(poster_tests.approved())
        self.run_poster(self.posting())
        result = self.result()
        self.assertEqual("POSTED", result["status"])
        posted = self.sync(self.approved_row(), result)
        self.assertEqual(("POSTED", result["ac2_doc_no"], "Posted into AutoCount."),
                         tuple(posted.update(self.ROW)[k] for k in ("status", "ac2_doc_no", "note")))
        self.assertEqual([], posted.codes())


# ------------------------------------------------------------------------------------------------ Consignment
class ConsignmentApprovalRowTests(unittest.TestCase):
    def match(self, rows=None) -> dict:
        return consign.checked(rows=rows)["json"]

    def plan(self, check: dict, approval_rows: bool = True, trial_result: str = "MATCH") -> dict:
        verified = {"kind": "CONSIGN_MATCH", "ref": "consign:x", "short": "x",
                    "lines": ["Consignment invoice check: MATCH",
                              "Check note: https://drive.google.com/file/d/" + NOTE_ID + "/view",
                              "Invoice PDF: https://drive.google.com/file/d/" + PDF_ID + "/view"],
                    "trial_result": trial_result, "trial_file_id": PDF_ID}
        refs = {"Supplier Settings": [dict(consign.settings(), approval_rows=approval_rows)], "Check Invoice": [check],
                "Decide What To File": [{"store": True}], "Verify Stored Files": [verified]}
        return out(CONSIGN, "Plan Approval Row", [{"gmail_message_id": "18f0a1b2c3d4e5f6", "trial_problem": False}], refs)[0]

    def test_a_match_carries_exact_posting_lines(self) -> None:
        check = self.match()
        self.assertEqual("MATCH", check["result"])
        self.assertEqual("", check["posting_problem"])
        self.assertEqual([{"item_code": "XB-TENT-2P-001", "qty": "2", "unit_cost": "100", "description": "Example Tent 2 person"},
                          {"item_code": "XB-STOVE-01", "qty": "3", "unit_cost": "25.5", "description": "Example Stove"},
                          {"item_code": "XB-MUG-300", "qty": "10", "unit_cost": "4.2", "description": "Example Mug"}],
                         check["posting_lines"])

    def test_a_report_without_codes_or_exact_numbers_gets_no_row(self) -> None:
        no_codes = [dict(row, **{"Item Code": ""}) for row in consign.report_rows()]
        check = self.match(rows=no_codes)
        self.assertEqual(("MATCH", None, "REPORT_HAS_NO_ITEM_CODES"), (check["result"], check["posting_lines"], check["posting_problem"]))
        planned = self.plan(check)
        self.assertEqual((None, True, "REPORT_HAS_NO_ITEM_CODES"),
                         (planned["approval_request"], planned["approval_problem"], planned["approval_code"]))

    def test_plan_to_add_row_end_to_end(self) -> None:
        planned = self.plan(self.match())
        self.assertFalse(planned["approval_problem"])
        self.assertFalse(planned["trial_problem"])
        request = planned["approval_request"]
        (valid,) = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                         "When Called By Another Workflow": [request]})
        self.assertTrue(valid["valid"], valid)
        payload = json.loads(valid["pending_content"])["payload"]
        assert_poster_accepts_payload(self, payload)
        self.assertEqual(("318.50", "0.00", "318.50", "INV-0042", "2026-11-05", "2026-11-12"),
                         (payload["subtotal"], payload["tax"], payload["total"], payload["invoice_no"],
                          payload["invoice_date"], payload["due_date"]))
        self.assertEqual("https://drive.google.com/file/d/" + PDF_ID + "/view", payload["drive_link"])

    def test_prices_of_the_price_list_go_to_the_poster_and_not_into_the_sheet(self) -> None:
        """#197 slice S3: the supplier's report has no cost, so the posting lines carry the price list's price."""
        planned = self.plan(consign.list_checked()["json"])
        self.assertFalse(planned["approval_problem"])
        (valid,) = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                         "When Called By Another Workflow": [planned["approval_request"]]})
        self.assertTrue(valid["valid"], valid)
        payload = json.loads(valid["pending_content"])["payload"]
        assert_poster_accepts_payload(self, payload)
        self.assertEqual([(g[0], str(g[3]), price) for g, price in zip(consign.GOODS, consign.LIST_PRICES)],
                         [(line["item_code"], line["qty"], line["unit_cost"]) for line in payload["lines"]])
        for price in consign.LIST_PRICES:
            self.assertNotIn(price, json.dumps(valid["sheet_row"]))

    def test_a_check_again_that_matches_adds_the_row(self) -> None:
        """A filed MISMATCH, the price list corrected, the email run again: the new note is a MATCH, so the row comes."""
        wrong = consign.price_sheet(consign.price_rows(consign.changed(consign.GOODS, 0, price=11.40)))
        filed = consign.ok(consign.decide(consign.list_checked(sheet=wrong)))
        check = consign.list_checked(list_time="2026-11-06T02:00:00.000Z")
        prepared = consign.ok(consign.decide(check, consign.as_filed(filed, "FIRST_FILE_")))
        (verified,) = consign.ok(consign.FilingTests.upload_round(None, prepared, file_id="SECOND_FILE_%d"))
        refs = {"Supplier Settings": [dict(consign.list_settings(), approval_rows=True)], "Check Invoice": [check["json"]],
                "Decide What To File": [prepared[0]["json"]], "Verify Stored Files": [verified["json"]]}
        (planned,) = out(CONSIGN, "Plan Approval Row", [{"gmail_message_id": "18f0a1b2c3d4e5f6"}], refs)
        self.assertEqual(("FIRST_FILE_0", "SECOND_FILE_0"),
                         (planned["approval_request"]["pdf_file_id"], planned["approval_request"]["check_note_file_id"]))

    def test_no_row_unless_switched_on_and_filed_as_match(self) -> None:
        check = self.match()
        self.assertIsNone(self.plan(check, approval_rows=False)["approval_request"])
        self.assertIsNone(self.plan(check, trial_result="MISMATCH")["approval_request"])
        self.assertIsNone(self.plan(dict(check, result="MISMATCH"), trial_result="MISMATCH")["approval_request"])
        self.assertIsNone(self.plan(dict(check, result="MISMATCH"), approval_rows=False)["approval_request"])
        self.assertFalse(self.plan(check, approval_rows=False)["approval_problem"])

    def add_row(self, request: dict, rows: list[dict]) -> tuple[dict, dict]:
        """Validate Row Request, then Find Existing Row on a Sheet that holds these rows."""
        (valid,) = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS], "When Called By Another Workflow": [request]})
        self.assertTrue(valid["valid"], valid)
        return valid, run(ADD, "Find Existing Row", [batch(rows)], {"Validate Row Request": [valid]})

    def test_a_match_on_totals_only_says_so_in_the_sheet(self) -> None:
        """#197 row 43: the invoice's lines contradict themselves, but its subtotal is right."""
        check = consign.checked(text=consign.invoice_text(amounts=[200.00, 80.00, 38.50]))["json"]
        self.assertEqual(("MATCH", True), (check["result"], check["total_only"]))
        valid, found = self.add_row(self.plan(check)["approval_request"], [])
        self.assertEqual("MATCH (totals only)", valid["sheet_row"]["check_result"])
        self.assertIn("MATCH (totals only)", found["output"][0]["json"]["row_values"])
        # The file for the poster is the same as for a full MATCH.
        full, _ = self.add_row(self.plan(self.match())["approval_request"], [])
        self.assertEqual("MATCH", full["sheet_row"]["check_result"])
        self.assertEqual(full["payload_sha256"], valid["payload_sha256"])
        assert_poster_accepts_payload(self, json.loads(valid["pending_content"])["payload"])

    def test_a_filed_match_that_is_no_longer_one_reports_a_missing_row(self) -> None:
        """#197 row 42: the row was never added, then a price was changed, so no later check can add it."""
        wrong = consign.price_sheet(consign.price_rows(consign.changed(consign.GOODS, 0, price=11.40)))
        for name, check in {"MISMATCH": consign.list_checked(sheet=wrong)["json"],
                            "CANNOT_CHECK": consign.list_checked(sheet=consign.price_sheet([]))["json"]}.items():
            with self.subTest(name):
                self.assertEqual(name, check["result"])
                request = self.plan(check)["approval_request"]
                self.assertIsNotNone(request)
                self.assertEqual(("LOOK_ONLY", []), (request["check_result"], request["lines"]))
                self.assertEqual(set(row_request()), set(request))
                valid, missing = self.add_row(request, [sheet_row("consign-aaaaaaaaaaaa0001")])
                self.assertEqual((False, "AP_ROW_MISSING"), (missing["ok"], missing.get("error")))
                self.assertNotIn("pending_content", valid)
                # The row is there: Add Row answers `exists`, whatever the stored figures are, and nobody is told.
                stored, _ = self.add_row(self.plan(consign.list_checked()["json"])["approval_request"], [])
                self.assertEqual(stored["row_id"], valid["row_id"])
                _, found = self.add_row(request, [sheet_row(valid["row_id"], status="POSTED")])
                there = found["output"][0]["json"]
                self.assertIs(there["row_exists"], True)
                (answer,) = out(ADD, "Compare Pending File", [{"statusCode": 200, "body": json.loads(stored["pending_content"])}],
                                {"Find Existing Row": [there], "Pick Pending File": [{"file_id": "FILE_PENDING_01"}]})
                self.assertEqual({"outcome": "exists", "reason": "", "row_id": valid["row_id"]}, answer)
                bad = validate_row(dict(request, intake_key=""))
                self.assertEqual("AP_ROW_INTAKE_KEY", bad["output"][0]["json"]["reason"])

    def test_a_missing_row_reaches_one_alert_that_says_so(self) -> None:
        planned = {"gmail_message_id": "18f0a1b2c3d4e5f6", "approval_problem": False, "approval_code": ""}
        refs = {"Plan Approval Row": [planned]}
        message = error(CONSIGN, "Check Approval Row Added", [{"outcome": "failed", "reason": "AP_ROW_MISSING"}], refs)
        (noted,) = out(CONSIGN, "Note Approval Row Problem", [{"error": message}], refs)
        (item,) = out(CONSIGN, "Report Problems After Filing", [noted], {"Supplier Settings": [{"id": "18f0a1b2c3d4e5f6"}]})
        text = " ".join(item["alert"]["lines"])
        self.assertIn("...5f6 (AP_ROW_MISSING).", text)
        self.assertIn("filed as MATCH but has no approval row", text)
        self.assertTrue(run(OPS, "Validate Alert Request", [dict(item["alert"], system="CONSIGN-INV")])["ok"])

    def test_add_row_answers_and_problem_codes(self) -> None:
        planned = {"gmail_message_id": "18f0a1b2c3d4e5f6", "approval_problem": False, "approval_code": ""}
        refs = {"Plan Approval Row": [planned]}
        for outcome in ("added", "exists"):
            self.assertFalse(out(CONSIGN, "Check Approval Row Added", [{"outcome": outcome, "reason": ""}], refs)[0]["approval_problem"])
        message = error(CONSIGN, "Check Approval Row Added", [{"outcome": "held", "reason": "AP_ROW_PAYLOAD_CHANGED"}], refs)
        self.assertEqual("AP_ROW_FAILED: held:AP_ROW_PAYLOAD_CHANGED", message)
        (noted,) = out(CONSIGN, "Note Approval Row Problem", [{"error": message}], refs)
        self.assertEqual((True, "AP_ROW_PAYLOAD_CHANGED"), (noted["approval_problem"], noted["approval_code"]))

    def test_an_approval_row_problem_fails_the_run_after_the_batch(self) -> None:
        handled = [{"gmail_message_id": "18f0a1b2c3d4e5f6", "approval_problem": True, "approval_code": "AP_ROW_TOTAL"},
                   {"gmail_message_id": "18f0a1b2c3d4e999", "approval_problem": False}]
        (item,) = out(CONSIGN, "Report Problems After Filing", handled,
                      {"Supplier Settings": [{"id": item["gmail_message_id"]} for item in handled]})
        alert = item["alert"]
        self.assertEqual("run_failed:approval_row_failed", alert["short"])
        self.assertIn("AP approval row not added for Gmail message(s) ending ...5f6 (AP_ROW_TOTAL).", alert["lines"])
        accepted = run(OPS, "Validate Alert Request", [dict(alert, system="CONSIGN-INV")])
        self.assertTrue(accepted["ok"], accepted)


# ------------------------------------------------------------------------------------------------ v2 bills (#197)
# Plan r2 of #197, slice R2: one bill of a known payable goes through the supplier table (Suppliers tab) and the
# AutoCount lists (Lists tab). Fake data only: example.com senders, made-up codes and registration numbers.
REG_NO = "EX-REG-0001"
POWER = {"source": "energygrid", "match_value": "", "supplier_label": "Example Power", "handling": "post",
         "creditor_code": "400-E001", "account_code": "6100-000", "tax_code": "TX-9", "nontax_code": "NR-0", "note": ""}
LIST_ROWS = [
    {"creditor_code": "400-E001", "creditor_name": "Example Power Pte Ltd", "creditor_active": "TRUE",
     "account_code": "6100-000", "account_name": "Utilities", "account_type": "EX", "account_active": "TRUE",
     "tax_code": "TX-9", "tax_rate": "9", "tax_description": "Purchases with GST", "as_at": "2026-12-01T11:45:00+08:00"},
    {"creditor_code": "400-E002", "creditor_name": "Example Closed Pte Ltd", "creditor_active": "FALSE",
     "account_code": "6200-000", "account_name": "Repairs", "account_type": "EX", "account_active": "TRUE",
     "tax_code": "NR-0", "tax_rate": "0", "tax_description": "Not GST registered"},
    {"account_code": "6300-000", "account_name": "Old account", "account_type": "EX", "account_active": "FALSE"},
]


def bill_request(**overrides) -> dict:
    request = {"kind": "expense_ap", "source": "energygrid", "sender": "billing@example.com", "reg_no": REG_NO,
               "printed_supplier": "Example Power Pte Ltd", "invoice_no": "EB-0001", "invoice_date": "2026-11-05",
               "due_date": "2026-11-26", "currency": "SGD",
               "lines": [{"description": "Electricity Nov 2026", "amount": "100.00", "taxable": True}],
               "subtotal": "100.00", "tax": "9.00", "total": "109.00", "check_flags": [],
               "pdf_sha256": PDF_SHA, "pdf_file_id": PDF_ID, "check_note_file_id": ""}
    request.update(overrides)
    return request


def bill_valid(**overrides) -> dict:
    return out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                 "When Called By Another Workflow": [bill_request(**overrides)]})[0]


def bill_find(suppliers: list[dict], lists: list[dict] = LIST_ROWS, **overrides) -> dict:
    valid = bill_valid(**overrides)
    return out(ADD, "Find Existing Row", [batch([], suppliers=suppliers, lists=lists)], {"Validate Row Request": [valid]})[0]


def bill_pending(**overrides) -> tuple[str, dict]:
    valid = bill_valid(**overrides)
    return valid["row_id"], json.loads(valid["pending_content"])


def bill_row(row_id: str, status: str = "WAITING", codes: tuple = ("400-E001", "6100-000", "TX-9"), **cells) -> dict:
    row = sheet_row(row_id, status=status, supplier="Example Power", invoice_no="EB-0001", total="109.00",
                    check_result="READ", check_note_link="", creditor_code=codes[0], account_code=codes[1],
                    tax_code=codes[2])
    row.update(cells)
    return row


class BillRowTests(unittest.TestCase):
    """R2 acceptance on Add Row: a bill becomes NO_SUPPLIER or WAITING from the supplier table, never approved."""

    def test_a_bill_carries_its_lines_flags_and_a_v2_pending_file(self) -> None:
        valid = bill_valid()
        self.assertTrue(valid["valid"], valid)
        self.assertEqual(("expense_ap", "xb.ap_posting.pending.v2"), (valid["kind"], valid["pending_schema"]))
        pending = json.loads(valid["pending_content"])
        self.assertEqual("xb.ap_posting.pending.v2", pending["schema"])
        self.assertEqual(canonical_sha(pending["payload"]), pending["payload_sha256"])
        self.assertEqual({"kind": "expense_ap", "source": "energygrid", "sender": "billing@example.com", "reg_no": REG_NO,
                          "printed_supplier": "Example Power Pte Ltd", "invoice_no": "EB-0001", "invoice_date": "2026-11-05",
                          "due_date": "2026-11-26", "currency": "SGD",
                          "lines": [{"description": "Electricity Nov 2026", "amount": "100.00", "taxable": True}],
                          "subtotal": "100.00", "tax": "9.00", "total": "109.00", "check_flags": [],
                          "pdf_sha256": PDF_SHA, "drive_link": "https://drive.google.com/file/d/" + PDF_ID + "/view"},
                         pending["payload"])
        self.assertRegex(valid["row_id"], r"^energygrid-[0-9a-f]{16}$")
        self.assertEqual(HEADERS, list(valid["sheet_row"]))
        self.assertEqual({"source": "energygrid", "sender": "billing@example.com", "reg_no": REG_NO}, valid["bill"])
        self.assertEqual(("", "READ", ""), (valid["sheet_row"]["check_note_link"], valid["sheet_row"]["check_result"],
                                            valid["sheet_row"]["check_flags"]))

    def test_the_same_bill_gets_the_same_row_whoever_sent_it(self) -> None:
        first = bill_valid()["row_id"]
        self.assertEqual(first, bill_valid(sender="other@example.com", reg_no=" ex-reg-0001 ")["row_id"])
        self.assertEqual(first, bill_valid(invoice_no="eb-0001")["row_id"])
        self.assertNotEqual(first, bill_valid(invoice_no="EB-0002")["row_id"])
        self.assertNotEqual(first, bill_valid(source="simba")["row_id"])
        # No registration number: the sender is the supplier reference.
        self.assertNotEqual(bill_valid(reg_no="")["row_id"], bill_valid(reg_no="", sender="other@example.com")["row_id"])

    def test_sums_and_gst_that_do_not_add_up_are_flagged_not_refused(self) -> None:
        cases = {
            "sums_off": {"total": "110.00"},
            "gst_off": {"tax": "7.00", "total": "107.00"},
            "sums_off,gst_off": {"tax": "7.00"},
        }
        for want, overrides in cases.items():
            with self.subTest(want):
                valid = bill_valid(**overrides)
                self.assertTrue(valid["valid"], valid)
                self.assertEqual(want, valid["sheet_row"]["check_flags"])
                self.assertEqual(want.split(","), json.loads(valid["pending_content"])["payload"]["check_flags"])
        # GST only on taxable lines, rounded half up: 9% of 50.05 = 4.5045 -> 4.50. The reader's own flags are kept.
        mixed = bill_valid(lines=[{"description": "Power", "amount": "50.05", "taxable": True},
                                  {"description": "Deposit", "amount": "20.00", "taxable": False}],
                           subtotal="70.05", tax="4.50", total="74.55", check_flags=["scanned"])
        self.assertEqual("scanned", mixed["sheet_row"]["check_flags"])

    def test_bad_bill_requests_are_rejected_with_a_fixed_code(self) -> None:
        cases = {
            "AP_ROW_KEYS": bill_request(intake_key="Example Consignor-INV-0042"),
            "AP_ROW_KIND": bill_request(kind="consignment_pi"),
            "AP_ROW_SOURCE": bill_request(source="shopify"),
            "AP_ROW_CURRENCY": bill_request(currency="USD"),
            "AP_ROW_SENDER": bill_request(sender="not an address"),
            "AP_ROW_REG_NO": bill_request(reg_no="no!"),
            "AP_ROW_SUPPLIER": bill_request(printed_supplier="x" * 81),
            "AP_ROW_FLAGS": bill_request(check_flags=["made_up"]),
            "AP_ROW_LINES": bill_request(lines=[{"description": "x", "amount": "1.00"}]),
            "AP_ROW_LINKS": bill_request(check_note_file_id="bad id"),
        }
        for reason, request in cases.items():
            with self.subTest(reason):
                (item,) = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                                "When Called By Another Workflow": [request]})
                self.assertEqual({"valid": False, "reason": reason}, item)

    def test_a_bill_with_no_mapping_becomes_no_supplier(self) -> None:
        found = bill_find([dict(POWER, source="simba")])
        row = found["sheet_row"]
        self.assertFalse(found["row_exists"])
        self.assertEqual(("NO_SUPPLIER", "Example Power Pte Ltd", "", "", "", "READ"),
                         (row["status"], row["supplier"], row["creditor_code"], row["account_code"], row["tax_code"],
                          row["check_result"]))
        self.assertEqual("No matching supplier (no_mapping): no supplier-table row for source energygrid (registration"
                         " number on the bill " + REG_NO + ", sent by billing@example.com). Add one on the approval page"
                         " (Add to supplier table) or in the Suppliers tab.", row["note"])
        self.assertEqual([row[h] for h in HEADERS], found["row_values"])

    def test_a_mapping_with_a_known_creditor_waits_with_the_table_defaults(self) -> None:
        found = bill_find([POWER, dict(POWER, source="simba", creditor_code="400-E002")])
        row = found["sheet_row"]
        self.assertEqual(("WAITING", "Example Power", "400-E001", "6100-000", "TX-9", ""),
                         (row["status"], row["supplier"], row["creditor_code"], row["account_code"], row["tax_code"], row["note"]))
        self.assertEqual("6100-000", found["row_values"][HEADERS.index("account_code")])

    def test_a_creditor_not_in_autocount_yet_is_no_supplier(self) -> None:
        for code in ("400-E002", "400-E999"):  # inactive, and not listed at all
            with self.subTest(code):
                row = bill_find([dict(POWER, creditor_code=code)])["sheet_row"]
                self.assertEqual("NO_SUPPLIER", row["status"])
                self.assertTrue(row["note"].startswith("No matching supplier (creditor_missing): the supplier table sends this"
                                                       " bill to creditor " + code + ", "), row["note"])

    def test_two_matching_supplier_rows_or_a_damaged_one_write_nothing(self) -> None:
        refs = {"Validate Row Request": [bill_valid()]}
        cases = {
            "AP_SUPPLIER_AMBIGUOUS": [POWER, dict(POWER, match_value=REG_NO.lower(), supplier_label="Example Power 2")],
            "AP_SUPPLIERS_INVALID": [dict(POWER, account_code="")],
        }
        for code, suppliers in cases.items():
            with self.subTest(code):
                message = error(ADD, "Find Existing Row", [batch([], suppliers=suppliers, lists=LIST_ROWS)], refs)
                self.assertTrue(message.startswith(code), message)
        # Rows of the same source that name another sender do not match; case and spaces do not count.
        (one,) = out(ADD, "Find Existing Row", [batch([], suppliers=[dict(POWER, match_value="other@example.com"),
                                                                     dict(POWER, match_value="BILLING@example.com ")],
                                                      lists=LIST_ROWS)], refs)
        self.assertEqual("WAITING", one["sheet_row"]["status"])

    def test_an_ap_inbox_row_must_name_the_registration_number(self) -> None:
        inbox = dict(POWER, source="ap_inbox", supplier_label="Example Landlord")
        self.assertTrue(error(ADD, "Find Existing Row", [batch([], suppliers=[inbox], lists=LIST_ROWS)],
                              {"Validate Row Request": [bill_valid(source="ap_inbox", sender="")]})
                        .startswith("AP_SUPPLIERS_INVALID"))
        row = bill_find([dict(inbox, match_value=REG_NO)], source="ap_inbox", sender="")["sheet_row"]
        self.assertEqual(("WAITING", "Example Landlord"), (row["status"], row["supplier"]))
        other = bill_find([dict(inbox, match_value="EX-REG-0002")], source="ap_inbox", sender="")["sheet_row"]
        self.assertEqual("NO_SUPPLIER", other["status"])

    def test_a_consignment_request_is_unchanged(self) -> None:
        (valid,) = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                         "When Called By Another Workflow": [row_request()]})
        pending = json.loads(valid["pending_content"])
        self.assertEqual(("consignment_pi", "xb.ap_posting.pending.v1", None), (valid["kind"], pending["schema"], valid["bill"]))
        self.assertEqual(["check_result", "creditor_name", "currency", "drive_link", "due_date", "invoice_date", "invoice_no",
                          "lines", "pdf_sha256", "subtotal", "supplier", "tax", "total"], sorted(pending["payload"]))
        # The supplier table is not consulted: an empty or a two-row table changes nothing for a consignment invoice.
        for suppliers in ([], [POWER, POWER]):
            (found,) = out(ADD, "Find Existing Row", [batch([], suppliers=suppliers, lists=[])], {"Validate Row Request": [valid]})
            self.assertEqual(("WAITING", SUPPLIER, "", "", "", "", ""),
                             tuple(found["sheet_row"][k] for k in ("status", "supplier", "note", *CODES, "check_flags")))


class BillSyncTests(unittest.TestCase):
    """R2 acceptance on Sync: NO_SUPPLIER is never approved, a mapping moves it to WAITING, a tick writes approved v2
    with the codes the row holds."""

    def round(self, row: dict, pending: dict, suppliers=(POWER,), lists=LIST_ROWS, **kw) -> SyncRound:
        files = [queue_file("pending", row["row_id"], NOW_MS - 90 * MINUTE)]
        return SyncRound([row], files, {files[0]["id"]: pending}, suppliers=list(suppliers), lists=list(lists), **kw)

    def test_a_tick_on_no_supplier_is_refused_and_writes_nothing(self) -> None:
        row_id, pending = bill_pending()
        sync = self.round(bill_row(row_id, status="NO_SUPPLIER", codes=("", "", ""), approve=True,
                                   note="No matching supplier (no_mapping): old text"), pending, suppliers=[])
        self.assertEqual([], sync.writes)
        update = sync.update(row_id)
        self.assertEqual("NO_SUPPLIER", update["status"])
        self.assertTrue(update["note"].startswith("No matching supplier (no_mapping): no supplier-table row"), update)
        self.assertTrue(update["note"].endswith("Approve does nothing until then: clear it."), update)
        self.assertEqual([], sync.codes())

    UNMAPPED = {"status": "NO_SUPPLIER", "codes": ("", "", ""), "supplier": "Example Power Pte Ltd", "note": "No matching supplier (no_mapping): x"}

    def test_a_new_mapping_moves_the_row_to_waiting_with_the_defaults(self) -> None:
        row_id, pending = bill_pending()
        row = bill_row(row_id, **self.UNMAPPED)
        # First the codes come into the row. It opens for Approve one sync later, so nobody ticks a bill whose codes were not there.
        sync = self.round(row, pending)
        self.assertEqual([], sync.writes)
        self.assertEqual({"status": "NO_SUPPLIER", "status_at": sgt(NOW_MS), "ac2_doc_no": "",
                          "note": self.filled(NOW_MS), "supplier": "Example Power",
                          "creditor_code": "400-E001", "account_code": "6100-000", "tax_code": "TX-9"}, sync.update(row_id))
        letters = sorted(d["range"].split("!")[1].rstrip("0123456789") for d in sync.built["body"]["data"])
        self.assertEqual(["B", "L", "M", "N", "O", "P", "Q", "R"], letters)  # supplier, the automation columns, the codes
        filled, later = dict(row, **sync.update(row_id)), NOW_MS + 15 * MINUTE
        # status_at stays the time in the note: they prove that the row was opened with the codes of that time.
        self.assertEqual({"status": "WAITING", "status_at": sgt(NOW_MS)}, self.round(filled, pending, now_ms=later).update(row_id))
        # A box ticked before the mapping: the row stays NO_SUPPLIER until both boxes are clear.
        ticked = self.round(dict(row, approve=True), pending)
        self.assertEqual([], ticked.writes)
        self.assertEqual("NO_SUPPLIER", ticked.update(row_id)["status"])
        self.assertTrue(ticked.update(row_id)["note"].startswith("Supplier found (Example Power), but a box is ticked"))

    @staticmethod
    def filled(at_ms: int, table: str = "") -> str:
        return ("Supplier found (Example Power) at %s: check the codes.%s Approve works once the status is WAITING, at the next sync"
                " (within about 15 minutes)." % (sgt(at_ms), table and " The supplier table says %s." % table))

    def test_a_code_somebody_typed_is_never_written_over(self) -> None:
        """#197 row 149. The table may be changed meanwhile too: its codes come only into empty cells, and the note names the others."""
        row_id, pending = bill_pending()
        empty = bill_row(row_id, **self.UNMAPPED)
        came_in = dict(empty, **self.round(empty, pending).update(row_id))
        changed = dict(POWER, account_code="6200-000")
        cases = {
            "typed before the supplier was found": (dict(empty, account_code="6200-000"), POWER, "6200-000", "account_code 6100-000"),
            "typed after the codes came in": (dict(came_in, account_code="6200-000"), POWER, "6200-000", "account_code 6100-000"),
            "the table was changed after the codes came in": (came_in, changed, "6100-000", "account_code 6200-000"),
            "two codes typed": (dict(came_in, account_code="6200-000", tax_code="NR-0"), POWER, "6200-000", "account_code 6100-000 and tax_code TX-9"),
            "all as in the table": (came_in, POWER, "6100-000", ""),
        }
        for what, (row, power, account, table) in cases.items():
            with self.subTest(what):
                for minutes in (15, 30):
                    update = self.round(row, pending, suppliers=[power], now_ms=NOW_MS + minutes * MINUTE).update(row_id) or {}
                    self.assertNotIn("account_code", update)
                    row = dict(row, **update)
                    if row["status"] == "WAITING":
                        break
                self.assertEqual(("WAITING", "400-E001", account), (row["status"], row["creditor_code"], row["account_code"]))
                self.assertEqual(self.filled(NOW_MS if what == "all as in the table" else NOW_MS + 15 * MINUTE, table), row["note"])
                (write,) = self.round(dict(row, approve=True), pending, suppliers=[power], now_ms=NOW_MS + 45 * MINUTE).writes
                self.assertEqual(account, json.loads(write["content"])["codes"]["account_code"])
        # A code cleared again after the codes came in is filled in first, so the row does not open without it.
        update = self.round(dict(came_in, account_code=""), pending, now_ms=NOW_MS + 15 * MINUTE).update(row_id)
        self.assertEqual(("NO_SUPPLIER", "6100-000"), (update["status"], update.get("account_code")))

    def test_two_syncs_never_open_a_row_with_codes_nobody_saw(self) -> None:
        """#197 row 149: a slow sync read the row while it was empty. Its codes, of a table that was changed, come in while others open the row."""
        row_id, pending = bill_pending()
        empty = bill_row(row_id, **self.UNMAPPED)
        slow = self.round(empty, pending, suppliers=[dict(POWER, account_code="6200-000")], now_ms=NOW_MS + 5000).update(row_id)
        came_in = dict(empty, **self.round(empty, pending).update(row_id))
        opens = self.round(came_in, pending, now_ms=NOW_MS + MINUTE).update(row_id)
        self.assertEqual("WAITING", opens["status"])
        # The person ticked at 6100-000, before or after the row was open. Whichever sync writes last, 6200-000 is not sent on that tick.
        for order in ((slow, opens), (opens, slow), (slow, opens, opens), (opens, slow, opens)):
            with self.subTest([update["status"] for update in order]):
                row = dict(came_in, approve=True)
                for update in order:
                    row.update(update)
                self.assertEqual("6200-000", row["account_code"])
                for minutes in (15, 30):
                    sync = self.round(row, pending, now_ms=NOW_MS + minutes * MINUTE)
                    self.assertEqual(([], []), (sync.writes, sync.codes()))
                    row.update(sync.update(row_id) or {})
                    self.assertEqual("NO_SUPPLIER", row["status"])
                    self.assertIn("lear Approve", row["note"])
                # Cleared: the row opens again within two syncs, with the codes that stand in it, and a new tick is sent.
                row["approve"] = False
                for minutes in (45, 60):
                    row.update(self.round(row, pending, now_ms=NOW_MS + minutes * MINUTE).update(row_id) or {})
                self.assertEqual("WAITING", row["status"])
                self.assertIsNone(self.round(row, pending, now_ms=NOW_MS + 75 * MINUTE).update(row_id))
                (write,) = self.round(dict(row, approve=True), pending, now_ms=NOW_MS + 90 * MINUTE).writes
                self.assertEqual("6200-000", json.loads(write["content"])["codes"]["account_code"])

    def test_a_refused_tick_is_never_sent_by_a_sync_that_opens_the_row(self) -> None:
        """Review of #197 row 149: the note of the refused tick stands in the row, so nothing says when its codes came in."""
        row_id, pending = bill_pending()
        empty = bill_row(row_id, **self.UNMAPPED)
        slow = self.round(empty, pending, suppliers=[dict(POWER, account_code="6200-000")], now_ms=NOW_MS + 5000).update(row_id)
        for codes, late in (("the same codes", {}), ("codes of a slow sync", slow)):
            with self.subTest(codes):
                row = dict(empty, **self.round(empty, pending).update(row_id))
                opens = self.round(row, pending, now_ms=NOW_MS + MINUTE).update(row_id)
                self.assertEqual("WAITING", opens["status"])
                row.update(late, approve=True)
                row.update(self.round(row, pending, now_ms=NOW_MS + MINUTE + 5000).update(row_id))
                self.assertIn("but a box is ticked", row["note"])
                row.update(opens)
                for minutes in (15, 30, 45):
                    sync = self.round(row, pending, now_ms=NOW_MS + minutes * MINUTE)
                    self.assertEqual(([], []), (sync.writes, sync.codes()))
                    row.update(sync.update(row_id) or {})
                    self.assertEqual("NO_SUPPLIER", row["status"])
                    self.assertIn("lear Approve", row["note"])
                row["approve"] = False
                for minutes in (60, 75):
                    row.update(self.round(row, pending, now_ms=NOW_MS + minutes * MINUTE).update(row_id) or {})
                self.assertEqual("WAITING", row["status"])
                (write,) = self.round(dict(row, approve=True), pending, now_ms=NOW_MS + 90 * MINUTE).writes
                self.assertEqual(row["account_code"], json.loads(write["content"])["codes"]["account_code"])

    def test_the_code_of_the_supplier_table_stays_in_the_note_while_the_row_waits(self) -> None:
        """Review of #197 row 149: the page reads it there, also after a tick that was not sent."""
        row_id, pending = bill_pending()
        says = " The supplier table says account_code 6200-000."
        table = [dict(POWER, account_code="6200-000")]
        row = bill_row(row_id, status_at=sgt(NOW_MS), note=self.filled(NOW_MS, "account_code 6200-000"))
        steps = (({"tax_code": "ZZ", "approve": True}, "Not sent for posting: "), ({"approve": False}, "Ready to approve again (last tick not sent: "),
                 ({"approve": True, "undo": True}, "Approve and Undo are both ticked"), ({"approve": False}, "Undo works only on a posted invoice"))
        for n, (cells, note) in enumerate(steps, 1):
            row.update(cells)
            for again in (0, 5):
                sync = self.round(row, pending, suppliers=table, now_ms=NOW_MS + (n * 15 + again) * MINUTE)
                self.assertEqual([], sync.writes)
                if again:
                    self.assertIsNone(sync.update(row_id), "nothing more to write")
                row.update(sync.update(row_id) or {})
            self.assertTrue(row["note"].startswith(note), row["note"])
            self.assertEqual((1, True), (row["note"].count(says), row["note"].endswith(says)), row["note"])

    def test_a_tick_set_while_the_codes_come_in_is_never_sent(self) -> None:
        """#197 row 50: Sync read the row without a tick, a person ticked it, then Sync wrote the codes."""
        row_id, pending = bill_pending()
        row = bill_row(row_id, **self.UNMAPPED)
        row = dict(row, **self.round(row, pending).update(row_id), approve=True)
        for minutes in (15, 30):
            sync = self.round(row, pending, now_ms=NOW_MS + minutes * MINUTE)
            self.assertEqual([], sync.writes)
            row.update(sync.update(row_id) or {})
            self.assertEqual("NO_SUPPLIER", row["status"])
            self.assertIn("a box is ticked: clear Approve and Undo", row["note"])
        # Cleared: the row opens after two syncs, and only a tick after that is sent.
        row["approve"] = False
        for minutes, status in ((45, "NO_SUPPLIER"), (60, "WAITING")):
            row.update(self.round(row, pending, now_ms=NOW_MS + minutes * MINUTE).update(row_id))
            self.assertEqual(status, row["status"])
        row["approve"] = True
        self.assertEqual(["approved"], [w["kind"] for w in self.round(row, pending, now_ms=NOW_MS + 75 * MINUTE).writes])

    def overlapped(self, late: dict, sent: dict, saved_ms: int, now_ms: int, result: dict | None = None, **ticks) -> SyncRound:
        """The next sync after `late`, the row as the slower of two overlapping syncs wrote it last. The other one had saved `sent`."""
        row_id = late["row_id"]
        files = [queue_file("pending", row_id, NOW_MS - 90 * MINUTE), queue_file("approved", row_id, saved_ms)]
        contents = {files[0]["id"]: bill_pending()[1], files[1]["id"]: sent}
        if result:
            files.append(queue_file("results", row_id, saved_ms + MINUTE))
            contents[files[2]["id"]] = result
        return SyncRound([dict(late, **ticks)], files, contents, suppliers=[POWER], lists=LIST_ROWS, now_ms=now_ms)

    def test_a_late_write_of_an_overlapping_sync_never_hides_a_saved_approval(self) -> None:
        """#197 row 50: two syncs overlap. The slower one read the row before the other one saved its approval, and writes last."""
        row_id, pending = bill_pending()
        bad = bill_row(row_id, codes=("400-E001", "6100-000", "ZZ"), approve=True)
        good = dict(bad, tax_code="TX-9")
        cleared = dict(bad, approve=False, **self.round(bad, pending, now_ms=NOW_MS - 15 * MINUTE).update(row_id))
        cases = {"it refuses the tick": bad, "it opens a refused tick again": cleared, "it fills in the codes": bill_row(row_id, **self.UNMAPPED)}
        # The slow sync decides some seconds after the other one, in the same second, or just before that one's file is stored.
        for what, seen in cases.items():
            for decided, stored in ((8, 6), (4, 6), (5, 6)):
                for approve in (False, True):
                    with self.subTest(what, decided=decided, approve=approve):
                        (write,) = self.round(good, pending, now_ms=NOW_MS + 4000).writes
                        late = dict(good, **self.round(seen, pending, now_ms=NOW_MS + decided * 1000).update(row_id))
                        self.assertIn(late["status"], ("WAITING", "NO_SUPPLIER"))
                        sync = self.overlapped(late, json.loads(write["content"]), NOW_MS + stored * 1000, NOW_MS + 15 * MINUTE, approve=approve)
                        self.assertEqual([], sync.writes)
                        update = sync.update(row_id)
                        self.assertEqual(("APPROVED", sgt(NOW_MS + 4000)), (update["status"], update["status_at"]))
                        self.assertEqual([] if approve else ["AP_CHANGED_AFTER_SEND"], sync.codes())
                        self.assertEqual(not approve, "It was sent for posting before Approve was cleared." in update["note"])

    def test_what_the_poster_said_about_an_approval_that_a_slower_sync_wrote_over(self) -> None:
        """Only a refusal for good, and only of this very approval, says that nothing is under way."""
        row_id, pending = bill_pending()
        (write,) = self.round(bill_row(row_id, approve=True), pending).writes
        late = bill_row(row_id, status_at=sgt(NOW_MS + 8000))
        results = {
            "it refused an earlier one": (result_file(row_id, "HELD", NOW_MS - MINUTE, reason="ac2_refused_other", retry="new_tick", approved_at=sgt(NOW_MS - 2 * MINUTE)), "APPROVED"),
            "it holds this one and tries again": (result_file(row_id, "HELD", NOW_MS + MINUTE, reason="item_not_found", retry="auto", approved_at=sgt(NOW_MS)), "HELD"),
            "it posted this one": (result_file(row_id, "POSTED", NOW_MS + MINUTE, doc="PI-EX101", approved_at=sgt(NOW_MS)), "POSTED"),
        }
        for what, (result, status) in results.items():
            for approve in (False, True):
                with self.subTest(what, approve=approve):
                    sync = self.overlapped(late, json.loads(write["content"]), NOW_MS + 6000, NOW_MS + 15 * MINUTE, result, approve=approve)
                    self.assertEqual([], sync.writes)
                    self.assertEqual((status, "PI-EX101" if status == "POSTED" else ""), tuple(sync.update(row_id)[name] for name in ("status", "ac2_doc_no")))

    def test_an_approval_the_poster_refused_a_minute_ago_is_not_taken_for_a_saved_one(self) -> None:
        """Sync run by hand: approved, refused, cleared and open again, all within five minutes."""
        stored, row = self.approved_bill()
        row_id = row["row_id"]
        refused = result_file(row_id, "HELD", NOW_MS + MINUTE, reason="ac2_refused_other", retry="new_tick", approved_at=stored["approved_at"])
        late = dict(row, approve=False)
        late.update(self.overlapped(late, stored, NOW_MS, NOW_MS + 2 * MINUTE, refused).update(row_id))
        self.assertEqual("WAITING", late["status"])
        still = self.overlapped(late, stored, NOW_MS, NOW_MS + 3 * MINUTE, refused)
        self.assertEqual(([], [], None), (still.codes(), still.writes, still.update(row_id)))
        again = self.overlapped(late, stored, NOW_MS, NOW_MS + 3 * MINUTE, refused, approve=True)
        self.assertEqual(([], ["approved"]), (again.codes(), [w["kind"] for w in again.writes]))

    def test_changing_the_account_then_ticking_writes_approved_v2_with_it(self) -> None:
        row_id, pending = bill_pending()
        sync = self.round(bill_row(row_id, codes=("400-E001", "6200-000", "TX-9"), approve=True), pending)
        (write,) = sync.writes
        self.assertEqual(("approved", FOLDERS["approved"], row_id + ".json"), (write["kind"], write["folder_id"], write["file_name"]))
        self.assertEqual({"schema": "xb.ap_posting.approved.v2", "row_id": row_id, "approved_at": sgt(NOW_MS),
                          "kind": "expense_ap",
                          "codes": {"creditor_code": "400-E001", "account_code": "6200-000", "tax_code": "TX-9", "nontax_code": ""},
                          "payload": pending["payload"], "payload_sha256": pending["payload_sha256"]},
                         json.loads(write["content"]))
        self.assertEqual("APPROVED", sync.update(row_id)["status"])

    def test_lines_without_gst_carry_the_tables_nontax_code(self) -> None:
        row_id, pending = bill_pending(lines=[{"description": "Power", "amount": "100.00", "taxable": True},
                                              {"description": "Deposit", "amount": "20.00", "taxable": False}],
                                       subtotal="120.00", total="129.00")
        (write,) = self.round(bill_row(row_id, approve=True), pending).writes
        self.assertEqual({"creditor_code": "400-E001", "account_code": "6100-000", "tax_code": "TX-9", "nontax_code": "NR-0"},
                         json.loads(write["content"])["codes"])
        row_id, pending = bill_pending(lines=[{"description": "Deposit", "amount": "100.00", "taxable": False}],
                                       tax="0.00", total="100.00")
        (write,) = self.round(bill_row(row_id, approve=True), pending).writes
        self.assertEqual({"creditor_code": "400-E001", "account_code": "6100-000", "tax_code": "", "nontax_code": "NR-0"},
                         json.loads(write["content"])["codes"])

    def test_a_code_autocount_does_not_have_is_not_sent(self) -> None:
        row_id, pending = bill_pending()
        cases = {
            ("400-E002", "6100-000", "TX-9"): "creditor_code 400-E002 is not an active AutoCount creditor",
            ("400-E001", "6300-000", "TX-9"): "account_code 6300-000 is not an active AutoCount account",
            ("400-E001", "6100-000", "ZZ"): "tax_code ZZ is not an AutoCount purchase tax code",
        }
        for codes, problem in cases.items():
            with self.subTest(problem):
                sync = self.round(bill_row(row_id, codes=codes, approve=True), pending)
                self.assertEqual([], sync.writes)
                update = sync.update(row_id)
                self.assertEqual("WAITING", update["status"])
                self.assertTrue(update["note"].startswith("Not sent for posting: " + problem + ". "), update["note"])
                # This tick is used up (#197 row 9): the note says to clear it, fix the code, then approve again.
                self.assertIn("This tick is not used again: clear Approve in the Sheet and wait for this note to change",
                              update["note"])
                self.assertIn("fix the code of this row, on the approval page or in the Sheet", update["note"])
                self.assertTrue(update["note"].endswith("Then approve again."), update["note"])
                self.assertNotIn("sent at", update["note"])
        twin = self.round(bill_row(row_id, approve=True), pending, suppliers=[POWER, dict(POWER, supplier_label="Twin")])
        self.assertEqual([], twin.writes)
        self.assertIn("no longer has exactly one usable row", twin.update(row_id)["note"])
        self.assertIn("fix the supplier table, on the approval page (Supplier table) or in the Suppliers tab", twin.update(row_id)["note"])

    def test_a_tick_left_on_after_not_sent_is_never_sent_later(self) -> None:
        """#197 row 9: the first sync refuses the tick; once the cause is fixed, later syncs still send nothing."""
        row_id, pending = bill_pending()
        good = ("400-E001", "6100-000", "TX-9")
        deposit = {"lines": [{"description": "Deposit", "amount": "100.00", "taxable": False}], "tax": "0.00", "total": "100.00"}
        nontax_id, nontax = bill_pending(**deposit)
        cases = {  # what was wrong at the first sync; the row and tables are right again at the next ones
            "a code of the row": (bill_row(row_id, codes=("400-E001", "6100-000", "ZZ"), approve=True), pending, {}),
            "the supplier table": (bill_row(nontax_id, approve=True), nontax, {"suppliers": [dict(POWER, nontax_code="")]}),
            "a damaged Lists tab": (bill_row(row_id, approve=True), pending, {"tab_values": {"Lists": [["code", "name"]]}}),
        }
        for label, (row, stored, broken) in cases.items():
            with self.subTest(label):
                refused = self.round(row, stored, **broken).update(row["row_id"])
                self.assertTrue(refused["note"].startswith("Not sent for posting: "), refused)
                fixed = dict(row, creditor_code=good[0], account_code=good[1], tax_code=good[2], **refused)
                # The same fixed row with a fresh tick is sent, so only the used-up tick holds it back below.
                self.assertEqual(1, len(self.round(dict(fixed, note=""), stored).writes))
                for ticks in ({}, {"undo": True}):  # Undo ticked as well must not wipe the refusal
                    later = self.round(dict(fixed, **ticks), stored, now_ms=NOW_MS + 15 * MINUTE)
                    self.assertEqual([], later.writes)
                    self.assertIsNone(later.update(row["row_id"]))
                    self.assertEqual([], later.codes())
                # Approve cleared: the note changes and keeps the reason; a new tick then sends the bill.
                cleared = self.round(dict(fixed, approve=False), stored, now_ms=NOW_MS + 30 * MINUTE).update(row["row_id"])
                self.assertEqual("WAITING", cleared["status"])
                reason = refused["note"][len("Not sent for posting: "):].split(". ")[0]
                self.assertEqual("Ready to approve again (last tick not sent: " + reason
                                 + "): tick Approve once the cause is fixed.", cleared["note"])
                again = self.round(dict(fixed, **cleared), stored, now_ms=NOW_MS + 45 * MINUTE)
                self.assertEqual(["approved"], [w["kind"] for w in again.writes])
                self.assertEqual("APPROVED", again.update(row["row_id"])["status"])

    def test_a_refused_tick_never_hides_a_damaged_tab_or_a_saved_approval(self) -> None:
        row_id, pending = bill_pending()
        damaged = {"tab_values": {"Lists": [["code", "name"]]}}
        row = dict(bill_row(row_id, approve=True), **self.round(bill_row(row_id, approve=True), pending, **damaged).update(row_id))
        still = self.round(row, pending, now_ms=NOW_MS + 15 * MINUTE, **damaged)
        self.assertEqual(["AP_LISTS_COLUMNS"], still.codes())  # alerted on every run until the tab is restored
        self.assertIsNone(still.update(row_id))
        # An approved file newer than the row's status is in the poster's queue: the row must say APPROVED.
        files = [queue_file("pending", row_id, NOW_MS - 90 * MINUTE), queue_file("approved", row_id, NOW_MS + 10 * MINUTE)]
        sent = dict(self.approved_bill()[0], approved_at=sgt(NOW_MS + 10 * MINUTE))
        sync = SyncRound([row], files, {files[0]["id"]: pending, files[1]["id"]: sent}, suppliers=[POWER], lists=LIST_ROWS,
                         now_ms=NOW_MS + 15 * MINUTE)
        self.assertEqual([], sync.writes)
        self.assertEqual("APPROVED", sync.update(row_id)["status"])

    def test_a_stored_file_that_could_not_be_read_once_still_goes_at_the_next_run(self) -> None:
        """One passing Google error (docs/ap_approvals.md, AP_PENDING_INVALID): nothing for a person to fix, so the
        same tick stands."""
        row_id, pending = bill_pending()
        files = [queue_file("pending", row_id, NOW_MS - 90 * MINUTE)]
        failed = SyncRound([bill_row(row_id, approve=True)], files, {}, suppliers=[POWER], lists=LIST_ROWS)
        self.assertEqual(["AP_PENDING_INVALID"], failed.codes())
        row = dict(bill_row(row_id, approve=True), **failed.update(row_id))
        self.assertTrue(row["note"].startswith("Not sent for posting: the stored invoice data"), row["note"])
        self.assertEqual(1, len(self.round(row, pending, now_ms=NOW_MS + 15 * MINUTE).writes))

    def test_a_missing_nontax_code_is_not_sent_and_points_at_the_supplier_table(self) -> None:
        row_id, pending = bill_pending(lines=[{"description": "Deposit", "amount": "100.00", "taxable": False}],
                                       tax="0.00", total="100.00")
        sync = self.round(bill_row(row_id, approve=True), pending, suppliers=[dict(POWER, nontax_code="")])
        self.assertEqual([], sync.writes)
        note = sync.update(row_id)["note"]
        self.assertTrue(note.startswith("Not sent for posting: this bill has lines without GST and the supplier table has no"
                                        " usable nontax_code for it. "), note)
        self.assertIn("fix the supplier table, on the approval page (Supplier table) or in the Suppliers tab", note)
        self.assertNotIn("the code of this row", note)

    def test_two_matching_supplier_rows_alert_and_write_nothing(self) -> None:
        row_id, pending = bill_pending()
        row = bill_row(row_id, status="NO_SUPPLIER", codes=("", "", ""), note="No matching supplier (no_mapping): x")
        sync = self.round(row, pending, suppliers=[POWER, dict(POWER, match_value=REG_NO)])
        self.assertEqual([], sync.writes)
        self.assertIsNone(sync.update(row_id))
        self.assertEqual(["AP_SUPPLIER_AMBIGUOUS"], sync.codes())  # a problem: the run alerts (Build Error Alert)

    def test_a_damaged_lists_tab_stops_bills_but_not_consignment(self) -> None:
        row_id, pending = bill_pending()
        consign_id = "consign-0123456789ab0001"
        files = [queue_file("pending", row_id, NOW_MS - 90 * MINUTE), queue_file("pending", consign_id, NOW_MS - 90 * MINUTE)]
        sync = SyncRound([bill_row(row_id, approve=True), sheet_row(consign_id, approve=True)], files,
                         {files[0]["id"]: pending, files[1]["id"]: pending_for(consign_id)}, suppliers=[POWER],
                         tab_values={"Lists": [["code", "name"]]})
        self.assertEqual([consign_id], [w["row_id"] for w in sync.writes])
        self.assertEqual("xb.ap_posting.approved.v1", json.loads(sync.writes[0]["content"])["schema"])
        self.assertEqual("WAITING", sync.update(row_id)["status"])
        self.assertTrue(sync.update(row_id)["note"].startswith("Not sent for posting: the supplier table or the AutoCount lists"))
        self.assertEqual(["AP_LISTS_COLUMNS"], sync.codes())

    def answered(self, stored: dict, row: dict, now_ms: int, **answer) -> SyncRound:
        """The next sync after the poster answered the approved file `stored`."""
        files = [queue_file("approved", row["row_id"], NOW_MS), queue_file("results", row["row_id"], now_ms - 5 * MINUTE)]
        contents = {files[0]["id"]: stored,
                    files[1]["id"]: result_file(row["row_id"], at_ms=now_ms - 5 * MINUTE,
                                                **{"approved_at": stored.get("approved_at"), **answer})}
        return SyncRound([row], files, contents, suppliers=[POWER], lists=LIST_ROWS, now_ms=now_ms)

    def approved_bill(self) -> tuple[dict, dict]:
        """A bill a person ticked: the approved v2 file Sync itself wrote, and the row as Sync left it."""
        row_id, pending = bill_pending()
        ticked = bill_row(row_id, approve=True)
        sync = self.round(ticked, pending)
        stored = json.loads(sync.writes[0]["content"])
        self.assertEqual("xb.ap_posting.approved.v2", stored["schema"])
        return stored, dict(ticked, **sync.update(row_id))

    def test_the_posters_answers_to_an_approved_bill_are_copied_into_its_row(self) -> None:
        """#538 row 22: Sync knew only approved v1, so each answer to a bill gave AP_RESULT_KEY_MISMATCH and the row
        stayed APPROVED."""
        stored, row = self.approved_bill()
        later = NOW_MS + 15 * MINUTE
        cases = [
            ({"status": "POSTED", "doc": "AP-00123"}, ("POSTED", "AP-00123", "Posted into AutoCount.")),
            ({"status": "HELD", "reason": "creditor_not_found", "retry": "auto"}, ("HELD", "", "Held (creditor_not_found): the poster tries it again")),
            ({"status": "HELD", "reason": "ac2_refused_other", "retry": "new_tick"}, ("HELD", "", "Not posted (ac2_refused_other): ")),
            ({"status": "DRY_RUN", "would": "post"}, ("DRY_RUN", "", "Dry run: would post. Nothing was posted.")),
            ({"status": "DRY_RUN", "would": "hold", "reason": "total_mismatch"},
             ("DRY_RUN", "", "Dry run: would hold (total_mismatch). Nothing was posted.")),
        ]
        for answer, (status, doc, note) in cases:
            with self.subTest(status=status, note=note):
                sync = self.answered(stored, row, later, **answer)
                self.assertEqual([], sync.codes())
                self.assertEqual([], sync.writes)
                update = sync.update(row["row_id"])
                self.assertEqual((status, doc), (update["status"], update["ac2_doc_no"]))
                self.assertTrue(update["note"].startswith(note), update["note"])

    def test_a_posted_bill_can_be_undone_and_a_refused_one_approved_again(self) -> None:
        """#538 row 22: what follows from the answer. Undo needs the row to be POSTED; a new tick needs the refusal."""
        stored, row = self.approved_bill()
        row_id, t1, t2 = row["row_id"], NOW_MS + 15 * MINUTE, NOW_MS + 30 * MINUTE
        posted = dict(row, **self.answered(stored, row, t1, status="POSTED", doc="AP-00123").update(row_id))
        undo = self.answered(stored, dict(posted, undo=True), t2, status="POSTED", doc="AP-00123")
        self.assertEqual(["undo"], [w["kind"] for w in undo.writes])
        self.assertEqual("UNDO_REQUESTED", undo.update(row_id)["status"])
        asked = json.loads(undo.writes[0]["content"])
        files = [queue_file("approved", row_id, NOW_MS), queue_file("undo", row_id, t2), queue_file("results", row_id, t2 + 10 * MINUTE)]
        cancelled = SyncRound([dict(posted, undo=True, **undo.update(row_id))], files, {
            files[0]["id"]: stored, files[1]["id"]: asked,
            files[2]["id"]: result_file(row_id, "CANCELLED", t2 + 10 * MINUTE, doc="AP-00123", approved_at=stored["approved_at"],
                                        requested_at=asked["requested_at"])}, now_ms=t2 + 15 * MINUTE)
        self.assertEqual(([], "CANCELLED"), (cancelled.codes(), cancelled.update(row_id)["status"]))
        cleared = self.answered(stored, dict(row, approve=False), t1, status="HELD", reason="ac2_refused_other", retry="new_tick")
        self.assertEqual("WAITING", cleared.update(row_id)["status"])
        self.assertTrue(cleared.update(row_id)["note"].startswith("Ready to approve again (last try not posted: ac2_refused_other)"))

    def test_an_answer_that_is_not_to_this_bills_approval_is_still_never_copied(self) -> None:
        """The key check stays as strict for bills. The poster without its bills part cannot read an approved bill:
        it holds it with approval_shape_invalid and approved_at null."""
        stored, row = self.approved_bill()
        later = NOW_MS + 15 * MINUTE
        cases = {
            "an earlier approval": (stored, {"status": "POSTED", "doc": "AP-00123", "approved_at": sgt(NOW_MS - 60 * MINUTE)}),
            "a poster that cannot read bills": (stored, {"status": "HELD", "reason": "approval_shape_invalid", "retry": "auto",
                                                         "approved_at": None}),
            "an approved file of an unknown version": (dict(stored, schema="xb.ap_posting.approved.v3"), {"status": "POSTED", "doc": "AP-00123"}),
            "an approved file of another row": (dict(stored, row_id="energygrid-0123456789abcdef"), {"status": "POSTED", "doc": "AP-00123"}),
            "a bill file that is not marked as a bill": (dict(stored, kind="consignment_pi"), {"status": "POSTED", "doc": "AP-00123"}),
        }
        for label, (file, answer) in cases.items():
            with self.subTest(label):
                sync = self.answered(file, row, later, **answer)
                self.assertEqual(["AP_RESULT_KEY_MISMATCH"], sync.codes())
                self.assertIsNone(sync.update(row["row_id"]))
                self.assertEqual([], sync.writes)

    def test_a_consignment_tick_still_writes_approved_v1(self) -> None:
        row_id = "consign-0123456789ab0001"
        files = [queue_file("pending", row_id, NOW_MS - 90 * MINUTE)]
        sync = SyncRound([sheet_row(row_id, approve=True)], files, {files[0]["id"]: pending_for(row_id)}, suppliers=[], lists=[])
        (write,) = sync.writes
        approved = json.loads(write["content"])
        self.assertEqual({"schema", "row_id", "approved_at", "payload", "payload_sha256"}, set(approved))
        assert_poster_accepts_approved(self, approved)


class NoSupplierNoticeTests(unittest.TestCase):
    def build(self, rows: list[dict]) -> dict:
        (approve,) = out(NOTICES, "Build Daily Notices", [sheet(rows)], {"Approval Settings": [NOTICE_SETTINGS]})
        return approve

    def test_no_supplier_rows_come_first_with_the_check_badge(self) -> None:
        approve = self.build([sheet_row("consign-0123456789ab0001"),
                              bill_row("energygrid-0123456789ab0002", status="NO_SUPPLIER", invoice_no="EB-0002",
                                       note="No matching supplier (no_mapping): x"),
                              bill_row("simba-0123456789ab0003", status="NO_SUPPLIER", supplier="Example Courier",
                                       invoice_no="SB-0003", note="No matching supplier (creditor_missing): x")])
        self.assertEqual("1 waiting, 2 no supplier", approve["short"])
        self.assertEqual("1 to approve, 2 with no matching supplier", approve["report"]["title"])
        self.assertEqual([
            {"cells": ["Example Power", "...002", "5 Nov 2026", "CHECK"],
             "sub": "No matching supplier: add a supplier-table row on the approval page"},
            {"cells": ["Example Courier", "...003", "5 Nov 2026", "CHECK"],
             "sub": "No matching supplier: the creditor is not in AutoCount yet (ask accounts)"},
            {"cells": ["Example Consignor", "...001", "5 Nov 2026", "WAITING"]}],
            [{k: r[k] for k in ("cells", "sub") if k in r} for r in approve["report"]["sections"][0]["rows"]])
        accepted = notice_accepted(approve)
        self.assertTrue(accepted["valid"], accepted)
        self.assertEqual(approve["report"], accepted["report"])

    def test_without_no_supplier_rows_the_notice_is_the_v1_one(self) -> None:
        approve = self.build([sheet_row("consign-0123456789ab0001")])
        self.assertEqual(("1 waiting", "1 invoice to approve"), (approve["short"], approve["report"]["title"]))

    def test_a_changed_count_is_refused(self) -> None:
        approve = self.build([sheet_row("consign-0123456789ab0001"),
                              bill_row("energygrid-0123456789ab0002", status="NO_SUPPLIER",
                                       note="No matching supplier (no_mapping): x")])
        self.assertTrue(notice_accepted(approve)["valid"])
        forged = json.loads(json.dumps(approve))
        forged["short"] = "1 waiting, 3 no supplier"
        self.assertFalse(notice_accepted(forged)["valid"])


# ------------------------------------------------------------------------------------------------ Refresh Lists
LISTS_SETTINGS = {"spreadsheet_id": SHEET_ID, "lists_tab": "Lists", "ac2_folder_id": "FOLDER_AC2_ARAP_001"}
LIST_FILES = ["ap_parties_latest.csv", "ac2_accounts_latest.csv", "ac2_tax_codes_latest.csv"]
CSV = {
    "ap_parties_latest.csv": "\ufeffcode,name,active,extra\r\n400-E002,\"Example Closed, Pte Ltd\",0,x\r\n"
                             "400-E001,Example Power,True,y\r\n",
    "ac2_accounts_latest.csv": "code,name,type,active\n6100-000,Utilities,EX,yes\n'-900,Odd code,EX,no\n",
    "ac2_tax_codes_latest.csv": "code,rate,description\nTX-9,9,\"Purchases, GST \"\"standard\"\"\"\n",
}


class RefreshListsTests(unittest.TestCase):
    """The Lists tab the page drop-downs, Add Row and Sync read: AutoCount creditors, accounts and purchase tax codes
    from the AC2 exports, written in full every hour and read back."""

    def listing(self, names=LIST_FILES, folder="FOLDER_AC2_ARAP_001") -> dict:
        return {"statusCode": 200, "body": {"files": [
            {"id": "FILE_LIST_%04d" % index, "name": name, "parents": [folder],
             "modifiedTime": iso_z(NOW_MS - (index + 1) * 10 * MINUTE)} for index, name in enumerate(names)]}}

    def picked(self) -> list[dict]:
        return out(LISTS, "Pick AC2 Files", [self.listing()], {"Approval Settings": [LISTS_SETTINGS]})

    def refs(self, current: dict | None = None) -> dict:
        return {"Approval Settings": [LISTS_SETTINGS], "Pick AC2 Files": self.picked(),
                "Read Lists Tab": [current or {"statusCode": 200, "body": {}}]}

    def build(self, csv: dict = CSV, current: dict | None = None) -> dict:
        refs = self.refs(current)
        answers = [{"statusCode": 200, "body": csv[p["name"]]} for p in refs["Pick AC2 Files"]]
        return out(LISTS, "Build Lists Update", answers, refs)[0]

    def test_the_three_files_are_picked_by_exact_name(self) -> None:
        self.assertEqual(LIST_FILES, [p["name"] for p in self.picked()])
        settings = {"Approval Settings": [LISTS_SETTINGS]}
        cases = {
            "AP_LISTS_FILE_MISSING": self.listing(LIST_FILES[:2]),
            "AP_LISTS_FILE_DUPLICATE": self.listing([*LIST_FILES, LIST_FILES[0]]),
            "AP_DRIVE_SEARCH_FAILED": {"statusCode": 200, "body": {"files": [], "nextPageToken": "more"}},
        }
        for code, listing in cases.items():
            with self.subTest(code):
                self.assertTrue(error(LISTS, "Pick AC2 Files", [listing], settings).startswith(code))
        self.assertTrue(error(LISTS, "Pick AC2 Files", [self.listing(folder="FOLDER_OTHER_00001")], settings)
                        .startswith("AP_LISTS_FILE_MISSING"))
        placeholder = {"Approval Settings": [dict(LISTS_SETTINGS, ac2_folder_id="REPLACE_WITH_AC2_ARAP_LATEST_FOLDER_ID!")]}
        self.assertTrue(error(LISTS, "Pick AC2 Files", [self.listing()], placeholder).startswith("AP_SETTINGS_INVALID"))

    def test_the_lists_tab_is_written_in_full_sorted_and_read_by_name(self) -> None:
        built = self.build()
        oldest = sgt(NOW_MS - 30 * MINUTE)
        self.assertEqual("'Lists'!A1:K3", built["range"])
        self.assertEqual({"creditors": 2, "accounts": 2, "tax_codes": 1}, built["counts"])
        self.assertEqual(oldest, built["as_at"])
        self.assertEqual([LISTS_HEADERS,
                          ["400-E001", "Example Power", "TRUE", "-900", "Odd code", "EX", "FALSE", "TX-9", "9",
                           'Purchases, GST "standard"', oldest],
                          ["400-E002", "Example Closed, Pte Ltd", "FALSE", "6100-000", "Utilities", "EX", "TRUE", "", "", "", ""]],
                         built["values"])
        # What Add Row reads from that tab: 400-E001 is active, so a mapped bill waits; 400-E002 is not.
        tab = [dict(zip(LISTS_HEADERS, cells)) for cells in built["values"][1:]]
        self.assertEqual("WAITING", bill_find([POWER], lists=tab)["sheet_row"]["status"])
        self.assertEqual("NO_SUPPLIER", bill_find([dict(POWER, creditor_code="400-E002")], lists=tab)["sheet_row"]["status"])

    def test_old_rows_below_the_new_lists_are_blanked(self) -> None:
        old = [LISTS_HEADERS] + [["C%02d" % i] + [""] * 10 for i in range(5)]
        built = self.build(current={"statusCode": 200, "body": {"values": old}})
        self.assertEqual("'Lists'!A1:K6", built["range"])
        self.assertEqual([[""] * 11] * 3, built["values"][3:])
        refs = self.refs({"statusCode": 200, "body": {"values": [["code", "name"]]}})
        answers = [{"statusCode": 200, "body": CSV[p["name"]]} for p in refs["Pick AC2 Files"]]
        self.assertTrue(error(LISTS, "Build Lists Update", answers, refs).startswith("AP_LISTS_COLUMNS"))

    def test_an_unreadable_file_stops_the_run(self) -> None:
        cases = {
            "missing column": {"ac2_accounts_latest.csv": "code,name,active\n6100-000,Utilities,yes\n"},
            "odd active word": {"ap_parties_latest.csv": "code,name,active\n400-E001,Example Power,maybe\n"},
            "code twice": {"ac2_tax_codes_latest.csv": "code,rate,description\nTX-9,9,a\nTX-9,9,b\n"},
            "open quote": {"ac2_tax_codes_latest.csv": "code,rate,description\nTX-9,9,\"open\n"},
        }
        refs = self.refs()
        for label, change in cases.items():
            with self.subTest(label):
                csv = dict(CSV, **change)
                answers = [{"statusCode": 200, "body": csv[p["name"]]} for p in refs["Pick AC2 Files"]]
                self.assertTrue(error(LISTS, "Build Lists Update", answers, refs).startswith("AP_LISTS_FILE_INVALID"))
        failed = [{"statusCode": 200, "body": CSV[p["name"]]} for p in refs["Pick AC2 Files"][:2]] + [{"statusCode": 404, "body": ""}]
        self.assertTrue(error(LISTS, "Build Lists Update", failed, refs).startswith("AP_DRIVE_DOWNLOAD_FAILED"))

    def test_a_list_file_with_only_its_header_row_stops_the_run(self) -> None:
        """#538 row 23: it would empty that list in the tab, and every bill would stop. The last good list stays."""
        refs = self.refs()
        for name in LIST_FILES:
            header = CSV[name].splitlines()[0]
            for label, text in {"one line": header, "a line break": header + "\r\n", "blank lines": header + "\n\n\n"}.items():
                with self.subTest(name=name, after=label):
                    csv = dict(CSV, **{name: text})
                    answers = [{"statusCode": 200, "body": csv[p["name"]]} for p in refs["Pick AC2 Files"]]
                    self.assertEqual("AP_LISTS_FILE_EMPTY: " + name, error(LISTS, "Build Lists Update", answers, refs))
        # The whole branch, from the files in Drive: one alert that names the code, and the tab is never written.
        folder = LISTS_SETTINGS["ac2_folder_id"]
        drive = FakeDrive({folder: True})
        for index, name in enumerate(LIST_FILES):
            drive.add("FILE_LIST_%04d" % index, name, folder, CSV[name] if index else CSV[name].splitlines()[0] + "\r\n")
        step, (item,) = run_branch(LISTS, "Find AC2 Files", [{}], {
            "Approval Settings": [LISTS_SETTINGS], "Read Lists Tab": [{"statusCode": 200, "body": {}}]}, drive)
        self.assertEqual(("Send Ops Alert", "ap_approvals:refresh_lists:ap_lists_file_empty"), (step, item["alert"]["key"]))
        self.assertIn("keeps its last lists", " ".join(item["alert"]["lines"]))
        self.assertTrue(run(OPS, "Validate Alert Request", [dict(item["alert"], system="CONSIGN-INV")])["output"][0]["json"]["valid"])
        # A list with one row is a list.
        self.assertEqual(1, self.build(dict(CSV, **{LIST_FILES[0]: "code,name,active\n400-E001,Example Power,1\n"}))["counts"]["creditors"])

    def test_every_cell_must_read_back(self) -> None:
        built = self.build()
        refs = {"Build Lists Update": [built], "Write Lists Tab": [{"statusCode": 200, "body": {"updatedCells": 33}}]}
        back = [list(r) for r in built["values"]]
        while back[-1] and back[-1][-1] == "":
            back[-1].pop()  # the Sheets API leaves out empty cells at the end of a row
        self.assertEqual([{"outcome": "written", "counts": built["counts"], "as_at": built["as_at"]}],
                         out(LISTS, "Check Lists Written", [{"statusCode": 200, "body": {"values": back}}], refs))
        back[1][0] = "400-E009"
        self.assertTrue(error(LISTS, "Check Lists Written", [{"statusCode": 200, "body": {"values": back}}], refs)
                        .startswith("AP_LISTS_NOT_READ_BACK"))
        refs["Write Lists Tab"] = [{"statusCode": 403, "body": {}}]
        self.assertTrue(error(LISTS, "Check Lists Written", [{"statusCode": 200, "body": {"values": back}}], refs)
                        .startswith("AP_SHEET_WRITE_FAILED"))

    def check(self, now_ms: int, change: str = "") -> dict:
        """Check Lists Written, `now_ms` after files whose oldest is 30 minutes older than NOW_MS."""
        built = self.build()
        back = [list(r) for r in built["values"]]
        back[1][0] = change or back[1][0]
        refs = {"Build Lists Update": [built], "Write Lists Tab": [{"statusCode": 200, "body": {}}]}
        return run(LISTS, "Check Lists Written", [{"statusCode": 200, "body": {"values": back}}], refs, now_ms)

    def test_old_list_files_are_written_then_alerted(self) -> None:
        """#197 row 10: the exports are written every hour, so a file more than 3 hours old means they stopped."""
        oldest = NOW_MS - 30 * MINUTE
        self.assertTrue(self.check(oldest + 180 * MINUTE)["ok"])
        stale = self.check(oldest + 180 * MINUTE + 1000)
        self.assertFalse(stale["ok"], stale)
        self.assertTrue(stale["error"].startswith("AP_LISTS_STALE"), stale)
        # A tab that did not read back is the worse problem, and is named first.
        self.assertTrue(self.check(oldest + 300 * MINUTE, change="400-E009")["error"].startswith("AP_LISTS_NOT_READ_BACK"))
        step = next(n for n in json.loads(LISTS.read_text(encoding="utf-8"))["nodes"] if n["name"] == "Build Error Alert")
        value = step["parameters"]["assignments"]["assignments"][0]["value"]
        alert, other = (evaluate([value], {"error": code}, {})[0] for code in (stale["error"], "AP_LISTS_FILE_MISSING"))
        accepted = run(OPS, "Validate Alert Request", [dict(alert, system="CONSIGN-INV")])
        self.assertTrue(accepted["output"][0]["json"]["valid"], accepted)
        self.assertIn("keeps its last lists", " ".join(other["lines"]))
        text = " ".join(alert["lines"])
        self.assertEqual("ap_approvals:refresh_lists:ap_lists_stale", alert["key"])
        self.assertIn("more than 3 hours old", text)
        self.assertIn("were written", text)
        self.assertNotIn("keeps its last lists", text)


# ------------------------------------------------------------------------------------------------ Shared drives (#538)
EXPRESSIONS = r"""
const [path] = process.argv.slice(2);
const c = JSON.parse(require('fs').readFileSync(path, 'utf8'));
const $ = (name) => {
  if (!(name in c.refs)) return { isExecuted: false };
  return { isExecuted: true, first: () => c.refs[name][0], all: () => c.refs[name] };
};
const run = (text) => new Function('$json', '$', '$execution', 'return (' + text + ');')(c.item, $, { id: '101' });
process.stdout.write(JSON.stringify(c.values.map((value) => {
  if (typeof value !== 'string' || !value.startsWith('=')) return value;
  const whole = /^=\{\{([\s\S]*)\}\}$/.exec(value);
  if (!whole) throw new Error('unsupported expression: ' + value);
  const result = run(whole[1]);
  return result === undefined ? null : result;
})));
"""


# The body n8n's HTTP Request step (4.2) really sends, from n8n's source at tag n8n@3.6.4 (the same at n8n@2.48.5):
# HttpRequestV3.node.ts hands `raw` over as text and `binaryData` as the file's bytes, buildAxiosConfigFromLegacyRequest
# passes either on unchanged, and axios 1.20.0 (lib/defaults/index.js, transformRequest) leaves bytes alone but TRIMS a
# text that is valid JSON when the content type is application/json. The live run of 23 Dec 2026 stored 1147 of 1148 bytes.
HTTP_BODY = r"""
const [path] = process.argv.slice(2);
const { type, body, content_type: contentType, file } = JSON.parse(require('fs').readFileSync(path, 'utf8'));
const axiosBody = (data, header) => {
  if (Buffer.isBuffer(data)) return data;
  if (typeof data === 'string' && !header.includes('application/json')) return Buffer.from(data, 'utf8');
  if (typeof data === 'string') {
    try { JSON.parse(data); return Buffer.from(data.trim(), 'utf8'); } catch (error) { /* not JSON: sent as a JSON string */ }
  }
  return Buffer.from(JSON.stringify(data), 'utf8');
};
let sent;
if (type === 'raw') sent = axiosBody(body, contentType);
else if (type === 'binaryData') {
  if (!file) throw new Error('This operation expects the input data to contain a binary file');
  sent = axiosBody(Buffer.from(file.data, 'base64'), file.mimeType || 'application/octet-stream');
} else if (type === 'json') sent = axiosBody(JSON.parse(body), 'application/json');
else throw new Error('unsupported body: ' + type);
process.stdout.write(sent.toString('base64'));
"""


def run_script(source: str, case: dict | list) -> str:
    with tempfile.TemporaryDirectory() as temp:
        script, path = Path(temp) / "script.js", Path(temp) / "case.json"
        script.write_text(source, encoding="utf-8")
        path.write_text(json.dumps(case), encoding="utf-8")
        done = subprocess.run([shutil.which("node") or "node", str(script), str(path)], capture_output=True, text=True,
                              timeout=60, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-2000:])
    return done.stdout


def evaluate(values: list, item: dict, refs: dict) -> list:
    """The committed n8n expressions (`={{ ... }}`) with $json, $('Node') and $execution, run by Node. refs: whole items."""
    return json.loads(run_script(EXPRESSIONS, {"values": values, "item": item, "refs": refs}))


def sent_body(params: dict, item: dict, refs: dict) -> bytes | None:
    """The bytes the committed HTTP Request step puts on the wire for one whole item."""
    if not params.get("sendBody"):
        return None
    (body,) = evaluate([params.get("jsonBody", params.get("body"))], item["json"], refs)
    return base64.b64decode(run_script(HTTP_BODY, {
        "type": params["contentType"], "body": body, "content_type": params.get("rawContentType", ""),
        "file": item.get("binary", {}).get(params.get("inputDataFieldName"))}))


def received(items: list[dict]) -> list[dict]:
    """The whole items as the next step gets them: each pretend HTTP answer worked out."""
    if not any("http" in item for item in items):
        return items
    return json.loads(run_script(HTTP_ANSWER + r"""
const items = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));
process.stdout.write(JSON.stringify(items.map(received)));
""", items))


class FakeDrive:
    """Google Drive as these workflows see it (Drive API v3). An item in a shared drive is left out of a search
    that does not ask for all drives, and is 404 for any other call without supportsAllDrives=true."""

    FILES = "https://www.googleapis.com/drive/v3/files"
    UPLOAD = "https://www.googleapis.com/upload/drive/v3/files/"

    def __init__(self, folders: dict[str, bool], incomplete: bool = False) -> None:
        self.folders = folders  # folder id -> is it in a shared drive
        self.incomplete = incomplete
        self.files: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.now_ms = NOW_MS
        self.upload_status = 200  # anything else: Google refuses the upload
        self.replies: dict[str, dict] = {}  # file id -> what a download of it gives instead of the file
        self.names_size = True

    def add(self, file_id: str, name: str, folder: str, content: str = "", modified_ms: int = NOW_MS) -> None:
        self.files[file_id] = {"id": file_id, "name": name, "parents": [folder], "content": content.encode("utf-8"),
                               "trashed": False, "modifiedTime": iso_z(modified_ms)}

    def named(self, name: str) -> list[dict]:
        return [f for f in self.files.values() if f["name"] == name]

    def writes(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0] != "GET"]

    def request(self, method: str, url: str, query: dict, body: bytes | None) -> dict:
        self.calls.append((method, url))
        all_drives = query.get("supportsAllDrives") == "true"
        missing = {"statusCode": 404, "body": {"error": {"code": 404}}}
        if method == "GET" and url == self.FILES:
            return self.search(query)
        if method == "POST" and url == self.FILES:
            wanted = json.loads(body)
            if self.folders[wanted["parents"][0]] and not all_drives:
                return missing
            file_id = "FILE_NEW_%05d" % (len(self.files) + 1)
            self.add(file_id, wanted["name"], wanted["parents"][0], modified_ms=self.now_ms)
            return {"statusCode": 200, "body": self.shown(self.files[file_id], query["fields"])}
        file = self.files.get(url.rsplit("/", 1)[1])
        if file is None or (self.folders[file["parents"][0]] and not all_drives):
            return missing
        if method == "PATCH" and url.startswith(self.UPLOAD):
            if self.upload_status != 200:
                return {"statusCode": self.upload_status, "body": {"error": {"code": self.upload_status}}}
            file.update(content=body, modifiedTime=iso_z(self.now_ms))
            return {"statusCode": 200, "body": self.shown(file, query["fields"])}
        assert method == "GET", method
        if query.get("alt") == "media":
            return self.replies.get(file["id"]) or {"statusCode": 200, "body": file["content"].decode("utf-8")}
        return {"statusCode": 200, "body": self.shown(file, query["fields"])}

    @staticmethod
    def shown(file: dict, fields: str) -> dict:
        """Google answers only the fields a call asks for."""
        content = file["content"]
        known = {**{k: file[k] for k in ("id", "name", "parents", "trashed", "modifiedTime")},
                 "size": str(len(content)), "sha256Checksum": hashlib.sha256(content).hexdigest()}
        return {name: known[name] for name in fields.split(",")}

    def search(self, query: dict) -> dict:
        every_drive = (query.get("corpora"), query.get("includeItemsFromAllDrives"), query.get("supportsAllDrives")) \
            == ("allDrives", "true", "true")
        folders = re.findall(r"'([^']+)' in parents", query["q"])
        names = re.findall(r"name = '([^']+)'", query["q"])
        assert folders and "trashed = false" in query["q"], query["q"]
        fields = re.search(r"files\(([^)]+)\)", query["fields"]).group(1)
        found = [self.shown(f, fields) for f in self.files.values()
                 if f["parents"][0] in folders and (not names or f["name"] in names)
                 and (every_drive or not self.folders[f["parents"][0]])]
        if not self.names_size:
            found = [{k: v for k, v in f.items() if k != "size"} for f in found]
        body = {"files": found}
        if "incompleteSearch" in query["fields"]:
            body["incompleteSearch"] = self.incomplete
        return {"statusCode": 200, "body": body}


class FakeSheets:
    """The `AP approvals` Sheet as these workflows see it (Sheets API v4). A range that names no tab is refused (400)."""

    BASE = "https://sheets.googleapis.com/v4/spreadsheets/" + SHEET_ID + "/values"

    def __init__(self, **tabs: list[list]) -> None:
        self.tabs = {tab: [list(row) for row in values] for tab, values in tabs.items()}
        self.writes: list[str] = []

    def rows(self) -> list[dict]:
        head, *rows = self.tabs["Approvals"]
        return [dict(zip(head, row)) for row in rows]

    def put(self, name: str, values: list[list]) -> bool:
        found = re.fullmatch(r"'(\w+)'!([A-Z])(\d+)(?::[A-Z]\d+)?", name)
        if not found or found.group(1) not in self.tabs:
            return False
        self.writes.append(name)
        cells, left, top = self.tabs[found.group(1)], ord(found.group(2)) - 65, int(found.group(3)) - 1
        for y, row in enumerate(values, top):
            cells.extend([] for _ in range(y + 1 - len(cells)))
            cells[y].extend("" for _ in range(left + len(row) - len(cells[y])))
            cells[y][left:left + len(row)] = row
        return True

    def get(self, name: str) -> dict | None:
        found = re.fullmatch(r"'(\w+)'!A(\d+):[A-Z](\d*)", name)
        if not found or found.group(1) not in self.tabs:
            return None
        top, last = int(found.group(2)) - 1, int(found.group(3) or 0) or None
        return value_range(found.group(1), self.tabs[found.group(1)][top:last])

    def request(self, method: str, url: str, query: dict, body: bytes | None) -> dict:
        refused = {"statusCode": 400, "body": {"error": {"code": 400}}}
        if not url.startswith(self.BASE):
            return {"statusCode": 404, "body": {"error": {"code": 404}}}
        asked = urllib.parse.unquote(url[len(self.BASE):])
        if asked.startswith(":batchGet?"):
            found = [self.get(value) for value in re.findall(r"ranges=([^&]+)", asked)]
            return {"statusCode": 200, "body": {"spreadsheetId": SHEET_ID, "valueRanges": found}} if all(found) else refused
        if method == "GET":
            found = self.get(asked[1:])
            return {"statusCode": 200, "body": found} if found else refused
        sent = json.loads(body or b"null") or {}
        changes = sent.get("data", []) if asked == ":batchUpdate" else [{"range": asked[1:], "values": sent.get("values", [[]])}]
        done = bool(changes) and all([self.put(change["range"], change["values"]) for change in changes])
        return {"statusCode": 200, "body": {"updatedRows": len(changes[0]["values"])}} if done else refused


def run_branch(path: Path, start: str, items: list[dict], refs: dict, drive: FakeDrive, not_run: str | set[str] = "",
               now_ms: int = NOW_MS, seen: dict | None = None, sheets: FakeSheets | None = None,
               calls: dict | None = None) -> tuple[str, list[dict]]:
    """Runs the committed workflow from one node along its own connections: Code nodes, IF and Set nodes and their
    expressions for real, Drive calls against the fake Drive. Stops at the end of a branch, or before a node that
    would leave Drive (a Sheets call or another workflow). Items keep their files (binary) as in n8n: a Code node
    returns its own, an IF passes them on, a Set or HTTP step drops them. Returns that node's name and its items.
    not_run: a Code node (or several) that n8n cannot run (no free runner, too slow, out of memory). n8n then hands on what the node was
    given by its normal output, and nothing by its error output (workflow-execute.ts at n8n@3.6.4).
    seen: filled with what each node gave.
    sheets: also makes the Sheets calls, against this Sheet. calls: Execute Workflow node -> what that workflow answers."""
    workflow = export(path)
    nodes = {node["name"]: node for node in workflow["nodes"]}
    not_run = {not_run} if isinstance(not_run, str) else not_run
    refs, name = {k: received([step_item(path, k, i) for i in v]) for k, v in refs.items()}, start
    items = [j(i) for i in items]
    while True:
        node = nodes[name]
        params, kind, branch = node["parameters"], node["type"].rsplit(".", 1)[1], 0
        if kind == "code" and name in not_run:
            assert node["onError"] == "continueErrorOutput", name
        elif kind == "code":
            result = run_items(path, name, items, refs, now_ms)
            # An error leaves through the node's error output as { error: <message> }.
            items = result["output"] if result["ok"] else [j({"error": result["error"]})]
            branch = 0 if result["ok"] else 1
        elif kind == "if":
            (condition,) = params["conditions"]["conditions"]
            ways = {evaluate([condition["leftValue"]], item["json"], refs) == [True] for item in items}
            assert len(ways) == 1, name + " sends its items two ways"
            branch = 0 if ways == {True} else 1
        elif kind == "set":
            fields = params["assignments"]["assignments"]
            items = [j(dict(zip([f["name"] for f in fields], evaluate([f["value"] for f in fields], item["json"], refs))))
                     for item in (items[:1] if node.get("executeOnce") else items)]
        elif kind == "httpRequest" and (sheets or "/drive/v3/files" in params["url"]):
            service = drive if "/drive/v3/files" in params["url"] else sheets
            sent = params.get("queryParameters", {}).get("parameters", [])
            answers = []
            for item in items:
                if params.get("contentType") == "binaryData" and params["inputDataFieldName"] not in item.get("binary", {}):
                    # n8n stops here (assertBinaryData): nothing is sent, and the step's error output takes over.
                    answers, branch = [j({"error": "This operation expects the input data to contain a binary file"})], 1
                    break
                url, *values = evaluate([params["url"], *(q["value"] for q in sent)], item["json"], refs)
                answers.append(step_item(path, name, service.request(
                    params["method"], url, dict(zip([q["name"] for q in sent], values)), sent_body(params, item, refs))))
            items = received(answers)
        elif kind == "executeWorkflow" and calls:
            inputs = params["workflowInputs"]["value"]
            items = [j(calls[name](dict(zip(inputs, evaluate(list(inputs.values()), item["json"], refs))))) for item in items]
        else:
            return name, [i["json"] for i in items]
        refs[name] = [] if branch and kind != "if" else items  # its normal output, which .first(0) reads, is empty after an error
        if seen is not None:
            seen[name] = [i["json"] for i in items if "json" in i]
        outputs = workflow["connections"].get(name, {"main": []})["main"]
        following = outputs[branch] if branch < len(outputs) else []
        if not following or not items:  # n8n does not start a step that is given no items
            return name, [i["json"] for i in items]
        (link,) = following
        name = link["node"]


class PretendHttpStepTests(unittest.TestCase):
    """The pretend HTTP step stays as strict as n8n's own (#538 row 8: a kinder one hid the live AP_PENDING_READ_FAILED)."""

    def answer(self, response: dict, text: str, status: int = 200) -> dict:
        params = {"options": {"response": {"response": {"fullResponse": True, "neverError": True, **response}}}}
        (item,) = received([{"http": {"params": params, "reply": {"statusCode": status, "text": text}}}])
        return {k: v for k, v in item["json"].items() if k not in ("headers", "statusMessage")}

    def test_each_response_setting_fills_the_field_n8n_fills(self) -> None:
        text, named = {"responseFormat": "text"}, {"responseFormat": "text", "outputPropertyName": "body"}
        as_json = {"responseFormat": "json"}
        file = '{ "a": 1 }\n'
        for label, response, content, status, expected in (
                ("text without a field name is in data, never in body", text, file, 200, {"data": '{"a":1}', "statusCode": 200}),
                ("text in the named field", named, file, 200, {"body": '{"a":1}', "statusCode": 200}),
                ("text that is not JSON is unchanged but for its byte-order mark", named, "\ufeffcode,name\n1,a\n", 200,
                 {"body": "code,name\n1,a\n", "statusCode": 200}),
                ("an empty file has no field", named, "", 200, {"statusCode": 200}),
                ("a refusal is an ordinary answer, as text", named, '{"error": {"code": 404}}', 404,
                 {"body": '{"error":{"code":404}}', "statusCode": 404}),
                ("JSON is parsed into body", as_json, file, 200, {"body": {"a": 1}, "statusCode": 200}),
                ("an error page is not JSON", as_json, "<html></html>", 502,
                 {"error": 'Response body is not valid JSON. Change "Response Format" to "Text"'})):
            with self.subTest(label):
                self.assertEqual(expected, self.answer(response, content, status))


class SharedDriveTests(unittest.TestCase):
    """The queue folders and the AR/AP export folder in a shared drive (#538), and in My Drive as before."""

    ROW = "consign-0123456789abcdef"

    def save(self, drive: FakeDrive, content: str) -> tuple[str, list[dict]]:
        request = {"folder_id": FOLDERS["pending"], "file_name": self.ROW + ".json", "content": content}
        return run_branch(SAVE, "Validate Save Request", [request], {"When Called By Another Workflow": [request]}, drive)

    def add_again(self, drive: FakeDrive) -> tuple[str, list[dict]]:
        """The same invoice again: its row is in the Sheet, so Add Row looks for its pending file."""
        request = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                        "When Called By Another Workflow": [row_request()]})[0]
        found = out(ADD, "Find Existing Row", [batch([sheet_row(request["row_id"])])], {"Validate Row Request": [request]})
        drive.add("FILE_PENDING_01", request["pending_name"], FOLDERS["pending"], request["pending_content"])
        return run_branch(ADD, "Look For Pending File", found, {"Find Existing Row": found}, drive)

    def refresh(self, drive: FakeDrive) -> tuple[str, list[dict]]:
        for index, name in enumerate(LIST_FILES):
            drive.add("FILE_LIST_%04d" % index, name, LISTS_SETTINGS["ac2_folder_id"], CSV[name])
        return run_branch(LISTS, "Find AC2 Files", [{}], {"Approval Settings": [LISTS_SETTINGS],
                                                          "Read Lists Tab": [{"statusCode": 200, "body": {}}]}, drive)

    def sync(self, drive: FakeDrive) -> tuple[str, list[dict]]:
        drive.add("FILE_PENDING_01", self.ROW + ".json", FOLDERS["pending"], json.dumps(pending_for(self.ROW)))
        return run_branch(SYNC, "List Queue Files", [{}], {
            "Approval Settings": [SYNC_SETTINGS], "Read Approval Sheet": [batch([sheet_row(self.ROW, approve=True)])]}, drive)

    @staticmethod
    def drive(shared: bool, incomplete: bool = False) -> FakeDrive:
        return FakeDrive({**{f: shared for f in FOLDERS.values()}, LISTS_SETTINGS["ac2_folder_id"]: shared}, incomplete)

    def test_a_queue_file_is_created_once_then_updated_in_place(self) -> None:
        for shared in (True, False):
            with self.subTest(shared_drive=shared):
                drive = self.drive(shared)
                first = self.save(drive, '{"a":1}\n')
                (made,) = drive.named(self.ROW + ".json")
                saved = ("Return Saved", [{"outcome": "saved", "reason": "", "file_id": made["id"]}])
                self.assertEqual(saved, first)
                self.assertEqual(saved, self.save(drive, '{"a":2}\n'))
                (file,) = drive.named(self.ROW + ".json")  # still one file, with the new content
                self.assertEqual((made["id"], b'{"a":2}\n'), (file["id"], file["content"]))
                self.assertEqual(["POST", "PATCH", "PATCH"], [method for method, _ in drive.writes()])

    def test_add_row_finds_the_pending_file_of_a_row_already_there(self) -> None:
        for shared in (True, False):
            with self.subTest(shared_drive=shared):
                step, (answer,) = self.add_again(self.drive(shared))
                self.assertEqual(("Return Answer", "exists", ""), (step, answer["outcome"], answer["reason"]))

    def test_refresh_lists_reads_the_export_folder(self) -> None:
        for shared in (True, False):
            with self.subTest(shared_drive=shared):
                step, (built,) = self.refresh(self.drive(shared))
                self.assertEqual("Write Lists Tab", step)
                self.assertEqual({"creditors": 2, "accounts": 2, "tax_codes": 1}, built["counts"])

    def test_sync_reads_the_queue_folders(self) -> None:
        for shared in (True, False):
            with self.subTest(shared_drive=shared):
                step, (write,) = self.sync(self.drive(shared))
                self.assertEqual("Save Queue File", step)
                self.assertEqual((FOLDERS["approved"], self.ROW + ".json"), (write["folder_id"], write["file_name"]))

    def test_an_incomplete_search_stops_and_creates_nothing(self) -> None:
        # Google did not look everywhere: "not found" is then no proof, so nothing may be created, updated or read on.
        code = "AP_DRIVE_SEARCH_INCOMPLETE"
        for shared in (True, False):
            with self.subTest(shared_drive=shared):
                for label, call in (("save", lambda d: self.save(d, '{"a":1}\n')), ("add row", self.add_again)):
                    drive = self.drive(shared, incomplete=True)
                    step, (answer,) = call(drive)
                    self.assertEqual(("Return Failed", "failed", code), (step, answer["outcome"], answer["reason"]), label)
                    self.assertEqual([("GET", FakeDrive.FILES)], drive.calls, label)
                for label, call, key in (("refresh lists", self.refresh, "ap_approvals:refresh_lists:"), ("sync", self.sync, "ap_approvals:")):
                    drive = self.drive(shared, incomplete=True)
                    step, (item,) = call(drive)
                    self.assertEqual(("Send Ops Alert", key + code.lower()), (step, item["alert"]["key"]), label)
                    self.assertEqual([("GET", FakeDrive.FILES)], drive.calls, label)

    def test_an_incomplete_search_stops_even_when_a_file_was_found(self) -> None:
        drive = self.drive(True, incomplete=True)
        drive.add("FILE_PENDING_01", self.ROW + ".json", FOLDERS["pending"], "{}")
        step, (answer,) = self.save(drive, '{"a":1}\n')
        self.assertEqual(("Return Failed", "AP_DRIVE_SEARCH_INCOMPLETE"), (step, answer["reason"]))
        self.assertEqual([], drive.writes())


class StoredBytesTests(unittest.TestCase):
    """The file Drive stores is byte for byte the text that was hashed (#538 row 8), for every caller of Save Queue File."""

    def save(self, caller: Path, step: str, item: dict, drive: FakeDrive) -> tuple[str, dict]:
        """Calls Save Queue File with what the caller's own Execute Workflow step maps from its item."""
        nodes = {node["name"]: node for node in json.loads(caller.read_text(encoding="utf-8"))["nodes"]}
        inputs = nodes[step]["parameters"]["workflowInputs"]["value"]
        request = dict(zip(inputs, evaluate(list(inputs.values()), item, {})))
        end, (answer,) = run_branch(SAVE, "Validate Save Request", [request],
                                    {"When Called By Another Workflow": [request]}, drive)
        return end, answer

    @staticmethod
    def drive() -> FakeDrive:
        return FakeDrive({folder: False for folder in FOLDERS.values()})

    def stored(self, caller: Path, step: str, item: dict, name: str, content: str) -> bytes:
        self.assertTrue(content.endswith("}\n"), "the callers end their files with a line break")
        drive = self.drive()
        end, answer = self.save(caller, step, item, drive)
        (file,) = drive.named(name)
        self.assertEqual(content.encode("utf-8"), file["content"])
        self.assertEqual(("Return Saved", {"outcome": "saved", "reason": "", "file_id": file["id"]}), (end, answer))
        return file["content"]

    def test_add_row_goes_on_to_the_sheet_after_its_pending_file_is_stored(self) -> None:
        request = out(ADD, "Validate Row Request", [], {"Approval Settings": [ADD_SETTINGS],
                                                        "When Called By Another Workflow": [row_request()]})[0]
        (found,) = out(ADD, "Find Existing Row", [batch([])], {"Validate Row Request": [request]})
        drive = self.drive()
        _, answer = self.save(ADD, "Save Pending File", found, drive)
        step, (row,) = run_branch(ADD, "Check Pending Saved", [answer], {"Find Existing Row": [found]}, drive)
        self.assertEqual(("Write Approval Row", request["row_id"]), (step, row.get("row_id")), row)
        stored = self.stored(ADD, "Save Pending File", found, found["pending_name"], found["pending_content"])
        assert_poster_accepts_payload(self, json.loads(stored)["payload"])

    def test_the_real_poster_reads_the_stored_approved_and_undo_files(self) -> None:
        row, undo_row = "consign-0123456789ab0001", "consign-0123456789ab0002"
        pending = queue_file("pending", row, NOW_MS - 90 * MINUTE)
        sync = SyncRound([sheet_row(row, approve=True),
                          sheet_row(undo_row, status="POSTED", ac2_doc_no="PI-00123", approve=True, undo=True)],
                         [pending], {pending["id"]: pending_for(row)})
        self.assertEqual(["approved", "undo"], sorted(write["kind"] for write in sync.writes))
        with tempfile.TemporaryDirectory() as temp:
            for write in sync.writes:
                (Path(temp) / write["kind"]).mkdir()
                stored = self.stored(SYNC, "Save Queue File", write, write["file_name"], write["content"])
                (Path(temp) / write["kind"] / write["file_name"]).write_bytes(stored)
            queue = poster_tests.ap.QueueFolder(Path(temp))
            ((approved_row, approval),) = queue.approvals()
            ((undone_row, undo),) = queue.undos()
        self.assertEqual((row, pending_for(row)["payload_sha256"]), (approved_row, getattr(approval, "payload_sha256", approval)))
        self.assertEqual((undo_row, sgt(NOW_MS)), (undone_row, getattr(undo, "requested_at", undo)))

    def test_a_file_stored_without_its_last_line_break_is_still_refused(self) -> None:
        class LosesLastByte(FakeDrive):
            def request(self, method: str, url: str, query: dict, body: bytes | None) -> dict:
                return super().request(method, url, query, body.rstrip(b"\n") if method == "PATCH" and body else body)

        end, answer = self.save(ADD, "Save Pending File", {
            "pending_folder_id": FOLDERS["pending"], "pending_name": "consign-0123456789abcdef.json",
            "pending_content": '{"a":1}\n'}, LosesLastByte({FOLDERS["pending"]: False}))
        self.assertEqual(("Return Failed", "failed", "AP_DRIVE_VERIFY_FAILED"), (end, answer["outcome"], answer["reason"]))


class SaveStepNotRunTests(unittest.TestCase):
    """n8n cannot run a Code step of Save Queue File and hands on what the step was given (#197 row 111)."""

    NAME = "consign-0123456789abcdef.json"
    STEPS = [n["name"] for n in export(SAVE)["nodes"] if n["type"].endswith(".code")]
    # What is written before the step that cannot run. An empty file is filled by the next save of the same name.
    WRITTEN = {"Validate Save Request": [], "Decide Create Or Update": [], "Keep New File Id": ["POST"], "Check File Saved": ["POST", "PATCH"]}

    def save(self, drive: FakeDrive, not_run: str = "", **changed) -> dict:
        request = {"folder_id": FOLDERS["approved"], "file_name": self.NAME, "content": '{"a":1}\n', **changed}
        _, (answer,) = run_branch(SAVE, "Validate Save Request", [request], {"When Called By Another Workflow": [request]}, drive, not_run)
        return answer

    def test_the_answer_is_failed_and_the_next_save_puts_it_right(self) -> None:
        self.assertEqual(set(self.WRITTEN), set(self.STEPS))
        for there in (False, True):
            for step in self.STEPS:
                if there and step == "Keep New File Id":
                    continue  # that step only runs for a new file
                with self.subTest(file_already_there=there, not_run=step):
                    drive = FakeDrive({folder: False for folder in FOLDERS.values()})
                    if there:
                        drive.add("FILE_EXISTING_01", self.NAME, FOLDERS["approved"], '{"a":0}\n')
                    answer = self.save(drive, step)
                    self.assertEqual({"outcome": "failed", "reason": "AP_STEP_NOT_RUN", "file_id": ""}, answer)
                    self.assertEqual([m for m in self.WRITTEN[step] if not (there and m == "POST")], [m for m, _ in drive.writes()])
                    # The caller takes it for not saved: Add Row writes no row and answers failed, and its caller alerts.
                    end, (told,) = run_branch(ADD, "Check Pending Saved", [answer], {"Find Existing Row": [{}]}, drive)
                    self.assertEqual(("Return Failed", "failed", "AP_PENDING_NOT_SAVED"), (end, told["outcome"], told["reason"]))
                    self.assertEqual("saved", self.save(drive)["outcome"])
                    (file,) = drive.named(self.NAME)
                    self.assertEqual(b'{"a":1}\n', file["content"])

    def test_a_bad_request_is_not_called_refused_when_nobody_looked(self) -> None:
        for step, expected in (("", ("rejected", "AP_SAVE_NAME")), ("Validate Save Request", ("failed", "AP_STEP_NOT_RUN"))):
            drive = FakeDrive({folder: False for folder in FOLDERS.values()})
            answer = self.save(drive, step, file_name="../evil.json")
            self.assertEqual((expected, []), ((answer["outcome"], answer["reason"]), drive.calls))


class CalledFieldsTests(unittest.TestCase):
    """n8n drops a field that the start step of a called workflow does not declare, without a word (#197 row 159)."""

    CALLED = {"REPLACE_WITH_AP_APPROVALS_ADD_ROW_WORKFLOW_ID": ADD, "REPLACE_WITH_AP_APPROVALS_SAVE_QUEUE_FILE_WORKFLOW_ID": SAVE}
    # The invoice reader's request is not here: no workflow sends it yet. bill_request() is its shape.
    # The two stock bill calls also run in the stock bill tests, which CI runs when their workflows change.
    CALLS = {(CONSIGN, "Add Approval Row", ADD), (ADD, "Save Pending File", SAVE), (SYNC, "Save Queue File", SAVE),
             (STOCK_DRAFTS, "Save Reading", SAVE), (STOCK_CHECK, "Save Queue File", SAVE),
             (WF / "item_sheet_reader.workflow.json", "Save Rows File", SAVE)}

    @staticmethod
    def sent(caller: Path, step: str) -> dict:
        (node,) = [n for n in export(caller)["nodes"] if n["name"] == step]
        return node["parameters"]["workflowInputs"]["value"]

    def test_these_are_all_the_calls(self) -> None:
        found = {(path, node["name"], self.CALLED[node["parameters"]["workflowId"]["value"]])
                 for path in WF.glob("*.workflow.json") for node in export(path)["nodes"]
                 if node["type"] == "n8n-nodes-base.executeWorkflow" and node["parameters"]["workflowId"]["value"] in self.CALLED}
        self.assertEqual(self.CALLS, found)
        self.assertEqual({ADD, SAVE}, {path for path in NEW_EXPORTS if declared(path)})

    def test_every_field_a_caller_sends_is_declared(self) -> None:
        for caller, step, called in self.CALLS:
            with self.subTest(caller=caller.name, called=called.name):
                self.assertLessEqual(set(self.sent(caller, step)), set(declared(called)))
        self.assertLessEqual(set(bill_request()), set(declared(ADD)))

    def test_every_field_the_code_reads_is_declared_and_no_other(self) -> None:
        for called, step in ((ADD, "Validate Row Request"), (SAVE, "Validate Save Request")):
            with self.subTest(called.name):
                (code,) = [n["parameters"]["jsCode"] for n in export(called)["nodes"] if n["name"] == step]
                self.assertIn("const req = items[0].json;", code)
                self.assertEqual(set(re.findall(r"\breq\.([a-z_0-9]+)", code)), set(declared(called)))
                self.assertEqual(len(declared(called)), len(set(declared(called))))

    def test_the_consignment_checks_own_call_is_still_a_consignment_invoice(self) -> None:
        helper = ConsignmentApprovalRowTests()
        planned = helper.plan(helper.match())
        inputs = self.sent(CONSIGN, "Add Approval Row")
        request = dict(zip(inputs, evaluate(list(inputs.values()), planned, {})))
        self.assertEqual(planned["approval_request"], request)
        # n8n hands on the caller's whole item with the mapped fields on top (GenericFunctions.ts, getWorkflowInputValues, at
        # n8n@3.6.4): a field of the item with a declared name, such as `currency`, would reach Add Row although nobody mapped it.
        valid = validate_row({**planned, **request})["output"][0]["json"]
        self.assertTrue(valid["valid"], valid)
        # The same answer as for the mapped fields alone.
        (before,) = run_items(ADD, "Validate Row Request", [], {"Approval Settings": [j(ADD_SETTINGS)],
                                                               "When Called By Another Workflow": [j(as_called(ADD, request))]})["output"]
        self.assertEqual(before["json"], valid)
        self.assertEqual(("consignment_pi", "xb.ap_posting.pending.v1", None), (valid["kind"], valid["pending_schema"], valid["bill"]))
        look = validate_row(dict(request, check_result="LOOK_ONLY", lines=[]))["output"][0]["json"]
        self.assertEqual((True, True, valid["row_id"]), (look["valid"], look["look_only"], look["row_id"]))

    def test_the_check_steps_still_refuse_a_field_nobody_knows(self) -> None:
        """n8n drops such a field before the check step sees it; the check step does not rely on that."""
        save = {"folder_id": FOLDERS["approved"], "file_name": "consign-0123456789abcdef.json", "content": "{}\n"}
        for called, step, request, code in ((ADD, "Validate Row Request", row_request(), "AP_ROW_KEYS"),
                                            (ADD, "Validate Row Request", bill_request(), "AP_ROW_KEYS"),
                                            (SAVE, "Validate Save Request", save, "AP_SAVE_KEYS")):
            for extra, want in (({}, {"valid": True}), ({"extra": "x"}, {"valid": False, "reason": code})):
                with self.subTest(called.name, code=code, extra=extra, kind=request.get("kind")):
                    (item,) = run_items(called, step, [], {"Approval Settings": [j(ADD_SETTINGS)],
                                                           "When Called By Another Workflow": [j({**request, **extra})]})["output"]
                    self.assertEqual(want, {k: item["json"].get(k) for k in want})

    def test_a_missing_field_keeps_its_own_code_and_a_bill_without_kind_is_never_a_consignment_invoice(self) -> None:
        for request, reason in ((row_request(due_date=None), "AP_ROW_DATE"), (row_request(total=None), "AP_ROW_AMOUNT"),
                                (bill_request(due_date=None), "AP_ROW_DATE"), (bill_request(sender=None), "AP_ROW_SENDER"),
                                (bill_request(check_flags=None), "AP_ROW_FLAGS"), (bill_request(kind=None), "AP_ROW_KEYS"),
                                (bill_request(kind=""), "AP_ROW_KIND"), (row_request(kind=""), "AP_ROW_KEYS"),
                                (row_request(kind="expense_ap"), "AP_ROW_KEYS")):
            with self.subTest(reason, kind=request.get("kind")):
                self.assertEqual({"valid": False, "reason": reason}, validate_row(request)["output"][0]["json"])


class ApprovalStepNotRunTests(unittest.TestCase):
    """n8n cannot run a Code step of the other four approval workflows and hands on what the step was given (#197 row 114).
    Each workflow is walked whole, against a made-up Sheet and Drive: nothing wrong is written or sent, somebody is told,
    and the next run puts it right."""

    ROW = "consign-0123456789ab0001"
    PAID = "consign-0123456789ab0002"

    def setUp(self) -> None:
        self.drive = FakeDrive({folder: False for folder in (*FOLDERS.values(), LISTS_SETTINGS["ac2_folder_id"])})
        self.alerts: list[dict] = []
        self.sent: list[dict] = []

    @staticmethod
    def steps(workflow: Path) -> set[str]:
        return {n["name"] for n in export(workflow)["nodes"] if n["type"].endswith(".code")}

    def save_file(self, request: dict) -> dict:
        self.assertTrue(all(isinstance(value, str) for value in request.values()), request)
        return run_branch(SAVE, "Validate Save Request", [request], {"When Called By Another Workflow": [request]}, self.drive)[1][0]

    def ops_alert(self, request: dict) -> dict:
        (valid,) = out(OPS, "Validate Alert Request", [request])
        self.assertTrue(valid["valid"], (valid, request))
        self.alerts.append(request)
        return {"outcome": "sent"}

    def told(self) -> str:
        return " ".join(line for alert in self.alerts for line in alert["lines"])

    # ---- Add Row
    def add(self, sheets: FakeSheets, not_run: str = "", request: dict | None = None) -> dict:
        end, (answer,) = run_branch(ADD, "Validate Row Request", [ADD_SETTINGS], {
            "Approval Settings": [ADD_SETTINGS], "When Called By Another Workflow": [request or row_request()]}, self.drive,
            not_run, sheets=sheets, calls={"Save Pending File": self.save_file})
        self.assertLessEqual({"outcome", "reason", "row_id"}, set(answer))
        self.assertLessEqual(set(answer), {"outcome", "reason", "row_id", "status"}, end)
        return answer

    def test_add_row_says_failed_and_adds_the_row_at_the_next_try(self) -> None:
        failed = {"outcome": "failed", "reason": "AP_STEP_NOT_RUN", "row_id": ""}
        # The step that cannot run -> are the pending file and the row there by then?
        new = {"Validate Row Request": (0, 0), "Find Existing Row": (0, 0), "Check Pending Saved": (1, 0), "Check Row Added": (1, 1)}
        again = {"Pick Pending File", "Compare Pending File"}
        self.assertEqual(self.steps(ADD), set(new) | again)
        for step, there in new.items():
            with self.subTest(step):
                self.setUp()
                sheets = FakeSheets(Approvals=[HEADERS], Suppliers=[SUPPLIER_HEADERS], Lists=[LISTS_HEADERS])
                answer = self.add(sheets, step)
                self.assertEqual((failed, there), ({k: answer[k] for k in failed}, (len(self.drive.files), len(sheets.rows()))))
                self.assertEqual("exists" if there[1] else "added", self.add(sheets)["outcome"])
                self.assertEqual((1, 1), (len(self.drive.files), len(sheets.rows())))
        for step in again:
            with self.subTest(step):
                before = [dict(row) for row in sheets.rows()]
                answer = self.add(sheets, step)
                self.assertEqual((failed, before), ({k: answer[k] for k in failed}, sheets.rows()))
        with self.subTest("a bad request is not called refused when nobody looked"):
            bad = row_request(total="1.234")
            self.assertEqual(("rejected", "AP_ROW_AMOUNT"), tuple(self.add(sheets, "", bad)[k] for k in ("outcome", "reason")))
            self.assertEqual(("failed", "AP_STEP_NOT_RUN"), tuple(self.add(sheets, "Validate Row Request", bad)[k] for k in ("outcome", "reason")))

    def test_a_called_bill_ends_as_a_bill_row_with_its_values_in_the_right_columns(self) -> None:
        """#197 row 159: the start step dropped `kind` and five more fields, so a bill was refused as a consignment invoice."""
        lists = table(LISTS_HEADERS, LIST_ROWS)
        for suppliers, want in (([POWER], ("WAITING", "Example Power", "400-E001", "6100-000", "TX-9", "")),
                                ([], ("NO_SUPPLIER", "Example Power Pte Ltd", "", "", "", None))):
            with self.subTest(want[0]):
                self.setUp()
                sheets = FakeSheets(Approvals=[HEADERS], Suppliers=table(SUPPLIER_HEADERS, suppliers), Lists=lists)
                request = bill_request(check_flags=["scanned"], tax="7.00", total="107.00")
                answer = self.add(sheets, request=request)
                self.assertEqual(("added", "", want[0]), tuple(answer[k] for k in ("outcome", "reason", "status")))
                (row,) = sheets.rows()
                note = row["note"]
                self.assertEqual(want[:5] + (note if want[5] is None else "",),
                                 tuple(row[k] for k in ("status", "supplier", *CODES, "note")))
                if want[5] is None:  # the sender and the registration number are in the note for whoever adds the supplier
                    self.assertIn(REG_NO + ", sent by billing@example.com", note)
                self.assertEqual({"invoice_no": "EB-0001", "invoice_date": "2026-11-05", "due_date": "2026-11-26", "total": "107.00",
                                  "check_result": "READ", "check_note_link": "", "check_flags": "gst_off,scanned"},
                                 {k: row[k] for k in ("invoice_no", "invoice_date", "due_date", "total", "check_result", "check_note_link",
                                                      "check_flags")})
                (file,) = self.drive.files.values()
                payload = json.loads(file["content"])["payload"]
                self.assertEqual({k: request[k] for k in ("kind", "sender", "reg_no", "printed_supplier", "currency")},
                                 {k: payload[k] for k in ("kind", "sender", "reg_no", "printed_supplier", "currency")})
                self.assertEqual("exists", self.add(sheets, request=request)["outcome"])

    def test_add_row_still_tells_the_status_of_a_bill(self) -> None:
        sheets = FakeSheets(Approvals=[HEADERS], Suppliers=[SUPPLIER_HEADERS], Lists=[LISTS_HEADERS])
        answer = self.add(sheets, request=bill_request())
        self.assertEqual(("added", "", "NO_SUPPLIER"), tuple(answer[k] for k in ("outcome", "reason", "status")))
        self.assertTrue(answer["row_id"])

    # ---- Sync
    def sync(self, sheets: FakeSheets, not_run: str | set[str] = "", now_ms: int = NOW_MS) -> str:
        self.drive.now_ms = now_ms
        ask = type(self.drive).request

        def request(method: str, url: str, *rest: object) -> dict:
            self.assertNotIn("undefined", url)
            return ask(self.drive, method, url, *rest)

        self.drive.request = request
        return run_branch(SYNC, "Read Approval Sheet", [SYNC_SETTINGS], {"Approval Settings": [SYNC_SETTINGS]}, self.drive, not_run,
                          now_ms, sheets=sheets, calls={"Save Queue File": self.save_file, "Send Ops Alert": self.ops_alert})[0]

    def approvals(self, changed: bool = False) -> FakeSheets:
        """A ticked invoice, and a posted one whose answer is not in the Sheet yet. changed: a bill whose file was sent
        without the row knowing it, and whose account was changed since (told once)."""
        self.setUp()
        rows = [sheet_row(self.ROW, approve=True),
                sheet_row(self.PAID, status="APPROVED", status_at=sgt(NOW_MS - 30 * MINUTE), approve=True)]
        for kind, row, content, minutes in (
                ("pending", self.ROW, pending_for(self.ROW), 90), ("pending", self.PAID, pending_for(self.PAID), 90),
                ("approved", self.PAID, approved_file(self.PAID, NOW_MS - 30 * MINUTE), 30),
                ("results", self.PAID, result_file(self.PAID, "POSTED", NOW_MS - 10 * MINUTE, doc="PI-EX102",
                                                   approved_at=sgt(NOW_MS - 30 * MINUTE)), 10)):
            self.drive.add("F_%s_%s" % (kind, row[-4:]), row + ".json", FOLDERS[kind], json.dumps(content), NOW_MS - minutes * MINUTE)
        if changed:
            bill, pending = bill_pending()
            rows.append(bill_row(bill, codes=("400-E001", "6200-000", "TX-9"), approve=True, status_at=sgt(NOW_MS - 60 * MINUTE)))
            self.drive.add("F_pending_bill", bill + ".json", FOLDERS["pending"], json.dumps(pending), NOW_MS - 90 * MINUTE)
            self.drive.add("F_approved_bill", bill + ".json", FOLDERS["approved"], json.dumps({
                "schema": "xb.ap_posting.approved.v2", "row_id": bill, "approved_at": sgt(NOW_MS - 15 * MINUTE), "kind": "expense_ap",
                "codes": {"creditor_code": "400-E001", "account_code": "6100-000", "tax_code": "TX-9"},
                "payload": pending["payload"], "payload_sha256": pending["payload_sha256"]}), NOW_MS - 15 * MINUTE)
        return FakeSheets(Approvals=table(HEADERS, rows), Suppliers=table(SUPPLIER_HEADERS, [POWER]), Lists=table(LISTS_HEADERS, list(LIST_ROWS)))

    def test_sync_tells_somebody_and_the_next_run_puts_it_right(self) -> None:
        for step in sorted(self.steps(SYNC)):
            with self.subTest(step):
                sheets = self.approvals()
                typed = [(row["approve"], row["undo"]) for row in sheets.rows()]
                self.assertEqual("End Run As Failed", self.sync(sheets, step))
                self.assertIn("AP_STEP_NOT_RUN", self.told())
                for row in sheets.rows():  # as it was, or right: never a note or a status made from nothing
                    self.assertIn((row["status"], row["note"]), (
                        ("WAITING", ""), ("APPROVED", ""), ("APPROVED", "Approved: the poster picks it up on its next run."),
                        ("POSTED", "Posted into AutoCount.")))
                self.alerts.clear()
                self.sync(sheets, now_ms=NOW_MS + 15 * MINUTE)
                self.assertEqual([], self.alerts)
                self.assertEqual([("APPROVED", ""), ("POSTED", "PI-EX102")], [(row["status"], row["ac2_doc_no"]) for row in sheets.rows()])
                self.assertEqual(typed, [(row["approve"], row["undo"]) for row in sheets.rows()])
                self.assertEqual(1, len([f for f in self.drive.named(self.ROW + ".json") if f["parents"] == [FOLDERS["approved"]]]))

    def test_a_row_that_is_told_once_is_named_whichever_step_cannot_run(self) -> None:
        for step in sorted(self.steps(SYNC)):
            with self.subTest(step):
                sheets = self.approvals(changed=True)
                tail = sheets.rows()[2]["row_id"][-3:]
                self.sync(sheets, step)
                self.sync(sheets, now_ms=NOW_MS + 15 * MINUTE)
                self.assertEqual("APPROVED", sheets.rows()[2]["status"])
                self.assertRegex(self.told(), r"AP_CHANGED_AFTER_SEND \((rows ending )?\.\.\." + tail)

    def test_no_workflow_acts_when_no_code_step_runs_any_more(self) -> None:
        """The runner can also be gone from one step on: nothing after it writes, sends or ends well."""
        for step in [n["name"] for n in export(SYNC)["nodes"] if n["type"].endswith(".code")]:
            with self.subTest(step):
                sheets = self.approvals()
                order = [n["name"] for n in export(SYNC)["nodes"] if n["type"].endswith(".code")]
                gone = set(order[order.index(step):])
                written = len(self.drive.files) if "One Item Per File Write" in gone else len(self.drive.files) + 1
                self.assertEqual("End Run As Failed", self.sync(sheets, gone))
                self.assertIn("AP_STEP_NOT_RUN", self.told())
                self.assertEqual((written, "Build Sheet Update" not in gone), (len(self.drive.files), bool(sheets.writes)))
        for workflow, start, settings, sheets in (
                (ADD, "Validate Row Request", ADD_SETTINGS, FakeSheets(Approvals=[HEADERS], Suppliers=[SUPPLIER_HEADERS], Lists=[LISTS_HEADERS])),
                (NOTICES, "Read Approval Sheet", NOTICE_SETTINGS, FakeSheets(Approvals=table(HEADERS, [sheet_row(self.ROW)]))),
                (LISTS, "Read Lists Tab", LISTS_SETTINGS, FakeSheets(Lists=[LISTS_HEADERS]))):
            with self.subTest(workflow.name):
                self.setUp()
                end, items = run_branch(workflow, start, [settings], {
                    "Approval Settings": [settings], "When Called By Another Workflow": [row_request()]}, self.drive, self.steps(workflow),
                    sheets=sheets, calls={"Save Pending File": self.save_file, "Send Accounts Notice": self.sent.append, "Send Ops Alert": self.ops_alert})
                self.assertEqual(([], [], {}), (sheets.writes, self.sent, self.drive.files))
                self.assertIn("AP_STEP_NOT_RUN", items[0]["reason"] if workflow == ADD else self.told())

    # ---- Daily Notices
    def test_daily_notices_never_ends_well_when_a_step_could_not_run(self) -> None:
        def send(request: dict) -> dict:
            self.assertTrue(notice_accepted(request).get("valid"), request)
            self.sent.append(request)
            return answer

        rows = [sheet_row(self.ROW), sheet_row(self.PAID, status="POSTED", status_at=sgt(NOW_MS - 60 * MINUTE), ac2_doc_no="PI-EX102")]
        self.assertEqual({"Build Daily Notices", "Check Notices Sent"}, self.steps(NOTICES))
        for step, answer, sent in (("Build Daily Notices", {"outcome": "sent", "reason": ""}, 0), ("Check Notices Sent", {"outcome": "sent", "reason": ""}, 2),
                                   ("Check Notices Sent", {"outcome": "send_failed", "reason": "GMAIL"}, 2), ("", {"outcome": "sent", "reason": ""}, 2)):
            with self.subTest(step, answer=answer["outcome"]):
                self.setUp()
                end, _ = run_branch(NOTICES, "Read Approval Sheet", [NOTICE_SETTINGS], {"Approval Settings": [NOTICE_SETTINGS]}, self.drive,
                                    step, sheets=FakeSheets(Approvals=table(HEADERS, rows)),
                                    calls={"Send Accounts Notice": send, "Send Ops Alert": self.ops_alert})
                self.assertEqual((sent, 1 if step else 0), (len(self.sent), len(self.alerts)))
                self.assertEqual(bool(step), end == "End Run As Failed")
                if step:
                    self.assertIn("AP_STEP_NOT_RUN", self.told())
                    self.assertEqual(bool(sent), "may have gone out" in self.told())

    # ---- Refresh Lists
    def test_refresh_lists_never_ends_well_when_a_step_could_not_run(self) -> None:
        self.assertEqual({"Pick AC2 Files", "Build Lists Update", "Check Lists Written"}, self.steps(LISTS))
        for step, written in (("Pick AC2 Files", False), ("Build Lists Update", False), ("Check Lists Written", True), ("", True)):
            with self.subTest(step):
                self.setUp()
                for name in LIST_FILES:
                    self.drive.add("F_" + name, name, LISTS_SETTINGS["ac2_folder_id"], CSV[name], NOW_MS - 15 * MINUTE)
                sheets = FakeSheets(Lists=[LISTS_HEADERS])
                end, _ = run_branch(LISTS, "Read Lists Tab", [LISTS_SETTINGS], {"Approval Settings": [LISTS_SETTINGS]}, self.drive, step,
                                    sheets=sheets, calls={"Send Ops Alert": self.ops_alert})
                self.assertEqual((written, 1 if step else 0), (bool(sheets.writes), len(self.alerts)))
                self.assertEqual(bool(step), end == "End Run As Failed")
                if step:
                    self.assertIn("AP_STEP_NOT_RUN", self.told())

    # ---- The alerts of all three in one hour
    def test_an_alert_of_sync_never_holds_back_the_alert_of_another_workflow(self) -> None:
        """#197 row 129: they start at the same minute and stop for the same cause, and the same key is emailed once in 60
        minutes. Only the alert of Daily Notices says that the day's notice did not go out."""
        def stopped(workflow: Path, first: str, settings: dict, sheets: FakeSheets, not_run: str) -> dict:
            self.alerts.clear()
            run_branch(workflow, first, [settings], {"Approval Settings": [settings]}, self.drive, not_run, sheets=sheets,
                       calls={"Send Accounts Notice": self.sent.append, "Send Ops Alert": self.ops_alert})
            (alert,) = self.alerts
            return alert

        def not_run() -> tuple[dict, dict, dict]:
            sheets = self.approvals()
            return (stopped(SYNC, "Read Approval Sheet", SYNC_SETTINGS, sheets, "Plan Sync"),
                    stopped(NOTICES, "Read Approval Sheet", NOTICE_SETTINGS, sheets, "Build Daily Notices"),
                    stopped(LISTS, "Read Lists Tab", LISTS_SETTINGS, FakeSheets(Lists=[LISTS_HEADERS]), "Pick AC2 Files"))

        def no_header() -> tuple[dict, dict, dict]:  # the same broken Sheet
            sheets = FakeSheets(Approvals=[HEADERS[1:]], Suppliers=[SUPPLIER_HEADERS], Lists=[LISTS_HEADERS])
            return (stopped(SYNC, "Read Approval Sheet", SYNC_SETTINGS, sheets, ""),
                    stopped(NOTICES, "Read Approval Sheet", NOTICE_SETTINGS, sheets, ""), not_run()[2])

        for cause, code in ((not_run, "AP_STEP_NOT_RUN"), (no_header, "AP_SHEET_COLUMNS")):
            with self.subTest(code):
                sync, notices, lists = cause()
                self.assertEqual([], self.sent)
                self.assertIn(code, " ".join(sync["lines"]))
                self.assertIn(code, " ".join(notices["lines"]))
                self.assertIn("No notice went out today.", " ".join(notices["lines"]))
                for one, other in itertools.permutations((sync, notices, lists), 2):
                    self.assertTrue(emailed(one, other), (one["key"], other["key"]))
                for alert in (sync, notices, lists):
                    self.assertFalse(emailed(alert, alert), "the same alert again is a repeat")


class SentFileTests(poster_tests.PosterCase):
    """The file of a tick reached Google Drive, or only its empty shell did, but Sync was told that it was not saved
    (#197 rows 115 to 117). The real Sync along its own connections, the real Save Queue File and the real AutoCount
    poster (fake book and bridge) share one fake Drive; every round is a Sync and, five minutes later, the poster."""

    ROW = "consign-ex000001"
    START = int(dt.datetime(2027, 1, 10, 10, 30, tzinfo=SGT).timestamp() * 1000)
    # What a save leaves when it is told as failed: nothing but an empty file, or the right file that nobody checked.
    EMPTY = ({"not_run": "Keep New File Id"}, {"upload": 503})
    UNCHECKED = {"not_run": "Check File Saved"}
    APPROVED = "Approved: the poster picks it up on its next run."

    def setUp(self) -> None:
        super().setUp()
        self.ms, self.tables = self.START, {}
        self.drive = FakeDrive({folder: False for folder in FOLDERS.values()})
        body = poster_tests.payload()
        self.drive.add("F_PENDING_0001", self.ROW + ".json", FOLDERS["pending"], json.dumps({
            "schema": "xb.ap_posting.pending.v1", "row_id": self.ROW, "created_at": sgt(self.ms - 540 * MINUTE),
            "payload": body, "payload_sha256": canonical_sha(body)}), self.ms - 540 * MINUTE)
        self.row = sheet_row(self.ROW, approve=True, status_at=sgt(self.ms - 480 * MINUTE))

    def sync(self, not_run: str = "", upload: int = 200) -> list[str]:
        """One Sync; not_run and upload break Save Queue File. Fills in the Sheet row and gives the alert's codes."""
        self.drive.now_ms, seen = self.ms, {}
        step, items = run_branch(SYNC, "List Queue Files", [{}], {
            "Approval Settings": [SYNC_SETTINGS], "Read Approval Sheet": [batch([self.row], **self.tables)]},
            self.drive, now_ms=self.ms, seen=seen)
        self.writes = items if step == "Save Queue File" else []
        if self.writes:
            self.drive.upload_status = upload
            saves = [run_branch(SAVE, "Validate Save Request", [w], {"When Called By Another Workflow": [w]}, self.drive, not_run)[1][0]
                     for w in ({k: w[k] for k in ("folder_id", "file_name", "content")} for w in self.writes)]
            self.drive.upload_status = 200
            (built,) = out(SYNC, "Build Sheet Update", saves, {k: seen[k] for k in ("Decide Changes", "One Item Per File Write")}, self.ms)
        else:
            (built,) = seen["Build Sheet Update"]
        for update in built["check"]:
            self.row.update(update["set"])
        self.assertEqual(1, max([len([f for f in self.drive.files.values() if f["parents"] == [folder]]) for folder in FOLDERS.values()]))
        return sorted(p["code"] for p in built["problems"])

    def poster(self) -> None:
        self.ms += 5 * MINUTE
        for kind in ("approved", "undo"):
            for file in self.drive.files.values():
                if file["parents"] == [FOLDERS[kind]]:
                    (self.tmp / "queue" / kind / file["name"]).write_bytes(file["content"])
        self.now = dt.datetime.fromtimestamp(self.ms / 1000, SGT)
        self.run_poster(self.posting())
        self.answer((self.tmp / "queue" / "results" / (self.ROW + ".json")))
        self.ms += 10 * MINUTE

    def answer(self, result: Path) -> None:
        old = self.drive.files.get("F_RESULT_0001", {}).get("content")
        if result.exists() and result.read_bytes() != old:
            self.drive.add("F_RESULT_0001", self.ROW + ".json", FOLDERS["results"], result.read_text(encoding="utf-8"), self.ms)

    def rounds(self, count: int = 1) -> list[list[str]]:
        told = []
        for _ in range(count):
            told.append(self.sync())
            self.poster()
        return told

    def events(self) -> list[str]:
        return [e["event"] for e in self.audit() if e["event"] in ("posted", "cancelled", "post_intent", "cancel_intent")]

    def posted_row(self) -> str:
        """Approved and posted without any fault. Gives the number of its invoice in AutoCount."""
        self.assertEqual([[], []], self.rounds(2))
        self.assertEqual("POSTED", self.row["status"])
        return self.row["ac2_doc_no"]

    def failed_save(self, fault: dict) -> None:
        before = dict(self.row)
        self.assertEqual(["AP_QUEUE_FILE_NOT_SAVED"], self.sync(**fault))
        self.assertEqual(before, self.row)

    def test_an_approval_that_left_an_empty_file_is_sent_again_and_posted(self) -> None:
        for size in (True, False):  # does Google name the size of the empty file?
            for fault in self.EMPTY:
                with self.subTest(size=size, **fault):
                    self.setUp()
                    self.drive.names_size = size
                    self.failed_save(fault)
                    self.poster()
                    self.assertEqual([[], []], self.rounds(2))
                    self.assertEqual(("POSTED", self.result()["ac2_doc_no"], "Posted into AutoCount."),
                                     tuple(self.row[k] for k in ("status", "ac2_doc_no", "note")))
                    self.assertTrue(self.row["ac2_doc_no"])
                    self.assertEqual(1, self.events().count("posted"))

    def test_an_undo_that_left_an_empty_file_is_sent_again_and_cancelled(self) -> None:
        for fault in self.EMPTY:
            with self.subTest(**fault):
                self.setUp()
                number = self.posted_row()
                self.row["undo"] = True
                self.failed_save(fault)
                self.poster()
                self.assertEqual([[], []], self.rounds(2))
                self.assertEqual(("CANCELLED", number), (self.row["status"], self.row["ac2_doc_no"]))
                self.assertEqual("CANCELLED", self.result()["status"])

    def test_a_bill_posted_from_a_file_nobody_checked_gets_its_number_and_can_be_undone(self) -> None:
        self.failed_save(self.UNCHECKED)
        self.poster()
        self.assertEqual([[]], self.rounds())
        self.assertEqual([], self.writes)
        self.assertEqual(("POSTED", self.result()["ac2_doc_no"], "Posted into AutoCount."),
                         tuple(self.row[k] for k in ("status", "ac2_doc_no", "note")))
        self.assertEqual(1, self.events().count("posted"))
        number, self.row["undo"] = self.row["ac2_doc_no"], True
        self.assertEqual([[], []], self.rounds(2))
        self.assertEqual(("CANCELLED", number), (self.row["status"], self.row["ac2_doc_no"]))

    def test_an_unchecked_file_the_poster_has_not_seen_yet_counts_from_its_own_time(self) -> None:
        self.failed_save(self.UNCHECKED)
        sent = sgt(self.ms)
        self.ms += 15 * MINUTE
        self.assertEqual([], self.sync())
        self.assertEqual(("APPROVED", sent, "", self.APPROVED), tuple(self.row[k] for k in ("status", "status_at", "ac2_doc_no", "note")))
        self.poster()
        self.assertEqual([[]], self.rounds())
        self.assertEqual("POSTED", self.row["status"])

    def test_an_undo_nobody_checked_is_followed_to_its_end(self) -> None:
        for posted_first in (True, False):
            with self.subTest(posted_first=posted_first):
                self.setUp()
                if posted_first:
                    self.posted_row()
                else:  # the approval was not checked either, and Undo was ticked before the row knew that it was posted
                    self.failed_save(self.UNCHECKED)
                    self.poster()
                self.row["undo"] = True
                self.failed_save(self.UNCHECKED)
                self.poster()
                self.assertEqual([[]], self.rounds())
                self.assertEqual("CANCELLED", self.row["status"])
                self.assertEqual(self.result()["ac2_doc_no"], self.row["ac2_doc_no"])

    def undo_sent_early(self, status: str) -> None:
        """An approved row whose status is still `status` while the poster has just posted it, with Undo ticked."""
        self.setUp()
        self.assertEqual([], self.sync())
        if status != "APPROVED":
            more = {"HELD": {"reason": "creditor_not_found", "retry": "auto"}, "DRY_RUN": {"would": "post"}}[status]
            self.answered(status, **more)
            self.assertEqual([], self.sync())
        self.poster()
        self.assertEqual((status, ""), (self.row["status"], self.row["ac2_doc_no"]))
        self.row["undo"] = True

    def test_an_undo_sent_before_the_row_knew_it_was_posted_is_followed(self) -> None:
        """#197 row 122: the same Sync learned that the bill is posted and sent the undo, and then could not tell the row."""
        for status in ("APPROVED", "HELD", "DRY_RUN"):
            with self.subTest(status):
                self.undo_sent_early(status)
                self.failed_save(self.UNCHECKED)
                self.poster()
                self.assertEqual([[], []], self.rounds(2))
                self.assertEqual(("CANCELLED", self.result()["ac2_doc_no"]), (self.row["status"], self.row["ac2_doc_no"]))
                self.assertTrue(self.row["ac2_doc_no"])
                self.assertEqual((1, 1), (self.events().count("posted"), self.events().count("cancelled")))
        with self.subTest("the poster has not cancelled it yet"):
            self.undo_sent_early("APPROVED")
            self.failed_save(self.UNCHECKED)
            sent = sgt(self.ms)
            self.ms += 15 * MINUTE
            self.assertEqual([], self.sync())
            self.assertEqual(([], "UNDO_REQUESTED", sent, self.result()["ac2_doc_no"]),
                             (self.writes, *(self.row[k] for k in ("status", "status_at", "ac2_doc_no"))))
        with self.subTest("the undo was saved, but the Sheet was not written"):
            self.undo_sent_early("APPROVED")
            before = dict(self.row)
            self.assertEqual([], self.sync())
            self.row.update(before)
            self.poster()
            self.assertEqual([[]], self.rounds())
            self.assertEqual("CANCELLED", self.row["status"])

    def test_a_refused_undo_sent_early_leaves_the_row_posted_with_its_number(self) -> None:
        self.undo_sent_early("APPROVED")
        self.failed_save(self.UNCHECKED)
        (undo,) = [json.loads(f["content"]) for f in self.drive.files.values() if f["parents"] == [FOLDERS["undo"]]]
        self.ms += 5 * MINUTE
        self.drive.add("F_RESULT_0001", self.ROW + ".json", FOLDERS["results"], json.dumps(result_file(
            self.ROW, "POSTED", self.ms, reason="undo_paid", doc="PI-EX101", requested_at=undo["requested_at"])), self.ms)
        self.ms += 10 * MINUTE
        self.assertEqual([], self.sync())
        self.assertEqual(("POSTED", "PI-EX101"), (self.row["status"], self.row["ac2_doc_no"]))
        self.assertTrue(self.row["note"].startswith("Undo refused (undo_paid)"), self.row["note"])

    def test_a_tick_that_was_cleared_after_its_file_was_sent_is_told(self) -> None:
        self.failed_save(self.UNCHECKED)
        self.row["approve"] = False
        self.ms += 15 * MINUTE
        self.assertEqual(["AP_CHANGED_AFTER_SEND"], self.sync())
        self.assertEqual("APPROVED", self.row["status"])
        self.assertIn("sent for posting before Approve was cleared", self.row["note"])
        self.poster()
        self.assertEqual([[], []], self.rounds(2))
        self.assertEqual("POSTED", self.row["status"])
        self.row["undo"] = True
        self.failed_save(self.UNCHECKED)
        self.row["undo"] = False
        self.ms += 15 * MINUTE
        self.assertEqual(["AP_CHANGED_AFTER_SEND"], self.sync())
        self.assertEqual("UNDO_REQUESTED", self.row["status"])
        self.assertIn("sent before Undo was cleared", self.row["note"])
        self.poster()
        self.assertEqual([[]], self.rounds())
        self.assertEqual("CANCELLED", self.row["status"])

    def test_a_sent_file_that_cannot_be_read_is_left_alone_until_it_can(self) -> None:
        for reply in ({"statusCode": 503, "body": ""}, {"statusCode": 200, "body": ""}, {"statusCode": 200, "body": "{"}):
            with self.subTest(**reply):
                self.setUp()
                self.failed_save(self.UNCHECKED)
                (file,) = [f for f in self.drive.files.values() if f["parents"] == [FOLDERS["approved"]]]
                before, content = dict(self.row), file["content"]
                self.poster()
                self.drive.replies[file["id"]] = reply
                self.assertEqual(["AP_SENT_FILE_INVALID"], self.sync())
                self.assertEqual(([], before, content), (self.writes, self.row, file["content"]))
                self.drive.replies.clear()
                self.ms += 15 * MINUTE
                self.assertEqual([], self.sync())
                self.assertEqual("POSTED", self.row["status"])

    def test_an_older_approval_whose_file_was_touched_since_is_not_a_sent_one(self) -> None:
        old = poster_tests.approved(approved_at=sgt(self.START - 600 * MINUTE))
        self.drive.add("F_APPROVED_001", self.ROW + ".json", FOLDERS["approved"], json.dumps(old), self.START - 5 * MINUTE)
        self.row["approve"] = False
        self.assertEqual(([], "WAITING"), (self.sync(), self.row["status"]))
        self.row["approve"] = True
        self.assertEqual(([], "APPROVED"), (self.sync(), self.row["status"]))
        self.assertEqual(sgt(self.ms), json.loads(self.writes[0]["content"])["approved_at"])

    def test_an_undo_refused_a_minute_ago_is_not_taken_for_a_new_one(self) -> None:
        """The same for Undo: refused and cleared within five minutes. A new tick after that is sent."""
        self.posted_row()
        self.row["undo"] = True
        self.assertEqual([], self.sync())
        asked = json.loads(self.writes[0]["content"])["requested_at"]
        self.ms += MINUTE
        self.drive.add("F_RESULT_0001", self.ROW + ".json", FOLDERS["results"], json.dumps(result_file(
            self.ROW, "POSTED", self.ms, reason="undo_paid", doc=self.row["ac2_doc_no"], requested_at=asked)), self.ms)
        for undo, wait, status, writes in ((True, 0.5, "POSTED", 0), (False, 0.5, "POSTED", 0), (False, 6, "POSTED", 0), (True, 15, "UNDO_REQUESTED", 1)):
            self.ms += int(wait * MINUTE)
            self.row["undo"] = undo
            self.assertEqual(([], status, writes), (self.sync(), self.row["status"], len(self.writes)))

    def bill(self, taxed: bool = True) -> dict:
        """A supplier bill instead of a consignment invoice. The poster of this repository cannot read bills yet, so
        its answers are written by hand."""
        self.ROW, pending = bill_pending()
        self.drive.files.clear()
        self.drive.add("F_PENDING_0001", self.ROW + ".json", FOLDERS["pending"], json.dumps(pending), self.ms - 540 * MINUTE)
        self.tables = {"suppliers": [POWER], "lists": list(LIST_ROWS)}
        self.row = bill_row(self.ROW, codes=("400-E001", "6100-000", "TX-9"), approve=True, status_at=sgt(self.ms - 480 * MINUTE))
        return pending

    def answered(self, status: str, **more) -> None:
        self.ms += 5 * MINUTE
        (file,) = [f for f in self.drive.files.values() if f["parents"] == [FOLDERS["approved"]]]
        self.drive.add("F_RESULT_0001", self.ROW + ".json", FOLDERS["results"], json.dumps(result_file(
            self.ROW, status, self.ms, approved_at=json.loads(file["content"])["approved_at"], **more)), self.ms)
        self.ms += 10 * MINUTE

    def test_codes_changed_after_a_failed_save_are_named_as_sent_and_alerted(self) -> None:
        said = " It was sent with account_code 6100-000, not with what this row shows now."
        for answered_first in (False, True):
            with self.subTest(answered_first=answered_first):
                self.setUp()
                self.bill()
                self.failed_save(self.UNCHECKED)
                self.row["account_code"] = "6200-000"
                if answered_first:
                    self.answered("POSTED", doc="AP-00123")
                else:
                    self.ms += 15 * MINUTE
                self.assertEqual(["AP_CHANGED_AFTER_SEND"], self.sync())
                self.assertEqual([], self.writes)
                if not answered_first:
                    self.assertEqual(("APPROVED", self.APPROVED + said), (self.row["status"], self.row["note"]))
                    self.answered("POSTED", doc="AP-00123")
                    self.assertEqual([], self.sync())
                self.assertEqual(("POSTED", "AP-00123", "Posted into AutoCount." + said, "6200-000"),
                                 tuple(self.row[k] for k in ("status", "ac2_doc_no", "note", "account_code")))
                self.ms += 15 * MINUTE
                self.assertEqual([], self.sync())
                # Still said after an undo that was refused and cleared.
                self.row.update(note="Undo refused (undo_paid): the PI is still in AutoCount. Clear Undo, then tick it again to retry." + said)
                self.assertEqual([], self.sync())
                self.assertEqual("Posted into AutoCount." + said, self.row["note"])

    def test_the_codes_it_was_sent_with_stay_in_the_note_while_the_approval_counts(self) -> None:
        said = " It was sent with account_code 6100-000, not with what this row shows now."

        def sent() -> None:
            self.setUp()
            self.bill()
            self.failed_save(self.UNCHECKED)
            self.row["account_code"] = "6200-000"
            self.ms += 15 * MINUTE
            self.assertEqual(["AP_CHANGED_AFTER_SEND"], self.sync())

        for answer, stays in (({"status": "DRY_RUN", "would": "post"}, True), ({"status": "HELD", "reason": "creditor_not_found", "retry": "auto"}, True),
                              ({"status": "HELD", "reason": "ac2_refused_other", "retry": "new_tick"}, False)):  # only a new tick, with the new codes, posts it
            with self.subTest(**answer):
                sent()
                self.answered(**answer)
                self.assertEqual(([], answer["status"], stays), (self.sync(), self.row["status"], self.row["note"].endswith(said)))
        for unchecked in (False, True):
            with self.subTest(undo_unchecked=unchecked):
                sent()
                self.answered("POSTED", doc="AP-00123")
                self.assertEqual([], self.sync())
                self.row["undo"] = True
                self.ms += 15 * MINUTE
                if unchecked:
                    self.failed_save(self.UNCHECKED)
                    self.ms += 15 * MINUTE
                self.assertEqual([], self.sync())
                self.assertEqual(("UNDO_REQUESTED", "AP-00123", "Undo asked: the poster cancels the PI on its next run." + said),
                                 tuple(self.row[k] for k in ("status", "ac2_doc_no", "note")))

    def test_a_code_with_a_full_stop_stays_in_the_note_after_posted(self) -> None:
        """#197 row 123: a code may hold any printable character."""
        self.bill()
        self.tables["lists"].append({"tax_code": "TX-9.0", "tax_rate": "9", "tax_description": "Example tax"})
        self.row["tax_code"] = "TX-9.0"
        self.failed_save(self.UNCHECKED)
        self.row.update(tax_code="TX-9", account_code="6200-000")
        self.ms += 15 * MINUTE
        self.assertEqual(["AP_CHANGED_AFTER_SEND"], self.sync())
        self.answered("POSTED", doc="AP-00123")
        self.assertEqual([], self.sync())
        self.assertEqual("Posted into AutoCount. It was sent with account_code 6100-000 and tax_code TX-9.0,"
                         " not with what this row shows now.", self.row["note"])

    def test_a_whole_file_the_list_still_calls_empty_counts_as_sent(self) -> None:
        """#197 row 125: Google's list can still say size 0 while the download gives the whole file."""
        class OldList(FakeDrive):
            kind = ""

            def shown(self, file: dict, fields: str) -> dict:  # a search asks for modifiedTime, a read-back does not
                answer = FakeDrive.shown(file, fields)
                stale = "modifiedTime" in answer and file["parents"] == [FOLDERS.get(self.kind)]
                return {**answer, "size": "0"} if stale else answer

        for kind, end in (("approved", "POSTED"), ("undo", "CANCELLED")):
            with self.subTest(kind):
                self.setUp()
                drive = OldList(self.drive.folders)
                drive.files, self.drive = self.drive.files, drive
                if kind == "undo":
                    self.posted_row()
                    self.row["undo"] = True
                self.failed_save(self.UNCHECKED)
                drive.kind = kind
                self.poster()
                self.assertEqual([[]], self.rounds())
                self.assertEqual(([], end), (self.writes, self.row["status"]))
                self.assertEqual(1, self.events().count("posted"))

    def test_a_file_listed_as_empty_that_cannot_be_downloaded_is_left_alone(self) -> None:
        self.failed_save(self.EMPTY[1])
        (file,) = [f for f in self.drive.files.values() if f["parents"] == [FOLDERS["approved"]]]
        before = dict(self.row)
        self.ms += 15 * MINUTE
        self.drive.replies[file["id"]] = {"statusCode": 503, "body": ""}
        self.assertEqual((["AP_SENT_FILE_INVALID"], [], before), (self.sync(), self.writes, self.row))
        self.drive.replies.clear()
        self.ms += 15 * MINUTE
        self.assertEqual(([], "APPROVED"), (self.sync(), self.row["status"]))
        self.assertEqual(1, len(self.writes))

    def test_codes_changed_after_an_empty_file_are_the_ones_that_are_sent(self) -> None:
        self.bill()
        self.failed_save(self.EMPTY[0])
        self.row["account_code"] = "6200-000"
        self.ms += 15 * MINUTE
        self.assertEqual([], self.sync())
        self.assertEqual("6200-000", json.loads(self.writes[0]["content"])["codes"]["account_code"])
        self.assertEqual(("APPROVED", self.APPROVED), (self.row["status"], self.row["note"]))


class CountCheckTests(unittest.TestCase):
    """Each AP step that pairs answers with what it asked for stops when their number differs (#538 row 15). n8n can
    lose an item (a call that fails leaves by the error output, or not at all), and the answers left would then be
    read as the answers to other files."""

    ROWS = ("consign-0123456789ab0001", "consign-0123456789ab0002")

    def assert_only_the_full_count_passes(self, code: str, workflow: Path, node: str, answers: list[dict], refs: dict) -> None:
        out(workflow, node, answers, refs)  # one answer for each: passes
        for label, wrong in (("the first answer is lost", answers[1:]), ("the last answer is lost", answers[:-1]),
                             ("no answer", []), ("one answer too many", [*answers, answers[-1]])):
            with self.subTest(label):
                self.assertEqual(code, error(workflow, node, wrong, refs))

    def two_approvals(self) -> SyncRound:
        files = [queue_file("pending", row, NOW_MS - 90 * MINUTE) for row in self.ROWS]
        return SyncRound([sheet_row(row, approve=True) for row in self.ROWS], files,
                         {file["id"]: pending_for(row) for file, row in zip(files, self.ROWS)})

    def test_sync_marks_no_row_when_a_save_answer_is_missing(self) -> None:
        # Without the check, a lost first answer marks the first bill APPROVED with no file stored for the poster.
        sync = self.two_approvals()
        self.assertEqual(list(self.ROWS), [write["row_id"] for write in sync.writes])
        self.assert_only_the_full_count_passes(
            "AP_SAVE_COUNT", SYNC, "Build Sheet Update",
            [{"outcome": "saved", "reason": "", "file_id": "FILE_SAVED_%04d" % index} for index in range(2)],
            {"Decide Changes": [sync.decided], "One Item Per File Write": sync.writes})

    def test_sync_decides_nothing_when_a_download_is_missing(self) -> None:
        rows = [sheet_row(row, approve=True) for row in self.ROWS]
        downloads = self.two_approvals().plan["downloads"]
        self.assertEqual(list(self.ROWS), [wanted["row_id"] for wanted in downloads])
        self.assert_only_the_full_count_passes(
            "AP_DOWNLOAD_COUNT", SYNC, "Decide Changes",
            [{"statusCode": 200, "body": json.dumps(pending_for(row))} for row in self.ROWS],
            {"Approval Settings": [SYNC_SETTINGS], "Read Approval Sheet": [batch(rows)],
             "Plan Sync": [self.two_approvals().plan], "One Item Per Download": downloads})

    def test_refresh_lists_writes_nothing_when_a_download_is_missing(self) -> None:
        listing = {"statusCode": 200, "body": {"files": [
            {"id": "FILE_LIST_%04d" % index, "name": name, "parents": [LISTS_SETTINGS["ac2_folder_id"]],
             "modifiedTime": iso_z(NOW_MS)} for index, name in enumerate(LIST_FILES)]}}
        settings = {"Approval Settings": [LISTS_SETTINGS]}
        self.assert_only_the_full_count_passes(
            "AP_LISTS_DOWNLOAD_COUNT", LISTS, "Build Lists Update",
            [{"statusCode": 200, "body": CSV[name]} for name in LIST_FILES],
            {**settings, "Pick AC2 Files": out(LISTS, "Pick AC2 Files", [listing], settings),
             "Read Lists Tab": [{"statusCode": 200, "body": {}}]})

    def test_a_notice_without_an_answer_is_not_counted_as_sent(self) -> None:
        self.assert_only_the_full_count_passes(
            "AP_NOTICE_FAILED: count", NOTICES, "Check Notices Sent", [{"outcome": "sent", "reason": "RENDER_OK"}] * 2,
            {"Build Daily Notices": [{"kind": "AP_APPROVE"}, {"kind": "AP_POSTED"}]})

    def test_add_row_and_save_queue_file_take_exactly_one_request(self) -> None:
        # Both answer for one request only: a second one would be dropped without a word.
        save = {"folder_id": FOLDERS["approved"], "file_name": self.ROWS[0] + ".json", "content": "{}\n"}
        for code, workflow, node, request, refs in (
                ("AP_ROW_ITEM_COUNT", ADD, "Validate Row Request", row_request(), {"Approval Settings": [ADD_SETTINGS]}),
                ("AP_SAVE_ITEM_COUNT", SAVE, "Validate Save Request", save, {})):
            with self.subTest(code):
                def answer(requests: list[dict]) -> dict:
                    (item,) = out(workflow, node, [], {**refs, "When Called By Another Workflow": requests})
                    return item

                self.assertTrue(answer([request])["valid"])
                self.assertEqual({"valid": False, "reason": code}, answer([request, request]))

    def test_the_three_sheet_tabs_must_all_be_answered(self) -> None:
        # The tabs are read by position: with one missing, Lists would be read as Suppliers.
        listing = {"statusCode": 200, "body": {"files": []}}
        request = validate_row(row_request())["output"][0]["json"]
        for workflow, node, items, refs in (
                (SYNC, "Plan Sync", lambda sheets: [listing], {"Approval Settings": [SYNC_SETTINGS]}),
                (ADD, "Find Existing Row", lambda sheets: [sheets], {"Validate Row Request": [request]})):
            with self.subTest(node):
                sheets = batch([])
                out(workflow, node, items(sheets), {**refs, "Read Approval Sheet": [sheets]})
                short = batch([])
                short["body"]["valueRanges"].pop()
                self.assertEqual("AP_SHEET_READ_FAILED: HTTP 200",
                                 error(workflow, node, items(short), {**refs, "Read Approval Sheet": [short]}))


if __name__ == "__main__":
    unittest.main()
