"""Offline tests for the stock bill workflows (#197 row 24).

Node walks the two committed workflows step by step, each Code step run the way n8n runs it (tests/n8n_code_runtime.py),
against a made-up Google Drive, Sheet, bill reader and AutoCount file. No n8n, Google, AutoCount or AI service is touched.
Every supplier, number, item and amount here is invented.
"""

from __future__ import annotations

import base64
import copy
from datetime import datetime, timezone
from decimal import Decimal
import gzip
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
for folder in (ROOT / "scripts", ROOT):  # the AutoCount export imports its neighbours by their bare name
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import autocount_purchase_documents as exporter  # noqa: E402
from tests import n8n_code_runtime as runtime  # noqa: E402
from tests import test_ap_bills_read_invoice_workflow as reader  # noqa: E402

WF = ROOT / "n8n-workflows"
DRAFTS, CHECK = WF / "stock_bill_drafts.workflow.json", WF / "stock_bill_check.workflow.json"
SHARED = WF / "shared" / "xb_stock_bills.js"
FOLDER, XLSX = "application/vnd.google-apps.folder", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PEOPLE = {"approve", "approved_check", "use_receipts", "set_aside", "undo"}
COLUMNS = re.findall(r"'(\w+)'", re.search(r"const SB_COLUMNS = \[(.*?)\];", SHARED.read_text(encoding="utf-8"), re.S).group(1))
SUPPLIER_COLUMNS = ["supplier", "creditor_code", "currency", "file_name_contains", "folder_id", "printed_name", "tax_expected", "active"]
SHEET, DRIVE, INBOX, READINGS = "sheet-0000000001", "drive-0000000001", "inbox-0000000001", "readings-000000001"
PURCHASE, STOCK, ALPHA_DIR, BETA_DIR = "purchase-00000001", "stock-0000000001", "alpha-folder-0001", "beta-folder-00001"
SETTINGS = {"spreadsheet_id": SHEET, "shared_drive_id": DRIVE, "inbox_folder_id": INBOX, "readings_folder_id": READINGS,
            "start_date": "2026-12-01", "purchase_folder_id": PURCHASE, "stock_folder_id": STOCK}
# The hand-over to the AutoCount poster, switched on (tests/test_stock_bills_handover.py). The export has it off.
FOLDERS = {"approved": "approved-folder-1", "undo": "undo-folder-00001", "results": "results-folder-01"}
ON = {"post_approved": "on", **{kind + "_folder_id": folder for kind, folder in FOLDERS.items()}}
NOW = "2026-12-20T10:40:00+08:00"

WALK_JS = runtime.RUNNER_JS + r"""
const fs = require('fs');
const zlib = require('zlib');
const crypto = require('crypto');
const { workflow, nearest, settings, world, now } = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const clock = Date.parse(now);
const RealDate = Date;
class FixedDate extends RealDate { constructor(...a) { if (a.length) super(...a); else super(clock); } static now() { return clock; } }
const outputs = {};
const log = { writes: 0, read: [], saved: [], alerts: [], failed: null, steps: [], urls: [] };
const byName = Object.fromEntries(workflow.nodes.map((n) => [n.name, n]));
const copy = (v) => JSON.parse(JSON.stringify(v));

const refer = (step) => (name) => {
  if (!byName[name]) throw new Error('no step named ' + name);
  const at = nearest[step][name];
  if (!outputs[name]) throw new Error("Node '" + name + "' hasn't been executed");
  const items = outputs[name][at] || [];
  return { first: () => items[0], last: () => items[items.length - 1], all: () => items, item: items[0], isExecuted: true };
};
const evaluate = (value, step, json, extra = {}) => {
  if (Array.isArray(value)) return value.map((v) => evaluate(v, step, json, extra));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, evaluate(v, step, json, extra)]));
  if (typeof value !== 'string' || !value.startsWith('=')) return value;
  const scope = { $json: json, $: refer(step), $execution: { id: '77' }, Date: FixedDate, ...extra };
  const part = (code) => new Function(...Object.keys(scope), 'return (' + code + ')')(...Object.values(scope));
  const whole = /^=\{\{([\s\S]*)\}\}$/.exec(value);
  return whole ? part(whole[1]) : value.slice(1).replace(/\{\{([\s\S]*?)\}\}/g, (_, code) => part(code));
};

// Google Drive: the search text is turned into a test of each file.
const matches = (q, f) => new Function('f', 'return ' + q.replace(/'([^']*)' in parents/g, (_, id) => 'f.parents.includes(' + JSON.stringify(id) + ')')
  .replace(/(mimeType|name) = '([^']*)'/g, (_, k, v) => 'f.' + k + ' === ' + JSON.stringify(v)).replace(/trashed = false/g, '!f.trashed')
  .replace(/(createdTime|modifiedTime) > '([^']*)'/g, (_, k, v) => 'Date.parse(f.' + k + ') > ' + RealDate.parse(v + 'Z')).replace(/\band\b/g, '&&').replace(/\bor\b/g, '||'))(f);
const cells = (range) => {
  const m = /^'(.+)'!([A-Z]+)(\d+)(?::[A-Z]+)?$/.exec(range);
  const col = [...m[2]].reduce((n, c) => n * 26 + c.charCodeAt(0) - 64, 0) - 1;
  return { tab: m[1].replace(/''/g, "'"), col, row: Number(m[3]) - 1 };
};
function google(method, url, query, body, step) {
  const fail = (world.fail || {})[step];
  if (fail) return { statusCode: fail, body: { error: 'made-up failure' } };
  const u = new URL(url);
  const q = { ...Object.fromEntries(u.searchParams), ...query };
  if (u.hostname === 'sheets.googleapis.com') {
    if (method === 'POST') {
      log.writes += 1;
      if (body.valueInputOption !== 'RAW') throw new Error('not RAW');
      if (world.sort_before_write) world.sheet['Stock bills'].splice(1, 0, world.sheet['Stock bills'].pop());
      for (const { range, values } of body.data) {
        const { tab, col, row } = cells(range);
        const rows = world.sheet[tab];
        while (rows.length <= row) rows.push([]);
        while (rows[row].length <= col) rows[row].push('');
        rows[row][col] = values[0][0];
      }
      return { statusCode: 200, body: {} };
    }
    const names = u.searchParams.getAll('ranges').map((r) => cells(r).tab);
    const hook = (world.before_read || {})[step];
    if (hook === 'reverse') world.sheet['Stock bills'] = [world.sheet['Stock bills'][0], ...world.sheet['Stock bills'].slice(1).reverse()];
    if (Array.isArray(hook)) for (const [row, col, value] of hook) { while (world.sheet['Stock bills'][row].length <= col) world.sheet['Stock bills'][row].push(''); world.sheet['Stock bills'][row][col] = value; }
    return { statusCode: 200, body: { valueRanges: names.map((n) => ({ values: copy(world.sheet[n]) })) } };
  }
  if (q.alt === 'media') {
    const f = world.drive.find((x) => x.id === u.pathname.split('/').pop());
    return f ? { statusCode: 200, bytes: Buffer.from(f.content, 'base64') } : { statusCode: 404, body: 'not found', bytes: Buffer.from('not found') };
  }
  if (q.corpora === 'drive' && q.driveId !== settings.shared_drive_id) throw new Error('drive');
  const all = world.drive.filter((f) => matches(q.q, f));
  const size = Math.min(Number(q.pageSize), world.page_size || 1000);
  const from = Number(q.pageToken || 0);
  const wanted = /files\(([^)]*)\)/.exec(q.fields)[1].split(',');
  const files = all.slice(from, from + size).map((f) => ('content' in f ? { ...f, size: String(Buffer.from(f.content, 'base64').length) } : f)).map((f) => Object.fromEntries(wanted.filter((k) => k in f).map((k) => [k, f[k]])));
  return { statusCode: 200, body: { files, ...(from + size < all.length ? { nextPageToken: String(from + size) } : {}) } };
}
const shape = (answer, params) => {
  const how = params.options.response.response;
  if (how.responseFormat === 'file') return { json: { statusCode: answer.statusCode, headers: {} }, binary: { [how.outputPropertyName]: { data: (answer.bytes || Buffer.from('{}')).toString('base64'), mimeType: 'application/octet-stream' } } };
  if (how.responseFormat === 'text') return { json: { statusCode: answer.statusCode, [how.outputPropertyName]: answer.bytes ? answer.bytes.toString('utf8') : JSON.stringify(answer.body) } };
  return { json: { statusCode: answer.statusCode, body: answer.body } };
};
function http(node, items) {
  const p = node.parameters;
  return (node.executeOnce ? items.slice(0, 1) : items).flatMap((item) => {
    const url = evaluate(p.url, node.name, item.json);
    const query = Object.fromEntries((p.sendQuery ? p.queryParameters.parameters : []).map((x) => [x.name, evaluate(x.value, node.name, item.json)]));
    const body = p.sendBody ? JSON.parse(evaluate(p.jsonBody, node.name, item.json)) : null;
    log.urls.push(url.split('?')[0]);
    const pages = p.options.pagination && p.options.pagination.pagination;
    if (!pages) return [shape(google(p.method, url, query, body, node.name), p)];
    // As n8n does it: the first page is asked with an empty $response, then until the expression says it is complete.
    const out = [];
    let $response = {};
    for (;;) {
      const extra = Object.fromEntries(pages.parameters.parameters.map((x) => [x.name, evaluate(x.value, node.name, item.json, { $response })]));
      for (const k of Object.keys(extra)) if (extra[k] === undefined) delete extra[k];
      const answer = google(p.method, url, { ...query, ...extra }, body, node.name);
      out.push(shape(answer, p));
      $response = { body: answer.body, statusCode: answer.statusCode };
      if (out.length >= pages.maxRequests || evaluate(pages.completeExpression, node.name, item.json, { $response })) return out;
    }
  });
}
function call(node, item) {
  const input = evaluate(node.parameters.workflowInputs.value, node.name, item.json);
  const to = node.parameters.workflowId.value;
  if (to === 'REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID') { log.alerts.push(input); return [{ json: { ok: true } }]; }
  if (to === 'REPLACE_WITH_AP_BILLS_READ_INVOICE_WORKFLOW_ID') {
    if (input.alert_on_failure !== false) throw new Error('alert_on_failure');
    log.read.push(input.file_id);
    const forms = world.reader[input.file_id];
    if (forms === 'error') return [{ json: { error: 'made-up crash' } }];
    if (!forms) throw new Error('no reading for ' + input.file_id);
    return copy(forms).map((json) => ({ json: { ...json, file_id: input.file_id } }));
  }
  if (to === 'REPLACE_WITH_AP_APPROVALS_SAVE_QUEUE_FILE_WORKFLOW_ID') {
    // The real contract of AP Approvals - Save Queue File.
    if (Object.keys(input).sort().join('|') !== 'content|file_name|folder_id' || !/^[a-z0-9][a-z0-9_-]{7,63}\.json$/.test(input.file_name)
      || !/^[\x20-\x7E\n]+$/.test(input.content) || Buffer.byteLength(input.content) > 200000) return [{ json: { outcome: 'rejected', reason: 'X', file_id: '' } }];
    if (world.save_fails) return [{ json: { outcome: 'failed', reason: 'X', file_id: '' } }];
    log.saved.push(input.file_name);
    let f = world.drive.find((x) => x.name === input.file_name && x.parents.includes(input.folder_id));
    if (!f) { f = { id: 'reading-' + crypto.createHash('md5').update(input.file_name + clock).digest('hex').slice(0, 12), name: input.file_name, parents: [input.folder_id], mimeType: 'application/json', createdTime: new RealDate(clock).toISOString(), modifiedTime: new RealDate(clock).toISOString() }; world.drive.push(f); }
    if (world.save_breaks_off) { f.content = f.content || ''; return [{ json: { outcome: 'failed', reason: 'X', file_id: '' } }]; }
    f.content = Buffer.from(input.content).toString('base64');
    return [{ json: { outcome: 'saved', reason: '', file_id: f.id } }];
  }
  throw new Error('calls ' + to);
}
async function run(node, items) {
  const type = node.type.split('.').pop();
  if (type === 'manualTrigger') return [[{ json: {} }]];
  if (type === 'set') {
    return [items.map((item) => ({ json: Object.fromEntries(node.parameters.assignments.assignments.map((a) => [a.name, a.name in settings ? settings[a.name] : evaluate(a.value, node.name, item.json)])) }))];
  }
  if (type === 'httpRequest') {
    // No answer at all for one item (a time-out): n8n hands it on by the error output, and the others go on without it.
    const lost = (world.no_answer || {})[node.name];
    if (lost === undefined) return [http(node, items)];
    return [http(node, items.filter((_, i) => i !== lost)), [{ json: { error: 'made-up time-out' } }]];
  }
  if (type === 'if') { const yes = (item) => evaluate(node.parameters.conditions.conditions[0].leftValue, node.name, item.json) === true; return [items.filter(yes), items.filter((i) => !yes(i))]; }
  if (type === 'executeWorkflow') return [items.flatMap((item) => call(node, item))];
  if (type === 'compression') {
    return [items.map((item) => { const f = item.binary[node.parameters.binaryPropertyName]; if (f.fileExtension !== 'gz') throw new Error('ending');
      return { json: item.json, binary: { [node.parameters.outputPrefix + '0']: { data: zlib.gunzipSync(Buffer.from(f.data, 'base64')).toString('base64') } } }; })];
  }
  if (type === 'stopAndError') { log.failed = node.parameters.errorMessage; return [[]]; }
  if (type === 'code') {
    // As n8n does it when it cannot run a Code step (no free runner, too slow, out of memory): what came in goes out by the
    // normal output, and nothing by the error output.
    if ((world.not_run || []).includes(node.name)) return [copy(items)];
    const $input = { all: () => items, first: () => items[0], last: () => items[items.length - 1], item: items[0] };
    const helpers = { getBinaryDataBuffer: async (i, key) => Buffer.from(items[i].binary[key].data, 'base64') };
    const out = await runCodeStep(node.parameters.jsCode, { $input, $: refer(node.name), $json: items[0] && items[0].json, helpers, $execution: { id: '77' } }, { now: clock });
    if (!Array.isArray(out) || out.some((i) => !i || typeof i.json !== 'object')) throw new Error('not items');
    return [out.map((i) => ({ ...copy({ json: i.json }), ...(i.binary ? { binary: i.binary } : {}) }))];
  }
  throw new Error('step type ' + type);
}
(async () => {
  const queue = [['Run Once By Hand', [{ json: {} }]]];
  while (queue.length) {
    const [name, items] = queue.shift();
    const node = byName[name];
    log.steps.push(name);
    let result;
    try { result = await run(node, items); } catch (error) {
      if (!node.onError) throw error;
      const failed = [{ json: { error: String(error.message) } }];
      result = node.onError === 'continueErrorOutput' ? [[], failed] : [failed];
      log.error = name + ': ' + error.message;
    }
    outputs[name] = result;
    ((workflow.connections[name] || {}).main || []).forEach((links, i) => { if ((result[i] || []).length) for (const l of links) queue.push([l.node, result[i]]); });
  }
  process.stdout.write(JSON.stringify({ log, world }));
})().catch((error) => { process.stderr.write(String(error.stack)); process.exit(1); });
"""


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


WORKFLOWS = {"drafts": load(DRAFTS), "check": load(CHECK)}
NEAREST = {name: {n["name"]: {e["name"]: runtime.nearest_output(w, n["name"], e["name"]) for e in w["nodes"]} for n in w["nodes"]}
           for name, w in WORKFLOWS.items()}


def text(value) -> str:
    return format(Decimal(str(value)).normalize(), "f") if value != "" else ""


def md5(name: str) -> str:
    return hashlib.md5(name.encode()).hexdigest()


# ------------------------------------------------------------------------------------------------ made-up bills
def bill_line(item="AB100", qty=10, price="5.00", amount=None, **more) -> dict:
    total = text(Decimal(str(qty)) * Decimal(price)) if amount is None else amount
    return {"no": 1, "supplier_item": item, "barcode": "", "description": "Made-up thing", "colour": "", "size": "", "quantity": text(qty),
            "unit": "PCS", "unit_price": price, "discount": "", "amount": total, "order_ref": "", **more}


def form(number="70001", lines=None, *, charges=(), **more) -> dict:
    lines = [bill_line()] if lines is None else lines
    goods = sum((Decimal(l["amount"]) for l in lines), Decimal(0))
    extra = sum((Decimal(c["amount"]) for c in charges), Decimal(0))
    out = {"schema": "xb.bill_read.v1", "outcome": "read", "reason": "", "file_id": "", "sha256": "", "read_from": "text", "document_type": "invoice",
           "supplier_name": "Alpha Outdoor Inc.", "registration_no": "", "invoice_no": number, "invoice_date": "2026-12-10", "due_date": "", "currency": "USD",
           "references": [], "lines": [{**l, "no": i + 1} for i, l in enumerate(lines)], "charges": list(charges), "rows_without_quantity": 0,
           "goods_total": text(goods), "discount_total": "", "tax_amount": "", "total": "", "printed_pieces": "", "problems": [], "problem_details": [],
           "printed": {"goods_total": "", "discount_total": ""}, "model": ""}
    out.update(more)
    if "total" not in more:
        out["total"] = text(goods + extra + Decimal(out["tax_amount"] or 0) - Decimal(out["discount_total"] or 0))
    return out


def unread(reason="file_locked_or_damaged", **more) -> dict:
    return {**form(lines=[]), "outcome": "cannot_read", "reason": reason, "supplier_name": "", "invoice_no": "", "invoice_date": "", "currency": "",
            "goods_total": "", "total": "", "read_from": "", **more}


def excel(number="70001", lines=None, **more) -> dict:
    return form(number, lines, **{"read_from": "spreadsheet", "supplier_name": "", "total": "", **more})


FREIGHT = {"kind": "freight", "description": "Freight", "amount": "40"}


# ------------------------------------------------------------------------------------------------ made-up AutoCount
def ac_line(key, item="ALP-100", qty=10, price="5.00", free=0, sources=(), **more) -> dict:
    amount = text(Decimal(str(qty)) * Decimal(price))
    return {"key": key, "item": item, "quantity": text(qty), "free_quantity": text(free), "unit": "PCS", "unit_price": price, "discount": "0",
            "amount": amount, "amount_before_tax": amount, "tax_code": "", "tax_amount": "0",
            "sources": [{"kind": s[0], "key": s[1], "line": s[2], "quantity": text(s[3]), "free_quantity": text(s[4] if len(s) > 4 else 0)} for s in sources], **more}


def ac_doc(key, number, lines, day="2026-12-01", **more) -> dict:
    return {"key": key, "number": number, "day": day, "supplier_code": "400-A001", "currency": "USD", "rate": "1.35", "tax_inclusive": False,
            "supplier_reference": "", "reference": "", "lines": lines, **more}


def books(orders=(), receipts=(), invoices=(), as_at="2026-12-20T10:36:00+08:00") -> dict:
    """The purchase file. What is received and billed is worked out from the links, as AutoCount does."""
    data = copy.deepcopy({"orders": list(orders), "receipts": list(receipts), "invoices": list(invoices)})

    def taken(kind, doc, line, field, users):
        return text(sum((Decimal(s[field]) for u in users for l in u["lines"] for s in l["sources"]
                         if (s["kind"], s["key"], s["line"]) == (kind, doc["key"], line["key"])), Decimal(0)))
    for doc in data["orders"]:
        for line in doc["lines"]:
            del line["sources"]
            line.setdefault("received", taken("PO", doc, line, "quantity", data["receipts"]))
            line.setdefault("received_free", taken("PO", doc, line, "free_quantity", data["receipts"]))
    for doc in data["receipts"]:
        for line in doc["lines"]:
            line.setdefault("billed", taken("GR", doc, line, "quantity", data["invoices"]))
            line.setdefault("billed_free", taken("GR", doc, line, "free_quantity", data["invoices"]))
    return {"schema": "xb.ac2.purchase_documents", "schema_version": 1, "as_at_local": as_at, "from_day": "2025-11-15", "counts": {}, **data}


ITEMS = [["ALP-100", "AL_AB100_KNIFE", "", "A"], ["ALP-200", "AL_AB200_BLACK TOOL", "", "A"], ["ALP-201", "AL_AB200_SILVER TOOL", "", "A"],
         ["4006381333931", "BT_1101-55_JACKET NAVY M", "4006381333931", "B"], ["4006381333948", "BT_1101-55_JACKET NAVY L", "4006381333948", "B"],
         ["GAM-1", "GA_G900_RED S", "", "G"], ["GAM-2", "GA_G900_RED M", "", "G"], ["GAM-3", "GA_G900_BLUE S", "", "G"]]


def item_file(items=ITEMS, as_of="2026-12-20T10:00:00+08:00") -> dict:
    return {"schema": "xb.ac2.stock_item_index", "as_of_local": as_of, "item_fields": ["code", "description", "barcode", "brand"], "items": items}


def drive_file(name, parent, content=None, created="2026-12-20T09:00:00+08:00", **more) -> dict:
    data = gzip.compress(json.dumps(content).encode()) if isinstance(content, dict) else (content or name).encode()
    return {"id": more.pop("id", "file-" + md5(name)[:14]), "name": name, "parents": [parent], "mimeType": "application/pdf" if name.endswith(".pdf") else XLSX,
            "md5Checksum": more.pop("md5", md5(name)), "createdTime": created, "modifiedTime": created, "content": base64.b64encode(data).decode(), **more}


def supplier(name="Alpha", code="400-A001", currency="USD", pattern="", folder=ALPHA_DIR, printed="Alpha Outdoor", tax="no", active=True) -> list:
    return [name, code, currency, pattern, folder, printed, tax, active]


class World:
    """The made-up Drive, Sheet and AutoCount file. Runs change it, as the real ones would."""

    def __init__(self, suppliers=None, ac=None, items=ITEMS) -> None:
        folder = lambda i, parent: {"id": i, "name": i, "parents": [parent], "mimeType": FOLDER, "createdTime": "2025-01-01T00:00:00Z", "modifiedTime": "2025-01-01T00:00:00Z"}
        self.data = {
            "sheet": {"Stock bills": [list(COLUMNS)], "Stock suppliers": [list(SUPPLIER_COLUMNS), *(suppliers or [supplier()])]}, "reader": {},
            "drive": [folder(ALPHA_DIR, DRIVE), folder(BETA_DIR, DRIVE), folder(INBOX, DRIVE), folder("alpha-sub-000001", ALPHA_DIR),
                      drive_file("stock_item_index.json.gz", STOCK, item_file(items), id="stock-file-00001")]}
        self.now = NOW
        self.books(ac or books())

    def books(self, ac: dict) -> None:
        self.data["drive"] = [f for f in self.data["drive"] if f["id"] != "purchase-file-01"]
        self.data["drive"].append(drive_file("ac2_purchase_documents_latest.json.gz", PURCHASE, ac, id="purchase-file-01"))

    def item_list(self, content: dict) -> None:
        self.gone("stock-file-00001")
        self.data["drive"].append(drive_file("stock_item_index.json.gz", STOCK, content, id="stock-file-00001"))

    def gone(self, file_id: str) -> None:
        self.data["drive"] = [f for f in self.data["drive"] if f["id"] != file_id]

    def file(self, name, forms, parent=ALPHA_DIR, **more) -> dict:
        f = drive_file(name, parent, **more)
        self.data["drive"].append(f)
        self.data["reader"][f["id"]] = forms if isinstance(forms, (list, str)) else [forms]
        return f

    def run(self, which: str, settings=None, **world) -> dict:
        given = {"workflow": WORKFLOWS[which], "nearest": NEAREST[which], "settings": {**SETTINGS, **(settings or {})}, "world": {**self.data, **world}, "now": self.now}
        node = shutil.which("node")
        if node is None:
            raise AssertionError("Node is required: these tests run the committed workflows and may not be skipped")
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "walk.js").write_text(WALK_JS, encoding="utf-8")
            (Path(temp) / "case.json").write_text(json.dumps(given), encoding="utf-8")
            done = subprocess.run([node, str(Path(temp) / "walk.js"), str(Path(temp) / "case.json")], capture_output=True, encoding="utf-8", timeout=120, check=False)
        if done.returncode:
            raise AssertionError(done.stderr[-3000:])
        result = json.loads(done.stdout)
        self.data = {k: v for k, v in result["world"].items() if k in ("sheet", "drive", "reader")}
        return {**result["log"], "which": which}

    def rows(self) -> list[dict]:
        rows = [dict(zip(COLUMNS, row + [""] * (len(COLUMNS) - len(row)))) for row in self.data["sheet"]["Stock bills"][1:]]
        return [r for r in rows if r["row_id"]]

    def row(self, number="70001") -> dict:
        found = [r for r in self.rows() if r["invoice_no"] == number]
        assert len(found) == 1, (number, self.rows())
        return found[0]

    def fill(self, number="70001", **cells) -> None:
        """A person (or the page) fills cells of one row."""
        for row in self.data["sheet"]["Stock bills"][1:]:
            if len(row) > 2 and row[COLUMNS.index("invoice_no")] == number:
                row.extend([""] * (len(COLUMNS) - len(row)))
                for name, value in cells.items():
                    row[COLUMNS.index(name)] = value

    def cells(self, at, **cells) -> None:
        """A person fills cells of the row at this place, for rows that share a number or have none."""
        row = self.data["sheet"]["Stock bills"][1 + at]
        row.extend([""] * (len(COLUMNS) - len(row)))
        for name, value in cells.items():
            row[COLUMNS.index(name)] = value

    def approve(self, number="70001") -> str:
        seen = self.row(number)["check_id"]
        self.fill(number, approve=True, approved_check=seen)
        return seen


PO = ac_doc("1", "PO-000001", [ac_line("11")], day="2026-11-01", reference="SC-55501")
GR = ac_doc("2", "GR-000001", [ac_line("21", sources=[("PO", "1", "11", 10)])], supplier_reference="70001")
PI = ac_doc("3", "PI-000001", [ac_line("31", sources=[("GR", "2", "21", 10)])], supplier_reference="INV#70001")


# How the alerts of each workflow begin (row 133).
ALERT_KEY = {"drafts": "stock_bills:find_new_invoices:", "check": "stock_bills:compare:"}


class Case(unittest.TestCase):
    maxDiff = None

    def quiet(self, log: dict) -> dict:
        self.assertEqual(([], None, None), (log["alerts"], log["failed"], log.get("error")))
        return log

    def alerted(self, log: dict, code: str) -> dict:
        self.assertEqual([ALERT_KEY[log["which"]] + code.lower()], [a["key"] for a in log["alerts"]], log.get("error"))
        self.assertTrue(log["failed"])
        alert = log["alerts"][0]
        for private in ("Alpha", "70001", "AB100"):
            self.assertNotIn(private, json.dumps(alert))
        code_step = next(n for n in load(WF / "ops_alert_email.workflow.json")["nodes"] if n["name"] == "Validate Alert Request")
        result = runtime.run_code_steps([{"code": code_step["parameters"]["jsCode"], "input": [{"json": {**alert, "report": None}}]}])[0]
        self.assertIs(True, result["output"][0]["json"]["valid"], result)
        return alert

    def compared(self, forms, ac, **more) -> World:
        """One bill found in the supplier's folder, then compared."""
        fill = more.pop("fill", None)
        world = World(ac=ac, **more)
        world.file("INV 70001.pdf", forms)
        self.quiet(world.run("drafts"))
        if fill:
            world.fill(**fill)
        self.quiet(world.run("check"))
        return world

    def differences(self, forms, ac, **more) -> list[str]:
        row = self.compared(forms, ac, **more).row()
        self.assertEqual(row["difference_count"], len([x for x in row["differences"].split("\n") if x]))
        return [x[2:] for x in row["differences"].split("\n") if x]

    def swap(self, world, old, name, forms, **more) -> dict:
        """The supplier's file is replaced in Drive: the same file id, other content."""
        world.data["drive"] = [f for f in world.data["drive"] if f["id"] != old["id"]]
        return world.file(name, forms, id=old["id"], md5=md5(name + str(len(world.data["drive"])) + json.dumps(forms)), created="2026-12-20T10:00:00+08:00", **more)

    def read_again(self, world, row) -> None:
        """The saved reading of the row's first file is deleted, so the file is read once more and saved under another id."""
        world.gone(row["read_files"].split("=")[1].split("@")[0])
        world.now = world.now.replace(":40:", ":41:")

    def hour(self, world) -> list[dict]:
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        return world.rows()

    def both(self, world) -> dict:
        self.hour(world)
        return world.row()


class FindTests(Case):
    def test_six_copies_of_a_bill_make_one_row(self) -> None:
        world = World()
        for name, parent, reading in (("INV 70001.pdf", ALPHA_DIR, form()), ("Copy of INV 70001.pdf", ALPHA_DIR, form(number="INV#70001")),
                                      ("INV 70001.xlsx", "alpha-sub-000001", excel()), ("70001 for customs.pdf", INBOX, form(read_from="picture"))):
            world.file(name, reading, parent)
        world.file("INV 70001 (2).pdf", form(), md5=md5("INV 70001.pdf"))
        world.file("70001 locked.pdf", unread())
        log = self.quiet(world.run("drafts"))
        self.assertEqual(5, len(log["read"]), "the same content is read once")
        row = world.row()
        self.assertEqual(1, len(world.rows()))
        self.assertEqual(5, len(row["other_copies"].split("\n")))
        self.assertNotIn(row["file_link"], row["other_copies"])
        self.assertEqual(5, len(row["read_files"].split("\n")))
        self.assertEqual(("Alpha", "2026-12-10", "USD", "50.00", "CHECK", "Not compared yet"), tuple(row[k] for k in ("supplier", "invoice_date", "currency", "goods", "status", "result")))
        # The next hour reads nothing, adds nothing and writes nothing.
        before = world.rows()
        log = self.quiet(world.run("drafts"))
        self.assertEqual(([], 0, before), (log["read"], log["writes"], world.rows()))
        # Copies that arrive later go into the same row, also after a person approved it.
        world.fill(approve=True, approved_check="c-x")
        world.file("70001 again.pdf", form())
        world.file("late twin.pdf", form(), md5=md5("INV 70001.pdf"))
        self.assertEqual(1, len(self.quiet(world.run("drafts"))["read"]))
        self.assertEqual((1, 7, True), (len(world.rows()), len(world.row()["other_copies"].split("\n")), world.row()["approve"]))

    def test_every_cell_of_the_head(self) -> None:
        world = World()
        world.file("INV 70001.pdf", form(charges=[FREIGHT, {"kind": "other", "description": "Bank fee", "amount": "3.5"}, {"kind": "handling", "description": "H", "amount": "1"}],
                                         discount_total="5", tax_amount="2", due_date="2027-01-10"))
        self.quiet(world.run("drafts"))
        row = world.row()
        self.assertEqual({"goods": "50.00", "freight": "40.00", "other_charges": "4.50", "discount": "5.00", "tax": "2.00", "total": "91.50", "due_date": "2027-01-10"},
                         {k: row[k] for k in ("goods", "freight", "other_charges", "discount", "tax", "total", "due_date")})
        self.assertRegex(row["row_id"], r"^sb-[0-9a-f]{12}$")
        self.assertRegex(row["file_link"], r"^https://drive\.google\.com/file/d/file-\w+/view$")

    def test_two_suppliers_may_use_the_same_number(self) -> None:
        world = World([supplier(), supplier("Beta", "400-B001", "EUR", "", BETA_DIR, "Beta GmbH")])
        world.file("70001.pdf", form())
        world.file("70001 b.pdf", form(supplier_name="Beta GmbH", currency="EUR"), BETA_DIR)
        self.quiet(world.run("drafts"))
        self.assertEqual(["Alpha", "Beta"], sorted(r["supplier"] for r in world.rows()))
        self.assertEqual(2, len({r["row_id"] for r in world.rows()}))

    def test_an_excel_file_with_three_invoices_makes_three_rows(self) -> None:
        world = World()
        world.file("December.xlsx", [excel("70001"), excel("70002"), excel("70003")])
        self.quiet(world.run("drafts"))
        self.assertEqual(["70001", "70002", "70003"], sorted(r["invoice_no"] for r in world.rows()))
        # One of the invoices in the next file is older than the start date.
        world.file("Year.xlsx", [excel("70004"), excel("70005", invoice_date="2026-11-30")])
        self.quiet(world.run("drafts"))
        self.assertEqual(["70001", "70002", "70003", "70004"], sorted(r["invoice_no"] for r in world.rows()))

    def test_only_bills_are_picked_up(self) -> None:
        world = World([supplier(pattern="INV|invoice")])
        world.file("INV 70001.pdf", form())
        world.file("Invoice 70002.pdf", form("70002"))
        world.file("packing list.pdf", form("70003"))               # the name does not fit
        world.file("INV 70004.docx", form("70004"))
        world.file("INV 70005.pdf", form("70005"), BETA_DIR)         # nobody's folder
        world.file("INV 70006.pdf", form("70006", document_type="other"))
        world.file("INV 70007.pdf", form("70007", document_type="order_confirmation"))
        world.file("INV 70008.pdf", form("70008", invoice_date="2026-11-30"))
        world.file("INV 70009.pdf", form("70009"), created="2026-10-01T09:00:00+08:00")
        world.file("anything.pdf", form("70010"), INBOX)
        self.quiet(world.run("drafts"))
        self.assertEqual(["70001", "70002", "70010"], sorted(r["invoice_no"] for r in world.rows()))
        self.assertEqual([], self.quiet(world.run("drafts"))["read"], "skipped files are not read again")

    def test_a_bill_that_cannot_be_compared_says_why(self) -> None:
        world = World()
        world.file("a.pdf", unread("several_invoices"))
        world.file("b.pdf", form("70002", document_type="credit_note"))
        world.file("c.pdf", form("70003", supplier_name="Nobody Knows Ltd"), INBOX)
        world.file("d.pdf", form("70004", supplier_name="Nobody Knows Ltd"))
        self.quiet(world.run("drafts"))
        for _ in range(2):  # the hourly check says the same
            found = {r["invoice_no"]: (r["status"], r["result"]) for r in world.rows()}
            self.assertEqual({"": "CANNOT READ", "70002": "BY HAND", "70003": "NO SUPPLIER", "70004": "NO SUPPLIER"}, {k: v[0] for k, v in found.items()})
            self.assertIn("more than one invoice", found[""][1])
            self.assertIn('prints "Nobody Knows Ltd"', found["70003"][1])
            self.assertIn("printed_name", found["70004"][1])
            world.approve("70003")
            self.quiet(world.run("check"))
        self.assertIn("not used", world.row("70003")["note"])
        # A new supplier is a new row in the table, not a build.
        world.data["sheet"]["Stock suppliers"].append(supplier("Gamma", "400-G001", printed="Nobody Knows", folder=""))
        self.quiet(world.run("check"))
        self.assertEqual(("Gamma", "CANNOT MATCH"), (world.row("70003")["supplier"], world.row("70003")["status"]))

    def test_a_readable_copy_takes_over_an_unreadable_one(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", unread())
        self.quiet(world.run("drafts"))
        self.assertEqual("CANNOT READ", world.rows()[0]["status"])
        first = world.rows()[0]["row_id"]
        world.file("70001 unlocked.pdf", form())
        self.quiet(world.run("drafts"))
        self.assertEqual((first, "CHECK"), (world.row()["row_id"], world.row()["status"]))
        self.quiet(world.run("check"))
        named = "- Trust: a copy of this bill cannot be read, look at it yourself: INV 70001.pdf"
        self.assertEqual(("GR-000001", named), (world.row()["receipts"], world.row()["differences"]))

    def test_an_unreadable_file_replaced_by_a_readable_one(self) -> None:
        # The names say nothing: the file itself is the link.
        world = World(ac=books([PO], [GR]))
        old = world.file("scan.pdf", unread())
        self.quiet(world.run("drafts"))
        self.assertEqual("CANNOT READ", world.rows()[0]["status"])
        first = world.rows()[0]["row_id"]
        self.swap(world, old, "scan.pdf", form())
        self.both(world)
        self.assertEqual([(first, "70001", "The bill agrees with GR-000001", "")], [(r["row_id"], r["invoice_no"], r["result"], r["differences"]) for r in world.rows()])

    def test_an_unknown_supplier_with_an_amended_bill(self) -> None:
        world = World([supplier(printed="Other", folder="")])
        world.file("INV 70001.pdf", form(), INBOX)
        self.quiet(world.run("drafts"))
        world.file("INV 70001 amended.pdf", form(invoice_date="2026-12-12"), INBOX)
        self.quiet(world.run("drafts"))
        self.assertEqual(1, len(world.rows()), "the same printed name and number is the same bill")

    def test_a_replaced_file_counts_no_longer(self) -> None:
        world = World(ac=books([PO], [GR]))
        first = world.file("INV 70001.pdf", form(lines=[bill_line(qty=9)]))
        self.assertIn("billed 9, received 10", self.both(world)["differences"])
        self.swap(world, first, "INV 70001.pdf", form())
        row = self.both(world)
        self.assertEqual(("The bill agrees with GR-000001", "50.00", ""), (row["result"], row["goods"], row["other_copies"]))
        # Deleted and put there again as another file: the link follows.
        world.data["drive"] = [f for f in world.data["drive"] if f["id"] != first["id"]]
        new = world.file("INV 70001 b.pdf", form(due_date="2027-01-31"))
        row = self.both(world)
        self.assertEqual(("", "2027-01-31", "https://drive.google.com/file/d/%s/view" % new["id"]), (row["differences"], row["due_date"], row["file_link"]))
        # The first content comes back: it counts again, and the two that are there differ.
        world.file("INV 70001 old.pdf", form(lines=[bill_line(qty=9)]), md5=first["md5Checksum"])
        self.assertIn("the copies of this bill are not the same", self.both(world)["differences"])

    def test_the_same_content_under_a_new_file_keeps_the_row(self) -> None:
        world = World(ac=books([PO], [GR]))
        old = world.file("INV 70001.pdf", form())
        first = self.both(world)
        world.data["drive"] = [f for f in world.data["drive"] if f["id"] != old["id"]]
        new = world.file("INV 70001 moved.pdf", form(), md5=old["md5Checksum"])
        self.quiet(world.run("drafts"))
        self.assertIn(new["id"], world.row()["file_link"])
        self.assertEqual("", world.row()["other_copies"])
        row = self.both(world)
        self.assertIn(new["id"], row["file_link"])
        self.assertEqual((first["check_id"], ""), (row["check_id"], row["differences"]))

    def test_a_bill_whose_files_are_all_gone_says_so(self) -> None:
        gone = "- Trust: no readable file of this bill is in Google Drive any more, so an old reading was compared"
        world = World(ac=books([PO], [GR]))
        old = world.file("INV 70001.pdf", form())
        self.both(world)
        world.approve()
        self.swap(world, old, "scan.pdf", unread())
        row = self.both(world)
        self.assertEqual((1, "CHECK", "70001"), (len(world.rows()), row["status"], row["invoice_no"]))
        self.assertEqual(gone + "\n- Trust: a copy of this bill cannot be read, look at it yourself: scan.pdf", row["differences"])
        world.data["drive"] = [f for f in world.data["drive"] if f["id"] != old["id"]]
        self.assertEqual(gone, self.both(world)["differences"])
        # Its saved reading may go too without an alert while another copy is there.
        world.file("INV 70001 new.pdf", form())
        self.both(world)
        keep = world.data["drive"][-1]["id"]
        gone_reading = world.row()["read_files"].split("\n")[0].split("=")[1].split("@")[0]
        self.assertNotEqual(keep, gone_reading)
        world.data["drive"] = [f for f in world.data["drive"] if f["id"] != gone_reading]
        self.quiet(world.run("check"))
        self.assertEqual("", world.row()["differences"])

    def test_a_file_too_old_to_be_listed_is_not_gone(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        self.both(world)
        world.now = "2027-04-25T10:40:00+08:00"  # 126 days later: the search looks 120 days back
        world.books(books([PO], [GR], as_at="2027-04-25T10:36:00+08:00"))
        self.assertEqual("The bill agrees with GR-000001", self.both(world)["result"])

    def test_a_credit_note_has_its_own_row(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        world.file("CN 70001.xlsx", excel(document_type="credit_note", lines=[bill_line(qty=-2)]))
        for _ in range(2):
            self.quiet(world.run("drafts"))
            self.quiet(world.run("check"))
            self.assertEqual({"invoice": ("CHECK", "The bill agrees with GR-000001"), "credit note": ("BY HAND", "This is a credit note. Check and key it by hand.")},
                             {r["document"]: (r["status"], r["result"]) for r in world.rows()})
        self.assertEqual(2, len({r["row_id"] for r in world.rows()}))
        world.file("CN 70001 copy.pdf", form(document_type="credit_note", lines=[bill_line(qty=-2)]))
        self.quiet(world.run("drafts"))
        self.assertEqual(2, len(world.rows()))

    CREDIT = {"document_type": "credit_note", "lines": [bill_line(qty=-2)]}

    def states(self, world) -> list[tuple]:
        return sorted((r["document"], r["status"], r["invoice_no"]) for r in world.rows())

    def test_an_unreadable_invoice_never_hides_in_its_credit_note(self) -> None:
        credit, locked = ("CN 70001.xlsx", excel(**self.CREDIT)), ("INV 70001.pdf", unread())
        wanted = [("", "CANNOT READ", ""), ("credit note", "BY HAND", "70001")]
        for runs in ([[credit, locked]], [[credit], [locked]], [[locked], [credit]]):
            with self.subTest([len(files) for files in runs]):
                world = World(ac=books([PO], [GR]))
                for files in runs:
                    for name, forms in files:
                        world.file(name, forms)
                    self.hour(world)
                self.assertEqual(wanted, self.states(world))
                told = next(r for r in world.rows() if r["status"] == "CANNOT READ")
                self.assertIn("the file is locked or damaged", told["result"])
                # A readable copy of the invoice takes the unreadable row over, and names the locked file.
                world.file("INV 70001 open.pdf", form())
                self.hour(world)
                self.assertEqual([("credit note", "BY HAND", "70001"), ("invoice", "CHECK", "70001")], self.states(world))
                self.assertIn("cannot be read, look at it yourself: INV 70001.pdf", next(r for r in world.rows() if r["document"] == "invoice")["differences"])

    def test_an_unreadable_part_of_a_file_with_a_credit_note(self) -> None:
        # Without a number, and with the credit note's own number.
        for part, number in ((unread("invoice_number_missing", read_from="spreadsheet"), ""), (unread("several_currencies", invoice_no="70001", read_from="spreadsheet"), "70001")):
            with self.subTest(number):
                world = World(ac=books([PO], [GR]))
                world.file("December.xlsx", [excel(**self.CREDIT), part])
                for _ in range(2):
                    self.hour(world)
                    self.assertEqual([("", "CANNOT READ", number), ("credit note", "BY HAND", "70001")], self.states(world))
                # Its saved reading is lost and made again: both rows stay what they are.
                world.data["drive"] = [f for f in world.data["drive"] if f["parents"] != [READINGS]]
                world.now = "2026-12-20T11:40:00+08:00"
                world.books(books([PO], [GR], as_at="2026-12-20T11:36:00+08:00"))
                self.hour(world)
                self.assertEqual([("", "CANNOT READ", number), ("credit note", "BY HAND", "70001")], self.states(world))

    def test_a_credit_note_replaced_by_an_unreadable_file(self) -> None:
        world = World(ac=books([PO], [GR]))
        old = world.file("CN 70001.pdf", form(**self.CREDIT))
        self.hour(world)
        self.swap(world, old, "CN 70001.pdf", unread())
        self.hour(world)
        self.assertEqual([("", "CANNOT READ", ""), ("credit note", "BY HAND", "70001")], self.states(world))

    def test_an_invoice_and_its_credit_note_in_one_file(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("December.xlsx", [excel(**self.CREDIT), excel()])
        for _ in range(2):
            rows = {r["document"]: (r["status"], r["goods"], r["differences"]) for r in self.hour(world)}
            self.assertEqual({"invoice": ("CHECK", "50.00", ""), "credit note": ("BY HAND", "-10.00", "")}, rows)

    def test_an_unreadable_file_that_is_gone_asks_for_nothing(self) -> None:
        nothing = ("FILE GONE", "The file nobody could read was deleted or replaced in Google Drive. There is nothing to do here.")
        for better in (None, form(due_date="2027-01-31")):  # deleted, or replaced by a readable copy of a bill that has a row
            with self.subTest(better is None):
                world = World(ac=books([PO], [GR]))
                locked = world.file("scan.pdf", unread())
                world.file("INV 70001.pdf", form())
                self.assertEqual(["CANNOT READ", "CHECK"], sorted(r["status"] for r in self.hour(world)))
                world.gone(locked["id"])
                if better:
                    self.swap(world, locked, "scan.pdf", better)
                    self.assertEqual("", self.both(world)["differences"])
                rows = self.hour(world)
                self.assertEqual([nothing], [(r["status"], r["result"]) for r in rows if not r["invoice_no"]])
                # Nobody looks at it again, also when its saved reading is thrown away.
                reading = next(r for r in rows if not r["invoice_no"])["read_files"].split("=")[1].split("@")[0]
                world.gone(reading)
                self.quiet(world.run("drafts"))
                self.assertFalse([url for url in self.quiet(world.run("check"))["urls"] if reading in url])
                # The same file comes back: it asks again.
                world.file("scan again.pdf", unread(), md5=locked["md5Checksum"])
                self.hour(world)
                self.hour(world)
                self.assertEqual(["CANNOT READ", "CHECK"], sorted(r["status"] for r in world.rows()))

    def test_a_corrected_invoice_always_gets_a_row(self) -> None:
        # An Excel file with two currencies shows its number, a locked PDF beside it does not. Both are deleted, one after the
        # other, before the corrected invoice comes. The locked file may lie in the inbox, where no supplier is known.
        mixed = lambda: unread("several_currencies", invoice_no="70001", read_from="spreadsheet")
        for place in (ALPHA_DIR, INBOX):
            for corrected in (form(), mixed()):
                with self.subTest(place=place, outcome=corrected["outcome"]):
                    world = World(ac=books([PO], [GR]))
                    first = world.file("INV 70001.xlsx", mixed())
                    self.hour(world)
                    locked = world.file("INV 70001.pdf", unread(), place)
                    self.hour(world)
                    for old in (first, locked):
                        world.gone(old["id"])
                        # Nobody has seen a good copy yet: the row still says which invoice it is, and asks for it.
                        self.assertEqual([("CANNOT READ", "Alpha", "70001")], [(r["status"], r["supplier"], r["invoice_no"]) for r in self.hour(world)])
                    world.file("INV 70001 corrected.xlsx", corrected)
                    self.assertEqual([("CHECK" if corrected["outcome"] == "read" else "CANNOT READ", "70001")], [(r["status"], r["invoice_no"]) for r in self.hour(world)])

    def test_a_locked_file_without_a_number_follows_the_supplier_table(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("scan.pdf", unread())
        self.assertEqual(["Alpha"], [r["supplier"] for r in self.hour(world)])
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.assertEqual(["Alpha Sports"], [r["supplier"] for r in self.hour(world)])

    def test_a_row_that_lost_its_number_is_found_by_its_id(self) -> None:
        # Someone emptied the cells of a row nobody could read. The bill that has the same row_id still belongs there.
        world = World(ac=books([PO], [GR]))
        old = world.file("INV 70001.xlsx", unread("several_currencies", invoice_no="70001", read_from="spreadsheet"))
        self.hour(world)
        world.gone(old["id"])
        self.hour(world)
        world.fill(invoice_no="", status="FILE GONE")
        world.file("INV 70001 corrected.pdf", form())
        self.assertEqual([("CHECK", "70001")], [(r["status"], r["invoice_no"]) for r in self.hour(world)])

    def test_a_readable_bill_never_becomes_file_gone(self) -> None:
        # Someone emptied its number, and its file is deleted. It is still a bill to pay: the slip is told until it is put right.
        world = World(ac=books([PO], [GR]))
        old = world.file("INV 70001.pdf", form())
        self.hour(world)
        world.fill(invoice_no="")
        world.gone(old["id"])
        self.quiet(world.run("drafts"))
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        self.assertEqual([("CHECK", "")], [(r["status"], r["invoice_no"]) for r in world.rows()])
        world.fill("", invoice_no="70001")
        self.assertEqual([("CHECK", "70001")], [(r["status"], r["invoice_no"]) for r in self.hour(world)])

    def test_an_unreadable_file_replaced_by_another_unreadable_one(self) -> None:
        world = World(ac=books([PO], [GR]))
        locked = world.file("scan.pdf", unread())
        self.hour(world)
        self.swap(world, locked, "scan.pdf", unread("too_many_pages"))
        rows = self.hour(world)
        self.assertEqual([("CANNOT READ", True)], [(r["status"], "too many pages" in r["result"]) for r in rows])

    def later(self, world, now) -> None:
        world.now = now
        world.books(books([PO], [GR], as_at=now.replace(":40:", ":36:")))

    def test_a_file_replaced_in_place_after_120_days(self) -> None:
        world = World(ac=books([PO], [GR]))
        old = world.file("INV 70001.pdf", form(lines=[bill_line(qty=12)]))
        self.assertIn("billed 12", self.both(world)["differences"])
        self.later(world, "2027-04-25T10:40:00+08:00")
        row = self.both(world)
        self.assertIn("billed 12", row["differences"])
        self.assertNotIn("Google Drive any more", row["differences"], "too old to be listed, but still there")
        self.swap(world, old, "INV 70001.pdf", form())
        world.data["drive"][-1].update(createdTime=old["createdTime"], modifiedTime="2027-04-25T09:00:00+08:00")
        for _ in range(2):
            row = self.both(world)
            self.assertEqual(("50.00", ""), (row["goods"], row["differences"]))

    def test_a_row_names_its_own_file_and_not_an_equal_one(self) -> None:
        # The same locked file twice in the folder. The hint names the one the row was made from, wherever it stands in the list.
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        world.file("INV 70001 locked.pdf", unread(), md5=md5("locked"))
        self.both(world)
        world.data["drive"].insert(0, drive_file("Copy of INV 70001 locked.pdf", ALPHA_DIR, md5=md5("locked")))
        world.data["reader"]["file-" + md5("Copy of INV 70001 locked.pdf")[:14]] = [unread()]
        self.assertEqual("- Trust: a copy of this bill cannot be read, look at it yourself: INV 70001 locked.pdf", self.both(world)["differences"])

    def test_a_renamed_file_shows_its_new_name(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        locked = world.file("INV 70001 revised.pdf", unread())
        self.assertIn("look at it yourself: INV 70001 revised.pdf", self.both(world)["differences"])
        for f in world.data["drive"]:
            if f["id"] == locked["id"]:
                f["name"] = "INV 70001 100% \u65e5 (v2).pdf"
        row = self.both(world)
        self.assertEqual("- Trust: a copy of this bill cannot be read, look at it yourself: INV 70001 100% \u65e5 (v2).pdf", row["differences"])
        self.assertIn("INV 70001 100% \u65e5 (v2).pdf https://", row["other_copies"])
        # A row from before the names were kept still shows the name of its reading.
        world.fill(read_files="\n".join("@".join(line.split("@")[:3]) for line in row["read_files"].split("\n")))
        self.quiet(world.run("check"))
        self.assertIn("INV 70001 revised.pdf", world.row()["differences"])

    def test_a_day_is_left_out_when_deciding_that_a_file_is_gone(self) -> None:
        # The search looks 120 days back. A file deleted on the last day of that is left as it is, one day earlier it is gone.
        for now, gone in (("2027-04-18T10:40:00+08:00", False), ("2027-04-17T10:40:00+08:00", True)):
            with self.subTest(now):
                world = World(ac=books([PO], [GR]))
                f = world.file("INV 70001.pdf", form())
                self.both(world)
                self.later(world, now)
                world.gone(f["id"])
                self.assertEqual(gone, "Google Drive any more" in self.both(world)["differences"])

    def test_a_later_start_date_makes_no_file_gone(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form(invoice_date="2026-12-19"), created="2026-12-10T09:00:00+08:00")
        self.both(world)
        self.quiet(world.run("drafts", {"start_date": "2026-12-18"}))
        self.quiet(world.run("check"))
        self.assertEqual("", world.row()["differences"])

    def test_an_old_file_whose_new_twin_was_deleted_is_not_gone(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        self.both(world)
        self.later(world, "2027-04-25T10:40:00+08:00")
        twin = world.file("Copy of INV 70001.pdf", form(), md5=md5("INV 70001.pdf"), created="2027-04-25T09:00:00+08:00")
        world.data["drive"].append({**next(f for f in world.data["drive"] if f["name"] == "INV 70001.pdf"), "modifiedTime": "2027-04-24T09:00:00+08:00", "name": "INV 70001 b.pdf", "id": "file-000000000b"})
        self.both(world)
        self.assertIn("@2027-04-24@", world.row()["read_files"], "the day of the oldest file with this content")
        world.gone(twin["id"])
        self.assertEqual("", self.both(world)["differences"])

    def test_a_deleted_copy_is_no_longer_linked(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        extra = world.file("INV 70001 b.pdf", form())
        self.assertEqual(1, len(self.both(world)["other_copies"].split("\n")))
        world.gone(extra["id"])
        row = self.both(world)
        self.assertNotIn(extra["id"], row["other_copies"] + row["file_link"])
        self.assertEqual("", row["other_copies"])

    def test_the_last_readable_file_is_deleted_beside_a_locked_copy(self) -> None:
        # Row 107: the link keeps to the file that was used, and the locked copy is named beside it, hour after hour.
        for receipts in ([], [GR]):
            for first in (form(), form(document_type="credit_note")):
                with self.subTest(receipts=len(receipts), document=first["document_type"]):
                    world = World(ac=books([PO], receipts))
                    good = world.file("INV 70001.pdf", first)
                    locked = world.file("INV 70001 locked.pdf", unread(invoice_no="70001"))
                    before = self.hour(world)
                    row = next(i for i, r in enumerate(before) if r["document"])
                    self.assertIn(good["id"], before[row]["file_link"])
                    world.gone(good["id"])
                    for hour in range(3):
                        for which in ("drafts", "check"):
                            self.quiet(world.run(which))
                            now = world.rows()[row]
                            self.assertIn(good["id"], now["file_link"], (hour, which))
                            if first["document_type"] == "invoice":
                                self.assertEqual("INV 70001 locked.pdf https://drive.google.com/file/d/%s/view" % locked["id"], now["other_copies"], (hour, which))

    def test_the_used_file_is_deleted_beside_a_locked_and_a_readable_copy(self) -> None:
        # The link goes to the copy that can be read at once, not to the locked one first.
        world = World(ac=books([PO], [GR]))
        locked = world.file("INV 70001 locked.pdf", unread())
        self.hour(world)
        used = world.file("INV 70001.xlsx", excel())
        other = world.file("INV 70001.pdf", form())
        self.assertIn(used["id"], self.both(world)["file_link"])
        world.gone(used["id"])
        for which in ("drafts", "check", "drafts", "check"):
            self.quiet(world.run(which))
            self.assertIn(other["id"], world.row()["file_link"], which)
            self.assertIn(locked["id"], world.row()["other_copies"], which)

    def test_the_link_of_a_row_nobody_could_read_goes_to_the_file_that_is_left(self) -> None:
        world = World(ac=books([PO], [GR]))
        first = world.file("INV 70001.xlsx", unread("several_currencies", invoice_no="70001", read_from="spreadsheet"))
        self.hour(world)
        left = world.file("INV 70001 locked.pdf", unread())
        self.hour(world)
        world.gone(first["id"])
        for which in ("drafts", "check", "drafts", "check"):
            self.quiet(world.run(which))
            self.assertIn(left["id"], world.row()["file_link"], which)

    def test_a_missing_old_reading_is_told(self) -> None:
        world = World(ac=books([PO], [GR]))
        f = world.file("INV 70001.pdf", form())
        before = self.both(world)
        world.gone(f["id"])
        self.quiet(world.run("drafts"))
        world.gone(before["read_files"].split("=")[1].split("@")[0])
        self.alerted(world.run("check"), "SB_READING_MISSING")
        self.assertEqual((before["status"], before["result"], True), (world.row()["status"], world.row()["result"], "not compared" in world.row()["note"]))

    def test_an_unreadable_bill_with_a_number_keeps_it_when_its_file_is_gone(self) -> None:
        world = World(ac=books([PO], [GR]))
        f = world.file("scan.xlsx", unread("several_currencies", invoice_no="70002", read_from="spreadsheet"))
        self.hour(world)
        world.gone(f["id"])
        self.assertEqual([("CANNOT READ", "70002")], [(r["status"], r["invoice_no"]) for r in self.hour(world)])

    def test_the_supplier_table(self) -> None:
        cases = {
            "creditor_code is empty": [supplier(code="")],
            "currency is not a code": [supplier(currency="dollar")],
            "tax_expected must be": [supplier(tax="")],
            "does not fit row 3": [supplier(), supplier(code="400-A002", folder=BETA_DIR)],
            "Row 2 of Stock suppliers cannot be used: it does not fit row 3": [supplier("Alfa"), supplier()],
            "More than one row": [supplier(), supplier("Beta", "400-B001")],
            "prints the name of Beta": [supplier(printed="Other"), supplier("Beta", "400-B001", folder=BETA_DIR)],
        }
        for reason, table in cases.items():
            with self.subTest(reason):
                world = World(table)
                world.file("INV 70001.pdf", form())
                self.quiet(world.run("drafts"))
                self.assertEqual("NO SUPPLIER", world.row()["status"])
                self.assertIn(reason, world.row()["result"])
        # Two folders of one supplier, a pasted web address, and a row that is not active.
        world = World([supplier(folder="https://drive.google.com/drive/folders/" + ALPHA_DIR), supplier(folder=BETA_DIR), supplier("Old", "400-A001", active=False)])
        world.file("INV 70001.pdf", form(), BETA_DIR)
        self.quiet(world.run("drafts"))
        self.assertEqual("Alpha", world.row()["supplier"])

    def test_long_lists_from_google_are_read_to_the_end(self) -> None:
        world = World()
        for i in range(7):
            world.file("INV 7000%d.pdf" % i, form("7000%d" % i))
        self.quiet(world.run("drafts", page_size=2))
        self.assertEqual(7, len(world.rows()))
        self.assertEqual([], self.quiet(world.run("drafts", page_size=2))["read"])

    def test_a_reading_that_was_saved_empty_is_read_again(self) -> None:
        # Drive makes the file first and fills it afterwards. When the second step fails, an empty file stays behind.
        world = World()
        f = world.file("INV 70001.pdf", form())
        self.quiet(world.run("drafts", save_breaks_off=True))
        empty = [x for x in world.data["drive"] if x["parents"] == [READINGS]]
        self.assertEqual(([""], []), ([x["content"] for x in empty], world.rows()))
        self.assertEqual([f["id"]], self.quiet(world.run("drafts"))["read"])
        self.assertEqual(("CHECK", 1), (world.row()["status"], len([x for x in world.data["drive"] if x["parents"] == [READINGS]])))
        self.assertEqual([], self.quiet(world.run("drafts"))["read"])

    def test_a_reading_that_is_never_saved_is_told_after_six_hours(self) -> None:
        world = World()
        world.file("INV 70001.pdf", form(), created="2026-12-20T04:00:00+08:00")
        self.alerted(world.run("drafts", save_breaks_off=True), "SB_FILE_NOT_READ")

    def test_the_alerts_name_every_cause(self) -> None:
        def told(world, code, **run) -> str:
            alert = self.alerted(world.run("drafts", **run), code)
            return next(line for line in alert["lines"] if line.startswith(code + ": "))
        # A new file that stays unread: the reading failed, or its result could not be saved.
        early = {"created": "2026-12-20T04:00:00+08:00"}
        for forms, run, step in (("error", {}, "AP Bills - Read Invoice"), ([form()], {"save_fails": True}, "AP Approvals - Save Queue File")):
            world = World()
            world.file("INV 70001.pdf", forms, **early)
            self.assertIn(step, told(world, "SB_FILE_NOT_READ", **run))
        # A bill whose row_id another row has: someone changed that row, or it is there twice.
        def start() -> World:
            world = World([supplier(), supplier("Beta", "400-B001", folder=BETA_DIR, printed="Beta GmbH")], ac=books([PO], [GR]))
            world.file("INV 70001.pdf", form())
            self.hour(world)
            return world
        def again(world) -> str:
            world.file("INV 70001 b.pdf", form(invoice_date="2026-12-11"), INBOX)
            return told(world, "SB_ROW_ID_TAKEN")
        for cells in ({"invoice_no": "70009"}, {"supplier": "Beta"}, {"document": "credit note"}):
            world = start()
            world.fill(**cells)
            self.assertIn("supplier, document or invoice number was changed by hand", again(world))
        world = start()
        world.data["sheet"]["Stock bills"].append(list(world.data["sheet"]["Stock bills"][1]))
        self.assertIn("that is there twice", again(world))
        # The supplier's row was wrong during the last check. It is right again, and the next hour puts the bill in its row.
        world = start()
        world.data["sheet"]["Stock suppliers"][1] = supplier(currency="dollar")
        self.quiet(world.run("check"))
        world.data["sheet"]["Stock suppliers"][1] = supplier()
        self.assertIn("Stock suppliers was just corrected", again(world))
        self.hour_after_alert(world)

    def hour_after_alert(self, world) -> None:
        self.quiet(world.run("check"))
        self.quiet(world.run("drafts"))
        self.assertEqual(1, len(world.rows()))

    def test_a_list_that_stops_early_is_refused(self) -> None:
        # 50 pages is the limit of one search: what comes after them must not go missing without a word.
        world = World()
        for i in range(52):
            world.file("INV 7%04d.pdf" % i, form("7%04d" % i))
        self.alerted(world.run("drafts", page_size=1), "SB_DRIVE_LIST")
        self.assertEqual([], world.rows())

    def test_many_new_files_are_read_over_several_hours(self) -> None:
        world = World()
        for i in range(5):
            world.file("bad %d.pdf" % i, [{**unread("ai"), "outcome": "failed"}])
        world.file("INV 70001.pdf", form())
        for hour in range(4):
            world.now = "2026-12-20T%d:40:00+08:00" % (10 + hour)
            self.assertLessEqual(len(self.quiet(world.run("drafts", {"files_per_run": "2"}))["read"]), 2)
        self.assertEqual("70001", world.row()["invoice_no"], "files that keep failing hold nobody up")

    def test_a_file_the_reader_cannot_reach_is_tried_again_and_told_after_six_hours(self) -> None:
        world = World()
        f = world.file("INV 70001.pdf", [{**unread("ai"), "outcome": "failed"}], created="2026-12-20T08:50:00+08:00")
        for hour, told in ((10, False), (14, False), (15, True), (16, False), (23, False)):
            world.now = "2026-12-20T%d:00:00+08:00" % hour
            log = world.run("drafts")
            self.assertEqual([f["id"]], log["read"])
            self.alerted(log, "SB_FILE_NOT_READ") if told else self.quiet(log)
        world.now = "2026-12-21T09:40:00+08:00"
        self.alerted(world.run("drafts"), "SB_FILE_NOT_READ")
        self.assertEqual([], world.rows())
        world.data["reader"][f["id"]] = "error"
        world.now = "2026-12-21T10:40:00+08:00"
        self.quiet(world.run("drafts"))
        world.data["reader"][f["id"]] = [form()]
        self.quiet(world.run("drafts"))
        self.assertEqual("CHECK", world.row()["status"])

    def test_a_reading_that_was_not_saved_makes_no_row(self) -> None:
        world = World()
        world.file("INV 70001.pdf", form())
        self.quiet(world.run("drafts", save_fails=True))
        self.assertEqual([], world.rows())
        self.assertEqual(1, len(self.quiet(world.run("drafts"))["read"]))
        self.assertEqual(1, len(world.rows()))

    def test_a_bill_too_long_to_keep_says_so(self) -> None:
        world = World()
        world.file("INV 70001.pdf", form(lines=[bill_line(description="x" * 700) for _ in range(300)]))
        world.file("INV 70002.pdf", form("70002", supplier_name="Alpha Outdoor \u00c5\u65e5", lines=[bill_line(description="\u65e5\u672c") for _ in range(200)]))
        self.quiet(world.run("drafts"))
        self.assertEqual({"CANNOT READ", "CHECK"}, {r["status"] for r in world.rows()})
        self.assertIn("too long", next(r["result"] for r in world.rows() if r["status"] == "CANNOT READ"))

    def test_a_sorted_sheet(self) -> None:
        world = World()
        for i in (1, 2, 3):
            world.file("INV 7000%d.pdf" % i, form("7000%d" % i))
        self.quiet(world.run("drafts"))
        world.file("70001 again.pdf", form("70001"))
        world.file("INV 70004.pdf", form("70004"))
        self.quiet(world.run("drafts", before_read={"Read Sheet Again": "reverse"}))
        self.assertEqual(4, len(world.rows()))
        self.assertEqual(["70001"], [r["invoice_no"] for r in world.rows() if "again" in r["other_copies"]])
        # A sort between reading and writing is seen when the rows are read back.
        world.file("70002 again.pdf", form("70002"))
        self.alerted(world.run("drafts", sort_before_write=True), "SB_ROWS_MOVED")

    def test_nothing_is_written_over_what_people_typed(self) -> None:
        world = World()
        world.data["sheet"]["Stock bills"] += [[""] * 21 + [False], ["", "my own note"]]
        world.file("INV 70001.pdf", form())
        self.quiet(world.run("drafts"))
        self.assertEqual(("70001", ["", "my own note"]), (world.row()["invoice_no"], world.data["sheet"]["Stock bills"][2]))
        world.file("INV 70002.pdf", form("70002"))
        log = world.run("drafts")
        self.alerted(log, "SB_ROW_NOT_EMPTY")
        self.assertEqual(0, log["writes"])

    def test_a_doubled_row_is_left_alone(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        self.quiet(world.run("drafts"))
        rows = world.data["sheet"]["Stock bills"]
        rows.append(list(rows[1]))
        before = copy.deepcopy(rows)
        for which in ("drafts", "check"):
            self.alerted(world.run(which), "SB_ROW_ID_TWICE")
            self.assertEqual(before, world.data["sheet"]["Stock bills"])

    def test_failures_are_told_and_write_nothing(self) -> None:
        steps = {"Read Sheet": "SB_SHEET_READ", "List Folders": "SB_DRIVE_LIST", "List Recent Files": "SB_DRIVE_LIST", "List Saved Readings": "SB_DRIVE_LIST",
                 "List Readings Again": "SB_DRIVE_LIST", "Read Sheet Again": "SB_SHEET_READ", "Download Reading": "SB_READING_MISSING", "Write Rows": "SB_SHEET_WRITE"}
        for step, code in steps.items():
            with self.subTest(step):
                world = World()
                world.file("INV 70001.pdf", form())
                self.alerted(world.run("drafts", fail={step: 503}), code)
                self.assertEqual([], world.rows())
                self.quiet(world.run("drafts"))
                self.assertEqual(1, len(world.rows()))
        world = World()
        self.alerted(world.run("drafts", {"start_date": "REPLACE_WITH_FIRST_INVOICE_DATE"}), "SB_SETTINGS")
        self.alerted(world.run("drafts", {"inbox_folder_id": "REPLACE_WITH_AP_INBOX_FOLDER_ID"}), "SB_SETTINGS")
        world.data["sheet"]["Stock bills"][0][3] = "date"
        self.alerted(world.run("drafts"), "SB_SHEET_COLUMNS")


class StepNotRunTests(Case):
    """n8n cannot run a Code step and hands on what the step was given, as if it were the result."""

    STEPS = {which: [n["name"] for n in w["nodes"] if n["type"].endswith(".code")] for which, w in WORKFLOWS.items()}

    ACTS = {"drafts": {"Plan Reading": "Read Invoice", "Keep What Was Read": "Save Reading", "Plan Rows": "Download Reading", "Place Bills In Rows": "Write Rows"},
            "check": {"Plan Check": "Download Reading", "Pick Queue Files": "Write Rows", "Plan Hand-Over": "Write Rows", "Build Sheet Update": "Write Rows"}}

    @staticmethod
    def new_bills() -> World:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        world.file("December.xlsx", [excel("70002"), unread("several_currencies", invoice_no="70003", read_from="spreadsheet")])
        return world

    @classmethod
    def with_a_problem(cls) -> World:
        # Nothing new, but there is something to tell: a number was typed over, and a new bill finds its place taken.
        world = cls.new_bills()
        world.run("drafts")
        world.run("check")
        world.fill("70002", invoice_no="70009", supplier="Beta")
        world.file("INV 70002.pdf", form("70002"))
        world.file("INV 70005.pdf", form("70005"))
        return world

    def sheet(self, world: World) -> list:
        return copy.deepcopy(world.data["sheet"]["Stock bills"])

    def one_run(self, start: World, which: str, steps: list) -> None:
        good, world = copy.deepcopy(start), copy.deepcopy(start)
        good.run(which, ON)
        before, after = self.sheet(world), self.sheet(good)
        log = world.run(which, ON, not_run=steps)
        self.assertIn(self.sheet(world), (before, after), "no wrong and no empty row")
        self.assertFalse({self.ACTS[which].get(s) for s in steps} & set(log["steps"]), "nothing is done with what is no result")
        self.assertTrue(set(steps) & set(log["steps"]))
        self.assertTrue(log["failed"], "a green run would say that all is well")
        # The step that unpacks is n8n's own. It stops on a file without its ending, but cannot say why.
        self.alerted(log, "unexpected_error" if steps == ["Name As Packed File"] else "SB_STEP_NOT_RUN")
        # The next hour does what this one left.
        world.run(which, ON)
        good.run(which, ON)
        self.assertEqual(self.sheet(good), self.sheet(world))

    def test_every_step_alone_and_all_together(self) -> None:
        self.assertEqual({"drafts": 6, "check": 9}, {which: len(steps) for which, steps in self.STEPS.items()})
        for name, start in (("new bills", self.new_bills()), ("a problem to tell", self.with_a_problem())):
            for which, steps in self.STEPS.items():
                if which == "check":
                    start.run("drafts")
                for not_run in [[s] for s in steps] + [steps]:
                    with self.subTest(world=name, run=which, not_run=not_run):
                        self.one_run(start, which, not_run)


class AlertKeyTests(Case):
    """XB Ops Alert Email sends one key once in 60 minutes. The two workflows run ten minutes apart (row 133)."""

    OPS = {n["name"]: n for n in load(WF / "ops_alert_email.workflow.json")["nodes"]}

    def emailed(self, sent: dict, now: dict, minutes: int) -> bool:
        """Is the alert `now` emailed, `minutes` after the alert `sent` was?"""
        at = datetime.now(timezone.utc).timestamp()
        step = lambda name, data, refs: runtime.run_code_steps([{"code": self.OPS[name]["parameters"]["jsCode"], "input": [{"json": data}], "refs": refs}])[0]
        valid = step("Validate Alert Request", {**now, "report": None}, {})["output"]
        when = datetime.fromtimestamp(at - minutes * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        log = {"id": 1, "system": sent["system"], "key": sent["key"], "severity": sent["severity"], "outcome": "sent", "code": "", "folded_count": 0, "sent_at": when}
        return step("Decide Fold Or Send", log, {"Validate Alert Request": valid})["output"][0]["json"]["mail"] is not None

    def test_one_cause_is_heard_from_both(self) -> None:
        def alert(which, start, **run) -> dict:
            return start().run(which, **run)["alerts"][0]

        def found() -> World:
            world = StepNotRunTests.new_bills()
            world.run("drafts")
            return world

        def doubled() -> World:
            world = found()
            world.data["sheet"]["Stock bills"].append(list(world.data["sheet"]["Stock bills"][1]))
            return world
        causes = {"SB_STEP_NOT_RUN": (found, {"not_run": ["Check Rows Written", "Plan Reading", "Plan Check"]}), "SB_SETTINGS": (found, {"settings": {"spreadsheet_id": "x"}}),
                  "SB_ROW_ID_TWICE": (doubled, {})}
        for code, (start, run) in causes.items():
            with self.subTest(code):
                find, check = alert("drafts", start, **run), alert("check", start, **run)
                for one in (find, check):
                    self.assertIn(code, " ".join(one["lines"]))
                    self.assertTrue(one["key"].endswith(":" + code.lower()))
                self.assertTrue(self.emailed(find, check, 10), "Find at :40 stopped, the check at :50 too")
                self.assertTrue(self.emailed(check, find, 50))
                # The next hour's alert of the same workflow is a repeat until the 60 minutes are over.
                for which, one in (("drafts", find), ("check", check)):
                    again = alert(which, start, **run)
                    self.assertFalse(self.emailed(one, again, 59))
                    self.assertTrue(self.emailed(one, again, 60))


class HandChangedRowTests(Case):
    """The workflow's own cells typed over by a person: it is told, nothing is hidden, and the right value puts all right (row 102)."""

    LOCKED = "- Trust: a copy of this bill cannot be read, look at it yourself: INV 70001 locked.pdf"

    def start(self, locked=True, first=None) -> World:
        world = World(ac=books([PO], [GR]))
        if first:
            first(world)
            self.hour(world)
        world.file("INV 70001.pdf", form())
        self.hour(world)
        if locked:
            world.file("INV 70001 locked.pdf", unread())
            self.hour(world)
        return world

    def told(self, world) -> list[dict]:
        world.run("drafts")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        self.assertIn("was changed by hand", " ".join(r["note"] for r in world.rows()))
        return world.rows()

    def test_a_number_typed_over_or_emptied_is_told_and_heals(self) -> None:
        for locked in (False, True):
            for typed in ("70009", ""):
                with self.subTest(locked=locked, typed=typed):
                    world = self.start(locked)
                    before = world.row()
                    world.fill(invoice_no=typed)
                    for _ in range(2):
                        row, = self.told(world)
                        self.assertEqual((typed, "invoice", "CHECK", before["check_id"]), tuple(row[k] for k in ("invoice_no", "document", "status", "check_id")))
                    world.fill(typed, invoice_no="70001")
                    self.assertEqual({**before, "note": ""}, self.both(world))

    def test_the_locked_copy_is_deleted_after_the_slip(self) -> None:
        world = self.start()
        world.fill(invoice_no="70009")
        self.told(world)
        world.gone("file-" + md5("INV 70001 locked.pdf")[:14])
        self.told(world)
        world.fill("70009", invoice_no="70001")
        self.assertEqual(("CHECK", ""), tuple(self.both(world)[k] for k in ("status", "differences")))

    def test_the_real_bill_with_the_typed_number_comes(self) -> None:
        # The row was made for 70001, so it stays told. Put right, it lets the file of 70009 go, and that bill gets its own row.
        world = self.start()
        world.fill(invoice_no="70009")
        self.told(world)
        world.file("INV 70009.pdf", form("70009"))
        self.assertEqual(1, len(self.told(world)))
        world.fill("70009", invoice_no="70001")
        self.hour(world)
        self.hour(world)
        self.assertEqual({"70001", "70009"}, {r["invoice_no"] for r in world.rows()})
        self.assertNotIn("INV 70009", world.row()["other_copies"] + world.row()["read_files"])
        self.assertNotIn("INV 70001", world.row("70009")["other_copies"] + world.row("70009")["read_files"])
        self.assertIn("INV 70001 locked.pdf", world.row()["differences"])

    def test_the_real_bill_comes_to_a_row_made_from_a_locked_file(self) -> None:
        # Its row_id says nothing about the number. The bill that does not belong there any more gets a row of its own.
        world = self.start(False, lambda w: w.file("INV 70001 locked.pdf", unread()))
        self.assertEqual(1, len(world.rows()))
        world.fill(invoice_no="70009")
        self.told(world)
        world.file("INV 70009.pdf", form("70009"))
        self.hour(world)
        self.hour(world)
        self.assertEqual(["70001", "70009"], sorted(r["invoice_no"] for r in world.rows()))

    def test_the_number_of_another_bill_in_the_same_file(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("December.xlsx", [excel("70001"), excel("70002")])
        self.hour(world)
        world.data["sheet"]["Stock bills"][1][COLUMNS.index("invoice_no")] = "70002"
        self.assertEqual(["70002", "70002"], [r["invoice_no"] for r in self.told(world)])
        world.data["sheet"]["Stock bills"][1][COLUMNS.index("invoice_no")] = "70001"
        self.assertEqual(["70001", "70002"], [r["invoice_no"] for r in self.hour(world)])

    def test_the_number_of_a_row_nobody_could_read(self) -> None:
        mixed = unread("several_currencies", invoice_no="70001", read_from="spreadsheet")
        for typed in ("70009", ""):
            for gone in (False, True):
                with self.subTest(typed=typed, gone=gone):
                    world = World(ac=books([PO], [GR]))
                    old = world.file("INV 70001.xlsx", mixed)
                    self.hour(world)
                    world.file("INV 70001 locked.pdf", unread())
                    self.hour(world)
                    world.fill(invoice_no=typed)
                    if gone:
                        for f in (old["id"], "file-" + md5("INV 70001 locked.pdf")[:14]):
                            world.gone(f)
                    self.assertEqual([(typed, "CANNOT READ")], [(r["invoice_no"], r["status"]) for r in self.told(world)])
                    if typed:  # the real one comes meanwhile
                        world.file("INV 70009.pdf", form("70009"))
                        self.told(world)
                    world.fill(typed, invoice_no="70001")
                    self.hour(world)
                    rows = self.hour(world)
                    self.assertEqual([("70001", "CANNOT READ", "")] + ([("70009", "CHECK", "invoice")] if typed else []), sorted((r["invoice_no"], r["status"], r["document"]) for r in rows))

    def test_a_number_typed_into_the_row_of_a_scan_is_kept(self) -> None:
        # No file of the row shows any number: the person read it on the paper.
        world = World(ac=books([PO], [GR]))
        world.file("scan.pdf", unread())
        self.hour(world)
        world.fill("", invoice_no="70001")
        self.assertEqual([("70001", "CANNOT READ")], [(r["invoice_no"], r["status"]) for r in self.hour(world)])
        world.file("Invoice 70001 corrected.pdf", form())
        self.assertEqual([("70001", "CHECK")], [(r["invoice_no"], r["status"]) for r in self.hour(world)])

    def test_an_emptied_document_heals_by_itself(self) -> None:
        world = self.start()
        before = world.row()
        world.fill(document="")
        self.assertEqual(before, self.both(world))
        # Also of a credit note, whose file holds a part that nobody could read, or the invoice with the same number.
        credit = excel(document_type="credit_note", lines=[bill_line(qty=-2)])
        for part, other in ((unread("invoice_number_missing", read_from="spreadsheet"), ("", "CANNOT READ", "")), (excel(), ("invoice", "CHECK", "70001"))):
            with self.subTest(other[1]):
                world = World(ac=books([PO], [GR]))
                world.file("December.xlsx", [credit, part])
                rows = self.hour(world)
                for sheet_row in world.data["sheet"]["Stock bills"][1:]:
                    if sheet_row[COLUMNS.index("status")] == "BY HAND":
                        sheet_row[COLUMNS.index("document")] = ""
                # A locked file that comes in the same hour is not hidden there either.
                world.file("INV 70001 locked.pdf", unread())
                self.hour(world)
                kept = [r for r in world.rows() if "December.xlsx" in r["read_files"]]
                self.assertEqual(sorted([("credit note", "BY HAND", "70001"), other]), sorted((r["document"], r["status"], r["invoice_no"]) for r in kept))
                self.assertNotIn("locked", next(r for r in kept if r["document"] == "credit note")["read_files"])
                self.assertEqual({r["row_id"] for r in rows}, {r["row_id"] for r in kept})

    def test_number_and_document_emptied(self) -> None:
        for gone in (False, True):
            with self.subTest(gone=gone):
                world = self.start(first=lambda w: w.file("scan 1.pdf", unread()))
                world.fill(invoice_no="", document="")
                if gone:
                    for name in ("INV 70001.pdf", "INV 70001 locked.pdf"):
                        world.gone("file-" + md5(name)[:14])
                rows = self.told(world)
                self.assertEqual(["CANNOT READ", "CHECK"], sorted(r["status"] for r in rows))
                for row in world.data["sheet"]["Stock bills"][1:]:
                    if row[COLUMNS.index("status")] == "CHECK":
                        row[COLUMNS.index("invoice_no")] = "70001"
                self.hour(world)
                self.assertEqual("invoice", world.row()["document"])

    def test_a_credit_note_whose_document_was_emptied_while_it_was_set_aside(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("CN 70001.pdf", form(document_type="credit_note", lines=[bill_line(qty=-2)]))
        self.hour(world)
        world.fill(set_aside=True)
        self.hour(world)
        world.fill(set_aside=False, document="", supplier="Somebody")  # so its row_id does not help either
        self.told(world)
        world.fill(document="credit note")
        self.assertEqual("BY HAND", self.both(world)["status"])

    def test_number_and_document_emptied_in_a_row_made_for_a_scan(self) -> None:
        # Its row_id names no number, so only the status still says that it holds an invoice.
        part = unread("several_currencies", invoice_no="70002", read_from="spreadsheet")
        world = World(ac=books([PO], [GR]))
        scan = world.file("scan 70001.xlsx", unread())
        self.hour(world)
        self.swap(world, scan, "scan 70001.xlsx", [excel(), part])
        self.assertEqual([("70001", "CHECK"), ("70002", "CANNOT READ")], [(r["invoice_no"], r["status"]) for r in self.hour(world)])
        world.fill(invoice_no="", document="")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        world = World(ac=books([PO], [GR]))
        scan = world.file("scan.pdf", unread())
        self.hour(world)
        good = self.swap(world, scan, "scan.pdf", form())
        locked = world.file("INV 70001 locked.pdf", unread())
        self.hour(world)
        self.assertEqual([("70001", "invoice", "CHECK")], [(r["invoice_no"], r["document"], r["status"]) for r in self.hour(world)])
        before = world.row()
        world.fill(invoice_no="", document="")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        # The next search finds a bill without a row and the row that lost it.
        self.assertEqual(before, self.both(world))
        world.fill(invoice_no="", document="")
        for f in (good, locked):
            world.gone(f["id"])
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        self.both(world)
        world.fill(invoice_no="", document="")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")  # also when Drive has none of its files any more
        after = self.both(world)
        self.assertEqual((before["row_id"], "invoice", "CHECK"), (after["row_id"], after["document"], after["status"]))

    def test_the_number_of_an_unreadable_bill_emptied_after_its_supplier_was_renamed(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.xlsx", unread("several_currencies", invoice_no="70001", read_from="spreadsheet"))
        self.hour(world)
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.hour(world)
        world.fill(invoice_no="")
        self.told(world)

    def test_another_bill_never_takes_the_row_that_lost_its_number(self) -> None:
        # In one file with the bill of the row.
        world = self.start(locked=False)
        world.file("both.xlsx", [form("70009"), form()])
        self.hour(world)
        world.fill(invoice_no="")
        world.data["reader"]["file-" + md5("both.xlsx")[:14]] = [form("70010"), form("70009"), form()]
        self.read_again(world, world.rows()[1])
        self.assertEqual(["70001", "70009", "70010"], [r["invoice_no"] for r in self.hour(world)])
        # In the place of the file nobody could read.
        world = World(ac=books([PO], [GR]))
        old = world.file("INV 70001.xlsx", unread("several_currencies", invoice_no="70001", read_from="spreadsheet"))
        self.hour(world)
        world.fill(invoice_no="")
        self.swap(world, old, "INV 70009.pdf", form("70009"))
        self.assertEqual([("", "CANNOT READ"), ("70009", "CHECK")], [(r["invoice_no"], r["status"]) for r in self.told(world)])

    def test_a_document_typed_over_is_told_and_heals(self) -> None:
        world = self.start()
        before = world.row()
        for typed in ("credit note", "Rechnung"):
            world.fill(document=typed)
            self.told(world)
            world.fill(document="invoice")
            self.assertEqual({**before, "note": ""}, self.both(world))


    def test_a_supplier_typed_over_is_put_back(self) -> None:
        # Row 106: also when the number of the row stands only on a file that is gone. The locked copy shows none.
        two = [supplier(), supplier("Beta", "400-B001", folder=BETA_DIR, printed="Beta GmbH")]
        part = unread("several_currencies", invoice_no="70001", read_from="spreadsheet")
        for first, place, state in ((part, ALPHA_DIR, "CANNOT READ"), ({**part, "supplier_name": "Alpha Outdoor"}, INBOX, "CANNOT READ"), (form(), ALPHA_DIR, "CHECK")):
            for locked_in in (ALPHA_DIR, INBOX):
                for deleted in (True, False):
                    with self.subTest(state=state, place=place, locked_in=locked_in, deleted=deleted):
                        world = World(two, ac=books([PO], [GR]))
                        old = world.file("INV 70001.xlsx", first, place)
                        self.hour(world)
                        world.file("INV 70001 locked.pdf", unread(), locked_in)
                        self.hour(world)
                        if deleted:
                            world.gone(old["id"])
                        self.hour(world)
                        before = self.both(world)
                        self.assertEqual(("Alpha", state), (before["supplier"], before["status"]))
                        world.fill(supplier="Beta")
                        self.quiet(world.run("check"))
                        self.assertEqual(before, world.row())
                        self.assertEqual(before, self.both(world))

    def test_the_file_with_the_number_says_whose_bill_it_is(self) -> None:
        # Nobody knew Alpha when its bill came, so Beta's locked file joined the row by its name and the row was called Beta's.
        world = World([supplier("Beta", "400-B001", folder=BETA_DIR, printed="Beta GmbH")], ac=books([PO], [GR]))
        old = world.file("70001.xlsx", unread("several_currencies", invoice_no="70001", read_from="spreadsheet", supplier_name="Alpha Outdoor"), INBOX)
        self.hour(world)
        world.file("INV 70001.pdf", unread(), BETA_DIR)
        self.hour(world)
        world.gone(old["id"])
        self.assertEqual("Beta", self.both(world)["supplier"])
        world.data["sheet"]["Stock suppliers"].append(supplier())
        self.assertEqual("Alpha", self.both(world)["supplier"])

    def test_what_a_person_types_into_the_row_of_a_scan_nobody_knows_is_kept(self) -> None:
        # No file says whose bill it is or which number it has, so nothing is there to put back.
        world = World(ac=books([PO], [GR]))
        world.file("scan.pdf", unread(), INBOX)
        self.hour(world)
        world.fill("", invoice_no="70001", supplier="Alpha")
        for _ in range(2):
            self.assertEqual(("Alpha", "CANNOT READ"), tuple(self.both(world)[k] for k in ("supplier", "status")))

    def december(self, *forms, more=()) -> World:
        """One Excel file with several bills, found and compared."""
        world = World(ac=books([PO], [GR]))
        world.file("December.xlsx", list(forms))
        for name, reading in more:
            world.file(name, reading)
        self.hour(world)
        return world

    def cell(self, world, number, **cells) -> None:
        """Types over cells of the first row with this number."""
        row = next(r for r in world.data["sheet"]["Stock bills"][1:] if r[COLUMNS.index("invoice_no")] == number)
        row.extend([""] * (len(COLUMNS) - len(row)))
        for name, value in cells.items():
            row[COLUMNS.index(name)] = value

    def bills(self, world) -> list[tuple]:
        return sorted((r["invoice_no"], r["document"], r["status"]) for r in world.rows())

    def test_one_bill_of_a_file_joined_the_wrong_row(self) -> None:
        # 70009 came into the row whose number was typed over. The file also holds 70002, and that bill has its own row.
        part = unread("several_currencies", invoice_no="70009", read_from="spreadsheet")
        blank = unread("invoice_number_missing", read_from="spreadsheet")
        for forms, state in (([excel("70009"), excel("70002")], ("70009", "invoice", "CHECK")), ([part, excel("70002")], ("70009", "", "CANNOT READ")),
                             ([excel("70009"), blank], ("70009", "invoice", "CHECK"))):
            with self.subTest(state=state, parts=[f["reason"] for f in forms]):
                world = self.start(False)
                world.fill(invoice_no="70009")
                self.told(world)
                world.file("December.xlsx", forms)
                self.told(world)
                world.fill("70009", invoice_no="70001")
                self.hour(world)
                rows = self.hour(world)
                others = [("70002", "invoice", "CHECK")] if forms[1]["invoice_no"] == "70002" else []
                self.assertEqual(sorted([("70001", "invoice", "CHECK"), *others, state]), self.bills(world))
                self.assertEqual(rows, self.hour(world), "nothing moves any more")
                self.assertNotIn("Download Reading", self.quiet(world.run("drafts"))["steps"], "every bill is known to have its row")
                self.assertEqual([], [r["row_id"] for r in rows if r["invoice_no"] == "70001" and "December.xlsx" in r["read_files"] and forms[1] is not blank])

    def test_one_bill_of_a_file_dragged_over_another_after_a_rename(self) -> None:
        # The renamed supplier hides from the row_id that the row was made for 70001. The bill must not be gone with its number.
        part = unread("several_currencies", invoice_no="70002", read_from="spreadsheet")
        for second, state in ((excel("70002"), ("70002", "invoice", "CHECK")), (part, ("70002", "", "CANNOT READ"))):
            with self.subTest(state=state):
                world = self.december(excel("70001"), second)
                world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
                self.hour(world)
                self.cell(world, "70001", invoice_no="70002")
                self.hour(world)
                rows = self.hour(world)
                self.assertEqual([("70001", "invoice", "CHECK"), state, state], self.bills(world))
                self.assertEqual(rows, self.hour(world))
                if second is not part:
                    self.assertEqual([2, 0], [sum("this invoice stands in 2 rows of this tab" in r["differences"] for r in rows if r["invoice_no"] == n) for n in ("70002", "70001")])

    def test_a_deleted_row_of_a_file_with_several_bills_comes_back(self) -> None:
        credit = excel(document_type="credit_note", lines=[bill_line(qty=-2)])
        old = excel("70003", invoice_date="2026-11-15")
        for forms in ([excel("70001"), excel("70002")], [excel("70001"), credit], [credit, unread("invoice_number_missing", read_from="spreadsheet")], [excel("70001"), unread(invoice_no="70002")]):
            for gone in (0, 1):
                with self.subTest([(f["document_type"], f["outcome"], f["invoice_no"]) for f in forms], gone=gone):
                    world = self.december(*forms, old)
                    before = self.bills(world)
                    self.assertEqual(2, len(before), "a bill from before the start date has no row")
                    # A finished run finds every bill in its row and asks for nothing.
                    log = self.quiet(world.run("drafts"))
                    self.assertEqual(0, log["writes"])
                    del world.data["sheet"]["Stock bills"][1 + gone]
                    self.hour(world)
                    self.assertEqual(before, self.bills(world))

    def test_a_row_set_aside_unread_never_counts_as_the_row_of_a_good_bill(self) -> None:
        # Row 112: 70001 is typed over the number of an unreadable part whose row was set aside, and its own row is deleted.
        for seen in (False, True):
            with self.subTest(seen=seen):
                world = self.december(excel("70001"), unread("several_currencies", invoice_no="70003", read_from="spreadsheet"))
                self.cell(world, "70003", set_aside=True)
                self.assertNotIn("Download Reading", self.quiet(world.run("drafts"))["steps"], "the unreadable part has its row")
                if seen:
                    self.hour(world)
                sheet = world.data["sheet"]["Stock bills"]
                sheet.remove(next(r for r in sheet if r[COLUMNS.index("invoice_no")] == "70001"))
                self.cell(world, "70003", invoice_no="70001")
                for _ in range(2):
                    self.hour(world)
                    # No row says 70003 any more, so the unreadable part is shown again too, once.
                    self.assertEqual([("70001", "", "SET ASIDE"), ("70001", "invoice", "CHECK"), ("70003", "", "CANNOT READ")], self.bills(world))
                self.assertNotIn("Download Reading", self.quiet(world.run("drafts"))["steps"], "every bill is known to have its row")

    def test_a_good_bill_that_was_set_aside_is_not_placed_again_every_hour(self) -> None:
        # Row 118: from 40 such files on, a new bill would get no row, because one run places no more than 40.
        world = self.december(excel("70001"))
        self.cell(world, "70001", set_aside=True)
        self.hour(world)
        self.assertEqual([("70001", "invoice", "SET ASIDE")], self.bills(world))
        self.assertNotIn("Download Reading", self.quiet(world.run("drafts"))["steps"], "the bill has its row")

    def test_a_file_line_without_its_bills_is_read_again(self) -> None:
        # Row 112: such a line (cut by hand, or from an older version) does not say which bills the file holds.
        world = self.december(excel("70001"), excel("70002"))
        for number in ("70001", "70002"):
            whole = world.row(number)["read_files"]
            self.cell(world, number, read_files=whole.rsplit("@", 1)[0])
            self.assertNotEqual(whole, world.row(number)["read_files"])
        sheet = world.data["sheet"]["Stock bills"]
        sheet.remove(next(r for r in sheet if r[COLUMNS.index("invoice_no")] == "70002"))
        self.hour(world)
        self.assertEqual([("70001", "invoice", "CHECK"), ("70002", "invoice", "CHECK")], self.bills(world))
        self.assertEqual([whole, whole], [r["read_files"] for r in world.rows()])

    def test_a_bill_whose_place_is_taken_is_told_until_it_has_a_row(self) -> None:
        # The row of 70001 was typed over, and a file with 70001 and 70002 comes: 70001 cannot be placed beside it.
        world = self.start(False)
        world.fill(invoice_no="70005")
        self.told(world)
        world.file("December.xlsx", [excel("70001"), excel("70002")])
        for _ in range(3):
            self.alerted(world.run("drafts"), "SB_ROW_ID_TAKEN")
            self.alerted(world.run("check"), "SB_ROW_CHANGED")
        world.fill("70005", invoice_no="70001")
        self.hour(world)
        self.assertIn("December.xlsx", world.row()["read_files"])
        self.assertEqual([("70001", "invoice", "CHECK"), ("70002", "invoice", "CHECK")], self.bills(world))

    def test_a_status_typed_over_is_written_again(self) -> None:
        # Also in the row of a part that nobody could read, beside a bill of the same file.
        blank = unread("invoice_number_missing", read_from="spreadsheet")
        part = unread("several_currencies", invoice_no="70002", read_from="spreadsheet")
        for forms in ([excel("70001", invoice_date="2026-11-15"), blank], [excel("70001"), part], [excel("70001"), excel("70002")], [excel(document_type="credit_note", lines=[bill_line(qty=-2)]), blank]):
            for at in range(1 if forms[0]["invoice_date"] < "2026-12" else 2):
                for typed in ("done", "CHECK", ""):
                    with self.subTest([(f["document_type"], f["outcome"], f["invoice_no"]) for f in forms], at=at, typed=typed):
                        world = self.december(*forms)
                        before = world.rows()
                        world.data["sheet"]["Stock bills"][1 + at][COLUMNS.index("status")] = typed
                        self.assertEqual(before, self.hour(world))

    def test_a_scan_replaced_by_an_old_bill_and_a_part_without_a_number(self) -> None:
        # The old bill is from before the start date and has no row. The row of the scan holds the part, and nothing is told.
        world = World(ac=books([PO], [GR]))
        scan = world.file("scan.xlsx", unread())
        self.hour(world)
        self.swap(world, scan, "scan.xlsx", [excel("70001", invoice_date="2026-11-15"), unread("invoice_number_missing", read_from="spreadsheet")])
        for status in ("", "done", "CHECK"):
            if status:
                self.cell(world, "", status=status)
            row, = self.hour(world)
            self.assertEqual(("", "", "CANNOT READ", ""), tuple(row[k] for k in ("invoice_no", "document", "status", "note")))

    def test_a_number_typed_over_without_any_supplier(self) -> None:
        # The row_id was made from the file, because nobody knows whose bill it is.
        world = World(ac=books([PO], [GR]))
        world.file("70001.xlsx", excel(), INBOX)
        before = self.both(world)
        world.fill(invoice_no="70009")
        self.quiet(world.run("drafts"))
        self.assertEqual(1, len(self.told(world)))
        world.fill("70009", invoice_no="70001")
        self.assertEqual({**before, "note": ""}, self.both(world))

    def test_the_link_stays_on_the_file_that_was_replaced_twice(self) -> None:
        world = self.start()
        old = next(f for f in world.data["drive"] if f["name"] == "INV 70001.pdf")
        self.swap(world, old, "INV 70001.pdf", form(due_date="2027-01-31"))
        before = self.both(world)
        self.assertIn("locked", before["other_copies"])
        self.quiet(world.run("drafts"))
        self.assertEqual(before, world.row())

    def test_a_number_typed_over_beside_a_locked_and_a_numbered_unreadable_copy(self) -> None:
        # After a rename only the copies say that the typed number is wrong. The locked one shows none and proves nothing.
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.xlsx", unread("several_currencies", invoice_no="70001", read_from="spreadsheet"))
        world.file("INV 70001 locked.pdf", unread())
        self.hour(world)
        row, = self.hour(world)
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.hour(world)
        world.fill(invoice_no="70009")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        world.fill("70009", invoice_no="70001")
        self.assertEqual({**row, "supplier": "Alpha Sports"}, self.both(world))


class ClosedRowTests(Case):
    """An unreadable file never ends in a row that nobody looks at any more (row 97)."""

    def later(self, world, now) -> None:
        world.now = now
        world.books(books([PO], [GR], [PI], as_at=now.replace(":40:", ":36:")))

    def closed(self, how) -> World:
        world = World(ac=books([PO], [GR], [PI]))
        world.file("INV 70001.pdf", form())
        self.assertEqual("IN AUTOCOUNT", self.both(world)["status"])
        if how == "aside":
            world.fill(set_aside=True)
            self.hour(world)
        elif how == "ticked":  # the check has not seen the tick yet
            world.fill(set_aside=True)
        else:
            self.later(world, how)
        return world

    def test_a_locked_file_beside_a_closed_bill_has_its_own_row(self) -> None:
        mixed = unread("several_currencies", invoice_no="70001", read_from="spreadsheet")
        for how in ("aside", "ticked", "2027-03-20T10:40:00+08:00", "2027-03-10T00:40:00+08:00"):
            for reading, number in ((unread(), ""), (mixed, "70001")):
                with self.subTest(how=how, number=number):
                    world = self.closed(how)
                    before = world.row()["read_files"]
                    created = world.now.replace(":40:", ":30:")
                    f = world.file("INV 70001 revised.pdf", reading, created=created)
                    for _ in range(2):
                        self.hour(world)
                        old, new = world.rows()
                        self.assertEqual((before, "70001"), (old["read_files"], old["invoice_no"]))
                        self.assertEqual(("CANNOT READ", number), (new["status"], new["invoice_no"]))
                        self.assertIn(f["id"], new["file_link"])
                    # A second one with the number goes to the open row; the corrected invoice takes that row over.
                    if number:
                        world.file("INV 70001 revised 2.xlsx", mixed, created=created)
                        self.assertEqual(2, len(self.hour(world)))
                        world.file("INV 70001 good.pdf", form(due_date="2027-01-31"), created=created)
                        self.hour(world)
                        self.assertEqual([old["row_id"], new["row_id"]], [r["row_id"] for r in world.rows()])
                        self.assertEqual("2027-01-31", world.rows()[1]["due_date"])

    def test_a_closed_bill_replaced_by_a_locked_file(self) -> None:
        world = self.closed("aside")
        old = next(f for f in world.data["drive"] if f["name"] == "INV 70001.pdf")
        self.swap(world, old, "scan.pdf", unread())
        self.hour(world)
        self.assertEqual(["SET ASIDE", "CANNOT READ"], [r["status"] for r in world.rows()])

    def test_what_still_goes_to_a_closed_bill(self) -> None:
        # A readable copy, and the locked copy that was there before it was set aside, also when its saved reading is lost.
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        world.file("INV 70001 locked.pdf", unread())
        self.both(world)
        world.fill(set_aside=True)
        self.hour(world)
        world.file("INV 70001 b.pdf", form())
        world.data["drive"] = [f for f in world.data["drive"] if f["parents"] != [READINGS]]
        world.now = "2026-12-20T11:40:00+08:00"
        world.books(books([PO], [GR], as_at="2026-12-20T11:36:00+08:00"))
        self.assertEqual("SET ASIDE", self.both(world)["status"])

    def test_a_locked_file_read_again_after_its_row_was_set_aside(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("scan.pdf", unread())
        self.hour(world)
        world.fill("", set_aside=True)
        self.hour(world)
        self.read_again(world, world.rows()[0])
        self.assertEqual(["SET ASIDE"], [r["status"] for r in self.hour(world)])
        # This time it can be read. Nobody has seen that bill yet.
        world.data["reader"]["file-" + md5("scan.pdf")[:14]] = [form()]
        self.read_again(world, world.rows()[0])
        world.now = world.now.replace(":41:", ":42:")
        self.assertEqual([("", "SET ASIDE"), ("70001", "CHECK")], [(r["invoice_no"], r["status"]) for r in self.hour(world)])
        self.assertIn("scan.pdf", world.rows()[0]["read_files"])

    def test_a_good_bill_set_aside_and_read_again_after_its_supplier_was_renamed(self) -> None:
        # Its row keeps the old name, and the bill has no date. The same content in it is enough.
        world = World([supplier("Nordic")], ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form(invoice_date=""))
        self.hour(world)
        world.fill(set_aside=True)
        self.hour(world)
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.read_again(world, world.rows()[0])
        self.assertEqual([("Nordic", "SET ASIDE")], [(r["supplier"], r["status"]) for r in self.hour(world)])

    def test_a_good_bill_never_lands_in_an_unread_row_that_was_set_aside(self) -> None:
        mixed = unread("several_currencies", invoice_no="70001", read_from="spreadsheet")
        for first, number in ((unread(), ""), (mixed, "70001")):
            for seen in (False, True):
                for same_file in (False, True):
                    with self.subTest(number=number, seen=seen, same_file=same_file):
                        world = World(ac=books([PO], [GR]))
                        old = world.file("INV 70001 locked.pdf", first)
                        self.hour(world)
                        world.fill(number, set_aside=True)
                        if seen:
                            self.hour(world)
                        if same_file:
                            self.swap(world, old, "INV 70001 locked.pdf", form())
                        else:
                            world.file("INV 70001.pdf", form())
                        for _ in range(2):
                            aside, good = self.hour(world)
                            self.assertEqual(("SET ASIDE", ""), (aside["status"], aside["document"]))
                            self.assertEqual(("70001", "invoice", "CHECK", ""), tuple(good[k] for k in ("invoice_no", "document", "status", "differences")))
                        # The next copy goes to the good one, and nothing changes when the old row is brought back.
                        world.file("INV 70001 b.pdf", form())
                        self.assertEqual(2, len(self.hour(world)))
                        self.assertIn("INV 70001 b.pdf", world.rows()[1]["other_copies"])

    def test_a_good_bill_set_aside_keeps_its_copies(self) -> None:
        # Only an unread row lets a good copy go: this bill was seen and set aside by a person.
        world = self.closed("aside")
        world.file("INV 70001 b.pdf", form())
        self.assertEqual(["SET ASIDE"], [r["status"] for r in self.hour(world)])

    OTHER = {"another date and amount": {"invoice_date": "2026-12-15", "lines": [bill_line(qty=7)]}, "another date": {"invoice_date": "2026-12-15"},
             "another amount": {"lines": [bill_line(qty=7)]}, "another total": {"total": "55"}, "another currency": {"currency": "EUR"},
             "no date and another amount": {"invoice_date": "", "lines": [bill_line(qty=7)]},
             "an Excel file with another amount": {"lines": [bill_line(qty=7)], "read_from": "spreadsheet", "supplier_name": "", "total": ""},
             "no date and no amount": {"invoice_date": "", "lines": [bill_line(amount="0")], "goods_total": "", "total": ""}}

    def test_a_new_bill_with_the_number_of_a_closed_one_has_its_own_row(self) -> None:
        # Row 105: nobody looks at a closed row, so a bill that is not surely the same one never joins it.
        for how in ("aside", "ticked", "2027-03-20T10:40:00+08:00", "2027-03-10T00:40:00+08:00"):
            for what, more in self.OTHER.items():
                with self.subTest(how=how, what=what):
                    world = self.closed(how)
                    before = world.row()["read_files"]
                    created = world.now.replace(":40:", ":30:")
                    new = world.file("INV 70001 March.pdf", form(**more), created=created)
                    for _ in range(2):
                        old, own = self.hour(world)
                        self.assertEqual((before, "2026-12-10"), (old["read_files"], old["invoice_date"]))
                        self.assertEqual(("Alpha", "70001", "invoice"), (own["supplier"], own["invoice_no"], own["document"]))
                        self.assertIn(new["id"], own["file_link"])
                        # AutoCount has this number: the row says so, and what does not agree. A date alone is no difference there, but two
                        # rows that are both still looked at are (the old one closes a day later).
                        self.assertEqual("IN AUTOCOUNT" if what == "another date" and not how.startswith("2027-03-10") else "CHECK", own["status"])
                        self.assertIn("PI-000001", own["result"] + own["differences"])

    ASIDE = "Another row with this number was set aside (%s). Look at it before this one is approved or keyed."

    def set_aside(self, *suppliers, first=None, **cells) -> World:
        """A bill that is not in AutoCount was set aside, and the check has seen it."""
        world = World(list(suppliers) or None, ac=books([PO], [GR]))
        world.file("INV 70001.pdf", first or form())
        self.hour(world)
        world.cells(0, set_aside=True, **cells)
        self.hour(world)
        return world

    def test_a_bill_that_was_set_aside_never_comes_back_without_a_word(self) -> None:
        later, renamed = {"invoice_date": "2026-12-12"}, supplier("Alpha Sports")
        mixed = unread("several_currencies", invoice_no="70001", read_from="spreadsheet")
        cases = {
            "corrected": (self.set_aside, later, None, "2026-12-10, USD 50.00"),
            "the same bill after a rename": (self.set_aside, {"due_date": "2027-01-31"}, renamed, "Alpha, 2026-12-10, USD 50.00"),
            "corrected after a rename": (self.set_aside, later, renamed, "Alpha, 2026-12-10, USD 50.00"),
            "its number was emptied": (lambda: self.set_aside(invoice_no=""), later, None, "it shows no number, 2026-12-10, USD 50.00"),
            "its number was typed over": (lambda: self.set_aside(invoice_no="70009"), {"due_date": "2027-01-31"}, None, "it shows 70009, 2026-12-10, USD 50.00"),
            "its supplier was typed over": (lambda: self.set_aside(*CorrectedInvoiceTests.TWO, supplier="Beta"), {"due_date": "2027-01-31"}, None, "Beta, 2026-12-10, USD 50.00"),
            "its number was emptied, then a rename": (lambda: self.set_aside(invoice_no=""), later, renamed, "it shows no number, Alpha, 2026-12-10, USD 50.00"),
            "nobody could read it, the file shows the number": (lambda: self.set_aside(first=mixed), {}, None, "nobody could read it"),
            "nobody could read it, the file name has the number": (lambda: self.set_aside(first=unread()), {}, None, "it shows no number, nobody could read it"),
        }
        for what, (start, more, table, shown) in cases.items():
            with self.subTest(what):
                world = start()
                if table:
                    world.data["sheet"]["Stock suppliers"][1] = table
                world.file("INV 70001 b.pdf", form(**more))
                for _ in range(2):
                    old, own = self.hour(world)
                    self.assertEqual(("SET ASIDE", "CHECK", "The bill agrees with GR-000001"), (old["status"], own["status"], own["result"]))
                    self.assertEqual(self.ASIDE % shown, own["note"])
                # The tick counts, and the row goes on saying it.
                world.cells(1, approve=True, approved_check=own["check_id"])
                own = self.hour(world)[1]
                self.assertEqual(("APPROVED", self.ASIDE % shown), (own["status"], own["note"]))

    def test_a_third_bill_names_both_rows_that_were_set_aside(self) -> None:
        # The second row was made for its file, because the first one has the place of this number. Its number is emptied then.
        world = self.set_aside()
        world.file("INV 70001 b.pdf", form(invoice_date="2026-12-12", lines=[bill_line(qty=7)]))
        self.hour(world)
        world.cells(1, set_aside=True, invoice_no="")
        self.hour(world)
        world.file("INV 70001 c.pdf", form(invoice_date="2026-12-15"))
        for _ in range(2):
            note = self.hour(world)[2]["note"]
            for shown in ("(2026-12-10, USD 50.00)", "(it shows no number, 2026-12-12, USD 35.00)"):
                self.assertEqual(1, note.count("Another row with this number was set aside %s." % shown), note)
            self.assertEqual(1, note.count("Look at it"))

    def test_the_word_about_a_row_that_was_set_aside_stands_beside_every_other_note(self) -> None:
        world = self.set_aside()
        world.file("INV 70001 b.pdf", form(invoice_date="2026-12-12"))
        own = self.hour(world)[1]
        said = self.ASIDE % "2026-12-10, USD 50.00"
        world.cells(1, approve=True, approved_check="c-0")
        self.assertEqual("The check changed after the tick. Look at it again and tick once more. " + said, self.hour(world)[1]["note"])
        world.cells(1, approve=False, approved_check="")
        # AutoCount's file is old, then a saved reading is lost: nothing is compared, and the old result still stands there.
        world.now = "2026-12-20T13:40:00+08:00"
        self.alerted(world.run("check"), "SB_AC_FILE_OLD")
        note = world.rows()[1]["note"]
        self.assertIn("not compared since " + said, note)
        world.now = NOW
        world.gone(own["read_files"].split("=")[1].split("@")[0])
        self.alerted(world.run("check"), "SB_READING_MISSING")
        self.assertEqual("A saved reading of this bill is missing, so it was not compared. " + said, world.rows()[1]["note"])
        # The old row is put back: both are looked at again, and each names the other one.
        self.hour(world)
        world.cells(0, set_aside=False)
        for row in self.hour(world):
            self.assertEqual(("CHECK", ""), (row["status"], row["note"]))
            self.assertIn("this invoice stands in 2 rows of this tab", row["differences"])

    def test_only_a_row_that_may_be_the_same_bill_is_named(self) -> None:
        two = CorrectedInvoiceTests.TWO
        credit = form(document_type="credit_note", lines=[bill_line(qty=-2)])
        for what, first, second, place in (("another supplier", form(), form(supplier_name="Beta GmbH"), BETA_DIR), ("a credit note", credit, form(), ALPHA_DIR),
                                           ("another number", form(), form("70002"), ALPHA_DIR), ("a file of two bills", [form(), form("70002")], form("70002", due_date="2027-01-31"), ALPHA_DIR)):
            with self.subTest(what):
                world = self.set_aside(*two, first=first)
                world.file("second.pdf", second, place)
                self.assertEqual(["SET ASIDE", ""], [self.hour(world)[0]["status"], world.rows()[1]["note"]])
        # A row in AutoCount is no other row to itself, also in the hour after it was marked so.
        world = World(ac=books([PO], [GR], [PI]))
        world.file("INV 70001.pdf", form())
        for _ in range(2):
            self.assertEqual(("IN AUTOCOUNT", ""), tuple(self.both(world)[k] for k in ("status", "note")))
        # A credit note that comes again says it too.
        world = self.set_aside(first=credit)
        world.file("second.pdf", {**credit, "invoice_date": "2026-12-12"})
        self.assertEqual(("BY HAND", self.ASIDE % "2026-12-10, USD -10.00"), (self.hour(world)[1]["status"], world.rows()[1]["note"]))

    def test_a_second_row_beside_a_bill_that_is_in_autocount_says_why(self) -> None:
        now = "2027-03-20T10:40:00+08:00"
        for what, more, table, invoices, shown in (("corrected", self.OTHER["another date and amount"], None, [PI], "2026-12-10, USD 50.00"),
                                                   ("only another date", self.OTHER["another date"], None, [PI], "2026-12-10, USD 50.00"),
                                                   ("renamed", {"due_date": "2027-01-31"}, supplier("Alpha Sports"), [PI], "Alpha, 2026-12-10, USD 50.00"),
                                                   ("AutoCount's file has it no more", self.OTHER["another date"], None, [], "2026-12-10, USD 50.00")):
            with self.subTest(what):
                world = self.closed(now)
                if table:
                    world.data["sheet"]["Stock suppliers"][1] = table
                world.books(books([PO], [GR], invoices, as_at=now.replace(":40:", ":36:")))
                world.file("INV 70001 March.pdf", form(**more), created=now.replace(":40:", ":30:"))
                for _ in range(2):
                    own = self.hour(world)[1]
                    said = "Another row with this number is in AutoCount as PI-000001 (%s)." % shown
                    self.assertEqual(said + ("" if own["status"] == "IN AUTOCOUNT" else " Look at it before this one is approved or keyed."), own["note"])

    def test_a_finished_row_without_its_number_takes_only_its_own_bill(self) -> None:
        # Row 105 again, for a row whose number was emptied by hand: its row_id still says which bill it is.
        for how in ("aside", "ticked", "2027-03-20T10:40:00+08:00"):
            for what, more in {**self.OTHER, "the same bill": {"due_date": "2027-01-31"}}.items():
                with self.subTest(how=how, what=what):
                    world = self.closed(how)
                    before = world.row()["read_files"]
                    world.cells(0, invoice_no="")
                    new = world.file("March.pdf", form(**more), created=world.now.replace(":40:", ":30:"))
                    for _ in range(2):
                        old, *own = self.hour(world)
                        self.assertEqual("2026-12-10", old["invoice_date"])
                        if what == "the same bill":
                            self.assertEqual(("70001", []), (old["invoice_no"], own))
                            self.assertIn(new["md5Checksum"], old["read_files"])
                        else:
                            self.assertEqual((before, "", "50.00"), (old["read_files"], old["invoice_no"], old["goods"]))
                            self.assertEqual(["70001"], [r["invoice_no"] for r in own])
                            self.assertIn("Another row with this number", own[0]["note"])

    def test_the_file_of_a_closed_bill_is_overwritten_with_another_one(self) -> None:
        for how in ("aside", "2027-03-20T10:40:00+08:00"):
            with self.subTest(how):
                world = self.closed(how)
                f = next(f for f in world.data["drive"] if f["name"] == "INV 70001.pdf")
                world.data["drive"].remove(f)
                world.file("INV 70001.pdf", form(**self.OTHER["another date and amount"]), id=f["id"], md5=md5("new content"), created=world.now.replace(":40:", ":30:"))
                for _ in range(2):
                    old, own = self.hour(world)
                    self.assertEqual(("2026-12-10", "50.00"), (old["invoice_date"], old["goods"]))
                    self.assertEqual(("2026-12-15", "35.00", "CHECK"), (own["invoice_date"], own["goods"], own["status"]))

    def test_each_later_copy_goes_to_its_own_one_of_the_two(self) -> None:
        more = self.OTHER["another date and amount"]
        for how in ("aside", "2027-03-20T10:40:00+08:00"):
            with self.subTest(how):
                world = self.closed(how)
                created = world.now.replace(":40:", ":30:")
                world.file("March.pdf", form(**more), created=created)
                self.hour(world)
                again = world.file("March again.pdf", form(due_date="2027-05-01", **more), created=created)
                sheet = world.file("March.xlsx", excel(**more), created=created)
                first = world.file("December again.pdf", form(due_date="2027-01-31"), created=created)
                for _ in range(2):
                    old, own = self.hour(world)
                    self.assertIn(first["md5Checksum"], old["read_files"])
                    self.assertNotIn(first["md5Checksum"], own["read_files"])
                    for f in (again, sheet):
                        self.assertIn(f["md5Checksum"], own["read_files"])

    def test_of_two_rows_of_one_bill_the_open_one_takes_the_next_copy(self) -> None:
        # One of the two was set aside, as the runbook says. Both show the same date and amount.
        world = self.closed("aside")
        world.data["sheet"]["Stock bills"].append([*world.data["sheet"]["Stock bills"][1]])
        twin = world.data["sheet"]["Stock bills"][2]
        twin[COLUMNS.index("row_id")], twin[COLUMNS.index("set_aside")], twin[COLUMNS.index("status")] = "sb-0123456789ab", False, "CHECK"
        f = world.file("INV 70001 b.pdf", form())
        rows = self.hour(world)
        self.assertEqual([False, True], [f["md5Checksum"] in r["read_files"] for r in rows])

    def test_a_locked_file_beside_an_open_bill_stays_in_its_row(self) -> None:
        for now, rows in (("2027-03-08T10:40:00+08:00", 1), ("2027-03-09T10:40:00+08:00", 2)):  # within a day of closing it may close unseen
            with self.subTest(now):
                world = self.closed(now)
                world.file("INV 70001 revised.pdf", unread(), created=now.replace(":40:", ":30:"))
                self.assertEqual(rows, len(self.hour(world)))
                self.assertIn("CHECK" if rows == 1 else "CANNOT READ", [r["status"] for r in world.rows()])


class HandChangedFinishedRowTests(Case):
    """Row 137: nobody hears of a slip in a row that was set aside or is finished, so its row_id and its files say which bill it is."""
    ASIDE = ClosedRowTests.ASIDE
    ALPHA, BETA = supplier(), supplier("Beta", "400-B001", folder=BETA_DIR, printed="Beta GmbH")
    MARCH = "2027-03-20T10:40:00+08:00"

    def finished(self, made, now=NOW, first=None, **cells) -> World:
        """A bill whose row_id does not fit it any more is finished (set aside, or 90 days in AutoCount), then a person types into its row."""
        world = World([self.ALPHA, self.BETA], ac=books([PO], [GR], [PI] if now != NOW else []))
        if made == "for a locked file":
            old = world.file("scan.pdf", unread())
            self.hour(world)
            self.swap(world, old, "scan.pdf", first or form())
        else:
            world.file("INV 70001.pdf", first or form())
            self.hour(world)
            if made == "before a rename":
                world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        rows = self.hour(world)
        self.assertEqual(("70001", "invoice"), (rows[0]["invoice_no"], rows[0]["document"]))
        if now == NOW:
            world.cells(0, set_aside=True)
        else:
            world.now = now
            world.books(books([PO], [GR], [PI], as_at=now.replace(":40:", ":36:")))
        self.hour(world)
        world.cells(0, **cells)
        return world

    def put(self, world, name, forms, place=ALPHA_DIR) -> str:
        return world.file(name, forms, place, created=world.now.replace(":40:", ":30:"))["md5Checksum"]

    def test_its_bill_never_comes_back_without_a_word(self) -> None:
        for made in ("for its bill", "for a locked file", "before a rename"):
            for now in (NOW, self.MARCH):
                for number in ("", "70009"):
                    with self.subTest(made=made, now=now, number=number):
                        world = self.finished(made, now, invoice_no=number)
                        for _ in range(2):
                            self.assertEqual([number], [r["invoice_no"] for r in self.hour(world)])
                        self.assertNotIn("Download Reading", self.quiet(world.run("drafts"))["steps"], "the bill is known to have its row")
                        self.put(world, "INV 70001 b.pdf", form(invoice_date="2026-12-12"))
                        for _ in range(2):
                            old, own = self.hour(world)
                            self.assertEqual((number, "2026-12-10"), (old["invoice_no"], old["invoice_date"]))
                            said = "was set aside" if now == NOW else "is in AutoCount as PI-000001"
                            self.assertIn("Another row with this number %s (it shows %s, 2026-12-10, USD 50.00)." % (said, number or "no number"), own["note"])

    def test_a_locked_file_whose_number_is_known(self) -> None:
        # Nobody could read the bill, but its number. It was set aside, its supplier was renamed, and its number was typed over.
        mixed = unread("several_currencies", invoice_no="70001", read_from="spreadsheet")
        for number in ("", "70009"):
            with self.subTest(number=number):
                world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
                world.file("scan.pdf", mixed)
                self.hour(world)
                world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
                self.hour(world)
                world.cells(0, set_aside=True, invoice_no=number)
                self.assertEqual(1, len(self.hour(world)))
                self.put(world, "good.pdf", form())
                for _ in range(2):
                    self.assertEqual(self.ASIDE % ("it shows %s, nobody could read it" % (number or "no number")), self.hour(world)[1]["note"])

    def test_the_bill_of_another_supplier_never_joins(self) -> None:
        # It has the same number, date and amount.
        for made in ("for its bill", "for a locked file", "before a rename"):
            # Also when its printed name is in no row of the table.
            with self.subTest(made=made, printed="nobody knows it"):
                world = self.finished(made)
                before = world.rows()[0]["read_files"]
                self.put(world, "Gamma 70001.pdf", form(supplier_name="Gamma Ltd"), INBOX)
                for _ in range(2):
                    old, own = self.hour(world)
                    self.assertEqual((before, "NO SUPPLIER"), (old["read_files"], own["status"]))
            for typed in ("", "Beta"):
                with self.subTest(made=made, typed=typed):
                    world = self.finished(made, supplier=typed)
                    before = world.rows()[0]["read_files"]
                    self.put(world, "Beta 70001.pdf", form(supplier_name="Beta GmbH"), BETA_DIR)
                    for _ in range(2):
                        old, own = self.hour(world)
                        self.assertEqual((before, typed), (old["read_files"], old["supplier"]))
                        # The row that says Beta looks like one of Beta's, so it is named.
                        self.assertEqual(("Beta", "70001", self.ASIDE % "2026-12-10, USD 50.00" if typed else ""), (own["supplier"], own["invoice_no"], own["note"]))
                    # A copy of the own bill: a row that lost the name still takes it, one with a wrong name does not, and that is told.
                    copy_ = self.put(world, "INV 70001 b.pdf", form(due_date="2027-01-31"))
                    old, _, *more = self.hour(world)
                    if typed:
                        self.assertEqual([self.ASIDE % "Beta, 2026-12-10, USD 50.00"], [r["note"] for r in more])
                    else:
                        self.assertEqual((True, []), (copy_ in old["read_files"], more))

    def test_a_supplier_nobody_knows(self) -> None:
        # The printed name in the file says whose bill it is, also when the name in the row was emptied.
        for printed, place, rows in (("Foo Ltd", INBOX, 1), ("Bar Ltd", INBOX, 2), ("Beta GmbH", BETA_DIR, 2)):
            with self.subTest(printed):
                world = World([self.ALPHA, self.BETA])
                self.put(world, "first.pdf", form(supplier_name="Foo Ltd"), INBOX)
                self.hour(world)
                world.cells(0, set_aside=True)
                self.hour(world)
                world.cells(0, supplier="")
                second = self.put(world, "second.pdf", form(supplier_name=printed, due_date="2027-01-31"), place)
                for _ in range(2):
                    found = self.hour(world)
                    self.assertEqual((rows, rows == 1), (len(found), second in found[0]["read_files"]))

    def test_no_saved_reading_can_be_opened(self) -> None:
        # Nothing says whose bill the row is then. The new one gets its own row, and names it.
        for printed, place in (("Beta GmbH", BETA_DIR), ("Bar Ltd", INBOX)):
            with self.subTest(printed):
                world = self.finished("for a locked file", supplier="")
                # Neither the readings are there any more, nor the file, so it is not read again.
                world.data["drive"] = [{**f, "trashed": f["name"] == "scan.pdf"} for f in world.data["drive"] if f["parents"] != [READINGS]]
                before = world.rows()[0]["read_files"].count("=")
                self.put(world, "second.pdf", form(supplier_name=printed), place)
                for _ in range(2):
                    old, own = self.hour(world)
                    self.assertEqual((before, self.ASIDE % "2026-12-10, USD 50.00"), (old["read_files"].count("="), own["note"]))

    def test_the_number_of_another_bill_in_the_same_file(self) -> None:
        # The number fits the file, so nothing shows the slip. The bill that lost its row has the date and the amount of the old one.
        world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
        world.file("December.xlsx", [excel("70001"), excel("70002", [bill_line(qty=7)]), excel("70003", [bill_line(qty=3)])])
        self.hour(world)
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.hour(world)
        world.fill("70001", set_aside=True, invoice_no="70002")
        for _ in range(2):
            rows = self.hour(world)
            self.assertEqual(["70002", "70002", "70003", "70001"], [r["invoice_no"] for r in rows])
            self.assertEqual(["", self.ASIDE % "it shows 70002, 2026-12-10, USD 50.00"], [r["note"] for r in rows[2:]])

    def test_the_number_of_another_bill_when_the_own_one_has_a_new_version(self) -> None:
        world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
        # The open row shows the amounts of the new version, a spreadsheet, not those of the scan the finished row was made for.
        world.file("December.pdf", [form("70001", read_from="picture"), form("70002", [bill_line(qty=7)], read_from="picture")])
        self.hour(world)
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.hour(world)
        self.put(world, "INV 70001 new.xlsx", excel("70001", [bill_line(qty=9)], invoice_date="2026-12-12"))
        world.fill("70001", set_aside=True)
        self.hour(world)
        world.cells(0, invoice_no="70002")
        for _ in range(2):
            rows = self.hour(world)
        self.assertEqual(["70002", "70002", "70001"], [r["invoice_no"] for r in rows])
        self.assertEqual("2026-12-12", rows[2]["invoice_date"])
        self.assertIn("Another row with this number was set aside (it shows 70002, 2026-12-10, USD 50.00).", rows[2]["note"])

    def test_the_row_id_says_which_bill_of_a_file_it_is(self) -> None:
        # Made for a supplier and a number, or (in the inbox, where no name is known) for the file and a number.
        for place in (ALPHA_DIR, INBOX):
            for number in ("", "70002", "70009"):
                with self.subTest(place=place, number=number):
                    world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
                    world.file("December.xlsx", [excel("70001"), excel("70002", [bill_line(qty=7)])], place)
                    self.hour(world)
                    world.fill("70001", set_aside=True, invoice_no=number)
                    for _ in range(2):
                        self.assertEqual({number, "70002"}, {r["invoice_no"] for r in self.hour(world)})
                        self.assertEqual(2, len(world.rows()))

    def test_the_row_of_an_unreadable_part_says_nothing_about_the_other_bill(self) -> None:
        world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
        world.file("December.xlsx", [excel("70001", [bill_line(qty=-2)], document_type="credit_note"), unread(read_from="spreadsheet")])
        self.hour(world)
        world.fill("", set_aside=True)
        self.assertEqual([("BY HAND", ""), ("SET ASIDE", "")], [(r["status"], r["note"]) for r in self.hour(world)])
        # The other way round: the credit note is set aside, and the row of the part is deleted by hand. The part comes back.
        world.cells(0, set_aside=True)
        world.data["sheet"]["Stock bills"].pop(2)
        for _ in range(2):
            self.assertEqual(["SET ASIDE", "CANNOT READ"], [r["status"] for r in self.hour(world)])

    def test_the_readable_file_of_the_row_has_an_unreadable_part_too(self) -> None:
        # The row was made for a locked file. The version that can be read shows its bill, and one more part that nobody can read.
        for number in ("", "70009"):
            with self.subTest(number=number):
                world = self.finished("for a locked file", first=[excel(), unread(read_from="spreadsheet")], invoice_no=number, supplier="Beta")
                before = len(world.rows())
                for _ in range(2):
                    self.assertEqual(before, len(self.hour(world)))
                self.put(world, "INV 70001 b.pdf", form(invoice_date="2026-12-12"))
                for _ in range(2):
                    self.hour(world)
                    self.assertIn("Another row with this number was set aside", world.row()["note"])

    def test_the_document_of_a_row_nobody_could_read_was_typed(self) -> None:
        # Nothing comes back, and nobody gets an email every hour.
        world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
        world.file("scan.pdf", unread())
        self.hour(world)
        world.cells(0, set_aside=True, document="credit note")
        for _ in range(2):
            self.assertEqual(1, len(self.hour(world)))

    def test_a_new_bill_whose_supplier_nobody_knows_names_it(self) -> None:
        # The printed name was changed in the table with the supplier's name: nobody can say any more that the two are not one.
        for cells in ({"invoice_no": ""}, {"supplier": "Beta"}, {}):
            with self.subTest(cells):
                world = self.finished("for its bill", first=excel(), **cells)
                world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports", printed="Alpha New")
                self.put(world, "INV 70001 b.pdf", form(invoice_date="2026-12-12"))
                for _ in range(2):
                    own = self.hour(world)[1]
                    self.assertEqual("NO SUPPLIER", own["status"])
                    self.assertIn("Another row with this number was set aside", own["note"])

    def test_the_locked_file_of_another_supplier_is_not_named(self) -> None:
        # Only its file name has the number. Its folder says whose it is.
        for place, note, name, number in ((where, said, *names) for where, said in ((BETA_DIR, ""), (ALPHA_DIR, self.ASIDE % "it shows no number, nobody could read it"))
                                          for names in (("INV 70001 locked.pdf", "70001"), ("INV-2026-0012 locked.pdf", "INV/2026/0012"))):
            with self.subTest(place=place, number=number):
                world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
                world.file(name, unread(), place)
                self.hour(world)
                world.fill("", set_aside=True)
                self.hour(world)
                self.put(world, "good.pdf", form(number))
                self.assertEqual(note, self.hour(world)[1]["note"])

    def test_the_first_file_of_the_row_counts(self) -> None:
        # 70002 was typed while the row was open, and the real 70002 came into it. Then the supplier was renamed and the row set aside.
        world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        self.hour(world)
        world.cells(0, invoice_no="70002")
        world.file("INV 70002.pdf", form("70002", [bill_line(qty=7)]))
        world.run("drafts")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        world.cells(0, set_aside=True, supplier="Alpha Sports")
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        for _ in range(2):
            rows = self.hour(world)
            # Both bills were in that row. The one it was made for stays there, the other one is shown again.
            self.assertEqual([("70002", "50.00"), ("70002", "35.00")], [(r["invoice_no"], r["goods"]) for r in rows])
            self.assertIn("Another row with this number was set aside", rows[1]["note"])

    def test_a_credit_note_whose_document_was_changed(self) -> None:
        credit = form(document_type="credit_note", lines=[bill_line(qty=-2)])
        for document in ("", "invoice"):
            with self.subTest(document=document):
                world = World([self.ALPHA, self.BETA])
                world.file("first.pdf", credit)
                self.hour(world)
                world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
                self.hour(world)
                world.cells(0, set_aside=True, document=document)
                self.hour(world)
                self.put(world, "second.pdf", {**credit, "invoice_date": "2026-12-12"})
                # A row without a document counts as one that nobody could read, so its bill is shown again, with both files.
                for _ in range(2):
                    old, own = self.hour(world)
                    self.assertEqual((document, "BY HAND", "" if document else "1"), (old["document"], own["status"], str(own["difference_count"] or "")))
                    self.assertIn("Another row with this number was set aside", own["note"])

    def test_the_link_stays_on_the_file_of_the_bill(self) -> None:
        world = self.finished("for its bill")
        old = world.rows()[0]["file_link"]
        world.cells(0, set_aside=False)
        world.file("INV 70001 locked.pdf", unread())
        self.hour(world)
        world.cells(0, set_aside=True, invoice_no="70009")
        world.gone(old.split("/")[-2])
        for _ in range(2):
            row = self.hour(world)[0]
            self.assertEqual((old, True), (row["file_link"], "INV 70001 locked.pdf" in row["other_copies"]))

    def test_a_row_nobody_touched_works_as_before(self) -> None:
        for made in ("for a locked file", "before a rename"):
            for now in (NOW, self.MARCH):
                with self.subTest(made=made, now=now):
                    world = self.finished(made, now)
                    # Its own copy joins it. Another supplier's bill has its own row, which does not name it.
                    own = self.put(world, "INV 70001 b.pdf", form(due_date="2027-01-31"))
                    self.put(world, "Beta 70001.pdf", form(supplier_name="Beta GmbH"), BETA_DIR)
                    for _ in range(2):
                        old, beta = self.hour(world)
                        self.assertIn(own, old["read_files"])
                        self.assertEqual(("Beta", ""), (beta["supplier"], beta["note"]))

    def test_only_the_readings_that_can_matter_are_opened(self) -> None:
        asked = lambda which: [u for u in self.quiet(world.run(which))["urls"] if "reading-" in u]
        # Its row_id says whose bill it is.
        world = self.finished("for its bill")
        self.put(world, "INV 70001 b.pdf", form(total="55"))
        self.assertEqual((1, 1), (len(asked("drafts")), len(asked("check"))))
        # Its row_id does not. It is asked when a new bill has its date or a later one, and when an open row has its number.
        world = self.finished("before a rename")
        self.put(world, "INV 70002.pdf", form("70002", invoice_date="2026-12-08"))
        self.assertEqual((1, 1), (len(asked("drafts")), len(asked("check"))))
        self.put(world, "INV 70003.pdf", form("70003"))
        self.put(world, "INV 70004.pdf", form("70004", invoice_date="2026-12-08"))
        self.assertEqual((3, 3), (len(asked("drafts")), len(asked("check"))))
        self.put(world, "INV 70001 b.pdf", form(invoice_date="2026-12-14"))
        self.assertEqual((2, 5), (len(asked("drafts")), len(asked("check"))))

    def test_a_typed_name_that_is_not_in_the_table(self) -> None:
        # The bill of the typed supplier comes, with the same number, date and amount.
        for made in ("for its bill", "for a locked file", "before a rename"):
            for now in (NOW, self.MARCH):
                with self.subTest(made=made, now=now):
                    world = self.finished(made, now, supplier="Gamma Ltd")
                    before = world.rows()[0]["read_files"]
                    self.put(world, "gamma.pdf", form(supplier_name="Gamma Ltd"), INBOX)
                    for _ in range(2):
                        old, own = self.hour(world)
                        self.assertEqual((before, "NO SUPPLIER"), (old["read_files"], own["status"]))
                        self.assertIn("Another row with this number", own["note"])

    def test_the_row_of_a_supplier_nobody_knows_takes_its_own_copy(self) -> None:
        # Nobody touched it. It was made for a locked file, so only its reading says that the name in it is the printed one.
        world = World([self.ALPHA, self.BETA])
        old = world.file("scan.pdf", unread(), INBOX)
        self.hour(world)
        self.swap(world, old, "scan.pdf", form(supplier_name="Foo Ltd"), parent=INBOX)
        self.hour(world)
        world.cells(0, set_aside=True)
        self.assertEqual("Foo Ltd", self.hour(world)[0]["supplier"])
        copy_ = self.put(world, "second.pdf", form(supplier_name="Foo Ltd", due_date="2027-01-31"), INBOX)
        for _ in range(2):
            self.assertEqual([True], [copy_ in r["read_files"] for r in self.hour(world)])

    def renamed(self, *forms) -> World:
        """One file with these bills. Their supplier was renamed since, so no row_id says whose they are."""
        world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
        world.file("December.xlsx", list(forms))
        self.hour(world)
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.hour(world)
        return world

    def test_the_document_was_typed_over_too(self) -> None:
        # The file also holds a credit note, and the row looks like the one of that.
        for number in ("", "70009"):
            with self.subTest(number=number):
                world = self.renamed(excel("70002", [bill_line(qty=-7)], document_type="credit_note"), excel("70001"))
                world.fill("70001", set_aside=True, invoice_no=number, document="credit note")
                for _ in range(2):
                    self.hour(world)
                    self.assertIn("Another row with this number was set aside", world.row()["note"])

    def test_the_document_alone_was_typed_over(self) -> None:
        # A copy of its own bill still finds the row.
        for made in ("for its bill", "for a locked file", "before a rename"):
            with self.subTest(made=made):
                world = self.finished(made, document="credit note")
                copy_ = self.put(world, "INV 70001 b.pdf", form(due_date="2027-01-31"))
                for _ in range(2):
                    self.assertEqual([True], [copy_ in r["read_files"] for r in self.hour(world)])

    def test_the_number_of_another_bill_when_no_saved_reading_can_be_opened(self) -> None:
        world = self.renamed(excel("70001"), excel("70002", [bill_line(qty=7)]))
        for at in (0, 1):
            world.cells(at, set_aside=True)
        self.hour(world)
        world.cells(0, invoice_no="70002")
        world.data["drive"] = [{**f, "trashed": f["name"] == "December.xlsx"} for f in world.data["drive"] if f["parents"] != [READINGS]]
        self.put(world, "INV 70001 b.pdf", form(invoice_date="2026-12-12"))
        for _ in range(2):
            self.hour(world)
            self.assertIn("Another row with this number was set aside", world.row()["note"])

    def test_a_new_version_of_the_bill_whose_number_was_typed(self) -> None:
        # The new version has the date and the amount of the bill the finished row is about. It goes to its own row.
        # The number in the row of the other bill may have been changed as well: its files still show it.
        for aside, credit, other in ((False, False, "70002"), (True, False, "70002"), (True, True, "70002"), (True, False, "70009")):
            with self.subTest(both_set_aside=aside, credit_notes=credit, other_row=other):
                bill = lambda number, qty: excel(number, [bill_line(qty=-qty if credit else qty)], document_type="credit_note" if credit else "invoice")
                world = self.renamed(bill("70001", 10), bill("70002", 7))
                world.fill("70001", set_aside=True)
                world.fill("70002", set_aside=aside)
                self.hour(world)
                world.cells(0, invoice_no="70002")
                world.cells(1, invoice_no=other)
                new = self.put(world, "INV 70002 b.xlsx", {**bill("70002", 10), "due_date": "2027-01-31"})
                for _ in range(2):
                    rows = self.hour(world)
                    self.assertNotIn(new, rows[0]["read_files"])
                    self.assertEqual([("70002", True)], [(r["invoice_no"], "Another row with this number was set aside" in r["note"]) for r in rows if new in r["read_files"]])

    def test_the_number_of_another_bill_whose_own_row_does_not_show_it_any_more(self) -> None:
        # No other row says that 70001 is not the number of this one. Its date and amount still do.
        for own in ("changed too", "deleted"):
            with self.subTest(row_of_the_other_bill=own):
                world = self.renamed(excel("70001"), excel("70002", [bill_line(qty=7)]), excel("70003", [bill_line(qty=4)]))
                for number in ("70001", "70002"):
                    world.fill(number, set_aside=True)
                self.hour(world)
                world.cells(1, invoice_no="70001")
                if own == "deleted":
                    world.data["sheet"]["Stock bills"].pop(1)
                else:
                    world.cells(0, invoice_no="70003")
                self.put(world, "INV 70002 b.xlsx", excel("70002", [bill_line(qty=8)]))
                for _ in range(2):
                    back = [r for r in self.hour(world) if r["invoice_no"] == "70002"]
                    self.assertEqual([True], ["Another row with this number was set aside" in r["note"] for r in back])

    def test_two_bills_of_one_file_with_the_same_date_and_amount(self) -> None:
        # Only then can the one that was set aside be about either of them: it is named beside the other one too, just in case.
        for qty, named in ((10, True), (7, False)):
            with self.subTest(qty=qty):
                world = self.renamed(excel("70001"), excel("70002", [bill_line(qty=qty)]))
                world.fill("70002", set_aside=True)
                for _ in range(2):
                    self.assertEqual(named, "Another row with this number was set aside" in self.hour(world)[0]["note"])

    def test_a_row_nobody_touched_when_no_saved_reading_can_be_opened(self) -> None:
        world = self.renamed(excel("70001"), excel("70002", [bill_line(qty=7)]))
        world.fill("70002", set_aside=True)
        self.hour(world)
        world.data["drive"] = [f for f in world.data["drive"] if f["id"] != self.reading_of(world.rows()[0])]
        world.run("check")
        self.assertNotIn("was set aside", world.rows()[0]["note"])

    def test_the_file_was_read_again_and_the_older_reading_is_still_there(self) -> None:
        # The finished row keeps the older one. The open row is compared with its own.
        world = self.renamed(excel("70001"), excel("70002", [bill_line(qty=7)]))
        world.fill("70001", set_aside=True, invoice_no="")
        self.hour(world)
        older = [f for f in world.data["drive"] if f["id"] == self.reading_of(world.rows()[0])]
        world.data["reader"][world.rows()[0]["file_link"].split("/")[-2]] = [excel("70001"), excel("70002", [bill_line(qty=8)])]
        self.read_again(world, world.rows()[0])
        world.run("drafts")
        world.data["drive"] += older
        self.quiet(world.run("check"))
        old, own, *_ = world.rows()
        self.assertEqual((older[0]["id"], "40.00"), (self.reading_of(old), own["goods"]))

    @staticmethod
    def reading_of(row) -> str:
        return row["read_files"].split("=")[1].split("@")[0]

    def test_the_numbers_of_both_bills_of_a_file_were_changed(self) -> None:
        # The row whose number was typed over in the first one has lost its own, but its files and its row_id still say it.
        for gone in ("", "70009"):
            with self.subTest(gone=gone):
                world = self.renamed(excel("70001"), excel("70002", [bill_line(qty=7)]))
                world.cells(1, set_aside=True, supplier="Alpha", invoice_no=gone)
                world.cells(0, set_aside=True, invoice_no="70002")
                for _ in range(2):
                    self.hour(world)
                    self.assertIn("Another row with this number was set aside", world.row()["note"])

    def test_a_row_that_can_be_about_two_bills_hides_neither(self) -> None:
        for number in ("", "70009"):
            with self.subTest(number=number):
                world = self.renamed(excel("70001"), excel("70002", [bill_line(qty=7)]))
                world.fill("70002", set_aside=True, invoice_no=number)
                self.assertEqual(["70001", number, "70002"], [r["invoice_no"] for r in self.hour(world)])
                # Now the row of the first bill is deleted by hand: it comes back.
                del world.data["sheet"]["Stock bills"][1]
                for _ in range(2):
                    self.assertEqual([number, "70002", "70001"], [r["invoice_no"] for r in self.hour(world)])

    def test_a_row_that_lost_its_number_is_not_one_that_never_had_any(self) -> None:
        # It was made for a locked file, which then turned out to hold two bills. The row of the other one is deleted by hand.
        world = self.finished("for a locked file", first=[form(), form("70002", [bill_line(qty=7)])], invoice_no="")
        self.assertEqual("70002", world.rows()[1]["invoice_no"])
        world.data["sheet"]["Stock bills"].pop(2)
        for _ in range(2):
            rows = self.hour(world)
            self.assertEqual(("", "50.00"), (rows[0]["invoice_no"], rows[0]["goods"]))
            self.assertIn(("70002", "35.00"), [(r["invoice_no"], r["goods"]) for r in rows[1:]])

    def test_a_file_with_two_dates_beside_rows_nobody_touched(self) -> None:
        # One spreadsheet has a copy of both bills, and their dates are not the same.
        second = {"lines": [bill_line(qty=7)], "invoice_date": "2026-12-14"}
        world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
        self.put(world, "INV 70001.pdf", form())
        self.put(world, "INV 70002.pdf", form("70002", **second))
        self.hour(world)
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.hour(world)
        for at in (0, 1):
            world.cells(at, set_aside=True)
        self.hour(world)
        self.put(world, "December.xlsx", [excel("70001"), excel("70002", **second)])
        for _ in range(2):
            self.assertEqual([2, 2], [r["read_files"].count("=") for r in self.hour(world)])

    def test_a_copy_without_a_date_finds_the_row(self) -> None:
        world = self.finished("before a rename")
        copy_ = self.put(world, "INV 70001 b.pdf", form(invoice_date=""))
        for _ in range(2):
            self.assertEqual([True], [copy_ in r["read_files"] for r in self.hour(world)])

    def test_at_most_a_hundred_readings_of_finished_rows_are_opened(self) -> None:
        # Those of the last rows of the tab. The first row is left out, so the new version of its bill is told of it just in case.
        world = self.finished("before a rename")
        first = world.data["sheet"]["Stock bills"][1]
        for i in range(100):
            row = list(first)
            row[COLUMNS.index("row_id")] = "sb-%012x" % i
            row[COLUMNS.index("invoice_date")] = "2026-12-11"
            row[COLUMNS.index("read_files")] = "@".join(["%032x=reading-%04d" % (i, i), "2026-12-20", "file-%06d" % i, "scan.pdf", "70001"])
            world.data["sheet"]["Stock bills"].append(row)
        self.put(world, "INV 70001 b.pdf", form(invoice_date="2026-12-12"))
        for which, new in (("drafts", 1), ("check", 1)):
            asked = [u for u in self.quiet(world.run(which))["urls"] if "reading-" in u]
            of = [i for i in range(100) if any("reading-%04d" % i in u for u in asked)]
            self.assertEqual((which, 100 + new, list(range(100))), (which, len(asked), of))
        self.assertIn("Another row with this number was set aside (2026-12-10, USD 50.00).", world.rows()[-1]["note"])

    # Rows 145 to 148 of #197: a rename after the row was finished, a copy without a name, and what the note says.
    def test_a_file_saved_again_after_a_later_rename_stays_with_its_row(self) -> None:
        # Nobody typed anything. The supplier is renamed after the bill was finished, then its file is saved again with a due date.
        for now in (NOW, self.MARCH):
            for printed, rows in (("Alpha Outdoor", 1), ("Beta GmbH", 2)):  # saved again with the bill of another supplier: not its bill
                with self.subTest(now=now, printed=printed):
                    world = World([self.ALPHA, self.BETA], ac=books([PO], [GR], [PI] if now != NOW else []))
                    old = world.file("INV 70001.pdf", form(), INBOX)
                    self.hour(world)
                    if now == NOW:
                        world.cells(0, set_aside=True)
                    else:
                        world.now = now
                        world.books(books([PO], [GR], [PI], as_at=now.replace(":40:", ":36:")))
                    self.hour(world)
                    world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
                    world.gone(old["id"])
                    new = world.file("INV 70001.pdf", form(supplier_name=printed, due_date="2027-01-31"), INBOX, id=old["id"], md5=md5("v2"),
                                     created=world.now.replace(":40:", ":30:"))["md5Checksum"]
                    for _ in range(2):
                        found = self.hour(world)
                        self.assertEqual((rows, rows == 1), (len(found), new in found[0]["read_files"]))
                        self.assertEqual("Alpha", found[0]["supplier"])

    def test_a_new_file_after_a_later_rename_gets_its_own_row_with_the_note(self) -> None:
        world = self.finished("for its bill")
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.put(world, "INV 70001 b.pdf", form(due_date="2027-01-31"))
        old = world.rows()[0]["read_files"].split("=")[1].split("@")[0]
        self.assertFalse([u for u in self.quiet(world.run("drafts"))["urls"] if old in u], "a reading is opened only when its own file was saved again")
        for _ in range(2):
            self.assertEqual(["", self.ASIDE % "Alpha, 2026-12-10, USD 50.00"], [r["note"] for r in self.hour(world)])

    def test_a_copy_that_prints_no_supplier_leaves_the_supplier_of_the_row(self) -> None:
        # It is the same bill (number, date and amount), so it joins and an emptied number comes back.
        for now in (NOW, self.MARCH):
            for made in ("for its bill", "for a locked file"):
                for cells, kept in (({}, "Alpha"), ({"invoice_no": ""}, "Alpha"), ({"invoice_no": "", "supplier": ""}, "")):
                    with self.subTest(now=now, made=made, **cells):
                        world = self.finished(made, now, **cells)
                        copy_ = self.put(world, "copy.xlsx", excel(due_date="2027-01-31"), INBOX)
                        for _ in range(2):
                            self.assertEqual([("70001", True)], [(r["invoice_no"], copy_ in r["read_files"]) for r in self.hour(world)])
                            if kept or now == NOW:  # a row in AutoCount is compared again, which writes an emptied name
                                self.assertEqual(kept, world.rows()[0]["supplier"])

    def test_a_named_copy_writes_an_emptied_number_and_supplier_back(self) -> None:
        for now in (NOW, self.MARCH):
            with self.subTest(now=now):
                world = self.finished("for its bill", now, invoice_no="", supplier="")
                self.put(world, "INV 70001 b.pdf", form(due_date="2027-01-31"))
                self.quiet(world.run("drafts"))
                self.assertEqual([("Alpha", "70001")], [(r["supplier"], r["invoice_no"]) for r in world.rows()])

    def test_a_file_saved_again_with_the_bill_of_a_supplier_with_a_similar_name(self) -> None:
        # Its name holds "Alpha", but Alpha is in the table still, so this is no rename: the bill gets its own row.
        world = World([self.ALPHA, supplier("Alpha Shop", "400-A002", folder="", printed="The Alpha Shop")], ac=books([PO], [GR]))
        old = world.file("INV 70001.pdf", form(), INBOX)
        self.hour(world)
        world.cells(0, set_aside=True)
        self.hour(world)
        world.gone(old["id"])
        new = world.file("INV 70001.pdf", form(supplier_name="The Alpha Shop"), INBOX, id=old["id"], md5=md5("v2"))["md5Checksum"]
        for _ in range(2):
            self.assertEqual([("Alpha", False), ("Alpha Shop", True)], [(r["supplier"], new in r["read_files"]) for r in self.hour(world)])

    def saved_again_after_a_rename(self, form_, others=(), first=None, own=None, lost=False) -> tuple[World, str]:
        """Alpha's bill is set aside and Alpha is renamed. Then the same file is saved again and holds `form_`."""
        world = World([own or self.ALPHA, *others], ac=books([PO], [GR]))
        old = world.file("INV 70001.pdf", first or form(), INBOX)
        self.hour(world)
        world.cells(0, set_aside=True)
        reading = self.hour(world)[0]["read_files"].split("=")[1].split("@")[0]
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        if lost:
            world.gone(reading)
        world.gone(old["id"])
        return world, world.file("INV 70001.pdf", form_, INBOX, id=old["id"], md5=md5("v2"), created=world.now.replace(":40:", ":30:"))["md5Checksum"]

    def test_the_bill_of_another_supplier_whose_name_holds_the_old_name_gets_its_own_row(self) -> None:
        # Row 151 of #197. Same file, number, date and amounts: only the reading of the old version says whose row it is.
        for printed, others in (("Alphabet Trading", [supplier("Alphabet", "400-A002", folder="", printed="Alphabet Trading")]),
                                ("Alpha Trading", [supplier("Alpha Trading", "400-A002", folder="", printed="Alpha Trading")]),
                                ("Alphabet Trading", [])):  # a supplier that the table does not know
            with self.subTest(printed=printed, known=bool(others)):
                world, new = self.saved_again_after_a_rename(form(supplier_name=printed), others)
                for _ in range(2):
                    self.assertEqual([("Alpha", False), (others[0][0] if others else printed, True)], [(r["supplier"], new in r["read_files"]) for r in self.hour(world)])

    def test_the_renamed_suppliers_own_file_stays_with_its_row(self) -> None:
        # The table has its supplier under the new name, or the table lost it and the file prints the same name as before.
        cases = {"the old name stands in the bill": {}, "the old name does not stand in it": {"own": supplier("AOT")}}
        for what, more in cases.items():
            with self.subTest(what):
                world, new = self.saved_again_after_a_rename(form(due_date="2027-01-31"), [self.BETA], **more)
                for _ in range(2):
                    self.assertEqual([True], [new in r["read_files"] for r in self.hour(world)])
        world, new = self.saved_again_after_a_rename(form(due_date="2027-01-31"), [self.BETA])
        world.data["sheet"]["Stock suppliers"].pop(1)
        for _ in range(2):
            self.assertEqual([True], [new in r["read_files"] for r in self.hour(world)])

    def test_a_known_suppliers_bill_leaves_the_finished_row_of_an_unknown_one(self) -> None:
        # Review of row 151 of #197: both bills came in the same hour with the same number, date and amounts, into one row of an
        # unknown supplier. The row is set aside, and the known supplier's own file is saved again: its bill is in no other row.
        world = World([supplier(folder=""), self.BETA])
        world.file("scan g.pdf", form(supplier_name="Gamma Ltd"), INBOX)
        old = world.file("scan a.pdf", form(), INBOX)
        self.hour(world)
        self.assertEqual([("Gamma Ltd", True)], [(r["supplier"], old["md5Checksum"] in r["read_files"]) for r in self.hour(world)])
        world.cells(0, set_aside=True)
        self.hour(world)
        world.gone(old["id"])
        new = world.file("scan a.pdf", form(due_date="2027-01-31"), INBOX, id=old["id"], md5=md5("v2"), created=world.now.replace(":40:", ":30:"))["md5Checksum"]
        for _ in range(2):
            self.assertEqual([("Gamma Ltd", False, ""), ("Alpha", True, self.ASIDE % "Gamma Ltd, 2026-12-10, USD 50.00")],
                             [(r["supplier"], new in r["read_files"], r["note"]) for r in self.hour(world)])

    def test_the_second_rows_that_the_runbook_names_say_why_they_are_there(self) -> None:
        # Row 150 of #197: a file saved again after a rename gets a second row in these cases. Its note names the finished one.
        names = [supplier("Alpha Sports"), supplier("Alpha Sports Pro")]
        for what in ("renamed before and after", "made for a locked file", "made without a name", "its old reading is gone"):
            with self.subTest(what):
                name, place, shown, last = "INV 70001.pdf", ALPHA_DIR, "Alpha, ", form(due_date="2027-01-31")
                if what == "its old reading is gone":
                    world = self.saved_again_after_a_rename(last, [self.BETA], lost=True)[0]
                else:
                    world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
                    if what == "made without a name":
                        name, place, last = "INV 70001.xlsx", INBOX, excel(due_date="2027-01-31")
                    old = world.file(name, unread() if "locked" in what else excel() if place == INBOX else form(), place)
                    self.hour(world)
                    if what == "made for a locked file":
                        old = self.swap(world, old, name, form())
                    elif what == "made without a name":
                        self.put(world, "b.pdf", form())
                    else:
                        world.data["sheet"]["Stock suppliers"][1], shown = names.pop(0), "Alpha Sports, "
                    self.assertEqual(1, len(self.hour(world)))
                    world.cells(0, set_aside=True)
                    self.hour(world)
                    world.data["sheet"]["Stock suppliers"][1] = names.pop(0) if "before" in what else supplier("Alpha Sports")
                    self.hour(world)
                    world.gone(old["id"])
                    world.file(name, last, place, id=old["id"], md5=md5("v9"), created=world.now.replace(":40:", ":30:"))
                for _ in range(2):
                    self.assertEqual(["", self.ASIDE % (shown + "2026-12-10, USD 50.00")], [r["note"] for r in self.hour(world)])

    def test_the_second_row_after_a_new_printed_name_that_only_the_other_copy_fits(self) -> None:
        # Row 154 of #197, the runbook's fifth case: one copy prints the row's own name, and the supplier's new names fit only the other one.
        for again in (0, 1):
            with self.subTest(saved_again=("the copy with the row's name", "the other copy")[again]):
                world = World([supplier(folder="", printed="Alpha"), self.BETA], ac=books([PO], [GR]))
                old = [world.file(name, form(supplier_name=printed), INBOX) for name, printed in (("INV 70001.pdf", "Alpha"), ("copy 70001.pdf", "Alpha Outdoor Pte Ltd"))]
                self.hour(world)
                self.assertEqual([2], [len(r["read_files"].split("\n")) for r in self.hour(world)])
                world.cells(0, set_aside=True)
                self.hour(world)
                world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports", folder="", printed="Alpha Outdoor")
                self.hour(world)
                world.gone(old[again]["id"])
                new = world.file(old[again]["name"], form(supplier_name="Alpha Outdoor Pte Ltd", due_date="2027-01-31"), INBOX, id=old[again]["id"],
                                 md5=md5("v9"), created=world.now.replace(":40:", ":30:"))["md5Checksum"]
                for _ in range(2):
                    self.assertEqual([("Alpha", False, ""), ("Alpha Sports", True, self.ASIDE % "Alpha, 2026-12-10, USD 50.00")],
                                     [(r["supplier"], new in r["read_files"], r["note"]) for r in self.hour(world)])

    def test_a_named_copy_finds_the_row_of_a_bill_without_a_name(self) -> None:
        # The first copy printed no supplier, and nobody knew whose bill it is.
        world = World([self.ALPHA, self.BETA])
        world.file("scan.xlsx", excel(), INBOX)
        self.hour(world)
        world.cells(0, set_aside=True)
        self.assertEqual([("", "SET ASIDE")], [(r["supplier"], r["status"]) for r in self.hour(world)])
        copy_ = self.put(world, "INV 70001.pdf", form(due_date="2027-01-31"))
        for _ in range(2):
            self.assertEqual([True], [copy_ in r["read_files"] for r in self.hour(world)])

    def test_a_copy_without_a_date_of_a_supplier_nobody_knows(self) -> None:
        # The name in the row was emptied. The name its file prints still says that the two are one bill.
        world = World([self.ALPHA, self.BETA])
        self.put(world, "first.pdf", form(supplier_name="Foo Ltd", invoice_date=""), INBOX)
        self.hour(world)
        world.cells(0, set_aside=True)
        self.hour(world)
        world.cells(0, supplier="")
        copy_ = self.put(world, "second.pdf", form(supplier_name="Foo Ltd", invoice_date="", due_date="2027-01-31"), INBOX)
        for _ in range(2):
            self.assertEqual([True], [copy_ in r["read_files"] for r in self.hour(world)])

    def test_the_note_says_which_number_the_finished_row_shows(self) -> None:
        for number, shown in (("70001", ""), ("70009", "it shows 70009, "), ("", "it shows no number, "), ("70-001", "it shows 70-001, ")):
            for now, said in ((NOW, "was set aside"), (self.MARCH, "is in AutoCount as PI-000001")):
                with self.subTest(number=number, now=now):
                    world = self.finished("for its bill", now, invoice_no=number)
                    self.put(world, "INV 70001 b.pdf", form(invoice_date="2026-12-12"))
                    for _ in range(2):
                        self.assertIn("Another row with this number %s (%s2026-12-10, USD 50.00)." % (said, shown), self.hour(world)[1]["note"])

    def test_the_names_of_the_table_are_tried_for_the_row_id(self) -> None:
        # Supplier and number were both typed over, the number with that of the other bill in the file. The row_id still fits
        # Alpha and 70001, so the other bill is never taken for the one that was set aside, and 70001 is not shown again.
        for typed in ("Beta", ""):
            with self.subTest(supplier=typed):
                world = World([self.ALPHA, self.BETA], ac=books([PO], [GR]))
                world.file("December.xlsx", [excel("70001"), excel("70002", [bill_line(qty=7)])])
                self.hour(world)
                world.fill("70001", set_aside=True, invoice_no="70002", supplier=typed)
                for _ in range(2):
                    self.assertEqual(["70002", "70002"], [r["invoice_no"] for r in self.hour(world)])
                self.put(world, "INV 70001 b.pdf", form(invoice_date="2026-12-12"))
                for _ in range(2):
                    self.hour(world)
                    self.assertIn("Another row with this number was set aside (it shows 70002, ", world.row()["note"])

    def test_the_bill_of_another_supplier_does_not_name_a_finished_row_whose_reading_says_whose_it_is(self) -> None:
        # The row_id does not say it: the supplier was renamed since, or the row was made for a locked file and its number was typed.
        for made, cells, number in (("for its bill", {}, "70001"), ("for a locked file", {"invoice_no": "70002"}, "70002")):
            with self.subTest(made=made):
                world = self.finished(made, **cells)
                world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
                self.put(world, "Beta.pdf", form(number, supplier_name="Beta GmbH"), BETA_DIR)
                for _ in range(2):
                    self.assertEqual(["", ""], [r["note"] for r in self.hour(world)])


class CorrectedInvoiceTests(Case):
    """Which row waits for a corrected invoice (rows 103 and 104)."""

    MIXED = staticmethod(lambda **more: unread("several_currencies", invoice_no="70001", read_from="spreadsheet", **more))
    NOBODY = [supplier(printed="Other", folder="")]

    def shown(self, world) -> list[tuple]:
        return [(r["supplier"], r["invoice_no"], r["status"]) for r in world.rows()]

    def test_after_the_supplier_was_renamed(self) -> None:
        for left, place in (("locked", ALPHA_DIR), ("locked", INBOX), ("nothing", ALPHA_DIR)):
            for same_hour in (False, True):
                with self.subTest(left=left, place=place, same_hour=same_hour):
                    world = World(ac=books([PO], [GR]))
                    old = world.file("INV 70001.xlsx", self.MIXED())
                    self.hour(world)
                    locked = world.file("INV 70001.pdf", unread(), place)
                    self.hour(world)
                    world.gone(old["id"])
                    if left == "nothing":
                        world.gone(locked["id"])
                    self.hour(world)
                    world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
                    if not same_hour:
                        self.hour(world)
                        self.assertEqual([("Alpha Sports", "70001", "CANNOT READ")], self.shown(world))
                    world.file("Invoice 70001 corrected.pdf", form())
                    self.hour(world)
                    self.assertEqual([("Alpha Sports", "70001", "CHECK")], self.shown(world))

    def test_a_renamed_supplier_keeps_its_row_from_another_one(self) -> None:
        world = World([supplier(), supplier("Beta", "400-B001", folder=BETA_DIR, printed="Beta GmbH")], ac=books([PO], [GR]))
        old = world.file("INV 70001.xlsx", self.MIXED())
        self.hour(world)
        locked = world.file("INV 70001.pdf", unread(), INBOX)
        self.hour(world)
        world.gone(old["id"])
        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
        self.hour(world)
        world.file("Beta 70001.pdf", form(supplier_name="Beta GmbH"), BETA_DIR)
        self.hour(world)
        self.assertEqual([("Alpha Sports", "70001", "CANNOT READ"), ("Beta", "70001", "CANNOT MATCH")], self.shown(world))
        self.assertIn(locked["id"], world.rows()[0]["file_link"])

    def test_the_first_file_came_from_the_inbox(self) -> None:
        for name in ("Foo Ltd", ""):
            for locked in (True, False):
                for deleted in (True, False):
                    with self.subTest(name=name, locked=locked, deleted=deleted):
                        world = World(ac=books([PO], [GR]))
                        old = world.file("70001.xlsx", self.MIXED(supplier_name=name), INBOX)
                        self.hour(world)
                        if locked:
                            world.file("INV 70001.pdf", unread())
                            self.hour(world)
                        if deleted:
                            world.gone(old["id"])
                            self.hour(world)
                        world.file("Invoice 70001 corrected.pdf", form())
                        self.hour(world)
                        self.assertEqual([("Alpha", "70001", "CHECK")], self.shown(world))
                        # What cannot be read and is still there is named.
                        self.assertEqual((not deleted, locked), tuple(n in world.row()["differences"] for n in ("yourself: 70001.xlsx", "yourself: INV 70001.pdf")))

    def test_what_says_that_it_is_another_bill(self) -> None:
        for more, aside in (({"invoice_date": "2026-12-05"}, False), ({"currency": "EUR"}, False), ({}, True)):
            with self.subTest(more, aside=aside):
                world = World(ac=books([PO], [GR]))
                world.file("70001.xlsx", self.MIXED(**more), INBOX)
                self.hour(world)
                if aside:
                    world.fill(set_aside=True)
                    self.hour(world)
                world.file("INV 70001.pdf", form())
                self.hour(world)
                self.assertEqual([("", "70001", "SET ASIDE" if aside else "CANNOT READ"), ("Alpha", "70001", "CHECK")], self.shown(world))

    def test_an_undated_bill_never_joins_the_one_of_an_unknown_supplier(self) -> None:
        world = World(ac=books([PO], [GR]), suppliers=[supplier()])
        world.file("INV 70001.pdf", form(supplier_name="Beta Trading", invoice_date=""), INBOX)
        self.hour(world)
        world.file("INV 70001 b.pdf", form(invoice_date=""))
        self.hour(world)
        self.assertEqual([("Beta Trading", "70001", "NO SUPPLIER"), ("Alpha", "70001", "CHECK")], self.shown(world))

    def test_two_unknown_suppliers_with_one_number_stay_two_bills(self) -> None:
        good = form(supplier_name="", invoice_date="2026-12-11")
        for first in (self.MIXED(supplier_name=""), self.MIXED(supplier_name="", invoice_date="2026-12-05"), form(supplier_name="", invoice_date="2026-12-05")):
            for aside in (False, True):
                with self.subTest(outcome=first["outcome"], date=first["invoice_date"], aside=aside):
                    world = World(self.NOBODY, ac=books([PO], [GR]))
                    one = world.file("a 70001.xlsx", first, INBOX)
                    self.hour(world)
                    if aside:
                        world.fill(set_aside=True)
                        self.hour(world)
                    two = world.file("b 70001.pdf", good, INBOX)
                    for _ in range(2):
                        rows = self.hour(world)
                        self.assertEqual("SET ASIDE" if aside else "CANNOT READ" if first["outcome"] != "read" else "NO SUPPLIER", rows[0]["status"])
                        self.assertEqual((2, "NO SUPPLIER", "70001"), (len(rows), rows[1]["status"], rows[1]["invoice_no"]))
                        self.assertEqual((True, True), (one["id"] in rows[0]["file_link"], two["id"] in rows[1]["file_link"]))
                        self.assertNotIn(two["id"], rows[0]["other_copies"])
                    # A second copy of the good one still finds it, by its date.
                    world.file("b 70001 copy.pdf", {**good, "due_date": "2027-01-31"}, INBOX)
                    self.assertEqual(2, len(self.hour(world)))

    def test_the_good_one_of_two_unknown_suppliers_came_first(self) -> None:
        world = World(self.NOBODY, ac=books([PO], [GR]))
        world.file("b 70001.pdf", form(supplier_name=""), INBOX)
        self.hour(world)
        world.file("a 70001.xlsx", self.MIXED(supplier_name=""), INBOX)
        self.hour(world)
        self.assertEqual([("", "70001", "NO SUPPLIER"), ("", "70001", "CANNOT READ")], self.shown(world))

    def test_the_same_file_of_an_unknown_supplier_is_corrected(self) -> None:
        world = World(self.NOBODY, ac=books([PO], [GR]))
        old = world.file("a 70001.xlsx", self.MIXED(supplier_name=""), INBOX)
        self.hour(world)
        self.swap(world, old, "a 70001.xlsx", excel(), parent=INBOX)
        self.hour(world)
        self.assertEqual([("", "70001", "NO SUPPLIER")], self.shown(world))


    TWO = [supplier(), supplier("Beta", "400-B001", folder=BETA_DIR, printed="Beta GmbH")]

    def renamed_in_this_hour(self, first, place, how="") -> World:
        """Beta's bill has its row, then Beta becomes Beta Sports in the table. The next run is the first one after that."""
        world = World(self.TWO, ac=books([PO], [GR]))
        f = world.file("Beta 70001.xlsx" if first["read_from"] == "spreadsheet" else "Beta 70001.pdf", first, place)
        self.hour(world)
        self.assertEqual("Beta", world.row()["supplier"])
        if how == "aside":
            world.fill(set_aside=True)
        if how:
            self.hour(world)
        if how == "gone":
            world.gone(f["id"])
        world.data["sheet"]["Stock suppliers"][2] = supplier("Beta Sports", "400-B001", folder=BETA_DIR, printed="Beta GmbH")
        return world

    def test_a_bill_never_joins_the_row_of_another_supplier_that_was_just_renamed(self) -> None:
        # Row 108: both bills have the same number and the same date. Two hours, because the check writes the new name in between.
        beta = form(supplier_name="Beta GmbH")
        for first, place in ((beta, BETA_DIR), (beta, INBOX), (excel(), BETA_DIR), (self.MIXED(supplier_name="Beta GmbH", invoice_date="2026-12-10"), INBOX)):
            for how in ("", "gone", "aside"):
                for alpha in (form(), self.MIXED(invoice_date="2026-12-10")) if how else (form(lines=[bill_line(qty=7)]), form(), self.MIXED(invoice_date="2026-12-10"), unread()):
                    with self.subTest(first=first["outcome"], place=place, how=how, alpha=(alpha["outcome"], alpha["invoice_no"], alpha["goods_total"])):
                        world = self.renamed_in_this_hour(first, place, how)
                        before = world.row()["read_files"].split("=")[0]
                        new = world.file("Alpha 70001.pdf", alpha)
                        for _ in range(2):
                            theirs, own = self.hour(world)
                            self.assertEqual("Beta" if how == "aside" else "Beta Sports", theirs["supplier"])
                            self.assertEqual((before, "Alpha"), (theirs["read_files"].split("=")[0], own["supplier"]))
                            self.assertNotIn(new["md5Checksum"], theirs["read_files"])
                            self.assertIn(new["id"], own["file_link"])
                        self.assertNotIn("Download Reading", self.quiet(world.run("drafts"))["steps"], "nothing is looked up when no bill is new")

    def test_the_renamed_suppliers_own_bill_still_finds_its_row(self) -> None:
        for more in ({}, {"invoice_date": "2026-12-15"}):
            for how in ("", "gone"):
                with self.subTest(more, how=how):
                    world = self.renamed_in_this_hour(form(supplier_name="Beta GmbH"), INBOX, how)
                    new = world.file("Beta 70001 b.pdf", form(supplier_name="Beta GmbH", due_date="2027-01-31", **more), BETA_DIR)
                    for _ in range(2):
                        row, = self.hour(world)
                        self.assertEqual("Beta Sports", row["supplier"])
                        self.assertIn(new["md5Checksum"], row["read_files"])

    def test_a_supplier_typed_over_with_a_name_that_is_not_in_the_table(self) -> None:
        # The files of the row say whose bill it is, so the next copy finds it at once, also with another date.
        world = World(self.TWO, ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        self.hour(world)
        world.fill(supplier="Gamma")
        new = world.file("INV 70001 b.pdf", form(invoice_date="2026-12-11"), INBOX)
        self.assertIn(new["md5Checksum"], self.both(world)["read_files"])
        self.assertEqual([("Alpha", "70001", "CHECK")], self.shown(world))

    def test_a_renamed_supplier_whose_reading_cannot_be_opened(self) -> None:
        # Nobody can say whose row it is, so nothing joins it. The check tells of the reading.
        for alpha, number in ((form(), "70001"), (unread(), "")):
            with self.subTest(number=number):
                world = self.renamed_in_this_hour(form(supplier_name="Beta GmbH"), BETA_DIR)
                reading = self.reading_of(world.row())
                next(f for f in world.data["drive"] if f["id"] == reading)["content"] = base64.b64encode(b"damaged").decode()
                world.file("Alpha 70001.pdf", alpha)
                self.quiet(world.run("drafts"))
                self.assertEqual([("Beta", "70001"), ("Alpha", number)], [r[:2] for r in self.shown(world)])
                self.alerted(world.run("check"), "SB_READING_MISSING")

    def test_two_renamed_rows_with_a_scan_each_and_one_reading_that_cannot_be_opened(self) -> None:
        # The scan opens, but it names nobody: the old name in the cell says no more than when nothing opens.
        for broken in (False, True):
            with self.subTest(broken=broken):
                world = World(self.TWO, ac=books([PO], [GR]))
                for number in ("70001", "70002"):
                    world.file("Beta %s.pdf" % number, form(number, supplier_name="Beta GmbH"), BETA_DIR)
                self.hour(world)
                for number in ("70001", "70002"):
                    world.file("INV %s scan.pdf" % number, unread(), INBOX)
                rows = self.hour(world)
                self.assertEqual([2, 2], [len(r["read_files"].split("\n")) for r in rows])
                reading = next(f for f in world.data["drive"] if f["id"] == self.reading_of(world.row("70001")))
                whole = reading["content"]
                if broken:
                    reading["content"] = base64.b64encode(b"damaged").decode()
                world.data["sheet"]["Stock suppliers"][2] = supplier("Beta Sports", "400-B001", folder=BETA_DIR, printed="Beta GmbH")
                new = {(name, number): world.file("%s %s b.pdf" % (name, number), form(number, supplier_name=printed, due_date="2027-01-31"), place)["md5Checksum"]
                       for number in ("70001", "70002") for name, printed, place in (("Alpha", "Alpha Outdoor", ALPHA_DIR), ("Beta", "Beta GmbH", BETA_DIR))}
                self.quiet(world.run("drafts"))
                if broken:
                    self.alerted(world.run("check"), "SB_READING_MISSING")
                    next(f for f in world.data["drive"] if f["id"] == reading["id"])["content"] = whole
                for _ in range(2):
                    self.hour(world)
                    for row in world.rows():
                        for (name, number), content in new.items():
                            mine = row["supplier"].split()[0] == name and row["invoice_no"] == number
                            if content in row["read_files"]:
                                self.assertTrue(mine, (name, number, self.shown(world)))
                    # Beta's own copy found its row, except where nobody could say whose row it was: then the bill stands in two.
                    self.assertEqual(5 if broken else 4, len(world.rows()))

    @staticmethod
    def reading_of(row) -> str:
        return row["read_files"].split("=")[1].split("@")[0]

    def test_a_row_without_a_supplier_whose_reading_is_lost_still_takes_its_corrected_invoice(self) -> None:
        # An empty name was never the one of a renamed supplier.
        world = World(ac=books([PO], [GR]))
        old = world.file("70001.xlsx", self.MIXED(), INBOX)
        self.hour(world)
        world.gone(old["id"])
        self.hour(world)
        world.gone(self.reading_of(world.row()))
        world.file("INV 70001.pdf", form())
        self.hour(world)
        self.assertEqual([("Alpha", "70001", "CHECK")], self.shown(world))

    def test_older_readings_are_looked_at_only_when_they_are_needed(self) -> None:
        looked = lambda world, row: any(self.reading_of(row) in url for url in self.quiet(world.run("drafts"))["urls"])
        world = World(ac=books([PO], [GR]))
        world.file("70001.xlsx", self.MIXED(supplier_name="Foo Ltd"), INBOX)
        self.hour(world)
        row = world.row()
        self.assertFalse(looked(world, row), "no bill is new")
        world.file("INV 70005.pdf", form("70005"))
        self.assertTrue(looked(world, row))
        world.fill(set_aside=True)
        world.file("INV 70006.pdf", form("70006"))
        self.assertFalse(looked(world, row), "a finished row keeps its name, so it would be looked at for ever")

    def test_a_corrected_file_never_takes_the_row_of_another_suppliers_bill(self) -> None:
        # A locked file with the number in its name joined Alpha's row. The readable version shows whose bill it is.
        mixed = self.MIXED(supplier_name="")
        for alpha in (form(), excel()):
            for locked in (unread(), mixed):
                for name, state in (("Beta GmbH", ("Beta", "70001", "CANNOT MATCH")), ("Zeta Ltd", ("Zeta Ltd", "70001", "NO SUPPLIER")), ("", ("", "70001", "NO SUPPLIER"))):
                    for how in ("swap", "read again"):
                        with self.subTest(alpha=alpha["read_from"], locked=locked["reason"], name=name, how=how):
                            world = World(self.TWO, ac=books([PO], [GR]))
                            world.file("INV 70001.pdf" if alpha["read_from"] == "text" else "INV 70001.xlsx", alpha)
                            self.hour(world)
                            old = world.file("70001 locked.pdf", locked, INBOX)
                            self.hour(world)
                            world.approve()
                            before = self.both(world)
                            self.assertEqual("APPROVED", before["status"])
                            theirs = form(supplier_name=name, invoice_date="2026-12-15", lines=[bill_line(qty=7)])
                            if how == "swap":
                                self.swap(world, old, "70001 locked.pdf", theirs, parent=INBOX)
                            else:
                                world.data["reader"][old["id"]] = [theirs]
                                world.gone(next(p for p in before["read_files"].split("\n") if "locked" in p).split("=")[1].split("@")[0])
                                world.now = world.now.replace(":40:", ":41:")
                            self.hour(world)
                            self.hour(world)
                            self.assertEqual([("Alpha", "70001", "CHECK"), state], self.shown(world))
                            ours, new = world.rows()
                            self.assertEqual((before["row_id"], before["goods"], before["file_link"]), (ours["row_id"], ours["goods"], ours["file_link"]))
                            self.assertEqual(("35.00", "2026-12-15"), (new["goods"], new["invoice_date"]))
                            self.assertNotIn("not the same", ours["differences"])

    def test_a_corrected_file_of_a_bill_nobody_knew(self) -> None:
        # The same the other way round: the row holds a bill of a supplier that is not in the table, the locked file is Alpha's.
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form(supplier_name="Zeta Ltd", invoice_date="2026-12-05"), INBOX)
        self.hour(world)
        old = world.file("70001 locked.pdf", unread(), INBOX)
        self.hour(world)
        self.assertEqual(1, len(world.rows()))
        self.swap(world, old, "70001 locked.pdf", form(), parent=INBOX)
        self.hour(world)
        self.assertEqual([("Zeta Ltd", "70001", "NO SUPPLIER"), ("Alpha", "70001", "CHECK")], self.shown(world))

    def test_a_file_overwritten_with_the_bill_of_somebody_else(self) -> None:
        # The file was one bill and is now another one with the same number: the name printed on it says so.
        alpha, zeta = form(), form(supplier_name="Zeta Ltd", invoice_date="2026-12-15")
        known, unknown = ("Alpha", "70001", "CHECK"), ("Zeta Ltd", "70001", "NO SUPPLIER")
        for first, second, rows in ((alpha, zeta, [known, unknown]), (zeta, alpha, [unknown, known])):
            for aside in (False, True, "seen by the check"):
                with self.subTest(first=first["supplier_name"], aside=aside):
                    world = World(ac=books([PO], [GR]))
                    f = world.file("70001.pdf", first, INBOX)
                    self.hour(world)
                    if aside:
                        world.fill(set_aside=True)
                    if aside == "seen by the check":
                        self.hour(world)
                    f = self.swap(world, f, "70001.pdf", second, parent=INBOX)
                    self.hour(world)
                    expected = [(*rows[0][:2], "SET ASIDE" if aside else rows[0][2]), rows[1]]
                    self.assertEqual(expected, self.shown(world))
                    # Its next version goes to the row that fits, not to the one that knew the file first.
                    self.swap(world, f, "70001 b.pdf", {**second, "due_date": "2027-01-31"}, parent=INBOX)
                    self.hour(world)
                    self.assertEqual((expected, "2027-01-31"), (self.shown(world), world.rows()[1]["due_date"]))

    def test_a_corrected_file_keeps_the_row_of_its_own_bill(self) -> None:
        # Another date does not matter when an older version of the very file was this bill, also after a rename.
        for renamed in (False, True):
            for person in (False, True):
                with self.subTest(renamed=renamed, person=person):
                    world = World([supplier(printed="Alpha Outdoor")], ac=books([PO], [GR]))
                    old = world.file("INV 70001.pdf", form())
                    before = self.both(world)
                    if renamed:
                        world.data["sheet"]["Stock suppliers"][1] = supplier("Alpha Sports")
                    if person:
                        world.file("INV 70001 locked.pdf", unread())
                    self.swap(world, old, "INV 70001.pdf", form(invoice_date="2026-12-15"))
                    after = self.both(world)
                    self.assertEqual((before["row_id"], "2026-12-15", "CHECK"), (after["row_id"], after["invoice_date"], after["status"]))

    def test_a_corrected_credit_note_of_a_bill_nobody_knew(self) -> None:
        world = World(ac=books([PO], [GR]))
        credit = form(supplier_name="", document_type="credit_note", lines=[bill_line(qty=-2)])
        old = world.file("CN 70001.pdf", credit, INBOX)
        self.hour(world)
        self.swap(world, old, "CN 70001.pdf", {**credit, "invoice_date": "2026-12-15"}, parent=INBOX)
        self.hour(world)
        self.assertEqual([("", "70001", "BY HAND")], self.shown(world))

    def test_the_locked_file_of_one_supplier_is_not_taken_over_by_another(self) -> None:
        world = World(self.TWO, ac=books([PO], [GR]))
        locked = world.file("INV 70001.pdf", unread())
        self.hour(world)
        world.file("70001.pdf", form(supplier_name="Beta GmbH"), BETA_DIR)
        self.hour(world)
        self.assertEqual([("Alpha", "", "CANNOT READ"), ("Beta", "70001", "CANNOT MATCH")], self.shown(world))
        self.assertIn(locked["id"], world.rows()[0]["file_link"])

    def test_an_unreadable_file_never_joins_the_bill_that_prints_another_suppliers_name(self) -> None:
        # The bill lies in Alpha's folder and prints Beta: nobody knows whose it is, but the row names Beta.
        for folder, after in ((ALPHA_DIR, [("Beta", "70001", "NO SUPPLIER"), ("Alpha", "70001", "CANNOT READ")]), (BETA_DIR, [("Beta", "70001", "CANNOT MATCH")])):
            with self.subTest(folder):
                world = World([supplier(), supplier("Beta", "400-B001", folder=BETA_DIR, printed="Beta")], ac=books([PO], [GR]))
                world.file("Alpha 70001.pdf", form(supplier_name="Beta"))
                self.hour(world)
                self.assertEqual([("Beta", "70001", "NO SUPPLIER")], self.shown(world))
                world.file("70001 x.xlsx", self.MIXED(supplier_name=""), folder)
                self.hour(world)
                self.assertEqual(after, self.shown(world))


class CompareTests(Case):
    def test_a_bill_that_agrees(self) -> None:
        row = self.compared(form(), books([PO], [GR])).row()
        self.assertEqual(("CHECK", "The bill agrees with GR-000001", "", 0, "PO-000001", "GR-000001", "", ""),
                         tuple(row[k] for k in ("status", "result", "differences", "difference_count", "orders", "receipts", "ac2_invoice", "note")))
        self.assertRegex(row["check_id"], r"^c-[0-9a-f]{16}$")
        self.assertEqual("2026-12-20 10:40", row["checked_at"])

    def test_units(self) -> None:
        def ac(ordered, received, free=0):
            po = ac_doc("1", "PO-000001", [ac_line("11", qty=ordered)], day="2026-11-01")
            return books([po], [ac_doc("2", "GR-000001", [ac_line("21", qty=received, free=free, sources=[("PO", "1", "11", received)])], supplier_reference="70001")])
        cases = ((10, 8, 0, "billed 10, received 8, ordered 10: 2 billed but not received, 2 ordered but not received yet"),
                 (12, 12, 0, "billed 10, received 12, ordered 12: 2 received but not billed"),
                 (8, 10, 0, "billed 10, received 10, ordered 8: 2 more than ordered"),
                 (12, 10, 0, "billed 10, received 10, ordered 12: 2 ordered but not received yet"))
        for ordered, received, free, wanted in cases:
            with self.subTest(wanted):
                self.assertIn("Units: AB100: " + wanted, self.differences(form(), ac(ordered, received, free)))

    def test_free_units_count_as_received(self) -> None:
        # 12 for the price of 10. AutoCount keeps the 2 free units apart from the 10.
        gr = ac_doc("2", "GR-000001", [ac_line("21", free=2, sources=[("PO", "1", "11", 10, 2)])], supplier_reference="70001")
        po = ac_doc("1", "PO-000001", [ac_line("11", free=2)], day="2026-11-01")
        lines = [bill_line(), bill_line(qty=2, price="0.00")]
        self.assertEqual(["Units: AB100: billed on 2 lines (10 at 5.00, 2 at 0.00), counted as 12"], self.differences(form(lines=lines), books([po], [gr])))
        # All 12 on one line, at the same money.
        self.assertEqual([], self.differences(form(lines=[bill_line(qty=12, price="4.1667", amount="50")]), books([po], [gr])))
        # The bill is silent about them.
        self.assertEqual(["Units: AB100: billed 10, received 12, ordered 12: 2 received but not billed (free goods)"], self.differences(form(), books([po], [gr])))
        # Billed but the free ones never came.
        short = ac_doc("2", "GR-000001", [ac_line("21", sources=[("PO", "1", "11", 10)])], supplier_reference="70001")
        self.assertIn("Units: AB100: billed 12, received 10, ordered 12: 2 billed but not received, 2 ordered but not received yet", self.differences(form(lines=lines), books([po], [short])))

    def test_unknown_units_are_said_to_be_unknown(self) -> None:
        gr = copy.deepcopy(GR)
        gr["lines"][0].update(free_quantity="", billed="0", billed_free="0")
        self.assertIn("Units: AB100: billed 10, received unknown, ordered unknown: units are unknown, ordered units are unknown", self.differences(form(), books([PO], [gr])))

    def test_goods_that_came_but_are_not_on_the_bill(self) -> None:
        gr = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", "ALP-200", 3, "8.00"), ac_line("23", "GAM-1", 0, "0.00", free=1)], supplier_reference="70001")
        found = self.differences(form(), books([PO], [gr]))
        self.assertIn("Units: ALP-200 AL_AB200_BLACK TOOL: billed 0, received 3: 3 received but not billed", found)
        self.assertIn("Units: GAM-1 GA_G900_RED S: billed 0, received 1: 1 received but not billed, free goods", found)

    def test_an_item_on_two_lines_does_not_double_the_units(self) -> None:
        # One jacket billed as shell and lining: the units count once because 10 arrived, not 20.
        lines = [bill_line(price="3.00"), bill_line(price="2.00")]
        self.assertEqual(["Units: AB100: billed on 2 lines (10 at 3.00, 10 at 2.00), counted as 10: the prices are added up, the units count once"],
                         self.differences(form(lines=lines), books([PO], [GR])))
        # The same bill, but 20 arrived: two real lines.
        po = ac_doc("1", "PO-000001", [ac_line("11", qty=20, price="2.50")], day="2026-11-01")
        gr = ac_doc("2", "GR-000001", [ac_line("21", qty=20, price="2.50", sources=[("PO", "1", "11", 20)])], supplier_reference="70001")
        self.assertEqual(["Units: AB100: billed on 2 lines (10 at 3.00, 10 at 2.00), counted as 20"], self.differences(form(lines=lines), books([po], [gr])))
        # Only 9 of the 10 jackets arrived: still 10, not 20.
        short = ac_doc("2", "GR-000001", [ac_line("21", qty=9, sources=[("PO", "1", "11", 9)])], supplier_reference="70001")
        self.assertIn("Units: AB100: billed 10, received 9, ordered 10: 1 billed but not received, 1 ordered but not received yet", self.differences(form(lines=lines), books([PO], [short])))
        # 20 are ordered and 10 came so far: two real lines, half of them still to come.
        half = ac_doc("2", "GR-000001", [ac_line("21", price="2.50", sources=[("PO", "1", "11", 10)])], supplier_reference="70001")
        self.assertIn("Units: AB100: billed 20, received 10, ordered 20: 10 billed but not received, 10 ordered but not received yet", self.differences(form(lines=lines), books([po], [half])))
        # Two sizes of one style, each split, and only the style is known.
        style = [bill_line("G900", q, p, colour=c) for c, q in (("RD1", 4), ("RD2", 6)) for p in ("3.00", "2.00")]
        both = ac_doc("2", "GR-000001", [ac_line("21", "GAM-1", 4, "5.00"), ac_line("22", "GAM-2", 6, "5.00")], supplier_reference="70001")
        found = self.differences(form(lines=style), books([], [both]))
        self.assertIn("Units: G900 RD1: billed on 2 lines (4 at 3.00, 4 at 2.00), counted as 4: the prices are added up, the units count once", found)
        self.assertEqual([], [d for d in found if "not received" in d or d.startswith("Price")])
        # The same price twice is never folded away: it may be billed twice.
        twice = self.differences(form(lines=[bill_line(), bill_line()]), books([PO], [GR]))
        self.assertIn("Units: AB100: billed on 2 lines (10 at 5.00, 10 at 5.00), counted as 20", twice)
        self.assertIn("Units: AB100: billed 20, received 10, ordered 10: 10 billed but not received, 10 more than ordered", twice)

    def test_prices_after_discount(self) -> None:
        def ac(order="5.00", receipt="5.00"):
            po = ac_doc("1", "PO-000001", [ac_line("11", price=order)], day="2026-11-01")
            return books([po], [ac_doc("2", "GR-000001", [ac_line("21", price=receipt, sources=[("PO", "1", "11", 10)])], supplier_reference="70001")])
        self.assertIn("Price: AB100: billed at 5.00 each, receipt 4.50", self.differences(form(), ac(receipt="4.50")))
        self.assertEqual(["Price: AB100: billed at 5.00 each, order 4.50"], self.differences(form(), ac(order="4.50")))
        self.assertIn("Price: AB100: billed at 5.00 each, receipt 4.50, order 4.75", self.differences(form(), ac("4.75", "4.50")))
        discounted = form(lines=[bill_line(price="6.00", discount="10", amount="50")])
        self.assertEqual([], self.differences(discounted, ac()))
        # Half a cent is no other price, but the money apart is still shown.
        self.assertEqual(["Money: goods on the bill are 50.00, on GR-000001 50.04: 0.04 apart (rounding)"], self.differences(form(), ac(receipt="5.004", order="5.004")))
        self.assertIn("Price: AB100: billed at no charge each, receipt 5.00, order 5.00", self.differences(form(lines=[bill_line(price="0.00")]), ac()))

    def test_items(self) -> None:
        lines = [bill_line(), bill_line("AB200", 2, "8.00", colour="Black"), bill_line("ZZ999", 1, "3.00"), bill_line("DISPLAY1", 1, "0.00")]
        gr = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", "ALP-200", 2, "8.00")], supplier_reference="70001")
        found = self.differences(form(lines=lines), books([PO], [gr]))
        self.assertIn("Items: AB200 Black: not on PO-000001", found)
        self.assertIn("Items: ZZ999: 1 billed, not found in AutoCount", found)
        self.assertIn("Items: DISPLAY1: 1 billed, not found in AutoCount (no charge)", found)
        po = ac_doc("1", "PO-000001", [*PO["lines"], ac_line("12", "GAM-1", 5), ac_line("13", "GAM-2", 5)], day="2026-11-01")
        self.assertEqual(["Items: 2 items of PO-000001 not on this bill and not received yet"], self.differences(form(), books([po], [GR])))

    def test_an_old_item_list_is_named_as_the_reason(self) -> None:
        # Nobody can say "not in AutoCount" from a list that is two days old. Items it does have are compared as usual.
        lines = [bill_line(), bill_line("ZZ999", 1, "3.00")]
        for as_of, words in (("2026-12-18T10:41:00+08:00", "not found in AutoCount"),
                             ("2026-12-18T10:40:00+08:00", "not found in AutoCount's item list of 18 Dec 2026 10:40, which is old: look it up in AutoCount")):
            world = World(ac=books([PO], [GR]))
            world.item_list(item_file(as_of=as_of))
            world.file("INV 70001.pdf", form(lines=lines))
            row = self.both(world)
            self.assertIn("- Items: ZZ999: 1 billed, " + words + "\n", row["differences"])
            self.assertNotIn("AB100", row["differences"])

    def test_an_empty_or_undated_item_list_is_a_bad_file(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        before = self.both(world)
        for bad in (item_file([]), item_file(as_of=""), item_file(as_of="2027-03-01T10:00:00+08:00")):
            world.item_list(bad)
            self.alerted(world.run("check"), "SB_AC_FILE")
            self.assertEqual(before, world.row())

    def test_another_name_on_the_bill(self) -> None:
        # The table has no printed_name to compare: the name of the supplier itself must then stand on the bill.
        ac = books([PO], [GR])
        bare = {"suppliers": [supplier(printed="")]}
        self.assertEqual(['Trust: the bill prints "Beta GmbH", and no printed_name in Stock suppliers says that this is Alpha'], self.differences(form(supplier_name="Beta GmbH"), ac, **bare))
        for name in ("Alpha Outdoor Inc.", "ALPHA", ""):
            self.assertEqual([], self.differences(form(supplier_name=name), ac, **bare), name)
        self.assertEqual([], self.differences(form(supplier_name="Alpha Outdoor"), ac, suppliers=[supplier("Alpha Outdoor Pte Ltd", printed="")]))
        # Another folder of the same supplier has the name in its row.
        two = [supplier(printed=""), supplier(folder=BETA_DIR, printed="Beta GmbH")]
        self.assertEqual([], self.differences(form(supplier_name="Beta GmbH"), ac, suppliers=two))
        # The Excel copy prints no name, its PDF does.
        world = World([supplier(printed="")], ac=ac)
        world.file("INV 70001.xlsx", excel())
        world.file("INV 70001.pdf", form(supplier_name="Beta GmbH"))
        self.assertIn('the bill prints "Beta GmbH"', self.both(world)["differences"])
        # The name is added to the table: nothing is left to say.
        world.data["sheet"]["Stock suppliers"][1] = supplier(printed="Beta")
        self.assertEqual("", self.both(world)["differences"])

    def test_a_line_the_bill_names_as_goods_is_not_its_freight(self) -> None:
        gr = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", "NEW900", 1, "40.00")], supplier_reference="70001")
        found = self.differences(form(lines=[bill_line(), bill_line("NEW900", 1, "40.00")], charges=[FREIGHT]), books([PO], [gr]))
        self.assertIn("Money: freight of 40.00 is on the bill, not on GR-000001", found)
        self.assertFalse([x for x in found if x.startswith("Units")])

    def test_items_by_barcode_and_by_style(self) -> None:
        def ac(*items):
            po = ac_doc("1", "PO-000001", [ac_line("1%d" % i, code, qty) for i, (code, qty) in enumerate(items)], day="2026-11-01")
            return books([po], [ac_doc("2", "GR-000001", [ac_line("2%d" % i, code, qty, sources=[("PO", "1", "1%d" % i, qty)]) for i, (code, qty) in enumerate(items)], supplier_reference="70001")])
        by_code = [bill_line("1101-55", 4, barcode="4006381333931", size="M"), bill_line("1101-55", 6, barcode="4006381333948", size="L")]
        self.assertEqual([], self.differences(form(lines=by_code), ac(("4006381333931", 4), ("4006381333948", 6))))
        # Without a barcode, colour and size still name one item.
        named = [bill_line("G900", 4, colour="Red", size="S"), bill_line("G900", 6, colour="Red", size="M")]
        self.assertEqual([], self.differences(form(lines=named), ac(("GAM-1", 4), ("GAM-2", 6))))
        # A colour written another way: only the style can be compared, and the bill says so.
        style = [bill_line("G900", 4, colour="RD1", size=""), bill_line("G900", 6, colour="RD2", size="")]
        self.assertEqual(["Trust: compared by style only, not by colour and size: G900 RD1 / G900 RD2"], self.differences(form(lines=style), ac(("GAM-1", 5), ("GAM-2", 5))))
        self.assertIn("Units: G900 RD1 / G900 RD2: billed 10, received 9, ordered 9: 1 billed but not received, 1 more than ordered",
                      self.differences(form(lines=style), ac(("GAM-1", 5), ("GAM-2", 4))))
        # A barcode AutoCount does not know is a new item, not "about the same" as another size.
        new = [bill_line("1101-55", 4, barcode="4006381333955", size="XL")]
        self.assertIn("Items: 1101-55 XL: 4 billed, not found in AutoCount", self.differences(form(lines=new), ac(("4006381333931", 4))))

    def test_money(self) -> None:
        ac = books([PO], [GR])
        self.assertEqual(["Money: freight of 40.00 is on the bill, not on GR-000001"], self.differences(form(charges=[FREIGHT]), ac))
        self.assertEqual(['Money: charge "Bank fee" of 3.00 is on the bill, not on GR-000001'],
                         self.differences(form(charges=[{"kind": "other", "description": "Bank fee", "amount": "3"}]), ac))
        freight = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", "FREIGHT", 1, "40.00")], supplier_reference="70001")
        self.assertEqual([], self.differences(form(charges=[FREIGHT]), books([PO], [freight])))
        self.assertIn("Money: the bill takes off 5.00 for the whole invoice", self.differences(form(discount_total="5"), ac))
        found = self.differences(form(currency="EUR"), ac)
        self.assertIn("Money: the bill is in EUR, AutoCount has GR-000001 in USD, PO-000001 in USD", found)
        self.assertIn("Money: the bill is in EUR, Stock suppliers says USD", found)
        self.assertIn("Money: the bill names no currency", self.differences(form(currency=""), ac))
        self.assertIn("Trust: goods, charges, tax and discount of the bill give 50.00, the printed total is 51.00", self.differences(form(total="51"), ac))

    def test_goods_are_never_taken_for_the_freight(self) -> None:
        gr = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", "ALP-200", 5, "8.00")], supplier_reference="70001")
        found = self.differences(form(charges=[FREIGHT]), books([PO], [gr]))
        self.assertIn("Money: freight of 40.00 is on the bill, not on GR-000001", found)
        self.assertIn("Units: ALP-200 AL_AB200_BLACK TOOL: billed 0, received 5: 5 received but not billed", found)
        # One piece at that price is goods too, and so are five pieces of an item that is too new for the daily list.
        for item, qty, price in (("ALP-200", 1, "40.00"), ("NEW-1", 5, "8.00")):
            gr = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", item, qty, price)], supplier_reference="70001")
            self.assertIn("Money: freight of 40.00 is on the bill, not on GR-000001", self.differences(form(charges=[FREIGHT]), books([PO], [gr])))

    def test_the_limits_of_a_price_and_of_a_rounding(self) -> None:
        def one(price, currency="USD", billed="5.00"):
            po = ac_doc("1", "PO-000001", [ac_line("11", price=price)], day="2026-11-01", currency=currency)
            gr = ac_doc("2", "GR-000001", [ac_line("21", price=price, sources=[("PO", "1", "11", 10)])], supplier_reference="70001", currency=currency)
            return self.differences(form(lines=[bill_line(price=billed)], currency=currency), books([po], [gr]), suppliers=[supplier(currency=currency)])
        self.assertEqual(["Money: goods on the bill are 50.00, on GR-000001 50.05: 0.05 apart (rounding)"], one("5.005"))
        self.assertEqual(["Price: AB100: billed at 5.00 each, receipt 5.006, order 5.006", "Money: goods on the bill are 50.00, on GR-000001 50.06: 0.06 apart"], one("5.006"))
        self.assertEqual(["Money: goods on the bill are 5000, on GR-000001 5005: 5 apart (rounding)"], one("500.5", "JPY", "500"))
        self.assertEqual(["Price: AB100: billed at 500 each, receipt 500.6, order 500.6", "Money: goods on the bill are 5000, on GR-000001 5006: 6 apart"], one("500.6", "JPY", "500"))

    def test_odd_receipt_lines(self) -> None:
        gr = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", "", 1, "7.00")], supplier_reference="70001")
        self.assertIn("Money: GR-000001 has a line without an item for 7.00", self.differences(form(), books([PO], [gr])))
        gr = ac_doc("2", "GR-000001", [ac_line("21", sources=[("PO", "1", "11", 10)], unit="BOX")], supplier_reference="70001")
        self.assertEqual(["Units: AB100: AutoCount counts in BOX and PCS, so the units may not compare"], self.differences(form(), books([PO], [gr])))

    def test_a_bill_without_a_date(self) -> None:
        self.assertEqual(["Trust: the invoice date is unknown"], self.differences(form(invoice_date=""), books([PO], [GR])))

    def test_yen_has_no_cents(self) -> None:
        yen = lambda d: {**d, "currency": "JPY"}
        po = ac_doc("1", "PO-000001", [ac_line("11", price="500")], day="2026-11-01", currency="JPY")
        gr = ac_doc("2", "GR-000001", [ac_line("21", price="500.4", sources=[("PO", "1", "11", 10)])], supplier_reference="70001", currency="JPY")
        bill = yen(form(lines=[bill_line(price="500")]))
        world = self.compared(bill, books([po], [gr]), suppliers=[supplier(currency="JPY")])
        self.assertEqual(("5000", "- Money: goods on the bill are 5000, on GR-000001 5004: 4 apart (rounding)"), (world.row()["goods"], world.row()["differences"]))

    def test_gst_taken_out_of_an_overseas_receipt(self) -> None:
        gr = copy.deepcopy(GR)
        gr["lines"][0].update(amount_before_tax="45.87", tax_amount="4.13", tax_code="TX")
        self.assertEqual(["Money: AutoCount took GST out of the prices of GR-000001, but this supplier charges none"], self.differences(form(), books([PO], [gr])))
        self.assertIn("Money: the bill charges tax of 4.50, but this supplier normally charges none", self.differences(form(tax_amount="4.5"), books([PO], [GR])))

    def test_a_local_bill_is_compared_before_gst(self) -> None:
        local = {"suppliers": [supplier(currency="SGD", tax="yes")]}
        sgd = lambda doc: {**copy.deepcopy(doc), "currency": "SGD"}
        ac = books([sgd(PO)], [sgd(GR)])
        self.assertEqual([], self.differences(form(currency="SGD", tax_amount="4.5"), ac, **local))
        self.assertEqual(["Money: the bill shows no GST"], self.differences(form(currency="SGD"), ac, **local))
        self.assertEqual(["Money: the GST on the bill is 4.00, 9% of the amount before GST is 4.50"], self.differences(form(currency="SGD", tax_amount="4"), ac, **local))
        # Prices keyed with GST in them: the part before GST is compared.
        inside = sgd(GR)
        inside["lines"][0].update(unit_price="5.45", amount="54.50", amount_before_tax="50", tax_amount="4.50")
        self.assertEqual([], self.differences(form(currency="SGD", tax_amount="4.5"), books([sgd(PO)], [inside]), **local))

    def test_trust(self) -> None:
        late = {**copy.deepcopy(PO), "day": "2026-12-11"}
        self.assertEqual(["Trust: PO-000001 was made after the invoice date, so it may be copied from the bill"], self.differences(form(), books([late], [GR])))
        alone = ac_doc("2", "GR-000001", [ac_line("21")], supplier_reference="70001")
        self.assertEqual(["Trust: GR-000001 has no purchase order, so nothing was compared with an order"], self.differences(form(), books([], [alone])))
        scan = form(read_from="picture", problems=["scan"], problem_details=[{"code": "scan", "field": "pages", "line": None}, {"code": "not_read", "field": "due_date", "line": None},
                                                                            {"code": "line_sum_off", "field": "amount", "line": 1}, {"code": "line_sum_off", "field": "amount", "line": 3}])
        self.assertEqual(["Trust: the bill is a scan: check every line by eye", "Trust: due date: printed, but could not be read", "Trust: line 1, line 3: does not add up"],
                         self.differences(scan, books([PO], [GR])))
        off = lambda field: {"problems": ["total_off"], "problem_details": [{"code": "total_off", "field": field, "line": None}]}
        self.assertEqual(["Trust: the bill has no total that could be read"], self.differences(form(total="", **off("total")), books([PO], [GR])))
        self.assertEqual(["Trust: sheet row 12: a total there does not fit the lines above it", "Trust: 2 item rows of the Excel file have no quantity and were left out"],
                         self.differences(excel(rows_without_quantity=2, supplier_name="Alpha Outdoor", **off("sheet row 12")), books([PO], [GR])))
        elsewhere = {**copy.deepcopy(PI), "supplier_code": "400-X009"}
        elsewhere["lines"][0]["sources"] = []
        self.assertEqual(["Trust: the same invoice number and total is keyed under another supplier code: PI-000001 (400-X009)"], self.differences(form(), books([PO], [GR], [elsewhere])))

    def test_copies_that_do_not_say_the_same(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.xlsx", excel())
        world.file("INV 70001.pdf", form(charges=[FREIGHT]))
        world.file("INV 70001 old.pdf", form(lines=[bill_line(qty=9)]))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        row = world.row()
        self.assertEqual("90.00", row["total"], "the Excel file prints no total, its PDF twin does")
        self.assertEqual("40.00", row["freight"])
        self.assertIn("the copies of this bill are not the same: INV 70001.xlsx has goods of USD 50, INV 70001 old.pdf has USD 45", row["differences"])
        world.file("INV 70001 copy.pdf", form())
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        self.assertIn("different totals", world.row()["differences"])

    def test_copies_with_different_dates(self) -> None:
        # A number that comes again within weeks, with the same amounts: only the date says that it may be another bill.
        for keyed in (False, True):
            with self.subTest(keyed=keyed):
                world = World(ac=books([PO], [GR], [PI] if keyed else []))
                old = world.file("INV 70001.pdf", form())
                self.assertEqual("", self.both(world)["differences"])
                world.file("INV 70001.xlsx", excel(invoice_date=""))
                self.assertEqual("", self.both(world)["differences"], "a copy without a date says nothing")
                world.file("INV 70001 b.pdf", form(invoice_date="2026-12-15"))
                for _ in range(2):
                    row = self.both(world)
                    self.assertEqual(("CHECK", 1), (row["status"], row["difference_count"]))
                    found = re.search(r"the copies of this bill have different dates: (.+) 2026-12-1(\d), (.+) 2026-12-1(\d)$", row["differences"])
                    self.assertEqual({("INV 70001.pdf", "0"), ("INV 70001 b.pdf", "5")}, {found.group(1, 2), found.group(3, 4)})
                world.approve()
                self.assertEqual("IN AUTOCOUNT" if keyed else "APPROVED", self.both(world)["status"])
                # The first file was the wrong one and is deleted.
                world.gone(old["id"])
                self.assertEqual("", self.both(world)["differences"])

    def test_copies_that_differ_are_told_when_the_bill_is_not_compared(self) -> None:
        # A credit note is keyed by hand, and a bill without a supplier waits for one. Nothing else in the row would say it.
        for what, more, status in (("credit note", {"document_type": "credit_note"}, "BY HAND"), ("no supplier", {"supplier_name": "Foo Ltd"}, "NO SUPPLIER"), ("no receipt", {}, "CANNOT MATCH")):
            for words, second in (("different dates", {"invoice_date": "2026-12-15"}), ("not the same", {"lines": [bill_line(qty=7)]}), ("different totals", {"total": "55"})):
                with self.subTest(what, words=words):
                    world = World(ac=books())
                    world.file("first.pdf", form(**more), INBOX)
                    self.assertEqual((status, ""), tuple(self.both(world)[k] for k in ("status", "differences")))
                    world.file("second.pdf", form(**{**more, **second}), INBOX)
                    row = self.both(world)
                    self.assertEqual((status, 1), (row["status"], row["difference_count"]))
                    self.assertIn(words, row["differences"])

    def test_a_bill_of_two_hundred_lines(self) -> None:
        items = [["N-%03d" % i, "XX_Q%04d_THING" % i, "", "A"] for i in range(200)]
        lines = [bill_line("Q%04d" % i, 2, "5.00") for i in range(200)]
        gr = ac_doc("2", "GR-000001", [ac_line("2%03d" % i, "N-%03d" % i, 1, "4.00") for i in range(200)], supplier_reference="70001")
        row = self.compared(form(lines=lines), books([], [gr]), items=items).row()
        self.assertEqual(("CHECK", 402), (row["status"], row["difference_count"]))
        for i in range(200):
            self.assertIn("Q%04d: billed 2, received 1" % i, row["differences"])

    def test_a_list_too_long_for_a_cell_cannot_be_approved(self) -> None:
        items = [["N-%03d" % i, "XX_Q%04d_THING" % i, "", "A"] for i in range(900)]
        gr = ac_doc("2", "GR-000001", [ac_line("2%03d" % i, "N-%03d" % i, 1, "4.00") for i in range(900)], supplier_reference="70001")
        world = World(ac=books([], [gr]), items=items)
        world.file("INV 70001.pdf", form(lines=[bill_line("Q%04d" % i, 2, "5.00", description="", unit="") for i in range(600)]))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        row = world.row()
        self.assertLess(len(row["differences"]), 50000)
        self.assertIn("longer than a cell", row["differences"])
        self.assertEqual("", row["check_id"])
        world.fill(approve=True, approved_check="")
        self.quiet(world.run("check"))
        self.assertEqual("CHECK", world.row()["status"])


class MatchTests(Case):
    """Which receipt belongs to the bill. Nothing is guessed."""

    def receipt(self, key, number, **more) -> dict:
        return ac_doc(key, number, more.pop("lines", None) or [ac_line(key + "1")], **more)

    def status(self, forms, ac, **more) -> tuple:
        row = self.compared(forms, ac, **more).row()
        return row["status"], row["result"], row["receipts"]

    def test_no_receipt(self) -> None:
        status, result, _ = self.status(form(), books())
        self.assertEqual(("CANNOT MATCH", "No goods receipt in AutoCount fits this bill yet. Type the right receipt numbers in use_receipts."), (status, result))
        other = self.receipt("2", "GR-000001", supplier_code="400-B001", supplier_reference="70001")
        self.assertEqual("CANNOT MATCH", self.status(form(), books([], [other]))[0], "another supplier's receipt never counts")

    def test_two_possible_receipts(self) -> None:
        two = [self.receipt("2", "GR-000001"), self.receipt("3", "GR-000002", lines=[ac_line("31", qty=9)])]
        status, result, receipts = self.status(form(), books([], two))
        self.assertEqual(("CANNOT MATCH", ""), (status, receipts))
        self.assertIn("More than one goods receipt could belong to this bill: GR-000001, GR-000002.", result)
        for reference in ("supplier_reference", "reference"):
            twins = [{**r, reference: "SC-55501"} for r in two]
            status, result, _ = self.status(form(references=[{"label": "SC", "value": "SC 55501"}]), books([], twins))
            self.assertEqual("CANNOT MATCH", status)
            self.assertIn("fits the number SC55501: GR-000001, GR-000002", result)

    def test_only_one_receipt_has_the_items(self) -> None:
        ac = books([], [self.receipt("2", "GR-000001"), self.receipt("3", "GR-000002", lines=[ac_line("31", "GAM-1")])])
        self.assertEqual(("CHECK", "GR-000001"), self.status(form(), ac)[::2])
        small = form(lines=[bill_line(), bill_line("AB200", colour="Black"), bill_line("G900", colour="Red", size="S")])
        self.assertIn("Only a small part of this bill is on GR-000001", self.status(small, books([], [self.receipt("2", "GR-000001")]))[1])

    def test_a_billed_receipt_is_not_offered_again(self) -> None:
        old = ac_doc("9", "PI-000009", [ac_line("91", sources=[("GR", "2", "21", 10)])], supplier_reference="60000")
        two = [self.receipt("2", "GR-000001"), self.receipt("3", "GR-000002")]
        self.assertEqual("GR-000002", self.status(form(), books([], two, [old]))[2])
        # Named on the bill, but another invoice has its units: said, not hidden.
        row = self.compared(form(), books([PO], [GR], [old])).row()
        self.assertIn("AB100: billed 10, received 0, ordered 0: 10 billed but not received, 10 more than ordered; other units are billed on PI-000009", row["differences"])
        self.assertIn("part of GR-000001 is billed on another invoice", row["differences"])

    def test_the_numbers_printed_on_the_bill(self) -> None:
        by_order = form(references=[{"label": "Your order", "value": "PO-000001"}])
        by_ref = form(references=[{"label": "SC#", "value": "SC55501"}])
        by_line = form(lines=[bill_line(order_ref="SC-55501")])
        ac = books([PO, ac_doc("5", "PO-000005", [ac_line("51")], reference="XB-PO:000001")],
                   [{**GR, "supplier_reference": "DO 1"}, self.receipt("4", "GR-000004")])
        for bill in (by_order, by_ref, by_line):
            self.assertEqual(("CHECK", "GR-000001"), self.status(bill, ac)[::2])
        # Two orders carry the number: nobody can say which one.
        twin = {**ac_doc("6", "PO-000006", [ac_line("61")]), "reference": "SC-55501"}
        self.assertIn("more than one order: PO-000001, PO-000006", self.status(by_ref, books([PO, twin], []))[1])

    def test_one_bill_for_two_deliveries(self) -> None:
        orders = [PO, ac_doc("5", "PO-000005", [ac_line("51", "ALP-200", 2, "8.00")], day="2026-11-01", description="Confirmation SC-55502 spring")]
        receipts = [{**GR, "supplier_reference": ""}, ac_doc("6", "GR-000006", [ac_line("61", "ALP-200", 2, "8.00", sources=[("PO", "5", "51", 2)])])]
        bill = form(lines=[bill_line(order_ref="SC-55501"), bill_line("AB200", 2, "8.00", colour="Black", order_ref="SC-55502")])
        row = self.compared(bill, books(orders, receipts)).row()
        self.assertEqual(("The bill agrees with GR-000001, GR-000006", "PO-000001, PO-000005"), (row["result"], row["orders"]))

    def test_waiting_for_the_goods(self) -> None:
        world = World(ac=books([PO]))
        world.file("INV 70001.pdf", form(references=[{"label": "PO", "value": "PO-000001"}]))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        row = world.row()
        self.assertEqual(("WAITING FOR GOODS", "Nothing is received yet on PO-000001.", "PO-000001", ""), tuple(row[k] for k in ("status", "result", "orders", "check_id")))
        world.approve()
        self.quiet(world.run("check"))
        self.assertEqual("WAITING FOR GOODS", world.row()["status"])
        self.assertIn("nothing to approve yet", world.row()["note"])
        world.books(books([PO], [GR]))
        self.quiet(world.run("check"))
        self.assertEqual(("CHECK", "GR-000001"), (world.row()["status"], world.row()["receipts"]), "the old tick counts for nothing")

    def test_a_person_types_the_receipts(self) -> None:
        ac = books([], [self.receipt("2", "GR-000001", lines=[ac_line("21", qty=6)]), self.receipt("3", "GR-000002", lines=[ac_line("31", qty=4)]), self.receipt("4", "GR-000003")])
        self.assertEqual(("CHECK", "GR-000001, GR-000002"), self.status(form(), ac, fill={"use_receipts": "gr-000001, GR-000002"})[::2])
        status, result, _ = self.status(form(), ac, fill={"use_receipts": "GR-000077"})
        self.assertEqual(("CANNOT MATCH", True), (status, "No goods receipt GR-000077 of this supplier" in result))

    def test_receipt_numbers_typed_with_a_space(self) -> None:
        ac = books([], [self.receipt("2", "GR-000001", lines=[ac_line("21", qty=6)]), self.receipt("3", "GR-000002", lines=[ac_line("31", qty=4)]), self.receipt("4", "GR-000003")])
        for typed in ("gr 000001, gr 000002", "GR 000001 GR 000002", "GR-000001 gr 000002", "GR- 000001; GR 000 002", "GR 000001\nGR 000002"):
            with self.subTest(typed):
                self.assertEqual(("CHECK", "GR-000001, GR-000002"), self.status(form(), ac, fill={"use_receipts": typed})[::2])
        self.assertIn("No goods receipt GR 000077 of this supplier", self.status(form(), ac, fill={"use_receipts": "GR 000001 GR 000077"})[1])

    def test_receipt_numbers_typed_on_two_lines(self) -> None:
        # Numbers with blanks of their own: each line is one number.
        two = [ac_doc(str(i), "GR 2026 00%d" % i, [ac_line("%d1" % i, qty=5)]) for i in (2, 3)]
        row = self.compared(form(), books([], two), fill={"use_receipts": "GR 2026 002\nGR 2026 003"}).row()
        self.assertEqual("GR 2026 002, GR 2026 003", row["receipts"])

    def test_typed_receipts_need_no_number_on_the_bill(self) -> None:
        loose = books([PO], [{**GR, "supplier_reference": ""}])
        self.assertEqual("", self.compared(form(), loose, fill={"use_receipts": "GR-000001"}).row()["differences"])
        self.assertIn("only the items fit", self.compared(form(), loose).row()["differences"])

    def test_the_bill_of_a_second_delivery(self) -> None:
        # Staff noted the order number on the first receipt only, and that one is billed already.
        po = ac_doc("1", "PO-000001", [ac_line("11", qty=30)], day="2026-11-01", reference="SC-55501")
        first = ac_doc("2", "GR-000001", [ac_line("21", sources=[("PO", "1", "11", 10)])], supplier_reference="SC-55501")
        paid = ac_doc("3", "PI-000001", [ac_line("31", sources=[("GR", "2", "21", 10)])], supplier_reference="69999")
        second, third = (ac_doc(k, "GR-00000" + k, [ac_line(k + "1", sources=[("PO", "1", "11", 10)])]) for k in ("4", "5"))
        bill = form(references=[{"label": "SC", "value": "SC-55501"}])
        row = self.compared(bill, books([po], [first, second], [paid])).row()
        self.assertEqual(("GR-000004", "- Units: AB100: billed 10, received 10, ordered 20: 10 ordered but not received yet\n- Trust: SC-55501 also stands on GR-000001, "
                          "which is already billed on PI-000001: check that this is not the same bill again"), (row["receipts"], row["differences"]))
        self.assertIn("More than one goods receipt fits the number SC55501: GR-000004, GR-000005", self.status(bill, books([po], [first, second, third], [paid]))[1])
        # The bill's own number stands on the billed receipt: that is its receipt, and the row says who has the units.
        first = {**first, "supplier_reference": "70001", "reference": "SC-55501"}
        row = self.compared(bill, books([po], [first, second], [paid])).row()
        self.assertEqual("GR-000001", row["receipts"])
        self.assertIn("other units are billed on PI-000001", row["differences"])
        # Nothing else came on the order, or no order carries the number: the billed receipt is shown, as before.
        for order, number, receipt in ((po, "70001", {**first, "supplier_reference": ""}), ({**po, "reference": ""}, "70002", first)):
            row = self.compared({**bill, "invoice_no": number}, books([order], [receipt], [paid])).row(number)
            self.assertEqual("GR-000001", row["receipts"])
            self.assertIn("other units are billed on PI-000001", row["differences"])

    def test_a_number_that_also_stands_on_a_billed_receipt(self) -> None:
        # The bill of the first delivery comes again under a new number, and prints only the order's number.
        po = ac_doc("1", "PO-000001", [ac_line("11", qty=20)], day="2026-11-01", reference="SC-55501")
        first = ac_doc("2", "GR-000001", [ac_line("21", sources=[("PO", "1", "11", 10)])], supplier_reference="SC-55501")
        paid = ac_doc("3", "PI-000001", [ac_line("31", sources=[("GR", "2", "21", 10)])], supplier_reference="69999")
        second = ac_doc("4", "GR-000004", [ac_line("41", sources=[("PO", "1", "11", 10)])])
        bill = form(references=[{"label": "SC", "value": "SC-55501"}])
        told = "Trust: SC-55501 also stands on GR-000001, which is already billed on PI-000001: check that this is not the same bill again"
        for receipts, more in (([first, second], {}), ([first, {**second, "reference": "SC 55501"}], {}), ([first, second], {"fill": {"use_receipts": "GR-000004"}})):
            row = self.compared(bill, books([po], receipts, [paid]), **more).row()
            self.assertEqual(("GR-000004", "- " + told), (row["receipts"], row["differences"]))
        # Not told: a receipt with units left, another supplier's, one without the number, and the bill's own receipt.
        part = ac_doc("3", "PI-000001", [ac_line("31", qty=4, sources=[("GR", "2", "21", 4)])], supplier_reference="69999")
        for receipts, invoice in (([first, second], part), ([{**first, "supplier_code": "400-B001"}, second], paid), ([{**first, "supplier_reference": ""}, second], paid)):
            self.assertNotIn("already billed", self.compared(bill, books([po], receipts, [invoice]), fill={"use_receipts": "GR-000004"}).row()["differences"])
        self.assertNotIn("already billed", self.compared(bill, books([po], [first], [paid])).row()["differences"])
        # Many such receipts: the newest five are named, the others counted.
        many = [ac_doc(str(i), "GR-0000%d" % i, [ac_line("%d1" % i)], supplier_reference="SC-55501") for i in range(20, 27)]
        bills = [ac_doc(str(i + 20), "PI-0000%d" % i, [ac_line("%d2" % i, sources=[("GR", str(i), "%d1" % i, 10)])], supplier_reference="6%d" % i) for i in range(20, 27)]
        lines = self.differences(bill, books([po], [*many, second], bills))
        self.assertEqual((["GR-0000%d" % i for i in range(26, 21, -1)], "Trust: 2 more receipts that are billed already carry a number of this bill"),
                         ([x.split("stands on ")[1][:9] for x in lines[1:6]], lines[6]))
        # Keying the bill changes nothing in what was approved.
        world = self.compared(bill, books([po], [first, second], [paid]))
        seen = world.approve()
        own = ac_doc("5", "PI-000002", [ac_line("51", sources=[("GR", "4", "41", 10)])], supplier_reference="70001")
        world.books(books([po], [first, second], [paid, own]))
        self.quiet(world.run("check"))
        self.assertEqual(("IN AUTOCOUNT", seen), (world.row()["status"], world.row()["check_id"]))

    def test_a_finished_bill_does_not_care_for_the_receipts_billed_after_it(self) -> None:
        # The first delivery is billed and done without any difference. Later the second one, with the same number, is billed too.
        po = ac_doc("1", "PO-000001", [ac_line("11", qty=20)], day="2026-11-01")
        one, two = (ac_doc(k, "GR-00000" + k, [ac_line(k + "1", sources=[("PO", "1", "11", 10)])], supplier_reference=ref) for k, ref in (("2", "70001 SC-55501"), ("4", "SC-55501")))
        keyed = lambda key, gr, ref: ac_doc(key, "PI-00000" + key, [ac_line(key + "1", sources=[("GR", gr, gr + "1", 10)])], supplier_reference=ref)
        bill = form(references=[{"label": "SC", "value": "SC-55501"}])
        world = self.compared(bill, books([po], [one, two], [keyed("8", "2", "70001")]), fill={"use_receipts": "GR-000002"})
        before = world.row()
        self.assertEqual("IN AUTOCOUNT", before["status"], before)
        world.books(books([po], [one, two], [keyed("8", "2", "70001"), keyed("10", "4", "70002")]))
        self.quiet(world.run("check"))
        self.assertEqual(before, world.row())
        # Billed before this one, it is told.
        world.books(books([po], [one, two], [keyed("8", "2", "70001"), keyed("7", "4", "70002")]))
        self.quiet(world.run("check"))
        self.assertIn("SC-55501 also stands on GR-000004, which is already billed on PI-000007", world.row()["differences"])

    def test_a_tick_counts_when_another_bill_was_keyed_before_the_own_one(self) -> None:
        # The other bill takes the rest of the receipt and all of one that carries a number of this bill.
        one = ac_doc("2", "GR-000002", [ac_line("21", qty=20)], supplier_reference="70001")
        two = ac_doc("4", "GR-000004", [ac_line("41")], supplier_reference="SC-55501")
        other = ac_doc("7", "PI-000007", [ac_line("71", sources=[("GR", "2", "21", 10)]), ac_line("72", sources=[("GR", "4", "41", 10)])], supplier_reference="70002")
        own = ac_doc("8", "PI-000008", [ac_line("81", sources=[("GR", "2", "21", 10)])], supplier_reference="70001")
        world = self.compared(form(references=[{"label": "SC", "value": "SC-55501"}]), books([], [one, two]), fill={"use_receipts": "GR-000002"})
        self.assertNotIn("already billed", world.row()["differences"])
        world.approve()
        world.books(books([], [one, two], [other, own]))
        self.quiet(world.run("check"))
        self.assertEqual("IN AUTOCOUNT", world.row()["status"], world.row())

    def test_a_receipt_without_units_is_not_called_billed(self) -> None:
        empty = ac_doc("4", "GR-000004", [ac_line("41", qty=0)], supplier_reference="SC-55501")
        row = self.compared(form(references=[{"label": "SC", "value": "SC-55501"}]), books([PO], [GR, empty]), fill={"use_receipts": "GR-000001"}).row()
        self.assertEqual(("GR-000001", False), (row["receipts"], "already billed" in row["differences"]))

    def test_part_deliveries_of_one_order(self) -> None:
        po = ac_doc("1", "PO-000001", [ac_line("11", qty=16)], day="2026-11-01")
        first = ac_doc("8", "GR-000008", [ac_line("81", qty=6, sources=[("PO", "1", "11", 6)])], supplier_reference="60000")
        paid = ac_doc("9", "PI-000009", [ac_line("91", qty=6, sources=[("GR", "8", "81", 6)])], supplier_reference="60000")
        self.assertEqual(("CHECK", "The bill agrees with GR-000001", "GR-000001"), self.status(form(), books([po], [first, GR], [paid])))

    def test_a_receipt_billed_in_two_parts(self) -> None:
        gr = ac_doc("2", "GR-000001", [ac_line("21", qty=16, sources=[("PO", "1", "11", 16)])], supplier_reference="70001")
        po = ac_doc("1", "PO-000001", [ac_line("11", qty=16)], day="2026-11-01")
        other = ac_doc("9", "PI-000009", [ac_line("91", qty=6, sources=[("GR", "2", "21", 6)])], supplier_reference="60000")
        self.assertEqual(["Money: part of GR-000001 is billed on another invoice, so the totals are not compared"], self.differences(form(), books([po], [gr], [other])))


class SharedReceiptTests(Case):
    """Open bills that together ask for more than a receipt has."""

    BOTH = "Units: AB100: the open bills 70001, 70009 together bill 20, GR-000001 has 10 left"

    def bills(self, ac, *bills, **more) -> World:
        world = World(ac=ac, **more)
        for bill in bills:
            world.file("INV %s.pdf" % bill["invoice_no"], bill)
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        return world

    def lines(self, world, number="70001") -> list[str]:
        return [x[2:] for x in world.row(number)["differences"].split("\n") if x]

    def test_the_same_goods_under_two_invoice_numbers(self) -> None:
        loose = {**GR, "supplier_reference": ""}
        world = self.bills(books([PO], [loose]), form())
        seen = world.approve()
        self.quiet(world.run("check"))
        self.assertEqual("APPROVED", world.row()["status"])
        world.file("INV 70009.pdf", form("70009"))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        for number in ("70001", "70009"):
            self.assertIn(self.BOTH, self.lines(world, number))
            self.assertEqual("CHECK", world.row(number)["status"], "the earlier tick was for a bill that stood alone")
        self.assertNotEqual(seen, world.row()["check_id"])
        # A third one: all three are named in all three.
        world.file("INV 70005.pdf", form("70005", lines=[bill_line(qty=3)]))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        for number in ("70001", "70005", "70009"):
            self.assertIn("Units: AB100: the open bills 70001, 70005, 70009 together bill 23, GR-000001 has 10 left", self.lines(world, number))
        # Set aside, a bill asks for nothing.
        for number in ("70005", "70009"):
            world.fill(number, set_aside=True)
        self.quiet(world.run("check"))
        self.assertEqual(("APPROVED", seen), (world.row()["status"], world.row()["check_id"]))

    def test_a_delivery_that_is_not_here_yet(self) -> None:
        second = ac_doc("5", "PO-000002", [ac_line("51")], day="2026-11-20")
        world = self.bills(books([PO, second], [GR]), form(), form("70002", references=[{"label": "Your order", "value": "ZX-99887"}]))
        self.assertEqual(["Units: AB100: the open bills 70001, 70002 together bill 20, GR-000001 has 10 left",
                          "Trust: no number on the bill names GR-000001, only the items fit; GR-000001 carries the number 70001",
                          "Trust: ZX-99887 is printed on the bill, but on no order or receipt of this supplier in AutoCount's file"], self.lines(world, "70002"))
        self.assertEqual(["Units: AB100: the open bills 70001, 70002 together bill 20, GR-000001 has 10 left"], self.lines(world))

    def test_part_bills_that_fit_together(self) -> None:
        part = lambda number, qty: form(number, lines=[bill_line(qty=qty)])
        world = self.bills(books([PO], [{**GR, "supplier_reference": ""}]), part("70001", 6), part("70009", 4))
        for number in ("70001", "70009"):
            self.assertFalse([x for x in self.lines(world, number) if "together" in x])
        world.file("INV 70010.pdf", part("70010", 1))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        self.assertIn("Units: AB100: the open bills 70001, 70009, 70010 together bill 11, GR-000001 has 10 left", self.lines(world))

    def test_a_bill_that_is_already_keyed_does_not_count_twice(self) -> None:
        gr = ac_doc("2", "GR-000001", [ac_line("21", qty=16)])
        pi = ac_doc("3", "PI-000001", [ac_line("31", sources=[("GR", "2", "21", 10)])], supplier_reference="70001")
        world = self.bills(books([], [gr], [pi]), form(), form("70009", lines=[bill_line(qty=6)]))
        for number in ("70001", "70009"):
            self.assertFalse([x for x in self.lines(world, number) if "together" in x], number)
        # Keyed, but not made from the receipt: AutoCount still shows its goods as not billed, so it counts.
        loose = {**copy.deepcopy(pi), "lines": [ac_line("31")]}
        world = self.bills(books([PO], [{**GR, "supplier_reference": ""}], [loose]), form(), form("70009"))
        self.assertIn(self.BOTH, self.lines(world, "70009"))

    def test_an_amended_bill_is_one_bill(self) -> None:
        world = self.bills(books([PO], [GR]), form())
        world.file("INV 70001 amended.pdf", form(lines=[bill_line(qty=9)]))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        self.assertEqual(1, len(world.rows()))
        self.assertFalse([x for x in self.lines(world) if "together" in x])
        # One invoice in two rows (read while its supplier was not in the table) is still one bill, and both rows say it.
        world = World([supplier(printed="Other", folder="")], ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form(), INBOX)
        world.file("INV 70001 amended.pdf", form(invoice_date="2026-12-12", supplier_name="Alpha Outdoor"), INBOX)
        self.quiet(world.run("drafts"))
        world.data["sheet"]["Stock suppliers"][1] = supplier()
        self.quiet(world.run("check"))
        self.assertEqual(2, len(world.rows()))
        for row in world.rows():
            self.assertIn("Trust: this invoice stands in 2 rows of this tab: keep one and set the other aside", row["differences"])
            self.assertNotIn("together", row["differences"])
        # Beside a second bill it counts once: 10 are here, 6 and 4 are billed.
        world = World([supplier(printed="Other", folder="")], ac=books([PO], [{**GR, "supplier_reference": ""}]))
        six = [bill_line(qty=6)]
        world.file("INV 70001.pdf", form(lines=six), INBOX)
        world.file("INV 70001 amended.pdf", form(lines=six, invoice_date="2026-12-12", supplier_name="Alpha Outdoor"), INBOX)
        world.file("INV 70009.pdf", form("70009", lines=[bill_line(qty=4)]), INBOX)
        self.quiet(world.run("drafts"))
        world.data["sheet"]["Stock suppliers"][1] = supplier()
        self.quiet(world.run("check"))
        self.assertEqual(3, len(world.rows()))
        for row in world.rows():
            self.assertNotIn("together", row["differences"])

    def test_two_receipts_shared_in_part(self) -> None:
        # 70001 and 70009 both ask for GR-000001; 70003 names both receipts and has room on the second.
        two = [{**GR, "supplier_reference": ""}, ac_doc("4", "GR-000002", [ac_line("41", qty=100)])]
        world = World(ac=books([PO], two))
        for number, qty, typed in (("70001", 10, "GR-000001"), ("70009", 10, "GR-000001"), ("70003", 5, "GR-000001 GR-000002")):
            world.file("INV %s.pdf" % number, form(number, lines=[bill_line(qty=qty)]))
        self.quiet(world.run("drafts"))
        for number, typed in (("70001", "GR-000001"), ("70009", "GR-000001"), ("70003", "GR-000001 GR-000002")):
            world.fill(number, use_receipts=typed)
        self.quiet(world.run("check"))
        self.assertIn(self.BOTH, self.lines(world))
        self.assertIn(self.BOTH, self.lines(world, "70009"))
        self.assertFalse([x for x in self.lines(world, "70003") if "together" in x])

    def test_three_bills_in_a_ring(self) -> None:
        # Each two fit on what they share. All three do not.
        three = [ac_doc(str(k), "GR-00000%d" % k, [ac_line("%d1" % k, qty=100 if k == 4 else 5)]) for k in (1, 2, 3, 4)]
        def ring(qty):
            world = World(ac=books([], three))
            typed = {"70001": "GR-000001 GR-000002", "70002": "GR-000002 GR-000003", "70003": "GR-000001 GR-000003", "70004": "GR-000003 GR-000004"}  # the last has room
            for number in typed:
                world.file("INV %s.pdf" % number, form(number, lines=[bill_line(qty=qty)]))
            self.quiet(world.run("drafts"))
            for number, receipts in typed.items():
                world.fill(number, use_receipts=receipts)
            self.quiet(world.run("check"))
            self.assertEqual([], [x for x in self.lines(world, "70004") if "together" in x])
            return world
        for number in ("70001", "70002", "70003"):
            self.assertEqual(["Units: AB100: the open bills 70001, 70002, 70003 together bill 18, GR-000001, GR-000002, GR-000003 have 15 left"],
                             [x for x in self.lines(ring(6), number) if "together" in x])
            self.assertEqual([], [x for x in self.lines(ring(5), number) if "together" in x])

    def test_sorting_the_tab_changes_no_check_id(self) -> None:
        gr = {**GR, "supplier_reference": "", "lines": [*GR["lines"], ac_line("22", "ALP-200", 5, "8.00")]}
        two = [bill_line("AB200", 5, "8.00", colour="BLACK"), bill_line()]
        world = self.bills(books([PO], [gr]), form(lines=two), form("70009", lines=two[::-1]), form("70005"))
        self.assertEqual(2, len([x for x in self.lines(world) if "together" in x]))
        # Two bills that cannot be compared are named in every row that shares their receipt.
        for number in ("70011", "70012"):
            world.file("INV %s.pdf" % number, form(number))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        for number in ("70011", "70012"):
            world.fill(number, invoice_no="X" + number)
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        before = {r["row_id"]: r["check_id"] for r in world.rows()}
        self.assertTrue(all(before.values()))
        sheet = world.data["sheet"]["Stock bills"]
        sheet[1:] = sheet[:0:-1]
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        self.assertEqual(before, {r["row_id"]: r["check_id"] for r in world.rows()})

    def test_two_freight_lines_are_enough_for_two_bills(self) -> None:
        gr = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", "FREIGHT", 1, "40.00"), ac_line("23", "FREIGHT", 1, "40.00")])
        part = lambda number, qty: form(number, lines=[bill_line(qty=qty)], charges=[FREIGHT])
        world = self.bills(books([PO], [gr]), part("70001", 6), part("70009", 4))
        self.assertFalse([x for x in self.lines(world) if "freight" in x])

    def test_which_unknown_numbers_are_told(self) -> None:
        refs = lambda *pairs: [{"label": label, "value": value} for label, value in pairs]
        # The receipt was found by a number: only a number that should be our own order is told.
        found = self.differences(form(references=refs(("SC No", "SC-445566"), ("Your order", "PO-000009"))), books([PO], [GR]))
        self.assertEqual(["Trust: PO-000009 is printed on the bill, but on no order or receipt of this supplier in AutoCount's file"], found)
        found = self.differences(form(lines=[bill_line(order_ref="PO-000008")]), books([PO], [GR]))
        self.assertEqual(["Trust: PO-000008 is printed on the bill, but on no order or receipt of this supplier in AutoCount's file"], found)
        self.assertEqual([], self.differences(form(references=refs(("PO", "PO-000001"), ("SC No", "SC-445566"))), books([PO], [{**GR, "supplier_reference": ""}])))

    def test_one_freight_line_for_two_part_bills(self) -> None:
        gr = ac_doc("2", "GR-000001", [*GR["lines"], ac_line("22", "FREIGHT", 1, "40.00")])
        part = lambda number, qty: form(number, lines=[bill_line(qty=qty)], charges=[FREIGHT])
        world = self.bills(books([PO], [gr]), part("70001", 6), part("70009", 4))
        for number in ("70001", "70009"):
            self.assertIn("Money: freight of 40.00: the open bills 70001, 70009 all bill the same line of GR-000001", self.lines(world, number))
        # Once the first is keyed with its freight, the second has no freight line left.
        pi = ac_doc("3", "PI-000001", [ac_line("31", qty=6, sources=[("GR", "2", "21", 6)]), ac_line("32", "FREIGHT", 1, "40.00", sources=[("GR", "2", "22", 1)])], supplier_reference="70001")
        world.books(books([PO], [gr], [pi]))
        self.quiet(world.run("check"))
        self.assertIn("Money: freight of 40.00 is on the bill, not on GR-000001", self.lines(world, "70009"))

    def test_units_nobody_knows(self) -> None:
        gr = copy.deepcopy({**GR, "supplier_reference": ""})
        gr["lines"][0].update(free_quantity="", billed="0", billed_free="0")
        world = self.bills(books([PO], [gr]), form(), form("70009"))
        self.assertIn("Units: AB100: the open bills 70001, 70009 all bill from GR-000001, and not all units are known", self.lines(world))

    def test_a_bill_that_could_not_be_compared_is_named(self) -> None:
        world = self.bills(books([PO], [{**GR, "supplier_reference": ""}]), form(), form("70009"))
        world.fill("70009", invoice_no="7ooo9")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        self.assertIn("Trust: 7ooo9 also uses GR-000001 and could not be compared this time", self.lines(world))

    def test_a_blocked_bill_of_another_supplier_is_not_named(self) -> None:
        world = World([supplier(), supplier("Beta", "400-B001", folder=BETA_DIR, printed="Beta GmbH")], ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        world.file("INV 70009.pdf", form("70009", supplier_name="Beta GmbH"), BETA_DIR)
        self.hour(world)
        world.fill("70009", invoice_no="7ooo9", receipts="GR-000001")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        self.assertEqual([], self.lines(world))

    def test_a_doubled_row_is_named_by_its_neighbour(self) -> None:
        world = self.bills(books([PO], [{**GR, "supplier_reference": ""}]), form(), form("70009"))
        sheet = world.data["sheet"]["Stock bills"]
        sheet.append(list(next(r for r in sheet[1:] if r[COLUMNS.index("invoice_no")] == "70009")))
        self.alerted(world.run("check"), "SB_ROW_ID_TWICE")
        self.assertIn("Trust: 70009 also uses GR-000001 and could not be compared this time", self.lines(world))
        # Set aside, the doubled rows ask for nothing.
        world.fill("70009", set_aside=True)
        self.alerted(world.run("check"), "SB_ROW_ID_TWICE")
        self.assertFalse([x for x in self.lines(world) if "70009" in x])

    def test_a_keyed_bill_asks_for_nothing_more(self) -> None:
        # 70001 is keyed with its 10 units and its freight. The two others want 9 of the 6 units and one freight line too many.
        gr = ac_doc("2", "GR-000001", [ac_line("21", qty=16), ac_line("22", "FREIGHT", 1, "40.00"), ac_line("23", "FREIGHT", 1, "40.00")])
        pi = ac_doc("3", "PI-000001", [ac_line("31", sources=[("GR", "2", "21", 10)]), ac_line("32", "FREIGHT", 1, "40.00", sources=[("GR", "2", "22", 1)])], supplier_reference="70001")
        part = lambda number, qty: form(number, lines=[bill_line(qty=qty)], charges=[FREIGHT])
        world = self.bills(books([], [gr], [pi]), part("70001", 10), part("70009", 6), part("70010", 3))
        self.assertFalse([x for x in self.lines(world) if "open bills" in x])
        for number in ("70009", "70010"):
            self.assertEqual(["Units: AB100: the open bills 70009, 70010 together bill 9, GR-000001 has 6 left",
                              "Money: freight of 40.00: the open bills 70009, 70010 all bill the same line of GR-000001"], [x for x in self.lines(world, number) if "open bills" in x])

    def test_a_bill_keyed_in_part_still_asks_for_the_rest(self) -> None:
        # 6 of its 10 units are keyed, 4 are left, and another bill wants the same 4.
        pi = ac_doc("3", "PI-000001", [ac_line("31", qty=6, sources=[("GR", "2", "21", 6)])], supplier_reference="70001")
        world = self.bills(books([PO], [{**GR, "supplier_reference": ""}], [pi]), form(), form("70009", lines=[bill_line(qty=4)]))
        for number in ("70001", "70009"):
            self.assertIn("Units: AB100: the open bills 70001, 70009 together bill 8, GR-000001 has 4 left", self.lines(world, number))

    def test_of_two_rows_of_one_invoice_the_larger_counts(self) -> None:
        for first, second in ((3, 7), (7, 3)):
            world = World([supplier(printed="Other", folder="")], ac=books([PO], [{**GR, "supplier_reference": ""}]))
            world.file("INV 70001.pdf", form(lines=[bill_line(qty=first)]), INBOX)
            world.file("INV 70001 amended.pdf", form(lines=[bill_line(qty=second)], invoice_date="2026-12-12", supplier_name="Alpha Outdoor"), INBOX)
            world.file("INV 70009.pdf", form("70009", lines=[bill_line(qty=4)]), INBOX)
            self.quiet(world.run("drafts"))
            world.data["sheet"]["Stock suppliers"][1] = supplier()
            self.quiet(world.run("check"))
            self.assertIn("Units: AB100: the open bills 70001, 70009 together bill 11, GR-000001 has 10 left", self.lines(world, "70009"))

    def test_a_long_chain_of_bills_is_also_looked_at_as_a_whole(self) -> None:
        # 40 bills, each on two receipts next to each other. Any 33 in a row fit; all 40 bill 4,120 of 4,100. There are too
        # many combinations to try them all, so the group as a whole must still be looked at.
        count = 40
        world = World(ac=books([], [ac_doc(str(i), "GR-%06d" % i, [ac_line("%d1" % i, qty=100)]) for i in range(1, count + 2)]))
        for i in range(1, count + 1):
            world.file("INV %d.pdf" % (71000 + i), form(str(71000 + i), lines=[bill_line(qty=103)]))
        self.quiet(world.run("drafts", {"files_per_run": "99"}))
        for i in range(1, count + 1):
            world.fill(str(71000 + i), use_receipts="GR-%06d GR-%06d" % (i, i + 1))
        self.quiet(world.run("check"))
        for number in ("71001", "71040"):
            self.assertTrue([x for x in self.lines(world, number) if "together bill 4120" in x and "have 4100 left" in x], number)

    def parts(self, *quantities, ac=None) -> World:
        """One receipt of 10, billed in parts. Every bill prints the number that stands on the receipt."""
        refs = [{"label": "SC", "value": "SC-55501"}]
        return self.bills(ac or books([PO], [self.SHARED]), *[form(str(70001 + i), lines=[bill_line(qty=q)], references=refs) for i, q in enumerate(quantities)])

    SHARED = {**GR, "supplier_reference": "SC-55501"}

    def keyed(self, i, qty, line="21", **more) -> dict:
        return ac_doc(str(i + 2), "PI-00000%d" % i, [ac_line("%d1" % (i + 2), qty=qty, sources=[("GR", "2", line, qty)])], supplier_reference=str(70000 + i), **more)

    def test_a_finished_part_bill_asks_for_no_new_tick(self) -> None:
        world = self.parts(6, 4)
        seen = world.approve()
        self.quiet(world.run("check"))
        approved = world.row()["differences"]
        for invoices in ([self.keyed(1, 6)], [self.keyed(1, 6), self.keyed(2, 4)], [self.keyed(1, 6), self.keyed(2, 4)]):
            world.books(books([PO], [self.SHARED], invoices))
            self.quiet(world.run("check"))
            row = world.row()
            self.assertEqual(("IN AUTOCOUNT", seen, approved, ""), tuple(row[k] for k in ("status", "check_id", "differences", "note")))
        self.assertEqual("CHECK", world.row("70002")["status"], "nobody ticked the second one")

    def test_a_tick_given_between_two_part_bills(self) -> None:
        # 5, 3 and 2: the first bill is ticked after the second one was keyed, then the third is keyed.
        world = self.parts(5, 3, 2)
        world.books(books([PO], [self.SHARED], [self.keyed(1, 5), self.keyed(2, 3)]))
        self.quiet(world.run("check"))
        seen = world.approve()
        world.books(books([PO], [self.SHARED], [self.keyed(1, 5), self.keyed(2, 3), self.keyed(3, 2)]))
        self.quiet(world.run("check"))
        self.assertEqual(("IN AUTOCOUNT", seen), (world.row()["status"], world.row()["check_id"]))
        # Ticked before any was keyed, and all three are keyed within the hour.
        world = self.parts(5, 3, 2)
        seen = world.approve()
        world.books(books([PO], [self.SHARED], [self.keyed(1, 5), self.keyed(2, 3), self.keyed(3, 2)]))
        self.quiet(world.run("check"))
        self.assertEqual(("IN AUTOCOUNT", seen), (world.row()["status"], world.row()["check_id"]))

    def test_a_finished_part_bill_asks_again_for_anything_else(self) -> None:
        def after(change) -> World:
            world = self.parts(6, 4)
            world.approve()
            world.books(books([PO], [self.SHARED], [self.keyed(1, 6)]))
            self.quiet(world.run("check"))
            self.assertEqual("IN AUTOCOUNT", world.row()["status"])
            change(world)
            world.run("check")
            return world
        both = [self.keyed(1, 6), self.keyed(2, 4)]
        dearer = {**self.SHARED, "lines": [ac_line("21", price="5.50", sources=[("PO", "1", "11", 10)])]}
        def locked(world) -> None:
            world.file("INV 70001 revised.pdf", unread())
            world.books(books([PO], [self.SHARED], both))
            world.run("drafts")
        def blocked(world) -> None:
            world.fill("70002", invoice_no="7ooo2")
            world.books(books([PO], [self.SHARED], both))
        def wrong_tick(world) -> None:
            world.fill(approved_check="c-0000000000000000")
            world.books(books([PO], [self.SHARED], both))
        def no_tick(world) -> None:
            world.fill(approve=False)
            world.books(books([PO], [self.SHARED], both))
        for name, change in {"the receipt's price": lambda w: w.books(books([PO], [dearer], both)), "a locked copy": locked, "a bill that cannot be compared": blocked,
                             "a wrong check": wrong_tick, "no tick": no_tick,
                             "its own invoice": lambda w: w.books(books([PO], [self.SHARED], [self.keyed(1, 6, currency="SGD"), both[1]]))}.items():
            with self.subTest(name):
                world = after(change)
                row = world.row()
                self.assertEqual("CHECK", row["status"])
                # What is asked is about today's books, not about the ones of an earlier check.
                world.fill(approve=False)
                world.run("check")
                self.assertEqual({**world.row(), "note": "", "approve": ""}, {**row, "note": "", "approve": ""})

    def test_a_tick_on_a_wrong_invoice_is_asked_again(self) -> None:
        # The bill is keyed at a wrong price and ticked as it stands. It is not finished, so a later invoice asks again.
        world = self.parts(6, 4)
        wrong = ac_doc("3", "PI-000001", [ac_line("31", qty=6, price="5.50", sources=[("GR", "2", "21", 6)])], supplier_reference="70001")
        world.books(books([PO], [self.SHARED], [wrong]))
        self.quiet(world.run("check"))
        self.assertIn("already keyed as PI-000001, but", world.row()["differences"])
        world.approve()
        self.quiet(world.run("check"))
        self.assertEqual("APPROVED", world.row()["status"])
        world.books(books([PO], [self.SHARED], [wrong, self.keyed(2, 4)]))
        self.quiet(world.run("check"))
        self.assertEqual(("CHECK", "The check changed after the tick. Look at it again and tick once more."), (world.row()["status"], world.row()["note"]))

    def test_a_finished_part_bill_and_the_invoices_after_it(self) -> None:
        # Up to ten later invoices are looked at. More of them, or keys that say nothing about the order, ask for a new tick.
        big = {**self.SHARED, "lines": [ac_line("21", qty=20, sources=[("PO", "1", "11", 10)])]}
        later = lambda count, key=lambda i: str(i + 10): [{**self.keyed(i + 2, 1), "key": key(i), "number": "PI-0001%02d" % i} for i in range(count)]
        for name, invoices, status in (("ten", later(10), "IN AUTOCOUNT"), ("eleven", later(11), "CHECK"), ("no number", later(1, lambda i: "x-%d" % i), "CHECK")):
            with self.subTest(name):
                world = self.parts(6, ac=books([PO], [big]))
                world.approve()
                world.books(books([PO], [big], [self.keyed(1, 6)]))
                self.quiet(world.run("check"))
                self.assertEqual("IN AUTOCOUNT", world.row()["status"])
                world.books(books([PO], [big], [self.keyed(1, 6), *invoices]))
                self.quiet(world.run("check"))
                self.assertEqual(status, world.row()["status"])

    def test_its_own_invoice_is_not_one_of_the_ten(self) -> None:
        # Ticked first, then ten others and at last the bill itself are keyed, all within the hour.
        big = {**self.SHARED, "lines": [ac_line("21", qty=20, sources=[("PO", "1", "11", 10)])]}
        world = self.parts(6, ac=books([PO], [big]))
        seen = world.approve()
        world.books(books([PO], [big], [*[{**self.keyed(i + 2, 1), "key": str(i + 10), "number": "PI-0001%02d" % i} for i in range(10)], {**self.keyed(1, 6), "key": "99"}]))
        self.quiet(world.run("check"))
        self.assertEqual(("IN AUTOCOUNT", seen), (world.row()["status"], world.row()["check_id"]))

    def test_units_that_a_later_invoice_took_from_an_approved_bill(self) -> None:
        # Keyed at the right total, but only 6 of the 10 units come from the receipt. Another invoice then takes the 4.
        world = self.bills(books([PO], [self.SHARED]), form(references=[{"label": "SC", "value": "SC-55501"}], charges=[FREIGHT]))
        world.approve()
        short = ac_doc("3", "PI-000001", [ac_line("31", qty=10, sources=[("GR", "2", "21", 6)]), ac_line("32", "FREIGHT", 1, "40.00")], supplier_reference="70001")
        world.books(books([PO], [self.SHARED], [short]))
        self.quiet(world.run("check"))
        self.assertEqual("IN AUTOCOUNT", world.row()["status"])
        world.books(books([PO], [self.SHARED], [short, self.keyed(2, 4)]))
        self.quiet(world.run("check"))
        self.assertEqual("CHECK", world.row()["status"])
        self.assertIn("4 billed but not received", world.row()["differences"])

    def test_a_tick_survives_the_keying_of_the_invoice(self) -> None:
        # Found by its items only, with a difference that was approved. Keying it must not ask again.
        world = self.bills(books([PO], [{**GR, "supplier_reference": ""}]), form(references=[{"label": "SC", "value": "ZX-99887"}]))
        self.assertEqual(2, world.row()["difference_count"])
        seen = world.approve()
        world.books(books([PO], [{**GR, "supplier_reference": ""}], [PI]))
        self.quiet(world.run("check"))
        self.assertEqual(("IN AUTOCOUNT", seen), (world.row()["status"], world.row()["check_id"]))


class ReaderWarningTests(Case):
    """Nothing the bill reader was unsure about gets lost on its way into the row."""

    def sheet(self, rows, name="December.xlsx") -> list:
        return reader.read_sheet([reader.SHEET_HEAD, *rows], name=name)["forms"]

    def rows(self, *files, ac=None) -> dict:
        world = World(ac=ac or books([PO], [GR]))
        for name, forms in files:
            world.file(name, forms)
        self.quiet(world.run("drafts", {"start_date": "2020-01-01"}))
        self.quiet(world.run("check"))
        return {r["invoice_no"]: r for r in world.rows()}

    def warn(self, code, field, **more) -> dict:
        return {"problem_details": [{"code": code, "field": field, "line": None}], **more}

    def test_the_total_of_a_file_with_two_invoices(self) -> None:
        for form_ in (excel("70001", **self.warn("total_off", "total")), excel("70002", **self.warn("total_off", "total"))):
            row = self.rows(("December.xlsx", form_))[form_["invoice_no"]]
            self.assertIn("Trust: the total in the Excel file could not be read, or does not fit its lines and charges", row["differences"])
        row = self.rows(("December.xlsx", excel(**self.warn("total_off", "charges"))))["70001"]
        self.assertIn("Trust: a charge in the file has no amount, or belongs to no invoice", row["differences"])

    def test_the_real_reader_says_so(self) -> None:
        two = [reader.sheet_row(0, currency="USD"), reader.sheet_row(1, 70002, currency="USD")]
        off = self.sheet([*two, reader.total_row(8, 99999)])
        self.assertIn({"code": "total_off", "field": "total"}, off[0]["problem_details"])
        world = World([supplier(folder=ALPHA_DIR)], ac=books())
        world.file("December.xlsx", off)
        self.quiet(world.run("drafts", {"start_date": "2020-01-01"}))
        for i, row in enumerate(world.rows()):  # two receipts, so that both are compared
            world.data["sheet"]["Stock bills"][i + 1][COLUMNS.index("use_receipts")] = "GR-000001"
        world.books(books([PO], [GR]))
        self.quiet(world.run("check"))
        self.assertEqual(2, len(world.rows()))
        for row in world.rows():
            self.assertIn("the total in the Excel file could not be read", row["differences"])

    def test_amounts_that_were_printed_but_not_read(self) -> None:
        for field, words in (("tax_amount", "tax amount"), ("discount_total", "discount total")):
            row = self.rows(("INV 70001.pdf", form(**self.warn("total_off", field))))["70001"]
            self.assertEqual("- Trust: %s: printed, but could not be read" % words, row["differences"])
        row = self.rows(("INV 70001.pdf", form(**self.warn("line_sum_off", "goods_total"))))["70001"]
        self.assertEqual("- Trust: goods total: does not add up", row["differences"])
        row = self.rows(("INV 70001.pdf", form(**self.warn("something_new", "total"))))["70001"]
        self.assertEqual("- Trust: total: something new", row["differences"], "a warning nobody knows here is still told")

    def test_what_is_taken_from_another_copy_brings_its_warnings(self) -> None:
        ac = books([PO], [GR])
        cases = {
            "currency": ({"currency": ""}, "not_in_pdf", "currency: was read, but does not stand in the text of the PDF"),
            "invoice_date": ({"invoice_date": ""}, "not_in_pdf", "invoice date: was read, but does not stand in the text of the PDF"),
            "due_date": ({}, "not_read", "due date: printed, but could not be read"),
            "tax_amount": ({}, "total_off", "tax amount: printed, but could not be read"),
            "charges": ({}, "total_off", "a charge in the file has no amount, or belongs to no invoice"),
            "discount_total": ({}, "not_in_pdf", "discount total: was read, but does not stand in the text of the PDF"),
            "total": ({}, "not_in_pdf", "total: was read, but does not stand in the text of the PDF"),
        }
        for field, (gap, code, words) in cases.items():
            with self.subTest(field):
                row = self.rows(("INV 70001.xlsx", excel(**gap)), ("INV 70001.pdf", form(**self.warn(code, field))), ac=ac)["70001"]
                self.assertEqual("- Trust: %s (INV 70001.pdf)" % words, row["differences"])
        # A field the Excel copy has itself takes nothing from the PDF, so the PDF's doubt about it does not matter.
        row = self.rows(("INV 70001.xlsx", excel()), ("INV 70001.pdf", form(**self.warn("not_in_pdf", "currency"))), ac=ac)["70001"]
        self.assertEqual("", row["differences"])
        # References are added up over the copies.
        pdf = form(references=[{"label": "PO", "value": "PO-000001"}], **self.warn("not_in_pdf", "references"))
        row = self.rows(("INV 70001.xlsx", excel()), ("INV 70001.pdf", pdf), ac=ac)["70001"]
        self.assertIn("references: was read, but does not stand in the text of the PDF (INV 70001.pdf)", row["differences"])

    def test_a_file_total_that_is_off_beside_a_clean_copy(self) -> None:
        two = [reader.sheet_row(0, currency="USD"), reader.sheet_row(1, 70002, currency="USD")]
        rows = self.rows(("December.xlsx", self.sheet([*two, reader.total_row(8, 99999)])), ("INV 70001.xlsx", self.sheet(two[:1], "INV 70001.xlsx")),
                         ac=books([], [GR, ac_doc("3", "GR-000002", [ac_line("31")], supplier_reference="70002")]))
        words = "the total in the Excel file could not be read, or does not fit its lines and charges"
        self.assertIn(words + " (December.xlsx)", rows["70001"]["differences"])
        self.assertIn(words, rows["70002"]["differences"])

    def test_what_does_not_add_up_in_a_copy_that_is_not_used(self) -> None:
        full = excel(total="90", charges=[FREIGHT])
        thirty = {"charges": [{**FREIGHT, "amount": "30"}], "total": "90"}
        cases = {
            "the printed piece count differs from the lines": (excel(), form(**self.warn("pieces_off", "printed_pieces"))),
            "line 3: does not add up": (excel(), form(problem_details=[{"code": "line_sum_off", "field": "amount", "line": 3}])),
            "sheet row 12: a total there does not fit the lines above it": (excel(), excel(**self.warn("total_off", "sheet row 12"), problems=["total_off"])),
            "4 item rows of the Excel file have no quantity and were left out": (excel(), excel(rows_without_quantity=4, problems=["x"])),
            "total: something new": (excel(), form(**self.warn("something_new", "total"))),
            "its total does not fit its lines and charges": (full, form(**thirty, **self.warn("total_off", "total"))),
        }
        for words, (used, other) in cases.items():
            with self.subTest(words):
                name = "INV 70001 b." + ("xlsx" if other["read_from"] == "spreadsheet" else "pdf")
                found = self.rows(("INV 70001.xlsx", used), (name, other))["70001"]["differences"].split("\n")
                self.assertIn("- Trust: %s (%s)" % (words, name), found)
        # A copy that is not the same bill says it too, beside the difference itself.
        old = self.rows(("INV 70001.xlsx", excel()), ("INV 70001 old.pdf", form(lines=[bill_line(qty=9)], **self.warn("pieces_off", "printed_pieces"))))["70001"]["differences"]
        self.assertIn("the copies of this bill are not the same", old)
        self.assertIn("the printed piece count differs from the lines (INV 70001 old.pdf)", old)

    def test_a_total_that_is_used_and_off_is_told_once(self) -> None:
        row = self.rows(("INV 70001.xlsx", excel()), ("INV 70001.pdf", form(total="51", **self.warn("total_off", "total"))))["70001"]
        self.assertEqual("- Trust: goods, charges, tax and discount of the bill give 50.00, the printed total is 51.00", row["differences"])

    def test_how_well_an_unused_copy_could_be_read_is_not_told(self) -> None:
        # The value that counts comes from the Excel copy. That a scan of it is hard to read says nothing about the bill.
        doubts = [{"code": code, "field": field, "line": line} for code, field, line in (
            ("scan", "pages", None), ("not_in_pdf", "currency", None), ("not_read", "invoice_date", None), ("currency_unsure", "currency", None),
            ("barcode_not_read", "barcode", 2), ("order_ref_unclear", "order_ref", 2), ("not_read", "due_date", 3))]
        # Without a due date on any copy: a doubt about the due date of the whole bill would be told, one about a line is not.
        row = self.rows(("INV 70001.xlsx", excel(total="50")), ("INV 70001.pdf", form(problem_details=doubts)))["70001"]
        self.assertEqual("", row["differences"])

    def test_what_is_taken_from_a_scan_says_so(self) -> None:
        row = self.rows(("INV 70001.xlsx", excel(currency="")), ("INV 70001.pdf", form(read_from="picture")))["70001"]
        self.assertEqual("- Trust: read from a scan (INV 70001.pdf), check on the bill: total, currency", row["differences"])

    def test_no_copy_has_a_total(self) -> None:
        row = self.rows(("INV 70001.xlsx", excel()), ("INV 70001.pdf", form(total="", **self.warn("total_off", "total"))))["70001"]
        self.assertEqual("- Trust: the bill has no total that could be read", row["differences"])

    def test_a_copy_that_cannot_be_read_is_named(self) -> None:
        row = self.rows(("INV 70001.pdf", form()), ("INV 70001 revised.pdf", unread()))["70001"]
        self.assertEqual("- Trust: a copy of this bill cannot be read, look at it yourself: INV 70001 revised.pdf", row["differences"])
        self.assertNotEqual("", row["check_id"])

    def test_a_part_of_a_file_without_a_number(self) -> None:
        row = self.rows(("December.xlsx", [excel(), unread("invoice_number_missing", read_from="spreadsheet")]))["70001"]
        self.assertEqual("- Trust: a part of December.xlsx cannot be read (no invoice number could be read), so another bill may stand there", row["differences"])

    def test_what_cannot_be_read_is_named_before_the_bill_is_compared(self) -> None:
        # Row 113: also while there is no receipt, no goods, no supplier or no fresh data from AutoCount.
        part = ("December.xlsx", [excel(supplier_name="Alpha Outdoor Inc."), unread("invoice_number_missing", read_from="spreadsheet")])
        copy_of = [("INV 70001.pdf", form()), ("INV 70001 revised.pdf", unread())]
        texts = {"part": "- Trust: a part of December.xlsx cannot be read (no invoice number could be read), so another bill may stand there",
                 "copy": "- Trust: a copy of this bill cannot be read, look at it yourself: INV 70001 revised.pdf"}
        ordered = ac_doc("1", "PO-000001", [ac_line("11")], day="2026-11-01", reference="70001")
        old = "2026-12-20T07:00:00+08:00"
        cases = {"CANNOT MATCH": {"ac": books()}, "WAITING FOR GOODS": {"ac": books([ordered])},
                 "NO SUPPLIER": {"ac": books([PO], [GR]), "suppliers": [supplier("Beta", folder=BETA_DIR, printed="Beta")], "parent": INBOX},
                 "CHECK": {"ac": books([PO], [GR], as_at=old)}}
        for status, given in cases.items():
            for kind, files in (("part", [part]), ("copy", copy_of)):
                with self.subTest(status=status, kind=kind):
                    world = World(**{k: v for k, v in given.items() if k != "parent"})
                    for name, forms in files:
                        world.file(name, forms, parent=given.get("parent", ALPHA_DIR))
                    world.run("drafts")
                    world.run("check")
                    row = world.row()
                    self.assertEqual((status, texts[kind], 1, ""), tuple(row[k] for k in ("status", "differences", "difference_count", "check_id")))
                    if status == "CHECK":
                        self.assertIn("not compared since", row["note"])
                    # Compared at last, it is said once, among the other differences.
                    world.books(books([PO], [GR]))
                    world.data["sheet"]["Stock suppliers"][1:] = [supplier()]
                    self.hour(world)
                    row = world.row()
                    self.assertEqual(("CHECK", texts[kind]), (row["status"], row["differences"]))
                    self.assertTrue(row["check_id"])

    def test_the_row_of_a_credit_note_names_the_unreadable_part_of_its_file(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("December.xlsx", [excel(document_type="credit_note"), unread("invoice_number_missing", read_from="spreadsheet")])
        world.run("drafts")
        world.run("check")
        (row,) = [r for r in world.rows() if r["status"] == "BY HAND"]
        self.assertIn("a part of December.xlsx cannot be read", row["differences"])
        self.assertEqual(["BY HAND", "CANNOT READ"], sorted(r["status"] for r in world.rows()))

    def test_old_data_from_autocount_keeps_what_was_compared(self) -> None:
        world = World(ac=books([], [GR]))
        world.file("December.xlsx", [excel(), unread("invoice_number_missing", read_from="spreadsheet")])
        self.hour(world)
        before = world.row()
        self.assertIn("a part of December.xlsx cannot be read", before["differences"])
        self.assertIn("has no purchase order", before["differences"])
        world.books(books([], [GR], as_at="2026-12-20T07:00:00+08:00"))
        world.run("drafts")
        world.run("check")
        row = world.row()
        self.assertIn("not compared since", row["note"])
        for name in ("differences", "difference_count", "check_id"):
            self.assertEqual(before[name], row[name])

    def test_nothing_is_named_when_all_of_the_file_can_be_read(self) -> None:
        for given in ({"ac": books()}, {"ac": books([PO], [GR], as_at="2026-12-20T07:00:00+08:00")}):
            world = World(**given)
            world.file("December.xlsx", [excel()])
            world.run("drafts")
            world.run("check")
            self.assertEqual("", world.row()["differences"])
            self.assertIn(world.row()["difference_count"], (0, ""))

    def test_a_pdf_with_one_scanned_page_gives_the_total(self) -> None:
        row = self.rows(("INV 70001.xlsx", excel()), ("INV 70001.pdf", form(**self.warn("scan", "page 2"))))["70001"]
        self.assertEqual("- Trust: read from a scan (INV 70001.pdf), check on the bill: total", row["differences"])

    def test_one_invoice_of_a_file_that_cannot_be_read(self) -> None:
        # The reader refuses 70002 (two currencies) and reads 70001 of the same file.
        rows = self.rows(("December.xlsx", [excel(), unread("several_currencies", invoice_no="70002", read_from="spreadsheet")]))
        self.assertEqual({"70001": ("CHECK", ""), "70002": ("CANNOT READ", "")}, {k: (r["status"], r["differences"]) for k, r in rows.items()})


class ApprovalTests(Case):
    def ready(self, forms=None, ac=None) -> World:
        return self.compared(forms or form(charges=[FREIGHT]), ac or books([PO], [GR]))

    def test_a_tick_counts_only_for_the_check_that_was_seen(self) -> None:
        world = self.ready()
        seen = world.approve()
        self.quiet(world.run("check"))
        self.assertEqual(("APPROVED", "", seen), (world.row()["status"], world.row()["note"], world.row()["check_id"]))
        # The same result an hour later: still approved.
        world.now = "2026-12-20T11:50:00+08:00"
        world.books(books([PO], [GR], as_at="2026-12-20T11:36:00+08:00"))
        self.quiet(world.run("check"))
        self.assertEqual("APPROVED", world.row()["status"])
        # AutoCount changes: the row asks again.
        less = ac_doc("2", "GR-000001", [ac_line("21", qty=9, sources=[("PO", "1", "11", 9)])], supplier_reference="70001")
        world.books(books([PO], [less], as_at="2026-12-20T11:36:00+08:00"))
        self.quiet(world.run("check"))
        row = world.row()
        self.assertEqual("CHECK", row["status"])
        self.assertNotEqual(seen, row["check_id"])
        self.assertIn("changed after the tick", row["note"])
        self.assertEqual((True, seen), (row["approve"], row["approved_check"]), "the cells of people are never touched")
        world.approve()
        self.quiet(world.run("check"))
        self.assertEqual("APPROVED", world.row()["status"])

    def test_a_tick_without_the_check_or_with_a_wrong_one_is_not_used(self) -> None:
        for cells, note in (({"approve": True}, "does not say which check"), ({"approve": True, "approved_check": "c-0000000000000000"}, "changed after the tick")):
            world = self.ready()
            world.fill(**cells)
            self.quiet(world.run("check"))
            self.assertEqual("CHECK", world.row()["status"])
            self.assertIn(note, world.row()["note"])
        for value in ("TRUE", "yes", 1, False, ""):
            with self.subTest(value):
                world = self.ready()
                world.fill(approve=value, approved_check=world.row()["check_id"])
                self.quiet(world.run("check"))
                self.assertEqual("CHECK", world.row()["status"])

    def test_every_change_a_person_can_see_changes_the_check(self) -> None:
        first = self.ready().row()["check_id"]
        for name, change in {"due date": {"due_date": "2027-02-01"}, "date": {"invoice_date": "2026-12-11"}, "freight": {"charges": [{**FREIGHT, "amount": "41"}]}, "price": {"lines": [bill_line(price="5.10")]}}.items():
            with self.subTest(name):
                self.assertNotEqual(first, self.ready(form(**{"charges": [FREIGHT], **change})).row()["check_id"])
        renamed = {**copy.deepcopy(GR), "number": "GR-000009"}
        self.assertNotEqual(first, self.ready(ac=books([PO], [renamed])).row()["check_id"])
        # Also when nothing differs, so no sentence names the receipt.
        same = [self.ready(form(), books([PO], [gr])).row() for gr in (GR, renamed)]
        self.assertEqual([0, 0], [r["difference_count"] for r in same])
        self.assertNotEqual(same[0]["check_id"], same[1]["check_id"])

    def test_a_better_copy_after_the_tick_asks_again(self) -> None:
        world = self.ready(form())
        world.approve()
        world.file("INV 70001 corrected.xlsx", excel(lines=[bill_line(price="5.50")]))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        self.assertEqual(("CHECK", "55.00"), (world.row()["status"], world.row()["goods"]))

    def test_already_keyed(self) -> None:
        # Keyed and equal: nobody needs to approve anything.
        row = self.ready(form(), books([PO], [GR], [PI])).row()
        self.assertEqual(("IN AUTOCOUNT", "In AutoCount: PI-000001", "PI-000001"), (row["status"], row["result"], row["ac2_invoice"]))
        # Keyed with something to look at first, and not approved.
        row = self.ready(form(discount_total="0", problem_details=[{"code": "scan", "field": "pages", "line": None}]), books([PO], [GR], [PI])).row()
        self.assertEqual(("CHECK", "Already keyed in AutoCount as PI-000001. 1 difference"), (row["status"], row["result"]))
        # Keyed with another total: the freight is missing.
        row = self.ready(ac=books([PO], [GR], [PI])).row()
        self.assertEqual("CHECK", row["status"])
        self.assertIn("Trust: already keyed as PI-000001, but its total is 50.00, the bill says 90.00", row["differences"])

    def test_after_the_tick_staff_key_the_invoice(self) -> None:
        world = self.ready()
        seen = world.approve()
        self.quiet(world.run("check"))
        whole = ac_doc("3", "PI-000001", [*PI["lines"], ac_line("32", "FREIGHT", 1, "40.00")], supplier_reference="70001")
        world.books(books([PO], [GR], [whole]))
        self.quiet(world.run("check"))
        self.assertEqual(("IN AUTOCOUNT", "In AutoCount: PI-000001, approved with 1 difference", seen), tuple(world.row()[k] for k in ("status", "result", "check_id")))
        # Keyed with a wrong total: it is shown, and the tick does not cover it.
        world.books(books([PO], [GR], [{**whole, "lines": whole["lines"][:1]}]))
        self.quiet(world.run("check"))
        self.assertEqual("CHECK", world.row()["status"])
        self.assertIn("already keyed as PI-000001, but its total is 50.00", world.row()["differences"])

    def test_keyed_twice_or_without_a_receipt(self) -> None:
        row = self.ready(form(), books([PO], [GR], [PI, {**copy.deepcopy(PI), "key": "4", "number": "PI-000002"}])).row()
        self.assertEqual("CANNOT MATCH", row["status"])
        self.assertIn("more than once: PI-000001, PI-000002", row["result"])
        loose = copy.deepcopy(PI)
        loose["lines"][0]["sources"] = []
        row = self.ready(form(), books([PO], [GR], [loose])).row()
        self.assertEqual("CHECK", row["status"])
        self.assertIn("it was not made from a goods receipt", row["differences"])
        row = self.ready(form(), books([], [], [loose])).row()
        self.assertEqual(("CANNOT MATCH", "PI-000001"), (row["status"], row["ac2_invoice"]))
        self.assertIn("Already keyed in AutoCount as PI-000001", row["result"])

    def test_an_invoice_in_another_currency_does_not_agree(self) -> None:
        row = self.ready(form(), books([PO], [GR], [{**copy.deepcopy(PI), "currency": "SGD"}])).row()
        self.assertEqual("CHECK", row["status"])
        self.assertIn("already keyed as PI-000001, but it is in SGD, the bill in USD", row["differences"])

    def test_an_invoice_that_took_gst_out_does_not_agree(self) -> None:
        taxed = copy.deepcopy(PI)
        taxed["lines"][0].update(amount_before_tax="45.87", tax_amount="4.13")
        row = self.ready(form(), books([PO], [GR], [taxed])).row()
        self.assertEqual("CHECK", row["status"])
        self.assertIn("AutoCount took GST out of it", row["differences"])

    def test_set_aside_and_back(self) -> None:
        world = self.ready()
        world.fill(set_aside=True)
        self.quiet(world.run("check"))
        self.assertEqual(("SET ASIDE", ""), (world.row()["status"], world.row()["check_id"]))
        self.assertNotIn("Download Reading", self.quiet(world.run("check"))["steps"], "a row set aside is not looked at again")
        world.fill(set_aside=False)
        self.quiet(world.run("check"))
        self.assertEqual("CHECK", world.row()["status"])

    def test_a_row_set_aside_never_asks_for_anything(self) -> None:
        # Its saved reading is gone, or AutoCount's file is old: the row is set aside all the same.
        world = self.ready()
        world.fill(set_aside=True)
        world.data["drive"] = [f for f in world.data["drive"] if f["parents"] != [READINGS]]
        self.quiet(world.run("check"))
        self.assertEqual(("SET ASIDE", "Set aside by a person", ""), tuple(world.row()[k] for k in ("status", "result", "check_id")))
        world = self.ready()
        world.fill(set_aside=True)
        world.books(books([PO], [GR], as_at="2026-12-20T07:30:00+08:00"))
        self.alerted(world.run("check"), "SB_AC_FILE_OLD")
        self.assertEqual(("SET ASIDE", ""), (world.row()["status"], world.row()["note"]))

    def test_a_bill_without_a_number_is_not_matched_by_its_empty_number(self) -> None:
        nameless = {**copy.deepcopy(PI), "supplier_reference": ""}
        world = World(ac=books([PO], [GR], [nameless]))
        world.file("one.pdf", form(""))
        world.file("two.pdf", form("", lines=[bill_line(qty=3)]))
        self.quiet(world.run("drafts"))
        self.quiet(world.run("check"))
        self.assertEqual([("CANNOT READ", "")] * 2, [(r["status"], r["ac2_invoice"]) for r in world.rows()])

    def test_an_old_autocount_file(self) -> None:
        world = self.ready()
        world.approve()
        world.books(books([PO], [], as_at="2026-12-20T07:30:00+08:00"))
        before = world.row()
        self.alerted(world.run("check"), "SB_AC_FILE_OLD")
        row = world.row()
        self.assertEqual("AutoCount data from 20 Dec 2026 07:30, not compared since", row["note"])
        self.assertEqual({**before, "note": ""}, {**row, "note": ""}, "nothing is compared and the tick is not accepted")
        for now, told in (("2026-12-20T14:50:00+08:00", False), ("2026-12-21T09:50:00+08:00", True)):
            world.now = now
            log = world.run("check")
            self.alerted(log, "SB_AC_FILE_OLD") if told else self.quiet(log)
        world.books(books([PO], [GR], as_at="2026-12-21T09:36:00+08:00"))
        self.quiet(world.run("check"))
        self.assertEqual(("APPROVED", ""), (world.row()["status"], world.row()["note"]))
        for age, old in (("2026-12-21T06:50:00+08:00", True), ("2026-12-21T06:51:00+08:00", False)):
            world.books(books([PO], [GR], as_at=age))
            world.run("check")
            self.assertEqual(old, "AutoCount data from" in world.row()["note"])

    def test_a_file_dated_in_the_future_is_a_bad_file(self) -> None:
        world = self.ready()
        before = world.rows()
        for as_at, bad in (("2027-03-01T10:36:00+08:00", True), ("2026-12-20T10:51:00+08:00", True), ("2026-12-20T10:50:00+08:00", False)):
            world.books(books([PO], [GR], as_at=as_at))
            log = world.run("check")
            self.alerted(log, "SB_AC_FILE") if bad else self.quiet(log)
            self.assertEqual(before, world.rows())

    def test_a_doubled_heading_a_doubled_file_and_a_wrong_reading(self) -> None:
        world = self.ready()
        world.data["sheet"]["Stock bills"][0].append("status")
        self.alerted(world.run("check"), "SB_SHEET_COLUMNS")
        world = self.ready()
        world.data["drive"].append(drive_file("stock_item_index.json.gz", STOCK, item_file(), id="stock-file-00002"))
        self.alerted(world.run("check"), "SB_AC_FILE_FIND")
        # The saved reading of another file stands where this bill's reading should be.
        world = self.ready()
        for f in world.data["drive"]:
            if f["parents"] == [READINGS]:
                other = json.loads(base64.b64decode(f["content"]))
                f["content"] = base64.b64encode(json.dumps({**other, "md5": md5("another")}).encode()).decode()
        self.alerted(world.run("check"), "SB_READING_MISSING")

    def test_a_sorted_or_edited_sheet(self) -> None:
        world = World(ac=books([PO], [GR]))
        for i in (1, 2, 3):
            world.file("INV 7000%d.pdf" % i, form("7000%d" % i))
        self.quiet(world.run("drafts"))
        order = [r["invoice_no"] for r in world.rows()]
        self.quiet(world.run("check", before_read={"Read Sheet Again": "reverse"}))
        self.assertEqual({"70001": "GR-000001", "70002": "GR-000001", "70003": "GR-000001"}, {r["invoice_no"]: r["receipts"] for r in world.rows()})
        self.assertEqual(order[::-1], [r["invoice_no"] for r in world.rows()])
        # Someone types receipts in one row while the check runs: that row waits for the next hour.
        world.books(books([PO], []))
        self.quiet(world.run("check", before_read={"Read Sheet Again": [[1, COLUMNS.index("use_receipts"), "GR-000001"]]}))
        self.assertEqual(["CHECK", "CANNOT MATCH", "CANNOT MATCH"], [r["status"] for r in world.rows()])
        world.now = "2026-12-20T11:20:00+08:00"
        self.alerted(world.run("check", sort_before_write=True), "SB_ROWS_MOVED")
        self.quiet(world.run("check"))
        self.assertEqual({"CANNOT MATCH"}, {r["status"] for r in world.rows()}, "the next hour puts it right")

    def test_old_finished_rows_are_left_alone(self) -> None:
        world = self.ready(form(), books([PO], [GR], [PI]))
        world.now = "2027-03-09T10:50:00+08:00"
        world.books(books(as_at="2027-03-09T10:36:00+08:00"))
        self.quiet(world.run("check"))
        self.assertEqual("CANNOT MATCH", world.row()["status"], "89 days: still checked")
        world = self.ready(form(), books([PO], [GR], [PI]))
        world.now = "2027-03-12T10:50:00+08:00"
        self.assertNotIn("Download Reading", self.quiet(world.run("check"))["steps"])

    def test_failures_are_told_and_the_rows_keep_their_result(self) -> None:
        steps = {"Read Sheet": "SB_SHEET_READ", "Find AutoCount Files": "SB_DRIVE_LIST", "Download AutoCount File": "SB_AC_FILE_DOWNLOAD", "Read Sheet Again": "SB_SHEET_READ", "Write Rows": "SB_SHEET_WRITE"}
        world = self.ready()
        before = world.rows()
        for step, code in steps.items():
            with self.subTest(step):
                world.now = "2026-12-20T11:50:00+08:00"
                self.alerted(world.run("check", fail={step: 503}), code)
                self.assertEqual(before, world.rows())
        self.alerted(world.run("check", fail={"Download Reading": 503}), "SB_READING_MISSING")
        self.assertEqual((before[0]["status"], before[0]["result"], True), (world.row()["status"], world.row()["result"], "not compared" in world.row()["note"]))
        damaged = copy.deepcopy(world.data["drive"])
        for name, bad, code in (("purchase-file-01", b"<html>", "SB_AC_FILE_DOWNLOAD"), ("purchase-file-01", gzip.compress(b"{"), "SB_AC_FILE"),
                                ("stock-file-00001", gzip.compress(b'{"schema":"other"}'), "SB_AC_FILE"), ("purchase-file-01", None, "SB_AC_FILE_FIND")):
            world.data["drive"] = [{**f, "content": base64.b64encode(bad).decode()} if f["id"] == name and bad else f for f in damaged if bad or f["id"] != name]
            with self.subTest(bad):
                self.alerted(world.run("check"), code)
        self.alerted(world.run("check", {"purchase_folder_id": "REPLACE_WITH_AC2_ARAP_FOLDER_ID"}), "SB_SETTINGS")

    def test_a_row_changed_by_hand_does_not_stop_the_others(self) -> None:
        world = World(ac=books([PO], [GR]))
        world.file("INV 70001.pdf", form())
        world.file("INV 70002.pdf", form("70002"))
        self.quiet(world.run("drafts"))
        world.fill("70002", invoice_no="7ooo2")
        self.alerted(world.run("check"), "SB_ROW_CHANGED")
        self.assertEqual("The bill agrees with GR-000001", world.row()["result"])
        self.assertIn("invoice number or document of this row was changed by hand", world.row("7ooo2")["note"])

    def test_a_reading_that_was_deleted_comes_back(self) -> None:
        world = self.ready(form())
        world.data["drive"] = [f for f in world.data["drive"] if f["parents"] != [READINGS]]
        self.alerted(world.run("check"), "SB_READING_MISSING")
        self.assertEqual(1, len(self.quiet(world.run("drafts"))["read"]))
        self.quiet(world.run("check"))
        self.assertEqual((1, "The bill agrees with GR-000001", ""), (len(world.rows()), world.row()["result"], world.row()["note"]))

    def test_an_empty_sheet_needs_nothing(self) -> None:
        self.assertEqual(0, self.quiet(World().run("check"))["writes"])


class RealInputTests(Case):
    """The made-up forms and files above have the shape that the real reader and the real AutoCount export give."""

    def test_an_excel_bill_through_the_real_reader_and_the_real_export(self) -> None:
        # 4 jackets of each of two sizes; the second one is billed as shell and lining.
        rows = [reader.SHEET_HEAD, reader.sheet_row(0, currency="USD"), reader.sheet_row(1, currency="USD"), reader.sheet_row(1, currency="USD", price=500, amount=2000)]
        forms = reader.read_sheet(rows)["forms"]
        self.assertEqual(set(form()), set(forms[0]))
        self.assertEqual(set(bill_line()), set(forms[0]["lines"][0]))
        codes = [line["barcode"] for line in forms[0]["lines"]]

        def head(key, number, **more):
            return {"DocKey": key, "DocNo": number, "DocDate": datetime(2026, 11, 1), "CreditorCode": "400-A001", "CurrencyCode": "USD", "CurrencyRate": Decimal("1.35"),
                    "InclusiveTax": "F", "Ref": None, "Description": None, "SupplierDONo": None, "SupplierInvoiceNo": None, **more}

        def item(doc, key, code, price):
            money = {"UnitPrice": Decimal(price), "SubTotal": 4 * Decimal(price), "SubTotalExTax": 4 * Decimal(price)}
            return {"DocKey": doc, "DtlKey": key, "ItemCode": code, "UOM": "PCS", "Qty": Decimal("4.00000000"), "DiscountAmt": Decimal(0), "TaxCode": None, "Tax": Decimal(0),
                    "FOCQty": Decimal(0), "TransferedQty": Decimal(4), "FOCTransferedQty": Decimal(0), **money}

        def link(kind, source, line, to, target, target_line):
            return {"FromDocType": kind, "FromDocKey": source, "FromDocDtlKey": line, "ToDocType": to, "ToDocKey": target, "ToDocDtlKey": target_line, "Units": Decimal(4), "FreeUnits": Decimal(0)}
        wanted = [(codes[0], "1500.12345678"), (codes[1], "2000")]
        old = [item(7, 71, codes[0], "1")]
        data = exporter.build({
            "purchase_returns": [], "purchase_orders": [head(1, "PO-000001")], "purchase_order_lines": [item(1, 11 + i, c, p) for i, (c, p) in enumerate(wanted)],
            "purchase_receipts": [head(2, "GR-000001")], "purchase_receipt_lines": [item(2, 21 + i, c, p) for i, (c, p) in enumerate(wanted)],
            "purchase_invoices": [head(7, "PI-000007", SupplierInvoiceNo="60000")], "purchase_invoice_lines": old,
            "purchase_links": [link("PO", 1, 11 + i, "GR", 2, 21 + i) for i in range(2)]}, "2026-12-20T10:36:00+08:00")
        self.assertEqual(set(data), set(books()))
        for kind, made_up in (("orders", PO), ("receipts", GR), ("invoices", PI)):
            ours = books(**{kind: [made_up]})[kind][0]
            self.assertEqual(set(), set(ours) - set(data[kind][0]), kind)
            self.assertEqual(set(ours["lines"][0]), set(data[kind][0]["lines"][0]), kind)

        world = World([supplier(pattern="bill", folder="")], ac=data, items=[[c, "AL_JACKET", c, "A"] for c in codes[:2]])
        world.file("bill.xlsx", forms, INBOX)
        self.quiet(world.run("drafts", {"start_date": "2020-01-01"}))
        self.quiet(world.run("check"))
        row = world.rows()[0]
        self.assertEqual("GR-000001", row["receipts"])
        self.assertIn("counted as 4: the prices are added up, the units count once", row["differences"])
        self.assertNotIn("not received", row["differences"])

    def test_every_problem_the_reader_can_name_is_told(self) -> None:
        book = (ROOT / "docs" / "ap_bills_read_invoice.md").read_text(encoding="utf-8")
        table = lambda title: re.findall(r"^\| ((?:`\w+`(?:, )?)+)", book.split(title)[1].split("\n#")[0], re.M)
        problems = re.findall(r"`(\w+)`", " ".join(table("### Problems")))
        reasons = re.findall(r"`(\w+)`", " ".join(table("### `cannot_read`")))
        self.assertGreater(len(problems), 11)
        self.assertGreater(len(reasons), 10)
        code = SHARED.read_text(encoding="utf-8")
        words = re.search(r"const SB_READER_WORDS = \{(.*?)\n\};", code, re.S).group(1)
        for name in set(problems) - {"cut_off", "headings_unknown"}:  # these two leave no form to compare
            self.assertRegex(words, r"\b%s: '" % name)
        unread_words = re.search(r"const SB_CANNOT_READ = \{(.*?)\n\};", code, re.S).group(1)
        for name in reasons:
            self.assertRegex(unread_words, r"\b%s: '" % name)


class ExportTests(unittest.TestCase):
    """What must be true of the committed files themselves."""

    def test_both_are_off_and_reach_only_google(self) -> None:
        calls = {"REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "REPLACE_WITH_AP_BILLS_READ_INVOICE_WORKFLOW_ID", "REPLACE_WITH_AP_APPROVALS_SAVE_QUEUE_FILE_WORKFLOW_ID"}
        kinds = {"code", "compression", "executeWorkflow", "httpRequest", "if", "manualTrigger", "scheduleTrigger", "set", "stickyNote", "stopAndError"}
        for name, workflow in WORKFLOWS.items():
            with self.subTest(name):
                self.assertIs(False, workflow["active"])
                self.assertIs(False, workflow["settings"]["availableInMCP"])
                self.assertLessEqual({n["type"].split(".")[-1] for n in workflow["nodes"]}, kinds)
                for node in workflow["nodes"]:
                    self.assertNotIn("credentials", node)
                    if node["type"].endswith("httpRequest"):
                        self.assertRegex(node["parameters"]["url"], r"^(=\{\{ ')?https://(sheets\.googleapis\.com/v4/spreadsheets/|www\.googleapis\.com/drive/v3/files)")
                        if node["parameters"]["method"] != "GET":
                            self.assertEqual("Write Rows", node["name"], "the Sheet is the only thing written")
                    if node["type"].endswith("executeWorkflow"):
                        self.assertIn(node["parameters"]["workflowId"]["value"], calls)
        self.assertEqual({"Send Ops Alert", "Save Queue File"}, {n["name"] for n in WORKFLOWS["check"]["nodes"] if n["type"].endswith("executeWorkflow")})

    def test_steps_run_as_in_n8n(self) -> None:
        for name, workflow in WORKFLOWS.items():
            steps = [n for n in workflow["nodes"] if n["type"].endswith(".code")]
            names = {n["name"] for n in workflow["nodes"]}
            item = {"json": {"id": "x"}}
            for node, result in zip(steps, runtime.run_code_steps([{"code": n["parameters"]["jsCode"], "input": [item], "watch": True} for n in steps])):
                with self.subTest("%s: %s" % (name, node["name"])):
                    self.assertEqual([], result["reached"])
                    self.assertNotIn(result.get("kind"), ("ReferenceError", "SyntaxError"), result)
                    # An earlier step is read by its good output, never by its error output.
                    for earlier in re.findall(r"\$\('([^']+)'\)", node["parameters"]["jsCode"]):
                        self.assertIn(earlier, names)
                        self.assertEqual(0, runtime.nearest_output(workflow, node["name"], earlier), earlier)

    def test_the_cells_of_people_can_never_be_written(self) -> None:
        shared = SHARED.read_text(encoding="utf-8")
        for name in sorted(PEOPLE):
            code = shared + "\nreturn [{ json: sbSheetUpdate('Stock bills', { %s: 0 }, [{ row: 2, cells: { %s: true } }]) }];" % (name, name)
            result = runtime.run_code_steps([{"code": code, "input": [{"json": {}}]}])[0]
            self.assertIn("SB_WRITE_COLUMN", json.dumps(result), name)

    def test_the_shared_code_in_the_steps_is_current(self) -> None:
        done = subprocess.run([sys.executable, str(WF / "scripts" / "generate_stock_bills_code.py"), "--check"], capture_output=True, text=True, check=False)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)

    def test_the_runbook_names_every_column_state_and_alert(self) -> None:
        book = (ROOT / "docs" / "stock_bills.md").read_text(encoding="utf-8")
        code = SHARED.read_text(encoding="utf-8") + json.dumps(list(WORKFLOWS.values()))
        states = ("WAITING FOR GOODS", "CHECK", "CANNOT MATCH", "CANNOT READ", "NO SUPPLIER", "BY HAND", "APPROVED", "IN AUTOCOUNT", "SET ASIDE", "FILE GONE")
        alerts = set(re.findall(r"SB_(?:AC|ROWS?|FILE|READING|DRIVE|SETTINGS|SHEET|QUEUE)[A-Z_]*(?=['\":])", code)) - {"SB_READING_SCHEMA"}
        self.assertGreater(len(alerts), 12)
        for word in [*COLUMNS, *SUPPLIER_COLUMNS, *states, *sorted(alerts)]:
            self.assertIn("`%s`" % word, book)


if __name__ == "__main__":
    unittest.main()
