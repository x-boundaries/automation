"""Offline contract of the email subjects: `[ System Name ] What Happened in Plain Words` (#325 row 16).

Each request in tests/email_subjects.py (today's titles, codes and notices) goes through the committed Code nodes of
the two shared senders, in the order n8n runs them, and the Subject header of the finished email is checked word for
word. The senders share one generated block, "subject" of n8n-workflows/shared/xb_email_render.js. Fake data only;
no n8n instance, Gmail account or network is used.
"""

import base64
import email
import email.policy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import email_subjects as want  # noqa: E402

SHARED = ROOT / "n8n-workflows" / "shared"
OPS = ROOT / "n8n-workflows" / "ops_alert_email.workflow.json"
ACCOUNTS = ROOT / "n8n-workflows" / "accounts_notice_email.workflow.json"
# 23 Dec 2026 10:05:00 SGT: a fixed clock for the fold window and the mail Date header.
NOW_MS = 1797991500000
# The shape of every subject: one space inside each bracket, then a word, a number or a kept lower-case name.
STYLE_RE = re.compile(r"^\[ [A-Z][A-Za-z/]*(?: [A-Z][A-Za-z]*)* \] (?:[A-Z0-9(]|icebreaker )[\x20-\x7E]*$")
MAX_SUBJECT = 110

HARNESS = r"""
const fs = require('fs');
const [opsPath, accountsPath, sharedDir, casesPath, nowMs] = process.argv.slice(2);
Date.now = () => Number(nowMs);
const codeOf = (path) => {
  const nodes = JSON.parse(fs.readFileSync(path, 'utf8')).nodes;
  return (name) => nodes.find((n) => n.name === name).parameters.jsCode;
};
const ops = codeOf(opsPath);
const accounts = codeOf(accountsPath);
const run = (code, input, nodes) => new Function('$input', '$', code)({ all: () => input.map((json) => ({ json })),
  first: () => ({ json: input[0] }) }, (name) => {
  if (!(name in nodes)) throw new Error('unexpected node reference: ' + name);
  return { first: () => ({ json: nodes[name] }), all: () => [{ json: nodes[name] }] };
});
const FN = {
  // The shared source itself, for the shapes no sender lets through today.
  shared: (c) => require(sharedDir + '/xb_email_render.js')[c.name](...c.args),
  names: () => ({ names: require(sharedDir + '/xb_email_render.js').XB_NAMES,
    systems: JSON.parse(/^const SYSTEMS = (\[.*\]);$/m.exec(ops('Validate Alert Request'))[1].replace(/'/g, '"')),
    kinds: [...accounts('Validate Notice Request').split('const KINDS = {')[1].split('\n};')[0].matchAll(/^  ([A-Z_]+): /gm)].map((m) => m[1]) }),
  ops: (c) => {
    const [checked] = run(ops('Validate Alert Request'), [c.request], {});
    if (checked.json.valid !== true) return { refused: checked.json.reason };
    const [plan] = run(ops('Decide Fold Or Send'), c.rows || [{}], { 'Validate Alert Request': checked.json });
    if (plan.json.mail === null) return { plan: plan.json };
    const [mail] = run(ops('Render Email'), [{}], { 'Decide Fold Or Send': plan.json });
    return { plan: plan.json, raw: mail.json.raw };
  },
  accounts: (c) => {
    // The AP notices are accepted only when they are exactly what AP Approvals - Daily Notices builds.
    const request = c.facts
      ? new Function(fs.readFileSync(sharedDir + '/xb_ap_approvals.js', 'utf8') + '\nreturn apNoticeRequest;')()(c.facts) : c.request;
    const nodes = { 'When Called By Another Workflow': request, 'Notice Settings': c.settings };
    const [checked] = run(accounts('Validate Notice Request'), [request], nodes);
    if (checked.json.valid !== true) return { refused: checked.json.reason };
    const [mail] = run(accounts('Render Email'), [{}], { ...nodes, 'Validate Notice Request': checked.json });
    return { short: request.short, to: checked.json.to, raw: mail.json.raw };
  },
};
process.stdout.write(JSON.stringify(JSON.parse(fs.readFileSync(casesPath, 'utf8')).map((c) => {
  try { return { ok: true, out: FN[c.fn](c) }; } catch (error) { return { ok: false, error: String(error.stack) }; }
})));
"""

STATUS = {"ERROR": "FAIL", "WARN": "WARN", "INFO": "OK"}


def report(title, severity):
    return {"title": title, "status": STATUS[severity], "period": "", "headline": "A made-up top line.", "kpis": [],
            "sections": [{"heading": "", "kind": "table", "columns": [{"label": "What", "align": "left"}],
                          "rows": [{"cells": ["One row"]}]}], "notes": []}


def alert(system, severity, key, short, title=None):
    request = {"system": system, "severity": severity, "key": key, "short": short, "lines": ["One line."]}
    if title is not None:
        request["report"] = report(title, severity)
    return {"fn": "ops", "request": request}


SETTINGS = {"test_recipient": "ops-inbox@example.com", "director": "director@example.com",
            "accounts_lead": "lead@example.com", "accounts_inbox": "accounts@example.com",
            "sales_lead": "sales@example.com", "owner": "owner@example.com",
            "buying_lead": "buying@example.com"}
AP_STATES = {"waiting": "WAITING", "no supplier": "NO_SUPPLIER", "posted": "POSTED", "held": "HELD",
             "not posted": "NOT_POSTED", "cancelled": "CANCELLED", "dry run": "DRY_RUN"}


def notice(kind, short, live):
    case = {"fn": "accounts", "settings": {**SETTINGS, "test_mode": not live, "live_kinds": kind if live else ""}}
    if kind in ("AP_APPROVE", "AP_POSTED"):
        counts = {AP_STATES[part.split(" ", 1)[1]]: int(part.split(" ", 1)[0]) for part in short.split(", ")}
        order = sorted(counts, key=lambda state: state != "NO_SUPPLIER")
        entries = [{"supplier": "Example Gear Co", "invoice": "...123", "dated": "5 Nov 2026", "state": state,
                    "detail": "post" if state == "DRY_RUN" else ""} for state in order for _ in range(counts[state])]
        case["facts"] = {"kind": kind, "day": "2026-12-23", "time": "09:00", "page": "", "counts": counts, "entries": entries}
    else:
        case["request"] = {"kind": kind, "ref": "test:1", "short": short, "lines": ["One line."]}
    return case


def trial(short):
    source, result, month = short.split(" ", 2)
    case = notice("INTAKE_TRIAL", short, live=False)
    case["request"].update(ref="trial:%s-0123456789abcdef" % source.lower(), lines=[
        "Source: " + source, "Result: " + result, "Month: " + month.replace("month unknown", "unknown"),
        "Invoice number: none", "Drive file: none", "Gmail message: ...def"])
    return case


def run(cases):
    with tempfile.TemporaryDirectory() as tmp:
        harness, cases_path = Path(tmp) / "harness.js", Path(tmp) / "cases.json"
        harness.write_text(HARNESS, encoding="utf-8")
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        done = subprocess.run([shutil.which("node"), str(harness), str(OPS), str(ACCOUNTS), str(SHARED), str(cases_path),
                               str(NOW_MS)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    if done.returncode != 0:
        raise RuntimeError(done.stderr)
    return json.loads(done.stdout)


def subject_of(raw):
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)
    return str(message["Subject"])


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to execute the committed Code nodes")
class EmailSubjectTests(unittest.TestCase):
    def outs(self, cases):
        results = run(cases)
        for case, result in zip(cases, results):
            self.assertTrue(result["ok"], (case, result))
        return [result["out"] for result in results]

    def assert_subjects(self, cases, expected):
        """Every case is sent, with exactly the expected Subject header, in the one style."""
        self.assertEqual(len(cases), len(expected))
        for case, subject, out in zip(cases, expected, self.outs(cases)):
            with self.subTest(subject=subject):
                self.assertIn("raw", out, out)
                self.assertEqual(subject_of(out["raw"]), subject)
                self.assert_style(subject)

    def assert_style(self, subject):
        self.assertRegex(subject, STYLE_RE)
        self.assertNotRegex(subject, r"_|\[XB |\d{4}-\d{2}-\d{2}", "no code, old tag or computer date")
        self.assertLessEqual(len(subject), MAX_SUBJECT)

    def test_every_alert_title_of_today_gets_its_new_subject(self):
        cases, expected = [], []
        for system, titles in want.ALERT_TITLES.items():
            for title, subject in titles.items():
                cases.append(alert(system, "ERROR", "some_key", "some_key", title))
                expected.append(subject)
        self.assertGreater(len(cases), 100)
        self.assert_subjects(cases, expected)

    def test_every_code_only_alert_gets_plain_words(self):
        self.assert_subjects([alert(system, severity, key, short) for system, severity, key, short, _ in want.ALERT_CODES],
                             [subject for *_, subject in want.ALERT_CODES])

    def test_heartbeat_health_and_daily_summary_subjects(self):
        cases = [alert("MEMBER-SYNC" if key == "daily_summary" else "HEALTH", severity, key, short, title)
                 for key, severity, short, title, _ in want.DAILY]
        self.assert_subjects(cases, [subject for *_, subject in want.DAILY])

    def test_accounts_and_sales_notices_say_test_only_in_test_mode(self):
        for live in (True, False):
            cases = [notice(kind, short, live) for kind, short, _ in want.NOTICES]
            for (_, short, _), out in zip(want.NOTICES, self.outs(cases)):
                self.assertEqual(out["short"], short, "the caller's words are not changed")
                self.assertEqual(out["to"] == SETTINGS["test_recipient"], not live)
            self.assert_subjects(cases, [subject if live else want.in_test_mode(subject) for *_, subject in want.NOTICES])

    def test_intake_trial_copies_are_always_test_subjects(self):
        self.assert_subjects([trial(short) for short, _ in want.TRIALS], [subject for _, subject in want.TRIALS])

    def test_flood_notice_names_the_system_in_plain_words(self):
        sent = "2026-12-23T02:0%d:00.000Z"
        cases = []
        for system, key in (("AC2-STOCK", "run_failed:x"), ("KIT-RETAG", "lookup_failed")):
            case = alert(system, "ERROR", key, key)
            case["rows"] = [{"id": n, "system": system, "key": "k%d" % n, "outcome": "sent", "sent_at": sent % (n % 5)}
                            for n in range(10)]
            cases.append(case)
        self.assert_subjects(cases, ["[ Stock Export ] Too Many Alerts, the Rest Are Held Back",
                                     "[ Kit Tags ] Too Many Alerts, the Rest Are Held Back"])

    def test_an_unlisted_code_or_title_still_reads_well_and_still_sends(self):
        # A new code never reaches the subject: only the severity decides the words. A new title is title-cased.
        cases = [alert("XT-TILL", "ERROR", "brand_new:code_9", "brand_new:code_9"),
                 alert("XT-TILL", "WARN", "brand_new:code_9", "brand_new:code_9"),
                 alert("XT-TILL", "INFO", "brand_new:code_9", "brand_new:code_9"),
                 alert("COURIER", "ERROR", "k", "k", "a new problem: the parcel_list was not read"),
                 alert("KIT-RETAG", "ERROR", "k", "k", "Kit tags"),
                 notice("CONSIGN_REVIEW", "a shape nobody planned: NEW_RESULT", live=True),
                 notice("AR_OVERDUE_WEEKLY", "no date today", live=False)]
        self.assert_subjects(cases, ["[ XT Till Status ] Something Failed", "[ XT Till Status ] Needs a Look",
                                     "[ XT Till Status ] Update",
                                     "[ Courier Statements ] A New Problem: The Parcel List Was Not Read",
                                     "[ Kit Tags ] Kit Tags",
                                     "[ Consignment Check ] A Shape Nobody Planned: NEW RESULT",
                                     "[ Accounts Test ] Overdue Customers, Week of No Date Today"])

    def test_every_system_and_kind_the_senders_accept_has_a_name(self):
        (out,) = self.outs([{"fn": "names"}])
        self.assertGreater(len(out["systems"]), 10)
        self.assertGreater(len(out["kinds"]), 10)
        # An intake trial copy takes its name from its source, not from the kind.
        for item in out["systems"] + [kind for kind in out["kinds"] if kind != "INTAKE_TRIAL"] + ["SIMBA", "TC", "CONSIGN"]:
            self.assertIn(item, out["names"])

    def test_a_name_the_list_does_not_know_is_made_readable_and_nothing_throws(self):
        cases = [{"fn": "shared", "name": "xbOpsSubject", "args": [
                     {"system": "NEW-JOB", "severity": "ERROR", "key": "x_y", "short": "x_y"}]},
                 {"fn": "shared", "name": "xbNoticeSubject", "args": ["NEW_NOTICE", "three things to do", True]},
                 # A name every object has must not be found in the lists.
                 {"fn": "shared", "name": "xbOpsSubject", "args": [
                     {"system": "constructor", "severity": "toString", "key": "constructor", "short": "constructor"}]},
                 {"fn": "shared", "name": "xbNoticeSubject", "args": ["INTAKE_TRIAL", "", True]}]
        self.assertEqual(self.outs(cases), ["[ New Job ] Something Failed", "[ New Notice Test ] Three Things to Do",
                                            "[ Constructor ] Something Failed", "[ Intake Trial Test ] Update"])
        # Any validated request gives a subject: odd shapes of every key, short and kind never throw.
        odd = ["", " ", ":", "OK", "OK 2026-99-99", "CLEAN", "0 jobs", "_", "a:b:c", "(", "1 waiting", "SIMBA X"]
        shapes = [{"fn": "shared", "name": "xbOpsSubject", "args": [{"system": s, "severity": "ERROR", "key": k, "short": t,
                                                                    "title": title}]}
                  for s in ("HEALTH", "AC2-STOCK") for k in ("heartbeat", "daily_health", "daily_summary", "alert_flood", "x")
                  for t in odd for title in ("", "x")]
        shapes += [{"fn": "shared", "name": "xbNoticeSubject", "args": [kind, t, False]}
                   for kind in ("AR_OVERDUE_WEEKLY", "AP_DUE", "AP_APPROVE", "AP_POSTED", "CONSIGN_MATCH", "INTAKE_TRIAL",
                                "SALES_WEEKLY_ALL") for t in odd]
        for case, subject in zip(shapes, self.outs(shapes)):
            with self.subTest(args=case["args"]):
                self.assertRegex(subject, r"^\[ [A-Z][A-Za-z/ ]* \] \S")
                self.assertNotIn("undefined", subject)
                self.assertNotIn("_", subject)


if __name__ == "__main__":
    unittest.main()
