"""Offline contracts for the inactive EnergyGrid Drive Verify export (#226 V3 G1, Claude-free daily run).

Node executes the committed Code-node JavaScript with mocked webhook and Google responses. The Python
Core's own listing checks (native_bridge.record_remote_listing) are applied to the workflow's answers, so
the workflow and the Core cannot silently drift apart. Nothing imports, activates or executes an n8n
workflow, and nothing contacts Google.

#244 row 9: a question of version 2 carries a year, and the workflow finds the folder of that year itself. Those
tests send a question through every step, with a made-up Google Drive that answers the workflow's own searches.
"""

from __future__ import annotations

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
WORKFLOW = REPO_ROOT / "n8n-workflows" / "energygrid_drive_verify.workflow.json"
sys.path[:0] = [str(REPO_ROOT / "energygrid-bill-downloader"), str(REPO_ROOT)]

from energygrid_bill_downloader import native_bridge as bridge  # noqa: E402
from tests import n8n_code_runtime as runtime  # noqa: E402

ALLOWED_TYPES = {
    "n8n-nodes-base.webhook", "n8n-nodes-base.code", "n8n-nodes-base.if", "n8n-nodes-base.httpRequest",
    "n8n-nodes-base.respondToWebhook", "n8n-nodes-base.stickyNote",
}
FOLDER = "REPLACE_WITH_DRIVE_FOLDER_ID"
NONCE = "0123456789abcdef0123456789abcdef"
READER = "reader@example.com"
PROXY_HEADERS = ("cf-ray", "CF-Connecting-IP", "cf-ipcountry", "X-Forwarded-For", "x-forwarded-host", "x-real-ip")

HARNESS = r"""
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
      if (!(name in refs)) throw new Error('node not executed: ' + name);
      return { first: () => refs[name] };
    };
    const source = testCase.expr
      ? 'return (' + node.parameters.responseBody.replace(/^=\{\{/, '').replace(/\}\}$/, '') + ');'
      : node.parameters.jsCode;
    const fn = new (Object.getPrototypeOf(async function () {}).constructor)('$input', '$', source);
    try {
      const input = testCase.input || [];
      const output = await fn.call({}, { all: () => input, first: () => input[0] }, lookup);
      results.push({ ok: true, output });
    } catch (error) {
      results.push({ ok: false, error: String(error && error.message || error) });
    }
  }
  process.stdout.write(JSON.stringify(results));
})();
"""


def run_nodes(cases: list[dict]) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        raise unittest.SkipTest("Node is required to execute the committed Code-node JavaScript")
    with tempfile.TemporaryDirectory() as temp:
        script = Path(temp) / "harness.js"
        script.write_text(HARNESS, encoding="utf-8")
        cases_path = Path(temp) / "cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        completed = subprocess.run([node, str(script), str(WORKFLOW), str(cases_path)], capture_output=True, text=True,
                                   timeout=60, check=False)
    if completed.returncode != 0:
        raise AssertionError(completed.stderr[-2000:])
    return json.loads(completed.stdout)


def downstream(workflow: dict, start: str, output: int | None = None) -> set[str]:
    connections = workflow["connections"]
    frontier = []
    for index, links in enumerate(connections.get(start, {}).get("main", [])):
        if output is None or index == output:
            frontier.extend(link["node"] for link in links)
    seen: set[str] = set()
    while frontier:
        name = frontier.pop()
        if name in seen:
            continue
        seen.add(name)
        for links in connections.get(name, {}).get("main", []):
            frontier.extend(link["node"] for link in links)
    return seen


def webhook_item(body, headers=None) -> dict:
    return {"json": {"headers": {"content-type": "application/json", **(headers or {})}, "body": body, "query": {},
                     "params": {}}}


def drive_file(name: str, data: bytes, **extra) -> dict:
    item = {"id": "CLOUDFILE" + hashlib.md5(name.encode()).hexdigest()[:10], "name": name,
            "mimeType": "application/pdf", "parents": [FOLDER], "size": str(len(data)),
            "md5Checksum": hashlib.md5(data).hexdigest(), "sha256Checksum": hashlib.sha256(data).hexdigest(),
            "trashed": False, "appProperties": {"x": "dropped"}}
    item.update(extra)
    return item


def page(files: list[dict], token: str | None = None, incomplete: bool = False, status: int = 200) -> dict:
    body = {"files": files, "incompleteSearch": incomplete}
    if token:
        body["nextPageToken"] = token
    return {"json": {"statusCode": status, "body": body, "headers": {}}}


ABOUT = {"statusCode": 200, "body": {"user": {"emailAddress": READER}}, "headers": {}}
VALIDATED = {"route": "OK", "nonce": NONCE, "folder_id": FOLDER}
YEAR_READS = ("Get Account For Year", "Open Parent Folder", "Look For Year Folder", "List Year Folder")


def core_accepts(response: dict, *, year: str | None = None, parent: str = FOLDER, way: str = "{YYYY}") -> dict:
    """The Python Core's own checks of the answer to a question for `year` (None: the fixed folder)."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        cfg = bridge.NativeConfig(
            mode=bridge.MODE_UAT_SYNTHETIC, state_path=root / "s.sqlite", archive_root=root / "a",
            named_archive_root=root / "n", temp_root=root / "t", outbox_root=root / "o",
            drive=bridge.NativeDriveSettings(parent_folder_id=parent, year_folder_path=way,
                                             synced_parent_folder=root / "y", bills_in_parent_until_year="2026"),
            gmail=bridge.NativeGmailSettings(account="s@example.com", to=("r@example.com",), subject_prefix="EG"),
            max_drive_uploads=1, max_gmail_sends=1, synthetic_root=root / "p",
            daily=bridge.NativeDailySettings(runs_root=root / "r", drive_reader_account=READER, n8n_port=5678,
                                             token_file=root / "k", header_name="X-EnergyGrid-Monitor-Key",
                                             verify_window_minutes=20, verify_poll_seconds=60,
                                             run_deadline_minutes=75))
        return bridge.record_remote_listing(cfg, NONCE, response, "2026-10-20T03:30:00Z", year=year)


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
        self.assertEqual(("none", "none", False), (workflow["settings"]["saveDataSuccessExecution"],
                                                  workflow["settings"]["saveDataErrorExecution"],
                                                  workflow["settings"]["saveManualExecutions"]))
        self.assertIsNone(workflow["staticData"])
        self.assertEqual({}, workflow["pinData"])
        for node in workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
            self.assertIn(node["type"], ALLOWED_TYPES, node["name"])
        self.assertNotRegex(self.raw, r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
        self.assertTrue(self.raw.isascii())

    def test_authenticated_fixed_path_webhook_with_response_node(self) -> None:
        hooks = [node for node in self.workflow["nodes"] if node["type"] == "n8n-nodes-base.webhook"]
        self.assertEqual(1, len(hooks))
        self.assertEqual({"httpMethod": "POST", "path": "xb-energygrid-drive-verify-v1", "authentication": "headerAuth",
                          "responseMode": "responseNode", "options": {}}, hooks[0]["parameters"])

    def test_only_read_only_google_gets_with_no_retry_and_no_redirect(self) -> None:
        http = [node for node in self.workflow["nodes"] if node["type"] == "n8n-nodes-base.httpRequest"]
        self.assertEqual({"Get Drive Account", "List Fixed Folder", *YEAR_READS}, {node["name"] for node in http})
        urls = set()
        for node in http:
            params = node["parameters"]
            urls.add(params["url"])
            self.assertEqual("GET", params["method"])
            self.assertEqual(("predefinedCredentialType", "googleDriveOAuth2Api"),
                             (params["authentication"], params["nodeCredentialType"]))
            # Read-only GETs: bounded retry is safe (official n8n HTTP node guidance); failures still answer.
            self.assertEqual((True, 3, 5000), (node["retryOnFail"], node["maxTries"], node["waitBetweenTries"]))
            self.assertEqual("continueErrorOutput", node["onError"])
            self.assertIs(False, params["options"]["redirect"]["redirect"]["followRedirects"])
            self.assertTrue(params["options"]["response"]["response"]["neverError"])
            self.assertGreater(params["options"]["timeout"], 0)
        self.assertEqual({"https://www.googleapis.com/drive/v3/about", "https://www.googleapis.com/drive/v3/files",
                          "={{ 'https://www.googleapis.com/drive/v3/files/' + "
                          "encodeURIComponent($('Plan Year Folder').first().json.parent_folder_id) }}"}, urls)
        raw = json.dumps([node for node in self.workflow["nodes"] if node["type"] != "n8n-nodes-base.stickyNote"]).lower()
        # The one word with "permissions" is a reason that Google gives, read in Pick Year Folder. No call may have it.
        self.assertEqual(1, raw.count("permissions"))
        raw = raw.replace("only('insufficientfilepermissions')", "")
        for marker in ("upload", "permissions", "/copy", "generateids", "/trash"):
            self.assertFalse(marker in raw, marker)

    def test_listing_query_is_the_fixed_folder_never_request_input(self) -> None:
        params = {p["name"]: p["value"] for p in self.nodes["List Fixed Folder"]["parameters"]["queryParameters"]["parameters"]}
        self.assertEqual("={{ \"'\" + $('Validate Verify Request').first().json.folder_id + \"' in parents and trashed = false\" }}",
                         params["q"])
        self.assertEqual(("true", "true", "1000"), (params["supportsAllDrives"], params["includeItemsFromAllDrives"],
                                                    params["pageSize"]))
        self.assertIn("sha256Checksum", params["fields"])
        self.assertIn("incompleteSearch", params["fields"])
        self.assertIn("const FOLDER_ID = 'REPLACE_WITH_DRIVE_FOLDER_ID';", self.nodes["Validate Verify Request"]["parameters"]["jsCode"])
        pagination = self.nodes["List Fixed Folder"]["parameters"]["options"]["pagination"]["pagination"]
        self.assertEqual({"paginationMode": "updateAParameterInEachRequest",
                          "parameters": {"parameters": [{"type": "qs", "name": "pageToken",
                                                         "value": "={{ $response.body.nextPageToken }}"}]},
                          "paginationCompleteWhen": "other", "completeExpression": "={{ !$response.body.nextPageToken }}",
                          "limitPagesFetched": True, "maxRequests": 20, "requestInterval": 200}, pagination)

    def test_the_year_searches_ask_for_what_is_checked_and_list_like_the_fixed_folder(self) -> None:
        def params(name: str) -> dict:
            return {p["name"]: p["value"] for p in self.nodes[name]["parameters"]["queryParameters"]["parameters"]}

        self.assertEqual({"fields": "id,mimeType,trashed", "supportsAllDrives": "false"}, params("Open Parent Folder"))
        self.assertEqual({
            "q": "={{ $('Plan Year Folder').first().json.query }}", "corpora": "user", "spaces": "drive",
            "supportsAllDrives": "false", "includeItemsFromAllDrives": "false", "pageSize": "1000",
            "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,parents,trashed,capabilities(canAddChildren))",
        }, params("Look For Year Folder"))
        self.assertEqual({**params("List Fixed Folder"),
                          "q": "={{ \"'\" + $('Pick Year Folder').first().json.folder_id + \"' in parents and trashed = false\" }}"},
                         params("List Year Folder"))
        self.assertEqual(self.nodes["List Fixed Folder"]["parameters"]["options"],
                         self.nodes["List Year Folder"]["parameters"]["options"])

    def test_every_path_ends_in_a_response(self) -> None:
        responders = {name for name, node in self.nodes.items() if node["type"] == "n8n-nodes-base.respondToWebhook"}
        for name in self.nodes:
            if name in responders or self.nodes[name]["type"] == "n8n-nodes-base.stickyNote":
                continue
            with self.subTest(node=name):
                self.assertTrue(downstream(self.workflow, name) & responders)
        self.assertEqual({"respondWith": "noData", "options": {"responseCode": 404}},
                         self.nodes["Respond Not Found"]["parameters"])
        self.assertEqual({"Respond Not Found"}, downstream(self.workflow, "Request Is Proxied", 0))
        for name in ("Get Drive Account", "List Fixed Folder", "Assemble Listing"):
            self.assertEqual({"Respond Google Unavailable"}, downstream(self.workflow, name, 1), name)
        for name in (*YEAR_READS, "Pick Year Folder", "Assemble Year Listing"):
            self.assertEqual({"Respond Year Answer"}, downstream(self.workflow, name, 1), name)
        self.assertEqual({"Respond Bounded Failure"}, downstream(self.workflow, "Plan Year Folder", 1))

    def test_fixed_respond_nodes_return_structured_5xx(self) -> None:
        nonce = {"Validate Verify Request": {"json": VALIDATED}}
        cases = [{"node": "Respond Google Unavailable", "expr": True, "refs": nonce}, {"node": "Respond Bounded Failure", "expr": True}]
        unavailable, failed = (result["output"] for result in run_nodes(cases))
        self.assertEqual({"schema": "energygrid.drive_verify.response.v1", "nonce": NONCE, "outcome": "GOOGLE_UNAVAILABLE"},
                         unavailable)
        self.assertEqual(502, self.nodes["Respond Google Unavailable"]["parameters"]["options"]["responseCode"])
        self.assertEqual({"schema": "energygrid.drive_verify.response.v1", "outcome": "FAILED"}, failed)
        self.assertEqual(500, self.nodes["Respond Bounded Failure"]["parameters"]["options"]["responseCode"])


class CodeNodeTests(unittest.TestCase):
    def validate(self, body, headers=None) -> dict:
        result = run_nodes([{"node": "Validate Verify Request", "input": [webhook_item(body, headers)]}])[0]
        self.assertTrue(result["ok"], result)
        return result["output"][0]["json"]

    def test_valid_request_routes_with_the_fixed_folder(self) -> None:
        out = self.validate({"schema": "energygrid.drive_verify.request.v1", "nonce": NONCE})
        self.assertEqual({"route": "OK", "nonce": NONCE, "folder_id": FOLDER}, out)

    def test_proxy_marked_requests_are_not_found(self) -> None:
        for header in PROXY_HEADERS:
            with self.subTest(header=header):
                out = self.validate({"schema": "energygrid.drive_verify.request.v1", "nonce": NONCE}, {header: "1"})
                self.assertEqual({"route": "NOT_FOUND"}, out)

    def test_malformed_requests_are_refused(self) -> None:
        good = {"schema": "energygrid.drive_verify.request.v1", "nonce": NONCE}
        for body in (None, [], {}, {**good, "q": "name contains 'x'"}, {**good, "nonce": "XYZ"},
                     {**good, "nonce": NONCE.upper()}, {**good, "schema": "other"}, {"nonce": NONCE}):
            with self.subTest(body=body):
                out = self.validate(body)
                self.assertEqual(("REFUSED", 422, "EG_VERIFY_REQUEST_INVALID"),
                                 (out["route"], out["response_code"], out["response"]["reason"]))

    def assemble(self, pages: list[dict], about: dict = ABOUT) -> dict:
        result = run_nodes([{"node": "Assemble Listing", "input": pages,
                             "refs": {"Validate Verify Request": {"json": VALIDATED},
                                      "Get Drive Account": {"json": about}}}])[0]
        self.assertTrue(result["ok"], result)
        return result["output"][0]["json"]

    def test_single_page_is_complete_and_accepted_by_the_core(self) -> None:
        out = self.assemble([page([drive_file("A.pdf", b"%PDF a"), drive_file("B.pdf", b"%PDF b")])])
        self.assertEqual(200, out["response_code"])
        response = out["response"]
        self.assertEqual((True, 1, False, False, READER), (response["complete"], response["pages"],
                                                           response["incomplete_search"],
                                                           response["next_page_token_present"],
                                                           response["reader_account"]))
        self.assertNotIn("appProperties", response["files"][0], "only the listed fields pass through")
        listing = core_accepts(response)
        self.assertEqual(2, len(listing["files"]))
        self.assertEqual(hashlib.sha256(b"%PDF a").hexdigest(), listing["files"][0]["sha256Checksum"])

    def test_multi_page_listing_is_concatenated(self) -> None:
        out = self.assemble([page([drive_file("A.pdf", b"a")], token="T1"), page([drive_file("B.pdf", b"b")])])
        self.assertEqual((True, 2, 2), (out["response"]["complete"], out["response"]["pages"], len(out["response"]["files"])))
        core_accepts(out["response"])

    def test_page_cap_or_incomplete_search_is_never_complete_and_the_core_refuses(self) -> None:
        capped = [page([drive_file(f"F{i}.pdf", b"x")], token=f"T{i}") for i in range(20)]
        for name, pages in (("page cap reached", capped),
                            ("incomplete search", [page([drive_file("A.pdf", b"a")], incomplete=True)])):
            with self.subTest(case=name):
                response = self.assemble(pages)["response"]
                self.assertIs(False, response["complete"])
                with self.assertRaises(bridge.NativeRefusal) as caught:
                    core_accepts(response)
                self.assertEqual("EG_DRIVE_LISTING_INCOMPLETE", caught.exception.support_ref)

    def test_google_errors_are_unavailable_never_a_listing(self) -> None:
        for name, pages, about in (
                ("page error", [page([], status=403)], ABOUT),
                ("about error", [page([])], {"statusCode": 401, "body": {}, "headers": {}}),
                ("no files array", [{"json": {"statusCode": 200, "body": {}, "headers": {}}}], ABOUT)):
            with self.subTest(case=name):
                out = self.assemble(pages, about)
                self.assertEqual((502, "GOOGLE_UNAVAILABLE"), (out["response_code"], out["response"]["outcome"]))
                self.assertNotIn("files", out["response"])


# One question through every step, as n8n 3.6.4 runs them. Google is a made-up Drive: it answers the workflow's own
# searches from a list of files, so a wrong search finds the wrong files. A Code step that n8n could not run (no free
# runner, too slow) hands its input on as if it were the result; one that throws uses its error output.
WALK = runtime.RUNNER_JS + r"""
const fs = require('fs');
const [workflowPath, casesPath] = process.argv.slice(2);
const wf = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const byName = Object.fromEntries(wf.nodes.map((node) => [node.name, node]));
const evaluate = (value, $json, $) => typeof value === 'string' && value.startsWith('=')
  ? new Function('$json', '$', 'return (' + value.slice(1).trim().replace(/^\{\{/, '').replace(/\}\}$/, '') + ')')($json, $) : value;
const matches = (q) => new Function('f', 'return ' + q
  .replace(/'([^']*)' in parents/g, "(f.parents || []).includes('$1')")
  .replace(/\b(name|mimeType) = '([^']*)'/g, "f.$1 === '$2'")
  .replace(/\btrashed = false/g, '!f.trashed').replace(/ and /g, ' && ').replace(/ or /g, ' || '));
function google(c, url, query) {
  const path = url.replace('https://www.googleapis.com/drive/v3/', '');
  const missing = { statusCode: 404, body: { error: { code: 404, errors: [{ domain: 'global', reason: 'notFound' }] } } };
  if (path === 'about') return [{ statusCode: 200, body: { user: { emailAddress: c.reader } } }];
  if (path !== 'files') {
    const found = c.drive.find((f) => f.id === decodeURIComponent(path.replace('files/', '')));
    return [found ? { statusCode: 200, body: found } : missing];
  }
  // As Google does: a search inside a folder this account cannot see is "not found", never an empty list.
  if (!query.q) return [{ statusCode: 200, body: { files: c.drive, incompleteSearch: false } }];
  if ([...query.q.matchAll(/'([^']*)' in parents/g)].some(([, id]) => !c.drive.some((f) => f.id === id))) return [missing];
  const files = c.drive.filter(matches(query.q)), size = c.page_size || Number(query.pageSize), pages = [];
  do pages.push({ statusCode: 200, body: { files: files.splice(0, size), incompleteSearch: false } }); while (files.length);
  pages.slice(0, -1).forEach((page, index) => { page.body.nextPageToken = 'T' + index; });
  return pages;
}
async function walk(c) {
  const out = {}, calls = [];
  const $ = (name) => { if (!(name in out)) throw new Error('not executed: ' + name);
    return { first: () => out[name].flat()[0], all: () => out[name].flat() }; };
  const run = async (node, items) => {
    const p = node.parameters, json = items[0].json, kind = node.type.split('.').pop();
    if ((c.not_run || []).includes(node.name)) throw Object.assign(new Error('no runner'), { notRun: true });
    if ((c.throws || []).includes(node.name)) throw new Error('made-up');
    if (kind === 'webhook') return [items];
    if (kind === 'code') {
      let code = p.jsCode;
      for (const [from, to] of Object.entries(c.replace || {})) code = code.split(from).join(to);
      return [await runCodeStep(code, { $input: { all: () => items, first: () => items[0] }, $ })];
    }
    if (kind === 'if') {
      const [rule] = p.conditions.conditions;
      return evaluate(rule.leftValue, json, $) === evaluate(rule.rightValue, json, $) ? [items, []] : [[], items];
    }
    if (kind === 'httpRequest') {
      const query = Object.fromEntries(p.queryParameters.parameters.map((q) => [q.name, evaluate(q.value, json, $)]));
      const url = evaluate(p.url, json, $);
      calls.push([p.method, url, ...(query.q ? [query.q] : [])]);
      let pages = (c.answers || {})[node.name] || google(c, url, query);
      if (!p.options.pagination) pages = pages.slice(0, 1);
      return [pages.map((page) => ({ json: { headers: {}, ...page } }))];
    }
    throw new Error('unknown step type ' + kind);
  };
  let name = 'Drive Verify Webhook', items = [{ json: { headers: c.headers || {}, body: c.body } }];
  while (name) {
    const node = byName[name];
    if (node.type.endsWith('.respondToWebhook')) {
      const p = node.parameters;
      return { calls, by: name, code: evaluate(p.options.responseCode, items[0].json, $),
        body: p.respondWith === 'noData' ? null : evaluate(p.responseBody, items[0].json, $) };
    }
    try { out[name] = await run(node, items); } catch (error) {
      if (!node.onError) return { calls, by: 'n8n: ' + name + ' stopped the run', code: 500, body: null };
      out[name] = error.notRun ? [items] : [[], [{ json: { error: String(error.message) } }]];
    }
    const index = out[name].findIndex((group) => group && group.length);
    const [next] = (wf.connections[name] || { main: [] }).main[index] || [];
    items = out[name][index];
    name = next && next.node;
  }
  return { calls, by: 'nothing answered', code: null, body: null };
}
(async () => {
  const results = [];
  for (const c of JSON.parse(fs.readFileSync(casesPath, 'utf8'))) results.push(await walk(c));
  process.stdout.write(JSON.stringify(results));
})();
"""

FILES_URL = "https://www.googleapis.com/drive/v3/files"
ABOUT_URL = "https://www.googleapis.com/drive/v3/about"
FOLDER_TYPE = "application/vnd.google-apps.folder"
PARENT = "MADEUPPARENT01"
YEAR_2027 = "MADEUPYEAR2027"
UNAVAILABLE = {"schema": "energygrid.drive_verify.response.v2", "nonce": NONCE, "outcome": "GOOGLE_UNAVAILABLE"}


def folder(file_id: str, name: str, parent: str | None, *, may_add: bool = True, **extra) -> dict:
    return {"id": file_id, "name": name, "mimeType": FOLDER_TYPE, "trashed": False,
            "parents": [parent] if parent else [], "capabilities": {"canAddChildren": may_add}, **extra}


def bill(name: str, parent: str) -> dict:
    return drive_file(name, name.encode(), parents=[parent])


HOLDER = folder(PARENT, "Made-up Bills", None)
JAN = bill("JAN 2027 - EnergyGrid - Tenant Bill - INV-EXAMPLE-0001.pdf", YEAR_2027)
FEB = bill("FEB 2027 - EnergyGrid - Tenant Bill - INV-EXAMPLE-0002.pdf", YEAR_2027)
LOOSE = bill("DEC 2026 - EnergyGrid - Tenant Bill - INV-EXAMPLE-0000.pdf", PARENT)
DRIVE = [HOLDER, folder(YEAR_2027, "2027", PARENT), JAN, FEB, LOOSE]
PASSED = ("id", "name", "mimeType", "parents", "size", "md5Checksum", "sha256Checksum", "trashed")


def question(year="2027", **extra) -> dict:
    return {"schema": "energygrid.drive_verify.request.v2", "nonce": NONCE, "year": year, **extra}


def google_error(status: int, reason: str) -> list[dict]:
    return [{"statusCode": status, "body": {"error": {"code": status, "errors": [{"domain": "x", "reason": reason}]}}}]


def google_files(files: list[dict], **extra) -> list[dict]:
    return [{"statusCode": 200, "body": {"files": files, "incompleteSearch": False, **extra}}]


def walk(cases: list[dict], way: str = "{YYYY}") -> list[dict]:
    settings = {"REPLACE_WITH_YEARS_PARENT_FOLDER_ID": PARENT, "REPLACE_WITH_YEAR_FOLDER_PATH": way}
    node = shutil.which("node")
    if node is None:
        raise AssertionError("Node is required: these tests run the committed steps and may not be skipped")
    with tempfile.TemporaryDirectory() as temp:
        script, data = Path(temp) / "walk.js", Path(temp) / "cases.json"
        script.write_text(WALK, encoding="utf-8")
        data.write_text(json.dumps([{"reader": READER, "drive": DRIVE, "replace": settings, **case} for case in cases]),
                        encoding="utf-8")
        done = subprocess.run([node, str(script), str(WORKFLOW), str(data)], capture_output=True, encoding="utf-8",
                              timeout=120, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-2000:])
    return json.loads(done.stdout)


class OldQuestionTests(unittest.TestCase):
    """A question of version 1: the program asks it for the bills that lie loose in the fixed folder, and so do earlier copies."""

    body = {"schema": "energygrid.drive_verify.request.v1", "nonce": NONCE}
    bills = [drive_file("A.pdf", b"a"), drive_file("B.pdf", b"b")]
    drive = [folder(FOLDER, "Made-up Bills", None), *bills, LOOSE]

    def test_the_answer_and_the_calls_are_the_same_key_by_key(self) -> None:
        (got,) = walk([{"body": self.body, "drive": self.drive, "replace": {}, "page_size": 1}])
        self.assertEqual([["GET", ABOUT_URL], ["GET", FILES_URL, f"'{FOLDER}' in parents and trashed = false"]],
                         got["calls"])
        self.assertEqual((200, "Respond With Answer"), (got["code"], got["by"]))
        self.assertEqual({
            "schema": "energygrid.drive_verify.response.v1", "nonce": NONCE, "folder_id": FOLDER, "reader_account": READER,
            "complete": True, "pages": 2, "incomplete_search": False, "next_page_token_present": False,
            "files": [{key: item[key] for key in PASSED} for item in self.bills]}, got["body"])

    def test_the_other_answers_are_the_same(self) -> None:
        old = "energygrid.drive_verify.response.v1"
        unavailable = (502, {"schema": old, "nonce": NONCE, "outcome": "GOOGLE_UNAVAILABLE"})
        cases = {
            "Google says no": ({"answers": {"List Fixed Folder": google_error(404, "notFound")}}, unavailable),
            "Google does not answer": ({"throws": ["Get Drive Account"]}, unavailable),
            "the check of the question fails": ({"throws": ["Validate Verify Request"]},
                                                (500, {"schema": old, "outcome": "FAILED"})),
            "from outside": ({"headers": {"cf-ray": "1"}}, (404, None)),
            "with a year": ({"body": {**self.body, "year": "2027"}},
                            (422, {"schema": old, "outcome": "REFUSED", "reason": "EG_VERIFY_REQUEST_INVALID"})),
        }
        for (name, (_, expected)), got in zip(cases.items(), walk([{"body": self.body, "drive": self.drive, **case}
                                                                   for case, _ in cases.values()])):
            with self.subTest(case=name):
                self.assertEqual(expected, (got["code"], got["body"]))


class YearQuestionTests(unittest.TestCase):
    """A question of version 2 carries a year. The workflow finds the folder of that year."""

    head = {"schema": "energygrid.drive_verify.response.v2", "nonce": NONCE, "year": "2027", "parent_folder_id": PARENT,
            "year_folder_path": "{YYYY}", "reader_account": READER}

    def assert_waits(self, cause: str, got: dict, **changed) -> None:
        self.assertEqual((200, {**self.head, **changed, "folder_ready": False, "cause": cause}), (got["code"], got["body"]))

    def test_the_folder_of_the_year_comes_with_its_whole_list(self) -> None:
        for size, pages in ((1000, 1), (1, 2)):
            with self.subTest(files_per_page=size):
                (got,) = walk([{"body": question(), "page_size": size}])
                self.assertEqual((200, {
                    **self.head, "folder_ready": True, "folder_id": YEAR_2027, "complete": True, "pages": pages,
                    "incomplete_search": False, "next_page_token_present": False,
                    "files": [{key: item[key] for key in PASSED} for item in (JAN, FEB)]}), (got["code"], got["body"]))

    def test_the_program_takes_each_answer_for_what_it_says(self) -> None:
        way = "{YYYY}/03 Bills"
        deep = [HOLDER, folder("MADEUPLEVEL001", "2027", PARENT), folder(YEAR_2027, "03 Bills", "MADEUPLEVEL001"), JAN]
        (one,), (two,) = walk([{"body": question()}]), walk([{"body": question(), "drive": deep}], way=way)
        for got, down, names in ((one, "{YYYY}", [JAN["name"], FEB["name"]]), (two, way, [JAN["name"]])):
            with self.subTest(way=down):
                listing = core_accepts(got["body"], year="2027", parent=PARENT, way=down)
                self.assertEqual((YEAR_2027, "2027", names),
                                 (listing["folder_id"], listing["year"], [item["name"] for item in listing["files"]]))
        waits = {"PARENT_NOT_OPEN": [], "FOLDER_MISSING": [HOLDER],
                 "FOLDER_TWICE": [*DRIVE, folder("MADEUPYEARTWO1", "2027", PARENT)],
                 "FOLDER_READ_ONLY": [HOLDER, folder(YEAR_2027, "2027", PARENT, may_add=False)]}
        self.assertEqual(set(waits), bridge.YEAR_FOLDER_CAUSES)
        for cause, got in zip(waits, walk([{"body": question(), "drive": drive} for drive in waits.values()])):
            with self.subTest(cause=cause):
                with self.assertRaises(bridge.YearFolderNotReady) as caught:
                    core_accepts(got["body"], year="2027", parent=PARENT)
                self.assertEqual((cause, "2027"), (caught.exception.cause, caught.exception.year))

    def test_the_searches_are_built_from_the_fixed_parent_and_way_down(self) -> None:
        look = "mimeType = 'application/vnd.google-apps.folder' and trashed = false and "
        (one,), (two,) = walk([{"body": question()}]), walk([{"body": question()}], way="Year {YYYY}/03 Bills")
        self.assertEqual([["GET", ABOUT_URL], ["GET", f"{FILES_URL}/{PARENT}"],
                          ["GET", FILES_URL, f"{look}(('{PARENT}' in parents and name = '2027'))"],
                          ["GET", FILES_URL, f"'{YEAR_2027}' in parents and trashed = false"]], one["calls"])
        self.assertEqual(["GET", FILES_URL, f"{look}(('{PARENT}' in parents and name = 'Year 2027') or name = '03 Bills')"],
                         two["calls"][2])

    def test_a_way_down_of_several_folders(self) -> None:
        other_year = [folder("MADEUPLEVEL000", "2026", PARENT), folder("MADEUPOTHER001", "03 Bills", "MADEUPLEVEL000")]
        level = [HOLDER, *other_year, folder("MADEUPLEVEL001", "2027", PARENT)]
        way = "{YYYY}/03 Bills"
        ready, missing = walk([{"body": question(), "drive": [*level, folder(YEAR_2027, "03 Bills", "MADEUPLEVEL001"), JAN]},
                               {"body": question(), "drive": level}], way=way)
        self.assertEqual((True, YEAR_2027, way, [JAN["name"]]),
                         (ready["body"]["folder_ready"], ready["body"]["folder_id"], ready["body"]["year_folder_path"],
                          [item["name"] for item in ready["body"]["files"]]))
        # The folder of the same name inside another year is never taken.
        self.assert_waits("FOLDER_MISSING", missing, year_folder_path=way)

    def test_only_the_exact_name_of_each_level_counts(self) -> None:
        # The one search finds the folders of every level, so the folder of the second level can turn up in the parent too.
        way, stray = "{YYYY}/03 Bills", folder("MADEUPSTRAY001", "03 Bills", PARENT)
        year = [folder("MADEUPLEVEL001", "2027", PARENT), folder(YEAR_2027, "03 Bills", "MADEUPLEVEL001")]
        ready, missing = walk([{"body": question(), "drive": [HOLDER, stray, *year, JAN]},
                               {"body": question(), "drive": [HOLDER, stray]}], way=way)
        self.assertEqual((True, YEAR_2027), (ready["body"]["folder_ready"], ready["body"].get("folder_id")), ready["body"])
        self.assert_waits("FOLDER_MISSING", missing, year_folder_path=way)

    def test_a_folder_that_is_not_ready_has_one_cause_and_no_list(self) -> None:
        cases = {
            "no folder of that year": ("FOLDER_MISSING", {"drive": [HOLDER, LOOSE]}),
            "only elsewhere in Drive": ("FOLDER_MISSING", {"answers": {"Look For Year Folder": google_files(
                [folder(YEAR_2027, "2027", "MADEUPELSEWHERE")])}}),
            "only other things of that name": ("FOLDER_MISSING", {"answers": {"Look For Year Folder": google_files(
                [bill("2027", PARENT), folder(YEAR_2027, "2027", PARENT, trashed=True)])}}),
            "in the trash": ("FOLDER_MISSING", {"drive": [HOLDER, folder(YEAR_2027, "2027", PARENT, trashed=True)]}),
            "a file of that name": ("FOLDER_MISSING", {"drive": [HOLDER, bill("2027", PARENT)]}),
            "two of them": ("FOLDER_TWICE", {"drive": [*DRIVE, folder("MADEUPYEARTWO1", "2027", PARENT)]}),
            "may only read": ("FOLDER_READ_ONLY", {"drive": [HOLDER, folder(YEAR_2027, "2027", PARENT, may_add=False)]}),
            "parent not shared": ("PARENT_NOT_OPEN", {"drive": DRIVE[1:]}),
            "parent in the trash": ("PARENT_NOT_OPEN", {"drive": [{**HOLDER, "trashed": True}, *DRIVE[1:]]}),
            "parent is a file": ("PARENT_NOT_OPEN", {"drive": [{**HOLDER, "mimeType": "application/pdf"}, *DRIVE[1:]]}),
            "no right to the parent": ("PARENT_NOT_OPEN", {"answers": {
                "Open Parent Folder": google_error(403, "insufficientFilePermissions")}}),
        }
        for (name, (cause, _)), got in zip(cases.items(), walk([{"body": question(), **case}
                                                                for _, case in cases.values()])):
            with self.subTest(case=name):
                self.assert_waits(cause, got)
                self.assertLessEqual(len(got["calls"]), 3, "the files are not listed")

    def test_a_fault_at_google_is_unavailable_and_never_a_cause(self) -> None:
        faults = {
            "asked too often": google_error(403, "userRateLimitExceeded"),
            "asked too often by all": google_error(403, "rateLimitExceeded"),
            "asked too often today": google_error(403, "dailyLimitExceeded"),
            "login without the right": google_error(403, "insufficientPermissions"),
            "login ended": google_error(401, "authError"),
            "429": google_error(429, "rateLimitExceeded"),
            "500": google_error(500, "backendError"),
            "404 without a reason": [{"statusCode": 404, "body": {}}],
            "no body": [{"statusCode": 200}],
            "another shape": [{"statusCode": 200, "body": {"kind": "x"}}],
            "500 with a list": [{"statusCode": 500, "body": {"files": []}}],
        }
        parents = {**faults, "another folder": [{"statusCode": 200, "body": DRIVE[1]}],
                   "a second reason": [{"statusCode": 403, "body": {"error": {"errors": [
                       {"reason": "insufficientFilePermissions"}, {"reason": "rateLimitExceeded"}]}}}],
                   # Google's reason counts only together with its own status.
                   "500 that says not found": google_error(500, "notFound"),
                   "500 that says no right": google_error(500, "insufficientFilePermissions"),
                   "no word what it is": [{"statusCode": 200, "body": {"id": PARENT, "trashed": False}}]}
        searches = {
            **faults, "not found": google_error(404, "notFound"),
            "incomplete search": google_files([], incompleteSearch=True),
            "incomplete search with the folder": google_files([DRIVE[1]], incompleteSearch=True),
            "a next page": google_files([], nextPageToken="T1"),
            "an entry without a name": google_files([{"id": YEAR_2027}]),
            "right to add files not told": google_files([{**DRIVE[1], "capabilities": {}}]),
        }
        cases = [(step, name, answer) for step, answers in {
            "Get Account For Year": faults, "Open Parent Folder": parents, "Look For Year Folder": searches,
            "List Year Folder": faults}.items() for name, answer in answers.items()]
        for (step, name, _), got in zip(cases, walk([{"body": question(), "answers": {step: answer}}
                                                     for step, _, answer in cases])):
            with self.subTest(step=step, fault=name):
                self.assertEqual((502, UNAVAILABLE), (got["code"], got["body"]))

    def test_a_list_that_is_cut_short_is_never_complete(self) -> None:
        lists = {"incomplete search": (google_files([JAN], incompleteSearch=True), (True, False)),
                 "more than 20 pages": (google_files([JAN], nextPageToken="T") * 20, (False, True))}
        for (name, (_, flags)), got in zip(lists.items(), walk([{"body": question(), "answers": {"List Year Folder": pages}}
                                                                for pages, _ in lists.values()])):
            with self.subTest(case=name):
                self.assertEqual((200, False, *flags), (got["code"], got["body"]["complete"], got["body"]["incomplete_search"],
                                                        got["body"]["next_page_token_present"]))

    def test_no_step_that_fails_ends_in_a_cause_or_without_an_answer(self) -> None:
        nodes = json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]
        steps = [node["name"] for node in nodes if node["type"] == "n8n-nodes-base.code" and node["name"] != "Assemble Listing"]
        self.assertEqual({"Validate Verify Request", "Plan Year Folder", "Pick Year Folder", "Assemble Year Listing"},
                         set(steps))
        faults = [("throws", step) for step in (*YEAR_READS, *steps)] + [("not_run", step) for step in steps]
        for (fault, step), got in zip(faults, walk([{"body": question(), fault: [step]} for fault, step in faults])):
            with self.subTest(fault=fault, step=step):
                self.assertIn((got["code"], (got["body"] or {}).get("outcome")), ((502, "GOOGLE_UNAVAILABLE"), (500, "FAILED")))
                self.assertNotIn("folder_ready", got["body"])

    def test_the_question_can_only_carry_a_year(self) -> None:
        good = question()
        years = ("27", "20270", "1999", "2127", 2027, None, ["2027"], "2027\n", " 2027", "2027' or name = 'x", "{YYYY}")
        bodies = [question(folder_id=PARENT), question(parent_folder_id=PARENT), question(year_folder_path="{YYYY}"),
                  question(q="x"), *map(question, years), {**good, "nonce": NONCE.upper()}, {**good, "nonce": None},
                  {k: v for k, v in good.items() if k != "nonce"}, {k: v for k, v in good.items() if k != "year"},
                  {**good, "schema": "energygrid.drive_verify.request.v3"}, [good]]
        for body, got in zip(bodies, walk([{"body": body} for body in bodies])):
            with self.subTest(body=body):
                self.assertEqual((422, "EG_VERIFY_REQUEST_INVALID", []),
                                 (got["code"], got["body"]["reason"], got["calls"]))
        (outside,) = walk([{"body": good, "headers": {"CF-Ray": "1"}}])
        self.assertEqual((404, None, []), (outside["code"], outside["body"], outside["calls"]))

    def test_settings_that_are_missing_or_wrong_ask_google_nothing(self) -> None:
        ways = ("Bills", "", "/{YYYY}", "{YYYY}/", "{YYYY}/../x", "{YYYY}//x", "{YYYY}/x ", "{YYYY}/O'x", "a/b/c/d/{YYYY}",
                "{YYYY}\\x")
        got = {"not filled in": walk([{"body": question(), "replace": {}}])[0],
               "parent not filled in": walk([{"body": question(), "replace": {"REPLACE_WITH_YEAR_FOLDER_PATH": "{YYYY}"}}])[0],
               "parent is no id": walk([{"body": question(), "replace": {
                   "REPLACE_WITH_YEARS_PARENT_FOLDER_ID": "x or y or z", "REPLACE_WITH_YEAR_FOLDER_PATH": "{YYYY}"}}])[0],
               **{way: walk([{"body": question()}], way=way.replace("\\", "\\\\").replace("'", "\\'"))[0] for way in ways}}
        for name, answer in got.items():
            with self.subTest(settings=name):
                self.assertEqual((500, "Respond Bounded Failure", []), (answer["code"], answer["by"], answer["calls"]))

    def test_every_step_reads_the_good_output_of_an_earlier_step(self) -> None:
        workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        read = [(node["name"], earlier) for node in workflow["nodes"]
                for earlier in sorted(set(re.findall(r"\$\('([^']+)'\)", str(node["parameters"]).replace("\\'", "'"))))]
        self.assertIn(("Pick Year Folder", "Open Parent Folder"), read)
        for step, earlier in read:
            with self.subTest(step=step, reads=earlier):
                self.assertEqual(0, runtime.nearest_output(workflow, step, earlier))


if __name__ == "__main__":
    unittest.main()
