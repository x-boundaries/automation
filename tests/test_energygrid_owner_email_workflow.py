"""Offline contracts for the inactive EnergyGrid Owner Email export (#226 V3 G1, Claude-free daily run).

Node executes the committed Code-node JavaScript and the Respond nodes' body expressions. The Python
Core builds each SEND request (native_notify.email_request); the workflow's own render of that request
must hash to the Core's render_sha256 byte for byte, for every template. Graph checks prove PROBE,
refusals, render mismatches and duplicate claims can never reach the single send. Nothing imports,
activates or executes an n8n workflow, and nothing contacts Google or Gmail.

#325 row 29: the owner gets that proven text in the shared email design (docs/email_design.md). Draw Email runs
after the proof and the claim lookup, so the design can change without touching either, or the Core. It carries
generated blocks of n8n-workflows/shared/xb_email_render.js. This file, not the shared generator's own list, keeps
them in step, because EnergyGrid files ship in their own pull request. After a change of the design, run
    python tests/test_energygrid_owner_email_workflow.py --write-design
"""

from __future__ import annotations

import base64
import email
import email.policy
import hashlib
import html as html_lib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / "n8n-workflows" / "energygrid_owner_email.workflow.json"
GENERATOR = REPO_ROOT / "n8n-workflows" / "scripts" / "generate_email_render.py"
sys.path[:0] = [str(REPO_ROOT / "energygrid-bill-downloader"), str(REPO_ROOT), str(REPO_ROOT / "tests")]

from energygrid_bill_downloader import n8n_loopback as loopback  # noqa: E402
from energygrid_bill_downloader import native_notify as notify  # noqa: E402
from tests import n8n_code_runtime as runtime  # noqa: E402

ALLOWED_TYPES = {
    "n8n-nodes-base.webhook", "n8n-nodes-base.code", "n8n-nodes-base.if", "n8n-nodes-base.crypto",
    "n8n-nodes-base.httpRequest", "n8n-nodes-base.dataTable", "n8n-nodes-base.set",
    "n8n-nodes-base.respondToWebhook", "n8n-nodes-base.stickyNote",
}
PREFIX = "EnergyGrid Test"
RECIPIENT = "owner-recipient@example.com"
NID = "egn-" + "1" * 32
DID = "egd-" + "2" * 32
NONCE = "0123456789abcdef0123456789abcdef"
GMAIL = "Send Owner Email"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
DRAW = "Draw Email"
CHOOSE = "Choose Message"
READY = "Message Is Ready"
CI_WORKFLOW = "energygrid-bill-downloader-tests"  # .github/workflows, `name:`
DESIGN = {DRAW: ["design", "render"]}
SCHEMA = "energygrid.owner_email.response.v1"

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
    let source = testCase.expr
      ? 'return (' + node.parameters.responseBody.replace(/^=\{\{/, '').replace(/\}\}$/, '') + ');'
      : node.parameters.jsCode;
    for (const [from, to] of Object.entries(testCase.replace || {})) source = source.split(from).join(to);
    const refs = testCase.refs || {};
    const lookup = (name) => {
      if (!(name in refs)) throw new Error('node not executed: ' + name);
      return { first: () => refs[name] };
    };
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
    results = json.loads(completed.stdout)
    for result in results:
        if not result["ok"]:
            raise AssertionError(result["error"])
    return [result["output"] for result in results]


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


def parents(workflow: dict, target: str) -> set[tuple[str, int]]:
    found = set()
    for source, outputs in workflow["connections"].items():
        for index, links in enumerate(outputs.get("main", [])):
            if any(link["node"] == target for link in links):
                found.add((source, index))
    return found


CFG = SimpleNamespace(gmail=SimpleNamespace(subject_prefix=PREFIX))


def row(kind: str, **values) -> dict:
    base = {"notification_id": NID, "draft_id": DID, "kind": kind, "stream": "EB_BILL", "status_text": "PROCESSED",
            "support_ref": None, "display_filename": None, "drive_file_id": None}
    base.update(values)
    return base


SUCCESS = row("SUCCESS", display_filename="SEP 2026 - EnergyGrid - EB Bill - 2026-09-26_ACCOUNT.pdf",
              drive_file_id="CLOUDFILE0000000001")
FAILURE = row("FAILURE", stream="TENANT_BILL", status_text="ACQUISITION_FAILED", support_ref="EG_TENANT_LIST_INCOMPLETE")
RELEASED = row("FAILURE", status_text="HOLD_RELEASED_NO_DISPATCH", support_ref="EG_V5_HOLD_RELEASED",
               display_filename="SEP 2026 - EnergyGrid - EB Bill - x's bill.pdf")
VALIDATED_REF = {"Validate Email Request": {"json": {"request": {"notification_id": NID, "dispatch_id": DID}}}}


def webhook_item(body, headers=None) -> dict:
    return {"json": {"headers": {"content-type": "application/json", **(headers or {})}, "body": body, "query": {},
                     "params": {}}}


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
        self.assertNotIn("errorWorkflow", workflow["settings"], "the Core owns owner visibility")
        self.assertEqual(("none", "none", False), (workflow["settings"]["saveDataSuccessExecution"],
                                                  workflow["settings"]["saveDataErrorExecution"],
                                                  workflow["settings"]["saveManualExecutions"]))
        self.assertIsNone(workflow["staticData"])
        self.assertEqual({}, workflow["pinData"])
        for node in workflow["nodes"]:
            self.assertNotIn("credentials", node, node["name"])
            self.assertNotIn("webhookId", node, node["name"])
            self.assertIn(node["type"], ALLOWED_TYPES, node["name"])
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", self.raw))
        self.assertTrue(self.raw.isascii())

    def test_authenticated_fixed_path_webhook(self) -> None:
        hooks = [node for node in self.workflow["nodes"] if node["type"] == "n8n-nodes-base.webhook"]
        self.assertEqual(1, len(hooks))
        self.assertEqual({"httpMethod": "POST", "path": "xb-energygrid-owner-email-v1", "authentication": "headerAuth",
                          "responseMode": "responseNode", "options": {}}, hooks[0]["parameters"])

    def test_exactly_one_gmail_send_with_no_retry_attribution_or_extra_recipients(self) -> None:
        # No Gmail node is allowed (ALLOWED_TYPES), so only an HTTP Request can send; the other one is a GET.
        calls = {name for name, node in self.nodes.items() if node["type"] == "n8n-nodes-base.httpRequest"}
        self.assertEqual({"Get Sender Identity", GMAIL}, calls)
        node = self.nodes[GMAIL]
        self.assertIs(False, node["retryOnFail"], "at most one send attempt: never retried")
        self.assertEqual("continueErrorOutput", node["onError"])
        # The message is the one Choose Message settled on; an answer that is not a plain success goes to the error output.
        self.assertEqual({"method": "POST", "url": GMAIL_SEND_URL, "authentication": "predefinedCredentialType",
                          "nodeCredentialType": "gmailOAuth2", "sendBody": True, "contentType": "json",
                          "specifyBody": "json",
                          "jsonBody": "={{ JSON.stringify({ raw: $('Choose Message').first().json.raw }) }}",
                          "options": {"redirect": {"redirect": {"followRedirects": False}}, "timeout": 50000}},
                         node["parameters"])
        self.assertLess(node["parameters"]["options"]["timeout"], loopback.EMAIL_TIMEOUT_SECONDS * 1000,
                        "the Core still waits when Gmail is given up")
        self.assertNotIn(GMAIL, downstream(self.workflow, GMAIL), "no loop back to the send")
        for name, other in self.nodes.items():
            if other["type"] in ("n8n-nodes-base.dataTable", "n8n-nodes-base.crypto"):
                self.assertIsNot(True, other.get("retryOnFail"), name)

    def test_only_a_new_claim_after_a_matching_render_reaches_gmail(self) -> None:
        self.assertEqual({("Insert Claim", 0)}, parents(self.workflow, GMAIL))
        # Built before the claim: without a message there is no claim and no send.
        self.assertEqual({(READY, 0)}, parents(self.workflow, "Insert Claim"))
        self.assertEqual({(CHOOSE, 0)}, parents(self.workflow, READY))
        # Whatever Draw Email hands on, on either output, Choose Message settles the message.
        self.assertEqual({(DRAW, 0), (DRAW, 1)}, parents(self.workflow, CHOOSE))
        self.assertEqual({("Claim Is New", 0)}, parents(self.workflow, DRAW))
        self.assertEqual({("Claim Lookup Failed", 1)}, parents(self.workflow, "Claim Is New"))
        self.assertEqual({("Classify Claim Lookup", 0)}, parents(self.workflow, "Claim Lookup Failed"))
        self.assertEqual({("Find Existing Claim", 0)}, parents(self.workflow, "Classify Claim Lookup"))
        self.assertEqual({("Render Matches", 0)}, parents(self.workflow, "Find Existing Claim"))
        self.assertEqual({("Hash Render", 0)}, parents(self.workflow, "Render Matches"))
        for source, output in (("Is Probe", 0), ("Render Matches", 1), ("Claim Is New", 1), ("Claim Lookup Failed", 0),
                               ("Insert Claim", 1), ("Request Is Refused", 0), ("Request Is Proxied", 0),
                               ("Validate Email Request", 1), ("Hash Render", 1), (CHOOSE, 1),
                               (READY, 1)):
            with self.subTest(branch=(source, output)):
                self.assertNotIn(GMAIL, downstream(self.workflow, source, output))

    def test_claim_lookup_has_one_output_and_a_single_classified_decision(self) -> None:
        """#332 T2: the lookup feeds one Code node; failed goes to 422, duplicate to 409, new to Insert."""
        connections = self.workflow["connections"]
        self.assertEqual([[{"node": "Classify Claim Lookup", "type": "main", "index": 0}]],
                         connections["Find Existing Claim"]["main"], "Classify is the only child of the lookup")
        self.assertEqual([[{"node": "Claim Lookup Failed", "type": "main", "index": 0}]],
                         connections["Classify Claim Lookup"]["main"])
        self.assertEqual([[{"node": "Respond Claim Failed", "type": "main", "index": 0}],
                          [{"node": "Claim Is New", "type": "main", "index": 0}]],
                         connections["Claim Lookup Failed"]["main"])
        self.assertEqual({("Claim Lookup Failed", 0), ("Insert Claim", 1)}, parents(self.workflow, "Respond Claim Failed"))
        self.assertEqual({("Claim Is New", 1)}, parents(self.workflow, "Respond Duplicate"))
        self.assertEqual({"Respond Claim Failed"}, downstream(self.workflow, "Claim Lookup Failed", 0))
        self.assertEqual({"Respond Duplicate"}, downstream(self.workflow, "Claim Is New", 1))
        classify = self.nodes["Classify Claim Lookup"]
        self.assertEqual(("n8n-nodes-base.code", "runOnceForAllItems"),
                         (classify["type"], classify["parameters"]["mode"]))
        for key in ("onError", "alwaysOutputData", "retryOnFail", "continueOnFail"):
            self.assertNotIn(key, classify, "a broken classifier fails the execution, never a silent send")
        for name, value in (("Claim Lookup Failed", "failed"), ("Claim Is New", "new")):
            with self.subTest(node=name):
                conditions = self.nodes[name]["parameters"]["conditions"]
                self.assertEqual("and", conditions["combinator"])
                self.assertEqual("strict", conditions["options"]["typeValidation"])
                (condition,) = conditions["conditions"]
                self.assertEqual(("={{ $json.claim_lookup }}", value, {"type": "string", "operation": "equals"}),
                                 (condition["leftValue"], condition["rightValue"], condition["operator"]))
        # Nothing downstream of the lookup reads the raw lookup output any more.
        self.assertNotIn("$('Find Existing Claim')", self.raw)

    def test_render_check_compares_the_workflow_digest_with_the_core_digest(self) -> None:
        condition = self.nodes["Render Matches"]["parameters"]["conditions"]["conditions"][0]
        self.assertEqual(("={{ $('Hash Render').first().json.render_sha256_actual }}",
                          "={{ $('Validate Email Request').first().json.request.render_sha256 }}",
                          {"type": "string", "operation": "equals"}),
                         (condition["leftValue"], condition["rightValue"], condition["operator"]))
        crypto = self.nodes["Hash Render"]["parameters"]
        self.assertEqual(("hash", "SHA256", "hex", False), (crypto["action"], crypto["type"], crypto["encoding"],
                                                            crypto["binaryData"]))
        self.assertEqual("={{ $('Validate Email Request').first().json.canonical }}", crypto["value"])

    def test_claim_lookup_uses_the_notification_id_column(self) -> None:
        find = self.nodes["Find Existing Claim"]
        # #332 T1: one regular output plus Always Output Data, so n8n 2.x and 3.0 route it the same way.
        self.assertEqual("continueRegularOutput", find["onError"],
                         "a lookup error must not open a second output next to the Always Output Data item")
        self.assertIs(True, find["alwaysOutputData"], "an empty lookup must still reach Classify Claim Lookup")
        self.assertNotIn("retryOnFail", find)
        self.assertEqual([{"keyName": "notificationId", "condition": "eq",
                           "keyValue": "={{ $('Validate Email Request').first().json.request.notification_id }}"}],
                         find["parameters"]["filters"]["conditions"])
        insert = self.nodes["Insert Claim"]["parameters"]["columns"]["value"]
        self.assertEqual({"notificationId", "dispatchId", "state"}, set(insert))

    def test_bookkeeping_after_the_send_never_changes_the_answer(self) -> None:
        for name in ("Mark Claim Sent", "Mark Claim Uncertain"):
            self.assertEqual("continueRegularOutput", self.nodes[name]["onError"])
        self.assertEqual({"Build Sent Answer", "Respond With Answer", "Respond Send Uncertain", "Mark Claim Sent"},
                         downstream(self.workflow, GMAIL, 0))
        self.assertEqual({"Mark Claim Uncertain", "Respond Send Uncertain"}, downstream(self.workflow, GMAIL, 1))

    def test_probe_identity_uses_the_sender_credential_type(self) -> None:
        node = self.nodes["Get Sender Identity"]
        params = node["parameters"]
        self.assertEqual(("GET", "https://openidconnect.googleapis.com/v1/userinfo", "gmailOAuth2"),
                         (params["method"], params["url"], params["nodeCredentialType"]))
        self.assertIs(False, params["options"]["redirect"]["redirect"]["followRedirects"])
        self.assertEqual((True, 3, 5000), (node["retryOnFail"], node["maxTries"], node["waitBetweenTries"]))

    def test_every_path_ends_in_a_response_with_an_explicit_code(self) -> None:
        responders = {name for name, node in self.nodes.items() if node["type"] == "n8n-nodes-base.respondToWebhook"}
        for name, node in self.nodes.items():
            if name in responders or node["type"] == "n8n-nodes-base.stickyNote":
                continue
            with self.subTest(node=name):
                self.assertTrue(downstream(self.workflow, name) & responders)
        for name in responders:
            self.assertIn("responseCode", self.nodes[name]["parameters"]["options"], name)


class CodeNodeTests(unittest.TestCase):
    replace = {"REPLACE_WITH_SUBJECT_PREFIX": PREFIX, "REPLACE_WITH_OWNER_RECIPIENT": RECIPIENT}

    @classmethod
    def setUpClass(cls) -> None:
        cls.nodes = {node["name"]: node for node in json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]}

    def validate(self, bodies: list, headers=None) -> list[dict]:
        cases = [{"node": "Validate Email Request", "input": [webhook_item(body, headers)], "replace": self.replace}
                 for body in bodies]
        return [output[0]["json"] for output in run_nodes(cases)]

    def test_the_workflow_renders_exactly_what_the_core_expects_for_every_template(self) -> None:
        # Also a status that is almost that of a waiting bill: both sides must then use the general words.
        near = [row("FAILURE", status_text="DRIVE_YEAR_" + form, support_ref="EG_SOMETHING_NEW") for form in NOT_A_WAIT]
        sources = (SUCCESS, FAILURE, RELEASED, *WAITING.values(), *near)
        requests = [notify.email_request(CFG, source) for source in sources]
        for source, request, out in zip(sources, requests, self.validate(requests)):
            with self.subTest(status=source["status_text"]):
                self.assertEqual("SEND", out["route"])
                self.assertEqual(request["render_sha256"], hashlib.sha256(out["canonical"].encode("utf-8")).hexdigest())
                subject, body = notify.message_for(CFG, source)
                self.assertEqual((subject, body, RECIPIENT), (out["subject"], out["text"], out["recipient"]))
                self.assertNotIn("\n", out["subject"])

    def test_a_notification_queued_by_the_installed_version_is_still_accepted(self) -> None:
        # The requests as the version on the server PC since 25 Dec 2026 (83a0762) writes them, digest included.
        digests = ("b9ec6a15267d9d65aaf9ed94293b55c91dae228a0ea1e6a13bd9f3ba4496b7e9", "3edd243d7a3a0f8096ae96b916ee855c7a742bf37cb7a60327ba1f9721314381", "3e8de50c687ceef4d4edf586b8522e24a036bee6b2ae890ca4128f0c155130c8")
        for source, digest, out in zip((SUCCESS, FAILURE, RELEASED), digests, self.validate(
                [{**notify.email_request(CFG, source), "render_sha256": digest}
                 for source, digest in zip((SUCCESS, FAILURE, RELEASED), digests)])):
            with self.subTest(status=source["status_text"]):
                self.assertEqual(("SEND", digest),
                                 (out["route"], hashlib.sha256(out["canonical"].encode("utf-8")).hexdigest()))

    def test_a_different_subject_prefix_changes_the_digest(self) -> None:
        request = notify.email_request(SimpleNamespace(gmail=SimpleNamespace(subject_prefix="Other")), SUCCESS)
        out = self.validate([request])[0]
        self.assertNotEqual(request["render_sha256"], hashlib.sha256(out["canonical"].encode("utf-8")).hexdigest())

    def test_probe_is_validated_and_carries_no_send_fields(self) -> None:
        out = self.validate([{"schema": notify.EMAIL_REQUEST_SCHEMA, "mode": "PROBE", "nonce": NONCE}])[0]
        self.assertEqual({"route": "PROBE", "nonce": NONCE, "recipient_lower": RECIPIENT,
                          "waiting_emails": notify.waiting_emails(CFG)}, out)
        # They are the emails that a SEND renders, byte for byte.
        sends = self.validate([notify.email_request(CFG, {**source, "stream": "EB_BILL"}) for source in WAITING.values()])
        self.assertEqual(out["waiting_emails"], {cause: sent["canonical"] for cause, sent in zip(WAITING, sends)})

    def test_proxy_marked_requests_are_not_found(self) -> None:
        request = notify.email_request(CFG, SUCCESS)
        for header in ("cf-ray", "CF-Connecting-IP", "x-forwarded-for", "X-Real-IP", "x-forwarded-host", "cf-ipcountry"):
            with self.subTest(header=header):
                self.assertEqual([{"route": "NOT_FOUND"}], self.validate([request], {header: "1"}))

    def test_requests_outside_the_closed_vocabulary_are_refused(self) -> None:
        good = notify.email_request(CFG, SUCCESS)
        failure = notify.email_request(CFG, FAILURE)
        cases = {
            "extra key (recipient)": {**good, "to": "attacker@example.com"},
            "missing key": {k: v for k, v in good.items() if k != "render_sha256"},
            "bad kind": {**good, "kind": "OTHER"},
            "bad stream": {**good, "stream": "WATER_BILL"},
            "header injection": {**good, "display_filename": "x\r\nBcc: someone.pdf"},
            "not a pdf name": {**good, "display_filename": "x.exe"},
            "bad drive id": {**good, "drive_file_id": "../../x"},
            "success with support ref": {**good, "support_ref": "EG_X_Y"},
            "failure with drive id": {**failure, "drive_file_id": "CLOUDFILE0000000001"},
            "failure with filename": {**failure, "display_filename": "x.pdf"},
            "bad notification id": {**good, "notification_id": "egn-x"},
            "bad dispatch id": {**good, "dispatch_id": "DRAFT123"},
            "bad digest": {**good, "render_sha256": "XYZ"},
            "probe with extra key": {"schema": notify.EMAIL_REQUEST_SCHEMA, "mode": "PROBE", "nonce": NONCE, "x": 1},
            "unknown mode": {**good, "mode": "RESEND"},
            "wrong schema": {**good, "schema": "other"},
            "not an object": [good],
        }
        for (name, _body), out in zip(cases.items(), self.validate(list(cases.values()))):
            with self.subTest(case=name):
                self.assertEqual(("REFUSED", 422, "REFUSED", "EG_EMAIL_REQUEST_INVALID"),
                                 (out["route"], out["response_code"], out["response"]["outcome"], out["response"]["reason"]))

    def test_probe_answer_binds_sender_and_recipient_hash(self) -> None:
        refs = {"Validate Email Request": {"json": {"nonce": NONCE, "waiting_emails": {"SOME_CAUSE": "words"}}},
                "Hash Recipient": {"json": {"recipient_sha256": hashlib.sha256(RECIPIENT.encode()).hexdigest()}}}
        inputs = [{"statusCode": 200, "body": {"email": "sender@example.com", "email_verified": True}},
                  {"statusCode": 401, "body": {}}, {"statusCode": 200, "body": {"email": "x@example.com"}}]
        outs = run_nodes([{"node": "Build Probe Answer", "input": [{"json": item}], "refs": refs} for item in inputs])
        good, *bad = (out[0]["json"] for out in outs)
        self.assertEqual((200, True, "sender@example.com", hashlib.sha256(RECIPIENT.encode()).hexdigest()),
                         (good["response_code"], good["response"]["ready"], good["response"]["sender_account"],
                          good["response"]["recipient_sha256"]))
        self.assertEqual({"SOME_CAUSE": "words"}, good["response"]["waiting_emails"])
        for out in bad:
            self.assertEqual((502, False), (out["response_code"], out["response"]["ready"]))

    def test_claim_lookup_classification_covers_every_lookup_shape(self) -> None:
        """#332 T3: rows are duplicate, the single empty item is new, every error shape is failed."""
        claim_row = {"id": 7, "notificationId": NID, "dispatchId": DID, "state": "CLAIMED",
                     "createdAt": "2026-11-20T03:30:00.000Z", "updatedAt": "2026-11-20T03:30:00.000Z"}
        echo = {"route": "SEND", "request": {"notification_id": NID, "dispatch_id": DID}, "subject": "s", "text": "t",
                "canonical": "s\nt", "recipient": RECIPIENT, "render_sha256_actual": "0" * 64}
        cases = {
            "one claim row": ([{"json": claim_row}], "duplicate"),
            "two claim rows": ([{"json": claim_row}, {"json": {**claim_row, "id": 8}}], "duplicate"),
            "always-output-data empty item": ([{"json": {}}], "new"),
            "error on json": ([{"json": {"error": {"message": "Data table not found"}}}], "failed"),
            "error on item": ([{"json": {}, "error": {"message": "Data table not found"}}], "failed"),
            "request echo with error": ([{"json": {**echo, "error": "Could not get rows"}}], "failed"),
            "request echo without error": ([{"json": echo}], "failed"),
            "row next to an error item": ([{"json": claim_row}, {"json": {}, "error": {"message": "x"}}], "failed"),
            "no items at all": ([], "failed"),
        }
        outs = run_nodes([{"node": "Classify Claim Lookup", "input": items} for items, _ in cases.values()])
        for (name, (_items, expected)), out in zip(cases.items(), outs):
            with self.subTest(case=name):
                self.assertEqual([{"json": {"claim_lookup": expected}}], out, "exactly one output item")

    def test_sent_answer_never_claims_sent_without_a_message_id(self) -> None:
        cases = [{"node": "Build Sent Answer", "input": [{"json": {}}],
                  "refs": {**VALIDATED_REF, GMAIL: {"json": gmail}}} for gmail in ({"id": "18c0ffee0000abcd"}, {}, {"id": "a b"})]
        sent, lost, odd = (out[0]["json"] for out in run_nodes(cases))
        self.assertEqual((200, "SENT", "18c0ffee0000abcd", NID, DID),
                         (sent["response_code"], sent["response"]["outcome"], sent["response"]["message_id"],
                          sent["response"]["notification_id"], sent["response"]["dispatch_id"]))
        for out in (lost, odd):
            self.assertEqual((502, "SEND_UNCERTAIN"), (out["response_code"], out["response"]["outcome"]))

    def test_fixed_respond_nodes_echo_ids_with_cause_mapped_codes(self) -> None:
        expected = {"Respond Duplicate": (409, {"outcome": "DUPLICATE"}),
                    "Respond Claim Failed": (422, {"outcome": "REFUSED", "reason": "EG_EMAIL_CLAIM_FAILED"}),
                    "Respond Render Mismatch": (422, {"outcome": "REFUSED", "reason": "EG_EMAIL_RENDER_MISMATCH"}),
                    "Respond Send Uncertain": (502, {"outcome": "SEND_UNCERTAIN"})}
        outs = run_nodes([{"node": name, "expr": True, "refs": VALIDATED_REF} for name in expected])
        for (name, (code, fields)), body in zip(expected.items(), outs):
            with self.subTest(node=name):
                self.assertEqual(code, self.nodes[name]["parameters"]["options"]["responseCode"])
                self.assertEqual({"schema": SCHEMA, "mode": "SEND", "notification_id": NID, "dispatch_id": DID, **fields},
                                 body)
        failed = run_nodes([{"node": "Respond Bounded Failure", "expr": True}])[0]
        self.assertEqual({"schema": SCHEMA, "outcome": "FAILED"}, failed)


# The whole workflow, step by step, with n8n 3.6.4's rule for a step that could not run (workflow-execute.ts): with
# an error setting the step's INPUT goes on over its normal output, without one the run stops and answers 500.
WALK = runtime.RUNNER_JS + r"""
const fs = require('fs'), crypto = require('crypto');
const [workflowPath, casesPath] = process.argv.slice(2);
const wf = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const byName = Object.fromEntries(wf.nodes.map((node) => [node.name, node]));
// n8n's own text helper in expressions (string-extensions.js: UTF-8, plain base64).
String.prototype.base64Encode = function () { return Buffer.from(String(this), 'utf8').toString('base64'); };
const evaluate = (value, $json, $) => typeof value === 'string' && value.startsWith('=')
  ? new Function('$json', '$', 'return (' + value.slice(1).trim().replace(/^\{\{/, '').replace(/\}\}$/, '') + ')')($json, $) : value;
async function walk(c) {
  const out = {}, table = c.table || [], posts = [];
  const $ = (name) => { if (!(name in out)) throw new Error('not executed: ' + name); return { first: () => out[name].flat()[0] }; };
  const run = async (node, items) => {
    const p = node.parameters, json = items[0].json, kind = node.type.split('.').pop();
    if ((c.not_run || []).includes(node.name)) throw Object.assign(new Error('no runner'), { notRun: true });
    if (kind === 'webhook') return [items];
    if (kind === 'code') {
      if ((c.throws || []).includes(node.name)) throw new Error('made-up');
      let code = p.jsCode;
      for (const [from, to] of Object.entries(c.replace)) code = code.split(from).join(to);
      return [await runCodeStep(code, { $input: { all: () => items, first: () => items[0] }, $ })];
    }
    if (kind === 'if') {
      const [rule] = p.conditions.conditions;
      return evaluate(rule.leftValue, json, $) === evaluate(rule.rightValue, json, $) ? [items, []] : [[], items];
    }
    if (kind === 'set') return [[{ json: Object.fromEntries(p.assignments.assignments.map((a) => [a.name, evaluate(a.value, json, $)])) }]];
    if (kind === 'crypto') {
      return [[{ json: { ...json, [p.dataPropertyName]: crypto.createHash('sha256').update(evaluate(p.value, json, $)).digest('hex') } }]];
    }
    if (kind === 'dataTable') {
      if (p.operation === 'insert') {
        table.push(Object.fromEntries(Object.entries(p.columns.value).map(([key, value]) => [key, evaluate(value, json, $)])));
        return [[{ json: table.at(-1) }]];
      }
      const id = evaluate(p.filters.conditions[0].keyValue, json, $);
      const rows = table.filter((row) => row.notificationId === id);
      if (p.operation === 'update') rows.forEach((row) => Object.assign(row, p.columns.value));
      return [rows.length ? rows.map((row) => ({ json: { ...row } })) : [{ json: {} }]];
    }
    if (kind === 'httpRequest') {
      posts.push(JSON.parse(evaluate(p.jsonBody, json, $)));
      return posts.at(-1).raw ? [[{ json: { id: '18c0ffee0000abcd' } }]] : [[], [{ json: { error: 'raw required' } }]];
    }
    throw new Error('unknown step type ' + kind);
  };
  let name = 'Owner Email Webhook', items = [{ json: { headers: {}, body: c.body } }];
  while (name) {
    const node = byName[name];
    if (node.type.endsWith('.respondToWebhook')) {
      return { posts, table, code: evaluate(node.parameters.options.responseCode, items[0].json, $), by: name };
    }
    try { out[name] = await run(node, items); } catch (error) {
      if (!node.onError) return { posts, table, code: 500, by: 'n8n: ' + name + ' stopped the run' };
      // A Code step catches its own error and puts it on the error output; every other failure passes the input on.
      out[name] = node.type.endsWith('.code') && !error.notRun ? [[], [{ json: { error: String(error.message) } }]] : [items];
    }
    const index = out[name].findIndex((group) => group && group.length);
    const [next] = (wf.connections[name] || { main: [] }).main[index] || [];
    items = out[name][index];
    name = next && next.node;
  }
  return { posts, table, code: null, by: 'nothing answered' };
}
(async () => {
  const results = [];
  for (const c of JSON.parse(fs.readFileSync(casesPath, 'utf8'))) results.push(await walk(c));
  process.stdout.write(JSON.stringify(results));
})();
"""


def read_raw(raw: str) -> email.message.EmailMessage:
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)


class WholeRunTests(unittest.TestCase):
    """One request through every step, also when n8n could not run a step (no free runner, too slow, out of memory)."""

    @classmethod
    def setUpClass(cls) -> None:
        nodes = json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]
        # Build Probe Answer is on the way of a PROBE only, which sends nothing.
        cls.code_steps = [node["name"] for node in nodes if node["type"] == "n8n-nodes-base.code"
                          and node["name"] != "Build Probe Answer"]

    def walk(self, cases: list[dict]) -> list[dict]:
        with tempfile.TemporaryDirectory() as temp:
            script, data = Path(temp) / "walk.js", Path(temp) / "cases.json"
            script.write_text(WALK, encoding="utf-8")
            data.write_text(json.dumps([{"replace": CodeNodeTests.replace, **case} for case in cases]), encoding="utf-8")
            done = subprocess.run([shutil.which("node") or "node", str(script), str(WORKFLOW), str(data)],
                                  capture_output=True, encoding="utf-8", timeout=120, check=False)
        self.assertEqual(0, done.returncode, done.stderr[-2000:])
        return json.loads(done.stdout)

    def assert_sent_once(self, source: dict, got: dict) -> email.message.EmailMessage:
        self.assertEqual((200, "Respond With Answer", 1, ["SENT"]),
                         (got["code"], got["by"], len(got["posts"]), [entry["state"] for entry in got["table"]]))
        message = read_raw(got["posts"][0]["raw"])
        text = message.get_body(("plain",)).get_content().replace("\r\n", "\n")
        self.assertEqual((RECIPIENT, notify.message_for(CFG, source)[1]), (message["To"], text))
        return message

    def test_every_kind_goes_out_once_and_never_again(self) -> None:
        for (name, source), got in zip(KINDS.items(), self.walk([{"body": notify.email_request(CFG, source)}
                                                                 for source in KINDS.values()])):
            with self.subTest(email=name):
                self.assertIsNotNone(self.assert_sent_once(source, got).get_body(("html",)))
                (again,) = self.walk([{"body": notify.email_request(CFG, source), "table": got["table"]}])
                self.assertEqual((409, []), (again["code"], again["posts"]))

    def test_without_draw_email_the_proven_text_goes_out_once(self) -> None:
        subjects = {"filed": "EB Bill Filed", "tenant filed": "Tenant Bill Filed", "attention": "Tenant Bill Needs Attention",
                    "held": "EB Bill Needs Attention", "uncertain": "EB Bill Needs Attention",
                    "ceiling": "Tenant Bill Needs Attention", "new status": "EB Bill Needs Attention",
                    "released": "EB Bill Hold Released", **{cause: "Tenant Bill Needs Attention" for cause in YEAR_CAUSES}}
        sources = {**KINDS, "accents": {**SUCCESS, "display_filename": "Caf\u00e9 \u20ac " + "x" * 200 + ".pdf"}}
        for fault in ("not_run", "throws"):
            cases = [{"body": notify.email_request(CFG, source), fault: [DRAW]} for source in sources.values()]
            for (name, source), got in zip(sources.items(), self.walk(cases)):
                with self.subTest(fault=fault, email=name):
                    message = self.assert_sent_once(source, got)
                    self.assertEqual(("[ EnergyGrid ] " + subjects.get(name, "EB Bill Filed"), "text/plain"),
                                     (message["Subject"], message.get_content_type()))
                    self.assertRegex(message["Date"], r"^[A-Z][a-z]{2}, \d\d [A-Z][a-z]{2} \d{4} \d\d:\d\d:\d\d \+0000$")
                    self.assertFalse({"Cc", "Bcc", "Reply-To"} & set(message.keys()))

    def test_no_fault_at_any_code_step_posts_an_empty_message_or_claims_without_a_send(self) -> None:
        self.assertEqual({"Validate Email Request", "Classify Claim Lookup", DRAW, "Build Sent Answer"}, set(self.code_steps))
        faults = [(fault, step) for fault in ("not_run", "throws") for step in self.code_steps]
        for (fault, step), got in zip(faults, self.walk([{"body": notify.email_request(CFG, SUCCESS), fault: [step]}
                                                         for fault, step in faults])):
            with self.subTest(fault=fault, step=step):
                self.assertEqual(1 if step in (DRAW, "Build Sent Answer") else 0, len(got["posts"]))
                self.assertTrue(all(post.get("raw") for post in got["posts"]), got["posts"])
                self.assertEqual(len(got["posts"]), len(got["table"]), "a claim without a send, or a send without a claim")

    def test_without_any_message_nothing_is_claimed_or_sent(self) -> None:
        (got,) = self.walk([{"body": notify.email_request(CFG, SUCCESS), "not_run": [DRAW, CHOOSE]}])
        self.assertEqual((500, "Respond Bounded Failure", [], []), (got["code"], got["by"], got["posts"], got["table"]))


def load_generator():
    spec = importlib.util.spec_from_file_location("generate_email_render", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def draw(sources: list[dict], *, change=None) -> list[dict]:
    """The message of each notification: the committed Validate and Draw steps, run as n8n's Code steps run."""
    code = {node["name"]: node["parameters"].get("jsCode") for node in
            json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]}
    validate = code["Validate Email Request"]
    for placeholder, value in CodeNodeTests.replace.items():
        validate = validate.replace(placeholder, value)
    drawing = change(code[DRAW]) if change else code[DRAW]
    checked = runtime.run_code_steps([{"code": validate, "input": [webhook_item(notify.email_request(CFG, source))]}
                                      for source in sources])
    outs = runtime.run_code_steps([{"code": drawing, "input": [{"json": {"claim_lookup": "new"}}],
                                    "refs": {"Validate Email Request": out["output"]}} for out in checked])
    mails = []
    for before, out in zip(checked, outs):
        if not out["ok"]:
            mails.append({"error": out["error"]})
            continue
        (item,) = out["output"]
        raw = item["json"]["raw"]
        message = email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)),
                                           policy=email.policy.default)
        parts = {part.get_content_type(): part.get_content().replace("\r\n", "\n") for part in message.walk()
                 if not part.is_multipart()}
        mails.append({"to": message["To"], "subject": message["Subject"], "parts": list(parts), "headers": message.keys(),
                      "text": parts["text/plain"], "html": parts.get("text/html", ""), "request": before["output"][0]["json"]})
    return mails


def words_of(page: str) -> str:
    page = re.sub(r"<head>.*?</head>", "", page, flags=re.DOTALL)
    return html_lib.unescape(re.sub(r"<[^>]*>", "", re.sub(r"<br>|</td>|</div>", "\n", page)))


HELD = row("FAILURE", status_text="DRIVE_UPLOAD_HOLD", support_ref="EG_DRIVE_READBACK_MISMATCH")
UNCERTAIN = row("FAILURE", status_text="DRIVE_UPLOAD_UNKNOWN", support_ref="EG_V4_INTENT_HELD")
CEILING = row("FAILURE", stream="TENANT_BILL", status_text="DRIVE_CEILING_REACHED",
              support_ref="EG_NATIVE_EFFECT_CEILING_REACHED")
NEW_STATUS = row("FAILURE", status_text="SOMETHING_NEW", support_ref="EG_SOMETHING_NEW")
TENANT = row("SUCCESS", stream="TENANT_BILL", drive_file_id="CLOUDFILE0000000002",
             display_filename="NOV 2026 - EnergyGrid - Tenant Bill - INV-EXAMPLE-0001.pdf")
# #244 row 9: a bill waits because the folder of its year is not ready. The status is DRIVE_YEAR_, the cause that Drive
# Verify gives, and the year of the bill.
YEAR_CAUSES = ("PARENT_NOT_OPEN", "FOLDER_MISSING", "FOLDER_TWICE", "FOLDER_READ_ONLY")
WAITING = {cause: row("FAILURE", stream="TENANT_BILL", status_text=f"DRIVE_YEAR_{cause}_2027",
                      support_ref=f"EG_DRIVE_YEAR_{cause}") for cause in YEAR_CAUSES}
NOT_A_WAIT = ("FOLDER_MISSING", "FOLDER_MISSING_27", "FOLDER_GONE_2027", "FOLDER_MISSING_2027_X", "FOLDER_MISSING_1999")
KINDS = {"filed": SUCCESS, "tenant filed": TENANT, "attention": FAILURE, "held": HELD, "uncertain": UNCERTAIN,
         "ceiling": CEILING, "new status": NEW_STATUS, "released": RELEASED, **WAITING}


class DesignTests(unittest.TestCase):
    """#325 row 29: the proven text in the shared design."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.mails = dict(zip(KINDS, draw(list(KINDS.values()))))

    def test_subjects_name_the_bill_and_what_happened(self) -> None:
        self.assertEqual({
            "filed": "[ EnergyGrid ] EB Bill Filed, Sep 2026",
            "tenant filed": "[ EnergyGrid ] Tenant Bill Filed, Nov 2026",
            "attention": "[ EnergyGrid ] Tenant Bill Needs Attention",
            "held": "[ EnergyGrid ] EB Bill Needs Attention",
            "uncertain": "[ EnergyGrid ] EB Bill Needs Attention",
            "ceiling": "[ EnergyGrid ] Tenant Bill Needs Attention",
            "new status": "[ EnergyGrid ] EB Bill Needs Attention",
            "released": "[ EnergyGrid ] EB Bill Hold Released, Sep 2026",
            **{cause: "[ EnergyGrid ] Tenant Bill Needs Attention" for cause in YEAR_CAUSES},
        }, {name: mail["subject"] for name, mail in self.mails.items()})

    def test_the_text_part_is_the_proven_text_byte_for_byte(self) -> None:
        for name, source in KINDS.items():
            with self.subTest(email=name):
                mail = self.mails[name]
                self.assertEqual(notify.message_for(CFG, source)[1], mail["text"])
                self.assertEqual((RECIPIENT, ["text/plain", "text/html"]), (mail["to"], mail["parts"]))
                self.assertFalse({"Cc", "Bcc", "Reply-To"} & set(mail["headers"]))

    def test_the_page_is_the_shared_design_and_shows_every_fact(self) -> None:
        badges = {"filed": "OK", "tenant filed": "OK", "released": "INFO"}
        for name, source in KINDS.items():
            with self.subTest(email=name):
                page = self.mails[name]["html"]
                shown = words_of(page)
                self.assertIn("max-width:960px", page)
                self.assertRegex(shown, r"\d [A-Z][a-z]{2} \d{4} \d\d:\d\d SGT\n")
                self.assertIn(">" + badges.get(name, "WARN") + "</span>", page)
                self.assertIn(self.mails[name]["subject"].replace("[ EnergyGrid ] ", "EnergyGrid: "), shown)
                if source["display_filename"]:
                    self.assertIn(source["display_filename"], shown)
                if source["drive_file_id"]:
                    self.assertIn(notify.drive_link(source["drive_file_id"]), shown)
                self.assertEqual(0 if name in badges else 1, page.count("<strong>Next:</strong>"))

    def test_codes_are_only_in_the_small_print(self) -> None:
        # The last line has the shape the daily inbox check reads: "| WARN |" is a problem.
        for name, source in KINDS.items():
            with self.subTest(email=name):
                *body, last = words_of(self.mails[name]["html"]).strip().split("\n")
                severity = "INFO" if name in ("filed", "tenant filed", "released") else "WARN"
                codes = [source["stream"], source["status_text"], source["support_ref"]]
                self.assertEqual(" | ".join(["ENERGYGRID", severity, *filter(None, codes)]), last)
                self.assertIsNone(re.search(r"\b[A-Z0-9]+_[A-Z0-9_]+\b", "\n".join(body).replace(
                    source["display_filename"] or "-", "")))

    def test_what_happens_next_is_said_for_every_reason(self) -> None:
        for name, words in {
            "attention": ("could not get the newest Tenant Bill", "The next daily run tries again."),
            "held": ("The upload of the EB Bill to Google Drive is on hold", "never sent again by itself"),
            "uncertain": ("It is not certain that the EB Bill reached Google Drive", "never sent again by itself"),
            "ceiling": ("The Tenant Bill waits", "upload limit"),
            "new status": ("could not finish the EB Bill", "never sent again by itself"),
            "released": ("The next daily run tries it again.", "never uploaded twice"),
        }.items():
            for text in words:
                with self.subTest(email=name, text=text):
                    self.assertIn(text, words_of(self.mails[name]["html"]))

    def test_a_bill_that_waits_for_its_year_folder_says_which_year_and_what_to_do(self) -> None:
        self.assertEqual(set(YEAR_CAUSES), self.causes_of_drive_verify())
        self.assertEqual(set(YEAR_CAUSES), set(notify.YEAR_FOLDER_WORDS))
        says = {
            "PARENT_NOT_OPEN": ("cannot open the Google Drive folder that holds the folder of each year",
                                "Next: Check that this folder is still in Google Drive"),
            "FOLDER_MISSING": ("its folder for 2027 is not in Google Drive", "Next: Make the folder for 2027"),
            "FOLDER_TWICE": ("more than one folder for 2027", "Next: Keep one folder for 2027"),
            "FOLDER_READ_ONLY": ("may not add files to the folder for 2027", "Next: Share the folder for 2027"),
        }
        for cause, words in says.items():
            shown = words_of(self.mails[cause]["html"])
            for text in (*words, "The Tenant Bill for 2027 waits", "Nothing is lost.", "files the bill by itself",
                         "never uploaded twice"):
                with self.subTest(cause=cause, text=text):
                    self.assertIn(text, shown)
            for text in ("uncertain", "not certain", "never sent again", "Forward this email"):
                with self.subTest(cause=cause, never=text):
                    self.assertNotIn(text, shown)
            plain = self.mails[cause]["text"]
            for text in (*words, "The Tenant Bill for 2027 waits: ", "Nothing is lost.", "It is never uploaded twice."):
                with self.subTest(cause=cause, plain=text):
                    self.assertIn(text, plain)
            self.assertNotIn("Uncertain", plain)

    def test_the_year_comes_from_the_status_and_an_unknown_cause_stays_the_general_email(self) -> None:
        def drawn(status: str) -> str:
            (mail,) = draw([row("FAILURE", status_text=status, support_ref="EG_SOMETHING_NEW")])
            return words_of(mail["html"])

        self.assertIn("The EB Bill for 2031 waits: its folder for 2031", drawn("DRIVE_YEAR_FOLDER_MISSING_2031"))
        for form in NOT_A_WAIT:
            with self.subTest(form=form):
                self.assertIn("EnergyGrid could not finish the EB Bill.", drawn("DRIVE_YEAR_" + form))

    def causes_of_drive_verify(self) -> set[str]:
        verify = REPO_ROOT / "n8n-workflows" / "energygrid_drive_verify.workflow.json"
        code = {node["name"]: node["parameters"].get("jsCode") for node in json.loads(verify.read_text(encoding="utf-8"))["nodes"]}
        return set(re.findall(r"notReady\('([A-Z_]+)'\)", code["Pick Year Folder"]))

    def test_any_file_name_is_shown_as_it_is_and_never_as_markup(self) -> None:
        names = ["<img src=x onerror=alert(1)>&\"'.pdf", "OCT 2026 - EnergyGrid - EB Bill - MY_OWN_CODE (A_B) x.pdf",
                 "Caf\u00e9 \u20ac 12.pdf", "ABC 2026 - EnergyGrid - EB Bill - no such month.pdf", "x" * 251 + ".pdf"]
        subjects = ["[ EnergyGrid ] EB Bill Filed", "[ EnergyGrid ] EB Bill Filed, Oct 2026", "[ EnergyGrid ] EB Bill Filed",
                    "[ EnergyGrid ] EB Bill Filed", "[ EnergyGrid ] EB Bill Filed"]
        for name, subject, mail in zip(names, subjects, draw([{**SUCCESS, "display_filename": name} for name in names])):
            with self.subTest(name=name):
                self.assertEqual(subject, mail["subject"])
                self.assertIn(name, words_of(mail["html"]))
                self.assertNotIn("<img", mail["html"])

    def test_a_design_that_fails_sends_the_proven_text_alone(self) -> None:
        breaks = {
            "it throws": lambda code: code.replace("function xbRenderAlert(opts) {", "function xbRenderAlert(opts) {\n  throw 1;"),
            "it is empty": lambda code: code.replace("function xbRenderAlert(opts) {",
                                                     "function xbRenderAlert(opts) {\n  return { html: '' };"),
            "it is too long": lambda code: code.replace("const XB_MAX_HTML = 80000;", "const XB_MAX_HTML = 80;"),
        }
        for name, change in breaks.items():
            for (kind, source), mail in zip(KINDS.items(), draw(list(KINDS.values()), change=change)):
                with self.subTest(fault=name, email=kind):
                    # The subject keeps its style: no file name and no code, also without the design.
                    self.assertEqual((self.mails[kind]["subject"], notify.message_for(CFG, source)[1], ["text/plain"]),
                                     (mail["subject"], mail["text"], mail["parts"]))

    def test_the_name_in_the_bracket_is_the_shared_one(self) -> None:
        source = (REPO_ROOT / "n8n-workflows" / "shared" / "xb_email_render.js").read_text(encoding="utf-8")
        self.assertIn("ENERGYGRID: 'EnergyGrid',", source)

    def test_the_copy_of_the_design_is_the_shared_one(self) -> None:
        generator = load_generator()
        current, generated = generator.render_workflow(WORKFLOW, DESIGN, generator.source_blocks())
        if current != generated and os.environ.get("GITHUB_WORKFLOW", CI_WORKFLOW) != CI_WORKFLOW:
            # A pull request that changes the design may not touch EnergyGrid files (the scope check in CI).
            self.skipTest("the shared design changed: EnergyGrid takes it over in its own pull request")
        self.assertEqual(generated, current, "run python tests/test_energygrid_owner_email_workflow.py --write-design")

    def test_it_fills_a_phone_and_is_960_wide_on_a_computer(self) -> None:
        import test_xb_email_render as shared

        pages = {**{name: mail["html"] for name, mail in self.mails.items()},
                 "longest name": draw([{**SUCCESS, "display_filename": "x" * 251 + ".pdf"}])[0]["html"]}
        frames = [{"name": name, "width": width, "html": page, "figure": shared.FIGURE} for name, page in pages.items()
                  for width in (*shared.PHONES, shared.COMPUTER)]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            layout = Path(temp) / "layout.html"
            layout.write_text(shared.LAYOUT % json.dumps(frames).replace("</", "<\\/"), encoding="utf-8")
            done = subprocess.run(shared.chrome.chrome_cmd(temp, "layout", "--window-size=1500,1300",
                                                           "--virtual-time-budget=60000", "--dump-dom", layout.as_uri()),
                                  capture_output=True, timeout=120, encoding="utf-8", errors="replace", check=False)
        found = re.search(r'<pre id="out">(.*?)</pre>', done.stdout, re.DOTALL)
        self.assertIsNotNone(found, done.stderr[-2000:])
        seen = json.loads(html_lib.unescape(found.group(1)))
        self.assertEqual(len(frames), len(seen), seen)
        for got in seen:
            with self.subTest(email=got["name"], width=got["width"]):
                self.assertLessEqual(got["scroll"], got["width"])
                self.assertEqual(960 if got["width"] == shared.COMPUTER else got["width"] - 16, got["card"])
                self.assertEqual([], got["broken"])


def write_design() -> None:
    generator = load_generator()
    current, generated = generator.render_workflow(WORKFLOW, DESIGN, generator.source_blocks())
    if current != generated:
        WORKFLOW.write_text(generated, encoding="utf-8")
    print("Written" if current != generated else "Up to date")


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-design"]:
        write_design()
    else:
        unittest.main()
