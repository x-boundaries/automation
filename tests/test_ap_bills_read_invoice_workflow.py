"""Offline contracts for AP Bills - Read Invoice (#197 row 25): one supplier file in, one fixed form out.

A small runner walks the committed export from its trigger to its last step: it follows the real connections,
evaluates the real expressions and runs the real Code nodes with Node. Only the outside world is played: Google
Drive's download, n8n's Extract From File, the AI service's streamed answer and the alert sub-workflow. The AI is never
called. Its answers here are written in the service's own stream format.

What Extract From File hands over follows n8n's source at tag n8n@3.6.4 (Extract From File 1.2: the stored value of a
cell, dates as ISO text, `{ row: [...] }` items with Header Row off). The number-format case is real output of that
library on a made-up workbook: Excel shows the barcode as 2E+12, the stored value has all 13 digits. An Excel error comes
out as an empty cell and, without the Range option, empty rows above the first filled one are left out: both were seen in
a closed n8n 3.6.4.

Every supplier, number, barcode and amount is invented. Nothing imports, activates or runs a live n8n workflow.
"""

from __future__ import annotations

import base64
import copy
from decimal import Decimal
import functools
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
WF = ROOT / "n8n-workflows"
READER = WF / "ap_bills_read_invoice.workflow.json"
OPS = WF / "ops_alert_email.workflow.json"
SHARED = WF / "shared" / "xb_bill_reader.js"
GENERATOR = WF / "scripts" / "generate_bill_reader_code.py"
RUNBOOK = ROOT / "docs" / "ap_bills_read_invoice.md"
FILE_ID = "FILE_ID_EXAMPLE_0001"
PDF_BYTES = b"%PDF-1.7 made-up invoice"
XLSX_BYTES = b"PK\x03\x04 [Content_Types].xml xl/workbook.xml xl/worksheets/sheet1.xml"

# The contract the stock bill check reads (plan of 24 Dec 2026, section 8). Slice D is built against these names.
FORM_KEYS = {"file_id", "sha256", "read_from", "document_type", "supplier_name", "registration_no", "invoice_no",
             "invoice_date", "due_date", "currency", "references", "lines", "charges", "goods_total", "discount_total",
             "tax_amount", "total", "printed_pieces", "problems"}
EXTRA_KEYS = {"schema", "outcome", "reason", "model", "printed", "problem_details", "rows_without_quantity"}
LINE_KEYS = {"no", "supplier_item", "barcode", "description", "colour", "size", "quantity", "unit", "unit_price",
             "discount", "amount", "order_ref"}

RUNNER = r"""
const fs = require('fs');
const crypto = require('crypto');
const [workflowPath, casesPath] = process.argv.slice(2);
const workflow = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const nodes = Object.fromEntries(workflow.nodes.map((n) => [n.name, n]));
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

async function run(c) {
  const done = {};
  const log = { http: [], alerts: [], ran: [] };
  let last = [];
  const $ = (name) => {
    if (!nodes[name]) throw new Error('no such node: ' + name);
    if (!(name in done)) throw new Error('node not executed: ' + name);
    return { first: () => done[name][0], all: () => done[name], item: done[name][0] };
  };
  const $execution = { id: 'EXEC1' };
  const value = (v, item) => {
    if (typeof v !== 'string' || !v.startsWith('=')) return v;
    const js = (code) => new Function('$json', '$', '$execution', 'return (' + code + ');')(item.json, $, $execution);
    const whole = /^=\{\{([\s\S]*)\}\}$/.exec(v);
    return whole && !whole[1].includes('}}') ? js(whole[1]) : v.slice(1).replace(/\{\{([\s\S]*?)\}\}/g, (_, code) => js(code));
  };
  const steps = {
    async code(node, items) {
      // n8n cannot run the step (no free runner, too slow, out of memory). With an error output it hands on what came in by
      // the normal output, and nothing by the error output (workflow-execute.ts at n8n@3.6.4); without one the run stops.
      if ((c.not_run || []).includes(node.name)) {
        if (!node.onError) throw new Error('n8n could not run the step');
        return [items];
      }
      const helpers = { getBinaryDataBuffer: async (i, key) => {
        if (!items[i].binary || !items[i].binary[key]) throw new Error('no binary: ' + key);
        return Buffer.from(items[i].binary[key].data, 'base64');
      } };
      const out = await new AsyncFunction('$input', '$', '$execution', node.parameters.jsCode)
        .call({ helpers }, { all: () => items, first: () => items[0] }, $, $execution);
      if (!Array.isArray(out) || out.some((i) => i.json === null || typeof i.json !== 'object')) throw new Error('bad items');
      return [out];
    },
    async set(node, items) {
      return [items.map((item) => ({
        json: { ...(node.parameters.includeOtherFields ? item.json : {}),
          ...Object.fromEntries(node.parameters.assignments.assignments.map((a) => [a.name, value(a.value, item)])) },
      }))];
    },
    async if(node, items) {
      const { conditions, combinator } = node.parameters.conditions;
      if (combinator !== 'and' || conditions.some((k) => k.operator.type !== 'boolean' || k.operator.operation !== 'equals')) throw new Error('IF not known');
      const yes = (item) => conditions.every((k) => {
        const left = value(k.leftValue, item);
        // A field that is not there is not true (filter-parameter.ts); only a step that could not run may leave one out.
        if (typeof left !== 'boolean' && !(c.not_run && left === undefined)) throw new Error('IF needs true or false');
        return left === k.rightValue;
      });
      return [items.filter(yes), items.filter((item) => !yes(item))];
    },
    async crypto(node, items) {
      const p = node.parameters;
      if (c.hash === 'fails') throw new Error('hash failed');
      if (p.action !== 'hash' || p.binaryData !== true) throw new Error('Crypto settings not known');
      // Once it has hashed a file, n8n's Crypto step does not pass that file on (CryptoV1.node.ts, binaryProcessed).
      return [items.map((item) => {
        if (!item.binary || !item.binary[p.binaryPropertyName]) throw new Error('no binary');
        return { json: { ...item.json, [p.dataPropertyName]:
          crypto.createHash(p.type).update(Buffer.from(item.binary[p.binaryPropertyName].data, 'base64')).digest(p.encoding) } };
      })];
    },
    async httpRequest(node, items) {
      const p = node.parameters;
      const { responseFormat, outputPropertyName = 'data', neverError, fullResponse } = p.options.response.response;
      if (neverError || fullResponse) throw new Error('this runner expects an error status to fail the step');
      const pairs = (list, item) => Object.fromEntries((list ? list.parameters : []).map((h) => [h.name, value(h.value, item)]));
      const request = { node: node.name, method: p.method, url: value(p.url, items[0]), query: pairs(p.queryParameters, items[0]),
        headers: pairs(p.headerParameters, items[0]), body: p.jsonBody ? JSON.parse(value(p.jsonBody, items[0])) : null };
      const replies = c.http[node.name] || [];
      let failure = 'no answer';
      for (let attempt = 0; attempt < (node.retryOnFail ? node.maxTries : 1); attempt += 1) {
        log.http.push(request);
        const reply = replies.shift();
        if (reply === undefined) throw new Error('unexpected call: ' + node.name);
        if (reply.error) { failure = reply.error; continue; }
        if (responseFormat === 'file') return [[{ json: {}, binary: { [outputPropertyName]: { data: reply.file, mimeType: 'application/octet-stream' } } }]];
        if (responseFormat === 'text') return [[{ json: { [outputPropertyName]: reply.text } }]];
        throw new Error('response format not known');
      }
      const error = new Error(failure);
      error.service = true;
      throw error;
    },
    async extractFromFile(node, items) {
      const p = node.parameters;
      if (!items[0].binary[p.binaryPropertyName]) throw new Error('no binary');
      if (p.operation === 'pdf') {
        if (c.pdf === 'locked') throw new Error('No password given');
        const out = { numpages: c.pdf.length, text: p.options.joinPages === false ? c.pdf : c.pdf.join('\n\n') };
        const keep = p.options.keepSource;
        return [[{ json: keep === 'json' || keep === 'both' ? { ...items[0].json, ...out } : out,
          binary: keep === 'binary' || keep === 'both' ? items[0].binary : {} }]];
      }
      if (p.operation !== 'xlsx' || node.typeVersion !== 1.2 || p.options.headerRow !== false || p.options.includeEmptyCells !== true) throw new Error('Excel settings not known');
      if (c.sheet === 'locked') throw new Error('File is password-protected');
      // One sheet, or several by name: n8n reads the named one, or the first.
      const sheets = Array.isArray(c.sheet) ? { INV: c.sheet } : c.sheet;
      const name = value(p.options.sheetName, items[0]) || Object.keys(sheets)[0];
      if (!sheets[name]) throw new Error('Spreadsheet does not contain sheet called "' + name + '"!');
      const { range = '' } = p.options;
      if (range !== '' && range !== '0') throw new Error('Excel range not known');
      const start = range === '0' ? 0 : Math.max(0, sheets[name].findIndex((row) => row.some((cell) => cell !== '')));
      const rows = sheets[name].slice(start).map((row) => ({ json: { row: row.map((cell) => (cell.excel_error ? '' : cell)) } }));
      return [rows.length || !node.alwaysOutputData ? rows : [{ json: {} }]];
    },
    async executeWorkflow(node, items) {
      const sent = Object.fromEntries(Object.entries(node.parameters.workflowInputs.value).map(([k, v]) => [k, value(v, items[0])]));
      log.alerts.push({ to: node.parameters.workflowId.value, sent });
      return [[{ json: c.alert_answer || { ok: true, outcome: 'sent', code: '' } }]];
    },
    // Combine by position (Merge v3): item 1 of each input becomes one item, with the fields and the files of both.
    async merge(node, first, second) {
      const p = node.parameters;
      if (node.typeVersion !== 3 || p.mode !== 'combine' || p.combineBy !== 'combineByPosition' || Object.keys(p.options).length) throw new Error('Merge settings not known');
      return [first.slice(0, second.length).map((item, i) => ({ json: { ...item.json, ...second[i].json }, binary: { ...item.binary, ...second[i].binary } }))];
    },
    async noOp(node, items) { return [items]; },
  };
  const waiting = {};
  async function go(name, given, input = 0) {
    const node = nodes[name];
    const kind = node.type.split('.').pop();
    if (!steps[kind]) throw new Error('step kind not known: ' + node.type);
    let inputs = [given];
    if (kind === 'merge') {
      waiting[name] = { ...waiting[name], [input]: given };
      if (!(waiting[name][0] && waiting[name][1])) return;
      inputs = [waiting[name][0], waiting[name][1]];
      delete waiting[name];
    }
    log.ran.push(name);
    let out;
    try {
      out = await steps[kind](node, ...inputs);
    } catch (error) {
      if (!/^continue(Error|Regular)Output$/.test(node.onError)) throw new Error(name + ': ' + error.message);
      if (/not known|unexpected call|not executed|no such node|expects/.test(error.message)) throw error;
      const failed = [{ json: { error: error.message } }];
      out = node.onError === 'continueErrorOutput' ? [[], failed] : [failed];
    }
    // n8n fills an empty first output when Always Output Data is on, so with an error output both branches would run.
    if (node.alwaysOutputData && node.onError === 'continueErrorOutput') throw new Error('Always Output Data with an error output is not known');
    done[name] = out[0];
    last = out.find((branch) => branch.length) || [];
    const links = ((workflow.connections[name] || {}).main || []);
    for (let i = 0; i < out.length; i += 1) {
      if (!out[i].length) continue;
      if (node.onError === 'continueErrorOutput' && i === out.length - 1 && !(links[i] || []).length) throw new Error('error output not wired: ' + name);
      for (const link of links[i] || []) await go(link.node, out[i], link.index);
    }
  }
  const trigger = workflow.nodes.find((n) => n.type.endsWith('.executeWorkflowTrigger'));
  const fields = trigger.parameters.workflowInputs.values.map((v) => v.name);
  const start = c.input.map((given) => ({ json: Object.fromEntries(fields.map((f) => [f, f in given ? given[f] : null])) }));
  done[trigger.name] = start;
  for (const link of workflow.connections[trigger.name].main[0]) await go(link.node, start);
  // n8n runs a half-filled Merge at the very end. Its empty output would then be the answer of the whole workflow.
  if (Object.keys(waiting).length) throw new Error('left waiting: ' + Object.keys(waiting));
  return { forms: last.map((item) => item.json), ...log };
}

(async () => {
  const results = [];
  for (const c of JSON.parse(fs.readFileSync(casesPath, 'utf8'))) {
    try { results.push(await run(c)); } catch (error) { results.push({ crashed: String(error.message) }); }
  }
  process.stdout.write(JSON.stringify(results));
})();
"""


def node_run(script: str, *args: str) -> str:
    node = shutil.which("node")
    if node is None:
        raise AssertionError("Node is required to run the committed workflow code")
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "run.js"
        path.write_text(script, encoding="utf-8")
        done = subprocess.run([node, str(path), *args], capture_output=True, encoding="utf-8", timeout=120, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-3000:])
    return done.stdout


def run_case(**case) -> dict:
    case.setdefault("input", [{"file_id": FILE_ID, "file_name": "INV 70001.pdf"}])
    case.setdefault("http", {})
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "cases.json"
        path.write_text(json.dumps([case]), encoding="utf-8")
        return json.loads(node_run(RUNNER, str(READER), str(path)))[0]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def ean13(first12: int) -> int:
    digits = [int(d) for d in "%012d" % first12]
    return first12 * 10 + (10 - sum(d * (3 if i % 2 else 1) for i, d in enumerate(digits)) % 10) % 10


CODE = [ean13(200000000000 + i) for i in range(300)]  # 200...: the range kept for in-store use, never a real product


# Excel ---------------------------------------------------------------------------------------------------------------

SHEET_HEAD = ["JAN", "Invoice#", "SC#", "Style#", "Name", "Color", "Size", "QTY.", "Unit", "Currency", "Unit Price", "Amount",
              "Currency", "Unit Price", "Amount", "-", "Online ", "SHOP"]


def sheet_row(i: int, invoice=70001, quantity=4, price=1500, amount=None, **other) -> list:
    row = dict(zip(range(len(SHEET_HEAD)), [
        CODE[i], invoice, 11400, 1100000 + i, "EXAMPLE JACKET M'S", "RD", "M", quantity, "PCS", "JPY", price,
        quantity * price if amount is None else amount, "", 0, 0, 0, 1, ""]))
    for name, value in other.items():
        row[SHEET_HEAD.index({"code": "JAN", "currency": "Currency", "name": "Name", "style": "Style#"}[name])] = value
    return list(row.values())


BLANK = [""] * len(SHEET_HEAD)
EXCEL_ERROR = {"excel_error": "#REF!"}  # a cell whose formula failed; typed as text it is just text


def total_row(quantity="", amount="") -> list:
    row = list(BLANK)
    row[7], row[11] = quantity, amount
    return row


def sheet_cells(**cells) -> list:
    """An otherwise empty row: c4=... fills column 4."""
    row = list(BLANK)
    for name, value in cells.items():
        row[int(name[1:])] = value
    return row


def read_sheet(rows, name="INV#70001.XLSX", data=XLSX_BYTES, layout=None, **case) -> dict:
    return run_case(input=[{"file_id": FILE_ID, "file_name": name, "layout": layout}], sheet=rows,
                    http={"Download File From Drive": [{"file": b64(data)}]}, **case)


# PDF -----------------------------------------------------------------------------------------------------------------

LINE = {"supplier_item": "", "barcode": "", "description": "", "colour": "", "size": "", "quantity": "", "unit": "ea",
        "unit_price": "", "discount": "", "amount": "", "order_ref": ""}


def line(item, quantity, price, amount, discount="", **other) -> dict:
    return {**LINE, "supplier_item": item, "description": "EXAMPLE " + item, "quantity": quantity, "unit_price": price,
            "amount": amount, "discount": discount, **other}


# Subtotal 1,079.50 already holds the freight and the free stand; the printed discount repeats the line discounts.
DRAFT = {
    "document_type": "invoice", "supplier_name": "Example Tools Inc", "registration_no": "", "invoice_no": "EXI70001",
    "invoice_date": "2026-09-16", "invoice_date_printed": "9/16/2026", "due_date": "2026-11-15",
    "due_date_printed": "11/15/2026", "currency": "USD", "several_invoices": False,
    "references": [{"label": "Order No.", "value": "SO-900001"}, {"label": "Customer PO", "value": "PO:900009"}],
    "lines": [line("830001", "3.00", "119.50", "358.50", "0.00"), line("830002", "10.00", "27.10", "271.00", "0.00"),
              line("370001", "2.00", "100.00", "0.00", "-200.00")],
    "charges": [{"kind": "freight", "description": "Freight Charge", "amount": "250.00"}],
    "goods_total": "1079.50", "discount_total": "-200.00", "tax_amount": "0.00", "total": "879.50", "printed_pieces": "",
}
PAGE = """1 of 1Page
SO-900001Order No.
9/16/2026Invoice Date
EXI70001Invoice No.
Freight Terms Customer PO Payment Terms Due Date
Delivered PO:900009 Net 60 Days 11/15/2026
830001 EXAMPLE 830001 3.00 ea 119.50 0.00 358.50
830002 EXAMPLE 830002 10.00 ea 27.10 0.00 271.00
370001 EXAMPLE 370001 2.00 ea 100.00 -200.00 0.00
Subtotal 1,079.50
Remit To: Example Tools Inc Currency: USD
Discount
-200.00
Freight Charge
250.00
Tax
0.00
Total 879.50"""


def draft(**changes) -> dict:
    return {**copy.deepcopy(DRAFT), **changes}


def answer(form, stop="end_turn", cut=None) -> dict:
    """The AI service's streamed answer, as its documentation gives it: a thinking block, then the form in pieces."""
    text = form if isinstance(form, str) else json.dumps(form)
    text = text[:cut]
    events = [{"type": "message_start", "message": {"id": "msg_example", "role": "assistant", "content": []}},
              {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
              {"type": "content_block_stop", "index": 0}, {"type": "ping"},
              {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}]
    events += [{"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": text[i:i + 500]}}
               for i in range(0, len(text), 500)]
    events += [{"type": "content_block_stop", "index": 1},
               {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 9}},
               {"type": "message_stop"}]
    return {"text": "".join("event: %s\ndata: %s\n\n" % (e["type"], json.dumps(e)) for e in events)}


BROKEN_OFF = {"text": 'event: message_start\ndata: {"type":"message_start","message":{}}\n\n'
                      'event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}\n\n'}


def read_pdf(first, second=None, pages=(PAGE,), name="EXI70001.pdf", data=PDF_BYTES, **case) -> dict:
    http = {"Download File From Drive": [{"file": b64(data)}], "Ask AI": first if isinstance(first, list) else [first]}
    if second is not None:
        http["Ask Stronger AI"] = second if isinstance(second, list) else [second]
    given = case.pop("input", {})
    return run_case(input=[{"file_id": FILE_ID, "file_name": name, **given}], http=http,
                    pdf=pages if isinstance(pages, str) else list(pages), **case)


def codes(form: dict) -> set:
    return {(d["code"], d["field"], d.get("line")) for d in form["problem_details"]}


class Case(unittest.TestCase):
    maxDiff = None

    def forms(self, result: dict) -> list[dict]:
        self.assertNotIn("crashed", result, result.get("crashed"))
        for form in result["forms"]:
            self.assertEqual(FORM_KEYS | EXTRA_KEYS, set(form))
            self.assertEqual("xb.bill_read.v1", form["schema"])
            self.assertEqual(FILE_ID, form["file_id"])
            for entry in form["lines"]:
                self.assertEqual(LINE_KEYS, set(entry))
                for field in ("quantity", "unit_price", "discount", "amount"):
                    self.assertRegex(entry[field], r"^$|^-?\d+(\.\d+)?$", field)
            for field in ("goods_total", "discount_total", "tax_amount", "total", "printed_pieces"):
                self.assertRegex(form[field], r"^$|^-?\d+(\.\d+)?$", field)
        return result["forms"]

    def one(self, result: dict) -> dict:
        forms = self.forms(result)
        self.assertEqual(1, len(forms))
        return forms[0]

    def check_alert(self, result: dict, step: str) -> None:
        """One alert with fixed words, which the real XB Ops Alert Email accepts."""
        self.assertEqual(1, len(result["alerts"]))
        alert = result["alerts"][0]
        self.assertEqual("REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", alert["to"])
        self.assertEqual("ap_approvals:bill_reader_" + step, alert["sent"]["key"])
        text = json.dumps(alert["sent"])
        for private in ("EXI70001", "Example Tools", "879.50", "secret words", FILE_ID):
            self.assertNotIn(private, text)
        code = next(n for n in json.loads(OPS.read_text(encoding="utf-8"))["nodes"] if n["name"] == "Validate Alert Request")
        script = ("const f = new Function('$input', %s); const item = { json: %s };"
                  "process.stdout.write(JSON.stringify(f({ all: () => [item], first: () => item })));"
                  % (json.dumps(code["parameters"]["jsCode"]), json.dumps({**alert["sent"], "report": None})))
        self.assertIs(True, json.loads(node_run(script))[0]["json"]["valid"], alert["sent"])


class ExcelTests(Case):
    def test_a_clean_file_is_read_by_its_headings_without_the_ai(self) -> None:
        result = read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1, quantity=2, price=9000), BLANK, total_row(6), BLANK])
        form = self.one(result)
        self.assertEqual(["Download File From Drive"], [call["node"] for call in result["http"]])
        self.assertEqual(("read", "spreadsheet", "invoice", "70001", "JPY"),
                         tuple(form[k] for k in ("outcome", "read_from", "document_type", "invoice_no", "currency")))
        self.assertEqual(hashlib.sha256(XLSX_BYTES).hexdigest(), form["sha256"])
        self.assertEqual({"no": 1, "supplier_item": "1100000", "barcode": str(CODE[0]), "description": "EXAMPLE JACKET M'S",
                          "colour": "RD", "size": "M", "quantity": "4", "unit": "PCS", "unit_price": "1500", "discount": "0",
                          "amount": "6000", "order_ref": "11400"}, form["lines"][0])
        self.assertEqual([{"label": "SC#", "value": "11400"}], form["references"])
        self.assertEqual(("24000", "", "6", []), tuple(form[k] for k in ("goods_total", "total", "printed_pieces", "problems")))

    def test_the_stored_value_keeps_the_barcode_and_the_cents(self) -> None:
        # Rows recorded from n8n's own Excel library on a made-up workbook (the barcode cell is displayed as 2E+12).
        rows = [["JAN", "Invoice#", "Date", "Style#", "Name", "Color", "Size", "QTY.", "Unit", "Currency", "Unit Price", "Amount", "-"],
                [2000000000015, 70001, "2026-11-05T00:00:00.000Z", 1100001, "EXAMPLE JACKET", "RD", "M", 4, "PCS", "USD", 131.35, 525.4, 0],
                [2000000000022, 70001, "2026-11-05T00:00:00.000Z", 1100001, "EXAMPLE JACKET", "RD", "L", 3, "PCS", "USD", 9.1, 27.299999999999997, 0],
                ["", "", "", "", "", "", "", 7, "", "", "", "", ""]]
        form = self.one(read_sheet(rows))
        self.assertEqual(["2000000000015", "2000000000022"], [entry["barcode"] for entry in form["lines"]])
        self.assertEqual(["525.40", "27.30"], [entry["amount"] for entry in form["lines"]])
        self.assertEqual(("2026-11-05", "552.70", []), (form["invoice_date"], form["goods_total"], form["problems"]))

    def test_moved_and_extra_columns_do_no_harm(self) -> None:
        plain = [SHEET_HEAD, sheet_row(0), sheet_row(1), total_row(8)]
        order = [16, 3, 11, 0, 1, 7, 10, 9, 8, 2, 4, 5, 6, 12, 13, 14, 15, 17]
        moved = [["Box"] + [row[i] for i in order] for row in plain]
        moved[1][0], moved[2][0], moved[3][0] = 1, "2-3", 99
        self.assertEqual(self.one(read_sheet(plain)), self.one(read_sheet(moved)))

    def test_a_title_block_above_the_headings_is_skipped(self) -> None:
        title = ["COMMERCIAL INVOICE"] + BLANK[1:]
        form = self.one(read_sheet([title, BLANK, SHEET_HEAD, sheet_row(0), SHEET_HEAD, sheet_row(1)]))
        self.assertEqual((2, []), (len(form["lines"]), form["problems"]))

    def test_unknown_headings_are_not_guessed(self) -> None:
        for change, field in (("QTY.", "quantity"), ("Invoice#", "invoice_no"), ("Amount", "amount")):
            with self.subTest(change):
                head = ["???" if cell == change else cell for cell in SHEET_HEAD]
                result = read_sheet([head, sheet_row(0)])
                form = self.one(result)
                self.assertEqual(("cannot_read", "headings_unknown", ["headings_unknown"], []),
                                 (form["outcome"], form["reason"], form["problems"], form["lines"]))
                self.assertIn(("headings_unknown", field, None), codes(form))
                self.assertEqual([], result["alerts"])
        self.assertEqual("cannot_read", self.one(read_sheet([]))["outcome"])

    def test_the_same_heading_twice_with_other_numbers_is_not_guessed(self) -> None:
        second = sheet_row(0)
        second[13], second[14] = 10.5, 42
        form = self.one(read_sheet([SHEET_HEAD, second]))
        self.assertEqual(("cannot_read", ["headings_unknown"]), (form["outcome"], form["problems"]))
        self.assertIn("heading_twice", {code for code, _, _ in codes(form)})

    def test_a_wrong_line_and_a_wrong_piece_count_are_caught(self) -> None:
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1, amount=6001), total_row(9)]))
        self.assertEqual(["line_sum_off", "pieces_off"], form["problems"])
        self.assertEqual({("line_sum_off", "amount", 2), ("pieces_off", "printed_pieces", None)}, codes(form))

    def test_a_printed_total_is_checked(self) -> None:
        rows = [SHEET_HEAD, sheet_row(0), sheet_row(1)]
        self.assertEqual([], self.one(read_sheet(rows + [total_row(8, 12000)]))["problems"])
        wrong = self.one(read_sheet(rows + [total_row(8, 12500)]))
        self.assertEqual((["total_off"], "12500", "12000"), (wrong["problems"], wrong["total"], wrong["goods_total"]))

    def test_freight_and_a_quantity_nobody_understands(self) -> None:
        freight, odd = list(BLANK), sheet_row(2, quantity="four")
        freight[4], freight[11] = "FREIGHT CHARGE", 800
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), freight, total_row(4, 6800)]))
        self.assertEqual([{"kind": "freight", "description": "FREIGHT CHARGE", "amount": "800"}], form["charges"])
        self.assertEqual([], form["problems"])
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), odd]))
        self.assertEqual((2, "", ["line_sum_off"]), (len(form["lines"]), form["lines"][1]["quantity"], form["problems"]))
        self.assertIn(("line_sum_off", "quantity", 2), codes(form))

    def test_an_amount_without_a_barcode_is_never_dropped(self) -> None:
        def row(**cells):
            out = list(BLANK)
            for name, value in cells.items():
                out[SHEET_HEAD.index({"code": "JAN", "invoice": "Invoice#", "style": "Style#", "name": "Name", "quantity": "QTY.",
                                      "price": "Unit Price", "amount": "Amount", "currency": "Currency", "other": "Online "}[name])] = value
            return out
        expense = row(code=0, invoice=70001, style=555000, name="EXTRA WORK", quantity=1, price=4321, amount=4321)
        for name, extra, lines, charges in (
                ("a line without a barcode", expense, [("EXTRA WORK", "1", "4321")], []),
                ("an amount and a name", row(name="EXTRA WORK", amount=700, currency="JPY"), [], [("other", "EXTRA WORK", "700")]),
                ("an amount and words in another column", row(other="Bank fee", amount=700), [], [("other", "Bank fee", "700")]),
                ("a price as well", row(name="Bank fee", price=700, amount=700), [], [("other", "Bank fee", "700")]),
                ("money taken off", row(name="Goodwill", amount=-700), [], [("other", "Goodwill", "-700")])):
            with self.subTest(name):
                form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), extra]))
                self.assertEqual(lines, [(e["description"], e["quantity"], e["amount"]) for e in form["lines"][1:]])
                self.assertEqual(charges, [(c["kind"], c["description"], c["amount"]) for c in form["charges"]])
                self.assertEqual([], form["problem_details"])
        # An item with an amount but no quantity is an incomplete line, and a line nobody can name says so.
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1, quantity="", amount=6000)]))
        self.assertEqual((str(CODE[1]), "", "6000"), tuple(form["lines"][1][k] for k in ("barcode", "quantity", "amount")))
        self.assertEqual({("line_sum_off", "quantity", 2)}, codes(form))
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), row(invoice=70001, quantity=1, price=50, amount=50)]))
        self.assertEqual((2, {("line_sum_off", "item", 2)}), (len(form["lines"]), codes(form)))

    def test_total_rows_are_not_lines_or_charges(self) -> None:
        def total(label, column, **cells):
            out = total_row(8, 12000)
            out[column] = label
            for index, value in cells.items():
                out[int(index[1:])] = value
            return out
        for name, last in (("no words", total("", 4)), ("only the currency", total("JPY", 9)), ("TOTAL", total("TOTAL", 0)),
                           ("under the names", total("Grand Total", 4)), ("a figure under the price", total("Total", 4, c10=3000)),
                           ("a word nobody listed", total("Summe", 16))):
            with self.subTest(name):
                form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1), last]))
                self.assertEqual((2, [], "12000", "8", []), (len(form["lines"]), form["charges"], form["total"], form["printed_pieces"], form["problems"]))
        # A wrong total stays a total, also when the row holds only the currency beside it.
        wrong = total("JPY", SHEET_HEAD.index("Currency"), c11=12500)
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1), wrong]))
        self.assertEqual(([], ["total_off"]), (form["charges"], form["problems"]))
        # A total row above the headings, as some of the supplier's files have it, is not a heading and not a line.
        form = self.one(read_sheet([total_row(8, 12000), SHEET_HEAD, sheet_row(0), sheet_row(1)]))
        self.assertEqual((2, []), (len(form["lines"]), form["problem_details"]))

    def test_rows_without_a_quantity_are_counted(self) -> None:
        rows = [SHEET_HEAD, sheet_row(0), *(sheet_row(i, quantity=q, amount=a) for i, q, a in ((1, "", ""), (2, 0, 0), (3, "-", ""), (4, "", 0)))]
        form = self.one(read_sheet(rows + [["MEN'S"] + BLANK[1:]]))
        self.assertEqual((1, 4, []), (len(form["lines"]), form["rows_without_quantity"], form["problem_details"]))
        self.assertEqual(0, self.one(read_sheet(rows[:2]))["rows_without_quantity"])

    def test_a_barcode_column_without_a_heading(self) -> None:
        head = ["" if cell == "JAN" else cell for cell in SHEET_HEAD]
        form = self.one(read_sheet([head, sheet_row(0), sheet_row(1), sheet_row(2, code=0)]))
        self.assertEqual([str(CODE[0]), str(CODE[1]), ""], [entry["barcode"] for entry in form["lines"]])
        # Other numbers in a column without a heading are not barcodes.
        form = self.one(read_sheet([head, sheet_row(0, code=55555), sheet_row(1, code=55555)]))
        self.assertEqual((["", ""], []), ([entry["barcode"] for entry in form["lines"]], form["problem_details"]))

    def test_each_line_names_its_order(self) -> None:
        head = [*SHEET_HEAD, "SC#", "SC#"]
        form = self.one(read_sheet([head, [*sheet_row(0), 0, 0], [*sheet_row(1), 11400, 0], [*sheet_row(2), 11500, 0]]))
        self.assertEqual(["11400", "11400", ""], [entry["order_ref"] for entry in form["lines"]])
        self.assertEqual({("order_ref_unclear", "order_ref", 3)}, codes(form))
        self.assertEqual(["11400", "11500"], [ref["value"] for ref in form["references"]])
        self.assertEqual([], form["problems"])

    def test_three_invoices_in_one_file_give_three_forms(self) -> None:
        rows = [SHEET_HEAD, sheet_row(0, 70002), sheet_row(1, 70001), sheet_row(2, 70002), sheet_row(3, 70003), total_row(16)]
        forms = self.forms(read_sheet(rows, "INV#70001_70002_70003.XLSX"))
        self.assertEqual([("70002", 2), ("70001", 1), ("70003", 1)], [(f["invoice_no"], len(f["lines"])) for f in forms])
        self.assertEqual([[], [], []], [f["problems"] for f in forms])
        forms = self.forms(read_sheet(rows[:-1] + [total_row(17)], "INV#70001_70002_70003.XLSX"))
        self.assertEqual([["pieces_off"]] * 3, [f["problems"] for f in forms])

    def test_one_item_on_two_lines_stays_two_lines(self) -> None:
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0, price=11170), sheet_row(0, price=5170)]))
        self.assertEqual([(1, "11170"), (2, "5170")], [(entry["no"], entry["unit_price"]) for entry in form["lines"]])

    def test_a_shortened_or_mistyped_barcode_stays_empty(self) -> None:
        for bad in ("2E+12", CODE[0] + 1, 2000000000000):
            with self.subTest(bad):
                form = self.one(read_sheet([SHEET_HEAD, sheet_row(0, code=bad)]))
                self.assertEqual("", form["lines"][0]["barcode"])
                self.assertIn(("barcode_not_read", "barcode", 1), codes(form))

    def test_a_sku_column_counts_as_barcode_only_when_it_holds_barcodes(self) -> None:
        head = ["Sku" if cell == "JAN" else cell for cell in SHEET_HEAD]
        self.assertEqual(str(CODE[0]), self.one(read_sheet([head, sheet_row(0)]))["lines"][0]["barcode"])
        entry = self.one(read_sheet([head, sheet_row(0, code='1100000"RD""M"')]))["lines"][0]
        self.assertEqual(("", "1100000"), (entry["barcode"], entry["supplier_item"]))

    def test_two_currencies_in_one_invoice_are_refused(self) -> None:
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1, currency="USD")]))
        self.assertEqual(("cannot_read", "several_currencies"), (form["outcome"], form["reason"]))

    def test_a_locked_or_foreign_file_says_cannot_read(self) -> None:
        self.assertEqual("file_locked_or_damaged", self.one(read_sheet("locked"))["reason"])
        for data in (b"PK\x03\x04 word/document.xml", b"Sku,Qty\n1,2", b""):
            with self.subTest(data):
                self.assertEqual(("cannot_read", "not_excel_or_pdf"),
                                 tuple(self.one(read_sheet([], data=data))[k] for k in ("outcome", "reason")))

    def test_a_second_sheet_is_named(self) -> None:
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0)], data=XLSX_BYTES + b" xl/worksheets/sheet2.xml"))
        self.assertEqual(([], {("more_sheets", "file", None)}), (form["problems"], codes(form)))

    def test_an_old_excel_file_always_says_that_one_sheet_was_read(self) -> None:
        old = bytes.fromhex("d0cf11e0a1b11ae1") + bytes(600)
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0)], name="INV#70001.XLS", data=old))
        self.assertEqual(("read", [], {("more_sheets", "file", None)}), (form["outcome"], form["problems"], codes(form)))
        named = self.one(read_sheet([SHEET_HEAD, sheet_row(0)], name="INV#70001.XLS", data=old, layout={"sheet": "Sheet1"}))
        self.assertEqual(set(), codes(named))

    def test_every_total_row_is_checked(self) -> None:
        two = [SHEET_HEAD, sheet_row(0), sheet_row(1)]  # 4 + 4 pieces, 6000 + 6000
        pieces, off = sheet_cells(c4="Total pieces", c7=8), ("total_off", "total", None)
        for name, rows, total, wanted in (
                ("amount and pieces in two rows", [*two, sheet_cells(c4="TOTAL", c11=12000), pieces], "12000", set()),
                ("a wrong amount above the pieces", [*two, sheet_cells(c4="TOTAL", c11=12500), pieces], "12500", {off}),
                ("a wrong amount without words", [*two, sheet_cells(c11=800), pieces], "800", {off}),
                ("the last total counts", [*two, sheet_cells(c4="Subtotal", c11=12000), sheet_cells(c4="FREIGHT", c11=800),
                                           sheet_cells(c4="TOTAL", c7=8, c11=12800)], "12800", set()),
                ("freight inside a higher total", [*two, sheet_cells(c4="FREIGHT", c11=800), sheet_cells(c4="Total", c11=12800),
                                                   sheet_cells(c4="Grand Total", c7=8, c11=12800)], "12800", set()),
                ("a total for each block", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="Subtotal", c7=4, c11=6000), sheet_row(1),
                                            sheet_cells(c4="Subtotal", c7=4, c11=6000), sheet_cells(c4="TOTAL", c7=8, c11=12000)], "12000", set()),
                ("a wrong block above a right total", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="Subtotal", c7=5, c11=6100), sheet_row(1),
                                                       sheet_cells(c4="TOTAL", c7=8, c11=12000)], "12000",
                 {("total_off", "sheet row 3", None), ("pieces_off", "sheet row 3", None)})):
            with self.subTest(name):
                form = self.one(read_sheet(rows))
                self.assertEqual((total, "8", wanted), (form["total"], form["printed_pieces"], codes(form)))
                self.assertEqual({code for code, _, _ in wanted}, set(form["problems"]))
        # The freight of the first block does not belong to the subtotal of the second one.
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_cells(c4="FREIGHT", c11=800), sheet_cells(c4="Subtotal", c11=6800),
                                    sheet_row(1), sheet_cells(c4="Subtotal", c11=6800), sheet_cells(c4="TOTAL", c11=12800)]))
        self.assertEqual({("total_off", "sheet row 6", None)}, codes(form))

    def test_a_row_is_named_as_excel_counts_it(self) -> None:
        above = [BLANK] * 3
        block = [SHEET_HEAD, sheet_row(0), sheet_cells(c4="Subtotal", c7=5, c11=6100), BLANK, sheet_row(1), sheet_cells(c4="TOTAL", c7=8, c11=12000)]
        self.assertEqual({("total_off", "sheet row 6", None), ("pieces_off", "sheet row 6", None)}, codes(self.one(read_sheet(above + block))))
        form = self.one(read_sheet([*above, SHEET_HEAD, sheet_row(0), sheet_row(1, invoice="")]))
        self.assertEqual({("invoice_number_missing", "invoice_no", 6)}, codes(form))

    def test_the_total_of_a_file_with_several_invoices_is_checked(self) -> None:
        rows = [SHEET_HEAD, sheet_row(0, 70001), sheet_row(1, 70002)]
        pieces = sheet_cells(c4="Total pieces", c7=8)
        for name, more, wanted in (
                ("right", [sheet_cells(c4="TOTAL", c11=12000), pieces], set()),
                ("wrong", [sheet_cells(c4="TOTAL", c11=99999), pieces], {("total_off", "total", None)}),
                ("a charge without an invoice number", [sheet_cells(c4="FREIGHT", c11=800), sheet_cells(c4="TOTAL", c11=12800)],
                 {("total_off", "charges", None)})):
            with self.subTest(name):
                forms = self.forms(read_sheet(rows + more, "x.XLSX"))
                self.assertEqual([wanted] * 2, [codes(form) for form in forms])
                self.assertEqual([sorted({code for code, _, _ in wanted})] * 2, [form["problems"] for form in forms])
        # An invoice that could not be read gives an empty form: what is wrong with the file stands on the others.
        mixed = [*rows, sheet_row(2, 70001, currency="USD"), sheet_cells(c4="TOTAL", c11=99999)]
        refused, read = self.forms(read_sheet(mixed, "x.XLSX"))
        self.assertEqual(("several_currencies", [], []), (refused["reason"], refused["problems"], refused["problem_details"]))
        self.assertEqual({("total_off", "total", None)}, codes(read))

    def test_a_cell_nobody_understands_is_named(self) -> None:
        """An empty field means "not in the file", so a cell that is there but was not understood must be named."""
        dated = [*SHEET_HEAD, "Invoice Date"]
        due = [*SHEET_HEAD, "Due Date"]
        plain = [SHEET_HEAD, sheet_row(0, currency="")]
        for name, rows, field, wanted in (
                ("US$ as currency", [SHEET_HEAD, sheet_row(0, currency="US$")], "currency", "currency"),
                ("a sign beside the total", [*plain, sheet_cells(c9="US$", c11=6000)], "currency", "currency"),
                ("two currencies beside the totals", [*plain, sheet_cells(c4="TOTAL", c9="JPY", c11=6000),
                                                      sheet_cells(c4="TOTAL", c9="USD", c11=6000)], "currency", "currency"),
                ("a typed date", [dated, [*sheet_row(0), "05/11/2026"]], "invoice_date", "invoice_date"),
                ("a date that does not exist", [dated, [*sheet_row(0), "2026-13-45"]], "invoice_date", "invoice_date"),
                ("two dates", [dated, [*sheet_row(0), "2026-11-05"], [*sheet_row(1), "2026-11-06"]], "invoice_date", "invoice_date"),
                ("a typed due date", [due, [*sheet_row(0), "end of November 2026"]], "due_date", "due_date"),
                ("a total with its currency", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL", c11="JPY 6,000")], "total", "total"),
                ("an Excel error as total", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL", c11=EXCEL_ERROR)], "total", "total"),
                ("an Excel error pasted as text", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL", c11="#REF!")], "total", "total"),
                ("a total inside its label", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL JPY 6,000")], "total", "total"),
                ("a total in another column", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="Amount due", c17=6000)], "total", "total"),
                ("a total under the price", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL", c10=6000)], "total", "total"),
                ("two rows without their total", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="Subtotal"), sheet_cells(c4="TOTAL", c11="JPY 6,000")],
                 "total", "total"),
                ("a total too long to be exact", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL", c11=1e22)], "total", "total"),
                ("pieces with their unit", [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL", c7="4 PCS")], "printed_pieces", "printed_pieces")):
            with self.subTest(name):
                form = self.one(read_sheet(rows))
                self.assertEqual(("read", "", {("not_read", wanted, None)}), (form["outcome"], form[field], codes(form)))
        # What was understood, or is really not there, is not named.
        beside = self.one(read_sheet([*plain, sheet_cells(c4="TOTAL", c9="JPY", c11=6000)]))
        self.assertEqual(("JPY", set()), (beside["currency"], codes(beside)))
        label = self.one(read_sheet([*plain, sheet_cells(c7="PCS", c9="TOTAL", c11=6000)]))
        self.assertEqual(("", "6000.00", set()), (label["currency"], label["total"], codes(label)))
        # A word like Total without a number is only a title when another row has the total, and an item may be called Total.
        for rows in ([sheet_cells(c4="Total"), sheet_cells(c4="Grand total", c11=6000)], [sheet_row(1, name="TOTAL JACKET", quantity="", amount="")]):
            self.assertEqual(set(), codes(self.one(read_sheet([SHEET_HEAD, sheet_row(0), *rows]))))
        # The runbook names what stays unseen: pieces that are an Excel error, and the amount of a total row that has its pieces.
        for row in (sheet_cells(c4="TOTAL", c7=EXCEL_ERROR, c11=6000), sheet_cells(c4="TOTAL", c7=4, c11=EXCEL_ERROR)):
            self.assertEqual(set(), codes(self.one(read_sheet([SHEET_HEAD, sheet_row(0), row]))))

    def test_an_amount_due_is_a_total_not_a_charge(self) -> None:
        two = [SHEET_HEAD, sheet_row(0), sheet_row(1)]
        for words in ("Amount due", "BALANCE  DUE:", "Amount payable"):
            for amount, wanted in ((12000, []), (12500, ["total_off"])):
                with self.subTest(words=words, amount=amount):
                    form = self.one(read_sheet([*two, sheet_cells(c4=words, c11=amount)]))
                    self.assertEqual(([], str(amount), wanted), (form["charges"], form["total"], form["problems"]))

    def test_a_second_currency_is_named(self) -> None:
        two, note = [SHEET_HEAD, sheet_row(0), sheet_row(1)], {("currency_unsure", "currency", None)}
        for name, rows, wanted in (
                ("beside the total", [sheet_cells(c4="TOTAL", c9="USD", c11=12000)], note),
                ("a sign beside the total", [sheet_cells(c4="TOTAL", c9="US$", c11=12000)], note),
                ("beside a charge", [sheet_cells(c4="FREIGHT", c9="USD", c11=800)], note),
                ("the same one", [sheet_cells(c4="FREIGHT", c9="jpy", c11=800), sheet_cells(c4="TOTAL", c9="jpy", c11=12800)], set())):
            with self.subTest(name):
                form = self.one(read_sheet([*two, *rows]))
                self.assertEqual(("JPY", wanted, []), (form["currency"], codes(form), form["problems"]))

    def test_a_sign_of_the_same_currency_is_not_a_second_one(self) -> None:
        euro = [SHEET_HEAD, sheet_row(0, currency="EUR"), sheet_cells(c4="TOTAL", c9="\u20ac", c11=6000)]
        yen = [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL", c9="\u00a5", c11=6000)]
        for name, rows in (("euro", euro), ("yen", yen)):
            with self.subTest(name):
                self.assertEqual(set(), codes(self.one(read_sheet(rows))))
        other = [SHEET_HEAD, sheet_row(0), sheet_cells(c4="TOTAL", c9="\u20ac", c11=6000)]
        self.assertEqual({("currency_unsure", "currency", None)}, codes(self.one(read_sheet(other))))

    def test_the_word_total_may_stand_under_pieces_unit_or_currency(self) -> None:
        for cells in ({"c7": "TOTAL"}, {"c8": "TOTAL"}, {"c9": "TOTAL"}):
            with self.subTest(cells):
                form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1), sheet_cells(**cells, c11=EXCEL_ERROR)]))
                self.assertEqual({("not_read", "total", None)}, codes(form))

    def test_other_words_for_the_total_are_not_a_charge(self) -> None:
        for word in ("Totals", "TOTALE", "Invoice total", "Net total", "Net amount due", "Order total", "Final total"):
            with self.subTest(word):
                form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1), sheet_cells(c4=word, c11=12000)]))
                self.assertEqual(([], "12000", []), (form["charges"], form["total"], form["problems"]))

    def test_a_total_of_something_else_is_no_missing_total(self) -> None:
        two = [SHEET_HEAD, sheet_row(0), sheet_row(1)]
        for cells in ({"c4": "Total cartons: 5"}, {"c4": "Total weight (kg)", "c17": 25}):
            with self.subTest(cells):
                self.assertEqual(set(), codes(self.one(read_sheet([*two, sheet_cells(**cells)]))))

    def test_a_missing_total_is_named_once_and_only_for_money(self) -> None:
        two = [SHEET_HEAD, sheet_row(0), sheet_row(1)]
        # An order without an amount column has no money total to miss.
        head, one = [h for h in SHEET_HEAD if h != "Amount"], sheet_row(0)
        order = [head, [one[i] for i, h in enumerate(SHEET_HEAD) if h != "Amount"], ["", "", "", "", "TOTAL"] + [""] * (len(head) - 5)]
        self.assertEqual(set(), codes(self.one(read_sheet(order, layout={"document_type": "order_confirmation"}))))
        # A subtotal without a number beside a total nobody could read: one note, not two.
        form = self.one(read_sheet([*two, sheet_cells(c4="Subtotal"), sheet_cells(c4="TOTAL", c11="JPY 12,000")]))
        self.assertEqual(1, len(form["problem_details"]))
        # A row with only the pieces does not stand in for the money total.
        form = self.one(read_sheet([*two, sheet_cells(c4="TOTAL PIECES", c7=8), sheet_cells(c4="TOTAL", c11=EXCEL_ERROR)]))
        self.assertEqual({("not_read", "total", None)}, codes(form))

    def test_a_line_without_an_invoice_number_is_refused(self) -> None:
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1, invoice="")]))
        self.assertEqual(("cannot_read", "invoice_number_missing", []), (form["outcome"], form["reason"], form["lines"]))
        self.assertEqual({("invoice_number_missing", "invoice_no", 3)}, codes(form))

    def test_a_minus_sum_is_a_credit_note(self) -> None:
        form = self.one(read_sheet([SHEET_HEAD, sheet_row(0, quantity=-2), sheet_row(1, quantity=1)]))
        self.assertEqual(("credit_note", "-1500", []), (form["document_type"], form["goods_total"], form["problems"]))

    def test_the_same_file_gives_the_same_form(self) -> None:
        rows = [SHEET_HEAD] + [sheet_row(i) for i in range(200)] + [total_row(800)]
        first, second = self.one(read_sheet(rows)), self.one(read_sheet(rows))
        self.assertEqual(json.dumps(first), json.dumps(second))
        self.assertEqual((200, "1200000", []), (len(first["lines"]), first["goods_total"], first["problems"]))


class LayoutTests(Case):
    """The caller names the headings of a sheet whose own headings mislead."""

    # A staff order sheet: "Unit" holds the price, "Unit Price SGD" is another price, and there is no amount column.
    STAFF = ["ITEMCODE", "Style#", "Name", "Color", "Size", "Qty", "Unit", "Unit Price SGD"]
    STAFF_LAYOUT = {"document_type": "order_confirmation", "headings": {"barcode": "Itemcode", "unit_price": "Unit"}}

    def staff(self, *rows, layout=None, name="SC99001_v4.xlsx"):
        return read_sheet([self.STAFF, *rows], name, layout=layout or self.STAFF_LAYOUT)

    def test_an_order_sheet_with_misleading_headings(self) -> None:
        form = self.one(self.staff([CODE[0], 1100000, "EXAMPLE JACKET", "RD", "M", 4, 8170, 70.5],
                                   ["", 1100001, "EXAMPLE CAP", "BK", "", 6, 640, 5.5], ["", "", "", "", "", 10, "", ""]))
        self.assertEqual(("read", "order_confirmation", "", "", "", "10", []),
                         tuple(form[k] for k in ("outcome", "document_type", "invoice_no", "goods_total", "total", "printed_pieces", "problems")))
        self.assertEqual([(str(CODE[0]), "4", "8170.00", "", ""), ("", "6", "640.00", "", "")],
                         [tuple(e[k] for k in ("barcode", "quantity", "unit_price", "unit", "amount")) for e in form["lines"]])
        self.assertEqual([], form["problem_details"])

    def test_notes_under_the_total_are_not_lines(self) -> None:
        item = [CODE[0], 1100000, "EXAMPLE JACKET", "RD", "M", 4, 8170, 70.5]
        notes = [["", "", "", "", "TOTAL", 4, "", ""], ["", "", "", "", "FOB JPY", 32680, "", ""], ["", "", "", "", "FOB SGD @110", 297.1, "", ""]]
        form = self.one(self.staff(item, *notes))
        self.assertEqual((1, "4", []), (len(form["lines"]), form["printed_pieces"], form["problem_details"]))
        # Above the total such a row may be an order line, so it is kept and named.
        form = self.one(self.staff(item, ["", "", "", "", "L", 2, "", ""]))
        self.assertEqual((2, {("line_sum_off", "item", 2), ("line_sum_off", "unit_price", 2)}), (len(form["lines"]), codes(form)))

    def test_without_the_layout_the_same_sheet_is_not_read(self) -> None:
        form = self.one(read_sheet([self.STAFF, [CODE[0], 1100000, "EXAMPLE JACKET", "RD", "M", 4, 8170, 70.5]]))
        self.assertEqual("headings_unknown", form["reason"])

    def test_nine_orders_on_another_sheet(self) -> None:
        head = ["SO No.", "PO Number", "GTIN", "Generic Article Number", "Open Confirmed Quantity", "Unit price", "Line Value (USD)"]
        rows = [[1500001 + i // 2, 6001000 + i, CODE[i], "EX%03d" % i, 2, 10.5, 21] for i in range(18)]
        layout = {"document_type": "order_confirmation", "sheet": "Sheet1", "headings": {
            "order_ref": "SO No.", "quantity": ["Confirmed Quantity", "Open Confirmed Quantity"], "supplier_item": "Generic Article Number",
            "amount": "Line Value (USD)"}}
        sheets = {"Sheet2": [["Pivot"], ["Grand Total", 36]], "Sheet1": [head, *rows]}
        form = self.one(read_sheet(sheets, "Order Confirmation.xlsx", XLSX_BYTES + b" xl/worksheets/sheet2.xml", layout))
        self.assertEqual((18, 9, "378.00", []), (len(form["lines"]), len({e["order_ref"] for e in form["lines"]}), form["goods_total"], form["problem_details"]))
        self.assertEqual("1500001", form["lines"][1]["order_ref"])
        gone = self.one(read_sheet(sheets, layout={**layout, "sheet": "Sheet9"}))
        self.assertEqual(("cannot_read", "sheet_not_found"), (gone["outcome"], gone["reason"]))

    def test_an_order_form_with_unordered_rows(self) -> None:
        head = ["XB", "ITEM NO", "DESCRIPTION", "UPC", "MSRP", "Partner Price", "TOTAL"]
        rows = [["2", "900101", "TOOL", "020000000015", "$300.00", 151.25, 302.5]]
        rows += [["", "9002%02d" % i, "TOOL", "", "$10.00", 5, 0] for i in range(7)]
        form = self.one(read_sheet([["ORDER FORM"], head, *rows], "Order.xlsx", layout={"document_type": "order_confirmation", "headings": {
            "quantity": "XB", "unit_price": "Partner Price", "amount": "TOTAL"}}))
        self.assertEqual((1, 7, "020000000015", "302.50", []), (len(form["lines"]), form["rows_without_quantity"], form["lines"][0]["barcode"],
                                                              form["goods_total"], form["problem_details"]))

    def test_an_invoice_keeps_its_rules_with_a_layout(self) -> None:
        head = ["Invoice No.", "Invoice Description", "UPC", "Qty", "Selling Price (USD)", "Unit Price (SGD)"]
        layout = {"headings": {"description": "Invoice Description", "unit_price": "Selling Price (USD)", "amount": ""}}
        rows = [[4417, "JACKET", CODE[0], 4, 30.25, 50], ["", "TOTAL", "", 4, 121, 200]]
        # An invoice still needs its amounts: a layout cannot switch the sum check off.
        self.assertIn(("headings_unknown", "amount", None), codes(self.one(read_sheet([head, *rows], layout=layout))))
        order = self.one(read_sheet([head, *rows], layout={**layout, "document_type": "order_confirmation"}))
        self.assertEqual((1, "4", "30.25", "", []), (len(order["lines"]), order["printed_pieces"], order["lines"][0]["unit_price"],
                                                     order["currency"], order["problem_details"]))

    def test_a_named_heading_must_be_there(self) -> None:
        layout = {**self.STAFF_LAYOUT, "headings": {**self.STAFF_LAYOUT["headings"], "colour": "Colour name"}}
        form = self.one(self.staff([CODE[0], 1100000, "X", "RD", "M", 4, 8170, 70.5], layout=layout))
        self.assertEqual(("cannot_read", {("headings_unknown", "colour", None)}), (form["outcome"], codes(form)))

    def test_a_wrong_layout_is_a_failure(self) -> None:
        for layout in ({"headings": {"prise": "Unit"}}, {"headings": {"prise": ""}}, {"headings": {"unit_price": 5}}, {"document_type": "order"}, {"heading": {}},
                       {"headings": ["Unit"]}, {"sheet": 2}, "staff", []):
            with self.subTest(layout):
                result = read_sheet([SHEET_HEAD, sheet_row(0)], layout=layout)
                self.assertEqual(("failed", "reader"), tuple(self.one(result)[k] for k in ("outcome", "reason")))
                self.assertEqual("ap_approvals:bill_reader_reader", result["alerts"][0]["sent"]["key"])
        self.assertEqual("read", self.one(read_sheet([SHEET_HEAD, sheet_row(0)], layout={}))["outcome"])


class PdfTests(Case):
    def test_a_clean_invoice_takes_one_call_to_the_cheaper_model(self) -> None:
        result = read_pdf(answer(DRAFT))
        form = self.one(result)
        self.assertEqual(["Download File From Drive", "Ask AI"], [call["node"] for call in result["http"]])
        self.assertEqual(("read", "text", "EXI70001", "2026-09-16", "2026-11-15", "USD", []),
                         tuple(form[k] for k in ("outcome", "read_from", "invoice_no", "invoice_date", "due_date", "currency", "problems")))
        # Goods, freight, discount and tax stay apart; the repeated line discount is not taken off twice.
        self.assertEqual(("629.50", "0.00", "0.00", "879.50"),
                         tuple(form[k] for k in ("goods_total", "discount_total", "tax_amount", "total")))
        self.assertEqual([{"kind": "freight", "description": "Freight Charge", "amount": "250.00"}], form["charges"])
        self.assertEqual(("200.00", "0.00"), (form["lines"][2]["discount"], form["lines"][2]["amount"]))
        self.assertEqual({"goods_total": "1079.50", "discount_total": "-200.00"}, form["printed"])

    def test_what_the_ai_service_is_asked(self) -> None:
        result = read_pdf(answer(DRAFT))
        drive, ask = result["http"]
        self.assertEqual("https://www.googleapis.com/drive/v3/files/" + FILE_ID, drive["url"])
        self.assertEqual({"alt": "media", "supportsAllDrives": "true"}, drive["query"])
        self.assertEqual("https://api.anthropic.com/v1/messages", ask["url"])
        self.assertEqual("2026-10-21", ask["headers"]["anthropic-version"])
        body = ask["body"]
        self.assertEqual(("claude-haiku-5-5", True), (body["model"], body["stream"]))
        self.assertGreaterEqual(body["max_tokens"], 64000)
        document, question = body["messages"][0]["content"]
        self.assertEqual(PDF_BYTES, base64.b64decode(document["source"]["data"]))
        self.assertEqual({"type": "text"}, {k: v for k, v in question.items() if k != "text"})
        self.assertFalse({"tools", "tool_choice", "temperature", "thinking"} & set(body))
        self.assertNotIn(FILE_ID, json.dumps(body))

        def closed(schema):
            if schema["type"] == "object":
                self.assertIs(False, schema["additionalProperties"])
                self.assertEqual(list(schema["properties"]), schema["required"])
                for part in schema["properties"].values():
                    closed(part)
            elif schema["type"] == "array":
                closed(schema["items"])
            else:
                self.assertIn(schema["type"], ("string", "boolean"))
        self.assertEqual("json_schema", body["output_config"]["format"]["type"])
        closed(body["output_config"]["format"]["schema"])
        self.assertEqual(set(DRAFT), set(body["output_config"]["format"]["schema"]["properties"]))

    def test_a_failed_check_is_tried_once_with_the_stronger_model(self) -> None:
        wrong = draft(lines=[line("830001", "3.00", "119.50", "385.50"), *DRAFT["lines"][1:]])
        result = read_pdf(answer(wrong), answer(DRAFT))
        form = self.one(result)
        self.assertEqual(["claude-haiku-5-5", "claude-sonnet-5-6"], [call["body"]["model"] for call in result["http"][1:]])
        self.assertEqual({**result["http"][1]["body"], "model": ""}, {**result["http"][2]["body"], "model": ""})
        self.assertEqual(([], "claude-sonnet-5-6"), (form["problems"], form["model"]))

    def test_a_wrong_sum_and_an_invented_number_stay_in_red(self) -> None:
        wrong_line = draft(lines=[line("830001", "3.00", "119.50", "385.50"), *DRAFT["lines"][1:]])
        extra_line = draft(lines=[*DRAFT["lines"], line("830099", "1.00", "77.70", "77.70")])
        lost_line = draft(lines=DRAFT["lines"][1:])
        for name, form, wanted in (
                ("wrong sum", wrong_line, {("line_sum_off", "amount", 1), ("total_off", "total", None), ("not_in_pdf", "amount", 1)}),
                ("invented line", extra_line, {("not_in_pdf", "amount", 4), ("not_in_pdf", "supplier_item", 4), ("total_off", "total", None)}),
                ("line left out", lost_line, {("line_sum_off", "goods_total", None), ("total_off", "total", None)}),
                ("invented total", draft(total="880.50"), {("not_in_pdf", "total", None), ("total_off", "total", None)}),
                ("no total", draft(total=""), {("total_off", "total", None)}),
                ("invented invoice number", draft(invoice_no="EXI70007"), {("not_in_pdf", "invoice_no", None), ("file_name_differs", "invoice_no", None)}),
                ("part of a number", draft(invoice_no="7000"), {("not_in_pdf", "invoice_no", None)}),
                ("invented reference", draft(references=[{"label": "PO", "value": "PO:900010"}]), {("not_in_pdf", "references", None)}),
                ("not a number", draft(tax_amount="nil"), {("total_off", "tax_amount", None)})):
            with self.subTest(name):
                result = self.one(read_pdf(answer(form), answer(form)))
                self.assertLessEqual(wanted, codes(result))
                self.assertEqual("read", result["outcome"])

    def test_the_better_of_two_answers_is_kept(self) -> None:
        slightly_off = draft(references=[{"label": "PO", "value": "PO:900010"}])
        badly_off = draft(lines=DRAFT["lines"][1:], total="1.00")
        form = self.one(read_pdf(answer(slightly_off), answer(badly_off)))
        self.assertEqual(("claude-haiku-5-5", "879.50"), (form["model"], form["total"]))

    def test_the_answer_with_all_its_lines_is_kept(self) -> None:
        # Three wrong references are three notes, one lost line only two. The lost line still is the worse answer.
        whole = draft(references=[{"label": "PO", "value": "PO:90007%d" % i} for i in range(3)])
        half = draft(lines=DRAFT["lines"][:1], charges=[])
        for first, second, model in ((whole, half, "claude-haiku-5-5"), (half, whole, "claude-sonnet-5-6")):
            with self.subTest(model):
                form = self.one(read_pdf(answer(first), answer(second)))
                self.assertEqual((3, model), (len(form["lines"]), form["model"]))
        # Neither adds up: the one with more lines, since a person can strike out a line but cannot see a missing one.
        wrong = draft(references=whole["references"], total="1.00")
        form = self.one(read_pdf(answer(wrong), answer(half)))
        self.assertEqual((3, "claude-haiku-5-5"), (len(form["lines"]), form["model"]))

    def test_every_sum_counts_when_two_answers_are_compared(self) -> None:
        # One wrong sum weighs more than two values that are not in the PDF.
        two_notes = draft(references=[{"label": "PO", "value": "PO:90007%d" % i} for i in range(2)])
        for name, wrong, code in (("pieces", draft(printed_pieces="10.00"), "pieces_off"),
                                  ("a line", draft(lines=[line("830001", "3.00", "27.10", "358.50"), *DRAFT["lines"][1:]]), "line_sum_off")):
            with self.subTest(name):
                self.assertEqual([code], self.one(read_pdf(answer(wrong), answer(wrong)))["problems"])
                form = self.one(read_pdf(answer(two_notes), answer(wrong)))
                self.assertEqual(("claude-haiku-5-5", ["not_in_pdf"]), (form["model"], form["problems"]))

    def test_of_two_equal_answers_the_one_with_more_lines_is_kept(self) -> None:
        # The free line changes no sum, so nothing but the count tells that the second answer lost it.
        whole = draft(references=[{"label": "PO", "value": "PO:900010"}], goods_total="", discount_total="")
        form = self.one(read_pdf(answer(whole), answer({**whole, "lines": whole["lines"][:2]})))
        self.assertEqual((3, "claude-haiku-5-5", ["not_in_pdf"]), (len(form["lines"]), form["model"], form["problems"]))

    def test_the_stronger_model_wins_a_draw(self) -> None:
        same = answer(draft(references=[{"label": "PO", "value": "PO:900010"}]))
        self.assertEqual("claude-sonnet-5-6", self.one(read_pdf(same, same))["model"])

    def test_a_number_that_lost_a_part_is_not_found(self) -> None:
        for cut in ("70001", "XI70001", "0001", "EXI7000"):
            with self.subTest(cut):
                wrong = answer(draft(invoice_no=cut))
                self.assertEqual({("not_in_pdf", "invoice_no", None), ("file_name_differs", "invoice_no", None)},
                                 codes(self.one(read_pdf(wrong, wrong))))
        # 1/15/2026 stands inside 11/15/2026.
        wrong = answer(draft(due_date="2026-01-15", due_date_printed="1/15/2026"))
        form = self.one(read_pdf(wrong, wrong))
        self.assertEqual(("", {("not_in_pdf", "due_date", None)}), (form["due_date"], codes(form)))
        # The text of a PDF has no gap between a label and its date.
        page = PAGE.replace("9/16/2026Invoice Date", "Invoice Date9/16/2026")
        self.assertEqual(set(), codes(self.one(read_pdf(answer(DRAFT), pages=[page]))))

    def test_the_currency_must_be_printed(self) -> None:
        no_code = PAGE.replace("Currency: USD", "Currency: $")
        for name, currency, page, wanted, asked in (
                ("another one is printed", "EUR", PAGE, ("EUR", {("not_in_pdf", "currency", None)}), 2),
                ("left empty", "", PAGE, ("", {("currency_unsure", "currency", None)}), 1),
                ("not a code", "US$", PAGE, ("", {("not_read", "currency", None)}), 1),
                ("only a sign is printed", "USD", no_code, ("USD", {("currency_unsure", "currency", None)}), 1),
                ("part of a word", "USD", no_code + " USDA", ("USD", {("currency_unsure", "currency", None)}), 1),
                ("a second one in the bank lines", "EUR", PAGE + "\nBank accounts: USD 000-1, EUR 000-2", ("EUR", {("currency_unsure", "currency", None)}), 1),
                ("the same one twice", "USD", PAGE + "\nBank account: USD 000-1", ("USD", set()), 1),
                ("a scan", "USD", "", ("USD", {("scan", "pages", None)}), 1),
                ("a scan, left empty", "", "", ("", {("scan", "pages", None), ("currency_unsure", "currency", None)}), 1)):
            with self.subTest(name):
                given = answer(draft(currency=currency))
                result = read_pdf(given, given, pages=[page])
                form = self.one(result)
                self.assertEqual((wanted, asked), ((form["currency"], codes(form)), len(result["http"]) - 1))

    def test_a_printed_value_that_was_not_understood_is_named(self) -> None:
        for change, wanted in (({"invoice_date": ""}, "invoice_date"), ({"due_date": "", "due_date_printed": "end of month"}, "due_date")):
            with self.subTest(wanted):
                form = self.one(read_pdf(answer(draft(**change))))
                self.assertEqual(("", {("not_read", wanted, None)}), (form[wanted], codes(form)))
        self.assertEqual(set(), codes(self.one(read_pdf(answer(draft(due_date="", due_date_printed=""))))))

    def test_a_discount_on_a_line_without_an_amount_is_named(self) -> None:
        open_line = answer(draft(lines=[line("830001", "3.00", "119.50", "", "35%"), *DRAFT["lines"][1:]]))
        form = self.one(read_pdf(open_line, open_line))
        self.assertEqual("", form["lines"][0]["discount"])
        self.assertIn(("not_read", "discount", 1), codes(form))
        nothing_off = answer(draft(lines=[line("830001", "3.00", "119.50", "", "0.00"), *DRAFT["lines"][1:]]))
        self.assertNotIn(("not_read", "discount", 1), codes(self.one(read_pdf(nothing_off, nothing_off))))

    def test_a_date_must_fit_what_is_printed(self) -> None:
        for change in ({"invoice_date": "2026-09-17"}, {"invoice_date": "2026-16-09"},
                       {"invoice_date": "2026-10-16", "invoice_date_printed": "10/16/2026"}):
            with self.subTest(change):
                form = self.one(read_pdf(answer(draft(**change)), answer(draft(**change))))
                self.assertEqual(("", ["not_in_pdf"]), (form["invoice_date"], form["problems"]))
        page = PAGE.replace("9/16/2026", "16 Sep 2026")
        self.assertEqual("2026-09-16", self.one(read_pdf(answer(draft(invoice_date_printed="16 Sep 2026")), pages=[page]))["invoice_date"])

    def two_hundred(self) -> tuple[dict, str]:
        lines = [line(str(500000 + i), "2", "10.%02d" % (i % 100), "%.2f" % (2 * (10 + (i % 100) / 100))) for i in range(200)]
        total = "%.2f" % sum(Decimal(entry["amount"]) for entry in lines)
        page = "EXI70001 9/16/2026 11/15/2026 SO-900001 PO:900009 USD 0.00\n" + "\n".join(
            "%s EXAMPLE %s 2 ea %s %s" % (e["supplier_item"], e["supplier_item"], e["unit_price"], e["amount"]) for e in lines)
        return draft(lines=lines, charges=[], goods_total=total, discount_total="", total=total), page + "\nTotal " + total

    def test_two_hundred_lines_come_through_whole(self) -> None:
        form, page = self.two_hundred()
        result = self.one(read_pdf(answer(form), pages=[page]))
        self.assertEqual((200, [], form["total"]), (len(result["lines"]), result["problems"], result["total"]))

    def test_an_answer_that_was_cut_off_is_never_used_in_part(self) -> None:
        form, page = self.two_hundred()
        cut = answer(form, "max_tokens", 9000)
        result = self.one(read_pdf(cut, answer(form), pages=[page]))
        self.assertEqual((200, []), (len(result["lines"]), result["problems"]))
        result = self.one(read_pdf(cut, cut, pages=[page]))
        self.assertEqual(("cannot_read", "cut_off", ["cut_off"], []),
                         (result["outcome"], result["reason"], result["problems"], result["lines"]))
        # Even a cut that happens to leave a whole form behind is not trusted.
        for stop in ("max_tokens", "model_context_window_exceeded"):
            whole = self.one(read_pdf(answer(form, stop), answer(form, stop), pages=[page]))
            self.assertEqual(("cannot_read", "cut_off"), (whole["outcome"], whole["reason"]), stop)
        # The model stops early and calls it finished: the sums give it away.
        short = self.one(read_pdf(answer({**form, "lines": form["lines"][:150]}), answer({**form, "lines": form["lines"][:150]}), pages=[page]))
        self.assertEqual(["line_sum_off", "total_off"], short["problems"])

    def test_a_scan_is_marked_and_costs_one_call(self) -> None:
        result = read_pdf(answer(DRAFT), pages=["", " "])
        form = self.one(result)
        self.assertEqual(("read", "picture", ["scan"]), (form["outcome"], form["read_from"], form["problems"]))
        self.assertEqual(2, len(result["http"]))
        # One page is a picture in a PDF that otherwise has text.
        mixed = self.one(read_pdf(answer(DRAFT), pages=[PAGE, ""]))
        self.assertEqual(("text", ["scan"], {("scan", "page 2", None)}), (mixed["read_from"], mixed["problems"], codes(mixed)))
        # A misread price on a scan is caught by arithmetic.
        misread = draft(lines=[line("830001", "3.00", "181.50", "358.50"), *DRAFT["lines"][1:]])
        self.assertEqual(["line_sum_off", "scan"], self.one(read_pdf(answer(misread), answer(misread), pages=[""]))["problems"])

    def test_percent_discounts_and_european_numbers(self) -> None:
        lines = [line("900X001", "12", "47.00", "366.60", "35%"), line("900X002", "14", "31.30", "284.83", "35.0"),
                 line("900X003", "10", "21.00", "113.40", "40+10%")]
        page = ("FATTURA N.DOCUMENTO 4417 DATA DOCUMENTO 05/10/2026\n900X001 12,00 47,00 35,0 366,60\n900X002 14,00 31,30 35,0 284,83\n"
                "900X003 10,00 21,00 40+10 113,40\nNETTO MERCE IMPORTO SCONTI 764,83 447,37\nTOTALE EUR 764,83 SCADENZE 31/01/2027")
        form = self.one(read_pdf(answer(draft(
            invoice_no="4417", invoice_date="2026-10-05", invoice_date_printed="05/10/2026", due_date="2027-01-31",
            due_date_printed="31/01/2027", currency="EUR", references=[], lines=lines, charges=[], goods_total="764.83",
            discount_total="447.37", tax_amount="", total="764.83")), pages=[page], name="INVOICE 4417 EXAMPLE.Pdf.pdf"))
        self.assertEqual([], form["problem_details"])
        self.assertEqual(["197.40", "153.37", "96.60"], [entry["discount"] for entry in form["lines"]])
        self.assertEqual(("764.83", "0.00", "2026-10-05"), (form["goods_total"], form["discount_total"], form["invoice_date"]))

    def test_an_invoice_discount_is_taken_off_and_tax_added(self) -> None:
        page = PAGE.replace("Total 879.50", "Total 940.88 100.00 61.38")
        form = self.one(read_pdf(answer(draft(discount_total="100.00", goods_total="629.50", tax_amount="61.38", total="840.88")),
                                 answer(draft(discount_total="100.00", goods_total="629.50", tax_amount="61.38", total="840.88")),
                                 pages=[page + " 840.88 629.50"]))
        self.assertEqual(([], "100.00", "61.38"), (form["problems"], form["discount_total"], form["tax_amount"]))

    def test_credit_notes_free_goods_and_other_papers(self) -> None:
        credit = draft(document_type="credit_note", lines=[line("830001", "-1", "119.50", "-119.50")], goods_total="",
                       discount_total="", charges=[{"kind": "fee", "description": "Restocking fee", "amount": "18.00"}], total="-101.50")
        form = self.one(read_pdf(answer(credit), pages=[PAGE + " -119.50 -101.50 18.00 1"]))
        self.assertEqual(("credit_note", "-101.50", "other", []), (form["document_type"], form["total"], form["charges"][0]["kind"], form["problems"]))
        free = draft(lines=[DRAFT["lines"][2]], charges=[], goods_total="", total="0.00")
        self.assertEqual(("0.00", []), tuple(self.one(read_pdf(answer(free)))[k] for k in ("total", "problems")))
        self.assertEqual("other", self.one(read_pdf(answer(draft(document_type="other"))))["document_type"])

    def test_an_order_confirmation(self) -> None:
        lines = [{**entry, "order_ref": "SO-900001"} for entry in DRAFT["lines"]]
        form = self.one(read_pdf(answer(draft(document_type="order_confirmation", invoice_no="", lines=lines))))
        self.assertEqual(("order_confirmation", "", []), (form["document_type"], form["invoice_no"], form["problems"]))
        self.assertEqual({"SO-900001"}, {entry["order_ref"] for entry in form["lines"]})
        lines[0]["order_ref"] = "SO-900002"
        form = self.one(read_pdf(answer(draft(lines=lines)), answer(draft(lines=lines))))
        self.assertEqual({("not_in_pdf", "order_ref", 1)}, codes(form))
        # Only an order confirmation may come without an invoice number.
        self.assertIn(("not_in_pdf", "invoice_no", None), codes(self.one(read_pdf(answer(draft(invoice_no="")), answer(draft(invoice_no=""))))))

    def test_the_file_name(self) -> None:
        for name, differs in (("990000000-EXI70001.pdf", False), ("Oct 2026 - Example Tools.pdf", False), ("scan.pdf", False),
                              ("20261103 copy.pdf", False), ("EXI70002.pdf", True), ("EXI700012.pdf", True)):
            with self.subTest(name):
                form = self.one(read_pdf(answer(DRAFT), answer(DRAFT), name=name))
                self.assertEqual(["file_name_differs"] if differs else [], form["problems"])
        # INV or Invoice may touch the number. Any other letters before it make it another number.
        short = answer(draft(invoice_no="70001"))
        page = PAGE.replace("EXI70001", "70001 ")
        for name, differs in (("INV70001.pdf", False), ("Invoice 70001.pdf", False), ("InvoiceNo70001.pdf", False), ("EXI70001.pdf", True)):
            with self.subTest(name):
                self.assertEqual(["file_name_differs"] if differs else [], self.one(read_pdf(short, short, pages=[page], name=name))["problems"])
        slash = draft(invoice_no="EX/2026/0012")
        page = PAGE.replace("EXI70001", "EX/2026/0012")
        self.assertEqual([], self.one(read_pdf(answer(slash), pages=[page], name="EX-2026-0012.pdf"))["problems"])

    def test_two_invoices_in_one_pdf_a_refusal_and_a_broken_form(self) -> None:
        for reply, reason in ((answer(draft(several_invoices=True)), "several_invoices"), (answer(DRAFT, "refusal"), "ai_refused"),
                              (answer(DRAFT, "schema_enforcement_failed"), "ai_unusable"), (answer("{}"), "ai_unusable"),
                              (answer(draft(total=879.5)), "ai_unusable")):
            with self.subTest(reason):
                result = read_pdf(reply, reply)
                form = self.one(result)
                self.assertEqual(("cannot_read", reason, [], []), (form["outcome"], form["reason"], form["lines"], result["alerts"]))

    def test_a_locked_too_big_or_too_long_pdf_is_never_sent(self) -> None:
        for reason, case in (("file_locked_or_damaged", {"pages": "locked"}), ("too_many_pages", {"pages": [PAGE] * 101}),
                             ("file_too_big", {"data": PDF_BYTES + b"0" * (20 * 1024 * 1024)})):
            with self.subTest(reason):
                result = read_pdf([], **case)
                self.assertEqual(("cannot_read", reason), tuple(self.one(result)[k] for k in ("outcome", "reason")))
                self.assertEqual(1, len(result["http"]))


class FailureTests(Case):
    def test_a_short_outage_is_retried(self) -> None:
        busy = {"error": "429 rate limit"}
        result = read_pdf([busy, busy, answer(DRAFT)])
        self.assertEqual(([], []), (self.one(result)["problems"], result["alerts"]))

    def test_the_ai_service_stays_down(self) -> None:
        down = {"error": "529 overloaded, secret words"}
        result = read_pdf([down] * 3)
        form = self.one(result)
        self.assertEqual(("failed", "ai", []), (form["outcome"], form["reason"], form["lines"]))
        self.check_alert(result, "ai")

    def test_the_second_model_is_down(self) -> None:
        wrong = draft(total="880.50")
        result = read_pdf(answer(wrong), [{"error": "500"}] * 3)
        self.assertEqual("failed", self.one(result)["outcome"])
        self.check_alert(result, "ai")

    def test_an_answer_that_breaks_off(self) -> None:
        self.assertEqual([], self.one(read_pdf(BROKEN_OFF, answer(DRAFT)))["problems"])
        for reply in (BROKEN_OFF, {"text": answer(DRAFT)["text"][:900]}, {"text": ""}):
            result = read_pdf(reply, reply)
            self.assertEqual(("failed", "ai"), tuple(self.one(result)[k] for k in ("outcome", "reason")))
            self.check_alert(result, "ai")

    def test_drive_is_down(self) -> None:
        result = run_case(http={"Download File From Drive": [{"error": "503 secret words"}] * 3})
        self.assertEqual(("failed", "drive"), tuple(self.one(result)[k] for k in ("outcome", "reason")))
        self.check_alert(result, "drive")

    def test_a_fingerprint_that_fails(self) -> None:
        # The join must still get both of its inputs: a form and one alert, never an empty answer.
        result = read_sheet([SHEET_HEAD, sheet_row(0)], hash="fails")
        self.assertEqual(("failed", "reader"), tuple(self.one(result)[k] for k in ("outcome", "reason")))
        self.check_alert(result, "reader")

    def test_the_caller_can_hold_the_alert_back(self) -> None:
        down = [{"error": "529"}] * 3
        quiet = read_pdf(list(down), input={"alert_on_failure": False})
        self.assertEqual(("failed", []), (self.one(quiet)["outcome"], quiet["alerts"]))
        for value in (True, None, "false"):
            with self.subTest(value):
                self.assertEqual(1, len(read_pdf(list(down), input={"alert_on_failure": value})["alerts"]))

    def test_an_alert_that_did_not_go_out_fails_the_run(self) -> None:
        result = read_pdf([{"error": "529"}] * 3, alert_answer={"ok": False, "outcome": "rejected", "code": "X"})
        self.assertIn("alert", result.get("crashed", ""))

    def test_a_bad_request_is_a_failure_not_a_guess(self) -> None:
        for given in ([{"file_id": "../x", "file_name": "a.pdf"}], [{"file_name": "a.pdf"}],
                      [{"file_id": FILE_ID, "file_name": "a.pdf"}, {"file_id": FILE_ID, "file_name": "b.pdf"}]):
            with self.subTest(given):
                result = run_case(input=given)
                self.assertEqual(["failed"], [form["outcome"] for form in result["forms"]], result)
                self.assertEqual([], result["http"])
                self.check_alert(result, "reader")


class StepNotRunTests(Case):
    """n8n cannot run a Code step and hands on what the step was given, as if that were its result (#197 row 111)."""

    STEPS = {n["name"]: n.get("onError") for n in json.loads(READER.read_text(encoding="utf-8"))["nodes"] if n["type"].endswith(".code")}
    FILES = {
        "two Excel bills": lambda **case: read_sheet([SHEET_HEAD, sheet_row(0), sheet_row(1, invoice=70002)], **case),
        "a locked Excel file": lambda **case: read_sheet("locked", **case),
        "a PDF": lambda **case: read_pdf(answer(DRAFT), **case),
        "a PDF that needs a second look": lambda **case: read_pdf(answer(draft(total="880.50")), answer(DRAFT), **case),
        "a locked PDF": lambda **case: read_pdf([], pages="locked", **case),
        "a PDF with too many pages": lambda **case: read_pdf([], pages=[PAGE] * 101, **case),
        "a picture file": lambda **case: read_pdf([], data=b"GIF89a", **case),
    }

    def test_the_file_is_never_judged_and_one_alert_goes_out(self) -> None:
        tried = set()
        for file, read in self.FILES.items():
            good = read()
            for step in [name for name in good["ran"] if self.STEPS.get(name)]:
                with self.subTest(file=file, not_run=step):
                    tried.add(step)
                    result = read(not_run=[step])
                    form = self.one(result)
                    self.assertEqual(("failed", "reader", FILE_ID, []), tuple(form[k] for k in ("outcome", "reason", "file_id", "lines")))
                    self.check_alert(result, "reader")
                    # Nothing is asked of Google Drive or the AI service on the word of a step that gave no result.
                    before = good["ran"][:good["ran"].index(step)]
                    self.assertLessEqual({call["node"] for call in result["http"]}, set(before))
        self.assertEqual({name for name, on_error in self.STEPS.items() if on_error}, tried)
        self.assertEqual(7, len(tried))

    def test_the_caller_that_holds_the_alert_back_still_hears_of_it(self) -> None:
        for step in ("Check File Kind", "Write AI Question", "Check AI Answer"):
            with self.subTest(step):
                result = read_pdf(answer(DRAFT), input={"alert_on_failure": False}, not_run=[step])
                self.assertEqual(("failed", []), (self.one(result)["outcome"], result["alerts"]))

    def test_the_last_three_steps_stop_the_run(self) -> None:
        # They have no error output, so n8n ends the run as failed and the caller gets an error, never a form.
        last = [name for name, on_error in self.STEPS.items() if not on_error]
        self.assertEqual({"Describe Failure", "Return Failure", "Return Bill"}, set(last))
        for step in last:
            with self.subTest(step):
                self.assertEqual({"crashed": step + ": n8n could not run the step"}, read_pdf([{"error": "529"}] * 3, not_run=[step]))
        self.assertIn("crashed", read_pdf(answer(DRAFT), not_run=list(self.STEPS)))


class SharedSheetTests(unittest.TestCase):
    """The Excel part is used by itself by the shipment file import (#546)."""

    def test_it_works_without_the_invoice_part(self) -> None:
        source = SHARED.read_text(encoding="utf-8")
        parts = [re.search(r'^// ==== BEGIN xb_bill_reader\.js block "%s".*?^// ==== END' % name, source, re.M | re.S).group(0)
                 for name in ("decimal", "sheet")]
        rows = [["Barcode", "Style No.", "Colour", "Qty"], [CODE[5], "A-1", "Blue", 12], [CODE[6], "A-1", "Red", 3]]
        script = "\n".join(parts) + "\nprocess.stdout.write(JSON.stringify(xbReadSheet(%s, ['barcode', 'quantity'])));" % json.dumps(rows)
        sheet = json.loads(node_run(script))
        self.assertTrue(sheet["ok"])
        self.assertEqual([(str(CODE[5]), "A-1", "12"), (str(CODE[6]), "A-1", "3")],
                         [(entry["barcode"], entry["supplier_item"], entry["quantity"]) for entry in sheet["lines"]])
        self.assertEqual({"barcode": "Barcode", "supplier_item": "Style No.", "colour": "Colour", "quantity": "Qty"}, sheet["columns"])

    def test_exact_amounts(self) -> None:
        source = SHARED.read_text(encoding="utf-8")
        block = re.search(r'^// ==== BEGIN xb_bill_reader\.js block "decimal".*?^// ==== END', source, re.M | re.S).group(0)
        cells = [0.1 + 0.2, "1,234.50", "1.234,50", "12.5.1", "", " 7 ", -3.10, "JPY 5", 2000000000015, "1,23"]
        out = json.loads(node_run(block + "\nprocess.stdout.write(JSON.stringify(%s.map((c) => { const d = xbDec.fromCell(c);"
                                  " return d && xbDec.text(d); })));" % json.dumps(cells)))
        self.assertEqual(["0.3", "1234.5", None, None, None, "7", "-3.1", None, "2000000000015", None], out)


class ExportTests(unittest.TestCase):
    @functools.cached_property
    def workflow(self) -> dict:
        return json.loads(READER.read_text(encoding="utf-8"))

    def test_it_is_off_and_holds_nothing_private(self) -> None:
        text = READER.read_text(encoding="utf-8")
        self.assertEqual("AP Bills - Read Invoice", self.workflow["name"])
        self.assertIs(False, self.workflow["active"])
        self.assertIsNone(self.workflow["staticData"])
        self.assertEqual({}, self.workflow["pinData"])
        self.assertIs(False, self.workflow["settings"]["availableInMCP"])
        self.assertEqual("none", self.workflow["settings"]["saveDataSuccessExecution"])
        self.assertFalse([n["name"] for n in self.workflow["nodes"] if "credentials" in n])
        self.assertNotRegex(text, r"sk-ant|x-api-key")

    def test_it_writes_nowhere(self) -> None:
        calls = {n["name"]: (n["parameters"]["method"], n["parameters"]["nodeCredentialType"])
                 for n in self.workflow["nodes"] if n["type"].endswith(".httpRequest")}
        self.assertEqual({"Download File From Drive": ("GET", "googleDriveOAuth2Api"), "Ask AI": ("POST", "anthropicApi"),
                          "Ask Stronger AI": ("POST", "anthropicApi")}, calls)
        self.assertEqual(["Send Ops Alert"], [n["name"] for n in self.workflow["nodes"] if n["type"].endswith(".executeWorkflow")])

    def test_every_call_is_retried_and_every_failure_is_wired(self) -> None:
        for node in self.workflow["nodes"]:
            kind = node["type"].split(".")[-1]
            if kind == "httpRequest":
                self.assertEqual((True, 3, 5000), (node["retryOnFail"], node["maxTries"], node["waitBetweenTries"]), node["name"])
                self.assertIs(False, node["parameters"]["options"]["redirect"]["redirect"]["followRedirects"])
            if node.get("onError") == "continueErrorOutput":
                outputs = self.workflow["connections"][node["name"]]["main"]
                self.assertTrue(len(outputs) == 2 and outputs[1], node["name"])
        timeouts = {n["name"]: n["parameters"]["options"]["timeout"] for n in self.workflow["nodes"] if n["type"].endswith(".httpRequest")}
        self.assertEqual({600000}, {v for k, v in timeouts.items() if k.startswith("Ask")})

    def test_no_step_reads_a_file_that_an_earlier_step_dropped(self) -> None:
        """n8n's hash step does not pass the file on, so the file goes around it into a join."""
        kinds = {n["name"]: n["type"].split(".")[-1] for n in self.workflow["nodes"]}
        links = self.workflow["connections"]
        after = lambda name: {(link["node"], link["index"]) for link in links[name]["main"][0]}
        hashes = [name for name, kind in kinds.items() if kind == "crypto"]
        self.assertEqual(["Fingerprint File"], hashes)
        self.assertEqual({("Fingerprint File", 0), ("Join File And Fingerprint", 0)}, after("Download File From Drive"))
        self.assertEqual({("Join File And Fingerprint", 1)}, after("Fingerprint File"))
        self.assertEqual({("Check File Kind", 0)}, after("Join File And Fingerprint"))

    def test_the_shared_code_is_current(self) -> None:
        done = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True, check=False)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)

    def test_the_runbook_names_every_step_and_outcome(self) -> None:
        text = RUNBOOK.read_text(encoding="utf-8")
        for name in ("line_sum_off", "total_off", "pieces_off", "not_in_pdf", "file_name_differs", "scan", "cut_off", "headings_unknown",
                     "file_locked_or_damaged", "not_excel_or_pdf", "file_too_big", "too_many_pages", "several_invoices",
                     "several_currencies", "sheet_not_found", "not_read", "currency_unsure", "barcode_not_read", "more_sheets",
                     "order_ref_unclear", "rows_without_quantity", "order_confirmation", "invoice_number_missing", "no_lines", "ai_refused", "ai_unusable", "Ask AI",
                     "Ask Stronger AI", "Send Ops Alert", "Download File From Drive", "Fingerprint File", "Join File And Fingerprint", "Reader Settings"):
            self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main()
