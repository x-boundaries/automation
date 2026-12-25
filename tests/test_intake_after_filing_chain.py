"""Offline contracts for the after-filing chain of the invoice intakes (#117 G1-T).

After a Town Council notice (or review note) is stored, or a consignment check result is filed and accounts
were told, the email gets its Gmail labels by name, is archived only when it was filed without review, and the
owner gets one INTAKE_TRIAL copy through XB Accounts Notice Email. A label, archive or trial copy problem never
undoes filing: it is noted on the email and the run fails after the batch with one ops alert.

Node executes the committed Code-node JavaScript and built expressions of both exports against synthetic
Gmail answers. The trial copy requests go through the real Validate Notice Request of XB Accounts Notice Email,
and the alerts through the real Validate Alert Request of XB Ops Alert Email. Every id and label here is
invented. Nothing imports, activates or executes an n8n workflow, and nothing contacts Gmail or Drive.
"""

from __future__ import annotations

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

from tests import test_town_council_notice_intake_workflow as tc_intake  # noqa: E402

TC = ROOT / "n8n-workflows" / "town_council_notice_intake.workflow.json"
CONSIGN = ROOT / "n8n-workflows" / "consignment_invoice_check.workflow.json"
ACCOUNTS = ROOT / "n8n-workflows" / "accounts_notice_email.workflow.json"
OPS = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
WORKFLOWS = {"TC-NOTICE": TC, "CONSIGN-INV": CONSIGN}

LOOP = "One Email At A Time"
PLAN = "Plan Gmail Labels"
FIND = "Find Labels To Create"
SPLIT = "One Item Per Missing Label"
CREATE = "Create Gmail Label"
COLLECT = "Collect Created Labels"
MODIFY = "Label And Archive Email"
CHECK_LABELS = "Check Labels Applied"
NOTE_LABEL = "Note Label Problem"
WANTED = "Trial Copy Wanted"
SEND_TRIAL = "Send Trial Copy"
CHECK_TRIAL = "Check Trial Copy Sent"
NOTE_TRIAL = "Note Trial Copy Problem"
REPORT = "Report Problems After Filing"
SHARED_CODE = (FIND, SPLIT, COLLECT, CHECK_LABELS, NOTE_LABEL, CHECK_TRIAL, NOTE_TRIAL)

GMAIL_ID = "18f0a1b2c3d4e5f6"
SOURCE = "Automation/Town Council"
SUPPLIER_LABEL = "Automation/Example Consignor"
REVIEW = "Automation/Needs review"
FILE_ID = "FILEID1234567"
TEST_INBOX = "ops-inbox@example.com"


def accounts_settings(test_mode: bool = True) -> dict:
    """XB Accounts Notice Email settings with every role filled and the accounts kinds live (fake addresses)."""
    return {"test_mode": test_mode, "live_kinds": "AR_OVERDUE_WEEKLY,AP_DUE,CONSIGN_MATCH,CONSIGN_REVIEW",
            "test_recipient": TEST_INBOX, "director": "director@example.com",
            "accounts_lead": "accounts-lead@example.com", "accounts_inbox": "accounts@example.com",
            "sales_lead": "sales-lead@example.com", "owner": "owner@example.com",
            "buying_lead": "buying-lead@example.com"}

HARNESS = r"""
const fs = require('fs');
const [casesPath] = process.argv.slice(2);
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
const workflows = {};
const load = (path) => (workflows[path] = workflows[path] || JSON.parse(fs.readFileSync(path, 'utf8')));
(async () => {
  const results = [];
  for (const c of cases) {
    const node = load(c.workflow).nodes.find((n) => n.name === c.node);
    const refs = c.refs || {};
    const $ = (name) => {
      // As in n8n: asking whether a step ran is always fine, reading one that did not run is an error.
      const list = () => {
        if (!(name in refs)) throw new Error('node not executed: ' + name);
        return refs[name].map((json) => ({ json }));
      };
      return { first: () => list()[0], all: list, isExecuted: name in refs };
    };
    const input = (c.input || []).map((json) => ({ json }));
    const $input = { all: () => input, first: () => input[0] };
    try {
      let output;
      if (c.expression) {
        const text = c.expression.split('.').reduce((value, key) => value[key], node.parameters);
        const body = text.replace(/^=\{\{/, '').replace(/\}\}$/, '');
        output = new Function('$json', '$', 'return (' + body + ');')(input[0] ? input[0].json : {}, $);
      } else {
        const fn = new (Object.getPrototypeOf(async function () {}).constructor)('$input', '$', node.parameters.jsCode);
        output = await fn($input, $);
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
        done = subprocess.run([node, str(script), str(cases_path)], capture_output=True, text=True, timeout=120,
                              check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-2000:])
    return json.loads(done.stdout)


def run(workflow: Path, node: str, input_items: list[dict] | None = None, refs: dict | None = None) -> dict:
    return run_cases([{"workflow": str(workflow), "node": node, "input": input_items or [], "refs": refs or {}}])[0]


def out(workflow: Path, node: str, input_items: list[dict] | None = None, refs: dict | None = None) -> list[dict]:
    result = run(workflow, node, input_items, refs)
    assert result["ok"], result
    return [item["json"] for item in result["output"]]


def expression(workflow: Path, node: str, field: str, json_item: dict | None = None, refs: dict | None = None):
    result = run_cases([{"workflow": str(workflow), "node": node, "expression": field,
                         "input": [json_item] if json_item is not None else [], "refs": refs or {}}])[0]
    assert result["ok"], result
    return result["output"]


def trial_accepted(request: dict, real_mode: bool = False) -> dict:
    """The trial request through the real Validate Notice Request (real mode: every kind live)."""
    config = accounts_settings(test_mode=not real_mode)
    result = run(ACCOUNTS, "Validate Notice Request", [config],
                 {"When Called By Another Workflow": [request], "Notice Settings": [config]})
    assert result["ok"], result
    return result["output"][0]["json"]


def ops_accepted(system: str, alert: dict) -> dict:
    result = run(OPS, "Validate Alert Request", [dict(alert, system=system)])
    assert result["ok"], result
    return result["output"][0]["json"]


def plan(label_names=(SOURCE,), archive=True, trial_copy=True) -> dict:
    return {"gmail_message_id": GMAIL_ID, "label_names": list(label_names), "archive": archive,
            "trial_copy": trial_copy, "trial": {"kind": "INTAKE_TRIAL"}}


def user_label(name: str, label_id: str) -> dict:
    return {"id": label_id, "name": name, "type": "user"}


def load(workflow: Path) -> dict:
    return json.loads(workflow.read_text(encoding="utf-8"))


class ShapeTests(unittest.TestCase):
    """Both intakes carry the same chain: same code, same wiring, closed Gmail calls."""

    def links(self, wf: dict, name: str) -> list[list[str]]:
        return [[c["node"] for c in output] for output in wf["connections"].get(name, {"main": []})["main"]]

    def test_shared_steps_are_the_same_code_in_both_intakes(self) -> None:
        tc, consign = load(TC), load(CONSIGN)
        nodes = lambda wf: {n["name"]: n for n in wf["nodes"]}
        for name in tuple(set(SHARED_CODE) - {NOTE_LABEL}) + (MODIFY, CREATE, "List Mailbox Labels", WANTED, "Any Label Missing"):
            with self.subTest(name):
                a, b = dict(nodes(tc)[name]), dict(nodes(consign)[name])
                for key in ("id", "position"):
                    a.pop(key), b.pop(key)
                if name in (WANTED, "Any Label Missing"):
                    for node in (a, b):
                        node["parameters"]["conditions"]["conditions"][0].pop("id")
                self.assertEqual(a, b)
        # Town Council takes the email's id from its loop: its plan may have given no result (n8n could not run it).
        notes = [nodes(wf)[NOTE_LABEL] for wf in (tc, consign)]
        self.assertEqual(notes[0]["type"], notes[1]["type"])
        for note in notes:
            self.assertIn("label_problem: true", note["parameters"]["jsCode"])
        # Each report names its own system and runbook, and its own stopped emails (#244 row 12, #197 row 109).
        tc_report = nodes(tc)[REPORT]["parameters"]["jsCode"]
        consign_report = nodes(consign)[REPORT]["parameters"]["jsCode"]
        self.assertIn("one TC-NOTICE alert", tc_report)
        self.assertIn("one CONSIGN-INV alert", consign_report)
        self.assertIn("docs/town_council_notice_intake.md (After filing)", tc_report)
        self.assertIn("docs/consignment_invoice_check.md (After filing)", consign_report)

    def test_wiring_never_lets_a_label_or_trial_problem_stop_the_batch(self) -> None:
        for system, path in WORKFLOWS.items():
            wf = load(path)
            with self.subTest(system):
                gate = self.links(wf, "Label This Email") if system == "CONSIGN-INV" else None
                if gate is None:
                    self.assertEqual([["List Mailbox Labels"], ], self.links(wf, PLAN)[:1])
                else:
                    self.assertEqual([["Label This Email"]], self.links(wf, PLAN)[:1])
                    self.assertEqual([["List Mailbox Labels"], [WANTED]], gate)
                self.assertEqual([[FIND], [NOTE_LABEL]], self.links(wf, "List Mailbox Labels"))
                self.assertEqual([["Any Label Missing"], [NOTE_LABEL]], self.links(wf, FIND))
                self.assertEqual([[SPLIT], [MODIFY]], self.links(wf, "Any Label Missing"))
                self.assertEqual([[CREATE], [NOTE_LABEL]], self.links(wf, SPLIT))
                self.assertEqual([[COLLECT]], self.links(wf, CREATE))
                self.assertEqual([[MODIFY], [NOTE_LABEL]], self.links(wf, COLLECT))
                self.assertEqual([[CHECK_LABELS], [NOTE_LABEL]], self.links(wf, MODIFY))
                self.assertEqual([[WANTED], [NOTE_LABEL]], self.links(wf, CHECK_LABELS))
                self.assertEqual([[WANTED]], self.links(wf, NOTE_LABEL))
                # The consignment check adds its AP approval row (#117 G1-AP1) after the trial copy, then loops.
                after = "Plan Approval Row" if system == "CONSIGN-INV" else LOOP
                self.assertEqual([[SEND_TRIAL], [after]], self.links(wf, WANTED))
                self.assertEqual([[CHECK_TRIAL], [NOTE_TRIAL]], self.links(wf, SEND_TRIAL))
                self.assertEqual([[after], [NOTE_TRIAL]], self.links(wf, CHECK_TRIAL))
                self.assertEqual([[after]], self.links(wf, NOTE_TRIAL))
                # Town Council also takes the waiting label off (tests/test_intake_year_folders.py).
                release = ["Find Emails No Longer Waiting"] if system == "TC-NOTICE" else []
                self.assertEqual([REPORT] + release, self.links(wf, LOOP)[0])
                nodes = {n["name"]: n for n in wf["nodes"]}
                self.assertEqual("continueRegularOutput", nodes[CREATE]["onError"])
                for name in (NOTE_LABEL, NOTE_TRIAL, REPORT):
                    self.assertNotIn("onError", nodes[name], name)

    def test_gmail_calls_only_list_create_and_label(self) -> None:
        for system, path in WORKFLOWS.items():
            wf = load(path)
            nodes = {n["name"]: n for n in wf["nodes"]}
            with self.subTest(system):
                calls = {name: (nodes[name]["parameters"]["method"], nodes[name]["parameters"]["url"])
                         for name in ("List Mailbox Labels", CREATE, MODIFY)}
                self.assertEqual(("GET", "https://gmail.googleapis.com/gmail/v1/users/me/labels"), calls["List Mailbox Labels"])
                self.assertEqual(("POST", "https://gmail.googleapis.com/gmail/v1/users/me/labels"), calls[CREATE])
                calls_text = json.dumps([nodes[name]["parameters"] for name in ("List Mailbox Labels", CREATE, MODIFY)])
                code_text = json.dumps([nodes[name]["parameters"] for name in SHARED_CODE + (PLAN, REPORT)])
                # Never marks read, sends, trashes, deletes or empties another label.
                for word in ("UNREAD", "trash", "delete", "/send", "batchModify", "threads"):
                    self.assertNotIn(word, calls_text, word)
                self.assertIsNone(re.search(r"UNREAD|removeLabelIds", code_text))
                # The only label removed is INBOX, and only when archiving.
                self.assertEqual(1, calls_text.count("removeLabelIds"))
                self.assertIn("removeLabelIds: $json.archive === true ? ['INBOX'] : []", calls_text)
                for name in ("List Mailbox Labels", CREATE, MODIFY):
                    self.assertEqual("gmailOAuth2", nodes[name]["parameters"]["nodeCredentialType"], name)
                    self.assertNotIn("credentials", nodes[name], name)
                send = nodes[SEND_TRIAL]["parameters"]
                self.assertEqual("REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID", send["workflowId"]["value"])
                self.assertEqual({"kind", "ref", "short", "lines"}, set(send["workflowInputs"]["value"]))
                self.assertIs(True, send["options"]["waitForSubWorkflow"])

    def test_modify_adds_the_labels_and_removes_only_inbox_when_archiving(self) -> None:
        ready = dict(plan((SOURCE, REVIEW)), label_ids={SOURCE: "Label_1", REVIEW: "Label_2"})
        url = expression(TC, MODIFY, "url", ready)
        self.assertEqual("https://gmail.googleapis.com/gmail/v1/users/me/messages/" + GMAIL_ID + "/modify", url)
        body = json.loads(expression(TC, MODIFY, "jsonBody", ready))
        self.assertEqual({"addLabelIds": ["Label_1", "Label_2"], "removeLabelIds": ["INBOX"]}, body)
        body = json.loads(expression(TC, MODIFY, "jsonBody", dict(ready, archive=False)))
        self.assertEqual({"addLabelIds": ["Label_1", "Label_2"], "removeLabelIds": []}, body)
        self.assertEqual("x%2Fy", expression(TC, MODIFY, "url", dict(ready, gmail_message_id="x/y")).split("/")[-2])
        create = json.loads(expression(TC, CREATE, "jsonBody", {"name": REVIEW}))
        self.assertEqual({"name": REVIEW, "labelListVisibility": "labelShow", "messageListVisibility": "show"}, create)


class LabelStepTests(unittest.TestCase):
    def test_find_matches_user_labels_by_name_then_by_case(self) -> None:
        answer = {"labels": [{"id": "INBOX", "name": "INBOX", "type": "system"},
                             {"id": "Label_9", "name": REVIEW.upper(), "type": "system"},
                             user_label("automation/needs review", "Label_2"), user_label(SOURCE, "Label_1")]}
        (found,) = out(TC, FIND, [answer], {PLAN: [plan((SOURCE, REVIEW))]})
        self.assertEqual(({SOURCE: "Label_1", REVIEW: "Label_2"}, []), (found["label_ids"], found["missing"]))
        (found,) = out(TC, FIND, [{"labels": []}], {PLAN: [plan((SOURCE, REVIEW))]})
        self.assertEqual(({}, [SOURCE, REVIEW]), (found["label_ids"], found["missing"]))
        self.assertEqual([{"name": SOURCE}, {"name": REVIEW}], out(TC, SPLIT, [found]))
        for bad in ({}, {"labels": "x"}, {"error": {"message": "403"}}):
            result = run(TC, FIND, [bad], {PLAN: [plan()]})
            self.assertFalse(result["ok"])
            self.assertTrue(result["error"].startswith("GMAIL_LABELS_UNREADABLE"), result)

    def test_collect_needs_every_missing_label_created(self) -> None:
        found = dict(plan((SOURCE, REVIEW)), label_ids={SOURCE: "Label_1"}, missing=[REVIEW])
        (ready,) = out(TC, COLLECT, [{"id": "Label_2", "name": REVIEW}], {FIND: [found]})
        self.assertEqual(({SOURCE: "Label_1", REVIEW: "Label_2"}, []), (ready["label_ids"], ready["missing"]))
        for created in ([{"error": {"message": "409 label exists"}}], [{"id": "Label_3", "name": "Other"}], [{}]):
            result = run(TC, COLLECT, created, {FIND: [found]})
            self.assertFalse(result["ok"])
            self.assertTrue(result["error"].startswith("GMAIL_LABEL_CREATE_FAILED"), result)

    def test_check_labels_needs_every_label_and_inbox_gone_when_archiving(self) -> None:
        found = dict(plan((SOURCE, REVIEW)), label_ids={SOURCE: "Label_1", REVIEW: "Label_2"}, missing=[])
        good = {"id": GMAIL_ID, "labelIds": ["Label_1", "Label_2", "UNREAD"]}
        self.assertEqual([{"gmail_message_id": GMAIL_ID, "label_problem": False}],
                         out(TC, CHECK_LABELS, [good], {FIND: [found]}))
        kept = dict(found, archive=False)
        self.assertTrue(run(TC, CHECK_LABELS, [dict(good, labelIds=["INBOX", "Label_1", "Label_2"])], {FIND: [kept]})["ok"])
        # Labels created this run come from Collect Created Labels.
        missing = dict(found, label_ids={SOURCE: "Label_1"}, missing=[REVIEW])
        self.assertTrue(run(TC, CHECK_LABELS, [good], {FIND: [missing], COLLECT: [found]})["ok"])
        for answer in (dict(good, labelIds=["Label_1"]), dict(good, labelIds=["INBOX", "Label_1", "Label_2"]),
                       dict(good, id="0000000000000000"), {}):
            result = run(TC, CHECK_LABELS, [answer], {FIND: [found]})
            self.assertFalse(result["ok"], answer)
            self.assertTrue(result["error"].startswith("GMAIL_LABEL_UNCONFIRMED"), result)
        self.assertEqual([{"gmail_message_id": GMAIL_ID, "label_problem": True}],
                         out(TC, NOTE_LABEL, [{"error": "x"}], {"One Email At A Time": [{"id": GMAIL_ID}]}))

    def test_trial_copy_counts_as_done_only_when_sent_or_already_sent(self) -> None:
        wanted = {"gmail_message_id": GMAIL_ID, "label_problem": False}
        for answer in ({"outcome": "sent", "reason": ""}, {"outcome": "held", "reason": "NOTICE_DUPLICATE"}):
            self.assertEqual([dict(wanted, trial_problem=False)], out(TC, CHECK_TRIAL, [answer], {WANTED: [wanted]}))
        for answer in ({"outcome": "held", "reason": "NOTICE_FLOOD"}, {"outcome": "rejected", "reason": "NOTICE_LINES"},
                       {"outcome": "send_failed", "reason": "a b"}, {}):
            result = run(TC, CHECK_TRIAL, [answer], {WANTED: [wanted]})
            self.assertFalse(result["ok"], answer)
            self.assertTrue(result["error"].startswith("TRIAL_COPY_FAILED"), result)
        self.assertEqual([dict(wanted, trial_problem=True)], out(TC, NOTE_TRIAL, [{"error": "x"}], {WANTED: [wanted]}))
        self.assertIs(True, expression(TC, WANTED, "conditions.conditions.0.leftValue", {}, {PLAN: [plan()]}))
        self.assertIs(False, expression(TC, WANTED, "conditions.conditions.0.leftValue", {},
                                        {PLAN: [plan(trial_copy=False)]}))


class ReportTests(unittest.TestCase):
    def test_nothing_to_report_ends_the_run_quietly(self) -> None:
        for path in WORKFLOWS.values():
            handled = [{"gmail_message_id": GMAIL_ID, "label_problem": False, "trial_problem": False, "approval_problem": False}, {}]
            self.assertEqual([], run(path, REPORT, handled, {"Oldest Email First": [{"id": GMAIL_ID}], "Supplier Settings": [{"id": GMAIL_ID}]})["output"])

    def test_one_alert_names_the_emails_by_last_3_only(self) -> None:
        ids = ["%016x" % (0x18f0a1b2c3d4e000 + n) for n in range(12)]
        for system, path in WORKFLOWS.items():
            with self.subTest(system):
                handled = [{"gmail_message_id": i, "label_problem": True} for i in ids]
                handled += [{"gmail_message_id": ids[0], "trial_problem": True}, {"route": "IGNORE"}]
                refs = {"Intake Settings": [{"id": GMAIL_ID}], "Oldest Email First": [], "Supplier Settings": []}
                (item,) = out(path, REPORT, handled, refs)
                alert = item["alert"]
                # The new emails are in the key too, so the same cause in the next run is not held back (#244 row 21, #197 row 121).
                mark, most = {"TC-NOTICE": ("_", 10), "CONSIGN-INV": (".", 15)}.get(system, ("", 0))
                named = ":" + mark.join(i[-3:] for i in ids[:most]) if most else ""
                self.assertEqual(("ERROR", "run_failed:gmail_label_failed" + named, "run_failed:gmail_label_failed"),
                                 (alert["severity"], alert["key"], alert["short"]))
                text = "\n".join(alert["lines"])
                self.assertIn("..." + ids[0][-3:] + ", ..." + ids[1][-3:], text)
                self.assertIn("and 2 more", text)
                self.assertIn("Trial copy email not sent for Gmail message(s) ending ..." + ids[0][-3:] + ".", text)
                self.assertIn("(After filing)", text)
                for full in ids:
                    self.assertNotIn(full, text)
                self.assertTrue(all(len(line) <= 300 and line.isascii() for line in alert["lines"]))
                self.assertIs(True, ops_accepted(system, alert)["valid"], ops_accepted(system, alert))
                (item,) = out(path, REPORT, [{"gmail_message_id": GMAIL_ID, "trial_problem": True}], refs)
                self.assertEqual(("run_failed:trial_copy_failed" + (":" + GMAIL_ID[-3:] if most else ""), "run_failed:trial_copy_failed"),
                                 (item["alert"]["key"], item["alert"]["short"]))
                self.assertIs(True, ops_accepted(system, item["alert"])["valid"])


class TownCouncilPlanTests(unittest.TestCase):
    SETTINGS = {"gmail_label": SOURCE + " ", "review_label": REVIEW, "trial_copy": True}
    DECISION = {"gmail_message_id": GMAIL_ID, "month_label": "Nov 2026"}

    def plan_for(self, stored: dict, decision: dict | None = None, **settings) -> dict:
        (item,) = out(TC, PLAN, [stored], {"Intake Settings": [dict(self.SETTINGS, **settings)],
                                           "Decide Whether To Store": [decision or self.DECISION]})
        return item

    def test_filed_notice_is_labelled_archived_and_copied(self) -> None:
        item = self.plan_for({"stored": True, "route": "FILE", "drive_file_id": FILE_ID})
        self.assertEqual((GMAIL_ID, [SOURCE], True, True),
                         (item["gmail_message_id"], item["label_names"], item["archive"], item["trial_copy"]))
        self.assertEqual({"kind": "INTAKE_TRIAL", "ref": "trial:tc-" + GMAIL_ID, "short": "TC FILED NOV 2026",
                          "lines": ["Source: TC", "Result: FILED", "Month: NOV 2026", "Invoice number: none",
                                    "Drive file: https://drive.google.com/file/d/" + FILE_ID + "/view",
                                    "Gmail message: ..." + GMAIL_ID[-3:]]}, item["trial"])
        for real in (False, True):
            accepted = trial_accepted(item["trial"], real_mode=real)
            self.assertIs(True, accepted["valid"], accepted)
            self.assertEqual(TEST_INBOX, accepted["to"])

    def test_review_note_keeps_the_email_in_the_inbox_with_both_labels(self) -> None:
        item = self.plan_for({"stored": True, "route": "REVIEW", "drive_file_id": "not an id!"}, trial_copy=False)
        self.assertEqual(([SOURCE, REVIEW], False, False), (item["label_names"], item["archive"], item["trial_copy"]))
        self.assertEqual("TC REVIEW NOV 2026", item["trial"]["short"])
        self.assertEqual("Drive file: none", item["trial"]["lines"][4])
        self.assertIs(True, trial_accepted(item["trial"])["valid"])

    def test_a_notice_that_is_in_drive_already_gets_its_labels_and_no_trial_copy(self) -> None:
        for route, labels, archive in (("FILE", [SOURCE], True), ("REVIEW", [SOURCE, REVIEW], False)):
            with self.subTest(route):
                item = self.plan_for({"route": route, "store": False, "skip_reason": "ALREADY_FILED"})
                self.assertEqual((labels, archive, False), (item["label_names"], item["archive"], item["trial_copy"]))

    def test_a_notice_without_a_clear_month_names_no_month_in_the_trial_copy(self) -> None:
        # The real classifier: no month in the email, or two different ones. The arrival month is never shown.
        for month in (None, "Dec 2026 and Tax Invoice for the month of Nov 2026"):
            with self.subTest(month):
                decision = tc_intake.decision_for(tc_intake.direct(month=month))
                self.assertEqual(["MONTH_NOT_CLEAR"], decision["review_reasons"])
                trial = self.plan_for({"stored": True, "route": "REVIEW", "drive_file_id": FILE_ID}, decision)["trial"]
                self.assertEqual(("TC REVIEW month unknown", "Month: unknown"), (trial["short"], trial["lines"][2]))
                self.assertIs(True, trial_accepted(trial, real_mode=True)["valid"])


class ConsignmentPlanTests(unittest.TestCase):
    SETTINGS = {"review_label": REVIEW, "trial_copy": True}
    CHECK = {"gmail_id": GMAIL_ID, "month_label": "Oct 2026", "invoice": {"number": "INV-0042"}}

    def plan_for(self, request: dict, store=True, from_forward=False, check=None) -> dict:
        refs = {"Supplier Settings": [self.SETTINGS], "Check Invoice": [check or self.CHECK],
                "Read And Pair Thread": [{"gmail_label": SUPPLIER_LABEL, "from_forward": from_forward}],
                "Decide What To File": [dict(request, store=False) if not store else {"store": True}]}
        if store:
            refs["Verify Stored Files"] = [request]
        return run(CONSIGN, PLAN, [{"notified": True}], refs)

    def test_each_result_gets_its_labels_and_only_match_is_archived(self) -> None:
        cases = {"MATCH": ([SUPPLIER_LABEL], True), "MISMATCH": ([SUPPLIER_LABEL, REVIEW], False),
                 "CANNOT_CHECK": ([SUPPLIER_LABEL, REVIEW], False)}
        for result, (labels, archive) in cases.items():
            with self.subTest(result):
                item = self.plan_for({"trial_result": result, "trial_file_id": FILE_ID})["output"][0]["json"]
                self.assertEqual((labels, archive), (item["label_names"], item["archive"]))
                self.assertEqual({"kind": "INTAKE_TRIAL", "ref": "trial:consign-" + GMAIL_ID,
                                  "short": "CONSIGN " + result + " OCT 2026",
                                  "lines": ["Source: CONSIGN", "Result: " + result, "Month: OCT 2026",
                                            "Invoice number: ...042",
                                            "Drive file: https://drive.google.com/file/d/" + FILE_ID + "/view",
                                            "Gmail message: ..." + GMAIL_ID[-3:]]}, item["trial"])
                accepted = trial_accepted(item["trial"], real_mode=True)
                self.assertIs(True, accepted["valid"], accepted)
                self.assertEqual(TEST_INBOX, accepted["to"])

    def test_nothing_new_stored_uses_the_resent_notice_result(self) -> None:
        item = self.plan_for({"trial_result": "MISMATCH", "trial_file_id": FILE_ID}, store=False)["output"][0]["json"]
        self.assertEqual(([SUPPLIER_LABEL, REVIEW], False), (item["label_names"], item["archive"]))

    def test_a_colleagues_forward_is_never_labelled_but_still_copied(self) -> None:
        item = self.plan_for({"trial_result": "MATCH", "trial_file_id": FILE_ID}, from_forward=True)["output"][0]["json"]
        self.assertEqual(([], False, True), (item["label_names"], item["archive"], item["trial_copy"]))
        gate = expression(CONSIGN, "Label This Email", "conditions.conditions.0.leftValue", item)
        self.assertIs(False, gate)
        self.assertIs(True, expression(CONSIGN, "Label This Email", "conditions.conditions.0.leftValue",
                                       dict(item, label_names=[SUPPLIER_LABEL])))

    def test_unread_invoice_number_and_month_stay_closed(self) -> None:
        check = dict(self.CHECK, invoice=None, month_label="bad")
        item = self.plan_for({"trial_result": "CANNOT_CHECK", "trial_file_id": ""}, check=check)["output"][0]["json"]
        self.assertEqual(["Month: unknown", "Invoice number: none", "Drive file: none"], item["trial"]["lines"][2:5])
        self.assertEqual("CONSIGN CANNOT_CHECK month unknown", item["trial"]["short"])
        self.assertIs(True, trial_accepted(item["trial"])["valid"])
        result = self.plan_for({"trial_result": "FILED", "trial_file_id": FILE_ID})
        self.assertFalse(result["ok"])
        self.assertTrue(result["error"].startswith("CONSIGN_TRIAL_RESULT"), result)


if __name__ == "__main__":
    unittest.main()
