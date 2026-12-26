"""Offline contract of the inactive "XT Trip Discount Codes" n8n workflow (#355).

No n8n instance, Shopify store, Google Sheet or email account is contacted. The committed Code nodes,
the IF expressions, the unexpected-alert expression and the shared sender's own `Validate Alert Request`
node are executed with the local Node runtime against fake sheet values and fake Shopify answers.
Every name, email (example.com), invoice number and id here is fake.
"""

import base64
import copy
import email
import email.policy
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tests.email_alert_samples import joined  # noqa: E402
from tests.email_subjects import alert_subject  # noqa: E402

WORKFLOW = ROOT / "n8n-workflows" / "xt_trip_discount_codes.workflow.json"
SENDER = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
HEALTH = ROOT / "n8n-workflows" / "xb_daily_health.workflow.json"
README = ROOT / "n8n-workflows" / "README.md"
ROOT_README = ROOT / "README.md"
RUNBOOK = ROOT / "docs" / "xt_trip_discount_codes.md"
CI = ROOT / ".github" / "workflows" / "xt-trip-discount-codes-tests.yml"

SETTINGS = "Run Settings"
READ = "Read Intake Sheet"
TOKEN = "Get Shopify Access Token"
CHECK = "Check Intake Rows"
TO_LOOK = "Rows To Look Up"
LIST_LOOKUPS = "List Lookups"
LOOKUP = "Look Up Shopify"
DECIDE = "Decide Code Writes"
ACCOUNTS_TO = "Accounts To Create"
LIST_ACCOUNTS = "List Account Creates"
CREATE_ACCOUNTS = "Create Accounts"
PLAN_READ_BACK = "Plan Account Read Back"
READ_BACK = "Read Back Accounts"
CHECK_ACCOUNTS = "Check New Accounts"
TAG = "xt-traveller"
TO_WRITE = "Codes To Write"
LIST_WRITES = "List Code Writes"
WRITE = "Write Codes"
CHECK_WRITES = "Check Code Writes"
TO_UPDATE = "Rows To Update"
REREAD = "Re-read Row Keys"
BUILD_SHEET = "Build Sheet Update"
SHEET_NEEDED = "Sheet Write Needed"
WRITE_SHEET = "Write Back To Sheet"
CHECK_SHEET = "Check Sheet Write"
TO_EMAIL = "Error To Email"
BUILD_ALERT = "Build Error Alert"
UNEXPECTED = "Build Unexpected Alert"
SEND = "Send XT Alert"
STOP = "End Run As Failed"
ONCE = "Unexpected Alert Once A Day"
TRIGGER = "Every 15 Min"
SYSTEM = "XT-CODES"
OTHER_SYSTEMS = ("AC2-STOCK", "AC2-ARAP", "ENERGYGRID", "MEMBER-SYNC", "HEALTH", "KIT-RETAG", "MEMBER-POS", "XT-TILL")

# 24 Nov 2026 10:00 SGT, a fixed clock for every Code run.
NOW_MS = int(datetime(2026, 11, 24, 2, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
FAKE_TOKEN = "fake-access-token-0000000000"
# Sheet layout v3 (owner, 1 Dec 2026), columns A-T: the consultant's columns A-L on the left, the automation's
# columns M-T on the right (warning-only protection in the sheet; "Shopify end date check" is his formula).
HEADERS = ["Ready", "Row no.", "Guest name", "Email", "Trip", "Trip code", "Invoice no. (deposit)", "Deposit date",
           "Deposit paid by", "Departure date", "Email sent", "Data check / notes", "Code valid until",
           "Discount code", "Code status", "Code created in Shopify (SGT)", "Shopify end date (SGT)",
           "Shopify end date check", "Message", "Shopify customer ID"]
# The consultant's participant no. (the export's traveller role, layout v3) sits at the end of his block (before
# the automation's columns). Most fake sheets below leave it out and run in the no-traveller mode (ruling F1).
PAX = "Participant no. on booking"
PAX_AT = 12
PAX_HEADERS = HEADERS[:PAX_AT] + [PAX] + HEADERS[PAX_AT:]
# #355 S1 (G0 no-phone, 15 Dec 2026): the consultant's WhatsApp column, after Email in his block (read only). The
# workflow copies it onto each made code as the admin-only metafield xb_xt.traveller_phone for the till tool (S2).
PHONE = "Phone (WhatsApp)"
# The only traveller_phone value the till tool (no-phone S2) accepts: the Singapore member number.
SG_MEMBER_NO = re.compile(r"65[3689][0-9]{7}")
PHONE_HEADERS = HEADERS[:4] + [PHONE] + HEADERS[4:]
CUSTOMER_AT = HEADERS.index("Shopify customer ID")
STATUSES = ["CHECK_ROW", "NEEDS_EMAIL", "NEEDS_PHONE", "NEEDS_SHOPIFY_ACCOUNT", "CHECK_EMAIL", "CONFLICT", "HELD",
            "ERROR", "DONE", "ADOPTED", "EXPIRED_NO_ACCOUNT", "CANCELLED"]
NODE_TYPES = {
    TRIGGER: "n8n-nodes-base.scheduleTrigger", "Manual Run": "n8n-nodes-base.manualTrigger",
    SETTINGS: "n8n-nodes-base.set", READ: "n8n-nodes-base.httpRequest", TOKEN: "n8n-nodes-base.httpRequest",
    CHECK: "n8n-nodes-base.code", TO_LOOK: "n8n-nodes-base.if", LIST_LOOKUPS: "n8n-nodes-base.splitOut",
    LOOKUP: "n8n-nodes-base.httpRequest", DECIDE: "n8n-nodes-base.code", ACCOUNTS_TO: "n8n-nodes-base.if",
    LIST_ACCOUNTS: "n8n-nodes-base.splitOut", CREATE_ACCOUNTS: "n8n-nodes-base.httpRequest",
    PLAN_READ_BACK: "n8n-nodes-base.code", READ_BACK: "n8n-nodes-base.httpRequest", CHECK_ACCOUNTS: "n8n-nodes-base.code",
    TO_WRITE: "n8n-nodes-base.if",
    LIST_WRITES: "n8n-nodes-base.splitOut", WRITE: "n8n-nodes-base.httpRequest", CHECK_WRITES: "n8n-nodes-base.code",
    TO_UPDATE: "n8n-nodes-base.if", REREAD: "n8n-nodes-base.httpRequest", BUILD_SHEET: "n8n-nodes-base.code",
    SHEET_NEEDED: "n8n-nodes-base.if", WRITE_SHEET: "n8n-nodes-base.httpRequest", CHECK_SHEET: "n8n-nodes-base.code",
    TO_EMAIL: "n8n-nodes-base.if", BUILD_ALERT: "n8n-nodes-base.code", UNEXPECTED: "n8n-nodes-base.set",
    SEND: "n8n-nodes-base.executeWorkflow", STOP: "n8n-nodes-base.stopAndError", ONCE: "n8n-nodes-base.code",
}
STICKIES = {"Start Here", "Setup", "Read Stage", "Look Up Stage", "Account Stage", "Write Stage"}
EXPECTED_EDGES = {
    (TRIGGER, 0, SETTINGS), ("Manual Run", 0, SETTINGS), (SETTINGS, 0, READ), (READ, 0, TOKEN),
    (TOKEN, 0, CHECK), (CHECK, 0, TO_LOOK), (CHECK, 1, UNEXPECTED), (TO_LOOK, 0, LIST_LOOKUPS), (TO_LOOK, 1, TO_UPDATE),
    (LIST_LOOKUPS, 0, LOOKUP), (LOOKUP, 0, DECIDE), (DECIDE, 0, ACCOUNTS_TO), (DECIDE, 1, UNEXPECTED),
    (ACCOUNTS_TO, 0, LIST_ACCOUNTS), (ACCOUNTS_TO, 1, TO_WRITE), (LIST_ACCOUNTS, 0, CREATE_ACCOUNTS),
    (CREATE_ACCOUNTS, 0, PLAN_READ_BACK), (PLAN_READ_BACK, 0, READ_BACK), (PLAN_READ_BACK, 1, UNEXPECTED),
    (READ_BACK, 0, CHECK_ACCOUNTS), (CHECK_ACCOUNTS, 0, TO_WRITE), (CHECK_ACCOUNTS, 1, UNEXPECTED),
    (TO_WRITE, 0, LIST_WRITES), (TO_WRITE, 1, TO_UPDATE), (LIST_WRITES, 0, WRITE), (WRITE, 0, CHECK_WRITES),
    (CHECK_WRITES, 0, TO_UPDATE), (CHECK_WRITES, 1, UNEXPECTED), (TO_UPDATE, 0, REREAD), (TO_UPDATE, 1, TO_EMAIL),
    (REREAD, 0, BUILD_SHEET), (BUILD_SHEET, 0, SHEET_NEEDED), (BUILD_SHEET, 1, UNEXPECTED),
    (SHEET_NEEDED, 0, WRITE_SHEET), (SHEET_NEEDED, 1, TO_EMAIL), (WRITE_SHEET, 0, CHECK_SHEET),
    (CHECK_SHEET, 0, TO_EMAIL), (CHECK_SHEET, 1, UNEXPECTED), (TO_EMAIL, 0, BUILD_ALERT),
    (BUILD_ALERT, 0, SEND), (BUILD_ALERT, 1, UNEXPECTED), (UNEXPECTED, 0, ONCE), (ONCE, 0, SEND), (SEND, 0, STOP),
}
CODE_NODES = (CHECK, DECIDE, PLAN_READ_BACK, CHECK_ACCOUNTS, CHECK_WRITES, BUILD_SHEET, CHECK_SHEET, BUILD_ALERT)

HARNESS = r"""
const fs = require('fs');
const [workflowPath, senderPath, casesPath] = process.argv.slice(2);
const wf = JSON.parse(fs.readFileSync(workflowPath, 'utf8'));
const sender = JSON.parse(fs.readFileSync(senderPath, 'utf8'));
const nodeOf = (w, name) => w.nodes.find((n) => n.name === name);
const inner = (expr) => {
  if (!expr.startsWith('={{') || !expr.endsWith('}}')) throw new Error('not an expression: ' + expr);
  return expr.slice(3, -2);
};
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const realNow = Date.now;
const results = cases.map((c) => {
  Date.now = () => (c.now_ms === undefined ? realNow() : c.now_ms);
  try {
    if (c.kind === 'expr') {
      const ran = (name) => ({ isExecuted: (c.executed || []).includes(name) });
      return { ok: true, out: new Function('$json', '$', 'return (' + inner(c.expr) + ');')(c.json, ran) };
    }
    const w = c.workflow === 'sender' ? sender : wf;
    const code = nodeOf(w, c.node).parameters.jsCode;
    const $input = { all: () => c.items.map((json) => ({ json })), first: () => ({ json: c.items[0] }) };
    const $ = (name) => {
      if (!(name in (c.nodes || {}))) throw new Error('unexpected node reference: ' + name);
      const list = Array.isArray(c.nodes[name]) ? c.nodes[name] : [c.nodes[name]];
      return { first: () => ({ json: list[0] }), all: () => list.map((json) => ({ json })) };
    };
    // n8n's workflow static data: only 'global' is used; the case passes it in and gets it back (as n8n keeps it
    // after a scheduled run), so a test can carry it from one run to the next. "throw": the call fails.
    const store = c.static === 'throw' ? null : c.static || {};
    const $getWorkflowStaticData = (type) => {
      if (type !== 'global') throw new Error('unexpected static data type: ' + type);
      if (store === null) throw new Error('static data could not be loaded');
      return store;
    };
    const out = new Function('$input', '$', '$getWorkflowStaticData', code)($input, $, $getWorkflowStaticData);
    return { ok: true, out, static: store };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  } finally {
    Date.now = realNow;
  }
});
process.stdout.write(JSON.stringify(results));
"""


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def serial(y, m, d):
    return (date(y, m, d) - date(1899, 12, 30)).days


EXPORT_LAYOUT = None  # the export's own SHEET_LAYOUT, evaluated by Node in XtBase.setUpClass
LAYOUT = None  # the export layout without the traveller role (no-traveller mode, ruling F1): the fake sheets' default


def settings(**overrides):
    value = {"DRY_RUN": False, "VALIDITY_RULE": "later", "API_VERSION": "2026-10",
             "SHOP_DOMAIN": "REPLACE_WITH_SHOPIFY_SHOP_DOMAIN", "SHEET_ID": "REPLACE_WITH_XT_INTAKE_SHEET_ID",
             "ACCOUNT_CREATE_CAP": 30, "ACCOUNT_TAG": TAG, "SHEET_LAYOUT": copy.deepcopy(LAYOUT)}
    value.update(overrides)
    return value


def layout(**columns):
    """The export layout with some roles renamed ('' for an optional role that is absent)."""
    value = copy.deepcopy(LAYOUT)
    value["columns"].update(columns)
    return value


def export_layout(**columns):
    """The export layout with some roles renamed: the participant sheets below have no WhatsApp or Trip status column."""
    value = copy.deepcopy(EXPORT_LAYOUT)
    value["columns"].update(columns)
    return value


def row(ready=True, invoice="INV-000123", email="traveller1@example.com", trip="Fake Trip", deposit=None,
        departure=None, status="", code="", created="", ends="", pax=None, name="Fake Traveller"):
    """One fake row in layout v3 order (A-T); `pax` inserts a traveller cell at PAX_AT (see PAX_HEADERS)."""
    deposit = serial(2026, 11, 3) if deposit is None else deposit
    departure = serial(2027, 5, 1) if departure is None else departure
    cells = [ready, 7, name, email, trip, "FT-01", invoice, deposit, "Fake Payer", departure, "No", "",
             departure, code, status, created, ends, "", "", ""]
    if pax is not None:
        cells.insert(PAX_AT, pax)
    while cells and cells[-1] == "":
        cells.pop()  # the Sheets API drops trailing empty cells
    return cells


def sheet(*rows, header=None):
    return {"range": "Travellers!A1:R1000", "majorDimension": "ROWS", "values": [header or HEADERS] + list(rows)}


def customer(num, email):
    return {"id": "gid://shopify/Customer/%d" % num, "defaultEmailAddress": {"emailAddress": email}}


def code_node(num=1, owners=(7001,), uses=0, limit=None, ends="2027-05-01T14:30:00Z", pct=0.15,
              combines=False, typename="DiscountCodeBasic", context="DiscountCustomers"):
    return {"id": "gid://shopify/DiscountCodeNode/%d" % (5000 + num), "codeDiscount": {
        "__typename": typename, "status": "ACTIVE", "usageLimit": limit, "asyncUsageCount": uses, "endsAt": ends,
        "combinesWith": {"orderDiscounts": combines, "productDiscounts": False, "shippingDiscounts": False},
        "customerGets": {"value": {"__typename": "DiscountPercentage", "percentage": pct}},
        "context": {"__typename": context, "customers": [{"id": "gid://shopify/Customer/%d" % o} for o in owners]}}}


def answer(cust=None, code=None, legacy=None, with_legacy=False, similar=None):
    """One lookup answer; `similar` is the phrase search on the email (by default the exact customer, if any)."""
    data = {"customer": cust, "code": code, "similar": {"nodes": similar if similar is not None else ([cust] if cust else [])}}
    if with_legacy:
        data["legacy"] = legacy
    return {"data": data, "extensions": {"cost": {"requestedQueryCost": 4}}}


def iso(text):
    return text.replace(".000Z", "Z")


def create_ok(write, node_num=9001):
    return {"data": {"discountCodeBasicCreate": {"codeDiscountNode": {
        "id": "gid://shopify/DiscountCodeNode/%d" % node_num, "codeDiscount": {
            "__typename": "DiscountCodeBasic", "usageLimit": 3, "endsAt": iso(write["end_iso"]),
            "codes": {"nodes": [{"code": write["code"]}]}}}, "userErrors": []}}}


def adopt_ok(write):
    return {"data": {"discountCodeBasicUpdate": {"codeDiscountNode": {"id": write["node_id"], "codeDiscount": {
        "__typename": "DiscountCodeBasic", "usageLimit": 3, "endsAt": iso(write["end_iso"])}}, "userErrors": []}}}


def default_write_ok(write):
    return {"create": create_ok, "adopt": adopt_ok, "phone": phone_ok, "ends": ends_ok}[write["kind"]](write)


def ends_ok(write):
    """Shopify's answer to an end-date-only update (change or cancel), exactly as planned."""
    return {"data": {"discountCodeBasicUpdate": {"codeDiscountNode": {"id": write["node_id"], "codeDiscount": {
        "__typename": "DiscountCodeBasic", "endsAt": iso(write["end_iso"])}}, "userErrors": []}}}


def account_ok(account, num=7700):
    return {"data": {"customerCreate": {"customer": {"id": "gid://shopify/Customer/%d" % num}, "userErrors": []}}}


def read_back_ok(account, num=7700, **changes):
    """What Read Back Accounts returns for a customer made exactly as planned (`changes` overrides fields)."""
    found = {"id": "gid://shopify/Customer/%d" % num, "firstName": account["first_name"] or None,
             "lastName": account["last_name"] or None, "tags": [TAG],
             "defaultEmailAddress": {"emailAddress": account["email"], "marketingState": "NOT_SUBSCRIBED"}}
    found.update(changes)
    return {"data": {"customer": found}}


def prow(phone="", customer="", **kw):
    """One fake row for PHONE_HEADERS: `row()` with the WhatsApp cell after Email and the customer ID cell set."""
    cells = row(**kw)
    cells += [""] * (len(HEADERS) - len(cells))
    cells[CUSTOMER_AT] = customer
    cells.insert(4, phone)
    while cells and cells[-1] == "":
        cells.pop()
    return cells


def mobile(n, lead="9"):
    """A fake Singapore-shaped 8-digit mobile, built at run time: no phone-shaped text in this public file."""
    return lead + "%07d" % n


def member_no(n, lead="9"):
    """The member-number form of mobile(n): 65 and the 8 digits."""
    return "65" + mobile(n, lead)


def made(n, phone, customer=None, status="DONE", ends=None, code=None):
    """A row made by an earlier run (DONE or ADOPTED, its code, end date and customer); invoice INV-<n>."""
    return prow(phone, str(7000 + n) if customer is None else customer, invoice="INV-%06d" % n,
                email="made%d@example.com" % n, status=status, code=code or "XT-INV%06d" % n,
                created="20 Nov 2026 10:00", ends=serial(2027, 5, 1) if ends is None else ends)


def one_traveller(cells):
    """A made() row of one and the same traveller (one email), so its number may be on several of their codes."""
    return cells[:3] + ["one@example.com"] + cells[4:]


def phone_node(n, number=None, owners=None, ends="2027-05-01T15:59:59Z", typename="DiscountCodeBasic"):
    """A made code as the phone check reads it, with its xb_xt.traveller_phone metafield (None = not set)."""
    node = code_node(n, owners=owners or (7000 + n,), uses=1, limit=3, ends=ends, typename=typename)
    node["travellerPhone"] = None if number is None else {"value": number, "compareDigest": "fake-digest-%d" % n}
    return node


def phone_answer(item, nodes):
    """Look Up Shopify's answer to one phone check item: c1, c2 ... in the item's order (missing code: null)."""
    return {"data": {"c%d" % (k + 1): nodes.get(c["code"]) for k, c in enumerate(item["checks"])}}


def phone_ok(write):
    if write["op"] == "set":
        return {"data": {"metafieldsSet": {"metafields": [{"namespace": "xb_xt", "key": "traveller_phone",
                                                           "value": write["number"]}], "userErrors": []}}}
    return {"data": {"metafieldsDelete": {"deletedMetafields": [{"ownerId": write["node_id"], "namespace": "xb_xt",
                                                                 "key": "traveller_phone"}], "userErrors": []}}}


def reread_of(sheet_value):
    """What Re-read Row Keys returns: the same range as Read Intake Sheet, read again."""
    return copy.deepcopy(sheet_value)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class XtBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global LAYOUT, EXPORT_LAYOUT
        cls.workflow = load(WORKFLOW)
        cls.nodes = {node["name"]: node for node in cls.workflow["nodes"]}
        value = next(a["value"] for a in cls.nodes[SETTINGS]["parameters"]["assignments"]["assignments"]
                     if a["name"] == "SHEET_LAYOUT")
        EXPORT_LAYOUT = cls.expr_raw(value, {})
        LAYOUT = copy.deepcopy(EXPORT_LAYOUT)
        LAYOUT["columns"]["traveller"] = ""
        LAYOUT["columns"]["phone"] = ""  # most fake sheets have no WhatsApp column (#355 S1 adds it)
        LAYOUT["columns"]["trip_status"] = ""  # nor a Trip status column (change or cancel adds it)

    @staticmethod
    def expr_raw(expr, json_value):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            cases_path = Path(tmp) / "cases.json"
            cases_path.write_text(json.dumps([{"kind": "expr", "expr": expr, "json": json_value}]), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SENDER), str(cases_path)],
                                  capture_output=True, text=True, timeout=300, check=True)
        (result,) = json.loads(done.stdout)
        assert result["ok"], result
        return result["out"]

    def run_raw(self, cases):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            cases_path = Path(tmp) / "cases.json"
            cases_path.write_text(json.dumps(cases), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(WORKFLOW), str(SENDER), str(cases_path)],
                                  capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def setUp(self):
        # The workflow's static data, carried from run to run like n8n does after scheduled runs (#355, 8 Dec 2026).
        self.static = {}
        self.now_ms = NOW_MS

    def run_node(self, node, items, nodes, workflow=None):
        case = {"node": node, "items": items, "nodes": nodes, "now_ms": self.now_ms, "static": self.static}
        if workflow:
            case["workflow"] = workflow
        (result,) = self.run_raw([case])
        self.assertTrue(result["ok"], result)
        self.static = result["static"]
        return result["out"]

    def expr(self, expr, json_value, executed=()):
        (result,) = self.run_raw([{"kind": "expr", "expr": expr, "json": json_value, "executed": list(executed)}])
        self.assertTrue(result["ok"], result)
        return result["out"]

    # ---- one node at a time ---- #
    def check(self, sheet_value, run=None, token=None):
        (out,) = self.run_node(CHECK, [{}], {SETTINGS: run or settings(), READ: sheet_value,
                                             TOKEN: token or {"access_token": FAKE_TOKEN, "scope": "read_customers"}})
        return out["json"]

    def decide(self, base, answers):
        (out,) = self.run_node(DECIDE, answers, {CHECK: base, LIST_LOOKUPS: base["lookups"]})
        return out["json"]

    def check_writes(self, upstream, results):
        """`upstream` is what reached Codes To Write: Decide Code Writes' or Check New Accounts' output."""
        (out,) = self.run_node(CHECK_WRITES, results, {LIST_WRITES: upstream["writes"], TO_WRITE: upstream})
        return out["json"]

    def plan_read_back(self, decided, created):
        return [o["json"] for o in self.run_node(PLAN_READ_BACK, created, {LIST_ACCOUNTS: decided["accounts"]})]

    def check_accounts(self, decided, created, read_backs):
        (out,) = self.run_node(CHECK_ACCOUNTS, read_backs, {ACCOUNTS_TO: decided, LIST_ACCOUNTS: decided["accounts"],
                                                            CREATE_ACCOUNTS: created})
        return out["json"]

    def build_sheet(self, upstream, reread, run=None):
        (out,) = self.run_node(BUILD_SHEET, [reread], {TO_UPDATE: upstream, SETTINGS: run or settings()})
        return out["json"]

    def check_sheet(self, built, response):
        (out,) = self.run_node(CHECK_SHEET, [response], {BUILD_SHEET: built})
        return out["json"]

    def alert(self, problems):
        (out,) = self.run_node(BUILD_ALERT, [{"problems": problems}], {})
        return out["json"]["alert"]

    def through_sender(self, alert):
        """The request the Send Alert Email node passes, checked by the shared sender's own first node."""
        self.assertEqual(set(alert), {"severity", "key", "short", "lines", "report"})
        request = {"system": SYSTEM, "severity": alert["severity"], "key": alert["key"], "short": alert["short"],
                   "lines": alert["lines"], "report": alert["report"]}
        (out,) = self.run_node("Validate Alert Request", [request], {}, workflow="sender")
        return out["json"]

    def send(self, alert):
        """The shared sender's own nodes on one request: check it, decide on an empty log, render the email."""
        checked = self.through_sender(alert)
        if checked.get("valid") is not True:
            return {"checked": checked}
        (plan,) = self.run_node("Decide Fold Or Send", [{}], {"Validate Alert Request": checked}, workflow="sender")
        (mail,) = self.run_node("Render Email", [], {"Decide Fold Or Send": plan["json"]}, workflow="sender")
        return {"checked": checked, "subject": plan["json"]["mail"]["subject"], **mail["json"]}

    def assert_table_alert(self, alert, title):
        """One table-first ERROR (#117 email tables E3b): the title is the outcome, one row per problem, one note."""
        report = alert["report"]
        self.assertEqual((alert["severity"], report["title"], report["status"]), ("ERROR", title, "FAIL"))
        self.assertEqual(report["next"], "Forward this email to Claude.")
        self.assertEqual(len(report["notes"]), 1)  # G2 L2
        self.assertTrue(report["notes"][0].startswith("Runbook: docs/xt_trip_discount_codes.md"), report["notes"])
        (section,) = report["sections"]
        self.assertEqual([c["label"] for c in section["columns"]], ["Problem", "Status", "Count", "What happens"])
        # One `lines` entry per table row, then the Next line: the text-only fallback (G2 L3).
        self.assertEqual(alert["lines"], ["- " + r["cells"][0] + (" [" + r["tag"] + "]" if r.get("tag") else "") + " | "
                                          + " | ".join(r["cells"][1:]) for r in section["rows"]]
                         + ["Next: Forward this email to Claude."])
        sent = self.send(alert)
        self.assertIs(sent["checked"].get("valid"), True, sent["checked"])
        self.assertEqual(sent["subject"], alert_subject("XT-CODES", title))
        self.assertEqual(sent["render_code"], "", sent)
        return report, section["rows"]

    def status_of(self, rows, number):
        return next(r for r in rows if r["row"] == number)

    def full_run(self, sheet_value, shopify, run=None, write_results=None, reread=None, sheet_response=None,
                 account_results=None, read_backs=None):
        """Walks the real path: check -> lookups -> decide -> new accounts -> code writes -> sheet.
        `shopify(lookup)` answers a lookup; account k is made as Customer 7700 + k unless the callers say otherwise."""
        trail = {}
        base = trail["check"] = self.check(sheet_value, run)
        upstream = base
        if base["lookups"]:
            decided = trail["decide"] = self.decide(base, [shopify(l) for l in base["lookups"]])
            upstream = decided
            to_accounts = self.expr(self.nodes[ACCOUNTS_TO]["parameters"]["conditions"]["conditions"][0]["leftValue"],
                                    decided)
            self.assertEqual(to_accounts, bool(decided.get("accounts")))
            if to_accounts:
                accounts = decided["accounts"]
                created = trail["created"] = [account_results(a, k) if account_results else account_ok(a, 7700 + k)
                                              for k, a in enumerate(accounts)]
                trail["read_back_requests"] = self.plan_read_back(decided, created)
                backs = [read_backs(a, k) if read_backs else read_back_ok(a, 7700 + k) for k, a in enumerate(accounts)]
                upstream = trail["accounts"] = self.check_accounts(decided, created, backs)
            to_write = self.expr(self.nodes[TO_WRITE]["parameters"]["conditions"]["conditions"][0]["leftValue"], upstream)
            if to_write:
                results = [write_results(w) if write_results else default_write_ok(w) for w in upstream["writes"]]
                upstream = trail["written"] = self.check_writes(upstream, results)
        trail["to_update"] = self.expr(self.nodes[TO_UPDATE]["parameters"]["conditions"]["conditions"][0]["leftValue"],
                                       upstream)
        if trail["to_update"]:
            built = trail["built"] = self.build_sheet(upstream, reread or reread_of(sheet_value), run)
            upstream = built
            if built["expected"]:
                response = sheet_response or {"spreadsheetId": "fake", "responses": [{} for _ in built["body"]["data"]]}
                upstream = trail["sheet"] = self.check_sheet(built, response)
        trail["final"] = upstream
        return trail


class XtShapeTests(XtBase):
    def test_inactive_no_saved_executions_and_free_of_live_identity(self):
        wf = self.workflow
        self.assertEqual(wf["name"], "XT Trip Discount Codes")
        self.assertIs(wf["active"], False)
        self.assertIsNone(wf["staticData"])
        self.assertEqual(wf["settings"], {"executionOrder": "v1", "callerPolicy": "workflowsFromSameOwner",
                                          "timezone": "Asia/Singapore", "saveDataErrorExecution": "none",
                                          "saveDataSuccessExecution": "none", "saveManualExecutions": False,
                                          "saveExecutionProgress": False})
        text = WORKFLOW.read_text(encoding="utf-8")
        for forbidden in ('"credentials"', "webhookId", "instanceId", "activeVersionId", "@x-boundaries", "myshopify.com",
                          "docs.google.com", "$env", "$vars", "process.", "require("):
            self.assertNotIn(forbidden, text, forbidden)
        self.assertRegex(text, r"^[\x00-\x7F]*$", "ASCII only")

    def test_node_set_and_exact_graph(self):
        nodes = {n["name"]: n["type"] for n in self.workflow["nodes"]}
        self.assertEqual({k for k, v in nodes.items() if v == "n8n-nodes-base.stickyNote"}, STICKIES)
        self.assertEqual({k: v for k, v in nodes.items() if k not in STICKIES}, NODE_TYPES)
        edges = {(src, i, c["node"]) for src, out in self.workflow["connections"].items()
                 for i, targets in enumerate(out["main"]) for c in targets}
        self.assertEqual(edges, EXPECTED_EDGES)

    def test_settings_dry_run_rule_and_placeholders(self):
        values = {a["name"]: a["value"] for a in self.nodes[SETTINGS]["parameters"]["assignments"]["assignments"]}
        layout_expr = values.pop("SHEET_LAYOUT")
        self.assertEqual(values, {"DRY_RUN": True, "VALIDITY_RULE": "later", "API_VERSION": "2026-10",
                                  "SHOP_DOMAIN": "REPLACE_WITH_SHOPIFY_SHOP_DOMAIN",
                                  "SHEET_ID": "REPLACE_WITH_XT_INTAKE_SHEET_ID", "ACCOUNT_CREATE_CAP": 30,
                                  "ACCOUNT_TAG": TAG})
        self.assertTrue(layout_expr.startswith("={{ ({") and layout_expr.endswith("}) }}"))
        self.assertEqual(sorted(EXPORT_LAYOUT), ["columns", "invoice_pattern", "last_row", "tab", "version"])
        self.assertEqual(sorted(EXPORT_LAYOUT["columns"]), sorted(["ready", "invoice", "traveller", "name", "email", "phone",
                                                                   "trip", "trip_status",
                                                                   "deposit",
                                                            "departure", "code", "ends", "valid_until", "status",
                                                            "message", "customer", "checked", "made"]))

    def test_credentials_are_by_type_only_and_on_the_right_nodes(self):
        auth = {n["name"]: (n["parameters"].get("authentication"), n["parameters"].get("genericAuthType")
                            or n["parameters"].get("nodeCredentialType"))
                for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"}
        self.assertEqual(auth, {
            READ: ("predefinedCredentialType", "googleSheetsOAuth2Api"),
            TOKEN: ("genericCredentialType", "httpCustomAuth"),
            LOOKUP: ("none", None), WRITE: ("none", None), CREATE_ACCOUNTS: ("none", None), READ_BACK: ("none", None),
            REREAD: ("predefinedCredentialType", "googleSheetsOAuth2Api"),
            WRITE_SHEET: ("predefinedCredentialType", "googleSheetsOAuth2Api")})
        for name in (LOOKUP, WRITE, CREATE_ACCOUNTS, READ_BACK):
            headers = self.nodes[name]["parameters"]["headerParameters"]["parameters"]
            self.assertEqual(headers, [{"name": "X-Shopify-Access-Token",
                                        "value": "={{ $('Get Shopify Access Token').first().json.access_token }}"}])
        token = self.nodes[TOKEN]["parameters"]
        self.assertEqual(token["bodyParameters"]["parameters"], [{"name": "grant_type", "value": "client_credentials"}])
        for n in self.workflow["nodes"]:
            if n["type"] == "n8n-nodes-base.httpRequest":
                self.assertEqual(n["parameters"]["options"]["redirect"], {"redirect": {"followRedirects": False}}, n["name"])

    def test_sheet_ranges_are_exact(self):
        base = "=https://sheets.googleapis.com/v4/spreadsheets/{{ $('Run Settings').first().json.SHEET_ID }}"
        self.assertEqual(self.nodes[READ]["parameters"]["url"], self.nodes[REREAD]["parameters"]["url"])
        self.assertTrue(self.nodes[READ]["parameters"]["url"].startswith(base + "/values/{{ encodeURIComponent("))
        self.assertEqual(self.nodes[WRITE_SHEET]["parameters"]["url"], base + "/values:batchUpdate")
        rng = self.nodes[READ]["parameters"]["url"][len(base + "/values/{{ "):-len(" }}")]
        (out,) = self.run_raw([{"kind": "expr", "expr": "={{ " + rng.replace("$('Run Settings').first().json", "$json")
                                + " }}", "json": settings(SHEET_LAYOUT=layout() | {"tab": "XT intake"})}])
        # ' and ! are valid in a URL path; G2 L6: one row past last_row is read, so a longer sheet is seen.
        self.assertEqual(out["out"], "'XT%20intake'!A1%3AZZ1001")
        for name in (READ, REREAD):
            query = {p["name"]: p["value"] for p in self.nodes[name]["parameters"]["queryParameters"]["parameters"]}
            self.assertEqual(query, {"majorDimension": "ROWS", "valueRenderOption": "UNFORMATTED_VALUE",
                                     "dateTimeRenderOption": "SERIAL_NUMBER"})
            self.assertEqual(self.nodes[name]["parameters"]["method"], "GET")

    def test_reads_retry_and_code_writes_never_retry(self):
        for name in (READ, TOKEN, LOOKUP, READ_BACK, REREAD, WRITE_SHEET):
            self.assertIs(self.nodes[name].get("retryOnFail"), True, name)
        for name in (READ, TOKEN, LOOKUP, CREATE_ACCOUNTS, READ_BACK, WRITE, REREAD, WRITE_SHEET):
            self.assertEqual(self.nodes[name]["onError"], "continueRegularOutput", name)
            self.assertIs(self.nodes[name]["alwaysOutputData"], True, name)
        self.assertIs(self.nodes[WRITE]["retryOnFail"], False, "a repeated create would fail as taken")
        self.assertIs(self.nodes[CREATE_ACCOUNTS]["retryOnFail"], False, "an account is made at most once per run")
        for name in (LOOKUP, CREATE_ACCOUNTS, READ_BACK, WRITE):
            self.assertEqual(self.nodes[name]["parameters"]["options"]["batching"],
                             {"batch": {"batchSize": 1, "batchInterval": 500}}, name)
            self.assertEqual(self.nodes[name]["parameters"]["jsonBody"],
                             "={{ JSON.stringify({ query: $json.query, variables: $json.variables }) }}")
        for name in (READ, TOKEN, REREAD, WRITE_SHEET):
            self.assertIs(self.nodes[name].get("executeOnce"), True, name)

    def test_only_code_mutations_and_one_customer_create(self):
        # Owner, 1 Dec 2026 (#355): the workflow may make a customer when none has the email; it never edits, tags,
        # invites, subscribes, merges or deletes one.
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(sorted(set(re.findall(r"\b(discount\w+(?:Create|Update|Delete|Activate|Deactivate))\b", text))),
                         ["discountCodeBasicCreate", "discountCodeBasicUpdate"])
        self.assertEqual(sorted(set(re.findall(r"\b(customer[A-Z]\w*)\(", text))), ["customerByIdentifier", "customerCreate"])
        # #355 S1: the traveller's phone goes onto the discount code (a metafield), never onto a customer.
        self.assertEqual(sorted(set(re.findall(r"\b(metafields?[A-Z]\w*)\(", text))), ["metafieldsDelete", "metafieldsSet"])
        self.assertEqual(text.count("phone: 'Phone (WhatsApp)'"), 1, "the one sheet layout role")
        text = text.replace("phone: 'Phone (WhatsApp)'", "")
        for forbidden in ("customerUpdate", "customerDelete", "tagsAdd", "tagsRemove", "customerSet", "customerMerge",
                          "customerSendAccountInviteEmail", "customerEmailMarketingConsentUpdate",
                          "customerGenerateAccountActivationUrl", "emailMarketingConsent", "phone:", "addresses:",
                          "discountCodeDelete", "discountCodeBulk", "write_customers"):
            self.assertNotIn(forbidden, text, forbidden)
        self.assertEqual(len(re.findall(r"\bmutation\b", text)), 6)  # change or cancel (#355, 17 Dec 2026): XtCodeEnds

    def test_alert_call_pins_the_system_and_every_email_ends_the_run_as_failed(self):
        params = self.nodes[SEND]["parameters"]
        self.assertEqual(params["workflowId"], {"__rl": True, "value": "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID",
                                                "mode": "id"})
        self.assertEqual(params["workflowInputs"]["value"], {
            "system": SYSTEM, "severity": "={{ $json.alert.severity }}", "key": "={{ $json.alert.key }}",
            "short": "={{ $json.alert.short }}", "lines": "={{ $json.alert.lines }}", "report": "={{ $json.alert.report }}"})
        self.assertEqual([(s["id"], s["type"]) for s in params["workflowInputs"]["schema"]],
                         [("system", "string"), ("severity", "string"), ("key", "string"), ("short", "string"),
                          ("lines", "array"), ("report", "object")])
        self.assertEqual(self.workflow["connections"][SEND]["main"], [[{"node": STOP, "type": "main", "index": 0}]])
        self.assertEqual(self.nodes[STOP]["parameters"]["errorType"], "errorMessage")

    def test_code_nodes_use_their_error_output(self):
        for name in CODE_NODES:
            node = self.nodes[name]
            self.assertEqual(node["onError"], "continueErrorOutput", name)
            self.assertEqual(node["parameters"]["mode"], "runOnceForAllItems", name)
            uses_store = "$getWorkflowStaticData" in node["parameters"]["jsCode"]
            self.assertIs(uses_store, name in (DECIDE, BUILD_ALERT), name + ": only the day record's readers use static data")
            self.assertNotIn("$json", node["parameters"]["jsCode"], name + ": $json is not set in run-once-for-all mode")
        once = self.nodes[ONCE]
        self.assertNotIn("onError", once, "it never throws: a record it cannot use sends the alert")
        self.assertEqual(once["parameters"]["mode"], "runOnceForAllItems")
        self.assertNotIn("$json", once["parameters"]["jsCode"])
        self.assertIn("$getWorkflowStaticData('global')", once["parameters"]["jsCode"])

    def test_notes_readme_runbook_and_ci(self):
        stickies = "\n".join(self.nodes[n]["parameters"]["content"] for n in STICKIES)
        for text in ("Makes a Shopify customer only when no customer has this email", "never edits, tags or invites",
                     "ACCOUNT_CREATE_CAP", "ACCOUNT_TAG", "DRY_RUN", "XT-CODES", "REPLACE_WITH_SHOPIFY_SHOP_DOMAIN",
                     "REPLACE_WITH_XT_INTAKE_SHEET_ID", "REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID", "300", "30",
                     "docs/xt_trip_discount_codes.md"):
            self.assertIn(text, stickies)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("### xt_trip_discount_codes.workflow.json", readme)
        self.assertIn("Live since 1 Dec 2026", readme)
        self.assertIn("`XT-CODES`", readme)
        self.assertIn("XT trip discount codes", ROOT_README.read_text(encoding="utf-8"))
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for text in ("read_customers", "read_discounts", "write_discounts", "write_customers", "httpCustomAuth",
                     "`ACCOUNT_CREATE_CAP`", "`ACCOUNT_TAG`", "`too_many_accounts`", "`account_failed`", "Account created",
                     "googleSheetsOAuth2Api", "| O2 |", "| O4 |", "| X6 |", "| X7 |", "OK XT CODES ACTIVATE"):
            self.assertIn(text, runbook)
        self.assertNotIn("never creates, edits or tags a shopify customer", runbook.lower())
        # Owner, 8 Dec 2026: every 15 minutes, the daily brake, once-a-day emails, and the new live-update gate.
        for text in ("every 15 minutes from 09:00 to 21:45 SGT", "OK XT CODES EVERY 15 MIN", "| X9 |",
                     "outside 09:00-21:50 SGT", "`daily_limit`", "`xtDay`", "never send `staticData`",
                     "Daily limit of 30 travellers reached; tried again from midnight."):
            self.assertIn(text, runbook)
        self.assertNotIn("Each morning at 10 am", runbook)
        self.assertNotIn("no static data", runbook)
        # G2 R1 and R2 (8 Dec 2026), and the owner's ruling that the queue drains by itself: the floor and the overlap
        # window are named; the no-running-execution check, not a run length, protects the X9 writes.
        for text in ("they are done automatically at later runs, up to 30 a day, in the order they appear in the sheet",
                     "**No email for a queue that drains", "| `queue_stuck` |", "| `day_record_unreadable` |",
                     "**Held since (`xtHeld`", "**Durable floor",
                     "**What the floor cannot cover:**", "takes more than 15 minutes", "An alert may then be emailed twice",
                     "that check is what protects the X9 writes", "node:Every 15 Min 09:00-21:45 SGT"):
            self.assertIn(text, runbook)
        for text in ("Ticking many rows at once is fine", "take a few minutes at most", "its count starts again",
                     "The brake holds all of them", "until some are unticked", "none is made, they show `HELD`"):
            self.assertNotIn(text, runbook)
        self.assertIn("never below the rows the sheet shows made today", stickies)
        self.assertIn("`queue_stuck`", stickies)
        self.assertNotIn("You get one email that day", runbook)  # held rows send no email (Controller, 8 Dec 2026)
        for text in ("every 15 minutes", "`xtDay`", "at most once a Singapore day", "Unexpected Alert Once A Day"):
            self.assertIn(text, stickies)
        self.assertNotIn("daily 10:00", stickies)
        self.assertIn("`Every 15 Min` (Schedule, cron `*/15 * * * *`", readme)  # owner INT-AUT355-006
        self.assertIn("Every 15 minutes from 09:00 to 21:45 SGT", ROOT_README.read_text(encoding="utf-8"))
        # G2 M1: the runbook names the written columns of the agreed layout, and the X6 rollback never touches the
        # consultant's own columns; G2 L3: X6 stops when any other row is ticked Ready.
        self.assertNotRegex(runbook, r"\bL:R\b|L<row>|R<row>")
        x6 = next(line for line in runbook.splitlines() if line.startswith("| X6 |"))
        written = ("`Code valid until`, `Discount code`, `Code status`, `Code created in Shopify (SGT)`, "
                   "`Shopify end date (SGT)`, `Message`, `Shopify customer ID`")
        for text in (written, "put every written column back to the value noted before the run",
                     "Never touch the consultant's columns", "if any other row is ticked Ready",
                     "for row `<n>` only"):
            self.assertIn(text, x6)
        # Layout v3 is two blocks named by header: no fixed column letters in the runbook's layout text.
        self.assertIn("the last eight columns, in this order", runbook)
        self.assertNotRegex(x6, r"\b[A-T], [A-T]\b")
        self.assertIn("| `traveller` (`Participant no. on booking` in layout v3; `''` = no such column, numbers from row order, "
                      "ruling F1) | read | no |",
                      runbook)
        self.assertIn("`valid_until` (ruling F2: the same end date)", runbook)
        self.assertIn("A `DONE` or `ADOPTED` row never gets a new name, a second code or a move", runbook)
        self.assertIn("Google Sheets API", runbook)
        self.assertIn("7 days", runbook)
        for status in STATUSES:
            self.assertIn("`%s`" % status, runbook)
        ci = CI.read_text(encoding="utf-8")
        for path in ("n8n-workflows/xt_trip_discount_codes.workflow.json", "tests/test_xt_trip_discount_codes_workflow.py",
                     "docs/xt_trip_discount_codes.md", "n8n-workflows/ops_alert_email.workflow.json",
                     "n8n-workflows/scripts/validate-n8n-workflows.cjs", "n8n-workflow-policy.json",
                     ".github/workflows/xt-trip-discount-codes-tests.yml"):
            self.assertIn('- "%s"' % path, ci)
        self.assertIn("python -m unittest tests.test_xt_trip_discount_codes_workflow -v", ci)

    def test_health_wiring_watches_and_counts_this_workflow(self):
        health = load(HEALTH)
        judge = next(n for n in health["nodes"] if n["name"] == "Judge And Build Email")["parameters"]["jsCode"]
        self.assertIn("{ id: 'REPLACE_WITH_XT_CODES_WORKFLOW_ID', label: 'XT trip codes', errors: false, bind_later: true }",
                      judge)
        read = next(n for n in health["nodes"] if n["name"] == "Read XT Code Errors")["parameters"]
        self.assertEqual(read["filters"]["conditions"][0], {"keyName": "system", "condition": "eq", "keyValue": SYSTEM})


class XtCheckRowsTests(XtBase):
    def test_run_level_refusals_write_nothing(self):
        renamed = [h if h != "Discount code" else "Code" for h in HEADERS]
        cases = {
            "settings_invalid": dict(run=settings(VALIDITY_RULE="Later")),
            "sheet_read_failed": dict(sheet_value={"error": "403 forbidden"}),
            "sheet_layout_changed": dict(sheet_value=sheet(row(), header=renamed)),
            "token_failed": dict(token={"error": "401"}),
        }
        for code, kw in cases.items():
            out = self.check(kw.get("sheet_value", sheet(row())), kw.get("run"), kw.get("token"))
            self.assertEqual((out["mode"], out["updates"], out["lookups"], out["problems"]),
                             ("failed", [], [], [{"code": code, "count": 1}]), code)
        # G2 L6: last_row 1000 = 999 data rows; the 1000th data row (read because the range runs one row past
        # last_row) stops the run, never skipped silently.
        out = self.check({"values": [HEADERS] + [row(invoice="INV-%06d" % i, ready=False) for i in range(1000)]})
        self.assertEqual(out["problems"], [{"code": "sheet_too_long", "count": 1}])
        out = self.check({"values": [HEADERS] + [row(invoice="INV-%06d" % i, ready=False) for i in range(999)]})
        self.assertEqual(out["problems"], [])
        self.assertEqual(self.check(sheet(row(), header=HEADERS + ["Email"]))["problems"][0]["code"],
                         "sheet_layout_changed")
        self.assertEqual(self.check(sheet(row()), token={"access_token": ""})["problems"][0]["code"], "token_failed")
        bad_layouts = [None, "x", layout(email=""), layout(email="Discount code"), layout(extra="X"),
                       layout() | {"tab": "a'b"}, layout() | {"last_row": 1}, layout() | {"invoice_pattern": "^INV-[0-9]+$"},
                       layout() | {"invoice_pattern": "(["}, layout(trip=5), layout() | {"version": 2},
                       layout() | {"version": "3"}, {k: v for k, v in layout().items() if k != "version"}]
        for bad in bad_layouts:
            out = self.check(sheet(row()), settings(SHEET_LAYOUT=bad))
            self.assertEqual(out["problems"], [{"code": "settings_invalid", "count": 1}], bad)
        out = self.check(sheet(row()), settings(SHEET_LAYOUT=layout(traveller=PAX)))
        self.assertEqual(out["problems"], [{"code": "sheet_layout_changed", "count": 1}], "a named header must exist")
        out = self.check(sheet(row()), settings(SHEET_LAYOUT=copy.deepcopy(EXPORT_LAYOUT)))
        self.assertEqual(out["problems"], [{"code": "sheet_layout_changed", "count": 1}],
                         "the export needs the participant column in the sheet")

    def test_skips_rows_not_ready_and_final_rows(self):
        out = self.check(sheet(row(ready=False), row(invoice="INV-000002", status="DONE"),
                               row(invoice="INV-000003", status="ADOPTED"),
                               row(invoice="INV-000004", status="EXPIRED_NO_ACCOUNT"),
                               row(invoice="INV-000005", ready="TRUE")))
        self.assertEqual((out["mode"], out["lookups"], out["updates"], out["problems"]), ("no_change", [], [], []))

    def test_old_and_retried_statuses_are_checked_again(self):
        # Layout v2 rule 1: the consultant's own Active / Expired (or anything not on the list) = not processed yet.
        values = ["Active", "Expired", "", "NEEDS_SHOPIFY_ACCOUNT", "ERROR", "HELD", "CONFLICT", "CHECK_ROW", "needs_email"]
        rows = [row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % i, status=v) for i, v in enumerate(values)]
        out = self.check(sheet(*rows))
        self.assertEqual([l["row"] for l in out["lookups"]], list(range(2, 2 + len(values))))

    def test_a_filled_code_column_is_only_a_hint(self):
        # Layout v2 rule 2: the pre-filled code column does not mean the code exists; Shopify is still asked.
        (l,) = self.check(sheet(row(code="XT-INV000123", status="Active")))["lookups"]
        self.assertEqual(l["code"], "XT-INV000123")
        out = self.decide(self.check(sheet(row(code="XT-INV000123", status="Active"))),
                          [answer(customer(7001, "traveller1@example.com"))])
        self.assertEqual(out["writes"][0]["kind"], "create")

    def test_check_row_names_every_bad_field(self):
        out = self.check(sheet(
            row(invoice="INV123", deposit="3 Nov 2026", departure=serial(2026, 10, 1), email="not-an-email"),
            row(invoice="INV-000002", deposit=serial(2026, 11, 3), departure=serial(2026, 11, 2), email="t2@example.com"),
            row(invoice="INV-000003", email=""))) # a row without problems in the fields CHECK_ROW checks
        rows = out["updates"]
        self.assertEqual(self.status_of(rows, 2)["message"], "Check: Invoice no. (deposit), Deposit date, Email.")
        self.assertEqual(self.status_of(rows, 3)["message"], "Check: Departure date (before Deposit date).")
        self.assertEqual([r["status"] for r in rows], ["CHECK_ROW", "CHECK_ROW", "NEEDS_EMAIL"])
        self.assertEqual(out["lookups"], [])

    def test_needs_email_and_same_email_on_the_same_trip(self):
        out = self.check(sheet(row(email=""), row(invoice="INV-000002", email=" Lead@Example.com "),
                               row(invoice="INV-000003", email="lead@example.com"),
                               row(invoice="INV-000004", email="lead@example.com", trip="Other Trip"),
                               row(invoice="INV-000999", email="done@example.com", status="DONE"),
                               row(invoice="INV-000005", email="DONE@example.com")))
        self.assertEqual(out["updates"], [], "rows wait for the lookups, then Decide Code Writes writes them all")
        rows = {u["row"]: u for u in out["decided"]}
        self.assertEqual(rows[2]["status"], "NEEDS_EMAIL")
        self.assertEqual(rows[4]["message"], "Same email as row 3 on the same trip. Each traveller needs their own email.")
        self.assertEqual(rows[7]["message"], "Same email as row 6 on the same trip. Each traveller needs their own email.")
        self.assertEqual({rows[4]["status"], rows[7]["status"]}, {"CHECK_EMAIL"})
        self.assertEqual([l["row"] for l in out["lookups"]], [3, 5])
        self.assertEqual(out["lookups"][0]["email"], "lead@example.com")

    def test_a_second_row_of_the_same_invoice_gets_02_and_so_on(self):
        # Controller ruling F1 (24 Nov 2026): the first row of an invoice is XT-INV<digits>; the 2nd, 3rd ... rows
        # with the same invoice, in row order and whatever their state, get -02, -03 ...
        out = self.check(sheet(row(email="a@example.com"), row(invoice="INV-000999", email="z@example.com"),
                               row(email="b@example.com", ready=False), row(email="c@example.com"),
                               row(email="d@example.com", status="DONE"), row(email="e@example.com")))
        self.assertEqual([(l["row"], l["code"], l["legacy"], l["variables"]["withLegacy"]) for l in out["lookups"]],
                         [(2, "XT-INV000123", "", False), (3, "XT-INV000999", "", False),
                          (5, "XT-INV000123-03", "", False), (7, "XT-INV000123-05", "", False)])
        self.assertEqual(out["decided"], [], "a repeated invoice is not a row problem")
        out = self.decide(self.check(sheet(row(), row(email="t2@example.com"))),
                          [answer(customer(7001, "traveller1@example.com")), answer(customer(7002, "t2@example.com"))])
        self.assertEqual([(w["code"], w["customer"]) for w in out["writes"]],
                         [("XT-INV000123", "7001"), ("XT-INV000123-02", "7002")])

    def test_one_code_per_invoice_row(self):
        # No traveller column, so the code is XT-INV<digits> and there is no old name.
        (first,) = self.check(sheet(row()))["lookups"]
        self.assertEqual((first["code"], first["legacy"]), ("XT-INV000123", ""))
        self.assertEqual(first["variables"], {"email": "traveller1@example.com",
                                              "emailQuery": 'email:"traveller1@example.com"', "code": "XT-INV000123",
                                              "legacy": "XT-INV000123", "withLegacy": False, "withCustomer": True})
        self.assertIn("customerByIdentifier(identifier: {emailAddress: $email})", first["query"])
        # The customer search (a phrase query on the quoted email) only ever blocks a new account; the code goes to
        # the exact match above.
        self.assertEqual(first["query"].count("customers("), 1)
        self.assertIn("customers(first: 5, query: $emailQuery)", first["query"])
        self.assertEqual(first["siblings"], [])
        self.assertNotIn("$s1", first["query"])

    def test_a_traveller_column_gives_numbered_codes(self):
        run = settings(SHEET_LAYOUT=layout(traveller=PAX))
        out = self.check(sheet(row(pax=1), row(pax=12, email="t12@example.com"), row(pax="x", email="tx@example.com"),
                               header=PAX_HEADERS), run)
        first, other = out["lookups"]
        self.assertEqual((first["code"], first["legacy"], first["variables"]["withLegacy"]),
                         ("XT-INV000123-01", "XT-INV000123", True))
        self.assertEqual((other["code"], other["legacy"], other["variables"]["withLegacy"]), ("XT-INV000123-12", "", False))
        (bad,) = out["decided"]
        self.assertEqual((bad["status"], bad["message"]), ("CHECK_ROW", "Check: Participant no. on booking."))
        # No suffix only when the invoice is on one row and that row is participant 1 (owner, 1 Dec 2026): a lone
        # row with another number keeps its -NN, so it never takes the plain name of a deleted participant 1.
        (single,) = self.check(sheet(row(pax="1"), header=PAX_HEADERS), run)["lookups"]
        self.assertEqual((single["code"], single["legacy"], single["variables"]["withLegacy"]), ("XT-INV000123", "", False))
        (single,) = self.check(sheet(row(pax="7"), header=PAX_HEADERS), run)["lookups"]
        self.assertEqual((single["code"], single["legacy"], single["variables"]["withLegacy"]),
                         ("XT-INV000123-07", "", False))
        pair = self.check(sheet(row(pax=7), row(pax=1, email="b@example.com", ready=False), header=PAX_HEADERS), run)
        self.assertEqual([l["code"] for l in pair["lookups"]], ["XT-INV000123-07"])
        twins = self.check(sheet(row(pax=2), row(pax=2, email="b@example.com"), header=PAX_HEADERS), run)
        self.assertEqual(twins["updates"][0]["message"],
                         "Check: Invoice no. (deposit) and Participant no. on booking (same as row 3).")
        for blank in ("", 1.5, 0, "1a"):
            (u,) = self.check(sheet(row(pax=blank), row(pax=2, email="b@example.com", ready=False), header=PAX_HEADERS),
                              run)["updates"]
            self.assertEqual((u["row"], u["status"], u["message"]),
                             (2, "CHECK_ROW", "Check: Participant no. on booking."), blank)

    def test_end_date_rule(self):
        def end(deposit, departure, rule="later"):
            (l,) = self.check(sheet(row(deposit=deposit, departure=departure)), settings(VALIDITY_RULE=rule))["lookups"]
            return l["end_iso"], l["end_label"], l["end_serial"]

        self.assertEqual(end(serial(2026, 11, 3), serial(2027, 5, 1)),
                         ("2027-11-03T15:59:59.000Z", "3 Nov 2027 23:59", serial(2027, 11, 3)))
        self.assertEqual(end(serial(2026, 11, 3), serial(2028, 1, 9))[:2], ("2028-01-09T15:59:59.000Z", "9 Jan 2028 23:59"))
        self.assertEqual(end(serial(2026, 11, 3), serial(2027, 5, 1), "earlier")[:2],
                         ("2027-05-01T15:59:59.000Z", "1 May 2027 23:59"))
        self.assertEqual(end(serial(2028, 2, 29), serial(2028, 3, 1))[:2], ("2029-02-28T15:59:59.000Z", "28 Feb 2029 23:59"))
        self.assertEqual(end(serial(2026, 11, 3) + 0.75, serial(2027, 5, 1))[:2], ("2027-11-03T15:59:59.000Z", "3 Nov 2027 23:59"))

    def test_expired_rows_look_up_codes_only(self):
        (l,) = self.check(sheet(row(deposit=serial(2025, 1, 2), departure=serial(2025, 3, 1))))["lookups"]
        self.assertIs(l["expired"], True)
        self.assertIs(l["variables"]["withCustomer"], False)
        (l,) = self.check(sheet(row(deposit=serial(2025, 11, 24), departure=serial(2026, 1, 1))))["lookups"]
        self.assertIs(l["expired"], False, "ends 24 Nov 2026 23:59 SGT, the run is at 10:00")

    def test_lookup_brake(self):
        rows = [row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % i) for i in range(301)]
        out = self.check(sheet(*rows))
        self.assertEqual((out["lookups"], out["problems"]), ([], [{"code": "too_many_rows", "count": 301}]))
        self.assertEqual({u["status"] for u in out["updates"]}, {"HELD"})
        self.assertEqual(len(out["updates"]), 301)
        out = self.check(sheet(*rows[:300]))
        self.assertEqual((len(out["lookups"]), out["problems"]), (300, []))

    def test_dry_run_writes_nothing_and_sends_nothing(self):
        out = self.check(sheet(row(email=""), row(invoice="INV-000002", email="t2@example.com")), settings(DRY_RUN=True))
        self.assertEqual((out["dry_run"], out["updates"], out["problems"]), (True, [], []))
        self.assertEqual(out["plan"], [{"row": 2, "status": "NEEDS_EMAIL", "message": "Add this traveller's own email."}])
        rows = [row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % i) for i in range(301)]
        out = self.check(sheet(*rows), settings(DRY_RUN=True))
        self.assertEqual((out["mode"], out["updates"], out["problems"]), ("dry_run", [], []))
        self.assertEqual(out["summary"]["held"], 301)
        for value in ("yes", None, "false", 0):
            self.assertIs(self.check(sheet(row(email="")), settings(DRY_RUN=value))["dry_run"], True, value)


class XtDecideTests(XtBase):
    def base(self, *rows, **run):
        return self.check(sheet(*(rows or (row(),))), settings(**run))

    def numbered(self, *rows):
        return self.check(sheet(*rows, header=PAX_HEADERS), settings(SHEET_LAYOUT=export_layout(phone="", trip_status="")))

    def test_with_account_creation_off_a_row_without_an_account_waits(self):
        out = self.decide(self.base(ACCOUNT_CREATE_CAP=0), [answer()])
        (u,) = out["updates"]
        self.assertEqual((u["status"], out["writes"], out["problems"]), ("NEEDS_SHOPIFY_ACCOUNT", [], []))
        self.assertIn("sign up online with this email", u["message"])

    def test_create_uses_exactly_the_owner_defaults(self):
        out = self.decide(self.base(), [answer(customer(7001, "Traveller1@Example.com"))])
        (w,) = out["writes"]
        self.assertEqual((w["kind"], w["code"], w["customer"], w["row"], w["end_serial"]),
                         ("create", "XT-INV000123", "7001", 2, serial(2027, 11, 3)))
        self.assertEqual(w["variables"], {"basicCodeDiscount": {
            "title": "XT-INV000123", "code": "XT-INV000123", "startsAt": "2026-11-24T02:00:00.000Z",
            "endsAt": "2027-11-03T15:59:59.000Z", "customerGets": {"value": {"percentage": 0.15}, "items": {"all": True}},
            "context": {"customers": {"add": ["gid://shopify/Customer/7001"]}}, "usageLimit": 3,
            "appliesOncePerCustomer": False,
            "combinesWith": {"orderDiscounts": False, "productDiscounts": False, "shippingDiscounts": False},
            "tags": ["X-Trekkers"]}})
        self.assertTrue(w["query"].startswith("mutation XtCodeCreate($basicCodeDiscount: DiscountCodeBasicInput!)"))
        self.assertEqual(out["mode"], "write")

    def test_email_must_match_exactly(self):
        out = self.decide(self.base(), [answer(customer(7001, "traveller1.other@example.com"))])
        self.assertEqual((out["updates"][0]["status"], out["writes"]), ("CHECK_EMAIL", []))
        out = self.decide(self.base(), [answer({"id": "gid://shopify/Customer/7001", "defaultEmailAddress": None})])
        self.assertEqual(out["updates"][0]["status"], "CHECK_EMAIL")

    def test_adopt_a_hand_made_code_with_one_update(self):
        old = code_node(owners=(7001,), uses=0, limit=None, ends="2027-07-03T15:59:00Z")
        out = self.decide(self.base(row(status="Active", code="XT-INV000123")),
                          [answer(customer(7001, "traveller1@example.com"), old)])
        (w,) = out["writes"]
        self.assertEqual((w["kind"], w["code"], w["node_id"]), ("adopt", "XT-INV000123", old["id"]))
        self.assertEqual(w["variables"], {"id": old["id"], "basicCodeDiscount": {
            "usageLimit": 3, "endsAt": "2027-11-03T15:59:59.000Z",
            "combinesWith": {"orderDiscounts": False, "productDiscounts": False, "shippingDiscounts": False}}})
        self.assertTrue(w["query"].startswith("mutation XtCodeAdopt($id: ID!, $basicCodeDiscount: DiscountCodeBasicInput!)"))

    def test_with_a_traveller_column_the_old_name_is_adopted_for_traveller_one_only(self):
        old = code_node(owners=(7001,))
        partner = row(pax=2, email="t2@example.com", ready=False)  # a second row: the invoice's codes get -NN
        out = self.decide(self.numbered(row(pax=1), partner), [answer(customer(7001, "traveller1@example.com"), None, old,
                                                                      with_legacy=True)])
        self.assertEqual((out["writes"][0]["kind"], out["writes"][0]["code"]), ("adopt", "XT-INV000123"))
        out = self.decide(self.numbered(row(pax=1, ready=False), row(pax=2, email="t2@example.com")),
                          [answer(customer(7002, "t2@example.com"), None, code_node(owners=(7002,)))])
        self.assertEqual(out["writes"][0]["kind"], "create")
        out = self.decide(self.numbered(row(pax=1), partner), [answer(customer(7001, "traveller1@example.com"), code_node(),
                                                                      code_node(2), with_legacy=True)])
        self.assertEqual(out["updates"][0]["message"], "Both XT-INV000123 and XT-INV000123-01 exist. Tell XB.")

    def test_a_code_already_at_the_defaults_needs_no_write(self):
        done = code_node(owners=(7001,), uses=1, limit=3, ends="2027-11-03T15:59:59Z")
        out = self.decide(self.base(), [answer(customer(7001, "traveller1@example.com"), done)])
        (u,) = out["updates"]
        self.assertEqual((u["status"], u["code"], u["ends"], u["ends_serial"], u["customer"], out["writes"]),
                         ("ADOPTED", "XT-INV000123", "3 Nov 2027 23:59", serial(2027, 11, 3), "7001", []))

    def test_conflicts_change_nothing(self):
        me = customer(7001, "traveller1@example.com")
        cases = {
            "belongs to a different customer": [code_node(owners=(7002,)), code_node(owners=(7001, 7002)), code_node(owners=())],
            "has been used more than 3 times": [code_node(uses=4), code_node(uses=None)],
            "is not 15% off": [code_node(pct=0.1), code_node(pct=0.2)],
            "is not a simple code": [code_node(typename="DiscountCodeBxgy"), {"id": "x", "codeDiscount": None}],
        }
        for why, nodes in cases.items():
            for node in nodes:
                out = self.decide(self.base(), [answer(me, node)])
                (u,) = out["updates"]
                self.assertEqual((u["status"], out["writes"], u["customer"]), ("CONFLICT", [], "7001"), (why, node))
                self.assertIn(why, u["message"])
        out = self.decide(self.base(), [answer(me, code_node(context="DiscountCustomerSegments"))])
        self.assertEqual(out["updates"][0]["status"], "CONFLICT")
        ok = self.decide(self.base(), [answer(me, code_node(uses=3))])
        self.assertEqual(ok["writes"][0]["kind"], "adopt", "3 uses so far still passes the guard")

    def test_expired_rows(self):
        base = self.base(row(deposit=serial(2025, 1, 2), departure=serial(2025, 3, 1)))
        out = self.decide(base, [answer(None, None)])
        self.assertEqual(out["updates"][0]["status"], "EXPIRED_NO_ACCOUNT")
        out = self.decide(base, [answer(None, code_node())])
        self.assertEqual(out["updates"][0]["message"], "End date has passed but code XT-INV000123 exists. Tell XB.")
        self.assertEqual(out["writes"], [])

    def test_lookup_failures_are_errors_for_the_health_check(self):
        failures = [{"error": "500 server error"}, {"errors": [{"message": "x", "extensions": {"code": "THROTTLED"}}]},
                    {"errors": [{"message": "Field 'x' doesn't exist"}]}, {"data": None}, None, "text"]
        rows = [row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % (i + 1)) for i in range(len(failures) + 1)]
        out = self.decide(self.base(*rows, ACCOUNT_CREATE_CAP=0), failures + [answer(None)])
        self.assertEqual([u["status"] for u in sorted(out["updates"], key=lambda u: u["row"])],
                         ["ERROR"] * len(failures) + ["NEEDS_SHOPIFY_ACCOUNT"])
        self.assertEqual(out["problems"], [{"code": "lookup_failed", "count": len(failures)}])
        out = self.decide(self.base(row(), row(invoice="INV-000002", email="t2@example.com")), [answer()])
        self.assertEqual(({u["status"] for u in out["updates"]}, out["problems"]),
                         ({"ERROR"}, [{"code": "lookup_failed", "count": 2}]))

    def test_write_brake(self):
        # Owner, 8 Dec 2026: more than 30 code writes no longer hold them all; the first in sheet order go.
        def run(n, counted=()):
            self.static = {"xtDay": {"v": 1, "day": "2026-11-24", "used": 0, "codes": list(counted), "alerted": []}}
            rows = [row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % i) for i in range(n)]
            return self.decide(self.base(*rows), [answer(customer(8000 + i, "t%d@example.com" % i)) for i in range(n)])
        out = run(30)
        self.assertEqual((len(out["writes"]), out["problems"]), (30, []))
        out = run(31)
        self.assertEqual([w["row"] for w in out["writes"]], list(range(2, 32)))
        self.assertEqual([(u["row"], u["status"], u["message"]) for u in out["updates"]],
                         [(32, "HELD", "Daily limit of 30 travellers reached; tried again from midnight.")])
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 1))
        # The run ceiling: a record listing 35 code names as counted today (all free retries) still lets 30 go.
        out = run(35, ["XT-INV%06d" % (i + 1) for i in range(35)])
        self.assertEqual([w["row"] for w in out["writes"]], list(range(2, 32)))
        self.assertEqual([(u["row"], u["status"], u["message"]) for u in out["updates"]],
                         [(r, "HELD", "Too many codes at once; tried again at the next run.") for r in range(32, 37)])
        self.assertEqual(out["problems"], [{"code": "too_many_codes", "count": 5}])
        self.assertEqual((out["summary"]["braked"], out["summary"]["run_held"]), (True, 5))

    def test_dry_run_plan(self):
        base = self.base(row(), row(invoice="INV-000002", email=""), DRY_RUN=True)
        self.assertEqual(self.expr(self.nodes[TO_LOOK]["parameters"]["conditions"]["conditions"][0]["leftValue"], base), True)
        out = self.decide(base, [answer(customer(7001, "traveller1@example.com"))])
        self.assertEqual((out["mode"], out["writes"], out["updates"], out["problems"]), ("dry_run", [], [], []))
        self.assertEqual(out["plan"], [
            {"row": 2, "status": "would CREATE", "code": "XT-INV000123", "ends": "3 Nov 2027 23:59"},
            {"row": 3, "status": "NEEDS_EMAIL", "message": "Add this traveller's own email.", "code": ""}])
        self.assertNotIn("example.com", json.dumps(out["plan"]))


class XtSecondCodeTests(XtBase):
    """G2 L1: never a second code for the same traveller when rows of one invoice are renumbered."""

    def test_the_lookup_asks_for_the_other_code_names_of_the_invoice(self):
        out = self.check(sheet(row(email="a@example.com"), row(email="b@example.com", status="DONE"),
                               row(invoice="INV-000999", email="z@example.com"), row(email="c@example.com")))
        first, other, third = out["lookups"]
        self.assertEqual(first["siblings"], ["XT-INV000123-02", "XT-INV000123-03"])
        self.assertEqual(third["siblings"], ["XT-INV000123", "XT-INV000123-02"])
        self.assertEqual(other["siblings"], [])
        self.assertEqual((third["variables"]["s1"], third["variables"]["s2"]), ("XT-INV000123", "XT-INV000123-02"))
        self.assertIn(", $s1: String!, $s2: String!) {", third["query"])
        self.assertIn("s2: codeDiscountNodeByCode(code: $s2) { ...XtCode }", third["query"])
        expired = self.check(sheet(row(deposit=serial(2025, 1, 2), departure=serial(2025, 3, 1)),
                                   row(email="b@example.com", deposit=serial(2025, 1, 2), departure=serial(2025, 3, 1))))
        self.assertEqual([l["siblings"] for l in expired["lookups"]], [[], []])
        many = self.check(sheet(*[row(email="t%d@example.com" % i) for i in range(25)]))
        self.assertEqual(len(many["lookups"][0]["siblings"]), 20)

    def test_g2_probe_p5_rows_inserted_above_after_a_failed_write_back(self):
        # Run 1 made XT-INV000123 for a@ and XT-INV000123-02 for b@, but the sheet write failed. Then a row for c@
        # was inserted above, so a@ now derives -02 and b@ derives -03. Run 2 must make no code at all.
        shopify_codes = {"XT-INV000123": code_node(1, owners=(7001,), limit=3, ends="2027-11-03T15:59:59Z"),
                         "XT-INV000123-02": code_node(2, owners=(7002,), limit=3, ends="2027-11-03T15:59:59Z")}
        accounts = {"c@example.com": 7003, "a@example.com": 7001, "b@example.com": 7002}

        def shopify(l):
            data = answer(customer(accounts[l["email"]], l["email"]), shopify_codes.get(l["code"]))
            for k, name in enumerate(l.get("siblings", [])):
                data["data"]["s%d" % (k + 1)] = shopify_codes.get(name)
            return data

        rows = [row(email="c@example.com"), row(email="a@example.com"), row(email="b@example.com")]
        trail = self.full_run(sheet(*rows), shopify)
        self.assertEqual(trail["decide"]["writes"], [], "no second code for a@ or b@, and none over c@'s head")
        got = {u["row"]: (u["status"], u["code"]) for u in trail["decide"]["updates"]}
        self.assertEqual(got, {2: ("CONFLICT", ""), 3: ("ADOPTED", "XT-INV000123"), 4: ("ADOPTED", "XT-INV000123-02")})
        self.assertIn("XT-INV000123 already exists and belongs to a different customer",
                      self.status_of(trail["decide"]["updates"], 2)["message"])

    def test_a_sibling_needing_the_defaults_is_adopted_with_one_update_and_two_are_a_conflict(self):
        me = customer(7002, "b@example.com")
        base = self.check(sheet(row(email="a@example.com"), row(email="b@example.com")))
        lookup = base["lookups"][1]
        self.assertEqual((lookup["code"], lookup["siblings"]), ("XT-INV000123-02", ["XT-INV000123"]))
        mine = code_node(1, owners=(7002,))
        out = self.decide(base, [answer(customer(7001, "a@example.com")),
                                 answer(me, None) | {"data": {"customer": me, "code": None, "s1": mine,
                                                              "similar": {"nodes": [me]}}}])
        adopt = [w for w in out["writes"] if w["row"] == 3]
        self.assertEqual([(w["kind"], w["code"], w["node_id"]) for w in adopt], [("adopt", "XT-INV000123", mine["id"])])
        three = self.check(sheet(row(email="a@example.com"), row(email="b@example.com"), row(email="c@example.com")))
        data = {"customer": customer(7003, "c@example.com"), "code": None, "similar": {"nodes": [customer(7003, "c@example.com")]},
                "s1": code_node(1, owners=(7003,)), "s2": code_node(2, owners=(7003,))}
        out = self.decide(three, [answer(), answer(), {"data": data}])
        self.assertEqual(self.status_of(out["updates"], 4)["message"],
                         "Codes XT-INV000123 and XT-INV000123-02 already belong to this customer. Nothing was changed. Tell XB.")
        theirs = {"customer": customer(7003, "c@example.com"), "code": None, "similar": {"nodes": [customer(7003, "c@example.com")]},
                  "s1": code_node(1, owners=(7001,)),
                  "s2": code_node(2, owners=(7001, 7003))}
        out = self.decide(three, [answer(), answer(), {"data": theirs}])
        self.assertEqual([w["kind"] for w in out["writes"]], ["create"], "other customers' codes are not adopted")

ACCOUNT_NOTE = ("Account created for this email. Send the code; the traveller signs in at x-boundaries.com with this "
                "email (a one-time code, no password).")
DUPLICATE_EMAIL_NOTE = ("Row %d has the same email and gets the Shopify account first; this code follows at the "
                        "next run after that account is made.")


class XtAccountTests(XtBase):
    """Owner, 1 Dec 2026 (#355): a traveller without an x-boundaries.com account gets one (email, names, one tag, not
    subscribed, no invite) and the code locked to it in the same run; never two accounts, never on an unclear lookup."""

    def base(self, *rows, **run):
        return self.check(sheet(*(rows or (row(),))), settings(**run))

    def test_the_lookup_also_searches_the_email(self):
        (l,) = self.base()["lookups"]
        self.assertIn("similar: customers(first: 5, query: $emailQuery) @include(if: $withCustomer) "
                      "{ nodes { id defaultEmailAddress { emailAddress } } }", l["query"])
        self.assertEqual(l["variables"]["emailQuery"], 'email:"traveller1@example.com"')
        self.assertEqual((l["first_name"], l["last_name"]), ("Fake", "Traveller"))

    def test_no_account_plans_exactly_one_customer_create_with_only_the_owner_fields(self):
        out = self.decide(self.base(), [answer()])
        (a,) = out["accounts"]
        self.assertEqual((out["mode"], out["writes"], out["updates"], out["problems"]), ("write", [], [], []))
        self.assertEqual((a["row"], a["kind"], a["code"], a["email"]), (2, "account", "XT-INV000123", "traveller1@example.com"))
        self.assertEqual(a["variables"], {"input": {"email": "traveller1@example.com", "firstName": "Fake",
                                                    "lastName": "Traveller", "tags": [TAG]}})
        self.assertEqual(a["query"], "mutation XtAccountCreate($input: CustomerInput!) { customerCreate(input: $input) "
                                     "{ customer { id } userErrors { field message } } }")
        # The code waits for the confirmed account: the same create as for an existing customer, minus the customer.
        code = a["code_write"]
        self.assertEqual((code["kind"], code["code"], code["customer"]), ("create", "XT-INV000123", ""))
        self.assertEqual(code["variables"]["basicCodeDiscount"]["context"], {"customers": {"add": []}})
        self.assertEqual(code["variables"]["basicCodeDiscount"]["tags"], ["X-Trekkers"])

    def test_guest_name_split_rule(self):
        cases = {
            "Fake Traveller": ("Fake", "Traveller"),
            "  Mary   Jane  Example ": ("Mary Jane", "Example"),
            "Cher": ("Cher", ""),
            "": ("", ""),
            "a.person@example.com": ("", ""),
            "Fake Traveller 2": ("", ""),
            "X" * 101: ("", ""),
        }
        for name, (first, last) in cases.items():
            out = self.decide(self.base(row(name=name)), [answer()])
            (a,) = out["accounts"]
            expected = {"email": "traveller1@example.com", "tags": [TAG]}
            if first:
                expected["firstName"] = first
            if last:
                expected["lastName"] = last
            self.assertEqual(a["variables"]["input"], expected, name)
        no_column = settings(SHEET_LAYOUT=layout(name=""))
        (a,) = self.decide(self.check(sheet(row()), no_column), [answer()])["accounts"]
        self.assertEqual(a["variables"]["input"], {"email": "traveller1@example.com", "tags": [TAG]})

    def test_an_unclear_lookup_is_check_email_never_a_create(self):
        exact = customer(7001, "traveller1@example.com")
        unclear = {
            "a case-only match": [customer(7001, "Traveller1@Example.com")],
            "a declined or disabled account": [dict(customer(7009, "traveller1@example.com"), state="DECLINED")],
            "two accounts": [customer(7001, "traveller1@example.com"), customer(7002, "TRAVELLER1@example.com")],
            "too many hits to see them all": [customer(7100 + k, "t%d@example.com.test" % k) for k in range(5)],
        }
        for why, similar in unclear.items():
            out = self.decide(self.base(), [answer(None, similar=similar)])
            (u,) = out["updates"]
            self.assertEqual((u["status"], out["accounts"], out["writes"]), ("CHECK_EMAIL", [], []), why)
            self.assertIn("No account was made", u["message"], why)
        out = self.decide(self.base(), [answer(exact, similar=[exact, customer(7002, "Traveller1@example.com")])])
        (u,) = out["updates"]
        self.assertEqual((u["status"], out["writes"], out["accounts"]), ("CHECK_EMAIL", [], []))
        self.assertIn("more than one account", u["message"])
        # A search hit on another email (the search is by words) is not this traveller.
        out = self.decide(self.base(), [answer(None, similar=[customer(7003, "traveller1@example.com.test")])])
        self.assertEqual(len(out["accounts"]), 1)
        # No usable search answer: the row is not decided today.
        broken = answer(None)
        del broken["data"]["similar"]
        out = self.decide(self.base(), [broken])
        self.assertEqual((out["updates"][0]["status"], out["accounts"], out["problems"]),
                         ("ERROR", [], [{"code": "lookup_failed", "count": 1}]))

    def test_expired_rows_never_get_an_account(self):
        base = self.base(row(deposit=serial(2025, 1, 2), departure=serial(2025, 3, 1)))
        self.assertIs(base["lookups"][0]["variables"]["withCustomer"], False)
        out = self.decide(base, [{"data": {"code": None}}])
        self.assertEqual((out["updates"][0]["status"], out["accounts"]), ("EXPIRED_NO_ACCOUNT", []))

    def test_one_account_per_email_per_run(self):
        rows = [row(), row(invoice="INV-000124", trip="Other Trip")]
        out = self.decide(self.base(*rows), [answer(), answer()])
        self.assertEqual([a["row"] for a in out["accounts"]], [2])
        (u,) = out["updates"]
        self.assertEqual((u["row"], u["status"]), (3, "NEEDS_SHOPIFY_ACCOUNT"))
        # G2 L3: the words stay true when a brake holds row 2's account (no "being made today").
        self.assertEqual(u["message"], DUPLICATE_EMAIL_NOTE % 2)
        out = self.decide(self.base(*rows, ACCOUNT_CREATE_CAP=0), [answer(), answer()])
        self.assertEqual([(u["row"], u["status"]) for u in out["updates"]],
                         [(2, "NEEDS_SHOPIFY_ACCOUNT"), (3, "NEEDS_SHOPIFY_ACCOUNT")])
        # The account brake drains in sheet order (owner, 8 Dec 2026): row 2 gets the one account, rows 3 and 4 wait.
        held = [row(invoice="INV-000800", email="t8@example.com")] + [
            row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % i) for i in range(2)] + [
            row(invoice="INV-000900", email="t0@example.com", trip="Other Trip")]
        out = self.decide(self.base(*held, ACCOUNT_CREATE_CAP=1), [answer(), answer(), answer(), answer()])
        self.assertEqual([a["row"] for a in out["accounts"]], [2])
        self.assertEqual([(u["row"], u["status"], u["message"]) for u in sorted(out["updates"], key=lambda u: u["row"])],
                         [(3, "HELD", "Too many new accounts at once; tried again at the next run."),
                          (4, "HELD", "Too many new accounts at once; tried again at the next run."),
                          (5, "NEEDS_SHOPIFY_ACCOUNT", DUPLICATE_EMAIL_NOTE % 3)])

    def test_account_settings_and_brake(self):
        def run(n, **settings_):
            rows = [row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % i) for i in range(n)]
            return self.decide(self.base(*rows, **settings_), [answer() for _ in range(n)])
        out = run(3, ACCOUNT_CREATE_CAP=3)
        self.assertEqual((len(out["accounts"]), out["problems"]), (3, []))
        out = run(3, ACCOUNT_CREATE_CAP=2)
        self.assertEqual((out["mode"], [a["row"] for a in out["accounts"]], out["writes"]), ("write", [2, 3], []))
        self.assertEqual((out["problems"], out["summary"]["accounts_held"]), ([], 1))
        self.assertEqual([(u["row"], u["status"], u["message"]) for u in out["updates"]],
                         [(4, "HELD", "Too many new accounts at once; tried again at the next run.")])
        self.assertEqual((out["summary"]["accounts_braked"], out["summary"]["accounts_held"]), (True, 1))
        out = run(3, ACCOUNT_CREATE_CAP=0)
        self.assertEqual(({u["status"] for u in out["updates"]}, out["accounts"], out["problems"]),
                         ({"NEEDS_SHOPIFY_ACCOUNT"}, [], []))
        for bad in ({"ACCOUNT_CREATE_CAP": 31}, {"ACCOUNT_CREATE_CAP": -1}, {"ACCOUNT_CREATE_CAP": 1.5},
                    {"ACCOUNT_CREATE_CAP": "30"}, {"ACCOUNT_CREATE_CAP": None}, {"ACCOUNT_TAG": ""},
                    {"ACCOUNT_TAG": "XT Traveller"}, {"ACCOUNT_TAG": "a,b"}, {"ACCOUNT_TAG": None}):
            out = self.check(sheet(row()), settings(**bad))
            self.assertEqual(out["problems"], [{"code": "settings_invalid", "count": 1}], bad)
        missing = settings()
        del missing["ACCOUNT_CREATE_CAP"]
        self.assertEqual(self.check(sheet(row()), missing)["problems"], [{"code": "settings_invalid", "count": 1}])

    def test_the_code_brake_counts_the_codes_of_new_accounts(self):
        rows = [row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % i) for i in range(31)]
        answers = [answer(customer(8000 + i, "t%d@example.com" % i)) if i < 20 else answer() for i in range(31)]
        out = self.decide(self.base(*rows), answers)
        # 20 codes and 10 new accounts with their codes go, in sheet order; the 31st traveller waits for tomorrow.
        self.assertEqual(([w["row"] for w in out["writes"]], [a["row"] for a in out["accounts"]]),
                         (list(range(2, 22)), list(range(22, 32))))
        self.assertEqual([(u["row"], u["status"]) for u in out["updates"]], [(32, "HELD")])
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 1))

    def test_dry_run_plans_would_create_customer_and_makes_nothing(self):
        base = self.base(row(), row(invoice="INV-000124", email="t2@example.com"), DRY_RUN=True)
        out = self.decide(base, [answer(), answer(customer(7002, "t2@example.com"))])
        self.assertEqual((out["mode"], out["writes"], out["accounts"], out["updates"]), ("dry_run", [], [], []))
        self.assertEqual(out["plan"], [
            {"row": 2, "status": "would CREATE customer and code", "code": "XT-INV000123", "ends": "3 Nov 2027 23:59"},
            {"row": 3, "status": "would CREATE", "code": "XT-INV000124", "ends": "3 Nov 2027 23:59"}])
        self.assertEqual((out["summary"]["accounts"], out["summary"]["creates"]), (1, 1))
        self.assertNotIn("example.com", json.dumps(out["plan"]))
        self.assertNotIn("Fake", json.dumps(out["plan"]))
        self.assertIs(self.expr(self.nodes[ACCOUNTS_TO]["parameters"]["conditions"]["conditions"][0]["leftValue"], out),
                      False)

    def test_the_read_back_asks_by_exact_email_for_every_account(self):
        rows = [row(), row(invoice="INV-000124", email="t2@example.com")]
        decided = self.decide(self.base(*rows), [answer(), answer()])
        requests = self.plan_read_back(decided, [account_ok(a) for a in decided["accounts"]])
        self.assertEqual([r["variables"] for r in requests], [{"email": "traveller1@example.com"}, {"email": "t2@example.com"}])
        self.assertEqual(requests[0]["query"], "query XtAccountReadBack($email: String!) { customer: customerByIdentifier("
                                               "identifier: {emailAddress: $email}) { id firstName lastName tags "
                                               "defaultEmailAddress { emailAddress marketingState } } }")
        for name in (CREATE_ACCOUNTS, READ_BACK):
            self.assertEqual(self.nodes[name]["parameters"]["jsonBody"],
                             "={{ JSON.stringify({ query: $json.query, variables: $json.variables }) }}")

    def test_a_confirmed_account_gets_its_code_in_the_same_run(self):
        trail = self.full_run(sheet(row()), lambda l: answer())
        (w,) = trail["accounts"]["writes"]
        self.assertEqual((w["kind"], w["code"], w["customer"], w["account"]), ("create", "XT-INV000123", "7700", True))
        self.assertEqual(w["variables"]["basicCodeDiscount"]["context"], {"customers": {"add": ["gid://shopify/Customer/7700"]}})
        (u,) = trail["written"]["updates"]
        self.assertEqual((u["status"], u["code"], u["customer"], u["message"]), ("DONE", "XT-INV000123", "7700", ACCOUNT_NOTE))
        cells = dict((d["range"], d["values"][0][0]) for d in trail["built"]["body"]["data"])
        self.assertEqual((cells["'Travellers'!O2"], cells["'Travellers'!S2"], cells["'Travellers'!T2"]),
                         ("DONE", ACCOUNT_NOTE, "7700"))
        self.assertEqual(trail["final"]["problems"], [])

    def test_an_unconfirmed_account_is_an_error_and_never_gets_a_code(self):
        rows = [row(), row(invoice="INV-000124", email="t2@example.com", name="Other Fake")]
        bad_creates = [
            {"error": "500"}, {"errors": [{"message": "x"}]}, {"data": None},
            {"data": {"customerCreate": {"customer": None, "userErrors": [{"field": ["email"], "message": "taken"}]}}},
            {"data": {"customerCreate": {"customer": {"id": "gid://shopify/Customer/7700"},
                                         "userErrors": [{"field": ["email"], "message": "x"}]}}},
            {"data": {"customerCreate": {"customer": {"id": "gid://shopify/Order/7700"}, "userErrors": []}}},
        ]
        bad_backs = [
            {"error": "500"}, {"errors": [{"message": "x"}]}, {"data": {"customer": None}},
            read_back_ok({"email": "traveller1@example.com", "first_name": "Fake", "last_name": "Traveller"}, 7999),
            read_back_ok({"email": "Traveller1@example.com", "first_name": "Fake", "last_name": "Traveller"}),
            read_back_ok({"email": "traveller1@example.com", "first_name": "Fake", "last_name": "Traveller"},
                         defaultEmailAddress={"emailAddress": "traveller1@example.com", "marketingState": "SUBSCRIBED"}),
            read_back_ok({"email": "traveller1@example.com", "first_name": "Fake", "last_name": "Traveller"},
                         tags=[TAG, "vip"]),
            read_back_ok({"email": "traveller1@example.com", "first_name": "Fake", "last_name": "Traveller"}, tags=[]),
            # One tag, but not ACCOUNT_TAG (G2 L4: the tag value is checked, not only the count).
            read_back_ok({"email": "traveller1@example.com", "first_name": "Fake", "last_name": "Traveller"},
                         tags=["vip"]),
            read_back_ok({"email": "traveller1@example.com", "first_name": "Fake", "last_name": "Traveller"},
                         firstName="Other"),
        ]
        cases = [(c, None) for c in bad_creates] + [(None, b) for b in bad_backs]
        for create, back in cases:
            trail = self.full_run(sheet(*rows), lambda l: answer(),
                                  account_results=lambda a, k: (create if (k == 0 and create is not None)
                                                                else account_ok(a, 7700 + k)),
                                  read_backs=lambda a, k: (back if (k == 0 and back is not None)
                                                           else read_back_ok(a, 7700 + k)))
            accounts = trail["accounts"]
            self.assertEqual([w["row"] for w in accounts["writes"]], [3], (create, back))
            first = self.status_of(accounts["updates"], 2)
            self.assertEqual((first["status"], first["code"]), ("ERROR", ""), (create, back))
            self.assertEqual(first["customer"], "" if back is None else "7700", (create, back))
            self.assertIn("tried again at the next run", first["message"])
            self.assertEqual(accounts["problems"], [{"code": "account_failed", "count": 1}])
            self.assertEqual(trail["final"]["problems"], [{"code": "account_failed", "count": 1}])
        decided = self.decide(self.base(*rows), [answer(), answer()])
        short = self.check_accounts(decided, [account_ok(decided["accounts"][0])], [read_back_ok(decided["accounts"][0])])
        self.assertEqual((short["writes"], short["problems"]), ([], [{"code": "account_failed", "count": 2}]))

    def test_account_made_but_code_failed_continues_next_run_and_never_makes_a_second_account(self):
        value = sheet(row())
        trail = self.full_run(value, lambda l: answer(), write_results=lambda w: {"error": "500"})
        (u,) = trail["written"]["updates"]
        self.assertEqual((u["status"], u["customer"]), ("ERROR", "7700"))
        self.assertIn("Account created", u["message"])
        self.assertEqual(trail["final"]["problems"], [{"code": "write_failed", "count": 1}])
        after = copy.deepcopy(value)
        cells = (after["values"][1] + [""] * 20)[:20]
        for d in trail["built"]["body"]["data"]:
            col = re.match(r"'Travellers'!([A-Z]+)2$", d["range"]).group(1)
            cells[ord(col) - 65] = d["values"][0][0]
        after["values"][1] = cells
        made = customer(7700, "traveller1@example.com")
        trail = self.full_run(after, lambda l: answer(made))
        self.assertEqual(trail["decide"]["accounts"], [], "the account is found by email: never a second one")
        (w,) = trail["decide"]["writes"]
        self.assertEqual((w["kind"], w["customer"]), ("create", "7700"))
        self.assertEqual(self.status_of(trail["written"]["updates"], 2)["status"], "DONE")


class XtWriteTests(XtBase):
    def decided(self):
        rows = [row(), row(invoice="INV-000124", email="t2@example.com"), row(invoice="INV-000125", email="t3@example.com")]
        base = self.check(sheet(*rows), settings(ACCOUNT_CREATE_CAP=0))
        return self.decide(base, [answer(customer(7001, "traveller1@example.com")),
                                  answer(customer(7002, "t2@example.com"), code_node(owners=(7002,))), answer(None)])

    def test_confirmed_writes_become_done_and_adopted(self):
        decided = self.decided()
        create, adopt = decided["writes"]
        out = self.check_writes(decided, [create_ok(create), adopt_ok(adopt)])
        rows = {u["row"]: u for u in out["updates"]}
        self.assertEqual({k: rows[2][k] for k in ("status", "code", "ends", "ends_serial", "customer", "made")},
                         {"status": "DONE", "code": "XT-INV000123", "ends": "3 Nov 2027 23:59",
                          "ends_serial": serial(2027, 11, 3), "customer": "7001", "made": "24 Nov 2026 10:00"})
        self.assertEqual((rows[3]["status"], rows[3]["code"]), ("ADOPTED", "XT-INV000124"))
        self.assertEqual(rows[4]["status"], "NEEDS_SHOPIFY_ACCOUNT")
        self.assertEqual(out["problems"], [])

    def test_every_unconfirmed_write_is_an_error(self):
        decided = self.decided()
        create, adopt = decided["writes"]
        bad_creates = [
            {"error": "422"}, {"errors": [{"message": "x"}]}, {"data": None},
            {"data": {"discountCodeBasicCreate": {"codeDiscountNode": None,
                                                  "userErrors": [{"field": ["code"], "code": "TAKEN", "message": "x"}]}}},
        ]
        for mutate in (lambda a: a["codeDiscount"].update(usageLimit=None),
                       lambda a: a["codeDiscount"].update(endsAt="2027-05-01T15:59:59Z"),
                       lambda a: a["codeDiscount"]["codes"]["nodes"][0].update(code="XT-INV000999"),
                       lambda a: a["codeDiscount"].update(__typename="DiscountCodeApp")):
            good = create_ok(create)
            mutate(good["data"]["discountCodeBasicCreate"]["codeDiscountNode"])
            bad_creates.append(good)
        for bad in bad_creates:
            out = self.check_writes(decided, [bad, adopt_ok(adopt)])
            rows = {u["row"]: u for u in out["updates"]}
            self.assertEqual((rows[2]["status"], rows[2]["code"], rows[2]["customer"], rows[3]["status"]),
                             ("ERROR", "", "7001", "ADOPTED"), bad)
            self.assertEqual(out["problems"], [{"code": "write_failed", "count": 1}])
        wrong = adopt_ok(adopt)
        wrong["data"]["discountCodeBasicUpdate"]["codeDiscountNode"]["id"] = "gid://shopify/DiscountCodeNode/1"
        out = self.check_writes(decided, [create_ok(create), wrong])
        self.assertEqual(out["problems"], [{"code": "write_failed", "count": 1}])
        out = self.check_writes(decided, [create_ok(create)])
        self.assertEqual(out["problems"], [{"code": "write_failed", "count": 2}], "a short answer fails every write")


class XtSheetTests(XtBase):
    def cells(self, trail):
        return [(d["range"], d["values"][0][0]) for d in trail["built"]["body"]["data"]]

    def test_write_rules_in_layout_v3(self):
        # DONE: code, end date (a Sheets date number), the same date in "Code valid until" (ruling F2), status, empty
        # message, customer ID, created time.
        # Any other status: status and message only (plus the customer ID when one matched).
        value = sheet(row(code="XT-INV000123", status="Active"), row(invoice="INV-000002", email="", code="XT-INV000002"))
        trail = self.full_run(value, lambda l: answer(customer(7001, "traveller1@example.com")))
        self.assertEqual(trail["built"]["body"]["valueInputOption"], "RAW")
        self.assertEqual(self.cells(trail), [
            ("'Travellers'!O3", "NEEDS_EMAIL"), ("'Travellers'!S3", "Add this traveller's own email."),
            ("'Travellers'!N2", "XT-INV000123"), ("'Travellers'!Q2", serial(2027, 11, 3)),
            ("'Travellers'!M2", serial(2027, 11, 3)), ("'Travellers'!O2", "DONE"),
            ("'Travellers'!S2", ""), ("'Travellers'!T2", "7001"), ("'Travellers'!P2", "24 Nov 2026 10:00")])
        self.assertEqual(trail["final"]["problems"], [])
        self.assertIs(self.expr(self.nodes[TO_EMAIL]["parameters"]["conditions"]["conditions"][0]["leftValue"],
                                trail["final"]), False)

    def test_the_consultants_own_values_stay_until_a_code_is_made(self):
        value = sheet(row(code="XT-INV000123", status="Active", created="Yes", ends=serial(2027, 7, 3)),
                      row(invoice="INV-000300", email="x@example.com", code="XT-INV000300", status="Active"))
        trail = self.full_run(value, lambda l: answer(customer(7001, l["email"]) if l["row"] == 3 else None,
                                                      code_node(owners=(7999,)) if l["row"] == 3 else None),
                              run=settings(ACCOUNT_CREATE_CAP=0))
        self.assertEqual(self.cells(trail), [
            ("'Travellers'!O2", "NEEDS_SHOPIFY_ACCOUNT"), ("'Travellers'!S2", self.status_of(
                trail["decide"]["updates"], 2)["message"]),
            ("'Travellers'!O3", "CONFLICT"), ("'Travellers'!S3", self.status_of(trail["decide"]["updates"], 3)["message"]),
            ("'Travellers'!T3", "7001")])

    def test_a_row_that_moved_is_not_written(self):
        value = sheet(row(), row(invoice="INV-000002", email="t2@example.com"))
        moved = reread_of(value)
        moved["values"][2][3] = "someone.else@example.com"
        trail = self.full_run(value, lambda l: answer(None), reread=moved)
        self.assertEqual({r[0][-1] for r in self.cells(trail)}, {"2"})
        self.assertEqual(trail["final"]["problems"], [{"code": "rows_moved", "count": 1}])
        inserted = reread_of(value)
        inserted["values"].insert(1, row(invoice="INV-000555", email="new@example.com"))
        trail = self.full_run(value, lambda l: answer(None), reread=inserted)
        self.assertEqual((trail["built"]["expected"], trail["final"]["problems"]), (0, [{"code": "rows_moved", "count": 2}]))
        self.assertIs(self.expr(self.nodes[SHEET_NEEDED]["parameters"]["conditions"]["conditions"][0]["leftValue"],
                                trail["built"]), False)

    def test_check_rows_keys_survive_the_reread(self):
        value = sheet(row(invoice="INV-ABC"), row(invoice="INV-000002", email=""))
        trail = self.full_run(value, lambda l: answer(None))
        self.assertEqual((trail["built"]["summary"]["writing"], trail["final"]["problems"]), (2, []))

    def test_reread_and_write_failures(self):
        value = sheet(row(email=""))
        trail = self.full_run(value, lambda l: None, reread={"error": "503"})
        self.assertEqual(trail["final"]["problems"], [{"code": "sheet_reread_failed", "count": 1}])
        trail = self.full_run(value, lambda l: None, sheet_response={"error": "403"})
        self.assertEqual(trail["final"]["problems"], [{"code": "sheet_write_failed", "count": 1}])
        trail = self.full_run(value, lambda l: None, sheet_response={"responses": []})
        self.assertEqual(trail["final"]["problems"], [{"code": "sheet_write_failed", "count": 1}])

    def test_dry_run_never_writes_the_sheet(self):
        value = sheet(row(email=""), row(invoice="INV-000002", email="t2@example.com"))
        trail = self.full_run(value, lambda l: answer(None), run=settings(DRY_RUN=True))
        self.assertIs(trail["to_update"], False)
        self.assertNotIn("built", trail)

    def test_brakes_still_write_held_and_alert(self):
        rows = [row(invoice="INV-%06d" % (i + 1), email="t%d@example.com" % i) for i in range(31)]
        trail = self.full_run(sheet(*rows), lambda l: answer(customer(8000 + l["row"], l["email"])))
        held = [r for r, v in self.cells(trail) if r.startswith("'Travellers'!O") and v == "HELD"]
        self.assertEqual(held, ["'Travellers'!O32"])
        self.assertEqual(trail["final"]["problems"], [])  # the daily limit is normal operation: no email


class XtLayoutTests(XtBase):
    """The sheet follows the consultant's own layout; columns live only in Run Settings SHEET_LAYOUT."""

    def other_layout(self):
        # Another fake layout: other names, another order, extra columns, a traveller column, no customer column.
        # Every written column still sits right of every read-only one (the v3 rule); unnamed columns anywhere.
        header = ["Ready", "No.", "Trip", "Lead booker", "Participant", "Invoice", "Pax no.", "Email address",
                  "Deposit paid", "Departure", "Remarks", "Discount code", "Code status", "Code expiry", "Code created",
                  "Message", "Last run"]
        lay = copy.deepcopy(LAYOUT)
        lay.update(tab="XT intake", invoice_pattern="^INV-?([0-9]{1,12})$")
        lay["columns"] = {"ready": "Ready", "invoice": "Invoice", "traveller": "Pax no.", "email": "Email address",
                          "trip": "Trip", "deposit": "Deposit paid", "departure": "Departure", "code": "Discount code",
                          "ends": "Code expiry", "status": "Code status", "message": "Message",
                          "customer": "", "checked": "Last run", "made": "Code created"}

        def other_row(invoice="INV000123", pax=1, email="traveller1@example.com", ready=True, status=""):
            return [ready, 7, "Fake Trip", "Fake Lead", "Fake Traveller", invoice, pax, email, serial(2026, 11, 3),
                    serial(2027, 5, 1), "", "", status]
        return header, lay, other_row

    def test_any_layout_reads_and_writes_by_header(self):
        header, lay, other_row = self.other_layout()
        value = sheet(other_row(), other_row(pax=2, email=""), other_row(invoice="INV-000124", email="b@example.com",
                                                                     status="DONE"), header=header)
        run = settings(SHEET_LAYOUT=lay)
        trail = self.full_run(value, lambda l: answer(customer(7001, l["email"]), with_legacy=l["variables"]["withLegacy"]),
                              run=run)
        self.assertEqual([l["code"] for l in trail["check"]["lookups"]], ["XT-INV000123-01"])
        self.assertEqual([(d["range"], d["values"][0][0]) for d in trail["built"]["body"]["data"]], [
            ("'XT intake'!M3", "NEEDS_EMAIL"), ("'XT intake'!P3", "Add this traveller's own email."),
            ("'XT intake'!Q3", "24 Nov 2026 10:00"),
            ("'XT intake'!L2", "XT-INV000123-01"), ("'XT intake'!N2", serial(2027, 11, 3)), ("'XT intake'!M2", "DONE"),
            ("'XT intake'!P2", ""), ("'XT intake'!Q2", "24 Nov 2026 10:00"), ("'XT intake'!O2", "24 Nov 2026 10:00")])
        self.assertEqual(trail["final"]["problems"], [])
        (u,) = self.check(sheet(other_row(pax="x"), header=header), run)["updates"]
        self.assertEqual(u["message"], "Check: Pax no..")

    def test_a_header_change_during_the_run_writes_nothing(self):
        header, lay, other_row = self.other_layout()
        value = sheet(other_row(email=""), header=header)
        renamed = copy.deepcopy(value)
        renamed["values"][0][12] = "Status"
        trail = self.full_run(value, lambda l: None, run=settings(SHEET_LAYOUT=lay), reread=renamed)
        self.assertEqual((trail["built"]["expected"], trail["final"]["problems"]),
                         (0, [{"code": "sheet_reread_failed", "count": 1}]))

    def test_a_header_doubled_during_the_run_writes_nothing(self):
        # G2 L2: the write-time header check refuses a header that now appears twice.
        value = sheet(row(email=""))
        doubled = copy.deepcopy(value)
        doubled["values"][0] = HEADERS + ["Code status"]
        trail = self.full_run(value, lambda l: None, reread=doubled)
        self.assertEqual((trail["built"]["expected"], trail["final"]["problems"]),
                         (0, [{"code": "sheet_reread_failed", "count": 1}]))

    def test_columns_beyond_z_get_two_letters(self):
        header = HEADERS + ["Extra %d" % i for i in range(10)] + ["Message 2"]
        trail = self.full_run(sheet(row(email=""), header=header), lambda l: None,
                              run=settings(SHEET_LAYOUT=layout(message="Message 2")))
        self.assertIn("'Travellers'!AE2", [d["range"] for d in trail["built"]["body"]["data"]])

    def test_no_code_node_names_a_column(self):
        names = {n for n in LAYOUT["columns"].values() if n} | {LAYOUT["tab"]}
        for node in CODE_NODES:
            code = self.nodes[node]["parameters"]["jsCode"]
            for name in names:
                self.assertNotIn("'%s'" % name, code, (node, name))
            self.assertNotRegex(code, r"!\$?[A-Z]{1,2}\$?[0-9]+|'[A-Z]{1,2}[0-9]*:[A-Z]{1,2}[0-9]*'", node)
        both = [self.nodes[n]["parameters"]["jsCode"] for n in (CHECK, BUILD_SHEET)]
        block = lambda code: code[code.index("// ---- the sheet layout"):code.index("// ---- end of the sheet layout")]
        self.assertEqual(block(both[0]), block(both[1]), "the layout and header checks are the same in both nodes")
        self.assertIn("const locate", block(both[0]))

    def test_the_export_layout_is_contract_v3(self):
        self.assertEqual((EXPORT_LAYOUT["version"], EXPORT_LAYOUT["tab"], EXPORT_LAYOUT["invoice_pattern"]),
                         (3, "Travellers", "^INV-([0-9]{1,12})$"))
        self.assertEqual(EXPORT_LAYOUT["columns"], {
            "ready": "Ready", "invoice": "Invoice no. (deposit)", "traveller": PAX, "name": "Guest name", "email": "Email",
            "phone": PHONE, "trip": "Trip", "trip_status": TRIP_STATUS,
            "deposit": "Deposit date", "departure": "Departure date", "code": "Discount code", "status": "Code status",
            "made": "Code created in Shopify (SGT)", "ends": "Shopify end date (SGT)", "valid_until": "Code valid until",
            "message": "Message", "customer": "Shopify customer ID", "checked": ""})
        written = {v for k, v in EXPORT_LAYOUT["columns"].items()
                   if k in ("code", "status", "made", "ends", "valid_until", "message", "customer")}
        # The live sheet has the WhatsApp column after Email (G0 #355 no-phone, 15 Dec 2026): read only, in his block.
        live = PAX_HEADERS[:4] + [PHONE] + PAX_HEADERS[4:]
        # Change or cancel (#355, 17 Dec 2026): the Trip status column goes right after Departure date (runbook X11).
        at = live.index("Departure date") + 1
        live = live[:at] + [TRIP_STATUS] + live[at:]
        letters = "ABCDEFGHIJKLMNOPQRSTUVW"
        self.assertEqual(sorted(letters[live.index(h)] for h in written), list("PQRSTVW"))
        read_only = {v for v in EXPORT_LAYOUT["columns"].values() if v and v not in written}
        self.assertEqual(sorted(letters[live.index(h)] for h in read_only), list("ACDEFHIKLO"))

    def test_the_export_layout_on_a_participant_sheet_end_to_end(self):
        # Layout v3 as exported: one-row invoices keep the plain name; a two-row invoice gets -01 and -02 by the
        # consultant's participant no., and participant 1 also adopts an old plain-name code.
        run = settings(SHEET_LAYOUT=export_layout(phone="", trip_status=""))
        value = sheet(row(invoice="INV-000300", email="solo@example.com", pax=1),
                      row(invoice="INV-000400", email="lead@example.com", pax=1),
                      row(invoice="INV-000400", email="mate@example.com", pax=2), header=PAX_HEADERS)
        accounts = {"solo@example.com": 7101, "lead@example.com": 7102, "mate@example.com": 7103}
        old = code_node(9, owners=(7102,))

        def shopify(l):
            legacy = old if l["legacy"] == "XT-INV000400" else None
            return answer(customer(accounts[l["email"]], l["email"]), None, legacy, with_legacy=l["variables"]["withLegacy"])
        trail = self.full_run(value, shopify, run=run)
        self.assertEqual([(l["row"], l["code"], l["legacy"]) for l in trail["check"]["lookups"]],
                         [(2, "XT-INV000300", ""), (3, "XT-INV000400-01", "XT-INV000400"), (4, "XT-INV000400-02", "")])
        self.assertEqual([(w["kind"], w["code"]) for w in trail["decide"]["writes"]],
                         [("create", "XT-INV000300"), ("adopt", "XT-INV000400"), ("create", "XT-INV000400-02")])
        cells = {d["range"]: d["values"][0][0] for d in trail["built"]["body"]["data"]}
        self.assertEqual((cells["'Travellers'!O2"], cells["'Travellers'!O3"], cells["'Travellers'!O4"]),
                         ("XT-INV000300", "XT-INV000400", "XT-INV000400-02"))
        self.assertFalse(any(r.startswith("'Travellers'!M") for r in cells), "the participant no. is never written")
        self.assertEqual(trail["final"]["problems"], [])

    def test_a_made_code_stays_when_the_participant_numbers_change(self):
        # Controller guard (1 Dec 2026): a participant no. or invoice changed by hand can change the name a row
        # would get now. A DONE or ADOPTED row keeps its status, code and customer: only its Message says so, and
        # Shopify is never asked. A row still to do whose name is already on a made row is CHECK_ROW, so no second
        # code is made or moved. The sheet stamps each participant no. once, so the Messages say that sorting and
        # deleting rows are safe (owner, 1 Dec 2026).
        run = settings(SHEET_LAYOUT=export_layout(phone="", trip_status=""))
        rows = [row(invoice="INV-000400", email="lead@example.com", pax=1, status="DONE", code="XT-INV000400-02"),
                row(invoice="INV-000400", email="mate@example.com", pax=2),
                row(invoice="INV-000500", email="solo@example.com", pax=1, status="ADOPTED", code="XT-INV000500"),
                row(invoice="INV-000600", email="first@example.com", pax=1, status="ADOPTED", code="XT-INV000600"),
                row(invoice="INV-000600", email="second@example.com", pax=2, ready=False)]
        value = sheet(*rows, header=PAX_HEADERS)
        out = self.check(value, run)
        self.assertEqual(out["lookups"], [])
        by_row = {d["row"]: d for d in out["decided"]}
        self.assertEqual(sorted(by_row), [2, 3], "a plain single-row code and an adopted old plain name are fine")
        self.assertEqual((by_row[2]["status"], by_row[2]["note_only"], by_row[2]["message"]),
                         ("DONE", True, "Code XT-INV000400-02 stays. Participant no. on booking or Invoice no. (deposit) "
                                        "changed after it was made. Sorting and deleting rows are safe; never change a "
                                        "Row no. Tell XB if the code is on the wrong row."))
        self.assertEqual((by_row[3]["status"], by_row[3]["message"]),
                         ("CHECK_ROW", "Code XT-INV000400-02 is already on row 2. Check Invoice no. (deposit) and "
                                       "Participant no. on booking. Sorting and deleting rows are safe; never change a "
                                       "Row no. Tell XB if this stays."))
        trail = self.full_run(value, lambda l: self.fail("no Shopify call"), run=run)
        status_col, message_col = (chr(65 + PAX_HEADERS.index(h)) for h in ("Code status", "Message"))
        self.assertEqual([(d["range"], d["values"][0][0]) for d in trail["built"]["body"]["data"]], [
            ("'Travellers'!%s3" % status_col, "CHECK_ROW"), ("'Travellers'!%s3" % message_col, by_row[3]["message"]),
            ("'Travellers'!%s2" % message_col, by_row[2]["message"])])
        self.assertEqual(trail["final"]["problems"], [])
        # The next morning the made row is still final: the same note, still no Shopify call, nothing renamed.
        after = copy.deepcopy(value)
        for d in trail["built"]["body"]["data"]:
            col, num = d["range"][-2], int(d["range"][-1])
            cells = after["values"][num - 1]
            cells += [""] * (len(PAX_HEADERS) - len(cells))
            cells[ord(col) - 65] = d["values"][0][0]
        again = self.check(after, run)
        self.assertEqual((again["lookups"], [(d["row"], d["status"]) for d in again["decided"]]),
                         ([], [(3, "CHECK_ROW")]), "the note is already in Message: not written again")
        # Without a participant column (ruling F1), a code adopted under another name of the same invoice is fine.
        f1 = self.check(sheet(row(status="ADOPTED", code="XT-INV000123-02")))
        self.assertEqual(f1["decided"], [])
        # Ruling F1 still names codes by row order, so its texts still ask not to re-sort or delete rows.
        f1 = self.check(sheet(row(status="DONE", code="XT-INV000999"), row(email="b@example.com", ready=False),
                              row(email="c@example.com"),
                              row(invoice="INV-000999", email="d@example.com", status="DONE", code="XT-INV000123-03")))
        self.assertEqual([(d["row"], d["status"], d["message"]) for d in f1["decided"]], [
            (4, "CHECK_ROW", "Code XT-INV000123-03 is already on row 5. Check Invoice no. (deposit); don't re-sort or "
                             "delete rows."),
            (2, "DONE", "Code XT-INV000999 stays. Row order or rows changed after it was made; don't re-sort or delete "
                        "rows. Tell XB if the code is on the wrong row."),
            (5, "DONE", "Code XT-INV000123-03 stays. Row order or rows changed after it was made; don't re-sort or "
                        "delete rows. Tell XB if the code is on the wrong row.")])

    def test_stamped_participant_numbers_with_gaps_keep_their_own_number(self):
        # Owner, 1 Dec 2026: the sheet stamps each participant no. once and never reuses one, so after a delete an
        # invoice can hold 2, 3 or 1, 2, 4, or one row that is not participant 1. Each row keeps -NN by its own number;
        # only a lone participant 1 takes the plain name. A lone participant 2 must not take the plain name, which a
        # deleted participant 1 may hold for another customer.
        run = settings(SHEET_LAYOUT=export_layout(phone="", trip_status=""))
        out = self.check(sheet(row(invoice="INV-000900", email="b@example.com", pax=2),
                               row(invoice="INV-000900", email="c@example.com", pax=3),
                               row(invoice="INV-000910", email="d@example.com", pax=2),
                               row(invoice="INV-000920", email="e@example.com", pax=4),
                               row(invoice="INV-000920", email="f@example.com", pax=1),
                               row(invoice="INV-000930", email="g@example.com", pax=1), header=PAX_HEADERS), run)
        self.assertEqual([(l["row"], l["code"], l["legacy"]) for l in out["lookups"]], [
            (2, "XT-INV000900-02", ""), (3, "XT-INV000900-03", ""), (4, "XT-INV000910-02", ""),
            (5, "XT-INV000920-04", ""), (6, "XT-INV000920-01", "XT-INV000920"), (7, "XT-INV000930", "")])
        self.assertEqual(out["decided"], [])
        # The lone participant 2 still asks for the plain name and -01 as other names of its invoice.
        self.assertEqual(out["lookups"][2]["siblings"], ["XT-INV000910", "XT-INV000910-01", "XT-INV000910-03"])
        # Made rows: a lone participant 2 already DONE as -02, and a lone participant 1 ADOPTED under the plain name,
        # are final: no lookup, no note.
        made = self.check(sheet(row(invoice="INV-000910", email="d@example.com", pax=2, status="DONE",
                                    code="XT-INV000910-02"),
                                row(invoice="INV-000323", email="lead@example.com", pax=1, status="ADOPTED",
                                    code="XT-INV000323"),
                                row(invoice="INV-000323", email="mate@example.com", pax=2, status="DONE",
                                    code="XT-INV000323-02"), header=PAX_HEADERS), run)
        self.assertEqual((made["lookups"], made["decided"]), ([], []))
        # Review M1: participants 1 and 2 were both made (-01 and -02), then participant 2's row was deleted. The
        # lone participant 1 is now named plain, but its -01 is still its own code: nothing changed, so no note.
        for status in ("DONE", "ADOPTED"):
            lone = self.check(sheet(row(invoice="INV-000500", email="lead@example.com", pax=1, status=status,
                                        code="XT-INV000500-01"), header=PAX_HEADERS), run)
            self.assertEqual((lone["lookups"], lone["decided"]), ([], []), status)
        # A lone participant 2 with a -01 in its code cell is still a mismatch: the note stays.
        (note,) = self.check(sheet(row(invoice="INV-000500", email="mate@example.com", pax=2, status="DONE",
                                       code="XT-INV000500-01"), header=PAX_HEADERS), run)["decided"]
        self.assertEqual((note["row"], note["note_only"]), (2, True))

    def test_a_lone_participant_2_makes_its_own_code_beside_a_deleted_participant_1_code(self):
        # The deleted participant 1 holds the plain code XT-INV000910 for another customer. The lone participant 2
        # gets XT-INV000910-02 made for its own customer; the plain code is left alone (no CONFLICT, nothing moved).
        run = settings(SHEET_LAYOUT=export_layout(phone="", trip_status=""))
        codes = {"XT-INV000910": code_node(1, owners=(7301,), limit=3, ends="2027-11-03T15:59:59Z")}

        def shopify(l):
            data = answer(customer(7302, "d@example.com"), codes.get(l["code"]), codes.get(l["legacy"]),
                          with_legacy=l["variables"]["withLegacy"])
            for k, name in enumerate(l["siblings"]):
                data["data"]["s%d" % (k + 1)] = codes.get(name)
            return data
        trail = self.full_run(sheet(row(invoice="INV-000910", email="d@example.com", pax=2), header=PAX_HEADERS),
                              shopify, run=run)
        self.assertEqual([(w["kind"], w["code"]) for w in trail["decide"]["writes"]], [("create", "XT-INV000910-02")])
        cells = {d["range"]: d["values"][0][0] for d in trail["built"]["body"]["data"]}
        status_col, code_col = (chr(65 + PAX_HEADERS.index(h)) for h in ("Code status", "Discount code"))
        self.assertEqual((cells["'Travellers'!%s2" % status_col], cells["'Travellers'!%s2" % code_col]),
                         ("DONE", "XT-INV000910-02"))
        self.assertEqual(trail["final"]["problems"], [])

    def test_v3_a_failed_write_back_then_a_deleted_row_makes_no_second_code(self):
        # G2 review of a2204db (Medium): codes -01 (lead) and -02 (mate) were made, the sheet write-back failed, then
        # the lead's row was deleted. The mate's row now computes the plain name; the lookup must still find the
        # -02 code it already holds (by the invoice's other names, and by the code cell when it holds one) and
        # adopt it, never make a second code.
        run = settings(SHEET_LAYOUT=export_layout(phone="", trip_status=""))
        codes = {"XT-INV000700-01": code_node(1, owners=(7201,), limit=3, ends="2027-11-03T15:59:59Z"),
                 "XT-INV000700-02": code_node(2, owners=(7202,), limit=3, ends="2027-11-03T15:59:59Z")}

        def shopify(l):
            data = answer(customer(7202, "mate@example.com"), codes.get(l["code"]), codes.get(l["legacy"]),
                          with_legacy=l["variables"]["withLegacy"])
            for k, name in enumerate(l["siblings"]):
                data["data"]["s%d" % (k + 1)] = codes.get(name)
            return data
        for hint in ("", "XT-INV000700-02"):
            value = sheet(row(invoice="INV-000700", email="mate@example.com", pax=1, code=hint, status="Active"),
                          header=PAX_HEADERS)
            trail = self.full_run(value, shopify, run=run)
            (l,) = trail["check"]["lookups"]
            self.assertEqual(l["code"], "XT-INV000700")
            self.assertIn("XT-INV000700-02", l["siblings"], hint)
            self.assertEqual(trail["decide"]["writes"], [], hint)
            (u,) = trail["decide"]["updates"]
            self.assertEqual((u["status"], u["code"], u["customer"]), ("ADOPTED", "XT-INV000700-02", "7202"), hint)
        # The code cell is asked too when it names a later number of the same invoice (two rows deleted).
        value = sheet(row(invoice="INV-000700", email="mate@example.com", pax=1, code="XT-INV000700-07"),
                      header=PAX_HEADERS)
        (l,) = self.check(value, run)["lookups"]
        self.assertEqual(l["siblings"], ["XT-INV000700-01", "XT-INV000700-02", "XT-INV000700-07"])
        # A code cell of another invoice, or one equal to the row's own name, is not asked.
        for cell in ("XT-INV000123-02", "XT-INV000700", "notes"):
            (l,) = self.check(sheet(row(invoice="INV-000700", email="mate@example.com", pax=1, code=cell),
                                    header=PAX_HEADERS), run)["lookups"]
            self.assertEqual(l["siblings"], ["XT-INV000700-01", "XT-INV000700-02"], cell)
        # A two-row invoice asks for the other row's name, the plain name and the numbers up to one past the
        # largest (participant 1 already asks for the plain name as its old name, so it is not repeated).
        pair = self.check(sheet(row(invoice="INV-000800", email="a@example.com", pax=1),
                                row(invoice="INV-000800", email="b@example.com", pax=2), header=PAX_HEADERS), run)
        self.assertEqual([(l["code"], l["legacy"], l["siblings"]) for l in pair["lookups"]],
                         [("XT-INV000800-01", "XT-INV000800", ["XT-INV000800-02", "XT-INV000800-03"]),
                          ("XT-INV000800-02", "", ["XT-INV000800-01", "XT-INV000800", "XT-INV000800-03"])])

    def test_a_written_column_left_of_a_column_the_consultant_fills_stops_the_run(self):
        # Layout v3: the automation's columns are the protected block on the right. A sheet where a column the
        # workflow writes sits left of one it only reads (a column dragged into the wrong block) stops the run
        # before any lookup, and at write time (the re-read) writes nothing.
        email_moved = [h for h in HEADERS if h != "Email"] + ["Email"]

        def moved(cells):
            cells = cells + [""] * (20 - len(cells))
            return cells[:3] + cells[4:] + [cells[3]]
        out = self.check(sheet(moved(row()), header=email_moved))
        self.assertEqual((out["mode"], out["updates"], out["lookups"], out["problems"]),
                         ("failed", [], [], [{"code": "sheet_layout_changed", "count": 1}]))
        status_left = ["Code status"] + [h for h in HEADERS if h != "Code status"]
        self.assertEqual(self.check(sheet(header=status_left))["problems"],
                         [{"code": "sheet_layout_changed", "count": 1}])
        trail = self.full_run(sheet(row(email="")), lambda l: None,
                              reread={"values": [email_moved, moved(row(email=""))]})
        self.assertEqual((trail["built"]["expected"], trail["final"]["problems"]),
                         (0, [{"code": "sheet_reread_failed", "count": 1}]))
        # Columns the layout does not name (Row no., Email sent, notes, the end-date check) may sit anywhere.
        unnamed = ("Shopify end date check", "Data check / notes")
        free = list(unnamed) + [h for h in HEADERS if h not in unnamed]
        self.assertEqual(self.check(sheet(header=free))["problems"], [])
        # The rule is about order only: a sheet still in the old v2.1 order (written columns K-T, all right of J)
        # passes, because every column is found by its header.
        v2_1 = HEADERS[:10] + HEADERS[12:17] + HEADERS[10:12] + HEADERS[17:]
        self.assertEqual(self.check(sheet(header=v2_1))["problems"], [])


class XtAlertTests(XtBase):
    CODES = ("settings_invalid", "sheet_read_failed", "sheet_layout_changed", "sheet_too_long", "token_failed", "too_many_rows",
             "too_many_codes", "queue_stuck", "lookup_failed", "account_failed", "write_failed", "rows_moved",
             "sheet_reread_failed", "sheet_write_failed", "day_record_unreadable", "phone_failed",
             "phone_header_missing", "too_many_code_changes", "trip_check_failed", "code_change_failed")

    # #117 email tables: the subject is the outcome (decision 1A), one fixed title per problem code. Pinned word for word.
    TITLES = {
        "settings_invalid": "XT trip codes: run settings not valid",
        "sheet_read_failed": "XT trip codes: intake sheet not read",
        "sheet_layout_changed": "XT trip codes: intake sheet columns changed",
        "sheet_too_long": "XT trip codes: intake sheet too long",
        "token_failed": "XT trip codes: Shopify sign-in failed",
        "too_many_rows": "XT trip codes: too many rows waiting",
        "too_many_codes": "XT trip codes: codes over the limit of 30 a run",
        "queue_stuck": "XT trip codes: rows still HELD after two days",
        "lookup_failed": "XT trip codes: rows not checked in Shopify",
        "account_failed": "XT trip codes: new Shopify accounts not made or confirmed",
        "write_failed": "XT trip codes: codes not made or updated",
        "rows_moved": "XT trip codes: rows moved in the sheet during the run",
        "sheet_reread_failed": "XT trip codes: sheet not read again before writing",
        "sheet_write_failed": "XT trip codes: row results not written back to the sheet",
        "day_record_unreadable": "XT trip codes: day's count of travellers not readable",
        "phone_failed": "XT trip codes: traveller phones not copied onto codes",
        "phone_header_missing": "XT trip codes: traveller phone column not found",
        "too_many_code_changes": "XT trip codes: too many code changes in one run",
        "trip_check_failed": "XT trip codes: codes not checked against the trip status and dates",
        "code_change_failed": "XT trip codes: code end dates not changed in Shopify",
    }
    COUNTED = {"too_many_rows", "too_many_codes", "queue_stuck", "lookup_failed", "account_failed", "write_failed",
               "rows_moved", "sheet_reread_failed", "sheet_write_failed", "phone_failed", "too_many_code_changes",
               "trip_check_failed", "code_change_failed"}

    def test_every_problem_code_has_its_own_subject_and_passes_the_sender(self):
        self.assertEqual(set(self.TITLES), set(self.CODES))
        self.assertEqual(len(set(self.TITLES.values())), len(self.TITLES))
        for code in self.CODES:
            with self.subTest(code=code):
                alert = self.alert([{"code": code, "count": 3}])
                self.assertEqual((alert["severity"], alert["key"], alert["short"]), ("ERROR", code, code))
                report, (row,) = self.assert_table_alert(alert, self.TITLES[code])
                self.assertEqual(report["headline"], "A run had a problem. Each problem is emailed at most once a day.")
                self.assertEqual((row["cells"][1], row["cells"][2], row["tag"]), ("FAIL", "3" if code in self.COUNTED else "-", code))
                self.assertGreater(len(row["cells"][3]), 10)
        self.static = {}  # a new day: every key may be emailed again
        alert = self.alert([{"code": c, "count": 99999} for c in self.CODES])
        self.assertEqual(alert["key"], "several_problems")
        report, rows = self.assert_table_alert(alert, "XT trip codes: several run problems")
        self.assertEqual(report["headline"], "A run had %d problems. Each problem is emailed at most once a day."
                         % len(self.CODES))
        self.assertEqual([r["tag"] for r in rows], list(self.CODES))
        for line in alert["lines"]:
            self.assertLessEqual(len(line), 300)
        for system in OTHER_SYSTEMS:
            self.assertNotIn(system, json.dumps(alert))

    def test_the_email_renders_the_table_and_its_text_part(self):
        alert = self.alert([{"code": "lookup_failed", "count": 2}])
        sent = self.send(alert)
        message = email.message_from_bytes(base64.urlsafe_b64decode(sent["raw"] + "=" * (-len(sent["raw"]) % 4)),
                                           policy=email.policy.default)
        html = joined(message.get_body(("html",)).get_content())
        text = message.get_body(("plain",)).get_content()
        self.assertIn(">XT trip codes: rows not checked in Shopify<", html)
        self.assertTrue(text.startswith("XT TRIP CODES: ROWS NOT CHECKED IN SHOPIFY\r\nFAIL"), text[:80])
        for part in ("Rows not checked in Shopify", "lookup_failed", "They show ERROR and are tried again at the next run",
                     "Forward this email to Claude.", "Runbook: docs/xt_trip_discount_codes.md"):
            self.assertIn(part, html)
            self.assertIn(part, text)
        self.assertIn("Problem | Status | Count | What happens", text)
        self.assertIn("XT-CODES | ERROR | lookup_failed", text)

    def test_a_refused_report_still_ends_the_run_as_failed(self):
        # The "email failed" path: a report the sender refuses (here a FAIL report changed to OK) is not sent, and the
        # Send node's regular output still leads only to End Run As Failed, so the run is marked failed either way.
        alert = self.alert([{"code": "write_failed", "count": 1}])
        refused = self.send({**alert, "report": {**alert["report"], "status": "OK"}})
        self.assertEqual(refused["checked"], {"valid": False, "reason": "OPS_ALERT_REPORT_STATUS"})
        self.assertEqual(self.nodes[SEND]["onError"], "continueRegularOutput")
        self.assertEqual(self.workflow["connections"][SEND]["main"], [[{"node": STOP, "type": "main", "index": 0}]])

    def test_no_sheet_text_reaches_the_email_and_unknown_codes_are_dropped(self):
        alert = self.alert([{"code": "lookup_failed", "count": "traveller1@example.com"}, {"code": "<script>", "count": 1},
                            {"code": "constructor", "count": 1}])
        self.assertEqual(alert["key"], "lookup_failed")
        self.assertNotIn("example.com", json.dumps(alert))
        (result,) = self.run_raw([{"node": BUILD_ALERT, "items": [{"problems": []}], "nodes": {}, "now_ms": NOW_MS}])
        self.assertFalse(result["ok"], "an empty problem list is a bug, not a quiet run")

    def test_unexpected_alert_expression_passes(self):
        expr = self.nodes[UNEXPECTED]["parameters"]["assignments"]["assignments"][0]["value"]
        for executed, word in (((), "before it made any account or code"), ((WRITE,), "may already have been made"),
                               ((CREATE_ACCOUNTS,), "may already have been made")):
            alert = self.expr(expr, {}, executed)
            self.assertEqual(alert["key"], "unexpected_error")
            report, rows = self.assert_table_alert(alert, "XT trip codes: run stopped on an unexpected error")
            self.assertIn(word, report["headline"])
            self.assertEqual(rows, [{"cells": ["Unexpected error in a Code node", "FAIL", "-",
                                               "Executions are not saved: run it by hand with DRY_RUN on"]}])

    def test_every_route_with_a_problem_reaches_the_alert(self):
        to_email = self.nodes[TO_EMAIL]["parameters"]["conditions"]["conditions"][0]["leftValue"]
        failed = self.check(sheet(row()), token={"error": "401"})
        self.assertIs(self.expr(self.nodes[TO_LOOK]["parameters"]["conditions"]["conditions"][0]["leftValue"], failed), False)
        self.assertIs(self.expr(self.nodes[TO_UPDATE]["parameters"]["conditions"]["conditions"][0]["leftValue"], failed), False)
        self.assertIs(self.expr(to_email, failed), True)
        quiet = self.check(sheet(row(ready=False)))
        self.assertIs(self.expr(to_email, quiet), False)


class XtEndToEndTests(XtBase):
    def test_a_mixed_morning(self):
        rows = [
            row(code="XT-INV000123", status="Active"),                              # 2: create
            row(invoice="INV-000124", email="t2@example.com"),                      # 3: no account yet: made
            row(invoice="INV-000125", email=""),                                    # 4: needs email
            row(invoice="INV-000200", email="old@example.com", code="XT-INV000200", status="Active", created="Yes",
                ends=serial(2027, 7, 3)),                                           # 5: adopt the hand-made code
            row(invoice="INV-000300", email="x@example.com"),                       # 6: code belongs to someone else
            row(invoice="INV-000400", email="d@example.com", status="DONE"),        # 7: skipped
            row(invoice="INV-000500", email="n@example.com", ready=False),          # 8: skipped
        ]
        accounts = {"traveller1@example.com": 7001, "old@example.com": 7005, "x@example.com": 7006}
        codes = {"XT-INV000200": code_node(5, owners=(7005,)), "XT-INV000300": code_node(6, owners=(7999,))}

        def shopify(l):
            num = accounts.get(l["email"])
            return answer(customer(num, l["email"]) if num else None, codes.get(l["code"]))

        trail = self.full_run(sheet(*rows), shopify)
        written = {}
        for d in trail["built"]["body"]["data"]:
            col, num = re.match(r"'Travellers'!([A-Z]+)([0-9]+)$", d["range"]).groups()
            written.setdefault(int(num), {})[col] = d["values"][0][0]
        self.assertEqual({r: v["O"] for r, v in written.items()},
                         {2: "DONE", 3: "DONE", 4: "NEEDS_EMAIL", 5: "ADOPTED", 6: "CONFLICT"})
        self.assertEqual((written[5]["N"], written[5]["Q"], written[5]["M"], written[5]["T"]),
                         ("XT-INV000200", serial(2027, 11, 3), serial(2027, 11, 3), "7005"))
        self.assertEqual((written[3]["N"], written[3]["T"], written[3]["S"]), ("XT-INV000124", "7700", ACCOUNT_NOTE))
        self.assertEqual(written[2]["S"], "", "an ordinary DONE row still clears its message")
        self.assertEqual(trail["final"]["problems"], [])
        self.assertEqual([w["kind"] for w in trail["decide"]["writes"]], ["create", "adopt"])
        self.assertEqual([a["row"] for a in trail["decide"]["accounts"]], [3])
        self.assertEqual([w["kind"] for w in trail["accounts"]["writes"]], ["create", "adopt", "create"])
        # The next morning: the made and adopted rows are final, nothing is written to Shopify again.
        after = copy.deepcopy(sheet(*rows))
        for r, cols in written.items():
            cells = (after["values"][r - 1] + [""] * 20)[:20]
            for col, v in cols.items():
                cells[ord(col) - 65] = v
            after["values"][r - 1] = cells
        accounts["t2@example.com"] = 7700  # the account made yesterday
        trail = self.full_run(after, shopify)
        self.assertEqual((trail["decide"]["writes"], trail["decide"]["accounts"]), ([], []))
        self.assertEqual(sorted(l["row"] for l in trail["check"]["lookups"]), [6])


if __name__ == "__main__":
    unittest.main()


# Owner, 8 Dec 2026 (#355): a traveller added during the day gets the code within about 15 minutes, not the next
# morning. The wording each Code node changed from "next morning" (old) to the next run (new); nothing else in them.
WORDING = (
    ("tried again next morning.", "tried again at the next run."),
    ("Tried again next morning.", "Tried again at the next run."),
    ("checked again each morning.", "checked again at every run (every 15 minutes, 09:00-21:45)."),
    ("this code follows the morning after that account is made.",
     "this code follows at the next run after that account is made."),
    ("not rewritten every morning", "not rewritten every run"),
)


def worded(code, side):
    """The code with each changed wording (side 0 = old, 1 = new) replaced by one marker, so old and new compare."""
    for k, pair in enumerate(WORDING):
        code = code.replace(pair[side], "<WORDING %d>" % k)
    return code


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()[:16]


# Fingerprints of the export before 8 Dec 2026 (main 45ef326): every request node and every Code node this change
# leaves alone, and the account and code logic of the Code nodes whose words changed.
# #117 email tables E3b: Send XT Alert gains only the `report` input (pinned in the alert call test).
UNCHANGED_NODES = {
    "Manual Run": "430526c7147d938d", SETTINGS: "c1e883f0bb43e7b3", READ: "01a86957ec7e441e", TOKEN: "8c16a64dc6eed143",
    TO_LOOK: "748cad3950b3d70a", LIST_LOOKUPS: "4cecf816c8cf4fb9", LOOKUP: "66954a5cc124e17c",
    TO_WRITE: "3019b47815d2ca84", LIST_WRITES: "4a7d110050ca6520", WRITE: "05caf662c1d2c2f2",
    TO_UPDATE: "920e46484da6df95", REREAD: "c1384ca4600d11da", BUILD_SHEET: "a4027b5e746d2e82",
    SHEET_NEEDED: "4834d171f541d725", WRITE_SHEET: "b8ed8aaecd79ab4d", CHECK_SHEET: "4f410e092f7e6dd5",
    TO_EMAIL: "be46c3a7ea9a6c20", SEND: "48f636b4a1b33f12", STOP: "216f4a718dbf409f", ACCOUNTS_TO: "acfb29361ce3cb7f",
    LIST_ACCOUNTS: "34490165f91bd6aa", CREATE_ACCOUNTS: "ed64a2ff477c69dd", PLAN_READ_BACK: "e669cc705a713bb4",
    READ_BACK: "3eaca594bd8ce34e",
}
SAME_LOGIC = {CHECK: "240679762716f953", CHECK_WRITES: "b7591782c0e31638", CHECK_ACCOUNTS: "2b17159d2c3fd4f9"}
# Decide Code Writes: the constants and mutations, and every per-row decision (account, create, adopt, conflict).
DECIDE_PARTS = {("const SHARE = ", "const CUSTOMER_RE"): "3aeb68725840b70b",
                ("const createWrite = ", "let all = "): "9e225ed5703e8a99"}
# #355 S1 (15 Dec 2026): the traveller's phone onto the code. The pinned nodes it touches change only by these
# exact (new, old) pairs and the marked phone block, so undoing them must give the pins above back.
S1_BLOCK = ("// ---- 4c. the traveller's phone onto the code (#355 S1) ---- //\n", "// ---- end of the traveller's phone ---- //\n\n")
S1_LAYOUT_PAIRS = [
    ("const OPTIONAL_ROLES = ['traveller', 'name', 'phone', 'trip', 'ends', 'valid_until', 'customer', 'checked', 'made'];",
     "const OPTIONAL_ROLES = ['traveller', 'name', 'trip', 'ends', 'valid_until', 'customer', 'checked', 'made'];"),
    ("// phone (#355 S1, #512): the consultant's WhatsApp column, read only: a new code needs it (section 3b) and it is\n"
     "// copied onto the made code (section 4c).\nconst READ_ONLY_ROLES = ['ready', 'invoice', 'traveller', 'name', 'phone', 'email', 'trip', 'deposit', 'departure'];",
     "const READ_ONLY_ROLES = ['ready', 'invoice', 'traveller', 'name', 'email', 'trip', 'deposit', 'departure'];"),
    ("  if (names.phone && !names.customer) return null; // a code's phone is checked against the row's customer (4c)\n",
     ''),
    ("    if (hits.length !== 1) {\n      // G2 L5 (Controller, 15 Dec 2026): a missing or doubled phone header does not stop the run here; Check Intake\n"
     "      // Rows then makes no new code (owner Q2 A on #512, section 3b) and skips the phone sync (4c).\n"
     "      if (role === 'phone') { at[role] = -1; continue; }\n      return null;\n    }\n",
     "    if (hits.length !== 1) return null;\n"),
]
S1_CHECK_EXTRA_PAIRS = [
    ("if (phoneHeaderMissing) problems.push({ code: 'phone_header_missing' }); // 3b and 4c\n", ''),
    ("// 4c. The traveller's phone onto the code (#355 S1): every made code (DONE or ADOPTED) is checked for the\n//    admin-only metafield xb_xt.traveller_phone, so Decide Code Writes can copy the sheet's WhatsApp phone onto it.\n",
     ''),
    ("// The phone checks (4c) go after the row lookups, also when the lookup brake held the rows.\nconst sent = queued.concat(phoneItems);\nconst plan = decided.map((d) => ({ row: d.row, status: d.status, message: d.message }));\nif (dryRun) {\n  return [{ json: { mode: sent.length ? 'lookup' : 'dry_run', dry_run: true, decided, updates: [], lookups: sent, accounts, made_today: madeToday,\n    plan, problems: [], summary: { rows: rows.length, ready: todo.length, decided: decided.length, lookups: queued.length,\n      held: queued.length === lookups.length ? 0 : lookups.length, ...phoneSummary } } }];\n}\nreturn [{ json: { mode: sent.length ? 'lookup' : (decided.length ? 'sheet_only' : 'no_change'), dry_run: false, decided,\n  updates: sent.length ? [] : decided, lookups: sent, accounts, made_today: madeToday, plan: [], problems,\n  summary: { rows: rows.length, ready: todo.length, decided: decided.length, lookups: queued.length, ...phoneSummary } } }];",
     "const plan = decided.map((d) => ({ row: d.row, status: d.status, message: d.message }));\nif (dryRun) {\n  return [{ json: { mode: queued.length ? 'lookup' : 'dry_run', dry_run: true, decided, updates: [], lookups: queued, accounts, made_today: madeToday,\n    plan, problems: [], summary: { rows: rows.length, ready: todo.length, decided: decided.length, lookups: queued.length,\n      held: queued.length === lookups.length ? 0 : lookups.length } } }];\n}\nreturn [{ json: { mode: queued.length ? 'lookup' : (decided.length ? 'sheet_only' : 'no_change'), dry_run: false, decided,\n  updates: queued.length ? [] : decided, lookups: queued, accounts, made_today: madeToday, plan: [], problems,\n  summary: { rows: rows.length, ready: todo.length, decided: decided.length, lookups: queued.length } } }];"),
]
S1_WRITES_PAIRS = [
    ("// A phone write (#355 S1, kind 'phone') changes no row: it counts as done only when metafieldsSet answered with no\n// errors and exactly xb_xt.traveller_phone with the planned value, or metafieldsDelete with no errors (a metafield\n// already gone counts as removed). Anything else is `phone_failed`; the next run reads the code again and retries.\n",
     ''),
    ("const PHONE_NS = 'xb_xt';\nconst PHONE_KEY = 'traveller_phone';\nconst phoneDone = (write, result) => {\n  if (!result || typeof result !== 'object' || result.error !== undefined) return false;\n  if (Array.isArray(result.errors) && result.errors.length) return false;\n  const answer = result.data && result.data[write.op === 'set' ? 'metafieldsSet' : 'metafieldsDelete'];\n  if (!answer || !Array.isArray(answer.userErrors) || answer.userErrors.length) return false;\n  if (write.op === 'clear') {\n    const gone = Array.isArray(answer.deletedMetafields) && answer.deletedMetafields.length === 1 ? answer.deletedMetafields : null;\n    return Boolean(gone && (gone[0] === null\n      || (gone[0].ownerId === write.node_id && gone[0].namespace === PHONE_NS && gone[0].key === PHONE_KEY)));\n  }\n  const set = Array.isArray(answer.metafields) && answer.metafields.length === 1 ? answer.metafields[0] : null;\n  return Boolean(set && set.namespace === PHONE_NS && set.key === PHONE_KEY && set.value === write.number);\n};\n\nlet failed = 0;\nlet phoneWrites = 0;\nlet phoneFailed = 0;\nwrites.forEach((write, i) => {\n  if (write.kind === 'phone') {\n    phoneWrites += 1;\n    if (!(results.length === writes.length && phoneDone(write, results[i]))) phoneFailed += 1;\n    return;\n  }\n  const ok = results.length === writes.length && done(write, results[i]);",
     'let failed = 0;\nwrites.forEach((write, i) => {\n  const ok = results.length === writes.length && done(write, results[i]);'),
    ("if (failed) problems.push({ code: 'write_failed', count: failed });\n// G2 L2: one phone_failed entry a run; a failed read (Decide Code Writes) and failed writes here add up.\nconst earlierPhone = problems.findIndex((p) => p && p.code === 'phone_failed');\nif (phoneFailed && earlierPhone >= 0) {\n  problems[earlierPhone] = { ...problems[earlierPhone], count: problems[earlierPhone].count + phoneFailed };\n} else if (phoneFailed) problems.push({ code: 'phone_failed', count: phoneFailed });\nconst codeWrites = writes.length - phoneWrites;\nreturn [{ json: { mode: 'written', dry_run: false, updates, problems,\n  summary: { writes: codeWrites, done: codeWrites - failed, failed, phone_writes: phoneWrites, phone_failed: phoneFailed } } }];",
     "if (failed) problems.push({ code: 'write_failed', count: failed });\nreturn [{ json: { mode: 'written', dry_run: false, updates, problems,\n  summary: { writes: writes.length, done: writes.length - failed, failed } } }];"),
]
S1_SETTINGS_PAIRS = [
    ("    phone: 'Phone (WhatsApp)',\n",
     ''),
]


# #512 (17 Dec 2026): Check Intake Rows gains only the marked 3b block (the number rule moved up from the S1 block, and
# the NEEDS_PHONE rule), its header lines and these exact (new, old) pairs in the row loop: the end date is worked out
# before NEEDS_EMAIL (expired rows are not held for a phone) and NEEDS_PHONE comes after CHECK_EMAIL.
NP_BLOCK = ("// ---- 3b. no new code without the traveller's own mobile (#512) ---- //\n",
            "// ---- end of the traveller's own mobile ---- //\n")
NP_END = ("  const yearOn = plusYear(deposit);\n  const later = num(yearOn) >= num(departure) ? yearOn : departure;\n"
          "  const earlier = num(yearOn) <= num(departure) ? yearOn : departure;\n"
          "  const end = settings.VALIDITY_RULE === 'later' ? later : earlier;\n"
          "  const endMs = Date.UTC(end.y, end.m - 1, end.d, 15, 59, 59); // 23:59:59 SGT\n")
NP_CHECK_PAIRS = [
    ("// 3b. No new code without the traveller's own mobile (#512): NEEDS_PHONE when the phone cell is blank, not a\n"
     "//    valid mobile or already on another traveller's row, or the phone header is missing (section 3b).\n", ""),
    (NP_END + "  // 3b (#512): a row past its end date gets no new code, so it is not held for a phone.\n"
     "  const needsPhone = endMs < now ? '' : phoneProblemOf(r);\n"
     "  if (!r.email) { update(r, 'NEEDS_EMAIL', \"Add this traveller's own email.\" + (needsPhone ? ' ' + needsPhone : '')); "
     "continue; }\n",
     "  if (!r.email) { update(r, 'NEEDS_EMAIL', \"Add this traveller's own email.\"); continue; }\n"),
    ("  if (needsPhone) { update(r, 'NEEDS_PHONE', needsPhone); continue; }\n", NP_END),
]
# #512 (owner Q2 A) changed Build Error Alert only by its phone_header_missing text, undone after change or cancel's pairs.
NP_ALERT_PAIRS = [
    ("  phone_header_missing: ['Traveller phone column not found', \"No new codes: ticked rows wait as NEEDS_PHONE until the "
     "sheet's phone header is back\"],\n",
     "  phone_header_missing: ['Traveller phone column not found', \"Codes are made as usual; no phone is copied until the "
     "sheet's WhatsApp phone header is back\"],\n"),
]

# Change or cancel (#355, owner 16 Dec 2026): the nodes it touches change only by these exact (new, old) pairs and the
# marked blocks, so undoing them (before the S1 undo above) must give the code before it back.
CC_BLOCK = ("// ---- change or cancel (#355, owner 16 Dec 2026) ---- //\n", "// ---- end of change or cancel ---- //\n")
CC_READER = ("// ---- change or cancel: the Trip status reader (#355, owner 16 Dec 2026) ---- //\n",
             "// ---- end of the Trip status reader ---- //\n")
CC_LAYOUT_PAIRS = [
    ("const OPTIONAL_ROLES = ['traveller', 'name', 'phone', 'trip', 'trip_status', 'ends', 'valid_until', 'customer', 'checked', 'made'];",
     "const OPTIONAL_ROLES = ['traveller', 'name', 'phone', 'trip', 'ends', 'valid_until', 'customer', 'checked', 'made'];"),
    ("// trip_status (change or cancel, #355, owner 16 Dec 2026): the consultant's Trip status column, read only: blank or Cancelled.\n"
     "const READ_ONLY_ROLES = ['ready', 'invoice', 'traveller', 'name', 'phone', 'email', 'trip', 'trip_status', 'deposit', 'departure'];",
     "const READ_ONLY_ROLES = ['ready', 'invoice', 'traveller', 'name', 'phone', 'email', 'trip', 'deposit', 'departure'];"),
    ("  if (names.trip_status && !names.customer) return null; // a code is changed only when locked to the row's customer\n", ''),
]
CC_CHECK_PAIRS = [
    ("// 4d. Change or cancel (#355, owner 16 Dec 2026): the Trip status column and the dates of made codes are checked\n"
     "//    every run, so Decide Code Writes can move a code's end date, end it, or bring it back.\n", ''),
    ("const todo = rows.filter((r) => r.ready && !FINAL.includes(r.status) && !tripHeld(r));",
     "const todo = rows.filter((r) => r.ready && !FINAL.includes(r.status));"),
    ("  return [...new Set(names)].filter((name) => name !== r.code && name !== legacy && !cancelledCodes.has(name))\n"
     "    .slice(0, SIBLING_MAX);",
     "  return [...new Set(names)].filter((name) => name !== r.code && name !== legacy).slice(0, SIBLING_MAX);"),
    ("  const taken = rows.find((o) => o.row !== r.row && heldCodeOf(o) === r.code);",
     "  const taken = rows.find((o) => o.row !== r.row && MADE.includes(o.status) && o.written === r.code);"),
    ("  if (text(r.c[COL.message]) === note || TRIP_NOTES.includes(text(r.c[COL.message]))) continue;",
     "  if (text(r.c[COL.message]) === note) continue;"),
    ("const sent = queued.concat(phoneItems, tripItems);", "const sent = queued.concat(phoneItems);"),
    ("lookups.length, ...phoneSummary, ...tripSummary } } }];", "lookups.length, ...phoneSummary } } }];"),
    ("...phoneSummary,\n    ...tripSummary } } }];", "...phoneSummary } } }];"),
]
# #355 row 13 (PR 525 G2 L7, 18 Dec 2026): Decide Code Writes changes only its code-phone pattern, so a short foreign
# number written with its + (Check Intake Rows codePhoneOf) is set, not cleared.
ROW13_DECIDE_PAIRS = [
    ("const NUMBER_RE = /^\\+?[0-9]{8,15}$/; // the digits, or + and 8 digits for a short foreign number (codePhoneOf, #355 row 13)",
     "const NUMBER_RE = /^[0-9]{8,15}$/;"),
]
# #355 rows 18 and 15 (owner INT-AUT355-006, 19 Dec 2026; PR 534 G2 L2): around the clock, and Decide Code Writes'
# code-phone pattern takes + only with 8 digits. The three Code nodes change only by these (new, old) pairs; undone
# first, they give main's code (9e0a8b4) back.
CLOCK_DAY_COMMENT = (
    "// The day record (owner, 8 Dec 2026: runs every 15 minutes; around the clock, owner INT-AUT355-006), in the "
    "workflow's static data under\n",
    "// The day record (owner, 8 Dec 2026: runs every 15 minutes, 09:00-21:45 SGT), in the workflow's static data under\n")
CLOCK_DECIDE_PAIRS = [
    CLOCK_DAY_COMMENT,
    ("// (from midnight SGT) or the account brake", "// (from 09:00 the next day) or the account brake"),
    ("checked again at every run (every 15 minutes).'", "checked again at every run (every 15 minutes, 09:00-21:45).'"),
    ("' travellers reached; tried again from midnight.'", "' travellers reached; tried again tomorrow from 09:00.'"),
    ("const NUMBER_RE = /^(?:\\+[0-9]{8}|[0-9]{8,15})$/; // the digits, or + and 8 digits for a short foreign number "
     "(codePhoneOf, #355 rows 13 and 15)",
     "const NUMBER_RE = /^\\+?[0-9]{8,15}$/; // the digits, or + and 8 digits for a short foreign number (codePhoneOf, "
     "#355 row 13)"),
]
CLOCK_ALERT_PAIRS = [
    CLOCK_DAY_COMMENT,
    ("'No more codes today (the safe side); rows go from midnight'",
     "'No more codes today (the safe side); rows go from 09:00 tomorrow'"),
]
CLOCK_ONCE = {ONCE: "ed3c3fc15f8465da"}  # its whole code on main (9e0a8b4), before CLOCK_DAY_COMMENT
CC_DECIDE_PAIRS = [
    ("// Change or cancel (#355, owner 16 Dec 2026): List Lookups also carries the trip checks of made and cancelled codes\n"
     "// (Check Intake Rows 4d); end-date-only writes follow the Trip status column and the dates (the block below).\n", ''),
    ("const isTrip = (l) => Boolean(l) && l.kind === 'trip'; // change or cancel: the trip checks, apart too\n", ''),
    ("const lookups = sent.filter((l) => !isPhone(l) && !isTrip(l));", "const lookups = sent.filter((l) => !isPhone(l));"),
    ("const results = aligned ? answers.filter((a, i) => !isPhone(sent[i]) && !isTrip(sent[i])) : [];\n"
     "const tripLookups = sent.map((l, i) => ({ l, reply: aligned ? answers[i] : undefined })).filter((x) => isTrip(x.l));\n",
     "const results = aligned ? answers.filter((a, i) => !isPhone(sent[i])) : [];\n"),
    ("    code: w.code })))\n  .concat(tripPlan)\n  .sort(", "    code: w.code })))\n  .sort("),
    ("  stuck: stuck.length, ...phoneSummary, ...tripSummary };", "  stuck: stuck.length, ...phoneSummary };"),
    (".concat(phoneWrites.slice(0, PHONE_CAP), tripSend);", ".concat(phoneWrites.slice(0, PHONE_CAP));"),
]
CC_WRITES_PAIRS = [
    ("// An end-date write (change or cancel, #355, kind 'ends') changes its row only when confirmed (the block below).\n", ''),
    ("  if (write.kind === 'ends') {\n    endsWrites += 1;\n"
     "    if (results.length === writes.length && endsDone(write, results[i])) updates.push(write.update);\n"
     "    else {\n      endsFailed += 1;\n"
     "      updates.push({ row: write.row, note_only: true, message: ENDS_FAILED, code: '', ends: '', customer: '',\n"
     "        checked: write.checked, made: '', key: write.key });\n    }\n    return;\n  }\n", ''),
    ("if (endsFailed) problems.push({ code: 'code_change_failed', count: endsFailed });\n", ''),
    ("const codeWrites = writes.length - phoneWrites - endsWrites;", "const codeWrites = writes.length - phoneWrites;"),
    ("phone_failed: phoneFailed,\n  ends_writes: endsWrites, ends_failed: endsFailed } } }];", "phone_failed: phoneFailed } } }];"),
]
CC_SHEET_PAIRS = CC_LAYOUT_PAIRS + [
    ("// A change or cancel (#355, owner 16 Dec 2026) writes exactly its own `roles` (written roles only).\n"
     "const rolesFor = (u) => (u.note_only ? ['message'] : Array.isArray(u.roles) ? u.roles.filter((role) => WRITTEN.includes(role))\n"
     "  : u.status === 'DONE'",
     "const rolesFor = (u) => (u.note_only ? ['message'] : u.status === 'DONE'"),
]
CC_SETTINGS_PAIRS = [("    trip_status: 'Trip status',\n", '')]
CC_ALERT_PAIRS = [
    ("  too_many_code_changes: ['Too many code changes in one run', 'None was changed; the rows say Held. Check Trip status and the dates for a fill-down slip'],\n"
     "  trip_check_failed: ['Codes not checked against the trip status and dates', 'Tried again at the next run; codes and rows are unchanged'],\n"
     "  code_change_failed: ['Code end dates not changed in Shopify', 'Those rows say so and are tried again at the next run'],\n", ''),
    (", 'phone_failed', 'too_many_code_changes', 'trip_check_failed', 'code_change_failed'];", ", 'phone_failed'];"),
]
# The whole code of the nodes no earlier pin covers, as on main before change or cancel (e147310).
BEFORE_CC = {DECIDE: "72b051f2ac4215ee", BUILD_ALERT: "c5c13c1bd664bb70"}


def without_cc(code, pairs, blocks=()):
    """The code before change or cancel: each marked block removed (and the blank line it added after a blank line),
    then each (new, old) pair put back (each exactly once)."""
    for start_mark, end_mark in blocks:
        start = code.index(start_mark)
        end = code.index(end_mark, start) + len(end_mark)
        if code[start - 2:start] == "\n\n" and code.startswith("\n", end):
            end += 1
        code = code[:start] + code[end:]
    return without_s1(code, pairs)


def without_s1(code, pairs, block=None):
    """The code before #355 S1: the marked phone block removed and each (new, old) pair put back (each exactly once)."""
    if block:
        start = code.index(block[0])
        code = code[:start] + code[code.index(block[1], start) + len(block[1]):]
    for new, old in pairs:
        assert code.count(new) == 1, new[:80]
        code = code.replace(new, old)
    return code


# G2 R1 (8 Dec 2026): Check Intake Rows gains only the daily brake floor block and the `made_today` it returns.
FLOOR_START, FLOOR_END = "// ---- daily brake floor ---- //\n", "// ---- end of the daily brake floor ---- //\n"
FLOOR_OUT = " made_today: madeToday,"


def without_floor(code):
    start, end = code.index(FLOOR_START), code.index(FLOOR_END) + len(FLOOR_END)
    assert code.count(FLOOR_OUT) == 2, "made_today must be returned by both result lines only"
    return (code[:start] + code[end:]).replace(FLOOR_OUT, "")


SGT = timezone(timedelta(hours=8))


def at_sgt(y, m, d, hh, mm):
    return int(datetime(y, m, d, hh, mm, tzinfo=SGT).timestamp() * 1000)


class XtFrequentRunTests(XtBase):
    """Owner, 8 Dec 2026 (#355): runs every 15 minutes 09:00-21:45 SGT, a daily brake, and each alert once a day."""

    def rows(self, first, count, account=False):
        """`count` rows with their own invoice from `first`; each has a Shopify customer unless `account` (then none)."""
        numbers = range(first, first + count)
        rows = [row(invoice="INV-%06d" % i, email="t%d@example.com" % i) for i in numbers]
        answers = [answer() if account else answer(customer(8000 + i, "t%d@example.com" % i)) for i in numbers]
        return rows, answers

    def run_rows(self, rows, answers, **run):
        return self.decide(self.check(sheet(*rows), settings(**run)), answers)

    def day(self):
        return self.static.get("xtDay")

    # ---- the trigger ---- #
    def test_trigger_runs_every_15_minutes_around_the_clock(self):
        # Owner INT-AUT355-006 (19 Dec 2026): every 15 minutes, 24 hours a day (was 09:00-21:45 SGT, cron
        # `*/15 9-21 * * *`). With no hour free of runs, live updates pause the workflow first (runbook).
        node = self.nodes[TRIGGER]
        self.assertEqual(node["type"], "n8n-nodes-base.scheduleTrigger")
        self.assertEqual(node["parameters"], {"rule": {"interval": [{"field": "cronExpression",
                                                                     "expression": "*/15 * * * *"}]}})
        self.assertEqual(self.workflow["settings"]["timezone"], "Asia/Singapore")
        minute, hour, dom, month, dow = node["parameters"]["rule"]["interval"][0]["expression"].split()
        self.assertEqual((minute, hour, dom, month, dow), ("*/15", "*", "*", "*", "*"))
        times = ["%02d:%02d" % (h, m) for h in range(24) for m in range(0, 60, int(minute.split("/")[1]))]
        self.assertEqual((len(times), times[0], times[-1]), (96, "00:00", "23:45"))
        # The trigger node changed only by its name and cron (main 9e0a8b4); no hour window is left in the export.
        before = dict(copy.deepcopy({k: v for k, v in node.items() if k != "position"}), name="Every 15 Min 09:00-21:45 SGT")
        before["parameters"]["rule"]["interval"][0]["expression"] = "*/15 9-21 * * *"
        self.assertEqual(fingerprint(before), "1d453e27074fbe97")
        export = WORKFLOW.read_text(encoding="utf-8")
        for text in ("09:00-21:45", "9-21", "21:45", "from 09:00", "09:00 tomorrow", "09:00 the next day"):
            self.assertNotIn(text, export)

    def test_the_trigger_is_renamed_everywhere(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("Daily 10:00", text)
        self.assertNotIn("triggerAtHour", text)
        self.assertEqual(self.workflow["connections"][TRIGGER]["main"],
                         [[{"node": SETTINGS, "type": "main", "index": 0}]])
        self.assertEqual(sum(1 for n in self.workflow["nodes"] if n["type"] == "n8n-nodes-base.scheduleTrigger"), 1)
        self.assertEqual(self.nodes[ONCE]["id"], "00000000-0000-4000-8355-000000000053")
        self.assertEqual(len({n["id"] for n in self.workflow["nodes"]}), len(self.workflow["nodes"]))

    # ---- the daily brake ---- #
    def test_the_daily_brake_counts_travellers_across_runs_and_holds_the_rest_until_tomorrow(self):
        out = self.run_rows(*self.rows(1, 20))
        self.assertEqual((out["mode"], len(out["writes"]), out["problems"]), ("write", 20, []))
        self.assertEqual((self.day()["day"], self.day()["used"], len(self.day()["codes"])), ("2026-11-24", 20, 20))
        # 15 minutes later: 15 new rows, only 10 fit; the first 10 in sheet order are written, 5 wait.
        self.now_ms += 15 * 60 * 1000
        out = self.run_rows(*self.rows(21, 15))
        self.assertEqual([w["code"] for w in out["writes"]], ["XT-INV%06d" % i for i in range(21, 31)])
        held = [u for u in out["updates"] if u["status"] == "HELD"]
        self.assertEqual([u["row"] for u in held], [12, 13, 14, 15, 16])
        self.assertEqual({u["message"] for u in held},
                         {"Daily limit of 30 travellers reached; tried again from midnight."})
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 5))
        self.assertEqual((out["summary"]["day_used"], out["summary"]["day_held"]), (20, 5))
        self.assertEqual(self.day()["used"], 30)
        # Later the same day: a retry of a code counted today (its write failed) is free; a new traveller waits.
        self.now_ms += 60 * 60 * 1000
        rows, answers = self.rows(1, 2)
        more, more_answers = self.rows(36, 1)
        out = self.run_rows(rows + more, answers + more_answers)
        self.assertEqual([w["code"] for w in out["writes"]], ["XT-INV000001", "XT-INV000002"])
        self.assertEqual([(u["row"], u["status"]) for u in out["updates"]], [(4, "HELD")])
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 1))
        self.assertEqual(self.day()["used"], 30)
        # The next day at 09:00 the day starts afresh: the held rows are written.
        self.now_ms = at_sgt(2026, 11, 25, 9, 0)
        out = self.run_rows(*self.rows(31, 6))
        self.assertEqual((len(out["writes"]), out["problems"]), (6, []))
        self.assertEqual((self.day()["day"], self.day()["used"]), ("2026-11-25", 6))

    def test_a_new_account_and_its_code_count_once_and_wait_like_any_other_row(self):
        self.run_rows(*self.rows(1, 29))
        rows, answers = self.rows(100, 2, account=True)
        out = self.run_rows(rows, answers)
        self.assertEqual([a["code"] for a in out["accounts"]], ["XT-INV000100"])
        self.assertEqual(out["writes"], [])
        self.assertEqual([(u["row"], u["status"]) for u in out["updates"]], [(3, "HELD")])
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 1))
        self.assertEqual(self.day()["used"], 30)

    def test_dry_runs_and_held_rows_count_nothing(self):
        self.run_rows(*self.rows(1, 28))
        before = copy.deepcopy(self.static)
        out = self.run_rows(*self.rows(50, 5), DRY_RUN=True)
        self.assertEqual(out["mode"], "dry_run")
        self.assertEqual((out["summary"]["day_used"], out["summary"]["day_cap"], out["summary"]["day_held"]),
                         (28, 30, 3))
        self.assertEqual(self.static, before)
        # 31 waiting: the first 2 go, the 29 held rows add nothing to the record.
        out = self.run_rows(*self.rows(60, 31))
        self.assertEqual([w["code"] for w in out["writes"]], ["XT-INV000060", "XT-INV000061"])
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 29))
        self.assertEqual((self.day()["used"], self.day()["codes"][28:]), (30, ["XT-INV000060", "XT-INV000061"]))

    # ---- the queue drains in sheet order (owner, 8 Dec 2026: "15mins should be enough time to clear") ---- #
    def test_45_ticked_at_once_make_30_today_and_the_other_15_tomorrow_in_sheet_order(self):
        out = self.run_rows(*self.rows(1, 45))
        self.assertEqual([w["code"] for w in out["writes"]], ["XT-INV%06d" % i for i in range(1, 31)])
        held = [u for u in out["updates"] if u["status"] == "HELD"]
        self.assertEqual([u["row"] for u in held], list(range(32, 47)))
        self.assertEqual({u["message"] for u in held}, {"Daily limit of 30 travellers reached; tried again from midnight."})
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 15))
        # Later runs today make nothing more.
        self.now_ms += 15 * 60 * 1000
        rows, answers = self.rows(31, 15)
        out = self.run_rows(self.made_rows(1, 30) + rows, answers)
        self.assertEqual((out["writes"], out["problems"], out["summary"]["day_held"]), ([], [], 15))
        # The next day's first run makes the 15, in sheet order.
        self.now_ms = at_sgt(2026, 11, 25, 9, 0)
        out = self.run_rows(self.made_rows(1, 30) + rows, answers)
        self.assertEqual([w["code"] for w in out["writes"]], ["XT-INV%06d" % i for i in range(31, 46)])
        self.assertEqual(out["problems"], [])
        self.assertEqual((self.day()["day"], self.day()["used"]), ("2026-11-25", 15))

    def test_a_backlog_plus_new_rows_never_passes_30_a_run_or_a_day(self):
        self.run_rows(*self.rows(1, 10))
        # 40 waiting with 10 made today: 20 go, 20 wait.
        self.now_ms += 15 * 60 * 1000
        rows, answers = self.rows(11, 40)
        out = self.run_rows(self.made_rows(1, 10) + rows, answers)
        self.assertEqual([w["code"] for w in out["writes"]], ["XT-INV%06d" % i for i in range(11, 31)])
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 20))
        self.assertEqual(self.day()["used"], 30)
        # The backlog of 20 plus 5 new the same day: nothing more today.
        self.now_ms += 15 * 60 * 1000
        rows, answers = self.rows(31, 25)
        out = self.run_rows(self.made_rows(1, 30) + rows, answers)
        self.assertEqual((out["writes"], out["problems"], out["summary"]["day_held"]), ([], [], 25))
        # The next day: 25 waiting plus 10 new; the first 30 in sheet order go, 5 wait for the day after.
        self.now_ms = at_sgt(2026, 11, 25, 9, 0)
        rows, answers = self.rows(31, 35)
        out = self.run_rows(self.made_rows(1, 30, "24 Nov 2026 10:15") + rows, answers)
        self.assertEqual([w["code"] for w in out["writes"]], ["XT-INV%06d" % i for i in range(31, 61)])
        self.assertEqual([u["row"] for u in out["updates"] if u["status"] == "HELD"], list(range(62, 67)))
        self.assertEqual(self.day()["used"], 30)

    def test_the_account_brake_drains_in_sheet_order(self):
        rows, answers = self.rows(1, 3)
        new_rows, new_answers = self.rows(100, 5, account=True)
        out = self.run_rows(rows + new_rows, answers + new_answers, ACCOUNT_CREATE_CAP=2)
        self.assertEqual(([w["row"] for w in out["writes"]], [a["code"] for a in out["accounts"]]),
                         ([2, 3, 4], ["XT-INV000100", "XT-INV000101"]))
        self.assertEqual([(u["row"], u["status"]) for u in out["updates"]], [(7, "HELD"), (8, "HELD"), (9, "HELD")])
        self.assertEqual((out["problems"], out["summary"]["accounts_held"]), ([], 3))
        # The next run makes the next two accounts.
        self.now_ms += 15 * 60 * 1000
        rows, answers = self.rows(102, 3, account=True)
        out = self.run_rows(self.made_rows(1, 3) + self.made_rows(100, 2) + rows, answers, ACCOUNT_CREATE_CAP=2)
        self.assertEqual([a["code"] for a in out["accounts"]], ["XT-INV000102", "XT-INV000103"])
        self.assertEqual((out["problems"], out["summary"]["accounts_held"]), ([], 1))

    def test_a_row_still_held_after_the_next_day_sends_one_email_a_day(self):
        # Controller, 8 Dec 2026: rows past the daily limit are normal operation (no email). One `queue_stuck` email
        # a day only when a row first held on day D is still HELD after day D+1's last run.
        rows, answers = self.rows(1, 100)
        made_on = {0: "24 Nov 2026 09:00", 30: "25 Nov 2026 09:00", 60: "26 Nov 2026 09:00"}

        def run(made, y, m, d, hh, mm):
            self.now_ms = at_sgt(y, m, d, hh, mm)
            done = [r for first, when in made_on.items() if first < made
                    for r in self.made_rows(first + 1, 30, when)]
            return self.run_rows(done + rows[made:], answers[made:])

        # Day D (24 Nov): 100 ticked at once, 30 made, 70 held; no email at any run that day.
        for hh, mm in ((9, 0), (21, 45)):
            out = run(0 if hh == 9 else 30, 2026, 11, 24, hh, mm)
            self.assertEqual(out["problems"], [])
            self.assertEqual(out["summary"]["stuck"], 0)
        self.assertEqual(sorted(self.static["xtHeld"]["since"].values()), ["2026-11-24"] * 70)
        # Day D+1: 30 more made, 40 still held; still no email.
        for hh, mm, made in ((9, 0, 30), (21, 45, 60)):
            out = run(made, 2026, 11, 25, hh, mm)
            self.assertEqual(out["problems"], [])
        self.assertEqual(len(out["updates"]), 40)
        # Day D+2, first run: the 40 rows held since D were still HELD after D+1's last run: one email.
        out = run(60, 2026, 11, 26, 9, 0)
        self.assertEqual(out["problems"], [{"code": "queue_stuck", "count": 40}])
        self.assertEqual(len(out["writes"]), 30)
        (sent,) = self.error_alert(out["problems"])
        self.assertEqual(sent["json"]["alert"]["key"], "queue_stuck")
        self.assertEqual(sent["json"]["alert"]["lines"][0], "- Rows still HELD after two days [queue_stuck] | FAIL | 40 | "
                         "More rows wait than 30 a day can clear: untick rows not needed now")
        self.assertIs(self.through_sender(sent["json"]["alert"])["valid"], True)
        # Later the same day the 10 left are still stuck: no second email that day.
        out = run(90, 2026, 11, 26, 9, 15)
        self.assertEqual(out["problems"], [{"code": "queue_stuck", "count": 10}])
        self.assertEqual(self.error_alert(out["problems"]), [])
        # D+3: still stuck at its first run, so emailed again (once); they are made, and nothing waits after.
        out = run(90, 2026, 11, 27, 9, 0)
        self.assertEqual((len(out["writes"]), out["problems"]), (10, [{"code": "queue_stuck", "count": 10}]))
        self.assertEqual(len(self.error_alert(out["problems"])), 1)
        self.assertEqual(self.static["xtHeld"], {"v": 1, "since": {}})

    def test_a_held_record_that_cannot_be_read_starts_afresh(self):
        self.static = {"xtDay": {"v": 1, "day": "2026-11-24", "used": 30, "codes": [], "alerted": []},
                       "xtHeld": {"v": 1, "since": {"XT-INV000001": "2026-11-01", "XT-INV000002": 5, "<b>": "2026-11-01"}}}
        out = self.run_rows(*self.rows(1, 3))
        self.assertEqual(out["problems"], [{"code": "queue_stuck", "count": 1}])
        self.assertEqual(self.static["xtHeld"]["since"],
                         {"XT-INV000001": "2026-11-01", "XT-INV000002": "2026-11-24", "XT-INV000003": "2026-11-24"})
        self.static["xtHeld"] = {"v": 2, "since": {"XT-INV000001": "2026-11-01"}}
        self.assertEqual(self.run_rows(*self.rows(1, 3))["problems"], [])

    def test_a_record_for_today_that_cannot_be_read_counts_as_full(self):
        for broken in ({"v": 1, "day": "2026-11-24", "used": "5", "codes": [], "alerted": []},
                       {"v": 2, "day": "2026-11-24", "used": 0, "codes": [], "alerted": []},
                       {"v": 1, "day": "2026-11-24", "used": 0, "codes": "XT-INV000001", "alerted": []}):
            self.static = {"xtDay": broken}
            out = self.run_rows(*self.rows(1, 2))
            self.assertEqual((out["writes"], out["summary"]["day_held"]), ([], 2))
            self.assertEqual(out["problems"], [{"code": "day_record_unreadable", "count": 1}])
            self.assertEqual(self.day()["used"], 1000000)
        # A full record from yesterday is not today's.
        self.static = {"xtDay": {"v": 1, "day": "2026-11-23", "used": 30, "codes": [], "alerted": ["daily_limit"]}}
        out = self.run_rows(*self.rows(1, 2))
        self.assertEqual((len(out["writes"]), out["problems"]), (2, []))
        self.assertEqual(self.day(), {"v": 1, "day": "2026-11-24", "used": 2,
                                      "codes": ["XT-INV000001", "XT-INV000002"], "alerted": []})

    # ---- the durable floor (G2 R1): the sheet's rows made today ---- #
    def made_rows(self, first, count, made="24 Nov 2026 10:00", status="DONE"):
        """Rows the workflow already made: DONE (or ADOPTED) with their code and created time in the sheet."""
        return [row(invoice="INV-%06d" % i, email="t%d@example.com" % i, status=status, code="XT-INV%06d" % i,
                    created=made) for i in range(first, first + count)]

    def test_a_record_lost_mid_day_allows_only_30_minus_the_rows_made_today(self):
        made = (self.made_rows(900, 10, "24 Nov 2026 09:15") + self.made_rows(910, 1, "24 Nov 2026 09:30", "ADOPTED")
                + self.made_rows(911, 1, serial(2026, 11, 24) + 0.4))  # a created time shown as a date-time number
        not_counted = (self.made_rows(920, 1, "23 Nov 2026 21:45")  # made yesterday
                       + [row(ready=False, invoice="INV-000921", email="t921@example.com",
                              created="24 Nov 2026 08:00")])  # the consultant's own created value, no code made
        rows, answers = self.rows(1, 25)
        base = self.check(sheet(*(made + not_counted + rows)))
        self.assertEqual(self.static, {})  # the day record is gone (n8n stopped mid-run, or a save failed)
        out = self.decide(base, answers)
        self.assertEqual([w["code"] for w in out["writes"]], ["XT-INV%06d" % i for i in range(1, 19)])
        self.assertEqual(base["made_today"], 12)
        held = [u for u in out["updates"] if u["status"] == "HELD"]
        self.assertEqual([u["row"] for u in held], list(range(34, 41)))
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 7))
        self.assertEqual((out["summary"]["day_used"], out["summary"]["day_held"]), (12, 7))
        self.assertEqual(self.day()["used"], 30)  # the record heals: 12 from the sheet and 18 written now

    def test_a_record_overwritten_by_an_overlapping_run_still_stops_at_30(self):
        # Run A writes 20 travellers. Run B started before A saved its record, so it began from no record and
        # wrote 10 more; B ended last, so its record (10) replaced A's (20). The sheet shows all 30 made today.
        self.run_rows(*self.rows(1, 20))
        self.static = {}
        self.run_rows(*self.rows(21, 10))
        self.assertEqual(self.day()["used"], 10)
        self.now_ms += 15 * 60 * 1000
        rows, answers = self.rows(31, 5)
        out = self.run_rows(self.made_rows(1, 30) + rows, answers)
        self.assertEqual(out["writes"], [])
        self.assertEqual([(u["row"], u["status"]) for u in out["updates"]], [(r, "HELD") for r in range(32, 37)])
        self.assertEqual((out["problems"], out["summary"]["day_held"]), ([], 5))
        self.assertEqual(self.day()["used"], 30)
        # A dry run shows the same: the day is full.
        out = self.run_rows(self.made_rows(1, 30) + rows, answers, DRY_RUN=True)
        self.assertEqual((out["summary"]["day_used"], out["summary"]["day_held"]), (30, 5))

    def test_a_missing_made_today_count_is_read_as_a_full_day(self):
        rows, answers = self.rows(1, 2)
        base = self.check(sheet(*rows))
        self.assertEqual(base["made_today"], 0)
        del base["made_today"]
        out = self.decide(base, answers)
        self.assertEqual((out["writes"], out["summary"]["day_held"]), ([], 2))
        self.assertEqual(out["problems"], [{"code": "day_record_unreadable", "count": 1}])

    def test_the_daily_limit_rows_reach_the_sheet_with_no_email(self):
        # Controller, 8 Dec 2026: the queue drains by itself, so a row past the daily limit is normal operation.
        self.static = {"xtDay": {"v": 1, "day": "2026-11-24", "used": 30, "codes": [], "alerted": []}}
        rows, answers = self.rows(1, 1)
        trail = self.full_run(sheet(*rows), lambda l: answers[0])
        self.assertEqual(trail["final"]["problems"], [])
        written = {d["range"]: d["values"][0][0] for d in trail["built"]["body"]["data"]}
        self.assertEqual(written["'Travellers'!O2"], "HELD")

    # ---- alerts once a day ---- #
    def error_alert(self, problems):
        return self.run_node(BUILD_ALERT, [{"problems": problems}], {})

    def test_each_problem_key_is_emailed_at_most_once_a_day(self):
        (first,) = self.error_alert([{"code": "lookup_failed", "count": 2}])
        self.assertEqual(first["json"]["alert"]["key"], "lookup_failed")
        self.assertEqual(first["json"]["alert"]["report"]["headline"],
                         "A run had a problem. Each problem is emailed at most once a day.")
        # The other 51 runs today with the same problem: no email.
        for k in range(1, 52):
            self.now_ms = at_sgt(2026, 11, 24, 9, 0) + k * 15 * 60 * 1000
            self.assertEqual(self.error_alert([{"code": "lookup_failed", "count": 2}]), [])
        # A new problem the same day is emailed alone; the old one is not repeated.
        (second,) = self.error_alert([{"code": "lookup_failed", "count": 1}, {"code": "write_failed", "count": 1}])
        self.assertEqual(second["json"]["alert"]["key"], "write_failed")
        self.assertNotIn("checked in Shopify", json.dumps(second["json"]["alert"]))
        self.assertEqual(self.day()["alerted"], ["lookup_failed", "write_failed"])
        # The next day it is emailed again.
        self.now_ms = at_sgt(2026, 11, 25, 9, 0)
        (third,) = self.error_alert([{"code": "lookup_failed", "count": 1}])
        self.assertEqual(third["json"]["alert"]["key"], "lookup_failed")

    def test_the_alert_record_keeps_the_brake_count(self):
        self.run_rows(*self.rows(1, 3))
        self.error_alert([{"code": "too_many_rows", "count": 301}])
        self.assertEqual((self.day()["used"], self.day()["alerted"]), (3, ["too_many_rows"]))

    def test_the_unexpected_alert_goes_once_a_day(self):
        alert = self.expr(self.nodes[UNEXPECTED]["parameters"]["assignments"]["assignments"][0]["value"], {})
        self.assertTrue(alert["report"]["headline"].endswith(" Sent once a day."), alert["report"]["headline"])
        self.assertIs(self.through_sender(alert)["valid"], True)
        self.assertEqual(self.run_node(ONCE, [{"alert": alert}], {}), [{"json": {"alert": alert}}])
        self.assertEqual(self.run_node(ONCE, [{"alert": alert}], {}), [])
        self.assertEqual(self.day()["alerted"], ["unexpected_error"])
        # Another key the same day still goes out; the next day the unexpected alert goes out again.
        self.assertEqual(len(self.error_alert([{"code": "write_failed", "count": 1}])), 1)
        self.now_ms = at_sgt(2026, 11, 25, 21, 45)
        self.assertEqual(len(self.run_node(ONCE, [{"alert": alert}], {})), 1)

    def test_an_alert_record_that_cannot_be_read_still_sends(self):
        self.static = {"xtDay": {"v": 1, "day": "2026-11-24", "used": 0, "codes": [], "alerted": "lookup_failed"}}
        self.assertEqual(len(self.error_alert([{"code": "lookup_failed", "count": 1}])), 1)
        alert = {"severity": "ERROR", "key": "unexpected_error", "short": "unexpected_error", "lines": ["x"]}
        self.static = {"xtDay": {"v": 9, "day": "2026-11-24"}}
        self.assertEqual(len(self.run_node(ONCE, [{"alert": alert}], {})), 1)
        # The static-data call itself fails (G2 M9, M12): both still send.
        self.static = "throw"
        (sent,) = self.error_alert([{"code": "lookup_failed", "count": 1}])
        self.assertEqual(sent["json"]["alert"]["key"], "lookup_failed")
        self.static = "throw"
        self.assertEqual(self.run_node(ONCE, [{"alert": alert}], {}), [{"json": {"alert": alert}}])

    # ---- nothing else changed ---- #
    def test_the_account_and_code_logic_is_unchanged(self):
        # #355 S1 changed Run Settings (the phone role), the layout block (also in Build Sheet Update), Check Intake Rows
        # and Check Code Writes only by the S1 pairs and the marked phone block; Decide Code Writes' pinned parts not.
        # #512 changed Check Intake Rows only by its marked 3b block and the NP pairs.
        # Change or cancel (#355, 17 Dec 2026) changed the same nodes, Decide Code Writes and Build Error Alert only by
        # its own pairs and marked blocks: undone first, they give the S1 code (and main's whole code) back.
        s1 = {SETTINGS: S1_SETTINGS_PAIRS, BUILD_SHEET: S1_LAYOUT_PAIRS}
        cc = {SETTINGS: CC_SETTINGS_PAIRS, BUILD_SHEET: CC_SHEET_PAIRS}
        for name, pinned in UNCHANGED_NODES.items():
            node = copy.deepcopy({k: v for k, v in self.nodes[name].items() if k not in ("position", "id")})
            if name == SETTINGS:
                for a in node["parameters"]["assignments"]["assignments"]:
                    if a["name"] == "SHEET_LAYOUT":
                        a["value"] = without_s1(without_cc(a["value"], cc[name]), s1[name])
            elif name in s1:
                node["parameters"]["jsCode"] = without_s1(without_cc(node["parameters"]["jsCode"], cc[name]), s1[name])
            self.assertEqual(fingerprint(node), pinned, name)
        for name, pinned in SAME_LOGIC.items():
            code = self.nodes[name]["parameters"]["jsCode"]
            if name == CHECK:
                code = without_cc(code, CC_LAYOUT_PAIRS + CC_CHECK_PAIRS, (CC_READER, CC_BLOCK))
                code = without_s1(code, NP_CHECK_PAIRS, NP_BLOCK)
                code = without_floor(without_s1(code, S1_LAYOUT_PAIRS + S1_CHECK_EXTRA_PAIRS, S1_BLOCK))
            elif name == CHECK_WRITES:
                code = without_s1(without_cc(code, CC_WRITES_PAIRS, (CC_BLOCK,)), S1_WRITES_PAIRS)
            self.assertEqual(fingerprint(worded(code, 1)), pinned, name)
        # Around the clock (#355 rows 18 and 15) changed Decide Code Writes, Build Error Alert and Unexpected Alert
        # Once A Day only by the CLOCK pairs: undone first, everything below holds as before.
        decide = without_s1(self.nodes[DECIDE]["parameters"]["jsCode"], CLOCK_DECIDE_PAIRS)
        alert = without_s1(self.nodes[BUILD_ALERT]["parameters"]["jsCode"], CLOCK_ALERT_PAIRS)
        for name, pinned in CLOCK_ONCE.items():
            self.assertEqual(fingerprint(without_s1(self.nodes[name]["parameters"]["jsCode"], [CLOCK_DAY_COMMENT])),
                             pinned, name)
        for (start, end), pinned in DECIDE_PARTS.items():
            part = decide[decide.index(start):decide.index(end)]
            self.assertEqual(fingerprint(worded(part, 1)), pinned, start)
        before = {DECIDE: without_s1(without_cc(decide, CC_DECIDE_PAIRS, (CC_BLOCK,)), ROW13_DECIDE_PAIRS),
                  BUILD_ALERT: without_s1(without_cc(alert, CC_ALERT_PAIRS), NP_ALERT_PAIRS)}
        for name, pinned in BEFORE_CC.items():
            self.assertEqual(fingerprint(before[name]), pinned, name)


class XtTravellerPhoneTests(XtBase):
    """#355 S1 (G0 no-phone, 15 Dec 2026; owner pick A): the WhatsApp phone from the intake sheet goes onto each made
    code as the admin-only metafield xb_xt.traveller_phone, so the till tool (S2) can match a traveller with no phone
    on Shopify. Customers stay untouched. Every phone here is a fake Singapore-shaped number built at run time (mobile(), member_no()), so no
    phone-shaped text sits in this public file (the personal-data guard)."""

    NS, KEY = "xb_xt", "traveller_phone"

    def phone_check(self, *rows, run=None, **columns):
        lay = layout(phone=PHONE, **columns)
        return self.check(sheet(*rows, header=PHONE_HEADERS), run or settings(SHEET_LAYOUT=lay))

    def items(self, base):
        return [item for item in base["lookups"] if item.get("kind") == "phone"]

    def checks(self, base):
        return [c for item in self.items(base) for c in item["checks"]]

    def answers(self, base, nodes, row_answer=None):
        return [phone_answer(item, nodes) if item.get("kind") == "phone" else row_answer(item)
                for item in base["lookups"]]

    def phone_writes(self, decided):
        return [w for w in decided["writes"] if w["kind"] == "phone"]

    # ---- the sheet side ---- #
    def test_the_export_layout_reads_the_whatsapp_column(self):
        self.assertEqual(EXPORT_LAYOUT["columns"]["phone"], PHONE)

    def test_the_sheet_phone_follows_the_member_sync_phone_rule(self):
        # Shared vectors with directlocal/xb_member_sync.phone_member_no (the till's MemberNo rule): the same text gives
        # the same member number, Singapore or foreign (owner INT-AUT512-002, 18 Dec 2026), and anything the rule calls
        # invalid stays invalid. A Sheets cell holding a whole number (UNFORMATTED_VALUE) reads as its digits.
        import sys
        sys.path.insert(0, str(ROOT / "directlocal"))
        import xb_member_sync
        m = mobile(1234567)
        texts = [m, m[:4] + " " + m[4:], "+65 " + m[:4] + " " + m[4:], "65" + m, "+65" + m, "(65) " + m[:4] + "-" + m[4:],
                 ".".join("65" + m), mobile(1234567, "8"), mobile(1234567, "3"), mobile(1234567, "6"), mobile(1234567, "7"),
                 "12345", "0" + m + "8", "+65" + mobile(2345678, "1"), "65" + mobile(2345678, "1"),
                 "+" + " ".join(["44", "20", "7946", "0000"]), "44" + "1234567890", "+0" + "123456789", m[:7], "abc",
                 "+65 " + m[:4] + " " + m[4:] + " ext 2", "".join(chr(0xFF10 + int(d)) for d in m), "1" * 41, "", "   ",
                 "+" + "4420794", "+" + "4" * 16, "4" * 16, "+" + m, "1" + m, m + "1", "+1 " + m[:3] + " " + m[3:],
                 # #512 rows 16 and 17: bare 9 and 15 digits, 65 + 7 digits, and a "(0)" trunk digit, with and without +
                 "4" * 15, "65" + m[:7], "+44 (0)" + m, "44 (0)" + m, "+65 (0)" + m]
        numbers = [int(m), int("65" + m), 12345, int(m) + 0.5, -int(m), True, int("44" + m), int("1" + m)]
        values = texts + numbers
        # One traveller's codes (one email): a number on two travellers' codes is not copied (#512 row 5), and these
        # vectors check the number rule only.
        rows = [one_traveller(made(i + 1, v)) for i, v in enumerate(values)]
        out = self.phone_check(*rows)
        got = {c["row"]: c["number"] for c in self.checks(out)}

        def member_rule(value):
            if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                return None, "invalid"
            if isinstance(value, (int, float)):
                return xb_member_sync.phone_member_no(str(int(value))) if value >= 0 else (None, "invalid")
            return xb_member_sync.phone_member_no(value)

        want = {i + 2: member_rule(v) for i, v in enumerate(values)}
        self.assertTrue(any(d and not SG_MEMBER_NO.fullmatch(d) for d, _ in want.values()), "foreign vectors")
        # The value written reads back, by the same rule (the till tool's reader), as the member number; it is that
        # number itself except for a foreign number of 8 digits in all, which keeps its + (#355 row 13).
        self.assertEqual({r: xb_member_sync.phone_member_no(n)[0] or "" for r, n in got.items()},
                         {r: (digits or "") for r, (digits, _) in want.items()})
        self.assertEqual(got, {r: ("+" + d if d and len(d) == 8 else (d or "")) for r, (d, _) in want.items()})
        self.assertIn("+" + m, got.values())
        self.assertEqual(out["summary"]["phone_invalid"], sum(1 for _, s in want.values() if s == "invalid"))
        self.assertEqual(out["summary"]["phone_codes"], len(values))
        self.assertEqual(got[2], member_no(1234567))
        self.assertEqual(got[len(texts) + 2], member_no(1234567), "a number cell")
        self.assertEqual(got[texts.index("+" + " ".join(["44", "20", "7946", "0000"])) + 2], "44" + "2079460000")

    def test_the_member_number_is_written_singapore_or_foreign(self):
        # Owner INT-AUT512-002 (18 Dec 2026; till tool parse_code_phone in PR 525): the metafield value is the member
        # number the member sync's rule gives: 65 + 8 digits for Singapore, the full digits with the country code for a
        # foreign number, no +, spaces or dashes. Anything the rule calls invalid is never written, and is counted.
        # #355 row 13: a foreign number of 8 digits in all keeps its + (its 8 digits alone read as Singapore).
        m = mobile(7654321)
        good = {"+65 " + m[:4] + " " + m[4:]: "65" + m, m: "65" + m, "+65-" + m[:4] + "-" + m[4:]: "65" + m,
                "65 " + m: "65" + m, mobile(7654321, "8"): member_no(7654321, "8"),
                "+" + " ".join(["44", "20", "7946", "0000"]): "44" + "2079460000", "44" + "1234567890": "44" + "1234567890",
                "+" + m: "+" + m, "1" + m: "1" + m, m + "1": m + "1"}
        bad = [m[:7], "+" + "4420794", mobile(7654321, "1"), mobile(7654321, "7"), "+65" + m[:7], "65" + m + "1",
               "+65 " + m + " ext", "call me", "0" + m, "+0" + m]
        values = list(good) + bad
        out = self.phone_check(*[one_traveller(made(i + 1, v)) for i, v in enumerate(values)])  # one email: #512 row 5
        got = {c["row"]: c["number"] for c in self.checks(out)}
        self.assertEqual(got, {i + 2: good.get(v, "") for i, v in enumerate(values)})
        for number in got.values():
            self.assertTrue(number == "" or re.fullmatch(r"[1-9][0-9]{8,14}|\+[1-9][0-9]{7}", number), number)
        self.assertEqual(out["summary"]["phone_invalid"], len(bad))
        # Through Decide Code Writes: a number the rule calls invalid is not written; a code that already
        # holds a value for that row has it removed (the sheet no longer gives a number the till can use).
        nodes = {"XT-INV%06d" % (i + 1): phone_node(i + 1) for i in range(len(values))}
        nodes["XT-INV%06d" % len(values)] = phone_node(len(values), member_no(1111111, "8"))
        decided = self.decide(out, self.answers(out, nodes))
        writes = self.phone_writes(decided)
        sets = [w for w in writes if w["op"] == "set"]
        self.assertEqual(sorted(w["variables"]["metafields"][0]["value"] for w in sets), sorted(good.values()))
        self.assertEqual([(w["op"], w["code"]) for w in writes if w["op"] != "set"],
                         [("clear", "XT-INV%06d" % len(values))])
        self.assertEqual(decided["summary"]["phone_skipped"], 0)

    def test_only_made_rows_with_a_live_code_and_a_customer_are_checked(self):
        rows = [made(1, mobile(1234567)), made(2, mobile(1234568), status="ADOPTED"), made(3, mobile(1234569), customer=""),
                made(4, mobile(1234570), ends=serial(2026, 11, 23)), made(5, mobile(1234571), status="EXPIRED_NO_ACCOUNT"),
                made(6, mobile(1234572), code="Some code"), prow(mobile(1234573), invoice="INV-000007", email="todo7@example.com"),
                made(8, mobile(1234574), code="XT-INV000009"), made(9, mobile(1234575)),
                made(10, mobile(1234576), ends=serial(2026, 11, 24))]
        out = self.phone_check(*rows)
        # Row 2 DONE, row 3 ADOPTED, row 11 ends today: checked. No customer, ended before today, not made, a code
        # cell that is not an XT code, or one code on two rows (rows 9 and 10: which phone is it?): never checked.
        self.assertEqual([(c["row"], c["code"], c["customer"]) for c in self.checks(out)],
                         [(2, "XT-INV000001", "7001"), (3, "XT-INV000002", "7002"), (11, "XT-INV000010", "7010")])
        (item,) = self.items(out)
        self.assertEqual(item["variables"], {"c1": "XT-INV000001", "c2": "XT-INV000002", "c3": "XT-INV000010"})
        query = item["query"]
        self.assertTrue(query.startswith("query XtCodePhones($c1: String!, $c2: String!, $c3: String!) { "), query)
        self.assertIn('travellerPhone: metafield(namespace: "xb_xt", key: "traveller_phone") { value compareDigest }', query)
        self.assertEqual(re.findall(r"\b(\w+): codeDiscountNodeByCode\(code: \$(\w+)\)", query),
                         [("c1", "c1"), ("c2", "c2"), ("c3", "c3")])
        self.assertNotIn("mutation", query)
        # The row lookups are the same as before; the to-do row is looked up as always.
        self.assertEqual([l["row"] for l in out["lookups"] if l.get("kind") != "phone"], [8])

    def test_phone_checks_go_in_chunks_of_25_codes(self):
        out = self.phone_check(*[made(n, "9%07d" % n) for n in range(1, 52)])
        self.assertEqual([len(item["checks"]) for item in self.items(out)], [25, 25, 1])
        self.assertEqual(self.items(out)[1]["variables"]["c1"], "XT-INV000026")

    def test_without_the_phone_role_the_requests_are_exactly_todays(self):
        rows = [made(1, mobile(1234567)), prow(mobile(1234568), invoice="INV-000002", email="todo2@example.com")]
        with_column = self.check(sheet(*rows, header=PHONE_HEADERS))
        plain = self.check(sheet(made(1, "")[:4] + made(1, "")[5:], row(invoice="INV-000002", email="todo2@example.com")))
        self.assertEqual(with_column["lookups"], plain["lookups"])
        self.assertEqual(self.items(with_column), [])
        self.assertEqual([l["row"] for l in with_column["lookups"]], [3])

    def test_the_phone_role_needs_a_read_only_place_and_the_customer_column(self):
        out = self.phone_check(made(1, mobile(1234567)), customer="")
        self.assertEqual(out["problems"], [{"code": "settings_invalid", "count": 1}], "phone without customer column")
        moved = HEADERS + [PHONE]
        out = self.check({"values": [moved]}, settings(SHEET_LAYOUT=layout(phone=PHONE)))
        self.assertEqual(out["problems"], [{"code": "sheet_layout_changed", "count": 1}],
                         "the phone is read only: it sits in the consultant's block")

    def test_the_phone_header_problem_is_emailed_once_a_day_without_a_count(self):
        (sent,) = self.run_node(BUILD_ALERT, [{"problems": [{"code": "phone_header_missing"}]}], {})
        self.assertEqual(sent["json"]["alert"]["key"], "phone_header_missing")
        self.assertEqual(self.run_node(BUILD_ALERT, [{"problems": [{"code": "phone_header_missing"}]}], {}), [])

    # ---- the Shopify side ---- #
    def test_a_new_phone_is_set_a_changed_one_updated_and_a_cleared_one_removed(self):
        # The G0 acceptance row: a coded row with a phone, one blank, one invalid, one changed since the last run.
        rows = [made(1, mobile(1234567)), made(2, ""), made(3, "12345"), made(4, mobile(2222222)), made(5, mobile(3333333)),
                made(6, ""), made(7, "12345")]
        base = self.phone_check(*rows)
        nodes = {"XT-INV000001": phone_node(1), "XT-INV000002": phone_node(2), "XT-INV000003": phone_node(3),
                 "XT-INV000004": phone_node(4, member_no(1111111, "8")), "XT-INV000005": phone_node(5, member_no(3333333)),
                 "XT-INV000006": phone_node(6, member_no(1111111, "8")), "XT-INV000007": phone_node(7, member_no(1111111, "8"))}
        out = self.decide(base, self.answers(base, nodes))
        writes = self.phone_writes(out)
        self.assertEqual([(w["row"], w["op"], w["code"]) for w in writes],
                         [(2, "set", "XT-INV000001"), (5, "set", "XT-INV000004"), (7, "clear", "XT-INV000006"),
                          (8, "clear", "XT-INV000007")])
        set1, set4, clear6, clear7 = writes
        self.assertEqual(set1["variables"], {"metafields": [{
            "ownerId": "gid://shopify/DiscountCodeNode/5001", "namespace": self.NS, "key": self.KEY,
            "type": "single_line_text_field", "value": member_no(1234567), "compareDigest": None}]})
        self.assertEqual(set4["variables"]["metafields"][0]["value"], member_no(2222222))
        self.assertEqual(set4["variables"]["metafields"][0]["compareDigest"], "fake-digest-4", "compare and set")
        self.assertEqual(clear6["variables"], {"metafields": [{"ownerId": "gid://shopify/DiscountCodeNode/5006",
                                                               "namespace": self.NS, "key": self.KEY}]})
        self.assertEqual(clear7["node_id"], "gid://shopify/DiscountCodeNode/5007", "an invalid phone counts as blank")
        for w in (set1, set4):
            self.assertTrue(w["query"].startswith("mutation XtPhoneSet($metafields: [MetafieldsSetInput!]!) "
                                                  "{ metafieldsSet(metafields: $metafields) {"), w["query"])
        for w in (clear6, clear7):
            self.assertTrue(w["query"].startswith("mutation XtPhoneClear($metafields: [MetafieldIdentifierInput!]!) "
                                                  "{ metafieldsDelete(metafields: $metafields) {"), w["query"])
        for w in writes:
            self.assertNotIn("customer", w["query"].lower(), "no customer mutation")
            self.assertTrue(w["variables"]["metafields"][0]["ownerId"].startswith("gid://shopify/DiscountCodeNode/"))
        self.assertEqual(out["updates"], [], "the rows and their Message stay as they are")
        self.assertEqual(out["problems"], [])
        self.assertEqual({k: out["summary"][k] for k in ("phone_sets", "phone_clears", "phone_held", "phone_skipped")},
                         {"phone_sets": 2, "phone_clears": 2, "phone_held": 0, "phone_skipped": 0})
        self.assertEqual(self.static.get("xtDay", {}).get("used", 0), 0, "phone writes are not travellers of the day")

    def test_a_code_that_is_not_the_rows_is_never_written(self):
        rows = [made(1, mobile(1234567)), made(2, mobile(1234568)), made(3, mobile(1234569)), made(4, mobile(1234570)), made(5, mobile(1234571))]
        base = self.phone_check(*rows)
        nodes = {"XT-INV000001": phone_node(1, owners=(9999,)),  # locked to another customer
                 "XT-INV000002": None,  # gone from Shopify
                 "XT-INV000003": phone_node(3, typename="DiscountCodeApp"),
                 "XT-INV000004": phone_node(4, ends="2026-11-23T15:59:59Z"),  # ended
                 "XT-INV000005": phone_node(5, owners=(7005, 7006))}  # two customers
        out = self.decide(base, self.answers(base, nodes))
        self.assertEqual(self.phone_writes(out), [])
        self.assertEqual(out["summary"]["phone_skipped"], 5)
        self.assertEqual((out["updates"], out["problems"]), ([], []))

    def test_at_most_30_phone_writes_a_run_and_the_rest_next_run_without_an_email(self):
        rows = [made(n, "9%07d" % n) for n in range(1, 32)]
        base = self.phone_check(*rows)
        nodes = {"XT-INV%06d" % n: phone_node(n) for n in range(1, 32)}
        out = self.decide(base, self.answers(base, nodes))
        self.assertEqual([w["row"] for w in self.phone_writes(out)], list(range(2, 32)))
        self.assertEqual((out["summary"]["phone_held"], out["problems"], out["updates"]), (1, [], []))
        for n in range(1, 31):
            nodes["XT-INV%06d" % n] = phone_node(n, "659%07d" % n)
        out = self.decide(base, self.answers(base, nodes))
        self.assertEqual([(w["row"], w["variables"]["metafields"][0]["value"]) for w in self.phone_writes(out)],
                         [(32, member_no(31))])

    def test_phone_writes_do_not_use_the_code_brakes(self):
        # 30 travellers' code writes and 5 phone writes in one run: all go; the day record counts only travellers.
        todo = [prow(mobile(n), invoice="INV-%06d" % n, email="t%d@example.com" % n) for n in range(100, 130)]  # #512: own mobile
        rows = todo + [made(n, "9%07d" % n) for n in range(1, 6)]
        base = self.phone_check(*rows)
        nodes = {"XT-INV%06d" % n: phone_node(n) for n in range(1, 6)}
        out = self.decide(base, self.answers(base, nodes, lambda l: answer(customer(8000 + l["row"], l["email"]))))
        kinds = [w["kind"] for w in out["writes"]]
        self.assertEqual((kinds.count("create"), kinds.count("phone")), (30, 5))
        self.assertEqual(out["problems"], [])
        self.assertEqual(self.static["xtDay"]["used"], 30)

    def test_a_failed_phone_read_is_one_problem_and_the_rows_still_go(self):
        rows = [prow(mobile(100), invoice="INV-000100", email="t100@example.com"), made(1, mobile(1234567)), made(2, mobile(1234568))]
        base = self.phone_check(*rows)
        for bad in ({"error": "500"}, {"errors": [{"message": "x"}]}, {"data": None},
                    {"errors": [{"message": "x", "extensions": {"code": "THROTTLED"}}]}):
            answers = [bad if l.get("kind") == "phone" else answer(customer(7100, "t100@example.com"))
                       for l in base["lookups"]]
            out = self.decide(base, answers)
            self.assertEqual([w["kind"] for w in out["writes"]], ["create"], bad)
            self.assertEqual(out["problems"], [{"code": "phone_failed", "count": 2}], bad)
        out = self.decide(base, [answer(customer(7100, "t100@example.com"))])  # one answer short
        self.assertEqual([u["status"] for u in out["updates"]], ["ERROR"])
        self.assertEqual(out["problems"], [{"code": "lookup_failed", "count": 1}, {"code": "phone_failed", "count": 2}])
        self.assertEqual(out["writes"], [])

    def test_dry_run_plans_the_phone_writes_and_writes_nothing(self):
        lay = layout(phone=PHONE)
        base = self.phone_check(made(1, mobile(1234567)), made(2, ""), run=settings(DRY_RUN=True, SHEET_LAYOUT=lay))
        self.assertEqual((base["mode"], len(self.items(base))), ("lookup", 1))
        nodes = {"XT-INV000001": phone_node(1), "XT-INV000002": phone_node(2, member_no(1111111, "8"))}
        out = self.decide(base, self.answers(base, nodes))
        self.assertEqual((out["mode"], out["writes"]), ("dry_run", []))
        self.assertEqual([(p["row"], p["status"], p["code"]) for p in out["plan"]],
                         [(2, "would SET traveller phone", "XT-INV000001"), (3, "would CLEAR traveller phone", "XT-INV000002")])
        self.assertNotIn("659", json.dumps(out["plan"]) + json.dumps(out["summary"]), "no phone in the plan")
        self.assertNotIn("658", json.dumps(out["plan"]) + json.dumps(out["summary"]))

    def test_confirmed_phone_writes_touch_no_row_and_unconfirmed_ones_are_one_problem(self):
        rows = [prow(mobile(100), invoice="INV-000100", email="t100@example.com"), made(1, mobile(1234567)), made(2, "")]
        base = self.phone_check(*rows)
        nodes = {"XT-INV000001": phone_node(1), "XT-INV000002": phone_node(2, member_no(1111111, "8"))}
        decided = self.decide(base, self.answers(base, nodes, lambda l: answer(customer(7100, "t100@example.com"))))
        create, set1, clear2 = decided["writes"]
        out = self.check_writes(decided, [create_ok(create), phone_ok(set1), phone_ok(clear2)])
        self.assertEqual([(u["row"], u["status"]) for u in out["updates"]], [(2, "DONE")])
        self.assertEqual(out["problems"], [])
        gone = phone_ok(clear2)
        gone["data"]["metafieldsDelete"]["deletedMetafields"] = [None]  # already removed: still gone
        self.assertEqual(self.check_writes(decided, [create_ok(create), phone_ok(set1), gone])["problems"], [])
        bad_sets = [{"error": "422"}, {"errors": [{"message": "x"}]}, {"data": None},
                    {"data": {"metafieldsSet": {"metafields": [], "userErrors": [
                        {"field": ["metafields", "0", "compareDigest"], "code": "STALE_OBJECT", "message": "x"}]}}},
                    {"data": {"metafieldsSet": {"metafields": [], "userErrors": []}}}]
        for change in ({"value": member_no(9999999)}, {"key": "other"}, {"namespace": "custom"}):
            good = phone_ok(set1)
            good["data"]["metafieldsSet"]["metafields"][0].update(change)
            bad_sets.append(good)
        for bad in bad_sets:
            out = self.check_writes(decided, [create_ok(create), bad, phone_ok(clear2)])
            self.assertEqual([(u["row"], u["status"]) for u in out["updates"]], [(2, "DONE")], bad)
            self.assertEqual(out["problems"], [{"code": "phone_failed", "count": 1}], bad)
        bad_clear = phone_ok(clear2)
        bad_clear["data"]["metafieldsDelete"]["userErrors"] = [{"field": ["metafields"], "message": "x"}]
        out = self.check_writes(decided, [create_ok(create), phone_ok(set1), bad_clear])
        self.assertEqual(out["problems"], [{"code": "phone_failed", "count": 1}])
        out = self.check_writes(decided, [create_ok(create)])
        self.assertEqual(out["problems"], [{"code": "write_failed", "count": 1}, {"code": "phone_failed", "count": 2}],
                         "a short answer fails every write")

    def test_end_to_end_a_new_code_and_a_phone_in_one_run(self):
        rows = [prow(mobile(8888888), invoice="INV-000100", email="t100@example.com"), made(1, mobile(1234567))]
        value = sheet(*rows, header=PHONE_HEADERS)
        run = settings(SHEET_LAYOUT=layout(phone=PHONE))

        def shopify(l):
            return phone_answer(l, {"XT-INV000001": phone_node(1)}) if l.get("kind") == "phone" \
                else answer(customer(7100, "t100@example.com"))
        trail = self.full_run(value, shopify, run=run)
        self.assertEqual([(w["kind"], w["row"]) for w in trail["decide"]["writes"]], [("create", 2), ("phone", 3)])
        self.assertEqual(trail["written"]["summary"], {"writes": 1, "done": 1, "failed": 0, "phone_writes": 1,
                                                       "phone_failed": 0, "ends_writes": 0, "ends_failed": 0})
        cells = {d["range"]: d["values"][0][0] for d in trail["built"]["body"]["data"]}
        self.assertTrue(all(r.endswith("2") for r in cells), "only the new code's row is written: " + str(sorted(cells)))
        self.assertEqual(trail["final"]["problems"], [])
        # The new code gets its phone at the next run, once the sheet shows it DONE.
        made_now = prow(mobile(8888888), "7100", invoice="INV-000100", email="t100@example.com", status="DONE",
                        code="XT-INV000100", ends=serial(2027, 11, 3), created="24 Nov 2026 10:00")
        nxt = self.phone_check(made_now, made(1, mobile(1234567)))
        self.assertEqual([(c["row"], c["code"], c["number"]) for c in self.checks(nxt)],
                         [(2, "XT-INV000100", member_no(8888888)), (3, "XT-INV000001", member_no(1234567))])

    def test_a_read_and_a_write_failure_in_one_run_are_one_phone_failed_problem(self):
        # G2 L2: Decide Code Writes raises phone_failed for a failed read, Check Code Writes for a failed write in
        # the same run; they are one entry with the counts added, so the email lists it once under its own subject.
        more = self.phone_check(*[made(n, mobile(1234560 + n)) for n in range(1, 32)])
        self.assertEqual(len(self.items(more)), 2)
        nodes = {c["code"]: phone_node(c["row"] - 1) for c in self.checks(more)}
        answers = [phone_answer(more["lookups"][0], nodes), {"error": "500"}]
        decided = self.decide(more, answers)
        self.assertEqual(decided["problems"], [{"code": "phone_failed", "count": 6}])
        writes = self.phone_writes(decided)
        results = [phone_ok(w) for w in writes]
        results[0] = {"error": "422"}
        out = self.check_writes(decided, results)
        self.assertEqual(out["problems"], [{"code": "phone_failed", "count": 7}])
        self.assertEqual(decided["problems"], [{"code": "phone_failed", "count": 6}], "the earlier entry is not changed")
        (sent,) = self.run_node(BUILD_ALERT, [out], {})
        self.assertEqual(sent["json"]["alert"]["key"], "phone_failed", "one problem, not 'several run problems'")

    def test_a_phone_failure_emails_once_a_day(self):
        (sent,) = self.run_node(BUILD_ALERT, [{"problems": [{"code": "phone_failed", "count": 2}]}], {})
        self.assertEqual(sent["json"]["alert"]["key"], "phone_failed")
        self.assertEqual(self.run_node(BUILD_ALERT, [{"problems": [{"code": "phone_failed", "count": 1}]}], {}), [])


# #512 (owner, INT-AUT355-003 and INT-AUT512-001, 17 Dec 2026): no new code without the traveller's own mobile number.
# Owner INT-AUT512-002 (18 Dec 2026): a foreign mobile counts the same as a Singapore one.
NP_ABSENT = "Add this traveller's own mobile number in Phone (WhatsApp)."
NP_INVALID = ("Phone (WhatsApp) is not a valid mobile number. Add this traveller's own, with the country code if it is "
              "not a Singapore number.")
FOREIGN = "+" + " ".join(["44", "20", "7946", "0000"])  # a UK drama-range number, built at run time
FOREIGN_NO = "44" + "2079460000"
NP_SHARED = "Same mobile as row %d. Each traveller needs their own mobile number."
NP_COLUMN = "The Phone (WhatsApp) column is missing or doubled. Tell XB."
# The How to use tab's NEEDS_PHONE row, word for word (runbook step X16; #512 row 14).
HOW_TO_USE_NP_MEANING = ('"No code yet: the traveller\'s own mobile number is missing, is not a valid mobile number, or is '
                         'already on another traveller\'s row. The Message says which."')
HOW_TO_USE_NP_WHO = ('"Consultant types the traveller\'s own mobile in Phone (WhatsApp), as WhatsApp shows it: for a foreign '
                     'number, + and the country code first (for example +44). Never the lead\'s number on another '
                     'traveller\'s row. The code follows within about 15 minutes. If the Message says Tell XB, tell XB."')


class XtNeedsPhoneTests(XtBase):
    """#512: the shop tills find a traveller only by mobile number, so a ticked row with no valid mobile of its
    own (Singapore or foreign, owner INT-AUT512-002) gets no Shopify lookup, account or code: it waits as NEEDS_PHONE (not final, checked again every run) until the
    consultant types the traveller's own mobile. Owner Q1 A: a number already on another traveller's row (another email)
    makes the later row NEEDS_PHONE. Q2 A: a missing or doubled phone header holds every new code and emails
    phone_header_missing. Q3 A: codes already made are not touched. The phone role '' switches the rule off. Every phone
    here is built at run time (mobile(), member_no()), every email is example.com."""

    def run_of(self, **kw):
        return settings(SHEET_LAYOUT=layout(phone=PHONE), **kw)

    def todo(self, n, phone, **kw):
        """A row ticked Ready and still to do: invoice INV-000<100+n>, its own email t<n>@example.com."""
        kw.setdefault("email", "t%d@example.com" % n)
        return prow(phone, invoice="INV-%06d" % (100 + n), **kw)

    def gate(self, *rows, run=None, header=PHONE_HEADERS):
        return self.check(sheet(*rows, header=header), run or self.run_of())

    def row_lookups(self, out):
        return [l for l in out["lookups"] if l.get("kind") != "phone"]

    def statuses(self, out):
        return {d["row"]: (d["status"], d["message"]) for d in out["decided"]}

    def shopify(self, l):
        return phone_answer(l, {}) if l.get("kind") == "phone" else answer(customer(7000 + l["row"], l["email"]))

    def cells(self, trail):
        return [(d["range"], d["values"][0][0]) for d in trail["built"]["body"]["data"]]

    # T1
    def test_a_ticked_row_without_a_phone_waits_as_needs_phone_with_no_shopify_call(self):
        out = self.gate(self.todo(1, ""), self.todo(2, mobile(2)))
        self.assertEqual(self.statuses(out), {2: ("NEEDS_PHONE", NP_ABSENT)})
        self.assertEqual([l["row"] for l in self.row_lookups(out)], [3], "no lookup for the row without a phone")
        self.assertEqual(out["problems"], [], "a row problem, never an email")
        # Through the real path: the sheet gets the status, message and checked time only; Shopify is never asked.
        trail = self.full_run(sheet(self.todo(1, "  "), header=PHONE_HEADERS), lambda l: self.fail("no Shopify call"),
                              run=self.run_of())
        self.assertNotIn("decide", trail)
        self.assertEqual([v for _, v in self.cells(trail)], ["NEEDS_PHONE", NP_ABSENT])
        self.assertEqual(trail["final"]["problems"], [])
        # A dry run plans it and writes nothing.
        dry = self.gate(self.todo(1, ""), run=self.run_of(DRY_RUN=True))
        self.assertEqual((dry["mode"], dry["updates"], dry["plan"]),
                         ("dry_run", [], [{"row": 2, "status": "NEEDS_PHONE", "message": NP_ABSENT}]))

    # T2
    def test_a_phone_that_is_not_a_valid_mobile_waits_as_needs_phone(self):
        # Invalid by the member sync's rule: a foreign number of 7 digits, a wrong length or first digit, text.
        m = mobile(1234567)
        bad = ["+" + "4420794", m[:7], "65" + mobile(1234567, "1"), mobile(1234567, "7"), "0" + m, "+0" + m,
               "65" + m + "1", "call me", 12345, int(m) + 0.5, True]
        out = self.gate(*[self.todo(i, v) for i, v in enumerate(bad)])
        self.assertEqual(self.statuses(out), {i + 2: ("NEEDS_PHONE", NP_INVALID) for i in range(len(bad))})
        self.assertEqual(self.row_lookups(out), [])

    # T3
    def test_every_valid_form_gets_its_code_as_today(self):
        forms = [mobile(1), mobile(2)[:4] + " " + mobile(2)[4:], "+65 " + mobile(3)[:4] + " " + mobile(3)[4:],
                 "65" + mobile(4), "+65" + mobile(5, "8"), "(65) " + mobile(6, "6")[:4] + "-" + mobile(6, "6")[4:],
                 int(mobile(7)), int("65" + mobile(8, "3")), FOREIGN, "44" + mobile(9), "+1 " + mobile(10)]
        rows = [self.todo(i, v) for i, v in enumerate(forms)] + [self.todo(50, "")]
        trail = self.full_run(sheet(*rows, header=PHONE_HEADERS), self.shopify, run=self.run_of())
        self.assertEqual([l["row"] for l in self.row_lookups(trail["check"])], list(range(2, 2 + len(forms))))
        done = {u["row"]: u["status"] for u in trail["written"]["updates"]}
        self.assertEqual(done, {**{r: "DONE" for r in range(2, 2 + len(forms))}, 2 + len(forms): "NEEDS_PHONE"})
        self.assertEqual(self.statuses(trail["check"]), {2 + len(forms): ("NEEDS_PHONE", NP_ABSENT)})
        self.assertEqual(trail["final"]["problems"], [])

    # T4
    def test_once_the_mobile_is_typed_in_the_next_run_makes_the_code_and_the_run_after_copies_the_phone(self):
        first = self.full_run(sheet(self.todo(1, ""), header=PHONE_HEADERS), self.shopify, run=self.run_of())
        self.assertEqual([v for _, v in self.cells(first)], ["NEEDS_PHONE", NP_ABSENT])
        # The consultant types the traveller's own mobile; the row still shows NEEDS_PHONE from the first run.
        second = self.full_run(sheet(self.todo(1, mobile(1), status="NEEDS_PHONE"), header=PHONE_HEADERS), self.shopify,
                               run=self.run_of())
        (write,) = second["decide"]["writes"]
        self.assertEqual((write["kind"], write["code"], write["customer"]), ("create", "XT-INV000101", "7002"))
        self.assertEqual([(u["row"], u["status"]) for u in second["written"]["updates"]], [(2, "DONE")])
        # The run after: the made code gets the traveller's phone (#355 S1, unchanged).
        made_now = prow(mobile(1), "7002", invoice="INV-000101", email="t1@example.com", status="DONE",
                        code="XT-INV000101", ends=serial(2027, 11, 3), created="24 Nov 2026 10:00")
        third = self.gate(made_now)
        self.assertEqual(self.statuses(third), {})
        self.assertEqual([(c["row"], c["code"], c["number"]) for item in third["lookups"] for c in item["checks"]],
                         [(2, "XT-INV000101", member_no(1))])

    # T5
    def test_made_codes_without_a_phone_are_not_touched(self):
        # Owner Q3 A: DONE and ADOPTED rows with no phone keep their status and message; only the S1 phone step reads
        # their code (and clears a stored phone). A ticked row still to do in the same sheet waits.
        rows = [made(1, ""), made(2, "", status="ADOPTED"), made(3, "12345"), self.todo(4, "")]
        out = self.gate(*rows)
        self.assertEqual(self.statuses(out), {5: ("NEEDS_PHONE", NP_ABSENT)})
        self.assertEqual([(c["row"], c["number"]) for item in out["lookups"] for c in item.get("checks", [])],
                         [(2, ""), (3, ""), (4, "")])
        self.assertEqual(self.row_lookups(out), [])
        nodes = {"XT-INV000001": phone_node(1, member_no(1111111, "8")), "XT-INV000002": phone_node(2),
                 "XT-INV000003": phone_node(3)}
        decided = self.decide(out, [phone_answer(item, nodes) for item in out["lookups"]])
        self.assertEqual([(w["kind"], w["op"], w["code"]) for w in decided["writes"]], [("phone", "clear", "XT-INV000001")])
        self.assertEqual([(u["row"], u["status"]) for u in decided["updates"]], [(5, "NEEDS_PHONE")])

    # T6
    def test_a_row_past_its_end_date_is_not_held_for_a_phone(self):
        expired = self.todo(1, "", deposit=serial(2025, 1, 2), departure=serial(2025, 3, 1))
        out = self.gate(expired, self.todo(2, ""))
        (l,) = self.row_lookups(out)
        self.assertEqual((l["row"], l["expired"], l["variables"]["withCustomer"]), (2, True, False))
        self.assertEqual(self.statuses(out), {3: ("NEEDS_PHONE", NP_ABSENT)})
        decided = self.decide(out, [answer(None, None)])
        self.assertEqual(sorted((u["row"], u["status"]) for u in decided["updates"]),
                         [(2, "EXPIRED_NO_ACCOUNT"), (3, "NEEDS_PHONE")])
        self.assertEqual(decided["writes"], [])

    # T7
    def test_no_email_and_no_phone_asks_for_both_in_one_status(self):
        out = self.gate(self.todo(1, "", email=""), self.todo(2, mobile(2), email=""),
                        self.todo(3, "", email="", deposit=serial(2025, 1, 2), departure=serial(2025, 3, 1)))
        self.assertEqual(self.statuses(out), {
            2: ("NEEDS_EMAIL", "Add this traveller's own email. " + NP_ABSENT),
            3: ("NEEDS_EMAIL", "Add this traveller's own email."),
            4: ("NEEDS_EMAIL", "Add this traveller's own email.")})
        off = self.gate(self.todo(1, "", email=""), run=settings(SHEET_LAYOUT=layout(phone="")))
        self.assertEqual(self.statuses(off), {2: ("NEEDS_EMAIL", "Add this traveller's own email.")})

    # T8
    def test_rows_waiting_for_a_phone_use_no_brake_count_or_email(self):
        rows = [self.todo(i, "") for i in range(35)] + [self.todo(40, mobile(40)), self.todo(41, mobile(41))]
        trail = self.full_run(sheet(*rows, header=PHONE_HEADERS), self.shopify, run=self.run_of())
        self.assertEqual([l["row"] for l in self.row_lookups(trail["check"])], [37, 38])
        statuses = {u["row"]: u["status"] for u in trail["written"]["updates"]}
        self.assertEqual(statuses, {**{r: "NEEDS_PHONE" for r in range(2, 37)}, 37: "DONE", 38: "DONE"})
        waiting = [u for u in trail["decide"]["updates"] if u["status"] == "NEEDS_PHONE"]
        self.assertEqual(len(waiting), 35)
        self.assertNotIn("HELD", json.dumps(trail["decide"]["updates"]))
        self.assertEqual(self.static["xtDay"]["used"], 2, "only the two codes count toward the 30 a day")
        self.assertEqual(self.static.get("xtHeld", {}).get("since", {}), {})
        self.assertEqual(trail["final"]["problems"], [])
        # More than 300 rows waiting for a phone is not the 300-lookup brake.
        many = self.gate(*[self.todo(i, "") for i in range(301)])
        self.assertEqual((many["problems"], self.row_lookups(many)), ([], []))
        self.assertEqual({d["status"] for d in many["decided"]}, {"NEEDS_PHONE"})

    # T9
    def test_a_mobile_already_on_another_travellers_row_waits_as_needs_phone(self):
        # Owner Q1 A: the lead's number pasted on a participant's row makes the till tool match nobody on it.
        lead = mobile(1)
        out = self.gate(self.todo(1, lead), self.todo(2, lead), self.todo(3, "+65 " + lead[:4] + " " + lead[4:]))
        self.assertEqual(self.statuses(out), {3: ("NEEDS_PHONE", NP_SHARED % 2), 4: ("NEEDS_PHONE", NP_SHARED % 2)})
        self.assertEqual([l["row"] for l in self.row_lookups(out)], [2], "the lead's own row goes")
        # An earlier row not ticked yet still holds the number (the lead is often ticked last).
        out = self.gate(self.todo(1, lead, ready=False), self.todo(2, lead))
        self.assertEqual(self.statuses(out), {3: ("NEEDS_PHONE", NP_SHARED % 2)})
        # A made code holding the number, wherever its row is, holds the new row.
        out = self.gate(self.todo(2, mobile(5)), made(1, mobile(5)))
        self.assertEqual(self.statuses(out), {2: ("NEEDS_PHONE", NP_SHARED % 3)})
        # The same person on two trips (same email) keeps the same number.
        out = self.gate(self.todo(1, lead), self.todo(2, lead, email="t1@example.com", trip="Other Trip"))
        self.assertEqual(self.statuses(out), {})
        self.assertEqual([l["row"] for l in self.row_lookups(out)], [2, 3])

    # T10
    def test_a_missing_renamed_or_doubled_phone_header_holds_every_new_code_and_emails(self):
        # Owner Q2 A (supersedes the G2 L5 ruling of 15 Dec 2026): without exactly one phone header nothing proves a
        # traveller has a mobile, so new codes stop until the header is back; made codes and expired rows are as before.
        expired = self.todo(3, "", deposit=serial(2025, 1, 2), departure=serial(2025, 3, 1))
        rows = [made(1, mobile(1)), self.todo(2, mobile(2)), expired]
        renamed = PHONE_HEADERS[:4] + ["WhatsApp no."] + PHONE_HEADERS[5:]
        doubled = PHONE_HEADERS[:4] + [PHONE, PHONE] + PHONE_HEADERS[5:]
        cases = {"missing": sheet(*[r[:4] + r[5:] for r in rows]),
                 "renamed": sheet(*rows, header=renamed),
                 "doubled": sheet(*[r[:5] + [r[4]] + r[5:] for r in rows], header=doubled)}
        for case, values in cases.items():
            with self.subTest(case=case):
                out = self.check(values, self.run_of())
                self.assertEqual(self.statuses(out), {3: ("NEEDS_PHONE", NP_COLUMN)})
                self.assertEqual([(l["row"], l["expired"]) for l in out["lookups"]], [(4, True)], "no phone read")
                self.assertEqual(out["problems"], [{"code": "phone_header_missing"}])
                self.assertEqual(out["summary"]["phone_header_missing"], 1)
                decided = self.decide(out, [answer(None, None)])
                self.assertEqual(decided["writes"], [])
                self.assertEqual(decided["problems"], [{"code": "phone_header_missing"}])
        dry = self.check(cases["renamed"], self.run_of(DRY_RUN=True))
        self.assertEqual((dry["problems"], dry["summary"]["phone_header_missing"]), ([], 1))
        self.assertIn({"row": 3, "status": "NEEDS_PHONE", "message": NP_COLUMN}, dry["plan"])
        # A run with nothing to look up still emails it, and the email says new codes wait.
        out = self.check(sheet(made(1, "")[:4] + made(1, "")[5:]), self.run_of())
        self.assertEqual((out["mode"], out["problems"]), ("no_change", [{"code": "phone_header_missing"}]))
        report, table = self.assert_table_alert(self.alert([{"code": "phone_header_missing"}]),
                                                "XT trip codes: traveller phone column not found")
        self.assertEqual(table[0]["cells"][3],
                         "No new codes: ticked rows wait as NEEDS_PHONE until the sheet's phone header is back")

    # T11
    def test_the_phone_role_off_makes_codes_as_before(self):
        rows = [self.todo(1, ""), self.todo(2, "12345"), self.todo(3, mobile(9)), self.todo(4, mobile(9))]
        on = self.gate(*rows)
        self.assertEqual(set(self.statuses(on)), {2, 3, 5})
        trail = self.full_run(sheet(*rows, header=PHONE_HEADERS), self.shopify,
                              run=settings(SHEET_LAYOUT=layout(phone="")))
        self.assertEqual(trail["check"]["decided"], [])
        self.assertEqual({u["row"]: u["status"] for u in trail["written"]["updates"]},
                         {2: "DONE", 3: "DONE", 4: "DONE", 5: "DONE"})

    # T12
    def test_the_runbook_notes_and_readmes_describe_needs_phone(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        (status_row,) = [line for line in runbook.splitlines() if line.startswith("| `NEEDS_PHONE` |")]
        for text in ("own", "Consultant"):
            self.assertIn(text, status_row)
        for text in ("OK XT SHEET NEEDS PHONE", "OK XT CODES NEEDS PHONE", "| X14 |", "| X15 |", "After X11",
                     "first empty cell below the status list", "INT-AUT512-001", "live since 16 Dec 2026"):
            self.assertIn(text, runbook)
        self.assertNotIn("reaches the live workflow only by step X10", runbook)
        self.assertNotIn("Lists!A12", runbook)  # X11 (change or cancel) adds CANCELLED to the Lists tab first
        self.assertNotIn("only this step is skipped", runbook)
        self.assertIn("NEEDS_PHONE", self.nodes["Read Stage"]["parameters"]["content"])
        self.assertIn("NEEDS_PHONE", self.nodes["Start Here"]["parameters"]["content"])
        self.assertNotIn("codes are made as usual", self.nodes["Start Here"]["parameters"]["content"])
        root = ROOT_README.read_text(encoding="utf-8")
        (xt_row,) = [line for line in root.splitlines() if line.startswith("| XT trip discount codes")]
        self.assertNotIn("Built, not live yet (no-phone slice S1", xt_row)
        self.assertIn("NEEDS_PHONE", xt_row)
        self.assertIn("NEEDS_PHONE", README.read_text(encoding="utf-8"))


# ---- change or cancel (#355, owner decision INT-AUT355-001, 16 Dec 2026) ---- #
# The consultant edits the departure (or deposit) date and the code's end date follows; he picks "Cancelled" in the
# new `Trip status` column and the code is ended; he clears it and the code comes back. A cancelled code on the sheet
# is marked "CANCELLED <code>" with status CANCELLED, so nobody copies and sends it. Codes keep 3 uses: only `endsAt`
# is ever written. More than 20 end-date changes in one run writes none of them.
TRIP_STATUS = "Trip status"
TRIP_AT = HEADERS.index("Departure date") + 1  # in the consultant's block, right after Departure date
TRIP_HEADERS = HEADERS[:TRIP_AT] + [TRIP_STATUS] + HEADERS[TRIP_AT:]
MESSAGE_AT = HEADERS.index("Message")
TODAY = serial(2026, 11, 24)  # NOW_MS is 24 Nov 2026 10:00 SGT
RULE_END = serial(2027, 11, 3)  # max(deposit 3 Nov 2026 + 12 months, departure 1 May 2027): the default rows' rule
RULE_ISO = "2027-11-03T15:59:59.000Z"
NOW_ISO = "2026-11-24T02:00:00.000Z"
NOTE_UNKNOWN = "Trip status not recognised: leave it blank or pick Cancelled."
NOTE_DATES = "Code end date not changed: check the deposit and departure dates."
NOTE_NOT_FOUND = "Code not found as expected in Shopify; its end date was not changed. Tell XB."
NOTE_UNCHECKED = ("Trip cancelled, but this row's code or customer ID is not as the automation wrote it, so the code "
                  "was not ended. Tell XB.")
NOTE_HELD = "Held: too many code changes in one run; nothing changed. Tell XB."
NOTE_FAILED = "Shopify did not confirm the end date change; tried again at the next run."
NOTE_NO_CODE = "Trip cancelled: no code made."
NOTE_OUTSIDE = ("Code end date was changed outside the automation (for example closed after 3 uses), so it was not "
                "changed. Tell XB if the trip dates need it.")
TILL_CLOSED = "2026-11-23T05:12:00Z"  # the XT till status tool closed the code at 3 uses: its end is the close time
CHECK_TRIP = "Check: Trip status (leave it blank or pick Cancelled)."


def ended_note(stamp):
    return "Trip cancelled: code ended %s. Do not send it." % stamp


def letter_of(index):
    out, n = "", index + 1
    while n > 0:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def trow(trip="", customer="", message="", **kw):
    """One fake row for TRIP_HEADERS: `row()` with the Trip status cell, the customer ID and the Message set."""
    cells = row(**kw)
    cells += [""] * (len(HEADERS) - len(cells))
    cells[CUSTOMER_AT] = customer
    cells[MESSAGE_AT] = message
    cells.insert(TRIP_AT, trip)
    while cells and cells[-1] == "":
        cells.pop()
    return cells


def tmade(n, trip="", status="DONE", code=None, ends=None, customer=None, message="", **kw):
    """A row made by an earlier run (invoice INV-<n>, customer 7000 + n, end date the rule's), with its Trip status."""
    return trow(trip, str(7000 + n) if customer is None else customer, message, invoice="INV-%06d" % n,
                email="made%d@example.com" % n, status=status, code=code or "XT-INV%06d" % n,
                created="20 Nov 2026 10:00", ends=RULE_END if ends is None else ends, **kw)


def tcancelled(n, trip="Cancelled", ends=TODAY, message=None, **kw):
    """A row whose code an earlier run ended: status CANCELLED and the code cell marked."""
    return tmade(n, trip, status="CANCELLED", code="CANCELLED XT-INV%06d" % n, ends=ends,
                 message=ended_note("24 Nov 2026 10:00") if message is None else message, **kw)


def trip_node(n, ends="2027-11-03T15:59:59Z", owners=None, typename="DiscountCodeBasic"):
    """A made code as the trip check reads it: id, end date and the customers it is locked to."""
    return code_node(n, owners=(7000 + n,) if owners is None else owners, uses=1, limit=3, ends=ends, typename=typename)


def trip_answer(item, nodes):
    return {"data": {"c%d" % (k + 1): nodes.get(c["code"]) for k, c in enumerate(item["checks"])}}


class XtTripChangeCancelTests(XtBase):
    def run_check(self, *rows, run=None, dry=False, **columns):
        lay = layout(trip_status=TRIP_STATUS, **columns)
        return self.check(sheet(*rows, header=TRIP_HEADERS), run or settings(SHEET_LAYOUT=lay, DRY_RUN=dry))

    @staticmethod
    def items(base):
        return [item for item in base["lookups"] if item.get("kind") == "trip"]

    def checks(self, base):
        return [c for item in self.items(base) for c in item["checks"]]

    def answers(self, base, nodes, row_answer=None):
        return [trip_answer(item, nodes) if item.get("kind") == "trip" else row_answer(item) for item in base["lookups"]]

    def decide_trip(self, base, nodes, row_answer=None):
        return self.decide(base, self.answers(base, nodes, row_answer))

    @staticmethod
    def ends_writes(decided):
        return [w for w in decided["writes"] if w["kind"] == "ends"]

    @staticmethod
    def of_row(out, number):
        return [u for u in out["updates"] if u["row"] == number]

    def cells(self, upstream, sheet_rows):
        built = self.build_sheet(upstream, sheet(*sheet_rows, header=TRIP_HEADERS),
                                 settings(SHEET_LAYOUT=layout(trip_status=TRIP_STATUS)))
        return {d["range"].split("!")[1]: d["values"][0][0] for d in built["body"]["data"]}

    @staticmethod
    def cell(name, number):
        return letter_of(TRIP_HEADERS.index(name)) + str(number)

    # ---- the sheet side ---- #
    def test_the_export_layout_reads_the_trip_status_column(self):
        self.assertEqual(EXPORT_LAYOUT["columns"]["trip_status"], TRIP_STATUS)

    def test_the_trip_status_reader_is_default_deny(self):
        # Only blank and "Cancelled" (any letter case, ASCII spaces around it) mean something. Every other value,
        # hostile look-alikes included, changes nothing in Shopify and makes no code. Characters outside ASCII are built
        # from code points (the hostile-input families: invisible, look-alike, line breaks, odd spaces).
        cp = chr
        blank = ["", "   "]
        cancelled = ["Cancelled", "cancelled", "CANCELLED", " Cancelled ", "cAnCeLlEd"]
        hostile = ["Canceled", "Cancelled.", "Cancel", "Not cancelled", "Cancelled" + cp(0x200B), cp(0xA0) + "Cancelled",
                   "C" + cp(0x0430) + "ncelled", cp(0xFF23) + "ancelled", "Cancelled\nCancelled", "Cancelled\r",
                   "Cancelled" + cp(0x2028), cp(0xFEFF) + "Cancelled", "\tCancelled", cp(0xA0), "\t", cp(0x3000),
                   "Postponed", "Changed", "No", "Yes", "TRUE", True, False, 0, 1]
        values = blank + cancelled + hostile
        rows = [trow(v, invoice="INV-%06d" % (100 + i), email="t%d@example.com" % i) for i, v in enumerate(values)]
        out = self.run_check(*rows)
        looked_up = sorted(l["row"] for l in out["lookups"] if l.get("kind") != "trip")
        self.assertEqual(looked_up, [i + 2 for i in range(len(blank))])
        decided = {d["row"]: (d["status"], d["message"]) for d in out["decided"]}
        for i, v in enumerate(values):
            with self.subTest(value=repr(v)):
                if i < len(blank):
                    self.assertNotIn(i + 2, decided)
                elif i < len(blank) + len(cancelled):
                    self.assertEqual(decided[i + 2], ("CANCELLED", NOTE_NO_CODE))
                else:
                    self.assertEqual(decided[i + 2], ("CHECK_ROW", CHECK_TRIP))
        # A made row with such a value: one note, no Shopify read, nothing changed.
        made_rows = [tmade(n + 1, v) for n, v in enumerate(hostile)]
        out = self.run_check(*made_rows)
        self.assertEqual(self.items(out), [])
        self.assertEqual([(d["row"], d.get("note_only"), d["message"]) for d in out["decided"]],
                         [(n + 2, True, NOTE_UNKNOWN) for n in range(len(hostile))])

    def test_without_the_trip_status_role_the_run_is_exactly_todays(self):
        rows = [tmade(1, "Cancelled"), tmade(2), trow("Cancelled", invoice="INV-000300", email="t3@example.com")]
        off = self.check(sheet(*rows, header=TRIP_HEADERS), settings(SHEET_LAYOUT=layout(trip_status="")))
        plain_rows = [r[:TRIP_AT] + r[TRIP_AT + 1:] for r in rows]
        today = self.check(sheet(*plain_rows), settings())
        self.assertEqual(self.items(off), [])
        self.assertEqual((off["lookups"], off["decided"], off["mode"]), (today["lookups"], today["decided"], today["mode"]))
        # A row an earlier run cancelled stays as it is while the role is off: never looked up, so never revived.
        frozen = self.check(sheet(tcancelled(1, ""), header=TRIP_HEADERS), settings(SHEET_LAYOUT=layout(trip_status="")))
        self.assertEqual((frozen["lookups"], frozen["decided"]), ([], []))
        # Nor does a row cancelled before it had a code: switching the role off never makes a cancelled trip's code.
        codeless = trow("Cancelled", "", NOTE_NO_CODE, status="CANCELLED", invoice="INV-000300", email="t3@example.com")
        held = self.check(sheet(codeless, header=TRIP_HEADERS), settings(SHEET_LAYOUT=layout(trip_status="")))
        self.assertEqual((held["lookups"], held["decided"]), ([], []))

    def test_the_role_needs_the_customer_column_a_read_only_place_and_its_header(self):
        out = self.run_check(tmade(1), customer="")
        self.assertEqual(out["problems"], [{"code": "settings_invalid", "count": 1}], "trip status without customer column")
        lay = settings(SHEET_LAYOUT=layout(trip_status=TRIP_STATUS))
        moved = HEADERS + [TRIP_STATUS]
        self.assertEqual(self.check({"values": [moved]}, lay)["problems"], [{"code": "sheet_layout_changed", "count": 1}],
                         "the trip status is read only: it sits in the consultant's block")
        # Unlike the phone column, a missing, renamed or doubled Trip status header stops the run: without it a
        # cancelled row could get a code, or a cancelled code could be moved back to its old end date.
        renamed = TRIP_HEADERS[:TRIP_AT] + ["Status of trip"] + TRIP_HEADERS[TRIP_AT + 1:]
        doubled = TRIP_HEADERS[:TRIP_AT] + [TRIP_STATUS, TRIP_STATUS] + TRIP_HEADERS[TRIP_AT + 1:]
        for header in (HEADERS, renamed, doubled):
            out = self.check(sheet(tmade(1)[:len(header)], header=header), lay)
            self.assertEqual((out["problems"], out["lookups"]), ([{"code": "sheet_layout_changed", "count": 1}], []))

    def test_a_codeless_cancelled_row_gets_no_lookup_account_or_code_and_clearing_lets_it_go(self):
        new = dict(invoice="INV-000300", email="t3@example.com")
        out = self.run_check(trow("Cancelled", **new), trow("Cancelled", status="ERROR", invoice="INV-000301",
                                                              email="t4@example.com"),
                             trow("Cancelled", ready=False, invoice="INV-000302", email="t5@example.com"))
        self.assertEqual(out["lookups"], [])
        self.assertEqual([(u["row"], u["status"], u["message"]) for u in out["updates"]],
                         [(2, "CANCELLED", NOTE_NO_CODE), (3, "CANCELLED", NOTE_NO_CODE)])
        self.assertEqual(out["mode"], "sheet_only")
        cells = self.cells(out, [trow("Cancelled", **new), trow("Cancelled", status="ERROR", invoice="INV-000301",
                                                                 email="t4@example.com")])
        self.assertEqual(cells, {self.cell("Code status", 2): "CANCELLED", self.cell("Message", 2): NOTE_NO_CODE,
                                 self.cell("Code status", 3): "CANCELLED", self.cell("Message", 3): NOTE_NO_CODE})
        # The next run finds it already so: nothing is written again.
        again = self.run_check(trow("Cancelled", status="CANCELLED", message=NOTE_NO_CODE, **new))
        self.assertEqual((again["mode"], again["updates"], again["lookups"]), ("no_change", [], []))
        # Cleared: the row goes as usual (looked up, and its code made or adopted).
        cleared = self.run_check(trow("", status="CANCELLED", message=NOTE_NO_CODE, **new))
        self.assertEqual([l["row"] for l in cleared["lookups"]], [2])

    # ---- the Shopify side ---- #
    def test_a_cancelled_code_is_ended_by_its_end_date_only(self):
        rows = [tmade(1, "Cancelled"), tmade(2), tmade(3, "Cancelled", status="ADOPTED")]
        base = self.run_check(*rows)
        self.assertEqual([(c["row"], c["code"], c["want"]) for c in self.checks(base)],
                         [(2, "XT-INV000001", "ended"), (3, "XT-INV000002", "rule"), (4, "XT-INV000003", "ended")])
        (item,) = self.items(base)
        self.assertTrue(item["query"].startswith("query XtCodeEnds($c1: String!, $c2: String!, $c3: String!) { "),
                        item["query"])
        self.assertNotIn("mutation", item["query"])
        nodes = {"XT-INV%06d" % n: trip_node(n) for n in (1, 2, 3)}
        decided = self.decide_trip(base, nodes)
        writes = self.ends_writes(decided)
        self.assertEqual([(w["row"], w["op"], w["code"]) for w in writes], [(2, "end", "XT-INV000001"),
                                                                           (4, "end", "XT-INV000003")])
        for w, n in zip(writes, (1, 3)):
            self.assertEqual(w["variables"], {"id": "gid://shopify/DiscountCodeNode/%d" % (5000 + n),
                                              "basicCodeDiscount": {"endsAt": NOW_ISO}})
            self.assertTrue(w["query"].startswith("mutation XtCodeEnds($id: ID!, $basicCodeDiscount: "
                                                  "DiscountCodeBasicInput!) { discountCodeBasicUpdate(id: $id, "
                                                  "basicCodeDiscount: $basicCodeDiscount) {"), w["query"])
            self.assertNotIn("usageLimit", w["query"] + json.dumps(w["variables"]), "codes keep 3 uses")
        self.assertEqual(decided["updates"], [], "the rows change only once Shopify confirms")
        self.assertEqual(self.static.get("xtDay", {}).get("used", 0), 0, "not travellers of the day")
        out = self.check_writes(decided, [ends_ok(w) for w in decided["writes"]])
        self.assertEqual(out["problems"], [])
        for number, code in ((2, "XT-INV000001"), (4, "XT-INV000003")):
            (u,) = self.of_row(out, number)
            self.assertEqual((u["status"], u["code"], u["ends_serial"], u["message"]),
                             ("CANCELLED", "CANCELLED " + code, TODAY, ended_note("24 Nov 2026 10:00")))
        cells = self.cells(out, rows)
        self.assertEqual(cells, {
            self.cell("Code status", 2): "CANCELLED", self.cell("Discount code", 2): "CANCELLED XT-INV000001",
            self.cell("Shopify end date (SGT)", 2): TODAY, self.cell("Code valid until", 2): TODAY,
            self.cell("Message", 2): ended_note("24 Nov 2026 10:00"),
            self.cell("Code status", 4): "CANCELLED", self.cell("Discount code", 4): "CANCELLED XT-INV000003",
            self.cell("Shopify end date (SGT)", 4): TODAY, self.cell("Code valid until", 4): TODAY,
            self.cell("Message", 4): ended_note("24 Nov 2026 10:00")})

    def test_a_code_already_ended_on_a_cancelled_row_is_marked_without_a_write(self):
        rows = [tmade(1, "Cancelled", ends=serial(2026, 11, 20)), tcancelled(2), tcancelled(3, ends=TODAY - 1)]
        base = self.run_check(*rows)
        self.assertEqual([c["row"] for c in self.checks(base)], [2, 3], "a code the sheet shows ended before today is "
                                                                         "not read again")
        nodes = {"XT-INV000001": trip_node(1, ends="2026-11-20T15:59:59Z"),
                 "XT-INV000002": trip_node(2, ends="2026-11-24T01:00:00Z")}
        decided = self.decide_trip(base, nodes)
        self.assertEqual(self.ends_writes(decided), [])
        self.assertEqual([(u["row"], u["status"], u["code"], u["ends_serial"], u["message"]) for u in decided["updates"]],
                         [(2, "CANCELLED", "CANCELLED XT-INV000001", serial(2026, 11, 20), ended_note("20 Nov 2026 23:59"))])

    def test_a_date_edit_moves_the_end_date_only(self):
        rows = [tmade(1, departure=serial(2028, 1, 10)), tmade(2, deposit=serial(2027, 1, 5), status="ADOPTED"),
                tmade(3, departure=serial(2028, 2, 1))]
        base = self.run_check(*rows)
        nodes = {"XT-INV000001": trip_node(1), "XT-INV000002": trip_node(2), "XT-INV000003": trip_node(3)}
        decided = self.decide_trip(base, nodes)
        writes = self.ends_writes(decided)
        self.assertEqual([(w["row"], w["op"], w["variables"]["basicCodeDiscount"]) for w in writes],
                         [(2, "move", {"endsAt": "2028-01-10T15:59:59.000Z"}), (3, "move", {"endsAt": "2028-01-05T15:59:59.000Z"}),
                          (4, "move", {"endsAt": "2028-02-01T15:59:59.000Z"})])
        out = self.check_writes(decided, [ends_ok(w) for w in decided["writes"]])
        self.assertEqual([(u["row"], u.get("status"), u["ends_serial"], u["message"]) for u in out["updates"]],
                         [(2, "DONE", serial(2028, 1, 10), "End date changed to 10 Jan 2028 to follow the trip dates."),
                          (3, "ADOPTED", serial(2028, 1, 5), "End date changed to 5 Jan 2028 to follow the trip dates."),
                          (4, "DONE", serial(2028, 2, 1), "End date changed to 1 Feb 2028 to follow the trip dates.")])
        cells = self.cells(out, rows)
        self.assertEqual(cells, {self.cell(h, n): v for n, d in ((2, serial(2028, 1, 10)), (3, serial(2028, 1, 5)),
                                                                  (4, serial(2028, 2, 1)))
                                 for h, v in (("Shopify end date (SGT)", d), ("Code valid until", d),
                                              ("Message", "End date changed to %s to follow the trip dates."
                                               % {2: "10 Jan 2028", 3: "5 Jan 2028", 4: "1 Feb 2028"}[n]))},
                         "only the two end-date cells and the Message: status, code, customer and made stay")

    def test_clearing_cancelled_brings_the_code_back(self):
        rows = [tcancelled(1, ""), tcancelled(2, "", ends=serial(2026, 11, 1)), tcancelled(3, "")]
        base = self.run_check(*rows)
        self.assertEqual([(c["row"], c["want"]) for c in self.checks(base)], [(2, "rule"), (3, "rule"), (4, "rule")])
        nodes = {"XT-INV000001": trip_node(1, ends="2026-11-24T01:00:00Z"),
                 "XT-INV000002": trip_node(2, ends="2026-11-01T01:00:00Z"),
                 "XT-INV000003": trip_node(3)}  # already back in Shopify (a write-back that failed): sheet only
        decided = self.decide_trip(base, nodes)
        self.assertEqual([(w["row"], w["op"], w["variables"]["basicCodeDiscount"]) for w in self.ends_writes(decided)],
                         [(2, "restore", {"endsAt": RULE_ISO}), (3, "restore", {"endsAt": RULE_ISO})])
        back = "Cancellation undone: code valid until 3 Nov 2027."
        self.assertEqual([(u["row"], u["status"], u["code"], u["message"]) for u in decided["updates"]],
                         [(4, "DONE", "XT-INV000003", back)])
        out = self.check_writes(decided, [ends_ok(w) for w in decided["writes"]])
        self.assertEqual(sorted((u["row"], u["status"], u["code"], u["ends_serial"], u["message"]) for u in out["updates"]),
                         [(n, "DONE", "XT-INV%06d" % (n - 1), RULE_END, back) for n in (2, 3, 4)])
        cells = self.cells(out, rows)
        self.assertEqual({k: v for k, v in cells.items() if k.endswith("2")}, {
            self.cell("Code status", 2): "DONE", self.cell("Discount code", 2): "XT-INV000001",
            self.cell("Shopify end date (SGT)", 2): RULE_END, self.cell("Code valid until", 2): RULE_END,
            self.cell("Message", 2): back})

    # ---- a code ended or changed outside the automation (G2 round 1, M1) ---- #
    # The XT till status tool closes a code at 3 uses (online and in store) with discountCodeDeactivate, which sets its
    # end to the close time. The row is untouched, so the code's end is no longer one this automation wrote: the end of
    # the day in the row's end-date cell (or, on a cancelled row, a time on that day). Moving or restoring it would
    # reopen a used-up code for a 4th use. Such a code gets one standing note and no write.
    def test_a_code_closed_at_the_till_is_never_reopened_by_a_date_sync(self):
        last_day = "2027-11-03T05:12:00Z"  # closed on its last day: the cell's day, but not the 23:59:59 written
        rows = [tmade(1), tmade(2, departure=serial(2028, 1, 10)), tmade(3), tmade(4, message=NOTE_OUTSIDE)]
        base = self.run_check(*rows)
        nodes = {"XT-INV000001": trip_node(1, ends=TILL_CLOSED), "XT-INV000002": trip_node(2, ends=TILL_CLOSED),
                 "XT-INV000003": trip_node(3, ends=last_day), "XT-INV000004": trip_node(4, ends=TILL_CLOSED)}
        decided = self.decide_trip(base, nodes)
        self.assertEqual(self.ends_writes(decided), [])
        self.assertEqual([(u["row"], u.get("note_only"), u["message"]) for u in decided["updates"]],
                         [(2, True, NOTE_OUTSIDE), (3, True, NOTE_OUTSIDE), (4, True, NOTE_OUTSIDE)],
                         "one standing note, not written again while it stands")
        self.assertEqual((decided["problems"], decided["summary"]["code_changes"]), ([], 0))
        dry = self.decide_trip(self.run_check(*rows, dry=True), nodes)
        self.assertEqual([p["status"] for p in dry["plan"] if str(p["status"]).startswith("would")], [])
        # A code with no end date, or with an end changed by hand in Shopify (even by one second), is not this
        # automation's either.
        # (#355 row 6, 18 Dec 2026: a Shopify end at 23:59:59 SGT of another day than the row's end-date cell has the
        # form this automation writes, so the row's note names the sheet instead; still nothing is written.)
        for ends, note in ((None, NOTE_OUTSIDE), ("2027-12-31T15:59:59Z", NOTE_SHEET_END),
                           ("2027-11-03T15:59:58Z", NOTE_OUTSIDE), ("2027-11-03T16:00:00Z", NOTE_OUTSIDE)):
            with self.subTest(ends=ends):
                decided = self.decide_trip(self.run_check(tmade(1, departure=serial(2028, 1, 10))),
                                           {"XT-INV000001": trip_node(1, ends=ends)})
                self.assertEqual(self.ends_writes(decided), [])
                self.assertEqual([(u["row"], u["message"]) for u in decided["updates"]], [(2, note)])
        # Put right by hand (the end the row shows again): the note is cleared.
        decided = self.decide_trip(self.run_check(tmade(1, message=NOTE_OUTSIDE)), {"XT-INV000001": trip_node(1)})
        self.assertEqual([(u["row"], u.get("note_only"), u["message"]) for u in decided["updates"]], [(2, True, "")])

    def test_a_till_closed_code_cancelled_then_cleared_is_never_reopened(self):
        rows = [tmade(1, "Cancelled")]
        decided = self.decide_trip(self.run_check(*rows), {"XT-INV000001": trip_node(1, ends=TILL_CLOSED)})
        self.assertEqual(self.ends_writes(decided), [])
        closed = ended_note("23 Nov 2026 13:12")
        self.assertEqual([(u["row"], u["status"], u["code"], u["message"]) for u in decided["updates"]],
                         [(2, "CANCELLED", "CANCELLED XT-INV000001", closed)])
        self.assertEqual(self.cells(decided, rows), {
            self.cell("Code status", 2): "CANCELLED", self.cell("Discount code", 2): "CANCELLED XT-INV000001",
            self.cell("Message", 2): closed}, "the end-date cells keep the end this automation wrote")
        # Cleared: the code's end is the till's, not one on the row, so it is not restored.
        cleared = tcancelled(1, "", ends=RULE_END, message=closed)
        decided = self.decide_trip(self.run_check(cleared), {"XT-INV000001": trip_node(1, ends=TILL_CLOSED)})
        self.assertEqual(self.ends_writes(decided), [])
        self.assertEqual([(u["row"], u.get("note_only"), u["message"]) for u in decided["updates"]],
                         [(2, True, NOTE_OUTSIDE)])
        # A cancelled row whose code was given another end by hand is not restored either.
        for ends in (None, "2026-11-25T01:00:00Z"):
            with self.subTest(ends=ends):
                decided = self.decide_trip(self.run_check(tcancelled(1, "")), {"XT-INV000001": trip_node(1, ends=ends)})
                self.assertEqual(self.ends_writes(decided), [])
                self.assertEqual([(u["row"], u["message"]) for u in decided["updates"]], [(2, NOTE_OUTSIDE)])

    def test_end_to_end_a_till_closed_code_stays_closed(self):
        run = settings(SHEET_LAYOUT=layout(trip_status=TRIP_STATUS))
        shop = {"XT-INV000001": trip_node(1, ends=TILL_CLOSED)}

        def shopify(l):
            return trip_answer(l, shop)

        def no_write(write):
            self.fail("a till-closed code got a Shopify write: %s" % write["op"])

        def written(trail, cells):
            # What the sheet write puts in each cell, by its column letter.
            for d in (trail.get("built") or {}).get("body", {}).get("data", []):
                column = re.match(r"[A-Z]+", d["range"].split("!")[1]).group(0)
                index = sum((ord(ch) - 64) * 26 ** k for k, ch in enumerate(reversed(column))) - 1
                cells += [""] * (index + 1 - len(cells))
                cells[index] = d["values"][0][0]
            return cells

        cells = tmade(1)
        steps = (("untouched", None, None, NOTE_OUTSIDE),
                 ("date edit", "Departure date", serial(2028, 1, 10), NOTE_OUTSIDE),
                 ("cancelled", TRIP_STATUS, "Cancelled", ended_note("23 Nov 2026 13:12")),
                 ("cleared", TRIP_STATUS, "", NOTE_OUTSIDE))
        for step, column, value, message in steps:
            with self.subTest(step=step):
                if column:
                    cells[TRIP_HEADERS.index(column)] = value
                trail = self.full_run(sheet(cells, header=TRIP_HEADERS), shopify, run=run, write_results=no_write)
                self.assertEqual(trail["decide"]["writes"], [])
                cells = written(trail, cells)
                self.assertEqual((cells[TRIP_HEADERS.index("Message")],
                                  cells[TRIP_HEADERS.index("Shopify end date (SGT)")]), (message, RULE_END))
        self.assertEqual(shop["XT-INV000001"]["codeDiscount"]["endsAt"], TILL_CLOSED)
        self.assertEqual(cells[TRIP_HEADERS.index("Discount code")], "CANCELLED XT-INV000001")

    # ---- the end date follows the rule both ways (G2 round 1, L1) ---- #
    def test_a_date_edit_can_bring_the_end_date_earlier(self):
        rows = [tmade(1, deposit=serial(2026, 1, 5))]  # rule end: the later of 5 Jan 2027 and 1 May 2027
        decided = self.decide_trip(self.run_check(*rows), {"XT-INV000001": trip_node(1)})
        self.assertEqual([(w["op"], w["variables"]["basicCodeDiscount"]) for w in self.ends_writes(decided)],
                         [("move", {"endsAt": "2027-05-01T15:59:59.000Z"})])

    def test_a_code_ended_by_its_own_rule_comes_back_when_the_dates_move_later(self):
        ended = serial(2026, 11, 1)
        rows = [tmade(1, ends=ended, deposit=serial(2025, 10, 1), departure=serial(2025, 11, 1)),
                tmade(2, ends=ended, deposit=serial(2025, 10, 1), departure=serial(2028, 1, 10))]
        base = self.run_check(*rows)
        self.assertEqual([c["row"] for c in self.checks(base)], [3], "a code ended by a rule end still past is not read")
        decided = self.decide_trip(base, {"XT-INV000002": trip_node(2, ends="2026-11-01T15:59:59Z")})
        self.assertEqual([(w["row"], w["op"], w["variables"]["basicCodeDiscount"]) for w in self.ends_writes(decided)],
                         [(3, "move", {"endsAt": "2028-01-10T15:59:59.000Z"})])

    def test_a_cancelled_code_reopened_by_hand_is_ended_again(self):
        decided = self.decide_trip(self.run_check(tcancelled(1)), {"XT-INV000001": trip_node(1)})
        self.assertEqual([(w["op"], w["variables"]["basicCodeDiscount"]) for w in self.ends_writes(decided)],
                         [("end", {"endsAt": NOW_ISO})])

    def test_todays_sheet_plans_no_change(self):
        # The live check before the first real run: 28 DONE and 3 ADOPTED codes, none cancelled, every end date already
        # the rule's. The first dry run must plan 0 changes; any planned change is drift to look at first.
        rows = [tmade(n, status="ADOPTED" if n > 28 else "DONE") for n in range(1, 32)]
        base = self.run_check(*rows, dry=True)
        self.assertEqual([len(item["checks"]) for item in self.items(base)], [25, 6])
        nodes = {"XT-INV%06d" % n: trip_node(n) for n in range(1, 32)}
        decided = self.decide_trip(base, nodes)
        self.assertEqual((decided["mode"], decided["writes"], decided["plan"], decided["problems"]),
                         ("dry_run", [], [], []))
        self.assertEqual({k: decided["summary"][k] for k in ("trip_checked", "code_changes", "code_changes_held",
                                                             "trip_sheet_fixes", "trip_notes", "trip_skipped")},
                         {"trip_checked": 31, "code_changes": 0, "code_changes_held": 0, "trip_sheet_fixes": 0,
                          "trip_notes": 0, "trip_skipped": 0})
        real = self.decide_trip(self.run_check(*rows), nodes)
        self.assertEqual((real["mode"], real["writes"], real["updates"], real["problems"]), ("sheet_only", [], [], []))

    def test_a_sheet_end_date_out_of_step_with_shopify_is_put_right_without_a_write(self):
        rows = [tmade(1, ends=serial(2027, 5, 1))]  # a move confirmed by Shopify whose write-back failed
        decided = self.decide_trip(self.run_check(*rows), {"XT-INV000001": trip_node(1)})
        self.assertEqual(self.ends_writes(decided), [])
        self.assertEqual([(u["row"], u["ends_serial"], u["message"]) for u in decided["updates"]],
                         [(2, RULE_END, "End date changed to 3 Nov 2027 to follow the trip dates.")])

    def test_codes_that_are_not_the_rows_are_never_changed(self):
        rows = [tmade(n, "Cancelled" if n % 2 else "", departure=serial(2028, 1, 10)) for n in range(1, 7)]
        base = self.run_check(*rows)
        nodes = {"XT-INV000001": None, "XT-INV000002": trip_node(2, owners=(9999,)),
                 "XT-INV000003": trip_node(3, owners=(7003, 7004)), "XT-INV000004": trip_node(4, typename="DiscountCodeApp"),
                 "XT-INV000005": trip_node(5, ends="soon"), "XT-INV000006": trip_node(6, owners=())}
        decided = self.decide_trip(base, nodes)
        self.assertEqual(self.ends_writes(decided), [])
        self.assertEqual([(u["row"], u.get("note_only"), u["message"]) for u in decided["updates"]],
                         [(n, True, NOTE_NOT_FOUND) for n in range(2, 8)])
        self.assertEqual((decided["summary"]["trip_skipped"], decided["problems"]), (6, []))
        # A row whose code is on two rows, or with no customer ID, is not read: a cancelled one says so.
        rows = [tmade(1, "Cancelled"), tmade(2, "Cancelled", code="XT-INV000001"), tmade(3, "Cancelled", customer=""),
                tmade(4, customer="")]
        out = self.run_check(*rows)
        self.assertEqual(self.items(out), [])
        self.assertEqual([(d["row"], d["message"]) for d in out["decided"]],
                         [(2, NOTE_UNCHECKED), (3, NOTE_UNCHECKED), (4, NOTE_UNCHECKED)])

    def test_bad_dates_change_nothing_but_a_cancel_still_goes(self):
        rows = [tmade(1, departure=serial(2026, 10, 1)), tmade(2, deposit="soon"), tmade(3, "Cancelled", deposit="soon")]
        base = self.run_check(*rows)
        self.assertEqual([(d["row"], d["message"]) for d in base["decided"]], [(2, NOTE_DATES), (3, NOTE_DATES)])
        self.assertEqual([(c["row"], c["want"]) for c in self.checks(base)], [(4, "ended")])
        decided = self.decide_trip(base, {"XT-INV000003": trip_node(3)})
        self.assertEqual([(w["row"], w["op"]) for w in self.ends_writes(decided)], [(4, "end")])

    def test_more_than_20_changes_in_one_run_writes_none(self):
        # The named failure: "Cancelled" filled down a column by mistake would end many live codes.
        for count, held in ((20, False), (21, True)):
            with self.subTest(count=count):
                self.static = {}
                rows = [tmade(n, "Cancelled" if n <= 15 else "", departure=serial(2028, 1, 10)) for n in range(1, count + 1)]
                rows.append(tmade(count + 1, "Cancelled"))  # already ended: a sheet fix, not a Shopify change
                base = self.run_check(*rows)
                nodes = {"XT-INV%06d" % n: trip_node(n) for n in range(1, count + 1)}
                nodes["XT-INV%06d" % (count + 1)] = trip_node(count + 1, ends="2026-11-20T15:59:59Z")
                decided = self.decide_trip(base, nodes)
                notes = [u for u in decided["updates"] if u.get("message") == NOTE_HELD]
                if held:
                    self.assertEqual(self.ends_writes(decided), [])
                    self.assertEqual(sorted(u["row"] for u in notes), list(range(2, count + 2)))
                    self.assertTrue(all(u.get("note_only") for u in notes))
                    self.assertEqual(decided["problems"], [{"code": "too_many_code_changes", "count": count}])
                    self.assertEqual(decided["summary"]["code_changes_held"], count)
                else:
                    self.assertEqual(len(self.ends_writes(decided)), count)
                    self.assertEqual((notes, decided["problems"]), ([], []))
                self.assertEqual([u["status"] for u in decided["updates"] if u["row"] == count + 2], ["CANCELLED"])
        dry = self.decide_trip(self.run_check(*rows, dry=True), nodes)
        self.assertEqual((dry["writes"], dry["problems"], dry["summary"]["code_changes_held"]), ([], [], 21))

    def test_dry_run_plans_the_changes_and_writes_nothing(self):
        rows = [tmade(1, "Cancelled"), tmade(2, departure=serial(2028, 1, 10)), tcancelled(3, "")]
        base = self.run_check(*rows, dry=True)
        nodes = {"XT-INV000001": trip_node(1), "XT-INV000002": trip_node(2),
                 "XT-INV000003": trip_node(3, ends="2026-11-24T01:00:00Z")}
        out = self.decide_trip(base, nodes)
        self.assertEqual((out["mode"], out["writes"], out["updates"]), ("dry_run", [], []))
        self.assertEqual([(p["row"], p["status"], p["code"]) for p in out["plan"]],
                         [(2, "would END code", "XT-INV000001"), (3, "would MOVE end date", "XT-INV000002"),
                          (4, "would RESTORE code", "XT-INV000003")])
        self.assertEqual({k: out["summary"][k] for k in ("code_ends", "code_moves", "code_restores", "code_changes")},
                         {"code_ends": 1, "code_moves": 1, "code_restores": 1, "code_changes": 3})
        self.assertNotIn("example.com", json.dumps(out["plan"]))

    def test_a_failed_read_or_write_never_changes_a_rows_status(self):
        rows = [trow("", invoice="INV-000300", email="t3@example.com"), tmade(1, "Cancelled"), tmade(2, "Cancelled")]
        base = self.run_check(*rows)
        new = lambda l: answer(customer(7300, "t3@example.com"))  # noqa: E731
        for bad in ({"error": "500"}, {"errors": [{"message": "x"}]}, {"data": None},
                    {"errors": [{"message": "x", "extensions": {"code": "THROTTLED"}}]}):
            answers = [bad if l.get("kind") == "trip" else new(l) for l in base["lookups"]]
            out = self.decide(base, answers)
            self.assertEqual([w["kind"] for w in out["writes"]], ["create"], bad)
            self.assertEqual((out["problems"], out["updates"]), ([{"code": "trip_check_failed", "count": 2}], []), bad)
        out = self.decide(base, [new(None)])  # one answer short: every row and check fails
        self.assertEqual(out["problems"], [{"code": "lookup_failed", "count": 1}, {"code": "trip_check_failed", "count": 2}])
        decided = self.decide_trip(base, {"XT-INV000001": trip_node(1), "XT-INV000002": trip_node(2)}, new)
        create, end1, end2 = decided["writes"]
        refused = {"data": {"discountCodeBasicUpdate": {"codeDiscountNode": None, "userErrors": [
            {"field": ["basicCodeDiscount", "endsAt"], "code": "INVALID", "message": "x"}]}}}
        wrong_end = ends_ok(end1)
        wrong_end["data"]["discountCodeBasicUpdate"]["codeDiscountNode"]["codeDiscount"]["endsAt"] = RULE_ISO
        wrong_id = ends_ok(end1)
        wrong_id["data"]["discountCodeBasicUpdate"]["codeDiscountNode"]["id"] = "gid://shopify/DiscountCodeNode/1"
        user_errors = ends_ok(end1)
        user_errors["data"]["discountCodeBasicUpdate"]["userErrors"] = refused["data"]["discountCodeBasicUpdate"]["userErrors"]
        for bad in ({"error": "422"}, {"errors": [{"message": "x"}]}, {"data": None}, refused, wrong_end, wrong_id,
                    user_errors):
            out = self.check_writes(decided, [create_ok(create), bad, ends_ok(end2)])
            self.assertEqual([(u["row"], u.get("status"), u.get("note_only"), u["message"]) for u in out["updates"]
                              if u["row"] == 3], [(3, None, True, NOTE_FAILED)], bad)
            self.assertEqual(out["problems"], [{"code": "code_change_failed", "count": 1}], bad)
            self.assertNotIn("ERROR", [u.get("status") for u in out["updates"] if u["row"] in (3, 4)])
        self.assertEqual(self.check_writes(decided, [create_ok(create)])["problems"],
                         [{"code": "write_failed", "count": 1}, {"code": "code_change_failed", "count": 2}])

    def test_notes_are_written_once_and_cleared_when_the_row_is_right_again(self):
        out = self.run_check(tmade(1, "Postponed", message=NOTE_UNKNOWN))
        self.assertEqual((out["decided"], out["lookups"]), ([], []), "already says so: not written again")
        base = self.run_check(tmade(1, message=NOTE_UNKNOWN), tmade(2, message=NOTE_HELD), tmade(3, message="Own words"))
        decided = self.decide_trip(base, {"XT-INV%06d" % n: trip_node(n) for n in (1, 2, 3)})
        self.assertEqual([(u["row"], u.get("note_only"), u["message"]) for u in decided["updates"]],
                         [(2, True, ""), (3, True, "")])
        # A made code that stays under its old name ("Code ... stays") and has a trip note: one Message, no flip-flop.
        stays = tmade(5, "Postponed", code="XT-INV000099")
        out = self.run_check(stays)
        self.assertEqual([(d["row"], d["message"]) for d in out["decided"]], [(2, NOTE_UNKNOWN)])
        stays = tmade(5, "Postponed", code="XT-INV000099", message=NOTE_UNKNOWN)
        self.assertEqual(self.run_check(stays)["decided"], [])

    def test_a_cancelled_rows_code_is_never_taken_or_adopted_by_another_row(self):
        # Without a participant column a new row above takes the invoice's plain name, the cancelled row's code.
        rows = [trow("", invoice="INV-000001", email="new@example.com"), tcancelled(1)]
        out = self.run_check(*rows)
        self.assertEqual([(d["row"], d["status"]) for d in out["decided"]], [(2, "CHECK_ROW")])
        self.assertIn("Code XT-INV000001 is already on row 3", out["decided"][0]["message"])
        # A new row of the same invoice below it never asks for the cancelled code as one of the invoice's names.
        out = self.run_check(tcancelled(1), trow("", invoice="INV-000001", email="new@example.com"))
        (lookup,) = [l for l in out["lookups"] if l.get("kind") != "trip"]
        self.assertNotIn("XT-INV000001", lookup["siblings"] + [lookup["code"]])

    def test_end_to_end_cancel_then_undo_then_a_date_edit(self):
        run = settings(SHEET_LAYOUT=layout(trip_status=TRIP_STATUS))
        shop = {"XT-INV000001": trip_node(1)}

        def shopify(l):
            return trip_answer(l, shop)

        def apply(write):
            shop[write["code"]]["codeDiscount"]["endsAt"] = iso(write["end_iso"])
            return ends_ok(write)

        def after(trail, cells):
            for u in trail["final"].get("updates") or trail["written"]["updates"]:
                for name, key in (("Code status", "status"), ("Discount code", "code"), ("Message", "message")):
                    if key in u and (key != "status" or not u.get("note_only")):
                        cells[TRIP_HEADERS.index(name)] = u[key]
                if "ends_serial" in u:
                    cells[TRIP_HEADERS.index("Shopify end date (SGT)")] = u["ends_serial"]
            return cells

        cells = tmade(1, "Cancelled")
        trail = self.full_run(sheet(cells, header=TRIP_HEADERS), shopify, run=run, write_results=apply)
        self.assertEqual(shop["XT-INV000001"]["codeDiscount"]["endsAt"], iso(NOW_ISO))
        cells = after(trail, cells)
        self.assertEqual(cells[TRIP_HEADERS.index("Discount code")], "CANCELLED XT-INV000001")
        quiet = self.full_run(sheet(cells, header=TRIP_HEADERS), shopify, run=run, write_results=apply)
        self.assertEqual((quiet["decide"]["writes"], quiet["to_update"]), ([], False), "nothing more to do")
        cells[TRIP_AT] = ""
        trail = self.full_run(sheet(cells, header=TRIP_HEADERS), shopify, run=run, write_results=apply)
        self.assertEqual(shop["XT-INV000001"]["codeDiscount"]["endsAt"], iso(RULE_ISO))
        cells = after(trail, cells)
        self.assertEqual((cells[TRIP_HEADERS.index("Code status")], cells[TRIP_HEADERS.index("Discount code")]),
                         ("DONE", "XT-INV000001"))
        cells[TRIP_HEADERS.index("Departure date")] = serial(2028, 1, 10)
        trail = self.full_run(sheet(cells, header=TRIP_HEADERS), shopify, run=run, write_results=apply)
        self.assertEqual(shop["XT-INV000001"]["codeDiscount"]["endsAt"], "2028-01-10T15:59:59Z")
        self.assertEqual(trail["final"]["problems"], [])
        self.assertEqual(self.static.get("xtDay", {}).get("used", 0), 0)

    def test_the_new_problems_email_once_a_day(self):
        for code in ("too_many_code_changes", "trip_check_failed", "code_change_failed"):
            (sent,) = self.run_node(BUILD_ALERT, [{"problems": [{"code": code, "count": 2}]}], {})
            self.assertEqual(sent["json"]["alert"]["key"], code)
            self.assertEqual(self.run_node(BUILD_ALERT, [{"problems": [{"code": code, "count": 1}]}], {}), [])

    def test_runbook_readme_and_notes_describe_change_and_cancel(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for text in ("## Change or cancel", "`Trip status`", "`CANCELLED`", "CANCELLED XT-INV", "`too_many_code_changes`",
                     "`trip_check_failed`", "`code_change_failed`", "OK XT SHEET TRIP STATUS",
                     "OK XT CODES CHANGE AND CANCEL", "OK XT CODES TEST ROW", "| X11 |", "| X12 |", "| X13 |",
                     "plans 0 changes", "never `usageLimit`", "same off-hours window", "Never reopens a closed code",
                     NOTE_OUTSIDE):
            self.assertIn(text, runbook)
        self.assertNotIn("changes nothing in Shopify: tell XB", runbook)
        stickies = "\n".join(self.nodes[n]["parameters"]["content"] for n in STICKIES)
        for text in ("Trip status", "Cancelled", "20 end-date changes", "closed at the till after 3 uses"):
            self.assertIn(text, stickies)
        self.assertIn("Trip status", README.read_text(encoding="utf-8"))
        self.assertIn("Trip status", ROOT_README.read_text(encoding="utf-8"))


# ---- follow-up rows (18 Dec 2026): #512 rows 4-9 (PR 513 G2) and #355 rows 4-6, 9, 10 (PR 509 G2, X11-X15 live) ---- #
# The live sheet has both the WhatsApp and the Trip status columns (BOTH_HEADERS, the live layout since X11-X15).
BOTH_HEADERS = PHONE_HEADERS[:TRIP_AT + 1] + [TRIP_STATUS] + PHONE_HEADERS[TRIP_AT + 1:]
NOTE_SHEET_END = ("Code end date not changed: the sheet's end date for this code is blank or not the one in Shopify "
                  "(edited by hand, or not written back). Tell XB.")
LAST_DAY = {"deposit": serial(2025, 11, 24), "departure": serial(2026, 5, 1)}  # rule end: 24 Nov 2026, today
CLOSED_LAST_DAY = "2026-11-24T01:00:00Z"  # the till closed the code at 09:00 SGT on its last day, before this run
RULE_SHOPIFY = "2027-11-03T15:59:59Z"  # RULE_END's end as Shopify returns it


def brow(phone="", tstatus="", customer="", message="", **kw):
    """One fake row for BOTH_HEADERS: `row()` with the WhatsApp, Trip status, customer ID and Message cells set."""
    cells = row(**kw)
    cells += [""] * (len(HEADERS) - len(cells))
    cells[CUSTOMER_AT] = customer
    cells[MESSAGE_AT] = message
    cells.insert(TRIP_AT, tstatus)
    cells.insert(4, phone)
    while cells and cells[-1] == "":
        cells.pop()
    return cells


def bmade(n, phone, tstatus="", status="DONE", code=None, ends=None, email=None, message="", **kw):
    """A row made by an earlier run, for BOTH_HEADERS (invoice INV-<n>, customer 7000 + n, end date the rule's)."""
    return brow(phone, tstatus, str(7000 + n), message, invoice="INV-%06d" % n, email=email or "made%d@example.com" % n,
                status=status, code=code or "XT-INV%06d" % n, created="20 Nov 2026 10:00",
                ends=RULE_END if ends is None else ends, **kw)


def bcancelled(n, phone, tstatus="Cancelled", **kw):
    """A row whose code an earlier run ended and that still holds it: CANCELLED, code cell `CANCELLED <code>`."""
    kw.setdefault("message", ended_note("24 Nov 2026 10:00"))
    return bmade(n, phone, tstatus, status="CANCELLED", code="CANCELLED XT-INV%06d" % n, ends=TODAY, **kw)


def sheet_after(trail, cells):
    """`cells` with what the run's sheet write put in each cell (found by its column letter)."""
    for d in (trail.get("built") or {}).get("body", {}).get("data", []):
        column = re.match(r"[A-Z]+", d["range"].split("!")[1]).group(0)
        index = sum((ord(ch) - 64) * 26 ** k for k, ch in enumerate(reversed(column))) - 1
        cells += [""] * (index + 1 - len(cells))
        cells[index] = d["values"][0][0]
    return cells


class XtFollowUpRowsTests(XtBase):
    def live_run(self, **kw):
        return settings(SHEET_LAYOUT=layout(phone=PHONE, trip_status=TRIP_STATUS), **kw)

    def gate(self, *rows, header=BOTH_HEADERS, **kw):
        return self.check(sheet(*rows, header=header), self.live_run(**kw))

    def trip_run(self, **kw):
        return settings(SHEET_LAYOUT=layout(trip_status=TRIP_STATUS), **kw)

    def trip_gate(self, *rows, **kw):
        return self.check(sheet(*rows, header=TRIP_HEADERS), self.trip_run(**kw))

    def trip_decide(self, rows, nodes, **kw):
        base = self.trip_gate(*rows, **kw)
        return self.decide(base, [trip_answer(l, nodes) for l in base["lookups"]])

    def todo(self, n, phone, tstatus="", **kw):
        """A row ticked Ready and still to do: invoice INV-000<100+n>, its own email t<n>@example.com."""
        kw.setdefault("email", "t%d@example.com" % n)
        kw.setdefault("invoice", "INV-%06d" % (100 + n))
        return brow(phone, tstatus, **kw)

    @staticmethod
    def statuses(out):
        return {d["row"]: (d["status"], d["message"]) for d in out["decided"]}

    @staticmethod
    def of_kind(out, kind):
        return [l for l in out["lookups"] if l.get("kind") == kind]

    @staticmethod
    def row_lookups(out):
        return [l["row"] for l in out["lookups"] if l.get("kind") not in ("phone", "trip")]

    def phone_rows(self, out):
        return [(c["row"], c["number"]) for item in self.of_kind(out, "phone") for c in item["checks"]]

    def trip_rows(self, out):
        return [(c["row"], c["want"]) for item in self.of_kind(out, "trip") for c in item["checks"]]

    @staticmethod
    def shopify_of(nodes):
        def answer_of(l):
            if l.get("kind") == "phone":
                return phone_answer(l, nodes)
            if l.get("kind") == "trip":
                return trip_answer(l, nodes)
            return answer(customer(7000 + l["row"], l["email"]))
        return answer_of

    @staticmethod
    def ends_writes(decided):
        return [w for w in decided["writes"] if w["kind"] == "ends"]

    # #512 row 4 (PR 513 G2 L2)
    def test_needs_phone_comes_after_check_email_and_before_the_shopify_lookup(self):
        # A row with no phone (or a bad one) and the same email as an earlier row on the same trip is CHECK_EMAIL: the
        # email is fixed first, then the mobile is checked. A row with a bad field is CHECK_ROW. Neither is looked up.
        same = "same@example.com"
        rows = [self.todo(1, mobile(1), email=same), self.todo(2, "", email=same), self.todo(3, "12345", email=same),
                self.todo(4, "", invoice=""), self.todo(5, "")]
        out = self.gate(*rows)
        same_email = "Same email as row 2 on the same trip. Each traveller needs their own email."
        self.assertEqual(self.statuses(out), {3: ("CHECK_EMAIL", same_email), 4: ("CHECK_EMAIL", same_email),
                                              5: ("CHECK_ROW", "Check: Invoice no. (deposit)."),
                                              6: ("NEEDS_PHONE", NP_ABSENT)})
        self.assertEqual(self.row_lookups(out), [2])
        # Through the real path: the sheet gets those statuses; Shopify is asked only for row 2.
        asked = []

        def shopify(l):
            asked.append(l["row"])
            return self.shopify_of({})(l)
        trail = self.full_run(sheet(*rows, header=BOTH_HEADERS), shopify, run=self.live_run())
        self.assertEqual(asked, [2])
        self.assertEqual({u["row"]: u["status"] for u in trail["written"]["updates"]},
                         {2: "DONE", 3: "CHECK_EMAIL", 4: "CHECK_EMAIL", 5: "CHECK_ROW", 6: "NEEDS_PHONE"})

    # #512 row 5 (PR 513 G2 L3)
    def test_the_phone_copy_skips_a_number_shared_with_another_made_row(self):
        # One number on two travellers' codes makes the till tool match nobody on it, so neither code gets it (and
        # whatever each code holds stays). The same email (one person, two trips) keeps the same number. A cancelled
        # row still holding its ended code counts; a row still to do does not (it waits as NEEDS_PHONE instead).
        lead = mobile(1)
        rows = [bmade(1, lead), bmade(2, "+65 " + lead[:4] + " " + lead[4:]), bmade(3, mobile(3)),
                bmade(4, mobile(3), email="made3@example.com", trip="Other Trip"), bcancelled(5, mobile(5)),
                bmade(6, mobile(5)), bmade(7, mobile(7)), self.todo(8, mobile(7))]
        out = self.gate(*rows)
        self.assertEqual(self.phone_rows(out), [(4, member_no(3)), (5, member_no(3)), (8, member_no(7))])
        self.assertEqual(out["summary"]["phone_shared"], 3)
        self.assertEqual(self.statuses(out), {9: ("NEEDS_PHONE", NP_SHARED % 8)})
        nodes = {"XT-INV%06d" % n: phone_node(n, member_no(1) if n < 3 else None, ends=RULE_SHOPIFY)
                 for n in range(1, 8)}
        decided = self.decide(out, [self.shopify_of(nodes)(l) for l in out["lookups"]])
        self.assertEqual([(w["row"], w["op"]) for w in decided["writes"] if w["kind"] == "phone"],
                         [(4, "set"), (5, "set"), (8, "set")])
        # The dry run shows the count.
        dry = self.gate(*rows, DRY_RUN=True)
        self.assertEqual(dry["summary"]["phone_shared"], 3)
        # Once the consultant gives each traveller their own number, both are copied again.
        fixed = self.gate(bmade(1, lead), bmade(2, mobile(2)))
        self.assertEqual((self.phone_rows(fixed), fixed["summary"]["phone_shared"]),
                         ([(2, member_no(1)), (3, member_no(2))], 0))

    # #512 row 6 (PR 513 G2 L4; owner INT-AUT512-002, 18 Dec 2026)
    def test_the_needs_phone_messages_ask_for_a_valid_mobile_with_its_country_code(self):
        short = "+" + "4420794"
        out = self.gate(self.todo(1, short), self.todo(2, "call me", email=""), self.todo(3, ""),
                        self.todo(4, "", email=""))
        self.assertEqual(self.statuses(out), {
            2: ("NEEDS_PHONE", "Phone (WhatsApp) is not a valid mobile number. Add this traveller's own, with the "
                               "country code if it is not a Singapore number."),
            3: ("NEEDS_EMAIL", "Add this traveller's own email. " + NP_INVALID),
            4: ("NEEDS_PHONE", "Add this traveller's own mobile number in Phone (WhatsApp)."),
            5: ("NEEDS_EMAIL", "Add this traveller's own email. " + NP_ABSENT)})
        for _, message in self.statuses(out).values():
            self.assertNotIn("tell XB", message)
            self.assertNotIn("Singapore mobile", message)

    # Owner INT-AUT512-002 (18 Dec 2026): a traveller's own foreign mobile gets a code, the same as a Singapore one.
    def test_a_foreign_mobile_gets_its_code_and_its_member_number_on_the_code(self):
        rows = [self.todo(1, FOREIGN), self.todo(2, "44" + mobile(9)), self.todo(3, "+" + "4420794")]
        trail = self.full_run(sheet(*rows, header=BOTH_HEADERS), self.shopify_of({}), run=self.live_run())
        self.assertEqual(self.row_lookups(trail["check"]), [2, 3], "the Shopify lookup, as for a Singapore number")
        self.assertEqual({u["row"]: u["status"] for u in trail["written"]["updates"]},
                         {2: "DONE", 3: "DONE", 4: "NEEDS_PHONE"})
        self.assertEqual([(w["kind"], w["code"]) for w in trail["decide"]["writes"]],
                         [("create", "XT-INV000101"), ("create", "XT-INV000102")])
        # The run after: the made codes get the member number the rule gives (full digits, country code, no +).
        later = self.gate(bmade(1, FOREIGN), bmade(2, "44" + mobile(9)))
        self.assertEqual(self.phone_rows(later), [(2, FOREIGN_NO), (3, "44" + mobile(9))])
        nodes = {"XT-INV%06d" % n: phone_node(n) for n in (1, 2)}
        decided = self.decide(later, [self.shopify_of(nodes)(l) for l in later["lookups"]])
        self.assertEqual(sorted(w["variables"]["metafields"][0]["value"] for w in decided["writes"]
                                if w["kind"] == "phone" and w["op"] == "set"), sorted([FOREIGN_NO, "44" + mobile(9)]))

    def test_one_foreign_number_is_never_two_travellers(self):
        # The same foreign number written two ways is one number: the later traveller waits, the made code is shared.
        out = self.gate(bmade(1, FOREIGN), self.todo(2, FOREIGN_NO), self.todo(3, " ".join(["44", "20", "7946", "0000"])))
        self.assertEqual(self.statuses(out), {3: ("NEEDS_PHONE", NP_SHARED % 2), 4: ("NEEDS_PHONE", NP_SHARED % 2)})
        self.assertEqual(self.row_lookups(out), [])
        shared = self.gate(bmade(1, FOREIGN), bmade(2, FOREIGN_NO))
        self.assertEqual((self.phone_rows(shared), shared["summary"]["phone_shared"]), ([], 2))

    DONE_NOTE = ("DONE", "Code made. Send it to the traveller.")

    def made_and_copied(self, values):
        """Each value as a ticked row's WhatsApp cell through a whole live-layout run (Check Intake Rows to the sheet
        write), then as a made row's cell in the next run: the status written per row and the code phone per row."""
        trail = self.full_run(sheet(*[self.todo(i + 1, v) for i, v in enumerate(values)], header=BOTH_HEADERS),
                              self.shopify_of({}), run=self.live_run())
        self.assertTrue(trail["to_update"], "the run writes the sheet")
        done = trail["written"]["updates"]  # every call has a good row, so the run always writes a code
        statuses = {u["row"]: (u["status"], u["message"]) for u in done}
        later = self.gate(*[bmade(i + 1, v) for i, v in enumerate(values)])
        return statuses, dict(self.phone_rows(later))

    @staticmethod
    def member_sync_number(value):
        import sys
        sys.path.insert(0, str(ROOT / "directlocal"))
        import xb_member_sync
        return xb_member_sync.phone_member_no(value)

    # #512 row 16 (PR 526 G2 L4): without +, 9-15 digits not starting 0 or 65 are a full foreign number, exactly as in
    # the member sync's phone_member_no (owner INT-AUT512-002). So a Singapore mobile typed with one extra digit, or a
    # foreign mobile typed without its +, gets a code, and the code phone is those digits. Not flagged (G1 rows-b,
    # 18 Dec 2026), the same as the member sync: the How to use tab asks for the + on a foreign number instead.
    def test_a_bare_9_to_15_digit_value_is_a_foreign_number_as_in_the_member_sync(self):
        typo = mobile(9) + "1"  # a Singapore mobile with one extra digit
        no_plus = "1" + "202" + "555" + "0123"  # a North American number without its +, built at run time
        longest = "4" * 15
        good = [typo, no_plus, longest]
        bad = ["0" + mobile(4), "65" + mobile(5)[:7], "4" * 16]  # starts 0, starts 65 (not a Singapore 65 + 8), 16 long
        statuses, copied = self.made_and_copied(good + bad)
        self.assertEqual(statuses, {2: self.DONE_NOTE, 3: self.DONE_NOTE, 4: self.DONE_NOTE, 5: ("NEEDS_PHONE", NP_INVALID),
                                    6: ("NEEDS_PHONE", NP_INVALID), 7: ("NEEDS_PHONE", NP_INVALID)})
        self.assertEqual(copied, {2: typo, 3: no_plus, 4: longest, 5: "", 6: "", 7: ""})
        for i, value in enumerate(good + bad):
            self.assertEqual(copied[i + 2], self.member_sync_number(value)[0] or "", value)

    # #512 row 17 (PR 526 G2 L5): a "(0)" trunk digit is kept, exactly as in the member sync's phone_member_no (the
    # brackets go, the 0 stays), so the code phone is the same member number the member sync makes from the same text,
    # not the number without the trunk 0.
    def test_a_trunk_zero_in_brackets_is_kept_as_in_the_member_sync(self):
        trunk = ["+" + " ".join(["44", "(0)20", "7946", "0000"]), " ".join(["44", "(0)20", "7946", "0000"]),
                 "+44(0)" + "2079460000"]
        kept = "44" + "0" + "2079460000"
        for value in trunk:  # one run each: the three are one number (one traveller)
            self.assertEqual(self.made_and_copied([value]), ({2: self.DONE_NOTE}, {2: kept}), value)
            self.assertEqual(self.member_sync_number(value), (kept, "ok"), value)

    # #355 row 13 (PR 525 G2 L7): "+" and 8 digits in all is a foreign member number by the rule (owner
    # INT-AUT512-002), but its 8 digits alone read back at the till as a Singapore number (65 put in front) or as no
    # number. So that code phone keeps its +, and the till tool reads it as the same foreign number. Every other number
    # is written as its digits, as before (codes already holding them are not rewritten).
    def test_an_8_digit_foreign_number_keeps_its_plus_so_the_till_reads_it_back_the_same(self):
        looks_sg = "+" + mobile(4)  # 8 digits starting 9: alone they read as the Singapore member number 65 + them
        short = "+" + "500" + "1" * 5  # 8 digits starting 5: alone they read as no number
        plain = [FOREIGN, mobile(5), "+65 " + mobile(6), "1" + mobile(7), "+" + "1" + mobile(8)]  # 9+ digits or Singapore
        values = [looks_sg, short] + plain
        statuses, copied = self.made_and_copied(values)
        self.assertEqual(statuses, {i + 2: self.DONE_NOTE for i in range(len(values))}, "each gets its code")
        self.assertEqual(copied[2], "+" + mobile(4))
        self.assertEqual(copied[3], "+" + "500" + "1" * 5)
        for i, value in enumerate(values):
            want = self.member_sync_number(value)[0]
            self.assertEqual(self.member_sync_number(copied[i + 2]), (want, "ok"), value)  # the till reads the same number
            if i >= 2:
                self.assertEqual(copied[i + 2], want, "no + where the digits read back the same")
        self.assertNotEqual(self.member_sync_number(mobile(4))[0], self.member_sync_number(looks_sg)[0])
        # Decide Code Writes writes the value with its +, compare-and-set; a code that already holds it is not rewritten.
        rows = [bmade(i + 1, v) for i, v in enumerate(values)]
        later = self.gate(*rows)
        nodes = {"XT-INV%06d" % (i + 1): phone_node(i + 1) for i in range(len(values))}
        nodes["XT-INV000002"] = phone_node(2, "+" + "500" + "1" * 5)
        decided = self.decide(later, [self.shopify_of(nodes)(l) for l in later["lookups"]])
        sets = {w["row"]: w["variables"]["metafields"][0]["value"] for w in decided["writes"] if w["kind"] == "phone"}
        self.assertEqual([w["op"] for w in decided["writes"] if w["kind"] == "phone"], ["set"] * (len(values) - 1))
        self.assertEqual(sets, {r: copied[r] for r in copied if r != 3})
        # Check Code Writes takes Shopify's echo of the value with its +.
        phone = [w for w in decided["writes"] if w["kind"] == "phone"]
        self.assertEqual(self.check_writes({**decided, "writes": phone}, [phone_ok(w) for w in phone])["problems"], [])

    # #355 row 15 (PR 534 G2 L2): Check Intake Rows writes a + only before a foreign number of 8 digits in all
    # (codePhoneOf). Decide Code Writes' own pattern now takes exactly that or plain digits, so a + with 9 to 15
    # digits, which nothing upstream makes, never reaches a code. The check items are edited by hand below because
    # Check Intake Rows cannot produce that value: this tests Decide's last guard on its own input.
    def test_decide_takes_a_plus_only_before_8_digits(self):
        values = [FOREIGN, "+" + mobile(4), "+" + "1" + mobile(8)]
        later = self.gate(*[bmade(i + 1, v) for i, v in enumerate(values)])
        numbers = {c["row"]: c["number"] for item in later["lookups"] if item.get("kind") == "phone" for c in item["checks"]}
        self.assertEqual(numbers, {2: "442079460000", 3: "+" + mobile(4), 4: "1" + mobile(8)})
        for item in later["lookups"]:
            for c in item.get("checks", []) if item.get("kind") == "phone" else []:
                if c["row"] in (2, 4):
                    c["number"] = "+" + c["number"]  # + with 12 and 9 digits
        nodes = {"XT-INV%06d" % (i + 1): phone_node(i + 1) for i in range(len(values))}
        nodes["XT-INV000001"] = phone_node(1, "442079460000")  # row 2's code holds its number from an earlier run
        nodes["XT-INV000002"] = phone_node(2, "1" + mobile(8))  # row 3's code holds an old value
        decided = self.decide(later, [self.shopify_of(nodes)(l) for l in later["lookups"]])
        writes = sorted((w["row"], w["op"], w["number"]) for w in decided["writes"] if w["kind"] == "phone")
        # Row 2's code holds its old value: a + with 12 digits is no number for Decide, so it is cleared, never set.
        # Row 3's + and 8 digits is set over the old value. Row 4's code holds nothing: nothing is set.
        self.assertEqual(writes, [(2, "clear", ""), (3, "set", "+" + mobile(4))])
        self.assertEqual(decided["summary"]["phone_skipped"], 0)

    # #512 row 8 (PR 513 G2d L6)
    def test_a_cancelled_row_holding_its_ended_code_blocks_the_same_mobile_anywhere_in_the_sheet(self):
        # Its ended code keeps the number on Shopify and the till tool reads ended codes too, so a new traveller with
        # that number would match nobody. Below the new row (after a sort or an insert) it still holds the number.
        m = mobile(5)
        out = self.gate(self.todo(1, m), bcancelled(5, m))
        self.assertEqual(self.statuses(out), {2: ("NEEDS_PHONE", NP_SHARED % 3)})
        self.assertEqual(self.row_lookups(out), [])
        # With the Trip status role off the cancelled row still holds its code (it is never made again).
        off = self.check(sheet(self.todo(1, m), bcancelled(5, m), header=BOTH_HEADERS),
                         settings(SHEET_LAYOUT=layout(phone=PHONE)))
        self.assertEqual(self.statuses(off), {2: ("NEEDS_PHONE", NP_SHARED % 3)})
        # Controls: a cancelled row that never had a code holds no number, and the same person (same email) may
        # keep their number on a new trip.
        codeless = self.todo(9, m, tstatus="Cancelled", status="CANCELLED", message=NOTE_NO_CODE)
        out = self.gate(self.todo(1, m), codeless)
        self.assertEqual((self.statuses(out), self.row_lookups(out)), ({}, [2]))
        out = self.gate(self.todo(1, m, email="made5@example.com", trip="Other Trip"), bcancelled(5, m))
        self.assertEqual((self.statuses(out), self.row_lookups(out)), ({}, [2]))

    # #512 row 9 (PR 513 G2d L7)
    def test_the_live_layout_with_both_the_phone_and_trip_status_columns(self):
        rows = [self.todo(1, "", tstatus="Cancelled"),  # P1: cancel wins, no code either way
                self.todo(2, "", status="CANCELLED", message=NOTE_NO_CODE),  # P2: Cancelled cleared, still no mobile
                self.todo(3, "", tstatus="Postponed"),  # P3: an unknown Trip status
                self.todo(4, mobile(4)),  # P7: a normal row
                bmade(5, mobile(5), departure=serial(2028, 1, 10))]  # a made row whose trip moved
        out = self.gate(*rows)
        self.assertEqual(self.statuses(out), {2: ("CANCELLED", NOTE_NO_CODE), 3: ("NEEDS_PHONE", NP_ABSENT),
                                              4: ("CHECK_ROW", CHECK_TRIP)})
        self.assertEqual((self.row_lookups(out), self.phone_rows(out), self.trip_rows(out)),
                         ([5], [(6, member_no(5))], [(6, "rule")]))
        self.assertEqual(out["problems"], [])
        # P6: the phone header missing holds new rows and emails, while the trip checks still go out.
        header = BOTH_HEADERS[:4] + BOTH_HEADERS[5:]
        missing = self.gate(*[r[:4] + r[5:] for r in rows], header=header)
        self.assertEqual(self.statuses(missing), {2: ("CANCELLED", NOTE_NO_CODE), 3: ("NEEDS_PHONE", NP_COLUMN),
                                                  4: ("CHECK_ROW", CHECK_TRIP), 5: ("NEEDS_PHONE", NP_COLUMN)})
        self.assertEqual((self.row_lookups(missing), self.phone_rows(missing), self.trip_rows(missing)),
                         ([], [], [(6, "rule")]))
        self.assertEqual(missing["problems"], [{"code": "phone_header_missing"}])
        # The whole run: a code for P7, the made row's phone copied and its end date moved, every row written.
        nodes = {"XT-INV000005": phone_node(5, None, ends=RULE_SHOPIFY)}
        trail = self.full_run(sheet(*rows, header=BOTH_HEADERS), self.shopify_of(nodes), run=self.live_run())
        self.assertEqual(sorted((w["row"], w["kind"]) for w in trail["decide"]["writes"]),
                         [(5, "create"), (6, "ends"), (6, "phone")])
        updates = {u["row"]: (u.get("status"), u["message"]) for u in trail["written"]["updates"]}
        self.assertEqual(updates, {2: ("CANCELLED", NOTE_NO_CODE), 3: ("NEEDS_PHONE", NP_ABSENT),
                                   4: ("CHECK_ROW", CHECK_TRIP), 5: ("DONE", "Code made. Send it to the traveller."),
                                   6: ("DONE", "End date changed to 10 Jan 2028 to follow the trip dates.")})
        self.assertEqual(trail["final"]["problems"], [])

    # #355 row 4 (PR 509 G2 L3)
    def test_a_year_typo_in_both_dates_never_ends_a_live_code(self):
        # Deposit 3 Nov 2025 and departure 1 May 2026 (both a year early): the rule end, 3 Nov 2026, is already past,
        # so moving the live code there would end it. The row asks for the dates to be checked; nothing is written.
        typo = {"deposit": serial(2025, 11, 3), "departure": serial(2026, 5, 1)}
        shop = {"XT-INV000001": trip_node(1)}

        def no_write(write):
            self.fail("a date typo got a Shopify write: %s" % write["op"])
        trail = self.full_run(sheet(tmade(1, **typo), header=TRIP_HEADERS), lambda l: trip_answer(l, shop),
                              run=self.trip_run(), write_results=no_write)
        self.assertEqual(trail["decide"]["writes"], [])
        self.assertEqual([(u["row"], u.get("note_only"), u["message"]) for u in trail["decide"]["updates"]],
                         [(2, True, NOTE_DATES)])
        self.assertEqual(trail["decide"]["summary"]["code_changes"], 0)
        dry = self.trip_decide([tmade(1, **typo)], shop, DRY_RUN=True)
        self.assertEqual([p for p in dry["plan"] if str(p["status"]).startswith("would")], [])
        # Not written again while it stands; cleared once the dates are put right.
        self.assertEqual(self.trip_decide([tmade(1, message=NOTE_DATES, **typo)], shop)["updates"], [])
        fixed = self.trip_decide([tmade(1, message=NOTE_DATES)], shop)
        self.assertEqual([(u["row"], u["message"]) for u in fixed["updates"]], [(2, "")])
        # Control: a move to an earlier end that is still ahead is written (the end of today included).
        for departure in (serial(2027, 5, 1), serial(2026, 11, 24)):
            with self.subTest(departure=departure):
                decided = self.trip_decide([tmade(1, deposit=serial(2025, 11, 3), departure=departure)], shop)
                self.assertEqual([w["op"] for w in self.ends_writes(decided)], ["move"])

    # #355 row 5 (PR 509 G2 recheck L1)
    def test_a_code_the_till_closed_on_its_last_day_never_reopens_after_cancel_and_clear(self):
        # The till closed the code at 09:00 on its last day (the row's end-date day). Cancelled that day, the row is
        # marked with both end-date cells cleared, so no later run reads that end as this automation's own: clearing
        # Cancelled the same day, and a later date move, never bring the used-up code back.
        shop = {"XT-INV000001": trip_node(1, ends=CLOSED_LAST_DAY)}

        def no_write(write):
            self.fail("a till-closed code got a Shopify write: %s" % write["op"])
        cells = tmade(1, ends=TODAY, **LAST_DAY)
        steps = (("cancelled", TRIP_STATUS, "Cancelled", ended_note("24 Nov 2026 09:00")),
                 ("cleared the same day", TRIP_STATUS, "", NOTE_OUTSIDE),
                 ("dates moved later", "Departure date", serial(2027, 3, 1), NOTE_OUTSIDE),
                 ("cancelled again", TRIP_STATUS, "Cancelled", ""),  # the standing note is cleared, as for any cancel
                 ("cleared again", TRIP_STATUS, "", NOTE_OUTSIDE))
        for step, column, value, message in steps:
            with self.subTest(step=step):
                cells[TRIP_HEADERS.index(column)] = value
                trail = self.full_run(sheet(cells, header=TRIP_HEADERS), lambda l: trip_answer(l, shop),
                                      run=self.trip_run(), write_results=no_write)
                self.assertEqual(trail["decide"]["writes"], [])
                cells = sheet_after(trail, cells)
                self.assertEqual([cells[TRIP_HEADERS.index(name)] for name in
                                  ("Message", "Shopify end date (SGT)", "Code valid until", "Discount code")],
                                 [message, "", "", "CANCELLED XT-INV000001"])
        self.assertEqual(shop["XT-INV000001"]["codeDiscount"]["endsAt"], CLOSED_LAST_DAY)
        # Control: a code ended outside the automation on another day keeps the row's end-date cells (they can never
        # match that end).
        other_day = self.trip_decide([tmade(1, "Cancelled")], {"XT-INV000001": trip_node(1, ends=TILL_CLOSED)})
        (update,) = other_day["updates"]
        self.assertEqual((update["roles"], update["ends_serial"]), (["status", "code", "message"], RULE_END))

    # #355 row 6 (PR 509 G2 recheck L3)
    def test_the_outside_end_note_names_the_sheet_when_the_sheet_is_the_cause(self):
        later = {"departure": serial(2028, 1, 10)}
        cases = {
            "end-date cell blank": (tmade(1, ends="", **later), RULE_SHOPIFY, NOTE_SHEET_END),
            "end-date cell edited by hand": (tmade(1, ends=serial(2027, 5, 1), **later), RULE_SHOPIFY, NOTE_SHEET_END),
            "a move not written back, then another date edit": (
                tmade(1, departure=serial(2028, 2, 1)), "2028-01-10T15:59:59Z", NOTE_SHEET_END),
            "closed at the till": (tmade(1, **later), TILL_CLOSED, NOTE_OUTSIDE),
            "no end date in Shopify": (tmade(1, **later), None, NOTE_OUTSIDE),
            "one second off in Shopify": (tmade(1, **later), "2027-11-03T15:59:58Z", NOTE_OUTSIDE),
            "a cancelled row whose code was closed outside": (
                tcancelled(1, "", ends="", message=ended_note("24 Nov 2026 09:00")), CLOSED_LAST_DAY, NOTE_OUTSIDE),
            "a cancelled row whose code was then given a 23:59:59 end by hand": (
                tcancelled(1, "", ends="", message=ended_note("24 Nov 2026 09:00"), **later), RULE_SHOPIFY, NOTE_OUTSIDE),
        }
        for case, (one, ends, note) in cases.items():
            with self.subTest(case=case):
                decided = self.trip_decide([one], {"XT-INV000001": trip_node(1, ends=ends)})
                self.assertEqual(self.ends_writes(decided), [])
                self.assertEqual([(u["row"], u.get("note_only"), u["message"]) for u in decided["updates"]],
                                 [(2, True, note)])
        # A standing sheet note is not written again, holds back the "Code ... stays" note, and is cleared once the
        # row is right again.
        shop = {"XT-INV000001": trip_node(1)}
        self.assertEqual(self.trip_decide([tmade(1, ends="", message=NOTE_SHEET_END, **later)], shop)["updates"], [])
        self.assertEqual(self.trip_gate(tmade(5, code="XT-INV000099", message=NOTE_SHEET_END))["decided"], [])
        fixed = self.trip_decide([tmade(1, message=NOTE_SHEET_END)], shop)
        self.assertEqual([(u["row"], u["message"]) for u in fixed["updates"]], [(2, "")])

    # #512 rows 14 and 15 (PR 526 G2 L1 and L2): the X16 sheet edit and the X17 dry run carry the X10-pattern checks.
    def test_x16_and_x17_carry_the_backup_compare_and_dry_run_checks(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        steps = {line.split("|")[1].strip(): line for line in runbook.splitlines() if re.match(r"\| X1[0-9] \|", line)}
        x16, x17 = steps["X16"], steps["X17"]
        # L1 (a) the whole tab saved to the private mailbox first; (b) the stop check covers the NEEDS_PHONE row;
        # (c) the whole tab compared after; (d) the NEEDS_PHONE words given exactly; (e) with or after X17.
        for text in ("read every cell of the tab", "mailbox/512/", "x16-how-to-use-before.md", "pushed and read back",
                     "no `NEEDS_PHONE` row or more than one", "found exactly once", "compare the two cell by cell",
                     "x16-how-to-use-after.md", "only after X17 and X18", "never before"):
            self.assertIn(text, x16)
        for words in (HOW_TO_USE_NP_MEANING, HOW_TO_USE_NP_WHO, '"runs every morning at 10:00"',
                      '"To stop or change a code that is already made, tell XB."'):
            self.assertIn(words, x16)
        # #355 row 9 (X11-X15 live L1) with owner INT-AUT355-006: item 4 gives the real run time once X18 is live.
        self.assertIn('In item 4, "runs every morning at 10:00" becomes "runs every 15 minutes, day and night"', x16)
        self.assertNotIn("at any time", x16)
        # #512 row 18 (PR 531 G2 L1): an X17 rollback puts back only the NEEDS_PHONE row (items 4 and 8 hold without
        # X17). X16 itself starts only after X18 (#355 row 18), not after X17's dry run.
        self.assertNotIn("X17's read-back", x16)
        self.assertIn("A rollback of X17 puts back only the `NEEDS_PHONE` row's two cells from that first before-copy",
                      x16)
        self.assertIn("items 4 and 8 stay", x16)
        self.assertNotIn("rolls X16 back too", x16)
        # L2: would-CREATE rows, would-SET phone and trip_notes reported, a first-run read-back, and the rollback says
        # made codes stay while the X15 rule clears their foreign code phone.
        for text in ("`would CREATE`", "`phone_sets`", "`would SET traveller phone`", "`trip_notes`",
                     "After the first scheduled run", "read the statuses", "Codes made after X17 stay",
                     "`would CLEAR traveller phone`", "put back only its `NEEDS_PHONE` row's two cells",
                     "items 4 and 8 stay", "`code_changes` 0"):
            self.assertIn(text, x17)
        self.assertNotIn("Roll X16 back too", x17)
        # #512 rows 22 and 23: both rollback cells send the X17-driven put-back of the NEEDS_PHONE row through the sheet
        # rollback rules (test below) with its own fresh copy. Item 4 needs no exception: X18's rollback runs first, so
        # that copy already holds its words.
        for step, opening in ((x16, "A rollback of X17 puts back only"), (x17, "If X16 ran, put back only")):
            rollback = step.rstrip().rstrip("|").split("|")[-1]
            put_back = rollback[rollback.index(opening):]
            self.assertIn("two cells from", put_back)
            self.assertIn("x17-rollback-before.md", put_back)
            self.assertNotIn("after-copy", rollback)
            self.assertNotIn("and item 4's cell", rollback)
        x17_rollback = x17.rstrip().rstrip("|").split("|")[-1]
        self.assertLess(x17_rollback.index("roll X18 back first"), x17_rollback.index("-x17-rollback-before.md"))
        self.assertIn("saved after any X18 rollback", x17_rollback)
        self.assertNotIn("after X17's dry run passes", x16)

    # #512 row 23 (PR 589 G2 L1): the sheet rollbacks are written steps with no code behind them, so these tests hold
    # their words. A rollback never puts old words over a colleague's edit, whenever it was made: only a cell that still
    # holds the step's own words is put back, and every other difference is named and left.
    def sheet_rollbacks(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        cells = {line.split("|")[1].strip(): line.rstrip().rstrip("|").split("|")[-1]
                 for line in runbook.splitlines() if re.match(r"\| X1[1467] \|", line)}
        self.assertEqual(sorted(cells), ["X11", "X14", "X16", "X17"])
        start = "**Sheet rollback rules (X11, X14, X16 and X17):**"
        self.assertEqual(runbook.count(start), 1)
        rules = runbook[runbook.index(start):runbook.index("**Live-update pause")]
        numbered = dict(re.findall(r"^(\d)\. (.*)$", rules, re.M))
        self.assertEqual(sorted(numbered), list("123456"))
        return cells, rules, numbered

    def test_sheet_rollbacks_follow_one_set_of_rules_and_never_put_back_any_other_difference(self):
        cells, rules, _ = self.sheet_rollbacks()
        for step, cell in cells.items():
            with self.subTest(step=step):
                self.assertIn("by the sheet rollback rules below", cell.lower())
                self.assertNotIn("any other difference is put back", cell)
                self.assertNotIn("compare with that copy: no difference", cell)
        self.assertIn("puts back only a cell that still holds the words the step itself wrote. Any other difference is "
                      "reported and left as it is.", rules)

    def test_sheet_rollback_keeps_and_names_an_edit_made_after_the_fresh_copy(self):
        _, _, rule = self.sheet_rollbacks()
        for text in ("Save a fresh copy first", "read every cell of each tab the step changed", "private mailbox",
                     "pushed and read back"):
            self.assertIn(text, rule["1"])
        # An edit made before the write: the place is looked at again, and other words are left.
        for text in ("Straight before each write, find the place by its name again",
                     "Write only if its name is there once and it still holds the step's words exactly",
                     "If it holds anything else, leave it, report it and go on with the next place"):
            self.assertIn(text, rule["3"])
        # PR 653 G2 M3: a note that a colleague typed beside the step's words is never removed with the row.
        self.assertIn("Remove a row or a column only if every other cell in it is empty", rule["3"])
        # An edit made before the second read: named, never put back. Only the rollback's own slip is.
        self.assertIn("Read every cell again and compare with the fresh copy", rule["4"])
        for text in ("is someone's edit, also one made after the fresh copy was saved: leave it and name it in the report "
                     "(the cell, its words in the fresh copy, its words now)", "The one exception is a slip of the "
                     "rollback itself: a wrong cell that now holds the words the rollback put back, or a wrong cell or row "
                     # PR 653 G2 L1: for every step, a wrong removal by the rollback is not taken for someone's edit.
                     "cleared or removed while the one the rollback counted as cleared or removed is still there",
                     "If it is not clear whose change it is, leave it and ask"):
            self.assertIn(text, rule["5"])

    def test_sheet_rollback_finds_a_moved_row_and_stops_on_a_missing_or_doubled_name(self):
        _, _, rule = self.sheet_rollbacks()
        for text in ("by its name in the fresh copy, never by its old address",
                     "If any name is missing or there more than once, write nothing at all and report it"):
            self.assertIn(text, rule["2"])
        # PR 653 G2 M1: a row that moved, also through the rollback's own removals, is found again and never stops it.
        # Only a name that is gone or doubled does, and a second try can then finish.
        self.assertIn("because rows may have moved, also through the rollback's own removals", rule["3"])
        self.assertIn("If its name is gone or there twice, stop, report what was put back and what was not, and ask",
                      rule["3"])
        self.assertNotIn("moved or gone", rule["3"])
        # PR 653 G2 L7: so does a row that a colleague deleted for good, once the answer says so.
        self.assertIn("A second try after a stop starts at rule 1 with a new fresh copy. It skips a place that an earlier "
                      "report lists as put back, or whose name the answer says is gone for good: that name is not looked "
                      "for again in that place, and is still looked for in every other place", rule["6"])
        # PR 663 G2 L4: `CANCELLED` stands on two tabs, and X11's undo writes in item 8 twice.
        self.assertIn("One name can stand in two places (`CANCELLED` is on two tabs), and one item can have two texts to "
                      "put back (item 8 in X11's undo): each counts on its own", rule["6"])
        self.assertIn("matching rows by their words and not by their row number", rule["4"])
        self.assertIn("what stood below a removed row or right of a removed column has moved up or left, word for word the "
                      "same", rule["4"])

    # X11 (live) wrote a column in the tab that holds the travellers' data, and its live report gives some of its texts
    # only by their meaning. A `Cancelled` the consultant picked is not X11's, so with one there nothing is changed.
    def test_x11_rollback_keeps_the_consultants_picks_and_saves_no_traveller_data(self):
        x11 = self.sheet_rollbacks()[0]["X11"]
        for text in ("Only after X12 is rolled back", "-x11-rollback-before.md", "hold only row 1's headers and the `Trip "
                     "status` column, because no traveller's data goes into the mailbox",
                     "The names are the `Trip status` header, the `CANCELLED` status on both other tabs, and items 4, 8, 9, "
                     "11 and 12", "come from its live report", "version history of 17 Dec 2026 between 21:54 and 22:04 SGT",
                     "and leave them and report it if they cannot be read there"):
            self.assertIn(text, x11)
        self.assertIn("a column by its header", self.sheet_rollbacks()[2]["2"])

    # PR 653 G2 M1 and M2: the column goes first (a filled one stops everything), then the letters that depend on it, and
    # the rows last. Of X16 only the item 8 sentence goes back: its other texts follow X17 and X18, which may stay live.
    def test_x11_rollback_runs_in_an_order_that_can_finish_and_takes_back_only_item_8_of_x16(self):
        x11 = self.sheet_rollbacks()[0]["X11"]
        marks = [x11.index(text) for text in (
            "In this order: (1) Delete the `Trip status` column. If any cell below its header is filled, change nothing at "
            "all and ask", "(2) On `How to use`, put back the column letters X11 changed in items 4, 8 and 9; the rest of "
            "each item stays as it reads now", "(3) If X16 ran, put back only its sentence in item 8",
            "because it tells people to pick Cancelled in `Trip status`", "X16's other texts stay: they follow X17 and X18",
            "(4) On `Lists`, `CANCELLED` goes back to the `(spare)` it replaced",
            "(5) On `How to use`, remove items 12 and 11 and the `CANCELLED` row")]
        self.assertEqual(marks, sorted(marks))
        self.assertNotIn("undo X16 first", x11)

    # PR 653 G2 L2: a wrongly deleted column comes back alone, never by restoring a whole old version.
    def test_x11_rollback_never_restores_a_whole_old_version(self):
        x11 = self.sheet_rollbacks()[0]["X11"]
        for text in ("If another column is gone in place of `Trip status`, stop and ask", "that column only; never restore "
                     "a whole version, which undoes everybody's newer edits"):
            self.assertIn(text, x11)

    # The X16 edit itself: its check afterwards leaves a colleague's edit alone too, and puts back only its own slip.
    def test_x16_check_after_the_edit_reports_any_other_difference_and_leaves_it(self):
        (x16,) = [line for line in RUNBOOK.read_text(encoding="utf-8").splitlines() if line.startswith("| X16 |")]
        what = x16.split("|")[3]
        check = what[what.index("After the edit, read every cell of the tab again"):]
        for text in ("matching rows as in rule 4 of the sheet rollback rules below", "Any other difference is someone's edit: "
                     "name it in the report and leave it as it is", "The one exception is a slip of this step itself, a wrong "
                     "cell that now holds one of the new words"):
            self.assertIn(text, check)
        self.assertNotIn("is put back from the before-copy at once", what)
        self.assertIn("only the cells of those four texts differ, each now holding its new words exactly", check)

    # PR 653 G2 L4: the X16 edit never replaces a `NEEDS_PHONE` text that a colleague reworded.
    def test_x16_edit_writes_only_over_the_words_it_knows(self):
        (x16,) = [line for line in RUNBOOK.read_text(encoding="utf-8").splitlines() if line.startswith("| X16 |")]
        what = x16.split("|")[3]
        stop = what[what.index("Stop and report, changing nothing, if"):what.index("After the edit, read every cell")]
        for text in ("if either of that row's two texts is not X14's own word for word (its live report has them",
                     "Straight before each write, find the place by its name again; if the old words are no longer there, "
                     "stop, report and ask"):
            self.assertIn(text, stop)

    # X14 ran without saving a copy, so its live report gives the words it wrote. Saving the validation rule in Chrome
    # resets its help text (seen at X14): it goes back at once, or a second try would copy the reset text as the old one.
    # PR 653 G2 L6: it is read again just before the save, so a colleague's newer help text is what goes back.
    # PR 653 G2 L5: the live workflow writes `NEEDS_PHONE` until X15 is rolled back.
    def test_x14_rollback_puts_back_only_what_x14_wrote(self):
        x14 = self.sheet_rollbacks()[0]["X14"]
        for text in ("Only after X15 is rolled back (and X17 and X18 before it, if they ran), because until then the live "
                     "workflow writes this status", "for the `Lists` and `How to use` tabs and the `Code status` validation "
                     "rule (range and help text)", "-x14-rollback-before.md", "X14 saved no before-copy",
                     "come from its live report"):
            self.assertIn(text, x14)
        self.assertNotIn("help text from the fresh copy", x14)
        marks = [x14.index(text) for text in (
            "(1) On `Lists`, clear the one cell that holds exactly `NEEDS_PHONE` (or put back the `(spare)` it held)",
            "(2) Put the validation rule's range back only if it is still the range X14 set. Saving the rule in Chrome "
            "resets its help text to Google's default",
            "so read the help text again straight before the save and put that text back at once",
            "(3) On `How to use`, remove the `NEEDS_PHONE` row")]
        self.assertEqual(marks, sorted(marks))

    def test_x16_rollback_saves_its_own_fresh_copy_and_finds_its_rows_by_name(self):
        x16 = self.sheet_rollbacks()[0]["X16"]
        full = x16[:x16.index("A rollback of X17 puts back only")]
        for text in ("-x16-rollback-before.md", "only where X16's new words still stand exactly",
                     "The names are the `NEEDS_PHONE` row of the status table, item 4 and item 8",
                     "from X16's first before-copy, found there by the same names",
                     "only X16's own sentence goes back; the rest of the item stays as it reads now"):
            self.assertIn(text, full)
        x18_alone = x16[x16.index("A rollback of X18 alone"):]
        self.assertIn("puts item 4's words back to \"runs every 15 minutes from 9 am to 9:45 pm\", by the same rules (fresh "
                      "copy `...-x18-rollback-before.md`)", x18_alone)
        (x18,) = [line for line in RUNBOOK.read_text(encoding="utf-8").splitlines() if line.startswith("| X18 |")]
        self.assertIn("If X16 already ran, roll its item 4 back too (X16's rollback column)", x18)

    # PR 653 G2 L8: the X16 change can stop half-way and run again. The second run leaves the texts already changed, so its
    # before-copy holds new words: every rollback that takes old words from X16's copies reads the first one.
    def test_x16_run_twice_is_rolled_back_from_its_first_before_copy(self):
        cells = self.sheet_rollbacks()[0]
        (x16,) = [line for line in RUNBOOK.read_text(encoding="utf-8").splitlines() if line.startswith("| X16 |")]
        what = x16.split("|")[3]
        for text in ("If X16 runs more than once, the copy to undo from is the first one from a run that changed a text: a "
                     "later copy already holds new words", "(a text that already reads its new words exactly is left as it is "
                     "and reported)", "put that cell back from this run's before-copy"):
            self.assertIn(text, what)
        for step, count in (("X16", 2), ("X17", 1)):
            with self.subTest(step=step):
                self.assertEqual(len(re.findall(r"\bbefore-copy", cells[step])), count)
                self.assertEqual(cells[step].count("first before-copy"), count)
        # PR 663 G2 L3: somebody who undoes X17 reads only X17's row, so it says which first copy counts.
        self.assertIn("from X16's first before-copy (the first one from a run that changed a text), by the sheet rollback "
                      "rules below", cells["X17"])

    # PR 653 G2 L9: each workflow rollback puts a whole older workflow back, so the later steps are rolled back first, each
    # by its own column (which also puts its sheet texts back).
    def test_workflow_rollbacks_undo_the_later_steps_first(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        cells = {line.split("|")[1].strip(): line.rstrip().rstrip("|").split("|")[-1]
                 for line in runbook.splitlines() if re.match(r"\| X1[0-9] \|", line)}
        for step, later, included in (("X12", "X15", "X17 and X18 included"), ("X15", "X17", "X18 included")):
            with self.subTest(step=step):
                first = (f"If {later} already ran, roll {later} back first (its rollback column, {included}), so {step}'s "
                         "backup never undoes a later step unseen; then PUT the backup's nodes")
                self.assertTrue(cells[step].strip().startswith(first), cells[step])
        self.assertIn("If X18 already ran, roll X18 back first (its rollback column", cells["X17"])

    # PR 663 G2 L1 and L2: the undo of X8, X9 and X10 puts a whole older workflow back too, and every workflow undo from X8
    # on runs inside one live-update pause.
    def workflow_undo(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        cells = {line.split("|")[1].strip(): line.rstrip().rstrip("|").split("|")[-1].strip()
                 for line in runbook.splitlines() if re.match(r"\| X[0-9]+ \|", line)}
        start = "**Workflow undo order (X8, X9, X10, X12, X15, X17 and X18):**"
        self.assertEqual(runbook.count(start), 1)
        rules = runbook[runbook.index(start):runbook.index("**Sheet rollback rules")]
        numbered = dict(re.findall(r"^(\d)\. (.*)$", rules, re.M))
        self.assertEqual(sorted(numbered), list("1234"))
        return runbook, cells, rules, numbered

    def test_every_workflow_undo_runs_newest_first_inside_one_pause(self):
        runbook, cells, _, rule = self.workflow_undo()
        for step in ("X8", "X9", "X10"):
            with self.subTest(step=step):
                self.assertTrue(cells[step].startswith(
                    "First undo every later workflow step that ran, newest first, all inside one live-update pause (workflow "
                    "undo order below); then PUT the backup's nodes, connections and settings back (without `staticData`); "
                    "read back."), cells[step])
        for step in ("X12", "X15"):
            with self.subTest(step=step):
                self.assertIn("read back. All of it runs inside one live-update pause (workflow undo order below", cells[step])
        self.assertIn("First undo every later step of this list that ran, newest first, each by its own rollback column",
                      rule["1"])
        for text in ("X12 and X15 included, runs inside one live-update pause", "only one resume, after the last PUT",
                     "after the undo of X9 or X8 that is 10:00 SGT, once a day"):
            self.assertIn(text, rule["2"])
        pause = runbook[runbook.index("**Live-update pause"):runbook.index("Agent UAT after X6")]
        self.assertIn("(X17 and later, and the undo of any step from X8 on;", pause)
        self.assertIn("After the undo of X9 or X8 the workflow starts once a day, at 10:00 SGT, so the proof waits for 10:00",
                      pause)
        self.assertIn("X9's undo takes X10 to X18 away too", runbook[runbook.index("- Back to once a day"):])

    # The versions before X12 do not know `CANCELLED`: run on a made-up sheet, they give a ticked `CANCELLED` row its ended
    # code back with the full end date (or make the code that was never made).
    def test_undo_of_x12_or_an_older_step_leaves_cancelled_codes_ended(self):
        _, cells, _, rule = self.workflow_undo()
        marks = [rule["3"].index(text) for text in (
            "the versions before X12 do not know `CANCELLED`", "Before the pause, the consultant unticks Ready on every row "
            "that is `CANCELLED` or has `Cancelled` picked", "Read the sheet again inside the pause, straight before the "
            "first PUT", "If one is still ticked, PUT nothing, resume and ask")]
        self.assertEqual(marks, sorted(marks))
        for text in ("what to do first with the cancelled rows", "undo X11 next or tell the consultant", "set the live "
                     "`trip_status` role to `''` instead"):
            self.assertIn(text, cells["X12"])

    # The sender and the health workflow serve every other alert too, so an old backup never goes over their later changes.
    def test_older_undos_never_take_other_changes_away(self):
        _, cells, rules, rule = self.workflow_undo()
        self.assertIn("goes away too: name it in the report", rule["4"])
        for step in ("X2", "X7"):
            with self.subTest(step=step):
                self.assertIn("only if nothing else changed there since", cells[step])
        self.assertIn("The undo of X2 to X6 is only for the time before the next step ran", rules)
        # X18's undo leaves item 4 at the day window; without X9 the workflow runs once a day.
        for text in ('If X16 ran, item 4 of the `How to use` tab then goes back to "runs every morning at 10:00"',
                     "by the sheet rollback rules below", "-x9-rollback-before.md"):
            self.assertIn(text, cells["X9"])

    # #355 row 18 (owner INT-AUT355-006, 19 Dec 2026): X18 takes the export live inside a live-update pause, which
    # replaces the off-hours window for every later live write (none is left once runs go around the clock).
    def test_runbook_x18_and_the_live_update_pause(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        steps = {line.split("|")[1].strip(): line for line in runbook.splitlines() if re.match(r"\| X1[0-9] \|", line)}
        x18 = steps["X18"]
        for text in ('"OK XT CODES 24 HOURS"', "X17 is done", "inside one live-update pause", "drift check against the X17 "
                     "result", "`Every 15 Min`", "`*/15 * * * *`", "`Decide Code Writes`", "`Build Error Alert`",
                     "`Unexpected Alert Once A Day`", "never send `staticData`", "read back by sha256",
                     "`code_changes` 0", '"tried again from midnight."', "`node:Every 15 Min`", "`*/15 9-21 * * *` again",
                     "Inside a live-update pause"):
            self.assertIn(text, x18)
        self.assertNotIn("09:00-21:50", x18)
        self.assertIn("inside a live-update pause", steps["X17"])
        self.assertIn("needs no live-update pause", steps["X16"])
        pause = runbook[runbook.index("**Live-update pause"):runbook.index("Agent UAT after X6")]
        for text in ("Not between 07:00 and 08:30 SGT", "deactivate", "`active` false", "skipped, not made up",
                     "no running execution", "30 minutes", "activate the workflow", "`active` true", "`xtDay`", "`xtHeld`",
                     "durable floor", "under 15 minutes", "rollback runs inside a pause",
                     "that check is what protects the X9 writes"):
            self.assertIn(text, pause)
        self.assertIn("Owner UAT after X18", runbook)
        self.assertIn("up to 96 times", runbook)
        for doc in (runbook, README.read_text(encoding="utf-8"), ROOT_README.read_text(encoding="utf-8")):
            self.assertIn("X18", doc)
        self.assertIn("day and night", "\n".join(self.nodes[n]["parameters"]["content"] for n in STICKIES))

    # #355 row 18, PR 544 G2 round 1. M1: an `active` true read-back does not show the trigger registered again (a
    # failed registration still reads active, and the daily health check reads only active or missing), so the resume
    # must see a real run start, with one retry, then roll back. L1: the static-data note is taken with no run in
    # flight. L2: X17 is pinned to the follow-ups export and its rollback rolls X18 back first. L3: the owner is told a
    # lasting problem is emailed again at about midnight.
    def test_live_update_pause_proves_the_resume_and_pins_x17(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        steps = {line.split("|")[1].strip(): line for line in runbook.splitlines() if re.match(r"\| X1[0-9] \|", line)}
        pause = runbook[runbook.index("**Live-update pause"):runbook.index("Agent UAT after X6")]
        numbered = dict(re.findall(r"^(\d)\. (.*)$", pause, re.M))
        self.assertEqual(sorted(numbered), list("1234567"))
        resume = numbered["6"]
        # M1: a run start seen at the next quarter-hour, in this order: activate, read back, run proof, retry, rollback.
        for text in ("does not prove the trigger is registered", "next quarter-hour start", "about 2 minutes",
                     "an execution of the workflow that started at or after that quarter-hour",
                     "deactivate and activate once more", "Still none: roll the step back", "report it to the Controller"):
            self.assertIn(text, resume)
        marks = ("activate the workflow", "read back `active` true and the trigger's cron", "prove a run starts",
                 "once more", "roll the step back")
        self.assertEqual([resume.index(m) for m in marks], sorted(resume.index(m) for m in marks))
        x18_cells = steps["X18"].rstrip().rstrip("|").split("|")
        self.assertIn("see the first run start at the next quarter-hour (pause step 6)", x18_cells[3])
        self.assertIn("with its run proof (pause step 6", x18_cells[-1])
        # L1: noted after the wait (no run in flight), compared before the activate, no self-contradicting clause.
        self.assertIn("no running execution", numbered["3"])
        self.assertIn("Only now, with no run in flight, note", numbered["4"])
        for key in ("`xtDay`", "`xtHeld`"):
            self.assertIn(key, numbered["4"])
            self.assertNotIn(key, numbered["2"])
        self.assertIn("must equal the step 4 note", resume)
        self.assertLess(resume.index("must equal the step 4 note"), resume.index("activate the workflow"))
        self.assertNotIn("Before the pause, note", pause)
        self.assertNotIn("changed only by the step's manual run", runbook)
        # L2: X17 from the follow-ups export only, no `active` true inside a pause, X18 rolled back before X17.
        x17_cells = steps["X17"].rstrip().rstrip("|").split("|")
        for text in ("main's merge 9e0a8b4", "never a later export", "inside a live-update pause"):
            self.assertIn(text, x17_cells[3])
        self.assertNotIn("`active` true", steps["X17"])
        rollback = x17_cells[-1]
        self.assertIn("Inside a live-update pause", rollback)
        self.assertLess(rollback.index("If X18 already ran, roll X18 back first"), rollback.index("PUT X17's backup"))
        # L3: the daily repeat of a lasting problem moves to about midnight.
        owner = runbook[runbook.index("## For the owner"):runbook.index("**In-store uses:**")]
        self.assertIn("a problem that lasts is emailed again at about midnight each day", owner)

    # #355 row 20, PR 544 G2 round 2. L5: the running-execution check names the one query that can see a run of this
    # workflow (n8n's default list hides running ones, and the export saves no run, errors included). L6: while the
    # live cron is still `*/15 9-21 * * *`, a night resume starts no run until 09:00, so the run proof waits for the
    # next cron start and X17 itself runs in the day. L7: an X17 rollback after X18 is one pause over both PUTs, then
    # one resume with its run proof (X18's rollback must not resume in between).
    def test_live_update_pause_query_night_cron_and_one_pause_rollback(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        steps = {line.split("|")[1].strip(): line for line in runbook.splitlines() if re.match(r"\| X1[0-9] \|", line)}
        pause = runbook[runbook.index("**Live-update pause"):runbook.index("Agent UAT after X6")]
        numbered = dict(re.findall(r"^(\d)\. (.*)$", pause, re.M))
        query = "`GET /api/v1/executions?workflowId=<id>&status=running`"
        # L5: the query in steps 3 and 6, and why only it can see a run.
        for step in ("3", "6"):
            self.assertIn(query, numbered[step])
        self.assertIn("no run of this workflow is saved, errors included", numbered["3"])
        settings = self.workflow["settings"]
        self.assertEqual((settings["saveDataErrorExecution"], settings["saveDataSuccessExecution"],
                          settings["saveManualExecutions"]), ("none", "none", False))
        self.assertNotIn("the same local-API execution list as step 3's check", runbook)
        # L6: the proof waits for the next start of the live cron; X17 runs in the day.
        resume = numbered["6"]
        for text in ("while the live cron is still `*/15 9-21 * * *`", "X17, its rollback and X18's rollback",
                     "starts no run until 09:00", "the proof waits for the next cron start"):
            self.assertIn(text, resume)
        self.assertLess(resume.index("prove a run starts"), resume.index("the proof waits for the next cron start"))
        # PR 553 G2 L1: the night boundary is the last cron start, 21:45, everywhere (never 22:00), and X17's proof
        # comes at the next cron start, which is within 15 minutes only between 09:00 and 21:45.
        self.assertIn("a resume after 21:45 SGT", resume)
        self.assertNotIn("22:00", resume)
        self.assertIn("X17's proof comes at the next cron start (within 15 minutes only between 09:00 and 21:45)", resume)
        self.assertNotIn("follows within 15 minutes", resume)
        x18_rollback = steps["X18"].rstrip().rstrip("|").split("|")[-1]
        self.assertIn("between 21:45 and 09:00 SGT the restored cron starts no run", x18_rollback)
        self.assertNotIn("22:00", x18_rollback)
        x17_cells = steps["X17"].rstrip().rstrip("|").split("|")
        self.assertIn("X17 runs in the day", x17_cells[3])
        self.assertNotIn("outside 09:00-21:50 SGT", steps["X17"])
        # L7: one pause, both PUTs, then one resume with its run proof, in that order.
        rollback = x17_cells[-1]
        marks = ("one live-update pause covers both PUTs", "If X18 already ran, roll X18 back first",
                 "without its resume", "PUT X17's backup", "then one resume with its run proof (pause step 6")
        for mark in marks:
            self.assertIn(mark, rollback)
        self.assertEqual([rollback.index(m) for m in marks], sorted(rollback.index(m) for m in marks))
        self.assertIn("the proof waits for the 09:00 start", rollback)

    # #512 row 7 (PR 513 G2 L5), #355 rows 9 and 10 (X11-X15 live L1, L2), and the docs of the rows above
    def test_runbook_live_steps_and_docs_for_the_follow_up_rows(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        steps = {line.split("|")[1].strip(): line for line in runbook.splitlines() if re.match(r"\| X1[0-9] \|", line)}
        self.assertIn("the three notes", steps["X12"])
        self.assertNotIn("four notes", runbook)
        # Drift baselines in either go-live order (both went live on 17 Dec 2026, X12 first).
        self.assertIn("X15 result if X15 went live first", steps["X12"])
        self.assertIn("X12 result", steps["X15"])
        self.assertIn("X10 result if X15 goes live first", steps["X15"])
        # The How to use text change is a live step with its own OK, never an edit outside one.
        for text in ("OK XT SHEET HOW TO USE", "item 4", "item 8", "every 15 minutes", "Trip status", "`NEEDS_PHONE` row",
                     "country code"):
            self.assertIn(text, steps["X16"])
        for text in ("OK XT CODES FOLLOW-UPS", "X15 result", "Check Intake Rows", "Decide Code Writes"):
            self.assertIn(text, steps["X17"])
        for text in (NP_INVALID, NP_ABSENT, NOTE_SHEET_END, NOTE_DATES, "`phone_shared`", "wherever it sits in the sheet",
                     "INT-AUT512-002", "its own step XP-L1"):
            self.assertIn(text, runbook)
        self.assertNotIn("foreign member numbers is merged", runbook)  # the till tool's update merged (PR 525)
        self.assertNotIn("If they have only a foreign number", runbook)
        self.assertNotIn("Singapore mobile", "\n".join(self.nodes[n]["parameters"]["content"] for n in STICKIES))
        self.assertNotIn("comes back until 23:59 that day", runbook)
        notes = "\n".join(self.nodes[n]["parameters"]["content"] for n in STICKIES)
        self.assertIn("cancelled with its code", notes)
        root = ROOT_README.read_text(encoding="utf-8")
        (xt_row,) = [line for line in root.splitlines() if line.startswith("| XT trip discount codes")]
        self.assertNotIn("Built, not live yet", xt_row)
        self.assertIn("live since 17 Dec 2026", xt_row)
