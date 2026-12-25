"""Offline contracts for the inactive consignment invoice check export (#117 B2).

Node executes the committed Code-node JavaScript, the error expressions and the shared sender's own
`Validate Alert Request` node against synthetic Gmail threads, invoice text in the layout of an invoice made
in Xero, fake sales report rows and mocked Google Drive answers. Every supplier, address (example.com),
invoice number, item and amount below is invented. Nothing imports, activates or executes an n8n workflow,
and nothing contacts Gmail, Google Drive or a supplier.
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


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.n8n_code_runtime import RUNNER_JS, crypto_step_output  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "consignment_invoice_check.workflow.json"
SENDER = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
ROOT_README = ROOT / "README.md"
RUNBOOK = ROOT / "docs" / "consignment_invoice_check.md"
CI = ROOT / ".github" / "workflows" / "consignment-invoice-check-tests.yml"

ALLOWED_TYPES = {
    "n8n-nodes-base.gmailTrigger", "n8n-nodes-base.set", "n8n-nodes-base.splitInBatches", "n8n-nodes-base.noOp",
    "n8n-nodes-base.httpRequest", "n8n-nodes-base.code", "n8n-nodes-base.if", "n8n-nodes-base.crypto",
    "n8n-nodes-base.extractFromFile", "n8n-nodes-base.executeWorkflow", "n8n-nodes-base.stopAndError",
    "n8n-nodes-base.stickyNote", "n8n-nodes-base.manualTrigger",
}
LOOP = "One Email At A Time"
STOPPED = "Note Stopped Email"  # an email that stops: its id and a fixed code, then the loop goes on
REPORT = "Report Problems After Filing"  # the one alert, after the last email
# Several files go through these at once: a file that fails stays in its place, and the next Code step stops the email.
FILE_STEPS = {"Start Drive Upload", "Upload File Bytes", "Read Back Stored Files"}
# Gmail labels and the trial copy after filing (#117 G1-T): tests/test_intake_after_filing_chain.py.
# Their failures are noted on the email (Note ... Problem), never a stop.
AFTER_FILING_GMAIL = {"List Mailbox Labels": "GET", "Create Gmail Label": "POST", "Label And Archive Email": "POST"}
AFTER_FILING_SOFT = {"List Mailbox Labels", "Find Labels To Create", "One Item Per Missing Label",
                     "Collect Created Labels", "Label And Archive Email", "Check Labels Applied", "Send Trial Copy",
                     "Check Trial Copy Sent"}
# The AP approval row (#117 G1-AP1) after the trial copy: a problem is noted on the email, never a stop.
AFTER_FILING_APPROVAL = {"Add Approval Row", "Check Approval Row Added"}
SYSTEM = "CONSIGN-INV"

SUPPLIER = "Example Consignor"
SUPPLIER_ADDR = "accounts@consignor.example.com"
INTERNAL = "shop.example.com"
REPORTER = "reports@" + INTERNAL
FORWARDER = "buyer@" + INTERNAL
FOLDER = "FOLDER_CONSIGNOR_0001"
COLUMNS = {"code": ["Item Code"], "description": ["Description"], "qty": ["Qty Sold"], "unit_cost": ["Unit Cost"]}


def supplier_row(**overrides) -> dict:
    row = {"name": SUPPLIER, "sender_addresses": [SUPPLIER_ADDR], "gst_registered": False, "invoice_layout": "xero_v1",
           "drive_folder_id": FOLDER, "report_columns": COLUMNS, "gmail_label": "Automation/Example Consignor"}
    row.update(overrides)
    return row


def settings(**overrides) -> dict:
    value = {"suppliers": json.dumps([supplier_row()]), "internal_domain": INTERNAL,
             "forwarder_addresses": FORWARDER, "gst_rate": "0.09", "review_label": "Automation/Needs review",
             "trial_copy": True}
    value.update(overrides)
    return value


SUBJECT = f"{SUPPLIER} Sales Report Oct 2026"
REPORT_ID = "a1b2c3d4e5f60001"
INVOICE_ID = "a1b2c3d4e5f60002"
REPORT_MS = 1793671200000   # 2026-11-03 10:00 SGT
INVOICE_MS = 1793847600000  # 2026-11-05 11:00 SGT
PDF_BYTES = b"%PDF-1.7\n% synthetic invoice\n" + b"0" * 2000 + b"\n%%EOF\n"
XLSX_BYTES = b"PK\x03\x04" + b"synthetic workbook" * 20

LINES = [("XB-TENT-2P-001", "Example Tent 2 person", 2, 100.00),
         ("XB-STOVE-01", "Example Stove", 3, 25.50),
         ("XB-MUG-300", "Example Mug", 10, 4.20)]


def auth(domain: str, verdict: str = "pass") -> str:
    return (f"mx.google.com;\r\n       dkim=pass header.i=@{domain} header.s=s1 header.b=AbC1;\r\n"
            f"       spf=pass (google.com: domain of bounce@{domain} designates 192.0.2.1 as permitted sender)"
            f" smtp.mailfrom=bounce@{domain};\r\n       dmarc={verdict} (p=NONE sp=NONE dis=NONE) header.from={domain}")


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def message(message_id: str, when_ms: int, sender: str, subject: str, attachments=(), auth_header: str | None = None,
            plain: str | None = None) -> dict:
    parts = []
    if plain is not None:
        parts.append({"partId": "0", "mimeType": "text/plain", "filename": "", "headers": [],
                      "body": {"size": len(plain), "data": b64url(plain.encode("utf-8"))}})
    for index, (name, mime, size) in enumerate(attachments):
        parts.append({"partId": str(1 + index), "mimeType": mime, "filename": name, "headers": [],
                      "body": {"size": size, "attachmentId": f"ATT{message_id[-2:]}{index}"}})
    headers = [("Authentication-Results", auth_header or auth(sender.split("@")[1].rstrip(">"))),
               ("From", sender), ("To", f"intake@{INTERNAL}"), ("Subject", subject),
               ("Message-ID", f"<{message_id}.synthetic@mail.example.com>")]
    return {"id": message_id, "threadId": REPORT_ID, "internalDate": str(when_ms), "payload": {
        "mimeType": "multipart/mixed", "filename": "", "body": {"size": 0}, "parts": parts,
        "headers": [{"name": name, "value": value} for name, value in headers]}}


XLSX = ("Consignor sales Oct 2026.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", 9000)
PDF = ("INV-0042.pdf", "application/pdf", 2048)
LOGO = ("logo.png", "image/png", 3000)
DAY_MS = 24 * 60 * 60 * 1000
# Our sales report email as a reply quotes it; %s is the day.
QUOTED = f"On %s, Shop Reports <{REPORTER}> wrote:\n> Please send your invoice for October.\n"


def report_named(name: str) -> tuple:
    return (name, XLSX[1], XLSX[2])


def report_message(**kw) -> dict:
    args = dict(message_id=REPORT_ID, when_ms=REPORT_MS, sender=f"Shop Reports <{REPORTER}>", subject=SUBJECT,
                attachments=(XLSX, LOGO))
    args.update(kw)
    return message(**args)


def invoice_message(**kw) -> dict:
    args = dict(message_id=INVOICE_ID, when_ms=INVOICE_MS, sender=f"Consignor Accounts <{SUPPLIER_ADDR}>",
                subject="RE: " + SUBJECT, attachments=(PDF, LOGO))
    args.update(kw)
    return message(**args)


def thread(*messages) -> dict:
    return {"statusCode": 200, "body": {"id": REPORT_ID, "messages": list(messages)}}


def invoice_text(lines=LINES, number: str = "INV-0042", date: str = "5 Nov 2026", gst: float | None = None,
                 amounts: list | None = None, extra_total: float = 0.0) -> str:
    """Text as Extract From File gives it for an invoice made in Xero (layout seen on a real invoice in B0)."""
    rows = []
    subtotal = 0.0
    for index, (code, desc, qty, unit) in enumerate(lines):
        amount = amounts[index] if amounts else round(qty * unit, 2)
        subtotal += amount
        row = f"{desc} {qty:.2f} {unit:.2f} No Tax {amount:,.2f}"
        head, sep, tail = code.rpartition("-")
        if index == 0 and sep:
            rows += [head + "-", f"{tail} {row}"]  # the item code wraps at a hyphen
        else:
            rows.append(f"{code} {row}")
    subtotal = round(subtotal, 2)
    total = round(subtotal + (gst or 0) + extra_total, 2)
    text = ["TAX INVOICE", f"{SUPPLIER} Pte Ltd", "Invoice Date", date, "Invoice Number", number, "Reference",
            "October Sales", "Item Description Quantity Unit Price Tax Amount SGD", *rows, f"Subtotal {subtotal:,.2f}"]
    if gst is not None:
        text.append(f"Total GST 9% {gst:,.2f}")
    text += [f"TOTAL SGD {total:,.2f}", "Due Date: 12 Nov 2026", "PAYMENT ADVICE", f"Invoice Number {number}",
             f"Amount Due {total:,.2f}"]
    return "\n".join(text)


def report_rows(lines=LINES) -> list[dict]:
    rows = [{"Item Code": code, "Description": desc, "Qty Sold": qty, "Unit Cost": unit} for code, desc, qty, unit in lines]
    rows.append({"Item Code": "", "Description": "Total", "Qty Sold": sum(line[2] for line in lines), "Unit Cost": ""})
    return rows


HARNESS = RUNNER_JS + r"""
const fs = require('fs');
const [workflowPath, senderPath, casesPath] = process.argv.slice(2);
const workflows = { main: JSON.parse(fs.readFileSync(workflowPath, 'utf8')), sender: JSON.parse(fs.readFileSync(senderPath, 'utf8')) };
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
(async () => {
  const results = [];
  for (const c of cases) {
    const node = workflows[c.workflow || 'main'].nodes.find((n) => n.name === c.node);
    const refs = c.refs || {};
    const $ = (name) => {
      if (!(name in refs)) throw new Error('node not executed: ' + name);
      return { first: () => refs[name][0], all: () => refs[name], isExecuted: true };
    };
    const input = c.input || [];
    try {
      let output;
      if (c.expression) {
        const value = node.parameters.assignments.assignments.find((a) => a.name === c.expression).value;
        if (!value.startsWith('={{') || !value.endsWith('}}')) throw new Error('not an expression');
        output = new Function('$json', '$', 'return (' + value.slice(3, -2) + ');')(input[0].json, $);
      } else if (c.field) {
        const value = c.field.split('.').reduce((v, key) => v[key], node.parameters);
        if (!value.startsWith('={{') || !value.endsWith('}}')) throw new Error('not an expression');
        output = new Function('$json', '$', 'return (' + value.slice(3, -2) + ');')(input[0].json, $);
      } else {
        output = await runCodeStep(node.parameters.jsCode, { $input: { all: () => input, first: () => input[0] }, $,
          $execution: { id: c.execution_id } });
      }
      results.push({ ok: true, output });
    } catch (error) {
      results.push({ ok: false, error: String(error && error.message || error) });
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
        done = subprocess.run([node, str(script), str(WORKFLOW), str(SENDER), str(cases_path)], capture_output=True,
                              encoding="utf-8", timeout=120, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-2000:])
    return json.loads(done.stdout)


def run(node: str, input_items: list[dict], refs: dict | None = None, **extra) -> dict:
    return run_cases([{"node": node, "input": input_items, "refs": refs or {}, **extra}])[0]


def ok(result: dict):
    assert result["ok"], result
    return result["output"]


def j(value: dict) -> dict:
    return {"json": value}


def pair(answer: dict, config: dict | None = None, trigger_id: str = INVOICE_ID) -> dict:
    refs = {"Supplier Settings": [j(config or settings())], LOOP: [j({"id": trigger_id, "threadId": REPORT_ID})]}
    return run("Read And Pair Thread", [j(answer)], refs)


def attachment(data: bytes) -> dict:
    return j({"statusCode": 200, "body": {"size": len(data), "data": b64url(data)}})


HASH_STEP = next(n for n in json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"] if n["name"] == "Fingerprint Invoice")


def check_through(decision: dict, text: str | None, rows: list[dict] | None, pdf: bytes = PDF_BYTES,
                  extract_error: bool = False, sheet: dict | None = None, list_time: str = "2026-11-01T02:00:00.000Z") -> dict:
    """Runs the read stage nodes in order, as the workflow does, and returns the Check Invoice item."""
    pairing = [j(decision)]
    if decision["route"] != "CHECK":
        return ok(run("Check Invoice", pairing))[0]
    (to_file,) = ok(run("Invoice To File", [attachment(pdf)], {"Read And Pair Thread": pairing}))
    (kept,) = ok(run("Keep Invoice With Fingerprint", [crypto_step_output(HASH_STEP, to_file)], {"Invoice To File": [to_file]}))
    extracted = [j({"error": "PDF is encrypted"})] if extract_error else [j({"text": text})]
    (collected,) = ok(run("Collect Invoice Text", extracted, {"Keep Invoice With Fingerprint": [kept]}))
    if collected["json"]["report"] is None:
        return ok(run("Check Invoice", [collected]))[0]
    (report,) = ok(run("Report To File", [attachment(XLSX_BYTES)], {"Collect Invoice Text": [collected]}))
    (with_rows,) = ok(run("Collect Report Rows", [j(row) for row in rows], {"Report To File": [report]}))
    if PRICES_NEEDED in NODE_NAMES and ok(run(PRICES_NEEDED, [with_rows], field="conditions.conditions.0.leftValue")):
        (with_rows,) = ok(pick_prices(with_rows, sheet, list_time))
    return ok(run("Check Invoice", [with_rows]))[0]


def pick_prices(with_rows: dict, sheet: dict | None = None, list_time: str = "2026-11-01T02:00:00.000Z",
                details: dict | None = None) -> dict:
    """Pick Prices on Google's two answers: the price list file's details, then its values."""
    refs = {"Collect Report Rows": [with_rows], "Read Price List Details": [j(details or {
        "statusCode": 200, "body": {"id": PRICE_LIST_ID, "modifiedTime": list_time, "trashed": False}})]}
    return run("Pick Prices", [j(sheet or price_sheet())], refs)


def checked(text: str | None = None, rows: list[dict] | None = None, answer: dict | None = None, **kw) -> dict:
    decision = ok(pair(answer or thread(report_message(), invoice_message())))[0]["json"]
    return check_through(decision, invoice_text() if text is None else text, report_rows() if rows is None else rows, **kw)


# ---- A supplier whose unit prices come from the price list (#197 row 13, slice S3). All made up.
PRICES_NEEDED = "Prices From Price List"
NODE_NAMES = {node["name"] for node in json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]}
PRICE_LIST_ID = "PRICE_LIST_SHEET_0001"
PRICE_HEADERS = ["vendor", "sku", "unit_price", "from_month", "note"]
# our item code, description, Description 2, quantity, our unit price, the supplier's own item code
GOODS = [("FAKE0201", "Trail Bottle 750ml Blue", "ECTB750BL", 7, 12.40, "EC-TB-750-BL"),
         ("FAKE0202", "Camp Mug 300ml", "ECCM.300", 3, 25.55, "EC-CM-300"),
         ("FAKE0203", "Head Torch", "EC HT 01", 2, 101.35, "EC-HT-01")]
LIST_PRICES = ("12.4", "25.55", "101.35")


def list_supplier(**overrides) -> dict:
    row = supplier_row(price_source="price_list", **overrides)
    if "report_columns" not in overrides:
        del row["report_columns"]
    return row


def list_settings(**overrides) -> dict:
    row = overrides.pop("supplier", None) or list_supplier()
    return settings(**{"suppliers": json.dumps([row]), "price_list_file_id": PRICE_LIST_ID, **overrides})


def vendor_export(goods=GOODS) -> list[dict]:
    """The rows of the file the Hub's Consignment page makes for one vendor: these four headers and a Total row."""
    rows = [{"SKU": sku, "Description": desc, "Description 2": desc2, "Quantity": qty}
            for sku, desc, desc2, qty, *_ in goods]
    return rows + [{"SKU": "Total", "Quantity": sum(row["Quantity"] for row in rows)}]


def price_rows(goods=GOODS, month: str = "2026-09", vendor: str = SUPPLIER) -> list[list]:
    return [[vendor, sku, price, month] for sku, _, _, _, price, _ in goods]


def price_sheet(rows: list[list] | None = None, headers: list | None = None) -> dict:
    """A Sheets values.get answer: empty cells at the end of a row are left out."""
    return {"statusCode": 200, "body": {"range": "Prices!A1:Z1000", "majorDimension": "ROWS",
                                        "values": [headers or PRICE_HEADERS] + (price_rows() if rows is None else rows)}}


def goods_invoice(goods=GOODS, **kw) -> str:
    """The supplier's invoice for the goods: its own codes and its own wording."""
    return invoice_text([(code, "Consignor " + desc, qty, price) for _, desc, _, qty, price, code in goods], **kw)


def changed(goods, index: int, **fields) -> list[tuple]:
    names = ("sku", "desc", "desc2", "qty", "price", "code")
    return [tuple(fields.get(name, value) for name, value in zip(names, row)) if i == index else row
            for i, row in enumerate(goods)]


def list_checked(text: str | None = None, rows: list[dict] | None = None, config: dict | None = None, answer: dict | None = None,
                 **kw) -> dict:
    decision = ok(pair(answer or thread(report_message(), invoice_message()), config or list_settings()))[0]["json"]
    return check_through(decision, goods_invoice() if text is None else text, vendor_export() if rows is None else rows, **kw)


def drive(*files) -> dict:
    return j({"statusCode": 200, "body": {"files": list(files)}})


def stored(kind: str, key: str, sha: str, result: str = "MATCH", copy: str = "1", month: str = "2026-10",
           ref: str | None = None, sound: bool = True) -> dict:
    """A file as Drive lists it: with Google's own checksum, which is the fingerprint kept with a sound copy."""
    kept = sha if kind == "INVOICE" else "d" * 64
    properties = {"consignKey": key, "consignKind": kind, "consignResult": result, "consignSha256": sha,
                  "consignMonth": month, "consignCopy": copy}
    if ref is not None:
        properties["consignRef"] = ref
    if kind == "CHECK":
        properties["consignNoteSha256"] = kept
    return {"id": "FILE_" + kind + copy, "name": "x", "trashed": False, "properties": properties,
            "sha256Checksum": kept if sound else "0" * 64}


def as_filed(prepared: list[dict], prefix: str = "FILE") -> dict:
    """The Drive search answer after an earlier run stored these files (ids FILE0, FILE1... as in upload_round)."""
    return drive(*[{"id": prefix + str(i), "name": p["json"]["upload"]["name"], "trashed": False,
                    "sha256Checksum": p["json"]["upload"]["sha256"],
                    "properties": p["json"]["upload"]["properties"]} for i, p in enumerate(prepared)])


def with_invoice(check: dict, **invoice) -> dict:
    changed = json.loads(json.dumps(check))
    changed["json"]["invoice"].update(invoice)
    return changed


def decide(check: dict, answer: dict | None = None) -> dict:
    return run("Decide What To File", [answer or drive()], {"Check Invoice": [check]})


def note_text(item: dict) -> str:
    return base64.b64decode(item["binary"]["file"]["data"]).decode("utf-8")


class ExportContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        self.nodes = {node["name"]: node for node in self.workflow["nodes"]}
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_inactive_and_free_of_bindings(self) -> None:
        wf = self.workflow
        self.assertIs(wf["active"], False)
        self.assertEqual(wf["settings"], {"executionOrder": "v1", "timezone": "Asia/Singapore", "availableInMCP": False,
                                          "saveDataErrorExecution": "all", "saveDataSuccessExecution": "none",
                                          "saveManualExecutions": False})
        self.assertIsNone(wf["staticData"])
        self.assertEqual(wf["pinData"], {})
        for node in wf["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
            self.assertIn(node["type"], ALLOWED_TYPES, node["name"])

    def test_export_carries_no_private_values(self) -> None:
        self.assertTrue(self.text.isascii())
        self.assertNotIn("x-boundaries", self.text.lower())
        self.assertEqual(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", self.text), [])
        values = {a["name"]: a["value"] for a in self.nodes["Supplier Settings"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual(values, {"suppliers": "REPLACE_WITH_SUPPLIER_TABLE_PLACEHOLDER",
                                  "internal_domain": "REPLACE_WITH_INTERNAL_DOMAIN",
                                  "forwarder_addresses": "REPLACE_WITH_FORWARDER_ADDRESSES_PLACEHOLDER",
                                  "gst_rate": "0.09", "review_label": "Automation/Needs review", "trial_copy": True,
                                  "approval_rows": False,
                                  "price_list_file_id": "REPLACE_WITH_PRICE_LIST_FILE_ID"})
        for name in ("Send Result To Accounts", "Send Trial Copy"):
            self.assertEqual(self.nodes[name]["parameters"]["workflowId"]["value"],
                             "REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID", name)
        self.assertEqual(self.nodes["Send Ops Alert"]["parameters"]["workflowId"]["value"],
                         "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID")
        self.assertEqual(self.nodes["Add Approval Row"]["parameters"]["workflowId"]["value"],
                         "REPLACE_WITH_AP_APPROVALS_ADD_ROW_WORKFLOW_ID")

    def test_trigger_reads_sales_report_emails_only(self) -> None:
        trigger = self.nodes["Watch Mailbox For Sales Report Emails"]
        self.assertEqual(trigger["type"], "n8n-nodes-base.gmailTrigger")
        # v1.4 is what n8n 3.0 runs every older Gmail Trigger as (#332 slice C); it caps each poll at maxResults.
        self.assertEqual(trigger["typeVersion"], 1.4)
        self.assertEqual(trigger["parameters"]["maxResults"], 10)
        self.assertIs(trigger["parameters"]["simple"], True)
        self.assertEqual(trigger["parameters"]["pollTimes"]["item"], [{"mode": "everyMinute"}])
        self.assertEqual(trigger["parameters"]["filters"], {"q": 'subject:"Sales Report" has:attachment'})

    def test_http_nodes_only_read_gmail_and_write_drive(self) -> None:
        for node in self.workflow["nodes"]:
            if node["type"] != "n8n-nodes-base.httpRequest" or node["name"] in AFTER_FILING_GMAIL:
                continue
            params = node["parameters"]
            options = params["options"]
            self.assertIs(options["redirect"]["redirect"]["followRedirects"], False, node["name"])
            self.assertIs(options["response"]["response"]["neverError"], True, node["name"])
            self.assertLessEqual(options["timeout"], 150000, node["name"])
            self.assertEqual(node["onError"], "continueRegularOutput" if node["name"] in FILE_STEPS else "continueErrorOutput",
                             node["name"])
            url = params["url"]
            if params["nodeCredentialType"] == "gmailOAuth2":
                self.assertEqual(params["method"], "GET", node["name"])
                self.assertIn("https://gmail.googleapis.com/gmail/v1/users/me/", url)
            else:
                self.assertEqual(params["nodeCredentialType"], "googleDriveOAuth2Api", node["name"])
            for word in ("modify", "send", "trash", "delete", "batchModify", "labels"):
                self.assertNotIn(word, url, node["name"])
        # After filing, only the supplier's invoice email is labelled (never sent, trashed or deleted).
        for name, method in AFTER_FILING_GMAIL.items():
            params = self.nodes[name]["parameters"]
            self.assertEqual((params["method"], params["nodeCredentialType"]), (method, "gmailOAuth2"), name)
            self.assertTrue(params["url"].lstrip("={ '").startswith("https://gmail.googleapis.com/gmail/v1/users/me/"), name)
            for word in ("send", "trash", "delete", "batchModify", "threads"):
                self.assertNotIn(word, params["url"], name)
        self.assertEqual(self.nodes["Start Drive Upload"]["parameters"]["method"], "POST")
        self.assertEqual(self.nodes["Upload File Bytes"]["parameters"]["method"], "PUT")
        search = {p["name"]: p["value"] for p in self.nodes["Look For Earlier Copies"]["parameters"]["queryParameters"]["parameters"]}
        self.assertEqual(search["supportsAllDrives"], "true")
        self.assertEqual(search["includeItemsFromAllDrives"], "true")
        self.assertIn("sha256Checksum", search["fields"])

    def connections(self, name: str) -> list[list[str]]:
        return [[c["node"] for c in out] for out in self.workflow["connections"].get(name, {"main": []})["main"]]

    def test_every_failure_is_noted_on_the_email_and_reported_once(self) -> None:
        for node in self.workflow["nodes"]:
            if node.get("onError") == "continueErrorOutput":
                outputs = self.connections(node["name"])
                self.assertEqual(len(outputs), 2, node["name"])
                if node["name"] in AFTER_FILING_SOFT:
                    self.assertIn(outputs[1], [["Note Label Problem"], ["Note Trial Copy Problem"]], node["name"])
                    continue
                if node["name"] in AFTER_FILING_APPROVAL:
                    self.assertEqual(outputs[1], ["Note Approval Row Problem"], node["name"])
                    continue
                self.assertEqual(outputs[1], [STOPPED], node["name"])
                self.assertTrue(outputs[0], node["name"])
            elif node["type"] == "n8n-nodes-base.code":
                self.assertTrue(node["name"] == REPORT or node["name"].endswith(" Problem"), node["name"])
        self.assertEqual(self.connections(STOPPED), [[LOOP]])
        # n8n runs a Set step itself, so it still works when its runner cannot run Code steps.
        self.assertEqual((self.nodes[STOPPED]["type"], self.nodes[STOPPED]["executeOnce"]), ("n8n-nodes-base.set", True))
        self.assertEqual([name for name in self.nodes if "Send Ops Alert" in sum(self.connections(name), [])], [REPORT])
        for name in FILE_STEPS:
            self.assertEqual(len(self.connections(name)), 1, name)
        self.assertEqual(self.connections("Send Ops Alert"), [["End Run As Failed"]])
        ops = self.nodes["Send Ops Alert"]["parameters"]
        self.assertEqual(ops["workflowInputs"]["value"]["system"], SYSTEM)
        self.assertEqual(self.nodes["End Run As Failed"]["type"], "n8n-nodes-base.stopAndError")
        for name in ("Read Invoice Text", "Read Report Rows"):
            self.assertEqual(self.nodes[name]["onError"], "continueRegularOutput", name)
            self.assertIs(self.nodes[name]["alwaysOutputData"], True, name)

    def test_every_path_returns_to_the_loop(self) -> None:
        self.assertEqual(self.connections(LOOP), [["Report Problems After Filing"], ["Fetch Email Thread"]])
        self.assertEqual(self.connections("Report Problems After Filing"), [["Send Ops Alert"]])
        self.assertNotIn("All New Emails Handled", self.nodes)
        self.assertEqual(self.connections("Is Invoice Email"), [["Invoice PDF To Read"], [LOOP]])
        self.assertEqual(self.connections("Invoice PDF To Read"), [["Download Invoice Attachment"], ["Check Invoice"]])
        self.assertEqual(self.connections("Report Attached"), [["Download Report Attachment"], ["Check Invoice"]])
        # Nothing new to file still asks for the notice (held as NOTICE_DUPLICATE when it was sent before).
        self.assertEqual(self.connections("Anything To File"), [["Start Drive Upload"], ["Notice To Send"]])
        self.assertEqual(self.connections("Verify Stored Files")[0], ["Notice To Send"])
        self.assertEqual(self.connections("Notice To Send"), [["Send Result To Accounts"], [STOPPED]])
        # Accounts told: the email's Gmail labels and the trial copy come next, then the loop.
        self.assertEqual(self.connections("Check Notice Sent")[0], ["Plan Gmail Labels"])

    def test_one_email_can_be_run_again_by_hand(self) -> None:
        self.assertEqual(self.nodes["Run Again For One Email"]["type"], "n8n-nodes-base.manualTrigger")
        self.assertEqual(self.connections("Run Again For One Email"), [["Email To Run Again"]])
        self.assertEqual(self.connections("Email To Run Again"), [["Supplier Settings"]])
        values = {a["name"]: a["value"] for a in self.nodes["Email To Run Again"]["parameters"]["assignments"]["assignments"]}
        self.assertEqual(values, {"id": "REPLACE_WITH_GMAIL_MESSAGE_ID", "threadId": "REPLACE_WITH_GMAIL_THREAD_ID"})
        self.assertIs(self.nodes["Supplier Settings"]["parameters"]["includeOtherFields"], True)

    def test_accounts_notice_request_is_closed(self) -> None:
        params = self.nodes["Send Result To Accounts"]["parameters"]
        self.assertEqual(params["workflowInputs"]["value"],
                         {"kind": "={{ $json.kind }}", "ref": "={{ $json.ref }}", "short": "={{ $json.short }}",
                          "lines": "={{ $json.lines }}"})
        self.assertEqual([s["id"] for s in params["workflowInputs"]["schema"]], ["kind", "ref", "short", "lines"])
        self.assertIs(params["options"]["waitForSubWorkflow"], True)

    def test_canvas_documents_purpose_and_required_settings(self) -> None:
        overview = self.nodes["Overview"]["parameters"]["content"]
        self.assertIn("## Required manual configuration:", overview)
        for word in ("Supplier Settings", "XB Accounts Notice Email", "XB Ops Alert Email", "CONSIGN-INV",
                     "MATCH, MISMATCH or CANNOT_CHECK", "Never:", "gmail_label", "review_label", "trial_copy",
                     "INTAKE_TRIAL", "Send Trial Copy", "price_list_file_id", "price_source"):
            self.assertIn(word, overview)

    def test_docs_and_ci_cover_the_export(self) -> None:
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### consignment_invoice_check.workflow.json", readme)
        self.assertIn("consignment_invoice_check", ROOT_README.read_text(encoding="utf-8"))
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for word in ("When it stops", "B-H0", "B-H1", "B-L1", "B-L5", "CONSIGN_MATCH", "CONSIGN_REVIEW", "NOTICE_DUPLICATE", "CONSIGN-INV",
                     "Run Again For One Email", "Email To Run Again", "## After filing", "gmail_label",
                     "Automation/Needs review", "trial_copy", "INTAKE_TRIAL", "run_failed:gmail_label_failed",
                     "run_failed:trial_copy_failed", "Label And Archive Email", "## Prices from the price list",
                     "price_source", "price_list_file_id", "consign_price_list_invalid", "consign_price_list_read_failed",
                     "consign_no_result", "run_failed:several_causes", "REPORT_DATE_UNKNOWN", "MONTH_HAS_HELD_BILL"):
            self.assertIn(word, runbook)
        ci = CI.read_text(encoding="utf-8")
        for path in ("n8n-workflows/consignment_invoice_check.workflow.json",
                     "tests/test_consignment_invoice_check_workflow.py", "docs/consignment_invoice_check.md",
                     "n8n-workflows/ops_alert_email.workflow.json", "n8n-workflows/README.md",
                     "n8n-workflows/accounts_notice_email.workflow.json", "tests/test_intake_after_filing_chain.py",
                     "tests/test_consignment_whole_runs.py", "tests/intake_whole_run.js",
                     "n8n-workflows/scripts/validate-n8n-workflows.cjs", "n8n-workflow-policy.json",
                     ".github/workflows/consignment-invoice-check-tests.yml"):
            self.assertIn(f'- "{path}"', ci)
        self.assertIn("python -m unittest tests.test_consignment_invoice_check_workflow tests.test_intake_after_filing_chain "
                      "tests.test_consignment_whole_runs", ci)


class PairingTests(unittest.TestCase):
    def test_supplier_reply_with_invoice_is_paired_with_the_report(self) -> None:
        (item,) = ok(pair(thread(report_message(), invoice_message())))
        d = item["json"]
        self.assertEqual(d["route"], "CHECK")
        self.assertEqual((d["supplier"], d["month"], d["month_label"]), (SUPPLIER, "2026-10", "Oct 2026"))
        self.assertEqual(d["invoice"]["message_id"], INVOICE_ID)
        self.assertEqual(d["invoice"]["filename"], "INV-0042.pdf")
        self.assertEqual(d["report"]["message_id"], REPORT_ID)
        self.assertEqual(d["report"]["date_sgt"], "2026-11-03")
        self.assertIs(d["sender_proven"], True)
        self.assertEqual((d["problems"], d["notes"]), ([], []))
        self.assertEqual(d["folder_id"], FOLDER)
        self.assertEqual(d["rfc822_id"], INVOICE_ID + ".synthetic@mail.example.com")

    def test_report_email_itself_and_replies_without_pdf_are_ignored(self) -> None:
        (item,) = ok(pair(thread(report_message()), trigger_id=REPORT_ID))
        self.assertEqual(item["json"]["route"], "IGNORE")
        reply = invoice_message(attachments=(LOGO,))
        (item,) = ok(pair(thread(report_message(), reply)))
        self.assertEqual((item["json"]["route"], item["json"]["ignore_reason"]), ("IGNORE", "NO_INVOICE_PDF"))
        other = invoice_message(subject="RE: Another Supplier Sales Report Oct 2026")
        (item,) = ok(pair(thread(report_message(), other)))
        self.assertEqual(item["json"]["ignore_reason"], "SUPPLIER_NOT_LISTED")

    def test_unsafe_invoice_emails_get_a_note_only(self) -> None:
        cases = {
            "SENDER_NOT_LISTED": invoice_message(sender="Someone <billing@elsewhere.example.com>"),
            "SENDER_FAILED_CHECK": invoice_message(auth_header=auth("consignor.example.com", "fail")),
            "SEVERAL_INVOICE_PDFS": invoice_message(attachments=(PDF, ("INV-0043.pdf", "application/pdf", 2048))),
            "INVOICE_PDF_SIZE": invoice_message(attachments=(("INV-0042.pdf", "application/pdf", 500),)),
        }
        for problem, reply in cases.items():
            (item,) = ok(pair(thread(report_message(), reply)))
            self.assertEqual(item["json"]["route"], "NOTE_ONLY", problem)
            self.assertIn(problem, item["json"]["problems"], problem)
            self.assertIsNone(item["json"]["invoice"], problem)

    def test_untrusted_sender_counts_only_in_a_thread_with_our_report(self) -> None:
        for problem, reply in (("SENDER_NOT_LISTED", invoice_message(sender="Someone <billing@elsewhere.example.com>")),
                               ("SENDER_FAILED_CHECK", invoice_message(auth_header=auth("consignor.example.com", "fail")))):
            (item,) = ok(pair(thread(reply)))
            self.assertEqual((item["json"]["route"], item["json"]["ignore_reason"]), ("IGNORE", "UNTRUSTED_SENDER_NO_REPORT"), problem)
            forged = report_message(auth_header=auth("example.com", "fail"))
            (item,) = ok(pair(thread(forged, reply)))
            self.assertEqual(item["json"]["route"], "IGNORE", problem)
        (item,) = ok(pair(thread(invoice_message())))
        self.assertEqual(item["json"]["route"], "CHECK")
        self.assertIn("NO_REPORT_IN_THREAD", item["json"]["problems"])

    def test_unproven_supplier_domain_is_checked_with_a_note(self) -> None:
        reply = invoice_message(auth_header="mx.google.com;\r\n       spf=pass smtp.mailfrom=consignor.example.com")
        (item,) = ok(pair(thread(report_message(), reply)))
        self.assertEqual(item["json"]["route"], "CHECK")
        self.assertIs(item["json"]["sender_proven"], False)
        self.assertEqual(item["json"]["notes"], ["SENDER_NOT_PROVEN"])
        # A second, lower Authentication-Results header never proves the sender.
        spoof = invoice_message(auth_header="relay.example.com; dmarc=pass header.from=consignor.example.com")
        (item,) = ok(pair(thread(report_message(), spoof)))
        self.assertIs(item["json"]["sender_proven"], False)

    def test_report_must_be_ours_and_xlsx(self) -> None:
        (item,) = ok(pair(thread(invoice_message())))
        self.assertEqual(item["json"]["problems"], ["NO_REPORT_IN_THREAD"])
        self.assertEqual(item["json"]["route"], "CHECK")
        unproven = report_message(auth_header=auth(INTERNAL, "fail"))
        (item,) = ok(pair(thread(unproven, invoice_message())))
        self.assertEqual(item["json"]["problems"], ["NO_REPORT_IN_THREAD"])
        csv = report_message(attachments=(("sales.csv", "text/csv", 400),))
        (item,) = ok(pair(thread(csv, invoice_message())))
        self.assertEqual(item["json"]["problems"], ["REPORT_NOT_XLSX"])
        two = report_message(attachments=(XLSX, ("other.xlsx", XLSX[1], 900)))
        (item,) = ok(pair(thread(two, invoice_message())))
        self.assertEqual(item["json"]["problems"], ["SEVERAL_REPORT_FILES"])

    def test_forward_by_a_listed_colleague_is_accepted_and_marked(self) -> None:
        body = ("FYI\n\n---------- Forwarded message ---------\n"
                f"From: Consignor Accounts <{SUPPLIER_ADDR}>\nDate: Thu, 5 Nov 2026 at 11:00\n"
                f"Subject: RE: {SUBJECT}\nTo: Shop Reports <{REPORTER}>\n\n" + QUOTED % "Tue, 3 Nov 2026 at 10:00")
        forward = message(INVOICE_ID, INVOICE_MS, f"Buyer <{FORWARDER}>", "Fwd: RE: " + SUBJECT,
                          attachments=(PDF, XLSX), plain=body)
        (item,) = ok(pair(thread(forward)))
        d = item["json"]
        self.assertEqual(d["route"], "CHECK")
        self.assertIs(d["from_forward"], True)
        self.assertEqual(d["notes"], ["FROM_FORWARD", "REPORT_FROM_FORWARD"])
        self.assertEqual((d["report"]["message_id"], d["problems"]), (INVOICE_ID, []))
        # Not a listed forwarder, or the quoted sender is not the supplier: ignored.
        stranger = message(INVOICE_ID, INVOICE_MS, f"Clerk <clerk@{INTERNAL}>", "Fwd: RE: " + SUBJECT,
                           attachments=(PDF,), plain=body)
        (item,) = ok(pair(thread(stranger)))
        self.assertEqual(item["json"]["route"], "IGNORE")
        fake = message(INVOICE_ID, INVOICE_MS, f"Buyer <{FORWARDER}>", "Fwd: RE: " + SUBJECT, attachments=(PDF,),
                       plain=body.replace(SUPPLIER_ADDR, "someone@elsewhere.example.com"))
        (item,) = ok(pair(thread(fake)))
        self.assertEqual(item["json"]["ignore_reason"], "FORWARD_NOT_FROM_SUPPLIER")
        unproven = message(INVOICE_ID, INVOICE_MS, f"Buyer <{FORWARDER}>", "Fwd: RE: " + SUBJECT,
                           attachments=(PDF, XLSX), plain=body, auth_header=auth(INTERNAL, "fail"))
        (item,) = ok(pair(thread(unproven)))
        self.assertEqual((item["json"]["route"], item["json"]["problems"]), ("NOTE_ONLY", ["FORWARD_NOT_PROVEN"]))

    def forwarded(self, body: str, *earlier: dict, **kw) -> dict:
        """What is read from a colleague's forward that holds the invoice and the sales report, sent on 5 Nov."""
        head = (f"---------- Forwarded message ---------\nFrom: Consignor Accounts <{SUPPLIER_ADDR}>\n"
                f"Date: Thu, 5 Nov 2026 at 09:00\nSubject: RE: {SUBJECT}\nTo: Shop Reports <{REPORTER}>\n\nHere it is.\n\n")
        forward = message(INVOICE_ID, INVOICE_MS, f"Buyer <{FORWARDER}>", "Fwd: RE: " + SUBJECT, attachments=(PDF, XLSX),
                          plain=head + body, **kw)
        (item,) = ok(pair(thread(*earlier, forward)))
        return item["json"]

    def test_a_forwarded_report_counts_from_the_day_it_was_first_sent(self) -> None:
        """#197 row 51: the forward's own day (5 Nov) says nothing about the month being over."""
        outlook = "From: Shop Reports <%s>\nSent: %%s\nTo: Consignor Accounts\nSubject: %s\n\nPlease invoice.\n" % (REPORTER, SUBJECT)
        early, fine, unknown = ["REPORT_MONTH_OPEN"], [], ["REPORT_DATE_UNKNOWN"]
        for name, body, problems, day in (
                ("Gmail, open month", QUOTED % "Wed, 28 Oct 2026 at 10:00", early, "2026-10-28"),
                ("Gmail, month first", QUOTED % "Wed, Oct 28, 2026 at 10:00 AM", early, "2026-10-28"),
                ("Gmail, line broken", "> " + (QUOTED % "Wed, 28 Oct 2026 at 10:00").replace("Shop Reports ", "Shop Reports\n> "),
                 early, "2026-10-28"),
                ("Outlook, open month", outlook % "Wednesday, 28 October 2026 10:00 AM", early, "2026-10-28"),
                ("Outlook, month over", outlook % "Tuesday, November 3, 2026 10:00 AM", fine, "2026-11-03"),
                ("sent twice", outlook % "3 November 2026 10:00" + "\n" + outlook % "28 October 2026 10:00", early, "2026-10-28"),
                ("day in numbers only", outlook % "03/11/2026 10:00", unknown, ""),
                ("one of two in numbers only", outlook % "3 November 2026" + "\n" + outlook % "10/12/2026", unknown, ""),
                ("no trace of our email", "", unknown, ""),
                ("only the supplier's own email", (QUOTED % "Tue, 3 Nov 2026 at 10:00").replace(REPORTER, SUPPLIER_ADDR), unknown, ""),
                ("our email about another month", (outlook % "3 November 2026").replace("Oct 2026", "Sep 2026"), unknown, ""),
                ("a day after the forward", outlook % "6 November 2026 10:00", unknown, "")):
            with self.subTest(name):
                d = self.forwarded(body)
                self.assertEqual((d["problems"], d["report"]["date_sgt"], d["route"]), (problems, day, "CHECK"))
        # Our own report email in the same thread says it too, and the earliest day counts.
        for when, problems in ((REPORT_MS, []), (REPORT_MS - 10 * DAY_MS, early)):
            self.assertEqual(self.forwarded("", report_message(when_ms=when))["problems"], problems)
        self.assertEqual(self.forwarded(outlook % "3 November 2026", report_message(when_ms=REPORT_MS - 10 * DAY_MS))["problems"], early)

    def test_a_forwarded_report_of_an_open_month_is_never_a_match(self) -> None:
        for day, result, reasons in (("Wed, 28 Oct 2026 at 10:00", "CANNOT_CHECK", ["REPORT_MONTH_OPEN"]),
                                     ("28/10/2026 10:00", "CANNOT_CHECK", ["REPORT_DATE_UNKNOWN"]),
                                     ("Tue, 3 Nov 2026 at 10:00", "MATCH", [])):
            check = check_through(self.forwarded(QUOTED % day), invoice_text(), report_rows())
            self.assertEqual((check["json"]["result"], check["json"]["reasons"]), (result, reasons), day)
            items = ok(decide(check))
            FilingTests.assert_notice_limits(self, items[0]["json"]["summary"]["notice"])
            if "REPORT_DATE_UNKNOWN" in reasons:
                self.assertIn("does not show on which day our sales report was first emailed", note_text(items[-1]))
                self.assertIn("emailed on a day the forward does not show", note_text(items[-1]))
        # The invoice may not be older than that day either, as for a report in our own email.
        check = check_through(self.forwarded(QUOTED % "Tue, 3 Nov 2026 at 10:00"), invoice_text(date="2 Nov 2026"), report_rows())
        self.assertEqual((check["json"]["result"], check["json"]["reasons"]), ("MISMATCH", ["INVOICE_BEFORE_REPORT"]))

    def report_problems(self, name: str, config: dict | None = None, **report) -> list[str]:
        (item,) = ok(pair(thread(report_message(attachments=(report_named(name),), **report), invoice_message()), config))
        self.assertEqual(item["json"]["route"], "CHECK")
        self.assertEqual(item["json"]["report"]["filename"], name)  # the check note still names the file
        return item["json"]["problems"]

    def test_the_report_file_must_name_this_vendor_and_month(self) -> None:
        cases = {
            # As the Hub's Consignment page names it: the vendor must be exactly ours.
            f"{SUPPLIER} Sales Report Oct 2026.xlsx": [],
            "EXAMPLE CONSIGNOR sales report October 2026.XLSX": [],
            f"{SUPPLIER} Sales Report Oct 2026 (1).xlsx": [],
            "Example_Consignor_Sales_Report_Oct_2026.xlsx": [],
            f"{SUPPLIER} Sales Report Sep 2026.xlsx": ["REPORT_OTHER_MONTH"],
            f"{SUPPLIER} Sales Report Oct 2025.xlsx": ["REPORT_OTHER_MONTH"],
            "Another Vendor Sales Report Oct 2026.xlsx": ["REPORT_OTHER_VENDOR"],
            "Example Sales Report Oct 2026.xlsx": ["REPORT_OTHER_VENDOR"],
            f"{SUPPLIER} Trading Sales Report Oct 2026.xlsx": ["REPORT_OTHER_VENDOR"],
            # Named by hand: only our name for the vendor, and one month.
            XLSX[0]: [],
            "Oct 2026 Example Consignor.xlsx": [],
            "Consignor sales Sep 2026.xlsx": ["REPORT_OTHER_MONTH"],
            "Another Vendor sales Oct 2026.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
            "Consignor Trading sales Oct 2026.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
            "Consignor sales.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
            "Consignor sales Oct.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
            "Consignor sales Sep 2026 Oct 2026.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
            "Consignor sales Sep-Oct 2026.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
            "Consignor sales 2026-09 Oct 2026.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
            "Sales Oct 2026.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
            "report.xlsx": ["REPORT_FILE_NAME_UNKNOWN"],
        }
        reports = [thread(report_message(attachments=(report_named(name),)), invoice_message()) for name in cases]
        for config in (settings(), list_settings()):  # with a cost column, and with the price list
            refs = {"Supplier Settings": [j(config)], LOOP: [j({"id": INVOICE_ID, "threadId": REPORT_ID})]}
            results = run_cases([{"node": "Read And Pair Thread", "input": [j(answer)], "refs": refs} for answer in reports])
            for (name, problems), result in zip(cases.items(), results):
                (item,) = ok(result)
                self.assertEqual((item["json"]["route"], item["json"]["problems"]), ("CHECK", problems), name)

    def test_the_vendor_name_in_the_file_can_differ_from_the_subject(self) -> None:
        """The Hub writes the vendor's full AutoCount name; the email subject may use a short one."""
        full = "EXAMPLE CONSIGNOR / TRADING (S) PTE LTD"
        config = list_settings(supplier=list_supplier(report_vendor=full))
        self.assertEqual(self.report_problems("EXAMPLE CONSIGNOR TRADING (S) PTE LTD Sales Report Oct 2026.xlsx", config), [])
        self.assertEqual(self.report_problems(f"{SUPPLIER} Sales Report Oct 2026.xlsx", config), ["REPORT_OTHER_VENDOR"])
        for value in ("", "  ", 5, None, "x" * 101, "a\nb", "??"):
            result = pair(thread(report_message(), invoice_message()), list_settings(supplier=list_supplier(report_vendor=value)))
            self.assertIn("CONSIGN_SETTINGS_INVALID: suppliers[0].report_vendor", result.get("error", ""), value)

    def test_a_file_name_that_fits_two_suppliers_is_unknown(self) -> None:
        other = json.loads(list_settings()["suppliers"])[0]
        other.update(name="Example Other", sender_addresses=["accounts@other.example.com"], gmail_label="Automation/Example Other")
        for config in (settings(), list_settings()):
            both = dict(config, suppliers=json.dumps(json.loads(config["suppliers"]) + [other]), price_list_file_id=list_settings()["price_list_file_id"])
            self.assertEqual(self.report_problems("Example sales Oct 2026.xlsx", config), [])  # nobody else it can be
            self.assertEqual(self.report_problems("Example sales Oct 2026.xlsx", both), ["REPORT_FILE_NAME_UNKNOWN"])
            self.assertEqual(self.report_problems(XLSX[0], both), [])
            self.assertEqual(self.report_problems(f"{SUPPLIER} Sales Report Oct 2026.xlsx", both), [])

    def test_a_report_of_an_open_month_is_not_checked(self) -> None:
        name = f"{SUPPLIER} Sales Report Oct 2026.xlsx"
        first = 1793462400000  # 2026-11-01 00:00 SGT
        self.assertEqual(self.report_problems(name, when_ms=first), [])
        self.assertEqual(self.report_problems(name, when_ms=first - 1000), ["REPORT_MONTH_OPEN"])
        december = SUBJECT.replace("Oct", "Dec")
        for when, problems in ((1798732800000, []), (1798732799000, ["REPORT_MONTH_OPEN"])):  # 2027-01-01 00:00 SGT
            answer = thread(report_message(subject=december, when_ms=when, attachments=(report_named(december + ".xlsx"),)),
                            invoice_message(subject="RE: " + december, when_ms=when + DAY_MS))
            self.assertEqual(ok(pair(answer))[0]["json"]["problems"], problems, when)

    def test_a_word_in_another_script_makes_the_file_name_unknown(self) -> None:
        for name in ("Consignor \u4e5d\u6708 sales Oct 2026.xlsx", "Consignor sales Oct 2026 \u4e5d\u6708.xlsx"):  # "September"
            self.assertEqual(self.report_problems(name), ["REPORT_FILE_NAME_UNKNOWN"], ascii(name))

    def corrected(self, check, days: int, first: dict, **reply) -> dict:
        """The right file goes out some days after the invoice date, in the same thread, and the supplier replies to it."""
        hour = DAY_MS // 24
        right = report_message(message_id="a1b2c3d4e5f60003", when_ms=INVOICE_MS + days * DAY_MS + hour,
                               attachments=(report_named(f"{SUPPLIER} Sales Report Oct 2026.xlsx"),))
        return check(answer=thread(first, right, invoice_message(when_ms=INVOICE_MS + days * DAY_MS + 2 * hour)), **reply)

    def test_a_corrected_report_file_gives_the_match(self) -> None:
        """The runbook's correction of a report file. The invoice keeps its date, which is before the second email."""
        wrong = report_message(attachments=(report_named("Oct sales.xlsx"),))
        for check in (checked, list_checked):
            first = check(answer=thread(wrong, invoice_message()))
            self.assertEqual(first["json"]["result"], "CANNOT_CHECK")
            for days in (0, 1, 3):
                with self.subTest(check=check.__name__, days_after_the_invoice_date=days):
                    (note,) = ok(decide(self.corrected(check, days, wrong), as_filed(ok(decide(first)))))
                    self.assertEqual(note["json"]["summary"]["result"], "MATCH", note_text(note))
                    self.assertIn(f"Sales report: emailed 2026-11-0{5 + days} (first sent 2026-11-03), file ", note_text(note))

    def test_only_a_report_sent_after_the_month_counts_for_the_invoice_date(self) -> None:
        name = f"{SUPPLIER} Sales Report Oct 2026.xlsx"
        early = report_message(when_ms=REPORT_MS - 10 * DAY_MS, attachments=(report_named(name),))  # the month was still open
        no_file = report_message(attachments=())
        for why, first in (("sent before the month ended", early), ("no report in that email", no_file)):
            c = self.corrected(checked, 3, first)["json"]
            self.assertEqual((c["result"], c["reasons"]), ("MISMATCH", ["INVOICE_BEFORE_REPORT"]), why)
        # Older than every report.
        c = self.corrected(checked, 3, report_message(), text=invoice_text(date="2 Nov 2026"))["json"]
        self.assertEqual((c["result"], c["reasons"]), ("MISMATCH", ["INVOICE_BEFORE_REPORT"]))

    def test_a_wrong_report_file_is_never_a_match(self) -> None:
        for check in (checked, list_checked):
            for name, when, reason, words in (
                    (f"{SUPPLIER} Sales Report Sep 2026.xlsx", REPORT_MS, "REPORT_OTHER_MONTH", "named for another month"),
                    ("Another Vendor Sales Report Oct 2026.xlsx", REPORT_MS, "REPORT_OTHER_VENDOR", "named for another vendor"),
                    ("report.xlsx", REPORT_MS, "REPORT_FILE_NAME_UNKNOWN", "does not say clearly"),
                    (XLSX[0], REPORT_MS - 10 * DAY_MS, "REPORT_MONTH_OPEN", "before its month was over")):
                c = check(answer=thread(report_message(attachments=(report_named(name),), when_ms=when), invoice_message()))
                self.assertEqual((c["json"]["result"], c["json"]["reasons"]), ("CANNOT_CHECK", [reason]), name)
                pdf, note = ok(decide(c))
                self.assertIn(words, note_text(note))
                FilingTests.assert_notice_limits(self, pdf["json"]["summary"]["notice"])

    def test_placeholder_or_bad_settings_stop_the_run(self) -> None:
        placeholders = {"suppliers": "REPLACE_WITH_SUPPLIER_TABLE_PLACEHOLDER", "internal_domain": "REPLACE_WITH_INTERNAL_DOMAIN",
                        "forwarder_addresses": "REPLACE_WITH_FORWARDER_ADDRESSES_PLACEHOLDER", "gst_rate": "0.09"}
        bad = [placeholders, settings(suppliers="REPLACE_WITH_SUPPLIER_TABLE_PLACEHOLDER"),
               settings(forwarder_addresses="REPLACE_WITH_FORWARDER_ADDRESSES_PLACEHOLDER"),
               settings(forwarder_addresses="buyer@elsewhere.example.com"),
               settings(suppliers=json.dumps([supplier_row(drive_folder_id="REPLACE_WITH_FOLDER_ID")])),
               settings(suppliers=json.dumps([supplier_row(sender_addresses=[REPORTER])])),
               settings(suppliers=json.dumps([supplier_row(gst_registered="no")])),
               settings(suppliers=json.dumps([supplier_row(invoice_layout="other")])),
               settings(suppliers=json.dumps([supplier_row(report_columns={"code": ["Item Code"]})])),
               settings(suppliers=json.dumps([supplier_row(), supplier_row()])),
               settings(gst_rate="9")]
        for config in bad:
            result = pair(thread(report_message(), invoice_message()), config)
            self.assertFalse(result["ok"], config)
            self.assertTrue(result["error"].startswith("CONSIGN_SETTINGS_INVALID"), result)
        self.assertTrue(pair(thread(report_message(), invoice_message()), settings(forwarder_addresses=""))["ok"])

    def test_unreadable_thread_stops_the_run(self) -> None:
        for answer in ({"statusCode": 404, "body": {}}, {"statusCode": 200, "body": {"messages": "x"}},
                       thread(report_message())):
            result = pair(answer)
            self.assertFalse(result["ok"])
            self.assertTrue(result["error"].startswith("CONSIGN_GMAIL_READ_FAILED"), result)


class CheckTests(unittest.TestCase):
    def test_exact_match(self) -> None:
        c = checked()["json"]
        self.assertEqual(c["result"], "MATCH", c)
        self.assertEqual(c["reasons"], [])
        self.assertIs(c["total_only"], False)
        self.assertEqual(c["invoice"]["number"], "INV-0042")
        self.assertEqual((c["invoice"]["date"], c["invoice"]["due"]), ("2026-11-05", "2026-11-12"))
        self.assertEqual((c["invoice"]["subtotal_cents"], c["report_total_cents"]), (31850, 31850))
        self.assertEqual(c["invoice"]["line_count"], 3)
        self.assertEqual(c["consign_key"], SUPPLIER + "-INV-0042")
        # This invoice's own files, and every check note of the same month.
        self.assertEqual(c["drive_query"], f"'{FOLDER}' in parents and (properties has {{ key='consignKey' and "
                                           f"value='{SUPPLIER}-INV-0042' }} or (properties has {{ key='consignMonth' and "
                                           "value='2026-10' } and properties has { key='consignKind' and value='CHECK' }))"
                                           " and trashed = false")

    def test_one_quantity_off_lists_the_line(self) -> None:
        changed = [LINES[0], (LINES[1][0], LINES[1][1], 4, LINES[1][3]), LINES[2]]
        c = checked(rows=report_rows(changed))["json"]
        self.assertEqual(c["result"], "MISMATCH")
        self.assertEqual(c["reasons"], ["QTY_DIFFERS", "TOTAL_DIFFERS"])
        self.assertEqual(c["diffs"], [{"item": "XB-STOVE-01", "problem": "QTY_DIFFERS", "report_qty": 4,
                                       "report_unit_cents": 2550, "invoice_qty": 3, "invoice_unit_cents": 2550}])

    def test_quarter_lower_unit_cost_on_two_lines(self) -> None:
        lower = [(LINES[0][0], LINES[0][1], 2, 75.00), (LINES[1][0], LINES[1][1], 3, 19.13), LINES[2]]
        c = checked(text=invoice_text(lower))["json"]
        self.assertEqual(c["result"], "MISMATCH")
        self.assertEqual(c["reasons"], ["UNIT_COST_DIFFERS", "TOTAL_DIFFERS"])
        self.assertEqual([(d["item"], d["problem"]) for d in c["diffs"]],
                         [("XB-STOVE-01", "UNIT_COST_DIFFERS"), ("XB-TENT-2P-001", "UNIT_COST_DIFFERS")])

    def test_total_tolerance_is_five_cents(self) -> None:
        # The report's unit cost is 1 cent higher (within the S$0.01 unit tolerance) on 4 or 6 mugs.
        for qty, expected in ((4, "MATCH"), (6, "MISMATCH")):
            lines = [LINES[0], LINES[1], ("XB-MUG-300", "Example Mug", qty, 4.20)]
            report = [LINES[0], LINES[1], ("XB-MUG-300", "Example Mug", qty, 4.21)]
            c = checked(text=invoice_text(lines), rows=report_rows(report))["json"]
            self.assertEqual(c["result"], expected, qty)
            self.assertEqual(c["reasons"], [] if expected == "MATCH" else ["TOTAL_DIFFERS"], qty)

    def test_gst_on_a_non_registered_supplier(self) -> None:
        c = checked(text=invoice_text(gst=28.67))["json"]
        self.assertEqual((c["result"], c["reasons"]), ("MISMATCH", ["GST_NOT_EXPECTED"]))

    def test_registered_supplier_gst_rules(self) -> None:
        registered = settings(suppliers=json.dumps([supplier_row(gst_registered=True)]))
        decision = ok(pair(thread(report_message(), invoice_message()), registered))[0]["json"]
        good = check_through(decision, invoice_text(gst=28.67), report_rows())["json"]
        self.assertEqual(good["result"], "MATCH", good)
        missing = check_through(decision, invoice_text(), report_rows())["json"]
        self.assertEqual(missing["reasons"], ["GST_MISSING"])
        wrong = check_through(decision, invoice_text(gst=30.00), report_rows())["json"]
        self.assertEqual(wrong["reasons"], ["GST_WRONG"])

    def test_invoice_dated_before_the_report(self) -> None:
        c = checked(text=invoice_text(date="1 Nov 2026"))["json"]
        self.assertEqual((c["result"], c["reasons"]), ("MISMATCH", ["INVOICE_BEFORE_REPORT"]))

    def test_unreadable_lines_fall_back_to_totals(self) -> None:
        amounts = [200.00, 80.00, 42.00]  # the stove line's arithmetic does not add up
        c = checked(text=invoice_text(amounts=amounts))["json"]
        self.assertIs(c["total_only"], True)
        self.assertIn("LINES_NOT_READ", c["notes"])
        self.assertEqual((c["result"], c["reasons"]), ("MISMATCH", ["TOTAL_DIFFERS"]))

    def test_scanned_or_locked_pdf_cannot_be_checked(self) -> None:
        self.assertEqual(checked(text="   \n ")["json"]["reasons"], ["INVOICE_NO_TEXT"])
        locked = checked(extract_error=True)["json"]
        self.assertEqual((locked["result"], locked["reasons"]), ("CANNOT_CHECK", ["INVOICE_UNREADABLE"]))
        self.assertIs(locked["invoice_ok"], True)  # the PDF itself is still filed

    def test_other_layouts_and_currencies_cannot_be_checked(self) -> None:
        self.assertEqual(checked(text="Invoice\nSome other layout\n" * 5)["json"]["reasons"], ["INVOICE_LAYOUT_UNKNOWN"])
        usd = invoice_text().replace("Amount SGD", "Amount USD").replace("TOTAL SGD", "TOTAL USD")
        self.assertEqual(checked(text=usd)["json"]["reasons"], ["NOT_SGD"])
        two_numbers = invoice_text().replace("Invoice Number INV-0042", "Invoice Number INV-0099")
        self.assertEqual(checked(text=two_numbers)["json"]["reasons"], ["INVOICE_NUMBER_NOT_FOUND"])

    def test_no_report_in_thread_cannot_be_checked(self) -> None:
        c = checked(answer=thread(invoice_message()))["json"]
        self.assertEqual((c["result"], c["reasons"]), ("CANNOT_CHECK", ["NO_REPORT_IN_THREAD"]))
        self.assertIs(c["invoice_ok"], True)

    def test_report_problems_cannot_be_checked(self) -> None:
        renamed = [{"SKU": r["Item Code"], "Sold": r["Qty Sold"], "Cost": r["Unit Cost"]} for r in report_rows()]
        c = checked(rows=renamed)["json"]
        self.assertEqual(c["reasons"], ["REPORT_COLUMNS_NOT_FOUND"])
        self.assertEqual(c["report_headers"], ["SKU", "Sold", "Cost"])
        self.assertEqual(checked(rows=[])["json"]["reasons"], ["REPORT_EMPTY"])
        text_cost = report_rows()
        text_cost[0]["Unit Cost"] = "see note"
        self.assertEqual(checked(rows=text_cost)["json"]["reasons"], ["REPORT_UNREADABLE"])

    def test_items_match_by_description_when_codes_differ(self) -> None:
        rows = [{"Item Code": "R" + str(i) + "00", "Description": d, "Qty Sold": q, "Unit Cost": u}
                for i, (_, d, q, u) in enumerate(LINES)]
        c = checked(rows=rows)["json"]
        self.assertEqual(c["result"], "MATCH", c)
        self.assertIn("MATCHED_BY_DESCRIPTION", c["notes"])

    def test_not_a_pdf_is_noted(self) -> None:
        c = checked(pdf=b"<html>" + b"x" * 2000)["json"]
        self.assertEqual((c["result"], c["reasons"]), ("CANNOT_CHECK", ["INVOICE_NOT_A_PDF"]))
        self.assertIs(c["invoice_ok"], False)
        self.assertNotIn("binary", checked(pdf=b"<html>" + b"x" * 2000))

    def test_failed_downloads_stop_the_run(self) -> None:
        decision = ok(pair(thread(report_message(), invoice_message())))[0]
        result = run("Invoice To File", [j({"statusCode": 403, "body": {}})], {"Read And Pair Thread": [decision]})
        self.assertTrue(result["error"].startswith("CONSIGN_GMAIL_ATTACHMENT_FAILED"), result)
        result = run("Report To File", [j({"statusCode": 500})], {"Collect Invoice Text": [decision]})
        self.assertTrue(result["error"].startswith("CONSIGN_GMAIL_ATTACHMENT_FAILED"), result)

    def test_note_only_emails_are_checked_as_cannot_check(self) -> None:
        reply = invoice_message(sender="Someone <billing@elsewhere.example.com>")
        c = checked(answer=thread(report_message(), reply))
        self.assertNotIn("binary", c)
        self.assertEqual((c["json"]["result"], c["json"]["reasons"]), ("CANNOT_CHECK", ["SENDER_NOT_LISTED"]))
        self.assertEqual(c["json"]["consign_key"], SUPPLIER + "-gmail-" + INVOICE_ID)


class FilingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.match = checked()
        cls.sha = hashlib.sha256(PDF_BYTES).hexdigest()
        cls.key = SUPPLIER + "-INV-0042"

    def test_new_invoice_files_pdf_and_note(self) -> None:
        items = ok(decide(self.match))
        self.assertEqual([i["json"]["kind"] for i in items], ["INVOICE", "CHECK"])
        pdf, note = items
        self.assertEqual(pdf["json"]["upload"]["name"], f"Oct 2026 - {SUPPLIER} - Invoice INV-0042.pdf")
        self.assertEqual(note["json"]["upload"]["name"], f"Oct 2026 - {SUPPLIER} - Invoice INV-0042 - MATCH.txt")
        self.assertEqual(pdf["json"]["upload"]["sha256"], self.sha)
        self.assertEqual(pdf["binary"]["file"]["data"], base64.b64encode(PDF_BYTES).decode("ascii"))
        self.assertEqual(pdf["json"]["upload"]["properties"], {
            "consignKey": self.key, "consignKind": "INVOICE", "consignResult": "MATCH", "consignSha256": self.sha,
            "consignGmailId": INVOICE_ID, "consignMonth": "2026-10", "consignCopy": "1",
            "consignRef": "consign:Example_Consignor-INV-0042"})
        text = note_text(note)
        self.assertIn("Consignment invoice check: MATCH", text)
        self.assertIn("Invoice subtotal: 318.50", text)
        self.assertIn("rfc822msgid:" + INVOICE_ID + ".synthetic@mail.example.com", text)
        notice = pdf["json"]["summary"]["notice"]
        self.assertEqual(notice["kind"], "CONSIGN_MATCH")
        self.assertEqual(notice["ref"], "consign:Example_Consignor-INV-0042")
        self.assertEqual(notice["short"], f"{SUPPLIER} Oct 2026 invoice ...042: MATCH")
        self.assertEqual(notice["lines"][:3], [
            "Consignment invoice check: MATCH", f"Supplier: {SUPPLIER}. Sales month: Oct 2026.",
            "Invoice number: INV-0042. Invoice date: 2026-11-05. Due date: 2026-11-12."])

    def test_note_checksum_matches_sha256(self) -> None:
        note = ok(decide(self.match))[1]
        data = base64.b64decode(note["binary"]["file"]["data"])
        self.assertEqual(note["json"]["upload"]["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(note["json"]["upload"]["size"], len(data))

    def test_same_invoice_twice_gives_one_file_and_one_email(self) -> None:
        ref = "consign:Example_Consignor-INV-0042"
        answer = drive(stored("INVOICE", self.key, self.sha, ref=ref), stored("CHECK", self.key, self.sha, ref=ref))
        (again,) = ok(decide(self.match, answer))
        # Nothing is stored; the notice is asked for again with the stored ref, and the notice service holds it.
        self.assertEqual((again["json"]["store"], again["json"]["skip_reason"]), (False, "ALREADY_FILED"))
        self.assertNotIn("binary", again)
        self.assertEqual((again["json"]["kind"], again["json"]["ref"]), ("CONSIGN_MATCH", ref))
        self.assertEqual(again["json"]["lines"][-2:], ["Check note: https://drive.google.com/file/d/FILE_CHECK1/view",
                                                       "Invoice PDF: https://drive.google.com/file/d/FILE_INVOICE1/view"])
        self.assert_notice_limits(again["json"])
        self.assertEqual(ok(run("Check Notice Sent", [j({"outcome": "held", "reason": "NOTICE_DUPLICATE"})]))[0]["json"]["notified"], True)

    def test_stopped_notice_is_sent_when_the_email_is_run_again(self) -> None:
        # Run 1: both files stored and verified, then the notice route fails, so the run stops.
        prepared = ok(decide(self.match))
        (first,) = ok(self.upload_round(prepared))
        failed = run("Check Notice Sent", [j({"outcome": "send_failed", "reason": "gmail_error"})])
        self.assertTrue(failed["error"].startswith("CONSIGN_NOTICE_FAILED"), failed)
        # Run again (same Gmail message): nothing is stored twice, and the very same notice is asked for.
        (again,) = ok(decide(self.match, as_filed(prepared)))
        self.assertIs(again["json"]["store"], False)
        notice = ("kind", "ref", "short", "lines")
        self.assertEqual({k: again["json"][k] for k in notice}, {k: first["json"][k] for k in notice})
        # The owner's trial copy (#117 G1-T) gets the same filed result and file on both runs.
        self.assertEqual((again["json"]["trial_result"], again["json"]["trial_file_id"]),
                         (first["json"]["trial_result"], first["json"]["trial_file_id"]))
        self.assertEqual(ok(run("Check Notice Sent", [j({"outcome": "sent", "reason": ""})]))[0]["json"]["notified"], True)

    def test_a_stop_between_the_two_uploads_stores_the_note_only(self) -> None:
        prepared = ok(decide(self.match))
        items = ok(decide(self.match, as_filed(prepared[:1], "STORED")))
        self.assertEqual([i["json"]["kind"] for i in items], ["CHECK"])
        self.assertNotIn("could not be checked then", note_text(items[0]))
        self.assertEqual(items[0]["json"]["upload"]["properties"], prepared[1]["json"]["upload"]["properties"])
        (notice,) = ok(self.upload_round(items))
        self.assertEqual(notice["json"]["ref"], "consign:Example_Consignor-INV-0042")
        self.assertEqual(notice["json"]["lines"][-2:], ["Check note: https://drive.google.com/file/d/FILE0/view",
                                                        "Invoice PDF: https://drive.google.com/file/d/STORED0/view"])

    def test_filed_result_wins_when_a_new_check_differs(self) -> None:
        ref = "consign:Example_Consignor-INV-0042"
        answer = drive(stored("INVOICE", self.key, self.sha, "MISMATCH", ref=ref), stored("CHECK", self.key, self.sha, "MISMATCH", ref=ref))
        (again,) = ok(decide(self.match, answer))
        self.assertEqual((again["json"]["kind"], again["json"]["ref"]), ("CONSIGN_REVIEW", ref))
        self.assertTrue(again["json"]["short"].endswith(": MISMATCH"), again["json"]["short"])
        self.assertIn("This invoice was checked and filed before, with the result MISMATCH. Read the filed check note before keying it.",
                      again["json"]["lines"])
        self.assert_notice_limits(again["json"])

    def test_ref_stays_within_80_characters(self) -> None:
        refs = set()
        for number in ("INV-" + "7" * 40, "INV-" + "7" * 39 + "8", "INV-0042"):
            check = with_invoice(self.match, number=number)
            check["json"]["supplier"] = "Example Consignor With A Long Trading N"
            for answer in (drive(), drive(*[stored("INVOICE", check["json"]["consign_key"], str(i) * 64, copy=str(i)) for i in range(1, 9)])):
                notice = ok(decide(check, answer))[0]["json"]["summary"]["notice"]
                self.assert_notice_limits(notice)
                self.assertTrue(notice["ref"].startswith("consign:Example_Consignor_With_A_Long_-"), notice["ref"])
                refs.add(notice["ref"])
        self.assertEqual(len(refs), 6)

    def test_recheck_after_cannot_check_adds_a_note_only(self) -> None:
        answer = drive(stored("INVOICE", self.key, self.sha, "CANNOT_CHECK"), stored("CHECK", self.key, self.sha, "CANNOT_CHECK"))
        items = ok(decide(self.match, answer))
        self.assertEqual([i["json"]["kind"] for i in items], ["CHECK"])
        self.assertIn("filed before but could not be checked then", note_text(items[0]))
        # A new ref, so the notice service does not hold it as a duplicate of the earlier CANNOT_CHECK notice.
        self.assertEqual(items[0]["json"]["summary"]["notice"]["ref"], "consign:Example_Consignor-INV-0042-r1")

    def test_invoice_number_seen_before_is_a_flagged_copy(self) -> None:
        answer = drive(stored("INVOICE", self.key, "b" * 64, month="2026-09"), stored("CHECK", self.key, "b" * 64))
        items = ok(decide(self.match, answer))
        self.assertEqual([i["json"]["kind"] for i in items], ["INVOICE", "CHECK"])
        self.assertEqual(items[0]["json"]["upload"]["name"], f"Oct 2026 - {SUPPLIER} - Invoice INV-0042 (2).pdf")
        notice = items[0]["json"]["summary"]["notice"]
        self.assertEqual(items[0]["json"]["summary"]["result"], "MISMATCH")
        self.assertEqual((notice["kind"], notice["ref"]), ("CONSIGN_REVIEW", "consign:Example_Consignor-INV-0042-c2"))
        self.assertIn(" - This invoice number was already filed for this supplier with a different PDF.", notice["lines"])
        self.assertTrue(items[1]["json"]["upload"]["name"].endswith("(2) - MISMATCH.txt"))
        many = drive(*[stored("INVOICE", self.key, str(i) * 64, copy=str(i)) for i in range(1, 10)])
        self.assertTrue(decide(self.match, many)["error"].startswith("CONSIGN_TOO_MANY_COPIES"))

    def test_a_second_pdf_of_a_used_number_is_flagged_in_every_new_check(self) -> None:
        """#197 row 39: also for a supplier without a price list."""
        other = [stored("INVOICE", self.key, "b" * 64, "MATCH", ref="x"), stored("CHECK", self.key, "b" * 64, "MATCH", ref="x")]
        mine = stored("INVOICE", self.key, self.sha, "CANNOT_CHECK", copy="2")
        for name, files, ref in (("was CANNOT_CHECK, checked again", [mine, stored("CHECK", self.key, self.sha, "CANNOT_CHECK", copy="2")], "-c2-r1"),
                                 ("its run stopped before the note", [mine], "-c2")):
            with self.subTest(name):
                (note,) = ok(decide(self.match, drive(*other, *files)))
                summary = note["json"]["summary"]
                self.assertEqual((summary["result"], summary["notice"]["kind"]), ("MISMATCH", "CONSIGN_REVIEW"))
                self.assertEqual(summary["notice"]["ref"], "consign:Example_Consignor-INV-0042" + ref)
                self.assertIn("already filed for this supplier with a different PDF", note_text(note))
                # Without the other PDF it becomes the MATCH it is.
                (alone,) = ok(decide(self.match, drive(*files)))
                self.assertEqual(alone["json"]["summary"]["result"], "MATCH")

    def other_match(self, supplier: str = SUPPLIER, number: str = "INV-0041", **kw) -> dict:
        return stored("CHECK", supplier + "-" + number, "c" * 64, **kw)

    def test_a_second_match_for_one_month_is_flagged(self) -> None:
        """#197 row 40: each MATCH is the whole month's report, so a second one would bill the month twice."""
        for check in (self.match, list_checked()):
            items = ok(decide(check, drive(self.other_match())))
            self.assertEqual([i["json"]["kind"] for i in items], ["INVOICE", "CHECK"])
            summary = items[0]["json"]["summary"]
            self.assertEqual((summary["result"], summary["notice"]["kind"]), ("MISMATCH", "CONSIGN_REVIEW"))
            self.assertIn(" - Another invoice of this supplier (INV-0041) was already filed as MATCH for this sales month.",
                          summary["notice"]["lines"])
            self.assertIn("Next step: Do not key this invoice yet", "\n".join(summary["notice"]["lines"]))
            self.assertIn("Do not key this invoice yet", note_text(items[1]))
            self.assertEqual({i["json"]["upload"]["properties"]["consignResult"] for i in items}, {"MISMATCH"})
            self.assert_notice_limits(summary["notice"])
        # Also when this PDF was stored before: its run stopped, or it could not be checked then.
        pdf = stored("INVOICE", self.key, self.sha, "CANNOT_CHECK")
        for files in ([pdf], [pdf, stored("CHECK", self.key, self.sha, "CANNOT_CHECK")]):
            (note,) = ok(decide(self.match, drive(self.other_match(), *files)))
            self.assertEqual(note["json"]["summary"]["result"], "MISMATCH")

    def test_a_bill_held_for_another_reason_also_names_the_matched_month(self) -> None:
        other = self.other_match()
        dearer = [(code, desc, qty, price + (0.02 if i == 0 else 0)) for i, (code, desc, qty, price) in enumerate(LINES)]
        unread = thread(report_message(attachments=(report_named("report.xlsx"),)), invoice_message())
        named = "Another invoice of this supplier (INV-0041) was already filed as MATCH for this sales month."
        for result, check in (("MISMATCH", checked(text=invoice_text(dearer))), ("CANNOT_CHECK", checked(answer=unread)),
                              ("CANNOT_CHECK", list_checked(answer=unread))):
            with self.subTest(result):
                items = ok(decide(check, drive(other)))
                notice = items[0]["json"]["summary"]["notice"]
                self.assertEqual(items[0]["json"]["summary"]["result"], result)
                for text in (note_text(items[-1]), "\n".join(notice["lines"])):
                    self.assertIn(named, text)
                    self.assertIn("Next step: Do not key this invoice yet", text)
                self.assert_notice_limits(notice)
                # What else is wrong is still named, and without the other MATCH nothing about the month is said.
                alone = note_text(ok(decide(check))[-1])
                self.assertNotIn("already filed as MATCH", alone)
                for reason in [line for line in alone.splitlines() if line.startswith(" - ")]:
                    self.assertIn(reason, note_text(items[-1]))

    def test_a_bill_without_a_readable_number_may_be_the_matched_one(self) -> None:
        # Its number is unknown, so it can be the filed invoice itself, sent again as a scan.
        note = note_text(ok(decide(checked(text=""), drive(self.other_match(number="INV-0042"))))[-1])
        self.assertIn("An invoice of this supplier (INV-0042) was already filed as MATCH for this sales month.", note)
        self.assertNotIn("Another invoice", note)

    def test_the_month_warning_survives_a_run_that_stopped_before_its_email(self) -> None:
        """Both files were stored but no email went out: the next run's email is the first one accounts get."""
        dearer = [(code, desc, qty, price + (0.02 if i == 0 else 0)) for i, (code, desc, qty, price) in enumerate(LINES)]
        unread = thread(report_message(attachments=(report_named("report.xlsx"),)), invoice_message())
        for name, check in (("a MATCH but for the month", self.match), ("MISMATCH", checked(text=invoice_text(dearer))),
                            ("CANNOT_CHECK", checked(answer=unread))):
            with self.subTest(name):
                stopped = ok(decide(check, drive(self.other_match())))
                answer = as_filed(stopped)
                answer["json"]["body"]["files"].append(self.other_match())
                (again,) = ok(decide(check, answer))
                self.assertIs(again["json"]["store"], False)
                self.assertEqual(again["json"]["kind"], "CONSIGN_REVIEW")
                self.assertEqual(again["json"]["trial_result"], stopped[0]["json"]["summary"]["result"])
                said = stopped[0]["json"]["summary"]["notice"]["lines"]
                self.assertEqual(again["json"]["lines"][:len(said)], said)
        # Filed as MISMATCH, and this run cannot check it: the filed note counts, and the month is still named.
        answer = as_filed(ok(decide(self.match, drive(self.other_match()))))
        answer["json"]["body"]["files"].append(self.other_match())
        (again,) = ok(decide(checked(answer=unread), answer))
        text = "\n".join(again["json"]["lines"])
        self.assertIn("Read the filed check note before keying it.", text)
        self.assertIn("(INV-0041) was already filed as MATCH", text)

    def test_other_files_do_not_block_the_months_first_match(self) -> None:
        others = {"another month": self.other_match(month="2026-09"), "held in another month": self.other_match(
                      result="MISMATCH", month="2026-09"), "another supplier": self.other_match(supplier="Example Other"),
                  "held, another supplier": self.other_match(supplier="Example Other", result="MISMATCH"),
                  "this PDF, when its number could not be read": dict(self.other_match(result="CANNOT_CHECK"), properties=dict(
                      self.other_match(result="CANNOT_CHECK")["properties"], consignKey=SUPPLIER + "-gmail-" + INVOICE_ID, consignSha256=self.sha)),
                  "in the bin": dict(self.other_match(), trashed=True), "a stopped run's PDF": dict(
                      self.other_match(), properties=dict(self.other_match()["properties"], consignKind="INVOICE")),
                  "no properties": {"id": "X", "name": "x", "trashed": False}}
        for name, file in others.items():
            items = ok(decide(self.match, drive(file)))
            self.assertEqual(items[0]["json"]["summary"]["result"], "MATCH", name)
            self.assertEqual(items[0]["json"]["upload"]["name"], f"Oct 2026 - {SUPPLIER} - Invoice INV-0042.pdf", name)

    def test_a_held_bill_of_the_month_holds_the_next_one(self) -> None:
        """#197 row 54: a person may have keyed the held bill by hand, so a second bill is never a MATCH unnoticed."""
        held = {"MISMATCH": self.other_match(result="MISMATCH"), "CANNOT_CHECK": self.other_match(result="CANNOT_CHECK"),
                "a note that does not count as filed": self.other_match(result="MISMATCH", sound=False)}
        for name, file in held.items():
            for check in (self.match, list_checked()):
                with self.subTest(name):
                    items = ok(decide(check, drive(file)))
                    summary = items[0]["json"]["summary"]
                    self.assertEqual((summary["result"], summary["notice"]["kind"]), ("MISMATCH", "CONSIGN_REVIEW"))
                    for text in (note_text(items[-1]), "\n".join(summary["notice"]["lines"])):
                        self.assertIn(" - Another invoice of this supplier (INV-0041) was filed for this sales month and held for "
                                      "a person, who may have keyed it by hand.", text)
                        self.assertIn("Next step: First find out whether that other invoice of this month was keyed by hand", text)
                    self.assert_notice_limits(summary["notice"])
        # It is held for good: the same email again gives the same notice.
        stopped = ok(decide(self.match, drive(held["MISMATCH"])))
        answer = as_filed(stopped)
        answer["json"]["body"]["files"].append(held["MISMATCH"])
        (again,) = ok(decide(self.match, answer))
        said = stopped[0]["json"]["summary"]["notice"]
        self.assertEqual((again["json"]["kind"], again["json"]["ref"]), (said["kind"], said["ref"]))
        self.assertEqual(again["json"]["lines"][:len(said["lines"])], said["lines"])
        # A month that also has a MATCH: that one is named, as before.
        lines = ok(decide(self.match, drive(held["MISMATCH"], self.other_match(number="INV-0040"))))[0]["json"]["summary"]["notice"]["lines"]
        self.assertIn("(INV-0040) was already filed as MATCH", "\n".join(lines))

    def test_a_bill_that_cannot_be_checked_also_names_the_held_one(self) -> None:
        unread = thread(report_message(attachments=(report_named("report.xlsx"),)), invoice_message())
        items = ok(decide(checked(answer=unread), drive(*[self.other_match(number=f"INV-003{i}", result="MISMATCH") for i in range(5)],
                                                        self.other_match(number="gmail-a1b2c3d4e5f60009", result="CANNOT_CHECK"))))
        self.assertEqual(items[0]["json"]["summary"]["result"], "CANNOT_CHECK")
        self.assertIn("(INV-0030, INV-0031, INV-0032 and 3 more) was filed for this sales month and held", note_text(items[-1]))
        one = ok(decide(checked(answer=unread), drive(self.other_match(number="gmail-a1b2c3d4e5f60009", result="CANNOT_CHECK"))))
        self.assertIn("(number not read)", note_text(one[-1]))

    def test_the_late_email_names_the_used_number_and_the_month(self) -> None:
        """#197 row 55: a used number, a matched month and a run that stopped before its email, all together."""
        dearer = [(code, desc, qty, price + (0.02 if i == 0 else 0)) for i, (code, desc, qty, price) in enumerate(LINES)]
        unread = thread(report_message(attachments=(report_named("report.xlsx"),)), invoice_message())
        used = [stored("INVOICE", self.key, "b" * 64, "MATCH", month="2026-09"), stored("CHECK", self.key, "b" * 64, "MATCH", month="2026-09")]
        number, month = "This invoice number was already filed for this supplier with a different PDF.", "(INV-0041) was already filed as MATCH"
        for name, check in (("would be a MATCH", self.match), ("MISMATCH", checked(text=invoice_text(dearer))),
                            ("CANNOT_CHECK", checked(answer=unread))):
            for later in (check, checked(answer=unread)):
                with self.subTest(name, differs=later is not check):
                    others = [*used, self.other_match()]
                    stopped = ok(decide(check, drive(*others)))
                    answer = as_filed(stopped)
                    answer["json"]["body"]["files"] += others
                    (again,) = ok(decide(later, answer))
                    self.assertEqual((again["json"]["store"], again["json"]["kind"]), (False, "CONSIGN_REVIEW"))
                    text = "\n".join(again["json"]["lines"])
                    self.assertIn(number, text)
                    self.assertIn(month, text)
                    self.assertEqual(text.count(number), 1)
                    self.assert_notice_limits(again["json"])

    def test_a_copy_counts_as_filed_only_with_the_checksum_kept_with_it(self) -> None:
        """#197 row 109: a half-stored or changed file is stored again, under the same name."""
        ref = "consign:Example_Consignor-INV-0042"
        pdf, note = (lambda **kw: stored("INVOICE", self.key, self.sha, ref=ref, **kw)), (lambda **kw: stored("CHECK", self.key, self.sha, ref=ref, **kw))
        without = {k: v for k, v in pdf().items() if k != "sha256Checksum"}
        unkept = note()
        del unkept["properties"]["consignNoteSha256"]
        for name, files, kinds in (("both sound", [pdf(), note()], []), ("the PDF is not", [pdf(sound=False), note()], ["INVOICE", "CHECK"]),
                                   ("no checksum yet", [without, note()], ["INVOICE", "CHECK"]),
                                   ("the note is not", [pdf(), note(sound=False)], ["CHECK"]),
                                   ("a note without its fingerprint", [pdf(), unkept], ["CHECK"]),
                                   ("an unsound copy next to a sound one", [pdf(sound=False), pdf(), note()], [])):
            with self.subTest(name):
                items = ok(decide(self.match, drive(*files)))
                self.assertEqual([i["json"]["kind"] for i in items if i["json"]["store"]], kinds)
                if not kinds:
                    self.assertEqual(items[0]["json"]["skip_reason"], "ALREADY_FILED")
                    continue
                self.assertNotIn("(2)", items[0]["json"]["upload"]["name"])
                summary = items[0]["json"]["summary"]
                # The same notice: held as a duplicate when accounts already have it.
                self.assertEqual((summary["result"], summary["notice"]["ref"]), ("MATCH", ref))
        # The new files are complete: the next run finds them.
        again = ok(decide(self.match, drive(pdf(sound=False), note(sound=False), *as_filed(ok(decide(self.match)))["json"]["body"]["files"])))
        self.assertIs(again[0]["json"]["store"], False)

    def test_a_copy_that_does_not_count_still_holds_a_used_number(self) -> None:
        items = ok(decide(self.match, drive(stored("INVOICE", self.key, "b" * 64, copy="3", sound=False))))
        self.assertEqual(items[0]["json"]["summary"]["result"], "MISMATCH")
        self.assertIn("Invoice INV-0042 (4).pdf", items[0]["json"]["upload"]["name"])
        self.assertIn("already filed for this supplier with a different PDF", note_text(items[1]))

    def test_a_new_result_never_hides_behind_a_note_that_does_not_count(self) -> None:
        # Accounts got the CANNOT_CHECK notice; the note was changed in Drive since. The MATCH needs a ref of its own.
        for check, suffix in ((self.match, "-r1"), (list_checked(), "-r1")):
            answer = drive(stored("INVOICE", self.key, self.sha, "CANNOT_CHECK"), stored("CHECK", self.key, self.sha, "CANNOT_CHECK", sound=False))
            (note,) = ok(decide(check, answer))
            summary = note["json"]["summary"]
            self.assertEqual((summary["result"], summary["notice"]["ref"]), ("MATCH", "consign:Example_Consignor-INV-0042" + suffix))

    def in_drive(self, *files: dict) -> list[dict]:
        """The answer of the Drive search, in both orders: Google promises none."""
        return [drive(*files), drive(*files[::-1])]

    def files_of(self, prepared: list[dict], prefix: str, sound: bool = True) -> list[dict]:
        return [dict(file, **({} if sound else {"sha256Checksum": "0" * 64})) for file in as_filed(prepared, prefix)["json"]["body"]["files"]]

    def test_an_old_match_never_counts_before_a_later_held_note(self) -> None:
        """#197 row 119: the note of a MATCH was stored and its PDF was not; then another bill of the month was held."""
        other = self.other_match(result="MISMATCH")
        for check in (self.match, list_checked()):
            old = self.files_of(ok(decide(check))[1:], "OLD")
            for answer in self.in_drive(other, *old):
                items = ok(decide(check, answer))
                self.assertEqual([i["json"]["kind"] for i in items], ["INVOICE", "CHECK"])
                summary = items[0]["json"]["summary"]
                # A notice of its own: accounts may have the MATCH already.
                self.assertEqual((summary["result"], summary["notice"]["kind"], summary["notice"]["ref"]),
                                 ("MISMATCH", "CONSIGN_REVIEW", "consign:Example_Consignor-INV-0042-r1"))
                for text in (note_text(items[1]), "\n".join(summary["notice"]["lines"])):
                    self.assertNotIn("could not be checked then", text)
                self.assertTrue(items[1]["json"]["upload"]["name"].endswith(" - MISMATCH-r1.txt"))
                for later in self.in_drive(other, *old, *self.files_of(items, "NEW")):
                    (again,) = ok(decide(check, later))
                    self.assertEqual((again["json"]["store"], again["json"]["kind"], again["json"]["ref"], again["json"]["trial_result"]),
                                     (False, "CONSIGN_REVIEW", summary["notice"]["ref"], "MISMATCH"))
                    self.assertEqual(again["json"]["lines"][-2:], ["Check note: https://drive.google.com/file/d/NEW1/view",
                                                                   "Invoice PDF: https://drive.google.com/file/d/NEW0/view"])
                    # The run stopped before its email: this one is the first, and says the same.
                    self.assertEqual(again["json"]["lines"][:-2], summary["notice"]["lines"])
                # The held note does not count (half stored): the bill is checked again, and the MATCH does not come back.
                pdf, note = self.files_of(items, "NEW")
                for later in self.in_drive(other, *old, pdf, dict(note, sha256Checksum="0" * 64)):
                    (redone,) = ok(decide(check, later))
                    self.assertEqual((redone["json"]["store"], redone["json"]["summary"]["notice"]), (True, summary["notice"]))

    def test_two_notes_without_an_order_never_give_the_match(self) -> None:
        # Two runs at the same time: both notes are a first check, so nothing says which one is newer.
        pdf, matched = stored("INVOICE", self.key, self.sha), stored("CHECK", self.key, self.sha)
        for check in (self.match, list_checked()):
            for result in ("MISMATCH", "CANNOT_CHECK"):
                held = stored("CHECK", self.key, self.sha, result)
                for answer in self.in_drive(pdf, matched, held):
                    # The same call, with a bill that cannot be checked this time: nothing new can be said.
                    unread = checked(answer=thread(report_message(attachments=(report_named("report.xlsx"),)), invoice_message()))
                    (again,) = ok(decide(unread, answer))
                    self.assertEqual(again["json"].get("kind"), "CONSIGN_REVIEW")
                    for item in ok(decide(check, answer)):
                        self.assertTrue(item["json"]["store"] or item["json"]["kind"] == "CONSIGN_REVIEW", (result, item["json"]))

    def test_each_new_result_of_a_bill_is_told_and_says_what_was_before(self) -> None:
        """#197 row 119: MATCH, CANNOT_CHECK and MISMATCH of one PDF follow each other, with notes that do not count between."""
        unread = checked(answer=thread(report_message(attachments=(report_named("report.xlsx"),)), invoice_message()))
        other = self.other_match(result="MISMATCH")
        before = "This invoice was checked before with the result MATCH. That result no longer counts; this is the new check."
        never = "This invoice was filed before but could not be checked then; this is the new check."
        steps = ((unread, [], "CANNOT_CHECK", "", None), (self.match, [], "MATCH", "-r1", never),
                 (self.match, [], "MATCH", "-r1", never),  # the note did not count, so it is stored again: the same notice
                 (self.match, [other], "MISMATCH", "-r2", before), (unread, [other], "CANNOT_CHECK", "-r3", None))
        files, notices = [], {}
        for check, others, result, suffix, says in steps:
            for answer in self.in_drive(*files, *others):
                items = ok(decide(check, answer))
                self.assertEqual("CHECK", items[-1]["json"]["kind"])
                notice = items[-1]["json"]["summary"]["notice"]
                self.assertEqual((items[-1]["json"]["summary"]["result"], notice["ref"]), (result, "consign:Example_Consignor-INV-0042" + suffix))
                self.assertEqual(notices.setdefault(notice["ref"], notice["lines"]), notice["lines"])
                for sentence in (before, never):
                    for text in (note_text(items[-1]), "\n".join(notice["lines"])):
                        if says is not None:
                            self.assertEqual(sentence == says, sentence in text, (suffix, sentence))
                self.assertFalse(suffix == "-r3" and never in note_text(items[-1]))
                self.assert_notice_limits(notice)
            files += [*self.files_of(items[:-1], "PDF"), *self.files_of(items[-1:], f"NOTE{len(files)}_", sound=len(files) == 0)]
        self.assertEqual(4, len(notices))

    def test_the_same_pdf_held_before_is_named(self) -> None:
        """#197 row 120: the bill was held once and may have been keyed by hand; the same PDF comes back."""
        ends = ", and held for a person. If it was keyed by hand then, do not key it again."
        scan = checked(text="")

        def copies(**kw) -> dict:
            """The same PDF in another email."""
            return json.loads(json.dumps(checked(**kw)).replace(INVOICE_ID, "18c0000000000b77"))

        unread, dearer = "The same PDF was also filed with its number not read" + ends, [(*LINES[0][:3], LINES[0][3] + 1), *LINES[1:]]
        cases = (("its number is read now", scan, copies(), "MATCH", unread), ("a scan sent twice", scan, copies(text=""), "CANNOT_CHECK", unread),
                 ("another bill of the list", list_checked(text=""), list_checked(), "MATCH", unread),
                 ("its number was read then", checked(text=invoice_text(dearer)), copies(text=""), "CANNOT_CHECK",
                  "The same PDF was also filed as invoice INV-0042" + ends))
        for name, first, second, result, says in cases:
            with self.subTest(name):
                filed = ok(decide(first))
                self.assertNotIn("The same PDF", note_text(filed[-1]))
                items = ok(decide(second, as_filed(filed, "FIRST")))
                notice = items[-1]["json"]["summary"]["notice"]
                self.assertEqual(result, items[-1]["json"]["summary"]["result"])
                self.assertIn(" - " + says, note_text(items[-1]).splitlines())
                self.assertIn(" - Note: " + says, notice["lines"])
                self.assert_notice_limits(notice)
                # The run stopped before its email: the next one says it too.
                both = drive(*self.files_of(filed, "FIRST"), *self.files_of(items, "SECOND"))
                (again,) = ok(decide(second, both))
                self.assertEqual(again["json"]["lines"][:-2], notice["lines"])
        # Also when this run cannot check the bill, so the filed note counts.
        unable = checked(answer=thread(report_message(attachments=(report_named("report.xlsx"),)), invoice_message()))
        files = [*self.files_of(ok(decide(scan)), "FIRST"), *self.files_of(ok(decide(self.match)), "SECOND")]
        (again,) = ok(decide(unable, drive(*files)))
        self.assertEqual("CONSIGN_MATCH", again["json"]["kind"])
        self.assertIn(" - Note: " + unread, again["json"]["lines"])
        # Another PDF, or the same one filed as MATCH (the month rule names that one), says nothing.
        for first in (checked(text="", pdf=PDF_BYTES + b"another file"), self.match):
            note = note_text(ok(decide(copies(text=""), as_filed(ok(decide(first)))))[-1])
            self.assertNotIn("The same PDF", note)

    def test_a_refused_bill_checked_again_after_its_replacement_matched(self) -> None:
        # INV-0042 is refused and its replacement INV-0043 was a MATCH before held bills counted. Then the price list is
        # corrected and INV-0042 is run again: it must not become a second MATCH.
        wrong = price_sheet(price_rows(changed(GOODS, 0, price=11.40)))
        refused = ok(decide(list_checked(sheet=wrong)))
        replaced = ok(decide(list_checked(text=goods_invoice(number="INV-0043"), pdf=PDF_BYTES + b"replacement")))
        self.assertEqual([p[0]["json"]["summary"]["result"] for p in (refused, replaced)], ["MISMATCH", "MATCH"])
        answer = as_filed(refused)
        answer["json"]["body"]["files"] += as_filed(replaced, "NEW")["json"]["body"]["files"]
        (note,) = ok(decide(list_checked(list_time="2026-11-06T02:00:00.000Z"), answer))
        self.assertEqual(note["json"]["summary"]["result"], "MISMATCH")
        self.assertIn("(INV-0043) was already filed as MATCH", note_text(note))

    def test_a_repeated_notice_of_a_filed_match_keeps_its_text(self) -> None:
        """#197 row 49: a second PDF, or another MATCH of the month, never changes the wording of a filed MATCH."""
        for make in (checked, list_checked):
            first, second = make(), make(pdf=PDF_BYTES + b"another file")
            filed = ok(decide(first))
            filed_second = ok(decide(second, as_filed(filed)))
            (again,) = ok(decide(first, as_filed(filed)))
            self.assertIn("Next step: Ready to key into AutoCount", "\n".join(again["json"]["lines"]))
            for name, more in (("second PDF", as_filed(filed_second, "SECOND")["json"]["body"]["files"]),
                               ("another MATCH of the month", [self.other_match()])):
                answer = as_filed(filed)
                answer["json"]["body"]["files"] += more
                (later,) = ok(decide(first, answer))
                self.assertEqual(later["json"], again["json"], name)

    def test_note_only_is_noted_once(self) -> None:
        note_only = checked(answer=thread(report_message(), invoice_message(sender="X <x@elsewhere.example.com>")))
        items = ok(decide(note_only))
        self.assertEqual([i["json"]["kind"] for i in items], ["CHECK"])
        self.assertIn("not listed for this supplier", note_text(items[0]))
        notice = items[0]["json"]["summary"]["notice"]
        self.assertEqual((notice["kind"], notice["ref"]), ("CONSIGN_REVIEW", "consign:Example_Consignor-gmail-" + INVOICE_ID))
        self.assertIn("invoice with no readable number: CANNOT_CHECK", notice["short"])
        key = note_only["json"]["consign_key"]
        (again,) = ok(decide(note_only, as_filed(items)))
        self.assertEqual((again["json"]["store"], again["json"]["skip_reason"]), (False, "ALREADY_NOTED"))
        self.assertEqual({k: again["json"][k] for k in ("kind", "ref", "short")},
                         {k: notice[k] for k in ("kind", "ref", "short")})
        self.assertEqual(again["json"]["lines"][-1], "Check note: https://drive.google.com/file/d/FILE0/view")
        # A note that was changed or half stored does not count: it is stored again, for the same notice (#197 row 109).
        damaged = as_filed(items)
        damaged["json"]["body"]["files"][0]["sha256Checksum"] = "0" * 64
        (stored_again,) = ok(decide(note_only, damaged))
        self.assertIs(stored_again["json"]["store"], True)
        self.assertEqual((stored_again["json"]["upload"]["name"], stored_again["json"]["summary"]["notice"]["ref"]),
                         (items[0]["json"]["upload"]["name"], notice["ref"]))

    def test_mismatch_note_lists_the_items(self) -> None:
        changed = [LINES[0], (LINES[1][0], LINES[1][1], 4, LINES[1][3]), LINES[2]]
        items = ok(decide(checked(rows=report_rows(changed))))
        text = note_text(items[1])
        self.assertIn("XB-STOVE-01 | 4 @ 25.50 | 3 @ 25.50 | quantity differs", text)
        self.assertIn("Check the differences below with the supplier", text)

    def test_failed_drive_search_stops_the_run(self) -> None:
        for answer in (j({"statusCode": 403}), j({"statusCode": 200, "body": {"files": [], "incompleteSearch": True}}),
                       j({"statusCode": 200, "body": {"files": [], "nextPageToken": "t"}})):
            result = decide(self.match, answer)
            self.assertTrue(result["error"].startswith("CONSIGN_DRIVE_SEARCH_FAILED"), result)

    def upload_round(self, prepared, readback=None, puts=None, file_id="FILE%d"):
        put_items = puts or [j({"statusCode": 200, "body": {"id": file_id % i}}) for i in range(len(prepared))]
        reads = readback or [j({"statusCode": 200, "body": {
            "id": file_id % i, "name": p["json"]["upload"]["name"], "parents": [FOLDER], "trashed": False,
            "size": str(p["json"]["upload"]["size"]), "sha256Checksum": p["json"]["upload"]["sha256"].upper(),
            "properties": p["json"]["upload"]["properties"]}}) for i, p in enumerate(prepared)]
        return run("Verify Stored Files", reads, {"Decide What To File": prepared, "Upload File Bytes": put_items})

    def test_verified_files_give_one_closed_notice(self) -> None:
        prepared = ok(decide(self.match))
        starts = [j({"statusCode": 200, "headers": {"location": "https://www.googleapis.com/upload/drive/v3/files?upload_id=u%d" % i}})
                  for i in range(2)]
        attached = ok(run("Attach File For Upload", starts, {"Decide What To File": prepared}))
        self.assertEqual([a["json"]["mime_type"] for a in attached], ["application/pdf", "text/plain"])
        (notice,) = ok(self.upload_round(prepared))
        request = notice["json"]
        # kind, ref, short and lines go to accounts; trial_result and trial_file_id only to Plan Gmail Labels.
        self.assertEqual(set(request), {"kind", "ref", "short", "lines", "trial_result", "trial_file_id"})
        self.assertEqual((request["trial_result"], request["trial_file_id"]), ("MATCH", "FILE0"))
        self.assertEqual(request["kind"], "CONSIGN_MATCH")
        self.assertEqual(request["lines"][-2:], ["Check note: https://drive.google.com/file/d/FILE1/view",
                                                 "Invoice PDF: https://drive.google.com/file/d/FILE0/view"])
        self.assert_notice_limits(request)
        bad_start = [j({"statusCode": 200, "headers": {"location": "https://evil.example.com/upload"}})] * 2
        result = run("Attach File For Upload", bad_start, {"Decide What To File": prepared})
        self.assertTrue(result["error"].startswith("CONSIGN_DRIVE_UPLOAD_FAILED"), result)

    def test_read_back_mismatch_stops_before_the_email(self) -> None:
        prepared = ok(decide(self.match))
        good = [j({"statusCode": 200, "body": {"id": "FILE%d" % i, "name": p["json"]["upload"]["name"], "parents": [FOLDER],
                                              "size": str(p["json"]["upload"]["size"]), "trashed": False,
                                              "sha256Checksum": p["json"]["upload"]["sha256"],
                                              "properties": p["json"]["upload"]["properties"]}}) for i, p in enumerate(prepared)]
        for field, value in (("sha256Checksum", "0" * 64), ("parents", ["OTHER_FOLDER_01"]), ("size", "1"),
                             ("trashed", True), ("name", "renamed.pdf"), ("properties", {})):
            reads = json.loads(json.dumps(good))
            reads[0]["json"]["body"][field] = value
            result = self.upload_round(prepared, readback=reads)
            self.assertTrue(result["error"].startswith("CONSIGN_DRIVE_VERIFY_FAILED"), (field, result))
        result = self.upload_round(prepared, puts=[j({"statusCode": 500})] * 2)
        self.assertTrue(result["error"].startswith("CONSIGN_DRIVE_UPLOAD_FAILED"), result)

    def assert_notice_limits(self, request: dict) -> None:
        # The input rules of XB Accounts Notice Email (Overdue-AR plan, section 3).
        self.assertRegex(request["ref"], r"^[A-Za-z0-9_:.+-]{1,80}$")
        self.assertRegex(request["short"], r"^[\x20-\x7E]{1,100}$")
        self.assertTrue(1 <= len(request["lines"]) <= 40)
        for line in request["lines"]:
            self.assertRegex(line, r"^[\x20-\x7E]{0,300}$")
        self.assertLessEqual(len("\n".join(request["lines"])), 6000)

    def test_notice_carries_no_amounts_for_every_result(self) -> None:
        changed = [LINES[0], (LINES[1][0], LINES[1][1], 4, LINES[1][3]), LINES[2]]
        cases = {"CONSIGN_MATCH": self.match, "CONSIGN_REVIEW": checked(rows=report_rows(changed))}
        cases["CANNOT_CHECK"] = checked(text="   ")
        for name, check in cases.items():
            prepared = ok(decide(check))
            (notice,) = ok(self.upload_round(prepared))
            request = notice["json"]
            self.assert_notice_limits(request)
            text = "\n".join(request["lines"]) + request["short"]
            for amount in ("318.50", "200.00", "76.50", "42.00", "25.50", "100.00", "4.20"):
                self.assertNotIn(amount, text, name)
            self.assertEqual(request["kind"], "CONSIGN_MATCH" if name == "CONSIGN_MATCH" else "CONSIGN_REVIEW", name)
        self.assertIn(" - Some quantities differ.", ok(decide(cases["CONSIGN_REVIEW"]))[0]["json"]["summary"]["notice"]["lines"])

    def test_notice_answer_sent_or_duplicate_is_done(self) -> None:
        for answer in ({"outcome": "sent", "reason": ""}, {"outcome": "held", "reason": "NOTICE_DUPLICATE"}):
            self.assertEqual(ok(run("Check Notice Sent", [j(answer)])),
                             [{"json": {"notified": True, "outcome": answer["outcome"], "reason": answer["reason"]}}])
        for answer in ({"outcome": "held", "reason": "NOTICE_FLOOD"}, {"outcome": "rejected", "reason": "NOTICE_KIND"},
                       {"outcome": "send_failed", "reason": "gmail error with spaces"}, {"ok": True}, {}):
            result = run("Check Notice Sent", [j(answer)])
            self.assertTrue(result["error"].startswith("CONSIGN_NOTICE_FAILED"), result)
            self.assertNotIn("spaces", result["error"])


class PriceListTests(unittest.TestCase):
    """A supplier with `price_source: "price_list"`: the vendor export has no cost, so our price comes from the list."""

    def test_the_vendor_export_and_the_price_list_give_a_match(self) -> None:
        c = list_checked()["json"]
        self.assertEqual((c["result"], c["reasons"]), ("MATCH", []), c)
        self.assertEqual((c["report_line_count"], c["invoice"]["line_count"]), (3, 3))
        self.assertIs(c["total_only"], False)
        self.assertEqual([(line["item_code"], line["qty"], line["unit_cost"]) for line in c["posting_lines"]],
                         [(g[0], str(g[3]), price) for g, price in zip(GOODS, LIST_PRICES)])

    def test_the_list_is_read_only_for_a_supplier_that_uses_it(self) -> None:
        workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        nodes = {node["name"]: node for node in workflow["nodes"]}
        links = {name: [[c["node"] for c in out] for out in v["main"]] for name, v in workflow["connections"].items()}
        self.assertEqual(links["Collect Report Rows"][0], [PRICES_NEEDED])
        self.assertEqual(links[PRICES_NEEDED], [["Read Price List Details"], ["Check Invoice"]])
        # The change time is read before the prices: a change in between then counts as "changed since" later.
        self.assertEqual([links[name][0] for name in ("Read Price List Details", "Read Price List", "Pick Prices")],
                         [["Read Price List"], ["Pick Prices"], ["Check Invoice"]])
        wanted = lambda item: ok(run(PRICES_NEEDED, [j(item)], field="conditions.conditions.0.leftValue"))
        self.assertIs(wanted({"price_source": "price_list", "report_problem": None}), True)
        self.assertIs(wanted({"price_source": "price_list", "report_problem": "REPORT_EMPTY"}), False)
        self.assertIs(wanted({"report_problem": None}), False)
        item = j({"price_list_file_id": PRICE_LIST_ID})
        refs = {"Collect Report Rows": [item]}
        self.assertEqual(ok(run("Read Price List Details", [item], refs, field="url")),
                         "https://www.googleapis.com/drive/v3/files/" + PRICE_LIST_ID)
        self.assertEqual(ok(run("Read Price List", [item], refs, field="url")),
                         f"https://sheets.googleapis.com/v4/spreadsheets/{PRICE_LIST_ID}/values/'Prices'!A1%3AZ"
                         "?majorDimension=ROWS&valueRenderOption=UNFORMATTED_VALUE&dateTimeRenderOption=FORMATTED_STRING")
        for name in ("Read Price List Details", "Read Price List"):
            self.assertEqual(nodes[name]["parameters"]["method"], "GET", name)
            self.assertEqual(nodes[name]["parameters"]["nodeCredentialType"], "googleDriveOAuth2Api", name)

    def test_a_supplier_without_price_source_carries_nothing_new(self) -> None:
        with_list_id = settings(price_list_file_id="REPLACE_WITH_PRICE_LIST_FILE_ID")
        (item,) = ok(pair(thread(report_message(), invoice_message()), with_list_id))
        self.assertEqual([key for key in item["json"] if "price" in key], [])
        self.assertEqual(sorted(item["json"]["report_columns"]), ["code", "description", "qty", "unit_cost"])
        c = check_through(item["json"], invoice_text(), report_rows())
        self.assertEqual([key for key in c["json"] if "price" in key], [])
        self.assertEqual((c["json"]["result"], c["json"]["report_total_cents"]), ("MATCH", 31850))
        note = ok(decide(c))[1]
        self.assertEqual([key for key in note["json"]["upload"]["properties"] if "Price" in key or "Recheck" in key], [])
        self.assertIn("  Sales report total: 318.50", note_text(note))

    def test_settings_are_checked(self) -> None:
        bad = [list_settings(supplier=supplier_row(price_source=value)) for value in ("pricelist", "", None, True)]
        bad += [list_settings(price_list_file_id=value) for value in ("REPLACE_WITH_PRICE_LIST_FILE_ID", "", None, "a/b?c")]
        bad += [list_settings(supplier=list_supplier(report_columns=value)) for value in ([], {"code": []}, {"qty": []}, {"desc2": "x"})]
        for config in bad:
            result = pair(thread(report_message(), invoice_message()), config)
            self.assertFalse(result["ok"], config)
            self.assertTrue(result["error"].startswith("CONSIGN_SETTINGS_INVALID"), result)
        # The older settings row still works: its headers are used, its cost column is not.
        older = list_supplier(report_columns={"code": ["Item Code", "SKU"], "description": ["Description"],
                                              "qty": ["Qty Sold", "Quantity"], "unit_cost": ["Unit Cost"]})
        rows = [dict(row, **{"Unit Cost": 999}) for row in vendor_export()]
        self.assertEqual(list_checked(config=list_settings(supplier=older), rows=rows)["json"]["result"], "MATCH")

    def test_price_and_quantity_differences_name_the_item(self) -> None:
        for price, result in ((12.41, "MATCH"), (12.39, "MATCH"), (12.42, "MISMATCH"), (12.38, "MISMATCH")):
            one = [changed(GOODS, 0, qty=1)[0]]
            c = list_checked(text=goods_invoice(changed(one, 0, price=price)), rows=vendor_export(one))["json"]
            self.assertEqual((c["result"], c["reasons"]), (result, ["UNIT_COST_DIFFERS"] if result == "MISMATCH" else []), price)
        both = list_checked(text=goods_invoice(changed(GOODS, 1, qty=5, price=26.05)))
        self.assertEqual(both["json"]["reasons"], ["QTY_DIFFERS", "UNIT_COST_DIFFERS", "TOTAL_DIFFERS"])
        text = note_text(ok(decide(both))[1])
        self.assertIn("  FAKE0202 Camp Mug 300ml | 3 | 5 @ 26.05 | quantity differs, unit price differs from the price list", text)
        self.assertIn("Differing items (1):", text)

    def test_two_invoice_lines_of_one_item_are_each_checked(self) -> None:
        # 6.40 too much on one line and 6.40 too little on the other: the average and the total are right, the prices are not.
        lines = [("EC-TB-750-BL", "Bottle", 1, 18.80), ("EC-TB-750-BL", "Bottle", 1, 6.00)]
        good = [("EC-TB-750-BL", "Bottle", 1, 12.40), ("EC-TB-750-BL", "Bottle", 1, 12.40)]
        rows = vendor_export([changed(GOODS, 0, qty=2)[0]])
        self.assertEqual(list_checked(text=invoice_text(lines), rows=rows)["json"]["reasons"], ["UNIT_COST_DIFFERS"])
        self.assertEqual(list_checked(text=invoice_text(good), rows=rows)["json"]["result"], "MATCH")

    def test_the_total_tolerance_is_five_cents(self) -> None:
        # Each unit is 1 cent over (allowed); 5 units are 5 cents over (allowed), 6 units are not.
        for qty, reasons in ((5, []), (6, ["TOTAL_DIFFERS"])):
            goods = [changed(GOODS, 0, qty=qty)[0]]
            c = list_checked(text=goods_invoice(changed(goods, 0, price=12.41)), rows=vendor_export(goods))["json"]
            self.assertEqual(c["reasons"], reasons, qty)

    def test_the_price_of_the_sales_month_is_used(self) -> None:
        def month(report_month: str, price: float) -> dict:
            rows = price_rows() + [[SUPPLIER, "FAKE0201", 13, "2026-11"], [SUPPLIER, "fake 0201", "13.50", "2027-01", "rise"]]
            subject = SUBJECT.replace("Oct 2026", report_month)
            # The report is emailed on 3 March 2027, when all these months are over.
            answer = thread(report_message(subject=subject, when_ms=REPORT_MS + 120 * DAY_MS, attachments=(report_named(subject + ".xlsx"),)),
                            invoice_message(subject="RE: " + subject, when_ms=INVOICE_MS + 120 * DAY_MS))
            text = goods_invoice(changed(GOODS, 0, price=price), date="5 Mar 2027")
            return list_checked(answer=answer, sheet=price_sheet(rows), text=text)["json"]
        for report_month, price in (("Sep 2026", 12.40), ("Oct 2026", 12.40), ("Nov 2026", 13.00), ("Dec 2026", 13.00),
                                    ("Jan 2027", 13.50), ("Feb 2027", 13.50)):
            self.assertEqual(month(report_month, price)["result"], "MATCH", report_month)
        self.assertEqual(month("Oct 2026", 13.00)["reasons"], ["UNIT_COST_DIFFERS", "TOTAL_DIFFERS"])

    def test_an_item_without_a_price_cannot_be_checked(self) -> None:
        later = price_rows(GOODS[:2]) + price_rows(GOODS[2:], month="2026-11")
        other_vendor = price_rows(GOODS[:2]) + price_rows(GOODS[2:], vendor="Another Consignor")
        for rows in (price_rows(GOODS[:2]), later, other_vendor):
            c = list_checked(sheet=price_sheet(rows))
            self.assertEqual((c["json"]["result"], c["json"]["reasons"]), ("CANNOT_CHECK", ["PRICE_MISSING"]))
            self.assertIsNone(c["json"]["posting_lines"])
            items = ok(decide(c))
            text = note_text(items[1])
            self.assertIn("Items with no price in the price list for Oct 2026: FAKE0203", text)
            self.assertNotIn("FAKE0201", text)
            self.assertIn("Add the missing prices to the price list", "\n".join(items[0]["json"]["summary"]["notice"]["lines"]))
        self.assertEqual(list_checked(sheet=price_sheet([]))["json"]["price_missing"], [g[0] for g in GOODS])
        no_sku = vendor_export() + [{"Description": "Loose item", "Quantity": 1}]
        self.assertEqual(list_checked(rows=no_sku)["json"]["price_missing"], ["(no SKU) Loose item"])

    def test_report_rows_are_never_dropped_silently(self) -> None:
        for named_total in (changed(GOODS, 1, desc="Total Protection Case"), changed(GOODS, 1, sku="TOTAL-750")):
            sheet = price_sheet(price_rows(named_total))
            self.assertEqual(list_checked(rows=vendor_export(named_total), sheet=sheet)["json"]["report_line_count"], 3)
        blank_qty = vendor_export()
        del blank_qty[1]["Quantity"]
        self.assertEqual(list_checked(rows=blank_qty)["json"]["reasons"], ["REPORT_UNREADABLE"])
        no_sku_column = [{k: v for k, v in row.items() if k != "SKU"} for row in vendor_export()]
        self.assertEqual(list_checked(rows=no_sku_column)["json"]["reasons"], ["REPORT_COLUMNS_NOT_FOUND"])

    def test_returned_units_are_compared_too(self) -> None:
        goods = changed(GOODS, 2, qty=-1)
        c = list_checked(text=goods_invoice(goods), rows=vendor_export(goods))["json"]
        self.assertEqual((c["result"], c["posting_problem"]), ("MATCH", "REPORT_NUMBER_NOT_EXACT"))
        without = list_checked(text=goods_invoice(goods[:2]), rows=vendor_export(goods))["json"]
        self.assertEqual(without["reasons"], ["LINE_ONLY_ON_REPORT", "TOTAL_DIFFERS"])

    def test_a_damaged_price_list_stops_the_run(self) -> None:
        good = price_rows()
        cases = {
            "same vendor, item and month twice": good + [[SUPPLIER.upper(), " fake0201 ", 12.40, "2026-09"]],
            "no vendor": good + [["", "FAKE0204", 1, "2026-09"]], "no sku": good + [[SUPPLIER, "", 1, "2026-09"]],
            "no month": good + [[SUPPLIER, "FAKE0204", 1]], "no price": good + [[SUPPLIER, "FAKE0204", "", "2026-09"]],
            **{f"price {value!r}": good + [["Another Consignor", "FAKE0204", value, "2026-09"]]
               for value in (0, -1, "S$5.00", "1,200.00", "12.40.1", "1e2", 1.23456, "1.23456", True, "#N/A", 1e9)},
            **{f"month {value!r}": good + [[SUPPLIER, "FAKE0204", 1, value]]
               for value in ("2026-13", "2026-00", "2026-9", "Sep 2026", 202609, "2026-09-01")},
        }
        for name, rows in cases.items():
            result = self.pick(price_sheet(rows))
            self.assertFalse(result["ok"], name)
            self.assertRegex(result["error"], r"^CONSIGN_PRICE_LIST_INVALID: row 5 (vendor|sku|unit_price|from_month|repeats an earlier row)$", name)
        for headers in (["vendor", "sku", "unit_price"], ["vendor", "sku", "unit_price", "from_month", "SKU"], [], ["x"]):
            result = self.pick({"statusCode": 200, "body": {"values": [headers, *good]}})
            self.assertRegex(result["error"], r"^CONSIGN_PRICE_LIST_INVALID: header (vendor|sku|unit_price|from_month)$", headers)
        self.assertTrue(self.pick({"statusCode": 200, "body": {"range": "Prices!A1:Z1000"}})["error"]
                        .startswith("CONSIGN_PRICE_LIST_INVALID"))

    def test_header_order_blank_rows_and_notes_do_not_matter(self) -> None:
        rows = [["said by phone", "2026-09", sku, None, SUPPLIER.lower() + " ", str(price)] for _, sku, price, _ in price_rows()]
        rows.insert(1, [])
        rows.insert(2, ["only a remark"])
        sheet = price_sheet(rows, ["note", "From_Month", " SKU ", "", "Vendor", "unit_price"])
        self.assertEqual(list_checked(sheet=sheet)["json"]["result"], "MATCH")

    def test_a_price_list_that_cannot_be_read_stops_the_run(self) -> None:
        details = {"id": PRICE_LIST_ID, "modifiedTime": "2026-11-01T02:00:00.000Z", "trashed": False}
        for answer in ({"statusCode": 404, "body": {}}, {"statusCode": 200, "body": dict(details, trashed=True)},
                       {"statusCode": 200, "body": dict(details, modifiedTime="yesterday")}, {"statusCode": 200}):
            self.assertTrue(self.pick(price_sheet(), details=answer)["error"].startswith("CONSIGN_PRICE_LIST_READ_FAILED"), answer)
        for answer in ({"statusCode": 403, "body": {}}, {"statusCode": 200}, {"error": "timeout"}):
            self.assertTrue(self.pick(answer)["error"].startswith("CONSIGN_PRICE_LIST_READ_FAILED"), answer)
        # A list that was not read never falls back to a cost column.
        decision = ok(pair(thread(report_message(), invoice_message()), list_settings()))[0]["json"]
        rows = [dict(row, **{"Unit Cost": 1}) for row in vendor_export()]
        unread = dict(decision, invoice_ok=True, invoice_text=goods_invoice(), invoice_text_error=False, report_problem=None, report_rows=rows)
        self.assertTrue(run("Check Invoice", [j(unread)])["error"].startswith("CONSIGN_PRICE_LIST_READ_FAILED"))

    def pick(self, sheet: dict, **kw) -> dict:
        return pick_prices(j({"supplier": SUPPLIER, "month": "2026-10"}), sheet, **kw)


class PriceListMatchingTests(unittest.TestCase):
    """Our code, then our Description 2, then the description; never a guess between two items."""

    def test_hyphenated_supplier_codes_match_our_description_2(self) -> None:
        c = list_checked()["json"]
        self.assertEqual((c["result"], c["notes"]), ("MATCH", ["MATCHED_BY_DESC2"]))

    def test_our_own_code_comes_first(self) -> None:
        # The first item's Description 2 is the second item's code: the code wins.
        goods = [("FAKE0201", "Bottle", "FAKE-0202", 1, 10.00, "FAKE.0201"), ("FAKE0202", "Mug", "", 1, 20.00, "FAKE-0202")]
        c = list_checked(text=goods_invoice(goods), rows=vendor_export(goods), sheet=price_sheet(price_rows(goods)))["json"]
        self.assertEqual((c["result"], c["notes"]), ("MATCH", []), c)
        # The note names only the step that settled the line, also when the description agrees.
        text = invoice_text([(g[5], g[1], g[3], g[4]) for g in goods])
        self.assertEqual(list_checked(text=text, rows=vendor_export(goods), sheet=price_sheet(price_rows(goods)))["json"]["notes"], [])

    def test_description_is_the_last_resort(self) -> None:
        text = invoice_text([("ZZ-9" + str(i), g[1].upper(), g[3], g[4]) for i, g in enumerate(GOODS)])
        c = list_checked(text=text)["json"]
        self.assertEqual((c["result"], c["notes"]), ("MATCH", ["MATCHED_BY_DESCRIPTION"]))

    def test_a_shared_style_name_is_settled_by_the_description(self) -> None:
        # Description 2 is often one style name for every size, so it alone cannot say which item it is.
        goods = [("FAKE0301", "Trail Tee S", "TEE-1", 2, 30.00, "TEE1"), ("FAKE0302", "Trail Tee M", "TEE-1", 1, 32.00, "TEE1")]
        text = invoice_text([(g[5], g[1], g[3], g[4]) for g in goods])
        c = list_checked(text=text, rows=vendor_export(goods), sheet=price_sheet(price_rows(goods)))["json"]
        self.assertEqual(c["result"], "MATCH", c)
        self.assertNotIn("MATCHED_AS_GROUP", c["notes"])

    def test_items_that_cannot_be_told_apart_match_only_at_one_price(self) -> None:
        for second, result in ((30.00, "MATCH"), (32.00, "MISMATCH")):
            goods = [("FAKE0301", "Trail Tee S", "TEE-1", 2, 30.00, "TEE1"), ("FAKE0302", "Trail Tee M", "TEE-1", 1, second, "TEE1")]
            c = list_checked(text=goods_invoice(goods), rows=vendor_export(goods), sheet=price_sheet(price_rows(goods)))["json"]
            self.assertEqual(c["result"], result, second)
            self.assertEqual("MATCHED_AS_GROUP" in c["notes"], result == "MATCH")
        self.assertEqual(c["reasons"], ["LINE_ONLY_ON_REPORT", "LINE_ONLY_ON_INVOICE"])
        # One price, but one unit too many in all.
        goods = [("FAKE0301", "Trail Tee S", "TEE-1", 2, 30.00, "TEE1"), ("FAKE0302", "Trail Tee M", "TEE-1", 1, 30.00, "TEE1")]
        c = list_checked(text=goods_invoice(changed(goods, 1, qty=2)), rows=vendor_export(goods), sheet=price_sheet(price_rows(goods)))["json"]
        self.assertEqual([(d["item"], d["problem"], d["report_qty"], d["invoice_qty"]) for d in c["diffs"]],
                         [("FAKE0301 + FAKE0302 Trail Tee S", "QTY_DIFFERS", 3, 4)])

    def test_a_shared_line_never_hides_the_units_of_a_known_item(self) -> None:
        def result(goods, lines) -> dict:
            text = invoice_text([(code, desc, qty, 30.00) for code, desc, qty in lines])
            return list_checked(text=text, rows=vendor_export(goods), sheet=price_sheet(price_rows(goods)))["json"]

        def tees(*rows) -> list[tuple]:
            return [("FAKE030" + str(i), "Trail Tee " + name, "TEE-1", qty, 30.00, "") for i, (name, qty) in enumerate(rows, 1)]

        # Every bill has the right number of units and the right amount in all.
        cases = {
            "5 of S by our code, we report 3": (tees(("S", 3), ("M", 3)), [("FAKE0301", "Tee", 5), ("TEE1", "Tee", 1)],
                                                ("FAKE0301 Trail Tee S", 3, 5)),
            "the same on two lines": (tees(("S", 3), ("M", 3)), [("FAKE0301", "Tee", 3), ("FAKE0301", "Tee", 2), ("TEE1", "Tee", 1)],
                                      ("FAKE0301 Trail Tee S", 3, 5)),
            "5 that can only be the two S, we report 4": (tees(("S", 2), ("S", 2), ("M", 4)), [("TEE1", "Trail Tee S", 5), ("TEE1", "Tee", 3)],
                                                          ("FAKE0301 + FAKE0302 Trail Tee S", 4, 5)),
            "3 of S credited, 1 came back": (tees(("S", -1), ("M", 3)), [("FAKE0301", "Tee", -3), ("TEE1", "Tee", 5)],
                                             ("FAKE0301 Trail Tee S", -1, -3)),
        }
        for name, (goods, lines, found) in cases.items():
            with self.subTest(name):
                c = result(goods, lines)
                self.assertEqual((c["result"], c["reasons"]), ("MISMATCH", ["QTY_DIFFERS"]))
                self.assertEqual([(d["item"], d["report_qty"], d["invoice_qty"]) for d in c["diffs"]], [found])
        # As many as we report, or fewer with the rest on the shared line, is no difference.
        for lines in ([("FAKE0301", "Tee", 3), ("TEE1", "Tee", 3)], [("FAKE0301", "Tee", 2), ("TEE1", "Tee", 4)]):
            self.assertEqual(result(tees(("S", 3), ("M", 3)), lines)["result"], "MATCH", lines)
        returned = [("FAKE0301", "Tee", -1), ("TEE1", "Tee", 3)]
        self.assertEqual(result(tees(("S", -1), ("M", 3)), returned)["result"], "MATCH")

    def overlap(self, goods, lines) -> dict:
        text = invoice_text([(code, desc, qty, 30.00) for code, desc, qty in lines])
        return list_checked(text=text, rows=vendor_export(goods), sheet=price_sheet(price_rows(goods)))["json"]

    def test_lines_that_overlap_in_a_chain_are_checked_together(self) -> None:
        """#197 row 48. TEE-3 is the red style, TEE-1 the blue one; the description says only the size."""
        goods = [("FAKE0301", "Tee S", "TEE-3", 1, 30.00, ""), ("FAKE0302", "Tee L", "TEE-3", 1, 30.00, ""),
                 ("FAKE0303", "Tee L", "TEE-1", 2, 30.00, ""), ("FAKE0304", "Tee S", "TEE-1", 4, 30.00, "")]
        # 2 red and 3 of size L can only be red S, red L and blue L, of which we report 4.
        c = self.overlap(goods, [("TEE3", "Tee", 2), ("ZZ-9", "Tee L", 3), ("TEE1", "Tee", 3)])
        self.assertEqual((c["result"], c["reasons"], c["posting_lines"]), ("MISMATCH", ["QTY_DIFFERS"], None))
        self.assertEqual([(d["item"], d["report_qty"], d["invoice_qty"]) for d in c["diffs"]],
                         [("FAKE0301 + FAKE0302 + FAKE0303 Tee S", 4, 5)])
        # The same lines with units that fit.
        self.assertEqual(self.overlap(goods, [("TEE3", "Tee", 2), ("ZZ-9", "Tee L", 2), ("TEE1", "Tee", 4)])["result"], "MATCH")
        # A smaller set that is wrong by itself is named once, not again with every set around it.
        c = self.overlap(goods, [("TEE3", "Tee", 3), ("ZZ-9", "Tee L", 2), ("TEE1", "Tee", 3)])
        self.assertEqual([d["item"] for d in c["diffs"]], ["FAKE0301 + FAKE0302 Tee S"])

    def test_lines_are_joined_more_than_once(self) -> None:
        """This bill is only wrong for a set that takes two rounds of joining."""
        goods = [("FAKE0901", "Tee A", "TEE-0", 2, 30.00, ""), ("FAKE0902", "Tee B", "TEE-0", 2, 30.00, ""), ("FAKE0903", "Tee C", "TEE-0", 2, 30.00, ""),
                 ("FAKE0911", "Tee A", "TEE-1", 3, 30.00, ""), ("FAKE0912", "Tee B", "TEE-1", 3, 30.00, ""),
                 ("FAKE0922", "Tee B", "TEE-2", 4, 30.00, ""), ("FAKE0923", "Tee C", "TEE-2", 3, 30.00, "")]
        lines = [("ZZ-9", "Tee A", 1), ("FAKE0902", "Tee B", 2), ("ZZ-9", "Tee C", 3), ("TEE1", "Tee", 4), ("FAKE0911", "Tee A", 1),
                 ("TEE-2", "Tee B", 3), ("ZZ-9", "Tee B", 2), ("TEE2", "Tee", 3)]
        c = self.overlap(goods, lines)
        self.assertEqual((c["result"], c["reasons"]), ("MISMATCH", ["QTY_DIFFERS"]))

    def test_too_many_overlapping_lines_are_not_a_match(self) -> None:
        # Twelve styles in twelve sizes: more ways to join the lines than the check goes through.
        goods = [(f"FAKE{style:02d}{size:02d}", f"Tee {chr(65 + size)}", f"TEE-{style}", 2, 30.00, "")
                 for style in range(12) for size in range(12)]
        lines = [(f"TEE{style}", "Tee", 12) for style in range(12)] + [("ZZ-9", f"Tee {chr(65 + size)}", 12) for size in range(12)]
        c = self.overlap(goods, lines)
        self.assertEqual((c["result"], c["reasons"], c["posting_lines"]), ("CANNOT_CHECK", ["TOO_MANY_OVERLAPS"], None))
        # A difference that was found stays a MISMATCH.
        c = self.overlap(goods, [("TEE0", "Tee", 30), ("TEE1", "Tee", 1), ("TEE2", "Tee", 5)] + lines[3:])
        self.assertEqual((c["result"], c["reasons"]), ("MISMATCH", ["QTY_DIFFERS"]))

    def test_an_unknown_item_is_named_from_both_sides(self) -> None:
        c = list_checked(text=goods_invoice(changed(GOODS, 1, code="ZZ-99", desc="Something else")))["json"]
        self.assertEqual([(d["item"], d["problem"]) for d in c["diffs"]],
                         [("FAKE0202 Camp Mug 300ml", "LINE_ONLY_ON_REPORT"), ("ZZ-99 Consignor Something else", "LINE_ONLY_ON_INVOICE")])


class PriceListFilingTests(unittest.TestCase):
    T1, T2, T3 = ("2026-11-0%dT02:00:00.000Z" % day for day in (1, 6, 9))
    REF = "consign:Example_Consignor-INV-0042"

    def test_no_price_of_the_list_leaves_the_check(self) -> None:
        # Prices no invoice line shows, so any trace of them can only come from the list.
        odd = [(g[0], g[1], g[2], g[3], price, g[5]) for g, price in zip(GOODS, (17.77, 38.88, 119.99))]
        missing = price_sheet(price_rows(odd[:2]))
        for name, check in {"MISMATCH": list_checked(sheet=price_sheet(price_rows(odd))), "CANNOT_CHECK": list_checked(sheet=missing),
                            "TOTAL_ONLY": list_checked(sheet=price_sheet(price_rows(odd)), text=goods_invoice(amounts=[1.00, 2.00, 3.00]))}.items():
            items = ok(decide(check))
            total = sum(g[3] * g[4] for g in odd)
            shown = json.dumps([i["json"] for i in items]) + note_text(items[-1])
            for value in ("17.77", "38.88", "119.99", "1777", "3888", "11999", f"{total:.2f}", f"{total:,.2f}", str(round(total * 100))):
                self.assertNotIn(value, shown, (name, value))
        self.assertIn("price differs from the price list", note_text(ok(decide(list_checked(sheet=price_sheet(price_rows(odd)))))[1]))
        # Before filing, the only place that holds them is the posting lines of a MATCH.
        match = dict(list_checked()["json"], posting_lines=None)
        self.assertEqual((match["report_total_cents"], match["diffs"]), (None, []))
        self.assertNotIn("101.35", json.dumps(match))

    def test_the_note_says_which_price_list_was_used(self) -> None:
        note = ok(decide(list_checked(list_time=self.T1)))[1]
        self.assertIn("Prices: our price list, last changed 2026-11-01 10:00 SGT", note_text(note))
        self.assertIn("Our quantities at price list prices: not shown here", note_text(note))
        self.assertNotIn("Sales report total", note_text(note))
        properties = note["json"]["upload"]["properties"]
        self.assertEqual((properties["consignPriceListTime"], properties["consignRecheck"]), (self.T1, "0"))
        for key, value in properties.items():  # Google Drive's limit for one file property
            self.assertLessEqual(len(key + value), 124, key)

    def filed(self, prepared: list[dict], *more: dict) -> dict:
        answer = as_filed(prepared, "FIRST")
        for index, item in enumerate(more):
            answer["json"]["body"]["files"] += as_filed([item], "MORE%d" % index)["json"]["body"]["files"]
        return answer

    def test_a_changed_price_list_checks_a_filed_mismatch_again(self) -> None:
        wrong = price_sheet(price_rows(changed(GOODS, 0, price=11.40)))
        prepared = ok(decide(list_checked(sheet=wrong, list_time=self.T1)))
        self.assertTrue(prepared[1]["json"]["upload"]["name"].endswith("INV-0042 - MISMATCH.txt"))
        # The same list: nothing new, whatever the run finds.
        (same,) = ok(decide(list_checked(sheet=wrong, list_time=self.T1), self.filed(prepared)))
        self.assertEqual((same["json"]["store"], same["json"]["kind"], same["json"]["ref"]), (False, "CONSIGN_REVIEW", self.REF))
        # Still wrong after a first change, right after the second.
        first = ok(decide(list_checked(sheet=wrong, list_time=self.T2), self.filed(prepared)))
        self.assertEqual([i["json"]["kind"] for i in first], ["CHECK"])
        self.assertEqual(first[0]["json"]["summary"]["notice"]["ref"], self.REF + "-r1")
        self.assertTrue(first[0]["json"]["upload"]["name"].endswith("INV-0042 - MISMATCH-r1.txt"))
        (second,) = ok(decide(list_checked(list_time=self.T3), self.filed(prepared, first[0])))
        summary = second["json"]["summary"]
        self.assertEqual((summary["result"], summary["notice"]["kind"], summary["notice"]["ref"]), ("MATCH", "CONSIGN_MATCH", self.REF + "-r2"))
        self.assertEqual(summary["stored_invoice_id"], "FIRST0")
        self.assertIn("checked again with the price list as it is now", note_text(second))
        # The run stopped after that note, or the email is run again: the newest note counts, whatever Drive lists first.
        for order in (1, -1):
            answer = self.filed(prepared, first[0], second)
            answer["json"]["body"]["files"] = answer["json"]["body"]["files"][::order]
            (again,) = ok(decide(list_checked(list_time=self.T3), answer))
            self.assertEqual((again["json"]["store"], again["json"]["kind"], again["json"]["ref"], again["json"]["trial_result"]),
                             (False, "CONSIGN_MATCH", self.REF + "-r2", "MATCH"))

    def test_a_filed_match_stays_a_match(self) -> None:
        prepared = ok(decide(list_checked(list_time=self.T1)))
        later = list_checked(sheet=price_sheet(price_rows(changed(GOODS, 0, price=11.40))), list_time=self.T2)
        self.assertEqual(later["json"]["result"], "MISMATCH")
        (again,) = ok(decide(later, self.filed(prepared)))
        self.assertEqual((again["json"]["store"], again["json"]["kind"], again["json"]["ref"]), (False, "CONSIGN_MATCH", self.REF))

    def test_a_missing_price_is_checked_again_once_the_list_changed(self) -> None:
        prepared = ok(decide(list_checked(sheet=price_sheet(price_rows(GOODS[:1])), list_time=self.T1)))
        still = ok(decide(list_checked(sheet=price_sheet(price_rows(GOODS[:2])), list_time=self.T2), self.filed(prepared)))
        self.assertEqual(still[0]["json"]["summary"]["notice"]["ref"], self.REF + "-r1")
        (done,) = ok(decide(list_checked(list_time=self.T3), self.filed(prepared, still[0])))
        self.assertEqual((done["json"]["summary"]["result"], done["json"]["summary"]["notice"]["ref"]), ("MATCH", self.REF + "-r2"))

    def test_a_note_from_before_the_price_list_is_checked_again(self) -> None:
        sha, key = hashlib.sha256(PDF_BYTES).hexdigest(), SUPPLIER + "-INV-0042"
        for result, stored_again in (("MISMATCH", True), ("CANNOT_CHECK", True), ("MATCH", False)):
            answer = drive(stored("INVOICE", key, sha, result, ref=self.REF), stored("CHECK", key, sha, result, ref=self.REF))
            items = ok(decide(list_checked(), answer))
            self.assertIs(items[0]["json"]["store"], stored_again, result)

    def test_an_invoice_number_with_two_pdfs_never_becomes_a_match_by_itself(self) -> None:
        # Both PDFs of the number were filed; the price list changed, and either email is run again.
        for sha_copy, suffix in (("1", "-r1"), ("2", "-c2-r1")):
            check = list_checked(list_time=self.T2)
            key, sha = check["json"]["consign_key"], check["json"]["invoice_sha256"]
            other = "2" if sha_copy == "1" else "1"
            answer = drive(*[stored(kind, key, value, "MISMATCH", copy=copy, ref=self.REF) for kind in ("INVOICE", "CHECK")
                             for value, copy in ((sha, sha_copy), ("b" * 64, other))])
            (note,) = ok(decide(check, answer))
            summary = note["json"]["summary"]
            self.assertEqual((summary["result"], summary["notice"]["ref"]), ("MISMATCH", self.REF + suffix))
            self.assertIn("already filed for this supplier with a different PDF", note_text(note))

    def test_a_run_that_stopped_before_its_note_still_sees_the_other_pdf(self) -> None:
        # Drive holds the PDF of the stopped run, but no check note for it.
        first, second = list_checked(), list_checked(pdf=PDF_BYTES + b"another file")
        filed_first, filed_second = ok(decide(first)), ok(decide(second, self.filed(ok(decide(first)))))
        # The second PDF stopped; or the first one stopped, and is run again after the second came.
        for name, check, stopped, other, suffix in (("second PDF", second, filed_second, filed_first, "-c2"),
                                                    ("first PDF, run again later", first, filed_first, filed_second, "")):
            with self.subTest(name):
                (note,) = ok(decide(check, self.filed(stopped[:1], *other)))
                summary = note["json"]["summary"]
                self.assertEqual((summary["result"], summary["notice"]["kind"], summary["notice"]["ref"]),
                                 ("MISMATCH", "CONSIGN_REVIEW", self.REF + suffix))
                self.assertEqual(summary["stored_invoice_id"], "FIRST0")
                self.assertIn("already filed for this supplier with a different PDF", note_text(note))
        # Also when the check itself could not be done.
        unpriced = list_checked(pdf=PDF_BYTES + b"another file", sheet=price_sheet([]))
        (note,) = ok(decide(unpriced, self.filed(filed_second[:1], *filed_first)))
        self.assertEqual(note["json"]["summary"]["result"], "CANNOT_CHECK")
        self.assertIn("already filed for this supplier with a different PDF", note_text(note))
        # One PDF alone: the stopped run is finished as a MATCH.
        (note,) = ok(decide(first, self.filed(filed_first[:1])))
        self.assertEqual((note["json"]["summary"]["result"], note["json"]["summary"]["notice"]["ref"]), ("MATCH", self.REF))

    def test_notices_fit_the_accounts_service(self) -> None:
        for check in (list_checked(), list_checked(sheet=price_sheet([])), list_checked(text=goods_invoice(changed(GOODS, 1, qty=5, price=26.05)))):
            FilingTests.assert_notice_limits(self, ok(decide(check))[0]["json"]["summary"]["notice"])


class ErrorAlertTests(unittest.TestCase):
    """An email that stops: Note Stopped Email keeps a fixed code, Report Problems After Filing builds the one alert."""
    CODES = ["CONSIGN_SETTINGS_INVALID", "CONSIGN_GMAIL_READ_FAILED", "CONSIGN_GMAIL_ATTACHMENT_FAILED",
             "CONSIGN_DRIVE_SEARCH_FAILED", "CONSIGN_DRIVE_UPLOAD_FAILED", "CONSIGN_DRIVE_VERIFY_FAILED",
             "CONSIGN_TOO_MANY_COPIES", "CONSIGN_NOTICE_FAILED", "CONSIGN_PRICE_LIST_READ_FAILED",
             "CONSIGN_PRICE_LIST_INVALID", "CONSIGN_INTERNAL_FAULT", "CONSIGN_NO_RESULT"]
    ID, OTHER = "18f0a1b2c3d4e5f6", "18f0a1b2c3d4e7a7"
    LEAKY = f": {SUPPLIER} INV-0042 318.50 accounts@consignor.example.com"

    def code(self, given: dict) -> str:
        return ok(run(STOPPED, [j(given)], expression="stopped_code"))

    def report(self, returned: list[dict], ids: tuple = (ID,)) -> list[dict]:
        refs = {"Supplier Settings": [j({"id": value}) for value in ids]}
        return ok(run(REPORT, [j(item) for item in returned], refs, execution_id="1234"))

    def alert(self, error) -> dict:
        (item,) = self.report([{"gmail_message_id": self.ID, "stopped": True, "stopped_code": self.code({"error": error})}])
        return item["json"]["alert"]

    def test_each_stop_has_a_fixed_plain_line_and_no_amounts(self) -> None:
        alerts = [self.alert(code + self.LEAKY) for code in self.CODES]
        alerts.append(self.alert({"message": "CONSIGN_DRIVE_SEARCH_FAILED: HTTP 403"}))
        alerts.append(self.alert("TypeError: cannot read 318.50 of undefined"))
        for alert in alerts:
            self.assertEqual(alert["severity"], "ERROR")
            text = "\n".join(alert["lines"])
            for secret in (SUPPLIER, "INV-0042", "318.50", "@", self.ID):
                self.assertNotIn(secret, text)
            self.assertIn("...5f6", text)
            self.assertIn("execution: 1234.", text)
            self.assertNotIn("every invoice in this check was filed", text)
            self.assertNotIn("an unexpected error", text if alert["short"] != "unexpected_error" else "")
        self.assertEqual([a["short"] for a in alerts[:len(self.CODES)]], [c.lower() for c in self.CODES])
        self.assertEqual(alerts[-1]["short"], "unexpected_error")
        self.assertEqual({a["key"] for a in alerts}, {a["short"] + ":5f6" for a in alerts})  # row 121: the key names the emails
        # The input of a step that n8n could not run has no error in it.
        self.assertEqual(self.code({"statusCode": 200, "body": {}}), "consign_no_result")

    def test_one_alert_names_every_stopped_email_and_every_cause(self) -> None:
        done = {"gmail_message_id": "18f0a1b2c3d4e000", "label_problem": True, "trial_problem": False, "approval_problem": False}
        (item,) = self.report([{"gmail_message_id": self.ID, "stopped": True, "stopped_code": "consign_drive_search_failed"},
                               {"gmail_message_id": self.OTHER, "stopped": True, "stopped_code": "consign_notice_failed"}, done],
                              (self.ID, self.OTHER, done["gmail_message_id"]))
        alert = item["json"]["alert"]
        self.assertEqual((alert["key"], alert["short"]), ("run_failed:several_causes:5f6.7a7.000", "run_failed:several_causes"))
        text = "\n".join(alert["lines"])
        self.assertIn("Stopped: Gmail message(s) ending ...5f6. Cause: Google Drive could not be searched", text)
        self.assertIn("Stopped: Gmail message(s) ending ...7a7. Cause: the files are in Drive", text)
        self.assertIn("Gmail label or archive not done for Gmail message(s) ending ...000.", text)

    def test_an_email_that_did_not_come_back_finished_is_named(self) -> None:
        """#197 row 110: what comes back is a step's input when n8n could not run that step."""
        finished = {"gmail_message_id": self.ID, "label_problem": False, "trial_problem": False, "approval_problem": False}
        for name, item in (("nothing", None), ("the Gmail answer", {"statusCode": 200, "body": {}}),
                           ("the notice answer", {"outcome": "sent", "reason": ""}),
                           ("without the approval row's answer", {k: v for k, v in finished.items() if k != "approval_problem"}),
                           ("without its id", dict(finished, gmail_message_id=None)), ("ignored, without its id", {"route": "IGNORE"})):
            with self.subTest(name):
                (out,) = self.report([] if item is None else [item])
                self.assertEqual(out["json"]["alert"]["key"], "consign_no_result:5f6")
                self.assertIn("...5f6", "\n".join(out["json"]["alert"]["lines"]))
        self.assertEqual(self.report([finished]), [])
        self.assertEqual(self.report([{"route": "IGNORE", "ignore_reason": "INTERNAL_EMAIL", "gmail_id": self.ID}]), [])

    def test_alerts_pass_the_shared_senders_own_check(self) -> None:
        alerts = [self.alert(code + ": detail") for code in self.CODES + ["unexpected"]]
        many = [f"18f0a1b2c3d4e{i:03d}" for i in range(12)]
        (item,) = self.report([{"gmail_message_id": value, "stopped": True, "stopped_code": code.lower()}
                               for value, code in zip(many, self.CODES)]
                              + [{"gmail_message_id": self.ID, "label_problem": True, "trial_problem": True, "approval_problem": True,
                                  "approval_code": "AP_ROW_MISSING"}], (*many, self.ID))
        alerts.append(item["json"]["alert"])
        cases = [{"workflow": "sender", "node": "Validate Alert Request", "input": [j({
            "system": SYSTEM, "severity": alert["severity"], "key": alert["key"], "short": alert["short"],
            "lines": alert["lines"]})]} for alert in alerts]
        for result in run_cases(cases):
            (out,) = ok(result)
            self.assertIs(out["json"]["valid"], True, out)


class MissingResultTests(unittest.TestCase):
    """#197 row 110: no step takes its neighbour's input for a result. Whole runs: tests/test_consignment_whole_runs.py."""

    def test_a_step_that_got_no_result_stops_the_email(self) -> None:
        for given in ({}, {"statusCode": 200, "body": {}}, {"text": "x"}, {"Item Code": "XB-MUG-300", "Qty Sold": 1}):
            self.assertTrue(run("Check Invoice", [j(given)])["error"].startswith("CONSIGN_NO_RESULT"), given)
        for given in ({}, {"route": "CHECK"}, {"result": "OTHER"}):
            self.assertTrue(run("Decide What To File", [drive()], {"Check Invoice": [j(given)]})["error"].startswith("CONSIGN_NO_RESULT"), given)
        for given in ({}, {"outcome": "rejected", "reason": "x"}, {"notified": "true"}):
            self.assertTrue(run("Plan Gmail Labels", [j(given)])["error"].startswith("CONSIGN_NO_RESULT"), given)

    def test_the_branches_need_a_result(self) -> None:
        for step, yes, no in (("Is Invoice Email", [{"route": "CHECK"}, {"route": "NOTE_ONLY"}], [{"route": "IGNORE"}, {}, {"statusCode": 200}]),
                              ("Report Attached", [{"report": {"message_id": "x"}}], [{"report": None}, {}, {"text": "x"}]),
                              ("Notice To Send", [{"kind": "CONSIGN_MATCH", "ref": "x", "trial_result": "MATCH"}],
                               [{}, {"statusCode": 200, "body": {"files": []}}, {"kind": "CONSIGN_MATCH", "ref": "x"}]),
                              ("Approval Row Wanted", [{"approval_request": {"source": "CONSIGN"}}], [{"approval_request": None}, {}])):
            for given in yes + no:
                self.assertIs(ok(run(step, [j(given)], field="conditions.conditions.0.leftValue")), given in yes, (step, given))


if __name__ == "__main__":
    unittest.main()
