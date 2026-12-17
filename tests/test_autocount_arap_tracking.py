"""Offline tests for the AR/AP tracker files and the weekly summary email (#321 tracking).

In-memory fakes and temporary folders only, through the real hourly export (run_once). No SQL
Server, AutoCount, Drive, n8n or Gmail is touched. Every code, name and amount is synthetic (the
fake book of tests/test_autocount_arap_aging.py).
"""

import contextlib
import copy
import csv
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT / "scripts", ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import autocount_arap_aging as arap  # noqa: E402
import autocount_arap_tracking as tracking  # noqa: E402
import test_autocount_arap_aging as base  # noqa: E402

SGT = base.SGT
SUMMARY_ENV_VAR = "XB_FAKE_ARAP_SUMMARY_SECRET"
FAKE_SECRET = "fake-summary-secret-not-real"
SUMMARY_URL = "https://n8n.example.com/webhook/fake-summary-path"
ALERT_URL = "https://n8n.example.com/webhook/fake-alert-path"
REMINDER_URL = "https://n8n.example.com/webhook/fake-reminder-path"
ENV = dict(base.ENV, **{SUMMARY_ENV_VAR: FAKE_SECRET})
OLD_FILES = {
    arap.AR_ITEMS_NAME, arap.AP_ITEMS_NAME, arap.AR_PARTIES_NAME, arap.AP_PARTIES_NAME, arap.FEED_NAME,
    arap.LATEST_MANIFEST_NAME, arap.LAST_RUN_STATUS_NAME,
}
TRACKER_FILES = {tracking.AR_TRACKER_NAME, tracking.AP_TRACKER_NAME}
# Tuesday 17 Nov 2026 is the fake book's date; its week starts Monday 16 Nov.
TUE = datetime(2026, 11, 17, 14, 30, 5, tzinfo=SGT)
D = base.D


RENDER_SOURCE = ROOT / "n8n-workflows" / "shared" / "xb_email_render.js"
RENDER_HARNESS = r"""
const fs = require('fs');
const [sourcePath, reportPath] = process.argv.slice(2);
const R = require(sourcePath);
const report = JSON.parse(fs.readFileSync(reportPath, 'utf8'));
const problem = R.xbReportProblem(report);
const out = problem ? {} : R.xbRenderReport(report, { brand: 'X-BOUNDARIES - ACCOUNTS', banner: '', footer: ['Fake footer.'] });
process.stdout.write(JSON.stringify({ problem, html: out.html || '', text: out.text || '', cap: R.XB_MAX_HTML }));
"""


def shared_renderer(report):
    """The sender's own closed check and renderer (the shared source), run on a report from the VM."""
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "harness.js"
        harness.write_text(RENDER_HARNESS, encoding="utf-8")
        report_path = Path(tmp) / "report.json"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        done = subprocess.run([shutil.which("node"), str(harness), str(RENDER_SOURCE), str(report_path)],
                              capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def report_cells(report):
    return [(row.get("tag"), row["cells"], row.get("style", "none")) for section in report["sections"]
            for row in section["rows"]]


class DatedSession(base.FakeSession):
    def __init__(self, data, now):
        super().__init__([data])
        self.now = now

    def read_sql_time(self):
        return self.now


class Transport:
    def __init__(self, answers=(200,)):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "body": body, "timeout": timeout})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def without_status_run_id(text, run_id):
    """The run status text with its run id blanked. The status carries the full random uuid4 hex, so a digit
    check on it once failed by chance (main run 48110293664 found "560" inside the run id). The text must
    carry `run_id` exactly once, in the run_id field, so the check that follows stays a real check."""
    assert text.count(run_id.hex) == 1 and '"run_id": "%s"' % run_id.hex in text, text
    return text.replace(run_id.hex, "<id>")


def paid_book():
    """The fake book a week later: DEBT-A01's 1,200.00 invoice paid, DEBT-A04's old invoice cleared."""
    data = base.fixture_data()
    data["ar_invoice"] = [
        dict(row, Outstanding=D("0"), KnockedOffAmt=row["OriginalAmt"], LocalKnockedOffAmt=row["LocalOriginalAmt"])
        if row["DocKey"] in (101, 104) else row
        for row in data["ar_invoice"]
    ]
    data["ar_payment"] = data["ar_payment"] + [base.payment(205, "DEBT-A01", "2026-11-20", "1200.00", ko="1200.00"),
                                               base.payment(206, "DEBT-A04", "2026-11-20", "300.00", ko="300.00")]
    data["ar_knockoffs"] = data["ar_knockoffs"] + [base.knockoff("RI", 101, "1200.00", "2026-11-20"),
                                                   base.knockoff("RI", 104, "300.00", "2026-11-20")]
    return data


def cleared_book():
    """A week after the base book: DEBT-A04 paid to exactly zero (its unapplied 50.00 applied and the
    rest paid), and a new 400.00 overdue invoice for the online-shop customer."""
    data = base.fixture_data()
    data["ar_invoice"] = [
        dict(row, Outstanding=D("0"), KnockedOffAmt=row["OriginalAmt"], LocalKnockedOffAmt=row["LocalOriginalAmt"])
        if row["DocKey"] == 104 else row
        for row in data["ar_invoice"]
    ] + [base.debit(108, "DEBT-WEB", "2026-11-18", "2026-11-20", "400.00")]
    data["ar_payment"] = [base.payment(204, "DEBT-A04", "2026-02-01", "50.00", ko="50.00") if row["DocKey"] == 204
                          else row for row in data["ar_payment"]]
    data["ar_payment"].append(base.payment(206, "DEBT-A04", "2026-11-20", "250.00", ko="250.00"))
    data["ar_knockoffs"] = data["ar_knockoffs"] + [base.knockoff("RI", 104, "50.00", "2026-11-20"),
                                                   base.knockoff("RI", 104, "250.00", "2026-11-20")]
    return data


def read_csv(path):
    return list(csv.DictReader(io.StringIO(Path(path).read_text(encoding="utf-8-sig"))))


def new_customer_book():
    """The base book plus a customer whose 700.00 invoice falls due on Wednesday 18 Nov: open but
    not overdue on Tuesday 17 Nov, overdue from the next week."""
    data = base.fixture_data()
    data["ar_parties"] = data["ar_parties"] + [base.party("DEBT-N01", "Example New Customer")]
    data["ar_invoice"] = data["ar_invoice"] + [base.debit(120, "DEBT-N01", "2026-11-01", "2026-11-18", "700.00")]
    return data


# The AR part of the weekly email as the 1 Dec 2026 code wrote it for the fake book (TUE run, then the
# paid book on Monday 23 Nov, threshold 200): customers overdue in both weeks carry no "(new)" marker.
AR_PART_BEFORE = [
    [
        "Weekly AR/AP summary, week of 2026-11-16 (AutoCount data as at 2026-11-17 14:30 SGT).",
        "",
        "CUSTOMERS (AR): S$1,750.00 overdue in total, 2 customers; no earlier week to compare yet.",
        "Overdue S$200.00 or more (2), largest first; online-shop customers left out:",
        "- DEBT-A01 Example Trading A: S$1,450.00 overdue, oldest 99 days, last paid 2026-09-15 S$200.00; "
        "unapplied credit S$80.00",
        "- DEBT-A04 Example Retail D: S$300.00 overdue, oldest 306 days, last paid 2026-02-01 S$50.00; "
        "unapplied credit S$50.00",
    ],
    [
        "Weekly AR/AP summary, week of 2026-11-23 (AutoCount data as at 2026-11-23 09:30 SGT).",
        "",
        "CUSTOMERS (AR): S$250.00 overdue in total, 1 customer; change since 2026-11-17: -S$1,500.00.",
        "Overdue S$200.00 or more (1), largest first; online-shop customers left out:",
        "- DEBT-A01 Example Trading A: S$250.00 overdue, oldest 105 days, last paid 2026-11-20 S$1,200.00, "
        "change -S$1,200.00; unapplied credit S$80.00",
    ],
]


class TrackingTestCase(base.TempDirTestCase):
    def settings(self, delivery=True, tracker=True, summary_on=False, scope=None, reminder_on=False, **overrides):
        raw = {"tracker": {"enabled": tracker}}
        if summary_on:
            raw["summary"] = {"enabled": True, "webhook_url": SUMMARY_URL, "secret_env_var": SUMMARY_ENV_VAR}
        if scope is not None:
            raw["ap_scope"] = scope
        if reminder_on:
            raw["reminder"] = {"enabled": True, "webhook_url": REMINDER_URL, "secret_env_var": SUMMARY_ENV_VAR}
        for key, value in overrides.items():
            if isinstance(value, dict) and isinstance(raw.get(key), dict):
                raw[key].update(value)
            else:
                raw[key] = value
        return super().settings(delivery=delivery, **raw)

    def run_at(self, now, data=None, settings=None, transport=None, environ=ENV, reminder_transport=None):
        settings = settings or self.settings()
        source = base.FakeSource(sessions=[DatedSession(data or base.fixture_data(), now)])
        with contextlib.redirect_stdout(io.StringIO()):
            return arap.run_once(settings, source=source, environ=environ, clock=lambda: now,
                                 sleep=lambda _s: None, summary_transport=transport,
                                 reminder_transport=reminder_transport)

    @property
    def archive(self):
        return self.tmp / "archive"

    @property
    def drive(self):
        return self.tmp / "drive"

    def state(self):
        return json.loads((self.archive / tracking.TRACKER_STATE_NAME).read_text(encoding="utf-8"))

    def rows(self, side, root=None):
        return {r["party_code"]: r for r in read_csv((root or self.archive) / tracking.TRACKER_FILES[side])}


class SettingsTests(TrackingTestCase):
    def test_both_parts_are_off_by_default_and_in_the_example(self):
        settings = base.TempDirTestCase.settings(self)
        self.assertEqual(settings["tracker"], {"enabled": False})
        self.assertIs(settings["summary"]["enabled"], False)
        example = json.loads((ROOT / "config" / "autocount_arap_aging.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["tracker"], {"enabled": False})
        self.assertEqual(example["summary"], tracking.DEFAULT_SUMMARY)
        self.assertEqual(arap.validate_settings(example)["summary"], tracking.DEFAULT_SUMMARY)
        # The supplier scope and the AP due reminder: empty and off, in the defaults and the example.
        self.assertEqual(settings["ap_scope"], {"creditors": [], "from_doc_date": None})
        self.assertIs(settings["reminder"]["enabled"], False)
        self.assertEqual((example["ap_scope"], example["reminder"]), (tracking.DEFAULT_AP_SCOPE, tracking.DEFAULT_REMINDER))
        self.assertEqual(tracking.DEFAULT_REMINDER["lead_working_days"], 3)
        self.assertEqual(tracking.DEFAULT_REMINDER["send_hour"], 9)

    def assert_refused(self, fragment, **kwargs):
        with self.assertRaises(arap.ConfigError) as caught:
            self.settings(**kwargs)
        self.assertIn(fragment, str(caught.exception))
        self.assertNotIn(FAKE_SECRET, str(caught.exception))

    def test_supplier_scope_values_are_checked(self):
        self.settings(scope={"creditors": ["CRED-B03"], "from_doc_date": "2026-12-01"})
        for scope, fragment in (
            ({"creditors": "CRED-B03"}, "ap_scope.creditors"),
            ({"creditors": [""]}, "ap_scope.creditors"),
            ({"creditors": ["CRED-B03", "CRED-B03"]}, "ap_scope.creditors"),
            ({"creditors": ["CRED B03é"]}, "ap_scope.creditors"),
            ({"from_doc_date": "2026-02-30"}, "ap_scope.from_doc_date"),
            ({"from_doc_date": "1 Dec 2026"}, "ap_scope.from_doc_date"),
            ({"suppliers": []}, "ap_scope.suppliers"),
        ):
            with self.subTest(scope=scope):
                self.assert_refused(fragment, scope=scope)

    def test_all_suppliers_is_the_one_word_accepted_besides_a_list(self):
        # "all": every creditor in each export, so a real book with more than 50 creditors (the
        # list's limit) and suppliers added later are covered.
        settings = self.settings(scope={"creditors": "all", "from_doc_date": "2026-12-01"}, reminder_on=True)
        self.assertEqual(settings["ap_scope"]["creditors"], "all")
        self.assertTrue(tracking.all_suppliers(settings["ap_scope"]))
        self.assertFalse(tracking.all_suppliers(self.settings(scope={"creditors": ["all"]})["ap_scope"]))
        for creditors in ("ALL", "All", " all", "all ", "*", "every", "", True, None, {"all": True},
                          ["CRED-%02d" % i for i in range(51)]):
            with self.subTest(creditors=creditors):
                self.assert_refused('ap_scope.creditors must be "all" or a list of up to 50', scope={"creditors": creditors})

    def test_reminder_values_are_checked(self):
        scope = {"creditors": ["CRED-B03"]}
        self.settings(scope=scope, reminder_on=True, reminder={"public_holidays": ["2026-12-25"]})
        self.assert_refused("reminder.enabled needs ap_scope.creditors", reminder_on=True)
        for reminder, fragment in (
            ({"send_hour": 24}, "reminder.send_hour"),
            ({"lead_working_days": -1}, "reminder.lead_working_days"),
            ({"lead_working_days": True}, "reminder.lead_working_days"),
            ({"public_holidays": ["2026-13-01"]}, "reminder.public_holidays"),
            ({"public_holidays": "2026-12-25"}, "reminder.public_holidays"),
            ({"enabled": "yes"}, "reminder.enabled"),
            ({"webhook_url": None}, "reminder.webhook_url is required"),
            ({"webhook_url": "http://n8n.example.com/x"}, "reminder.webhook_url must be an https URL"),
            ({"secret_env_var": None}, "reminder: secret_env_var or secret_credential_target is required"),
            ({"days": 3}, "reminder.days"),
        ):
            with self.subTest(reminder=reminder):
                self.assert_refused(fragment, scope=scope, reminder_on=True, reminder=reminder)

    def test_reminder_url_is_its_own(self):
        scope = {"creditors": ["CRED-B03"]}
        self.assert_refused("reminder.webhook_url must be the AP due reminder webhook", scope=scope, reminder_on=True,
                            reminder={"webhook_url": ALERT_URL}, alert={"webhook_url": ALERT_URL})
        self.assert_refused("reminder.webhook_url must be the AP due reminder webhook", scope=scope, reminder_on=True,
                            summary_on=True, reminder={"webhook_url": SUMMARY_URL})
        self.settings(scope=scope, reminder_on=True, summary_on=True, alert={"webhook_url": ALERT_URL})

    def assert_invalid(self, fragment, **summary):
        with self.assertRaises(arap.ConfigError) as caught:
            self.settings(summary_on=True, **{"summary": summary})
        self.assertIn(fragment, str(caught.exception))
        self.assertNotIn(FAKE_SECRET, str(caught.exception))

    def test_summary_needs_the_tracker_a_url_and_a_secret_source(self):
        with self.assertRaises(arap.ConfigError) as caught:
            self.settings(tracker=False, summary_on=True)
        self.assertIn("summary.enabled needs tracker.enabled", str(caught.exception))
        self.assert_invalid("summary.webhook_url is required", webhook_url=None)
        self.assert_invalid("summary: secret_env_var or secret_credential_target is required", secret_env_var=None)
        self.assert_invalid("summary.webhook_url must be an https URL", webhook_url="http://n8n.example.com/x")
        self.assert_invalid("summary.webhook_url must be an https URL", webhook_url="https://u:p@n8n.example.com/x")
        # An S4U task cannot read Credential Manager (the alert block's rule).
        self.assert_invalid("summary.secret_credential_target needs schedule.logon_type Password",
                            secret_env_var=None, secret_credential_target="fake-target")

    def test_bad_values_are_refused_by_name(self):
        for key, value, fragment in (
            ("send_weekday", 0, "summary.send_weekday"), ("send_weekday", 8, "summary.send_weekday"),
            ("send_hour", 24, "summary.send_hour"), ("ar_overdue_min_amount", -1, "summary.ar_overdue_min_amount"),
            ("ar_overdue_min_amount", "500", "summary.ar_overdue_min_amount"), ("max_parties", 0, "summary.max_parties"),
            ("max_parties", True, "summary.max_parties"), ("enabled", "yes", "summary.enabled"),
            ("auth_header_name", "Host", "summary.auth_header_name"),
        ):
            with self.subTest(key=key, value=value):
                self.assert_invalid(fragment, **{key: value})
        with self.assertRaises(arap.ConfigError):
            self.settings(tracker="yes")
        with self.assertRaises(arap.ConfigError):
            self.settings(summary_on=True, summary={"weekday": 1})

    def test_summary_url_must_not_be_the_error_alerts(self):
        with self.assertRaises(arap.ConfigError) as caught:
            self.settings(summary_on=True, summary={"webhook_url": ALERT_URL},
                          alert={"webhook_url": ALERT_URL})
        self.assertIn("not the error alert's", str(caught.exception))
        self.settings(summary_on=True, alert={"webhook_url": ALERT_URL})  # different URLs are fine

    def test_dry_run_config_shows_both_switches(self):
        path = self.tmp / "settings.json"
        raw = {"source": {"server": base.FAKE_SERVER, "expected_database": base.FAKE_DB},
               "output": {"archive_root": str(self.archive)}, "tracker": {"enabled": True}}
        path.write_text(json.dumps(raw), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(arap.main(["--config", str(path), "--dry-run-config"]), arap.EXIT_OK)
        shown = json.loads(out.getvalue())
        self.assertIs(shown["tracker_enabled"], True)
        self.assertIs(shown["summary_enabled"], False)
        self.assertIs(shown["reminder_enabled"], False)
        self.assertEqual(shown["ap_scope_creditors"], 0)
        raw["ap_scope"] = {"creditors": "all"}
        path.write_text(json.dumps(raw), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(arap.main(["--config", str(path), "--dry-run-config"]), arap.EXIT_OK)
        self.assertEqual(json.loads(out.getvalue())["ap_scope_creditors"], "all")


class OffPathTests(TrackingTestCase):
    def test_defaults_write_nothing_new_and_send_nothing(self):
        transport = Transport()
        settings = base.TempDirTestCase.settings(self, delivery=True)
        result = self.run_at(TUE, settings=settings, transport=transport)
        self.assertEqual(result["status"], "success")
        self.assertEqual({p.name for p in self.archive.iterdir()}, OLD_FILES)
        self.assertEqual({p.name for p in self.drive.iterdir()}, OLD_FILES)
        self.assertEqual(transport.calls, [])
        written = json.loads((self.archive / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))
        self.assertEqual((written["tracker_status"], written["summary_status"], written["summary_http_status"]),
                         ("disabled", "disabled", None))
        self.assertEqual((written["reminder_status"], written["reminder_http_status"], written["reminder_last_sent_day"]),
                         ("disabled", None, None))
        self.assertFalse((self.archive / tracking.REMINDER_STATE_NAME).exists())

    def test_invalid_settings_status_names_both_parts_skipped(self):
        path = self.tmp / "settings.json"
        path.write_text(json.dumps({"output": {"archive_root": str(self.archive)}, "tracker": {"enabled": 1}}),
                        encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(arap.main(["--config", str(path)]), arap.EXIT_FAILED)
        written = json.loads((self.archive / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))
        self.assertEqual((written["tracker_status"], written["summary_status"], written["reminder_status"]),
                         ("skipped_config_invalid", "skipped_config_invalid", "skipped_config_invalid"))
        self.assertIsNone(written["reminder_last_sent_day"])


class TrackerTests(TrackingTestCase):
    def test_first_run_writes_both_files_to_archive_and_drive(self):
        result = self.run_at(TUE)
        self.assertEqual((result["status"], result["tracker_status"]), ("success", "updated"))
        self.assertEqual({p.name for p in self.archive.iterdir()},
                         OLD_FILES | TRACKER_FILES | {tracking.TRACKER_STATE_NAME})
        # The weekly state stays local, like alert_state.json.
        self.assertEqual({p.name for p in self.drive.iterdir()}, OLD_FILES | TRACKER_FILES)
        for side in ("ar", "ap"):
            self.assertEqual((self.archive / tracking.TRACKER_FILES[side]).read_bytes(),
                             (self.drive / tracking.TRACKER_FILES[side]).read_bytes())
        ar = read_csv(self.archive / tracking.AR_TRACKER_NAME)
        # Open parties only (the inactive zero-balance debtor is left out), most overdue first.
        self.assertEqual([r["party_code"] for r in ar], ["DEBT-A01", "DEBT-A04", "DEBT-WEB", "DEBT-A02"])
        a01 = ar[0]
        self.assertEqual((a01["party_name"], a01["outstanding"], a01["overdue"], a01["unapplied"]),
                         ("Example Trading A", "1370.00", "1450.00", "-80.00"))
        self.assertEqual((a01["oldest_overdue_days"], a01["last_payment_date"], a01["last_payment_amount"]),
                         ("99", "2026-09-15", "200.00"))
        self.assertEqual((a01["compared_with_as_at"], a01["overdue_change"]), ("", ""))
        self.assertEqual(self.rows("ar")["DEBT-WEB"]["online_shop"], "true")
        ap = self.rows("ap")
        self.assertEqual(list(read_csv(self.archive / tracking.AP_TRACKER_NAME)[0])[-3:],
                         ["due_overdue", "due_this_week", "due_next_week"])
        self.assertEqual((ap["CRED-B03"]["due_this_week"], ap["CRED-B03"]["due_next_week"]), ("560.00", "210.00"))
        self.assertEqual(ap["CRED-B01"]["due_overdue"], "1335.00")
        self.assertEqual(list(self.state()["weeks"]), ["2026-11-16"])

    def test_change_since_last_week_and_cleared_parties(self):
        self.run_at(TUE)
        self.run_at(datetime(2026, 11, 24, 10, 30, 5, tzinfo=SGT), data=paid_book())
        ar = self.rows("ar")
        a01, a04 = ar["DEBT-A01"], ar["DEBT-A04"]
        self.assertEqual(a01["compared_with_as_at"], "2026-11-17T14:30:05+08:00")
        self.assertEqual((a01["overdue_then"], a01["overdue"], a01["overdue_change"]), ("1450.00", "250.00", "-1200.00"))
        self.assertEqual(a01["outstanding_change"], "-1200.00")
        # Its overdue invoice paid since last week: still listed, with its change (the unapplied
        # 50.00 payment keeps it open).
        self.assertEqual((a04["outstanding"], a04["overdue"], a04["overdue_change"]), ("-50.00", "0.00", "-300.00"))
        self.assertEqual(list(self.state()["weeks"]), ["2026-11-16", "2026-11-23"])

    def test_a_party_paid_to_zero_stays_listed_with_its_change(self):
        self.run_at(TUE)
        self.run_at(datetime(2026, 11, 24, 10, 30, 5, tzinfo=SGT), data=cleared_book())
        a04 = self.rows("ar")["DEBT-A04"]
        self.assertEqual((a04["outstanding"], a04["overdue"], a04["unapplied"]), ("0.00", "0.00", "0.00"))
        self.assertEqual((a04["overdue_then"], a04["overdue_change"]), ("300.00", "-300.00"))
        # Cleared now, so it is not in this week's snapshot.
        self.assertNotIn("DEBT-A04", self.state()["weeks"]["2026-11-23"]["ar"])

    def test_a_party_whose_debts_and_unapplied_credit_net_to_zero_is_tracked(self):
        data = base.fixture_data()
        data["ar_parties"].append(base.party("DEBT-A05", "Example Club E"))
        data["ar_invoice"].append(base.debit(109, "DEBT-A05", "2026-10-01", "2026-10-01", "100.00"))
        data["ar_payment"].append(base.payment(207, "DEBT-A05", "2026-11-02", "100.00"))
        self.run_at(TUE, data=data)
        a05 = self.rows("ar")["DEBT-A05"]
        self.assertEqual((a05["outstanding"], a05["overdue"], a05["unapplied"]), ("0.00", "100.00", "-100.00"))
        self.assertEqual(self.state()["weeks"]["2026-11-16"]["ar"]["DEBT-A05"], [0.0, 100.0])

    def test_a_party_whose_not_yet_due_debt_equals_its_unapplied_credit_is_tracked(self):
        # #388 M07: outstanding 0.00 and overdue 0.00, so only the unapplied clause of snapshot_of
        # keeps this party in the week snapshot and the tracker rows.
        data = base.fixture_data()
        data["ar_parties"].append(base.party("DEBT-A06", "Example Club F"))
        data["ar_invoice"].append(base.debit(110, "DEBT-A06", "2026-11-10", "2026-12-10", "100.00"))
        data["ar_payment"].append(base.payment(208, "DEBT-A06", "2026-11-12", "100.00"))
        self.run_at(TUE, data=data)
        a06 = self.rows("ar")["DEBT-A06"]
        self.assertEqual((a06["outstanding"], a06["overdue"], a06["unapplied"]), ("0.00", "0.00", "-100.00"))
        self.assertEqual(self.state()["weeks"]["2026-11-16"]["ar"]["DEBT-A06"], [0.0, 0.0])

    def test_the_week_snapshot_is_the_first_run_of_the_week(self):
        self.run_at(TUE)
        first = copy.deepcopy(self.state()["weeks"]["2026-11-16"])
        self.run_at(datetime(2026, 11, 20, 9, 30, 5, tzinfo=SGT), data=paid_book())
        self.assertEqual(self.state()["weeks"]["2026-11-16"], first)
        # Same week: nothing earlier to compare with yet.
        self.assertEqual(self.rows("ar")["DEBT-A01"]["compared_with_as_at"], "")

    def test_a_missed_week_compares_with_the_latest_earlier_week(self):
        self.run_at(TUE)
        self.run_at(datetime(2026, 12, 1, 10, 30, 5, tzinfo=SGT), data=paid_book())
        self.assertEqual(self.rows("ar")["DEBT-A01"]["compared_with_as_at"], "2026-11-17T14:30:05+08:00")

    def test_the_comparison_is_the_latest_earlier_week_not_the_oldest(self):
        self.run_at(datetime(2026, 11, 10, 9, 30, 5, tzinfo=SGT))
        self.run_at(TUE)
        self.run_at(datetime(2026, 11, 24, 10, 30, 5, tzinfo=SGT), data=paid_book())
        self.assertEqual(list(self.state()["weeks"]), ["2026-11-09", "2026-11-16", "2026-11-23"])
        self.assertEqual(self.rows("ar")["DEBT-A01"]["compared_with_as_at"], "2026-11-17T14:30:05+08:00")

    def test_only_the_last_weeks_are_kept(self):
        for week in range(tracking.WEEKS_KEPT + 3):
            self.run_at(datetime(2026, 1, 5, 9, 30, 5, tzinfo=SGT) + base.timedelta(weeks=week))
        weeks = sorted(self.state()["weeks"])
        self.assertEqual(len(weeks), tracking.WEEKS_KEPT)
        self.assertEqual(weeks[-1], "2026-04-20")

    def test_a_failed_run_keeps_the_last_tracker_files(self):
        self.run_at(TUE)
        before = (self.archive / tracking.AR_TRACKER_NAME).read_bytes()
        source = base.FakeSource(sessions=[base.FakeSession([base.fixture_data()], lock_timeout=True)] * 3)
        with contextlib.redirect_stdout(io.StringIO()):
            result = arap.run_once(self.settings(), source=source, environ=ENV, clock=lambda: TUE,
                                   sleep=lambda _s: None)
        self.assertEqual((result["status"], result["tracker_status"]), ("failed", "skipped_failed_run"))
        self.assertEqual((self.archive / tracking.AR_TRACKER_NAME).read_bytes(), before)

    def test_a_run_whose_latest_set_was_not_published_writes_no_tracker_files(self):
        # The feed was built, but the latest set could not be published: the tracker must not
        # move ahead of the data the folder shows.
        def failing(entries, tag):
            raise OSError("fake disk full")

        with mock.patch.object(tracking.stock, "publish_verified_set", side_effect=failing):
            result = self.run_at(TUE)
        self.assertEqual((result["status"], result["failure_class"], result["tracker_status"]),
                         ("failed", "latest_publish_failed", "skipped_failed_run"))
        self.assertFalse((self.archive / tracking.TRACKER_STATE_NAME).exists())

    def test_drive_failure_is_recorded_and_changes_nothing_else(self):
        real = arap.stock.publish_verified_set
        drive = str(self.drive)

        def failing(entries, tag):
            if any(tracking.AR_TRACKER_NAME == Path(p).name for p, _ in entries) and str(entries[0][0]).startswith(drive):
                raise OSError("fake drive failure")
            return real(entries, tag)

        with mock.patch.object(tracking.stock, "publish_verified_set", side_effect=failing):
            result = self.run_at(TUE)
        self.assertEqual((result["status"], result["delivery_status"], result["tracker_status"]),
                         ("success", "handed_to_drive_sync_folder", "delivery_failed"))
        self.assertTrue((self.archive / tracking.AR_TRACKER_NAME).exists())
        self.assertFalse((self.drive / tracking.AR_TRACKER_NAME).exists())

    def test_a_tracker_bug_never_changes_the_export(self):
        with mock.patch.object(tracking, "tracker_rows", side_effect=RuntimeError("boom")):
            result = self.run_at(TUE)
        self.assertEqual((result["status"], result["tracker_status"]), ("success", "error"))
        status = json.loads((self.archive / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))
        self.assertEqual(status["status"], "success")
        self.assertNotIn("boom", json.dumps(status))

    def test_an_unreadable_state_starts_the_weeks_again(self):
        self.archive.mkdir(parents=True)
        (self.archive / tracking.TRACKER_STATE_NAME).write_text("{not json", encoding="utf-8")
        self.assertEqual(self.run_at(TUE)["tracker_status"], "updated")
        self.assertEqual(list(self.state()["weeks"]), ["2026-11-16"])

    def test_status_carries_codes_only(self):
        run_id = base.run_id_with("1450")
        with mock.patch.object(arap.uuid, "uuid4", return_value=run_id):
            self.run_at(TUE)
        text = without_status_run_id((self.drive / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"), run_id)
        for leak in ("DEBT-A01", "Example Trading", "1450", "CRED-B03"):
            self.assertNotIn(leak, text)


class SummaryTests(TrackingTestCase):
    MON_0830 = datetime(2026, 11, 23, 8, 30, 5, tzinfo=SGT)
    MON_0930 = datetime(2026, 11, 23, 9, 30, 5, tzinfo=SGT)

    def run_summary(self, now, transport, data=None, environ=ENV, scope=None, **summary):
        return self.run_at(now, data=data, transport=transport, environ=environ,
                           settings=self.settings(summary_on=True, scope=scope, summary=summary) if summary
                           else self.settings(summary_on=True, scope=scope))

    def test_due_once_a_week_from_the_send_hour(self):
        transport = Transport()
        self.assertEqual(self.run_summary(TUE, transport)["summary_status"], "sent")  # a late first week
        self.assertEqual(self.run_summary(TUE.replace(hour=15), transport)["summary_status"], "not_due")
        self.assertEqual(self.run_summary(self.MON_0830, transport)["summary_status"], "not_due")
        result = self.run_summary(self.MON_0930, transport)
        self.assertEqual((result["summary_status"], result["summary_http_status"]), ("sent", 200))
        self.assertEqual(self.run_summary(self.MON_0930.replace(hour=10), transport)["summary_status"], "not_due")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(self.state()["summary_sent_week"], "2026-11-23")

    def test_switched_off_with_its_url_and_secret_kept_sends_nothing(self):
        # The rollback state of step W4: only "enabled" goes back to false.
        transport = Transport()
        self.assertEqual(self.run_summary(TUE, transport)["summary_status"], "sent")
        off = self.settings(summary_on=True, summary={"enabled": False})
        self.assertEqual((off["summary"]["webhook_url"], off["summary"]["secret_env_var"]),
                         (SUMMARY_URL, SUMMARY_ENV_VAR))
        for hour in (9, 10):
            result = self.run_at(self.MON_0930.replace(hour=hour), settings=off, transport=transport)
            self.assertEqual((result["tracker_status"], result["summary_status"], result["summary_http_status"]),
                             ("updated", "disabled", None))
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(self.state()["summary_sent_week"], "2026-11-16")

    def test_a_failed_send_is_retried_next_hour_and_later_in_the_week(self):
        transport = Transport([502, OSError("fake timeout"), 200])
        self.assertEqual(self.run_summary(self.MON_0930, transport)["summary_http_status"], 502)
        second = self.run_summary(self.MON_0930.replace(hour=10), transport)
        self.assertEqual((second["summary_status"], second["summary_http_status"]), ("send_failed", None))
        self.assertEqual(self.run_summary(datetime(2026, 11, 24, 9, 30, 5, tzinfo=SGT), transport)["summary_status"],
                         "sent")
        self.assertEqual(len(transport.calls), 3)

    def test_never_sent_from_a_failed_run_or_without_the_secret(self):
        transport = Transport()
        environ = {k: v for k, v in ENV.items() if k != SUMMARY_ENV_VAR}
        self.assertEqual(self.run_summary(self.MON_0930, transport, environ=environ)["summary_status"],
                         "secret_unavailable")
        source = base.FakeSource(sessions=[base.FakeSession([base.fixture_data()], lock_timeout=True)] * 3)
        with contextlib.redirect_stdout(io.StringIO()):
            result = arap.run_once(self.settings(summary_on=True), source=source, environ=ENV,
                                   clock=lambda: self.MON_0930, sleep=lambda _s: None, summary_transport=transport)
        self.assertEqual(result["summary_status"], "skipped_failed_run")
        self.assertEqual(transport.calls, [])

    def test_a_summary_failure_never_changes_the_export(self):
        transport = Transport([RuntimeError("boom")])
        result = self.run_summary(self.MON_0930, transport)
        self.assertEqual((result["status"], result["summary_status"]), ("success", "error"))
        with contextlib.redirect_stdout(io.StringIO()):
            code = arap.main(["--config", str(self.write_settings())], source=base.FakeSource(
                sessions=[DatedSession(base.fixture_data(), self.MON_0930)]), environ=ENV,
                clock=lambda: self.MON_0930, summary_transport=Transport([500]))
        self.assertEqual(code, arap.EXIT_OK)

    def write_settings(self):
        path = self.tmp / "settings.json"
        path.write_text(json.dumps({
            "source": {"server": base.FAKE_SERVER, "expected_database": base.FAKE_DB},
            "output": {"archive_root": str(self.archive)}, "tracker": {"enabled": True},
            "summary": {"enabled": True, "webhook_url": SUMMARY_URL, "secret_env_var": SUMMARY_ENV_VAR},
        }), encoding="utf-8")
        return path

    def test_the_post_and_the_email_lines(self):
        transport = Transport()
        self.run_summary(TUE, transport)
        self.run_summary(self.MON_0930, transport, data=paid_book())
        call = transport.calls[-1]
        self.assertEqual(call["url"], SUMMARY_URL)
        self.assertEqual(call["headers"]["X-XB-Alert-Token"], FAKE_SECRET)
        self.assertEqual(call["headers"]["User-Agent"], tracking.SUMMARY_USER_AGENT)
        payload = json.loads(call["body"].decode("ascii"))
        self.assertEqual(tuple(payload), tracking.SUMMARY_PAYLOAD_KEYS)
        self.assertEqual((payload["schema"], payload["event"], payload["week_start"]),
                         (tracking.SUMMARY_SCHEMA, tracking.SUMMARY_EVENT, "2026-11-23"))
        self.assertRegex(payload["run_id"], r"^[0-9a-f]{32}$")
        lines = payload["lines"]
        self.assertTrue(tracking.fits(lines))
        text = "\n".join(lines)
        self.assertEqual(lines[0], "Weekly AR/AP summary, week of 2026-11-23 (AutoCount data as at 2026-11-23 09:30 SGT).")
        # After the payments only DEBT-A01's part-paid invoice (250.00) is overdue among the regular
        # customers; the online-shop customer is left out of the list and the totals.
        self.assertIn("CUSTOMERS (AR): S$250.00 overdue in total, 1 customer; change since 2026-11-17: -S$1,500.00.",
                      text)
        self.assertIn("No customer is overdue S$500.00 or more (online-shop customers left out).", text)
        self.assertNotIn("DEBT-WEB", text)
        # No supplier is selected (ap_scope empty, the default): no supplier code, name or amount.
        self.assertIn("Supplier payments: none selected yet.", lines)
        for leak in ("CRED-", "Example Supplier", "PI-0", "1,335.00", "560.00", "210.00"):
            self.assertNotIn(leak, text)
        self.assertNotIn(tracking.UNPAID, lines)
        # One closing note (email tables E5): the open check, the files and the runbook.
        self.assertEqual(lines[-2:], ["", "Not yet checked against the AutoCount aging menus. Details: "
                                          "ar_tracker_latest.csv and ap_tracker_latest.csv on Drive; runbook: "
                                          "arap_aging_runbook.md."])

    def test_the_ar_part_is_unchanged_for_customers_overdue_in_both_weeks(self):
        transport = Transport()
        self.run_summary(TUE, transport, ar_overdue_min_amount=200)
        self.run_summary(self.MON_0930, transport, data=paid_book(), ar_overdue_min_amount=200)
        for call, before in zip(transport.calls, AR_PART_BEFORE):
            lines = json.loads(call["body"])["lines"]
            self.assertEqual(lines[:len(before)], before)
            self.assertEqual(lines[len(before)], "")

    def test_a_customer_not_overdue_last_week_is_marked_new(self):
        transport = Transport()
        self.run_summary(TUE, transport, data=new_customer_book())
        first = "\n".join(json.loads(transport.calls[-1]["body"])["lines"])
        self.assertNotIn("DEBT-N01", first)  # open but not overdue yet
        self.assertNotIn("(new)", first)  # no earlier week: nothing is marked
        self.run_summary(self.MON_0930, transport, data=new_customer_book())
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        self.assertIn("- DEBT-N01 Example New Customer (new): S$700.00 overdue, oldest 5 days, no payment on record, "
                      "change +S$700.00", lines)
        self.assertTrue(any(line.startswith("- DEBT-A01 Example Trading A: ") for line in lines))

    def test_selected_suppliers_are_listed_per_invoice_by_due_date(self):
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=paid_book(), scope={"creditors": ["CRED-B03", "CRED-B01"]})
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        start = lines.index("SUPPLIERS (AP), selected suppliers, by invoice due date:")
        self.assertEqual(lines[start:start + 8], [
            "SUPPLIERS (AP), selected suppliers, by invoice due date:",
            "Overdue: S$1,895.00, 2 invoices",
            "  - CRED-B01 Example Supplier Japan, PI-0501: S$1,335.00 (JPY 150,000.00), due 2026-11-04",
            "  - CRED-B03 Example Supplier Local, PI-0503: S$560.00, due 2026-11-20",
            "Due this week (2026-11-23 to 2026-11-29): S$210.00, 1 invoice",
            "  - CRED-B03 Example Supplier Local, PI-0504: S$210.00, due 2026-11-24",
            "Due next week (2026-11-30 to 2026-12-06): S$0.00, 0 invoices",
            "",
        ])
        text = "\n".join(lines)
        self.assertNotIn("CRED-B02", text)  # not selected
        self.assertEqual(lines[-2], tracking.UNPAID)

    def test_invoices_dated_before_the_scope_start_are_left_out(self):
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=paid_book(),
                         scope={"creditors": ["CRED-B03"], "from_doc_date": "2026-11-15"})
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        text = "\n".join(lines)
        self.assertIn("SUPPLIERS (AP), selected suppliers, invoices dated from 2026-11-15, by due date:", lines)
        self.assertIn("Overdue: S$0.00, 0 invoices", lines)
        self.assertNotIn("PI-0503", text)  # dated 14 Nov
        self.assertIn("  - CRED-B03 Example Supplier Local, PI-0504: S$210.00, due 2026-11-24", lines)

    def test_a_supplier_with_no_invoice_keyed_is_named_never_shown_as_nothing_due(self):
        # Brimag B0 (2 Dec): its invoices are not keyed in AutoCount at all. Zero bands would read as
        # "nothing owed"; the weekly names the gap instead.
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=paid_book(), scope={"creditors": ["CRED-B04"]})
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        start = lines.index("SUPPLIERS (AP), selected suppliers, by invoice due date:")
        self.assertEqual(lines[start:start + 3], [
            "SUPPLIERS (AP), selected suppliers, by invoice due date:",
            "- CRED-B04 Example Freight E: no invoice keyed in AutoCount, so the amount due is unknown.",
            "",
        ])
        text = "\n".join(lines)
        for zero in ("Overdue: S$0.00", "Due this week", "Due next week"):
            self.assertNotIn(zero, text)

    def test_a_supplier_with_no_invoice_keyed_is_listed_after_the_others(self):
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=paid_book(), scope={"creditors": ["CRED-B04", "CRED-B03"]})
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        start = lines.index("SUPPLIERS (AP), selected suppliers, by invoice due date:")
        self.assertEqual(lines[start:start + 8], [
            "SUPPLIERS (AP), selected suppliers, by invoice due date:",
            "Overdue: S$560.00, 1 invoice",
            "  - CRED-B03 Example Supplier Local, PI-0503: S$560.00, due 2026-11-20",
            "Due this week (2026-11-23 to 2026-11-29): S$210.00, 1 invoice",
            "  - CRED-B03 Example Supplier Local, PI-0504: S$210.00, due 2026-11-24",
            "Due next week (2026-11-30 to 2026-12-06): S$0.00, 0 invoices",
            "- CRED-B04 Example Freight E: no invoice keyed in AutoCount, so the amount due is unknown.",
            "",
        ])

    def test_many_suppliers_with_no_invoice_keyed_still_fit_the_email(self):
        transport = Transport()
        codes = ["CRED-X%02d" % i for i in range(50)]  # not in AutoCount at all: no name
        self.run_summary(self.MON_0930, transport, data=paid_book(), scope={"creditors": codes})
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        self.assertTrue(tracking.fits(lines))
        named = [line for line in lines if line.endswith(": no invoice keyed in AutoCount, so the amount due is unknown.")]
        self.assertEqual(named[0], "- CRED-X00: no invoice keyed in AutoCount, so the amount due is unknown.")
        self.assertIn("- +%d more selected suppliers with no invoice keyed in AutoCount." % (50 - len(named)), lines)

    def test_all_suppliers_lists_every_invoice_and_names_no_unkeyed_supplier(self):
        # With "all", most creditors have no invoice in the scope; naming each one as "amount due
        # unknown" would bury the invoices, so one plain line says they are left out.
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=paid_book(),
                         scope={"creditors": "all", "from_doc_date": "2026-11-15"})
        payload = json.loads(transport.calls[-1]["body"])
        lines = payload["lines"]
        start = lines.index("SUPPLIERS (AP), all suppliers, invoices dated from 2026-11-15, by due date:")
        self.assertEqual(lines[start + 1:start + 7], [
            "Overdue: S$0.00, 0 invoices",
            "Due this week (2026-11-23 to 2026-11-29): S$210.00, 1 invoice",
            "  - CRED-B03 Example Supplier Local, PI-0504: S$210.00, due 2026-11-24",
            "Due next week (2026-11-30 to 2026-12-06): S$0.00, 0 invoices",
            "- All suppliers are included; suppliers with no invoice dated from 2026-11-15 keyed in AutoCount "
            "are not listed.",
            "",
        ])
        text = json.dumps(payload)
        for unkeyed in ("CRED-B01", "CRED-B02", "CRED-B04", "so the amount due is unknown", "amount due unknown"):
            self.assertNotIn(unkeyed, text)
        report = payload["report"]
        self.assertEqual([s["heading"] for s in report["sections"]][1:], ["Suppliers to pay, by due date"])
        self.assertEqual(report["sections"][1]["intro"], "All suppliers, invoices dated from 2026-11-15. "
                         "Suppliers with no invoice keyed in AutoCount are not listed. " + tracking.UNPAID)
        self.assertLessEqual(len(report["sections"][1]["intro"]), 200)
        self.assertTrue(tracking.report_fits(report))

    def test_all_suppliers_with_no_invoice_in_the_scope_never_reads_as_nothing_due(self):
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=paid_book(),
                         scope={"creditors": "all", "from_doc_date": "2026-12-01"})
        payload = json.loads(transport.calls[-1]["body"])
        lines = payload["lines"]
        start = lines.index("SUPPLIERS (AP), all suppliers, invoices dated from 2026-12-01, by due date:")
        self.assertEqual(lines[start + 1:start + 3], [
            "- All suppliers are included, but no invoice dated from 2026-12-01 is keyed in AutoCount, "
            "so no amount due is known.",
            "",
        ])
        text = json.dumps(payload)
        for wrong in ("Overdue: S$0.00", "none selected", "None selected", "CRED-B0"):
            self.assertNotIn(wrong, text)
        self.assertEqual(payload["report"]["sections"][1], {
            "heading": "Supplier payments", "kind": "bullets", "columns": [],
            "rows": [{"cells": ["All suppliers are included, but no invoice dated from 2026-12-01 is keyed in "
                                "AutoCount, so no amount due is known."], "style": "muted"}]})

    def test_no_invoice_dated_from_the_scope_start_names_that_date(self):
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=paid_book(),
                         scope={"creditors": ["CRED-B03"], "from_doc_date": "2026-12-01"})
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        start = lines.index("SUPPLIERS (AP), selected suppliers, invoices dated from 2026-12-01, by due date:")
        self.assertEqual(lines[start + 1:start + 3], [
            "- CRED-B03 Example Supplier Local: no invoice dated from 2026-12-01 keyed in AutoCount, "
            "so the amount due is unknown.",
            "",
        ])
        self.assertNotIn("Overdue: S$0.00", "\n".join(lines))

    def test_a_later_invoice_is_not_in_the_weekly(self):
        transport = Transport()
        self.run_summary(TUE, transport, scope={"creditors": ["CRED-B02"]})
        text = "\n".join(json.loads(transport.calls[-1]["body"])["lines"])
        # PI-0502 falls due on 16 Dec (later than next week); PI-0505 has been overdue since April.
        self.assertNotIn("PI-0502", text)
        self.assertIn("  - CRED-B02 Example Supplier US, PI-0505: S$670.00 (USD 500.00), due 2026-04-19", text)

    def test_other_system_names_in_party_names_are_lower_cased(self):
        data = base.fixture_data()
        data["ar_parties"] = [dict(p, PartyName="Example AC2-SALES Partner") if p["PartyCode"] == "DEBT-A01" else p
                              for p in data["ar_parties"]]
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=data)
        text = "\n".join(json.loads(transport.calls[-1]["body"])["lines"])
        self.assertIn("- DEBT-A01 Example ac2-sales Partner:", text)
        self.assertIn("AC2-SALES", tracking.OTHER_SYSTEMS)

    def test_listed_customers_threshold_and_details(self):
        transport = Transport()
        self.run_summary(self.MON_0930, transport, ar_overdue_min_amount=200)
        text = "\n".join(json.loads(transport.calls[-1]["body"])["lines"])
        self.assertIn("Overdue S$200.00 or more (2), largest first; online-shop customers left out:", text)
        self.assertIn("- DEBT-A01 Example Trading A: S$1,450.00 overdue, oldest 105 days, last paid 2026-09-15 "
                      "S$200.00; unapplied credit S$80.00", text)
        self.assertIn("- DEBT-A04 Example Retail D: S$300.00 overdue, oldest 312 days, last paid 2026-02-01 S$50.00",
                      text)
        self.assertIn("no earlier week to compare yet", text)

    def test_a_customer_exactly_at_the_threshold_is_listed_and_max_parties_cuts_the_list(self):
        transport = Transport()
        self.run_summary(self.MON_0930, transport, ar_overdue_min_amount=300, max_parties=1,
                         scope={"creditors": ["CRED-B01", "CRED-B02", "CRED-B03"]})
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        text = "\n".join(lines)
        # DEBT-A04 is overdue exactly S$300.00: it counts, but only one customer fits the list.
        self.assertIn("Overdue S$300.00 or more (2), largest first; online-shop customers left out:", text)
        self.assertEqual(sum(line.startswith("- DEBT-") for line in lines), 1)
        self.assertIn("- DEBT-A01 Example Trading A:", text)
        self.assertIn("- +1 more: see ar_tracker_latest.csv", text)
        # Overdue on 23 Nov: PI-0501, PI-0503 and PI-0505; one is listed.
        self.assertIn("  - +2 more: see ap_open_items_latest.csv", text)
        self.assertEqual(tracking.AP_ITEMS_NAME, arap.AP_ITEMS_NAME)

    def test_online_shop_changes_stay_out_of_the_customer_change(self):
        transport = Transport()
        self.run_summary(TUE, transport)
        self.run_summary(self.MON_0930, transport, data=cleared_book())
        web = self.rows("ar")["DEBT-WEB"]
        self.assertEqual((web["online_shop"], web["overdue_change"]), ("true", "400.00"))
        text = "\n".join(json.loads(transport.calls[-1]["body"])["lines"])
        # Only DEBT-A04's cleared 300.00 moves the line; it is no longer open, yet its change counts.
        self.assertIn("CUSTOMERS (AR): S$1,450.00 overdue in total, 1 customer; change since 2026-11-17: -S$300.00.",
                      text)

    def test_long_lists_fit_the_sender_limits(self):
        data = base.fixture_data()
        names = ["Example École Spört %02d 户外 HEALTH Supplies Group Holdings" % i for i in range(60)]
        data["ar_parties"] += [base.party("DEBT-L%02d" % i, names[i]) for i in range(60)]
        data["ar_invoice"] += [base.debit(900 + i, "DEBT-L%02d" % i, "2026-08-01", "2026-08-31", "%d.00" % (600 + i))
                               for i in range(60)]
        data["ap_parties"] += [base.party("CRED-L%02d" % i, names[i]) for i in range(40)]
        data["ap_invoice"] += [base.debit(950 + i, "CRED-L%02d" % i, "2026-11-01", "2026-11-25", "100.00", prefix="PI")
                               for i in range(40)]
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=data, max_parties=20,
                         scope={"creditors": ["CRED-L%02d" % i for i in range(40)]})
        lines = json.loads(transport.calls[-1]["body"])["lines"]
        self.assertTrue(tracking.fits(lines), (len(lines), len("\n".join(lines))))
        self.assertEqual((tracking.MAX_LINES, tracking.MAX_BODY), (40, 6000))  # the accounts notice limits
        text = "\n".join(lines)
        self.assertRegex(text, r"- \+\d+ more: see ar_tracker_latest.csv")
        self.assertRegex(text, r"  - \+\d+ more: see ap_open_items_latest.csv")
        for other in tracking.OTHER_SYSTEMS:
            self.assertNotIn(other, text)
        self.assertIn("Example Ecole Sport 59 ?? health", text)
        self.assertTrue(all(" " <= ch <= "~" for ch in text.replace("\n", "")))

    # ---- the staff report (payload v2) ---- #
    def two_weeks(self, data=None, scope=None, **summary):
        transport = Transport()
        self.run_summary(TUE, transport, data=data, scope=scope, **summary)
        self.run_summary(self.MON_0930, transport, data=data, scope=scope, **summary)
        return [json.loads(call["body"]) for call in transport.calls]

    def test_the_report_shows_the_same_figures_as_the_lines(self):
        scope = {"creditors": ["CRED-B03", "CRED-B01", "CRED-B09"]}
        first, second = self.two_weeks(data=new_customer_book(), scope=scope)
        self.assertEqual(second["schema"], "xb.ac2.arap_weekly_summary.v2")
        report, text = second["report"], "\n".join(second["lines"])
        # The AR totals, count and change: the same Decimal figures as the lines' AR line.
        self.assertIn("CUSTOMERS (AR): S$2,450.00 overdue in total, 3 customers; change since 2026-11-17: +S$700.00.",
                      text)
        self.assertEqual(report["headline"], "Customers owe S$2,450.00 overdue, change since 2026-11-17: +S$700.00. "
                                             "Suppliers: S$210.00 due this week, S$1,895.00 already overdue.")
        self.assertEqual(report["kpis"], [
            {"label": "Customers overdue", "value": "S$2,450.00", "tone": "neg", "delta": "+S$700.00 since 2026-11-17"},
            {"label": "Customers with overdue", "value": "3", "tone": "none", "note": "2 owe S$500.00 or more"},
            {"label": "Suppliers overdue", "value": "S$1,895.00", "tone": "neg", "note": "2 invoices"},
            {"label": "Due this week", "value": "S$210.00", "tone": "none", "note": "1 invoice; next week S$0.00"},
        ])
        # The AP bands: the same totals and counts as the lines' band lines.
        for band in ("Overdue: S$1,895.00, 2 invoices", "Due this week (2026-11-23 to 2026-11-29): S$210.00, 1 invoice",
                     "Due next week (2026-11-30 to 2026-12-06): S$0.00, 0 invoices"):
            self.assertIn(band, second["lines"])
        self.assertEqual(report_cells(report), [
            ("DEBT-A01", ["Example Trading A", "1,450.00", "0.00"], "none"),
            ("DEBT-N01", ["Example New Customer", "700.00", "+700.00"], "none"),
            (None, ["1 more customer under S$500.00", "300.00", "0.00"], "muted"),
            (None, ["All customers overdue (3)", "2,450.00", "+700.00"], "total"),
            (None, ["Overdue, 2 invoices", "", "1,895.00"], "band_red"),
            ("CRED-B01", ["Example Supplier Japan", "2026-11-04", "1,335.00"], "item"),
            ("CRED-B03", ["Example Supplier Local", "2026-11-20", "560.00"], "item"),
            (None, ["Due this week (2026-11-23 to 2026-11-29), 1 invoice", "", "210.00"], "band_amber"),
            ("CRED-B03", ["Example Supplier Local", "2026-11-24", "210.00"], "item"),
            (None, ["Due next week (2026-11-30 to 2026-12-06), 0 invoices", "", "0.00"], "band_navy"),
            (None, ["CRED-B09: amount due unknown"], "none"),
        ])
        customers = report["sections"][0]["rows"]
        self.assertEqual([(r.get("bar"), r["tones"][2]) for r in customers], [(59, "none"), (29, "neg"), (None, "none"),
                                                                              (None, "neg")])
        self.assertEqual(customers[1]["sub"], "Oldest 5 days (new), no payment on record")
        self.assertEqual(report["sections"][1]["rows"][1]["sub"], "Invoice PI-0501, JPY 150,000.00")
        # Table-first (email tables E5): INFO, the week in the title (G2 L1), one note (G2 L2, decision 2A);
        # the supplier-payment caveat sits with the supplier table.
        self.assertEqual((report["title"], report["status"]), ("Weekly AR/AP summary, week of 23 Nov 2026", "INFO"))
        self.assertEqual(report["notes"], [
            "Not yet checked against the AutoCount aging menus. Details: ar_tracker_latest.csv and "
            "ap_tracker_latest.csv on Drive; runbook: arap_aging_runbook.md."])
        self.assertEqual(report["sections"][1]["intro"], "Selected suppliers. " + tracking.UNPAID)
        self.assertEqual([c["label"] for c in report["sections"][0]["columns"]], ["Customer", "Overdue (S$)", "Change"])
        self.assertNotIn("SGD", json.dumps(report).replace('"SGD"', ""))
        self.assertNotIn("CRED-B02", json.dumps(report))  # not selected
        # Week one has no earlier week: no change figure anywhere, as in the lines.
        self.assertEqual(first["report"]["kpis"][0]["note"], "No earlier week to compare yet")
        self.assertNotIn("delta", first["report"]["kpis"][0])
        self.assertEqual({r["cells"][2] for r in first["report"]["sections"][0]["rows"]}, {"-"})

    def test_a_falling_overdue_reads_green_and_no_supplier_is_named_by_default(self):
        transport = Transport()
        self.run_summary(TUE, transport)
        self.run_summary(self.MON_0930, transport, data=paid_book())
        report = json.loads(transport.calls[-1]["body"])["report"]
        self.assertEqual(report["kpis"][0], {"label": "Customers overdue", "value": "S$250.00", "tone": "pos",
                                             "delta": "-S$1,500.00 since 2026-11-17"})
        self.assertEqual(len(report["kpis"]), 2, "no supplier tiles without selected suppliers")
        self.assertEqual(report["sections"][1], {"heading": "Supplier payments", "kind": "bullets", "columns": [],
                                                 "rows": [{"cells": ["None selected yet."], "style": "muted"}]})
        text = json.dumps(report)
        for leak in ("CRED-", "Example Supplier", "PI-0", "1,335.00", "DEBT-WEB"):
            self.assertNotIn(leak, text)

    @unittest.skipUnless(shutil.which("node"), "a Node runtime is required to load the shared renderer")
    def test_long_lists_fit_the_report_limits_and_pass_the_senders_check(self):
        data = base.fixture_data()
        names = ["Example École Spört %02d 户外 HEALTH Supplies Group Holdings" % i for i in range(60)]
        data["ar_parties"] += [base.party("DEBT-L%02d" % i, names[i]) for i in range(60)]
        data["ar_invoice"] += [base.debit(900 + i, "DEBT-L%02d" % i, "2026-08-01", "2026-08-31", "%d.00" % (600 + i))
                               for i in range(60)]
        data["ap_parties"] += [base.party("CRED-L%02d" % i, names[i]) for i in range(40)]
        data["ap_invoice"] += [base.debit(950 + i, "CRED-L%02d" % i, "2026-11-01", "2026-11-25", "100.00", prefix="PI")
                               for i in range(40)]
        # 25 selected suppliers with invoices and 25 with none (the settings allow 50).
        creditors = ["CRED-L%02d" % i for i in range(25)] + ["CRED-X%02d" % i for i in range(25)]
        transport = Transport()
        self.run_summary(self.MON_0930, transport, data=data, max_parties=20, scope={"creditors": creditors})
        report = json.loads(transport.calls[-1]["body"])["report"]
        self.assertTrue(tracking.report_fits(report))
        self.assertTrue(all(1 <= len(s["rows"]) <= 25 for s in report["sections"]))
        customers, suppliers, not_keyed = report["sections"]
        # 61 customers at or over S$500 (the 60 added and DEBT-A01): 20 listed, the rest counted.
        self.assertEqual([r["cells"][:2] for r in customers["rows"][-3:]], [
            ["+41 more: see ar_tracker_latest.csv", "25,420.00"], ["1 more customer under S$500.00", "300.00"],
            ["All customers overdue (62)", "39,520.00"]])
        self.assertEqual(len(customers["rows"]), 23)
        self.assertIn(["+5 more: see ap_open_items_latest.csv", "", "500.00"], [r["cells"] for r in suppliers["rows"]])
        self.assertEqual(not_keyed["rows"][-1], {"cells": ["+5 more selected suppliers"], "style": "muted"})
        text = json.dumps(report)
        self.assertTrue(text.isascii())
        for other in tracking.OTHER_SYSTEMS:
            self.assertNotIn(other, text)
        self.assertIn("Example Ecole Sport 59 ?? health", text)
        sender = shared_renderer(report)
        self.assertEqual(sender["problem"], "", "the sender's closed check accepts the VM's report")
        self.assertLess(len(sender["html"]), sender["cap"], "the HTML stays under the sender's cap, so it is not text-only")
        self.assertIn("ALL CUSTOMERS OVERDUE (62)", sender["text"].upper())

    def test_the_report_never_grows_past_the_limits(self):
        report = {"title": "t", "period": "p", "headline": "h", "kpis": [], "notes": ["n"],
                  "sections": [{"heading": "s", "kind": "bullets", "columns": [], "rows": [{"cells": ["x"]}] * 25}]}
        self.assertTrue(tracking.report_fits(report))
        for broken in ({**report, "sections": [{**report["sections"][0], "rows": [{"cells": ["x"]}] * 26}]},
                       {**report, "sections": [{**report["sections"][0], "rows": [{"cells": ["x" * 121]}]}]},
                       {**report, "sections": [{**report["sections"][0], "rows": [{"cells": ["x"], "sub": "y" * 201}]}]},
                       {**report, "headline": "h" * 201},
                       {**report, "next": "x" * 201},
                       {**report, "sections": [{**report["sections"][0], "intro": "i" * 201}]},
                       {**report, "notes": ["n", "m"]},  # one small-print note (G2 L2)
                       {**report, "notes": ["n" * 201]},
                       {**report, "notes": ["n" * 199] * 400}):
            self.assertFalse(tracking.report_fits(broken))

    def test_plain_text_rules(self):
        self.assertEqual(tracking.plain("  Café\tNoël  ☃ "), "Cafe Noel ?")
        self.assertEqual(tracking.plain("A" * 60), "A" * 37 + "...")
        self.assertEqual(tracking.plain("XT-CODES and MEMBER-SYNC and AC2-STOCK and AC2-SALES", 80),
                         "xt-codes and member-sync and ac2-stock and ac2-sales")
        self.assertEqual(tracking.plain(None), "")


def at(day, hour=9):
    return datetime(2026, 11, day, hour, 30, 5, tzinfo=SGT)


HEADER_0930 = "Supplier invoices to pay soon (AutoCount data as at 2026-11-%02d 09:30 SGT):"
FOOTER = ("Each invoice is listed once, 3 working days before it falls due (or on the first day it is keyed "
          "after that). Runbook: arap_aging_runbook.md.")
PI_0503 = "- CRED-B03 Example Supplier Local, PI-0503: S$560.00, due Fri 2026-11-20"
PI_0504 = "- CRED-B03 Example Supplier Local, PI-0504: S$210.00, due Tue 2026-11-24"


class ReminderTests(TrackingTestCase):
    SCOPE = {"creditors": ["CRED-B03"]}

    def run_reminder(self, now, transport, data=None, environ=ENV, scope=None, **reminder):
        settings = self.settings(scope=scope or self.SCOPE, reminder_on=True, reminder=reminder)
        return self.run_at(now, data=data, settings=settings, environ=environ, reminder_transport=transport)

    @staticmethod
    def lines(transport, index=-1):
        return json.loads(transport.calls[index]["body"])["lines"]

    def test_working_days_before_the_due_date(self):
        friday, tuesday = datetime(2026, 11, 20).date(), datetime(2026, 11, 24).date()
        self.assertEqual(tracking.reminder_day(friday, 3, set()).isoformat(), "2026-11-17")
        self.assertEqual(tracking.reminder_day(friday, 3, {"2026-11-18"}).isoformat(), "2026-11-16")
        self.assertEqual(tracking.reminder_day(tuesday, 3, set()).isoformat(), "2026-11-19")  # weekend skipped
        self.assertEqual(tracking.reminder_day(tuesday, 0, set()), tuesday)

    def test_an_invoice_is_listed_once_three_working_days_before_it_is_due(self):
        transport = Transport()
        first = self.run_reminder(at(16), transport)
        self.assertEqual((first["reminder_status"], first["reminder_http_status"]), ("sent", 200))
        self.assertEqual(self.lines(transport), [])  # nothing due yet: the POST still goes (daily heartbeat)
        self.run_reminder(at(17), transport)
        self.assertEqual(self.lines(transport), [HEADER_0930 % 17, PI_0503, "", FOOTER])
        self.assertEqual(self.run_reminder(at(17, 10), transport)["reminder_status"], "not_due")
        self.run_reminder(at(18), transport)
        self.assertEqual(self.lines(transport), [])  # PI-0503 is never listed again
        self.run_reminder(at(19), transport)
        self.assertEqual(self.lines(transport), [HEADER_0930 % 19, PI_0504, "", FOOTER])
        self.assertEqual(len(transport.calls), 4)
        state = json.loads((self.archive / tracking.REMINDER_STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(state["reminded"], {"CRED-B03|PI-0503": "2026-11-17", "CRED-B03|PI-0504": "2026-11-19"})
        self.assertEqual(state["last_sent_day"], "2026-11-19")

    def test_status_carries_the_last_sent_day_for_the_daily_health_check(self):
        # The 07:30 health check reads the 06:30 run, which is always not_due: only the last sent day
        # can show that yesterday's reminder never went out.
        transport = Transport([200, 502])
        self.assertEqual(self.run_reminder(at(16), transport)["reminder_last_sent_day"], "2026-11-16")
        early = self.run_reminder(at(17, 6), transport)
        self.assertEqual((early["reminder_status"], early["reminder_last_sent_day"]), ("not_due", "2026-11-16"))
        failed = self.run_reminder(at(17), transport)
        self.assertEqual((failed["reminder_status"], failed["reminder_last_sent_day"]), ("send_failed", "2026-11-16"))
        written = json.loads((self.archive / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))
        self.assertEqual(written["reminder_last_sent_day"], "2026-11-16")
        (self.archive / tracking.REMINDER_STATE_NAME).write_text("{not json", encoding="utf-8")
        broken = self.run_reminder(at(18), transport)
        self.assertEqual((broken["reminder_status"], broken["reminder_last_sent_day"]), ("state_unreadable", None))
        self.assertEqual(len(transport.calls), 2)

    def test_a_public_holiday_is_not_a_working_day(self):
        transport = Transport()
        self.run_reminder(at(16), transport, public_holidays=["2026-11-18"])
        self.assertEqual(self.lines(transport), [HEADER_0930 % 16, PI_0503, "", FOOTER])

    def test_an_invoice_keyed_late_is_listed_on_the_next_run_as_due_or_was_due(self):
        transport = Transport()
        self.run_reminder(at(21), transport)  # Saturday: the reminder runs every day
        self.assertEqual(self.lines(transport), [
            HEADER_0930 % 21, PI_0503.replace(", due Fri", ", was due Fri"), PI_0504, "", FOOTER])

    def test_only_selected_suppliers_from_the_start_date(self):
        transport = Transport()
        self.run_reminder(at(21), transport, scope={"creditors": ["CRED-B03"], "from_doc_date": "2026-11-15"})
        payload = json.loads(transport.calls[-1]["body"])
        self.assertEqual(payload["lines"], [HEADER_0930 % 21, PI_0504, "", FOOTER])
        self.assertEqual(payload["keyed"], [{"creditor": "CRED-B03", "doc_no": "PI-0504", "ref": "REF-504"}])
        self.assertNotIn("CRED-B01", json.dumps(payload))  # overdue since 4 Nov, never selected

    def test_all_suppliers_picks_up_a_supplier_first_seen_in_a_later_export(self):
        # The owner's choice (8 Dec): every supplier, including ones added to AutoCount later. A
        # list in the settings would miss CRED-B09; "all" reads the creditors of each export.
        later = base.fixture_data()
        later["ap_parties"].append(base.party("CRED-B09", "Example New Supplier"))
        later["ap_invoice"].append(base.debit(509, "CRED-B09", "2026-11-18", "2026-11-23", "300.00", prefix="PI"))
        scope = {"creditors": "all", "from_doc_date": "2026-11-15"}
        transport = Transport()
        self.run_reminder(at(18), transport, scope=scope)
        self.assertEqual(self.lines(transport), [])  # PI-0504 is not due for a reminder until the 19th
        self.assertNotIn("CRED-B09", transport.calls[-1]["body"].decode("ascii"))
        self.run_reminder(at(19), transport, data=later, scope=scope)
        payload = json.loads(transport.calls[-1]["body"])
        self.assertEqual(payload["lines"], [
            HEADER_0930 % 19, "- CRED-B09 Example New Supplier, PI-0509: S$300.00, due Mon 2026-11-23", PI_0504,
            "", FOOTER])
        self.assertEqual(sorted(k["creditor"] for k in payload["keyed"]), ["CRED-B03", "CRED-B09"])
        # The same later export with a list: only the listed supplier.
        listed = Transport()
        self.archive.joinpath(tracking.REMINDER_STATE_NAME).unlink()
        self.run_reminder(at(19), listed, data=later, scope={"creditors": ["CRED-B03"], "from_doc_date": "2026-11-15"})
        self.assertNotIn("CRED-B09", listed.calls[-1]["body"].decode("ascii"))

    def test_the_post(self):
        transport = Transport()
        run_id = base.run_id_with("560")
        with mock.patch.object(arap.uuid, "uuid4", return_value=run_id):
            self.run_reminder(at(17), transport)
        call = transport.calls[-1]
        self.assertEqual(call["url"], REMINDER_URL)
        self.assertEqual(call["headers"]["X-XB-Alert-Token"], FAKE_SECRET)
        self.assertEqual(call["headers"]["User-Agent"], tracking.REMINDER_USER_AGENT)
        payload = json.loads(call["body"].decode("ascii"))
        self.assertEqual(tuple(payload), tracking.REMINDER_PAYLOAD_KEYS)
        self.assertEqual((payload["schema"], payload["event"], payload["day"]),
                         ("xb.ac2.ap_due_reminder.v2", "ac2_ap_due_reminder", "2026-11-17"))
        self.assertEqual(payload["run_id"], run_id.hex)
        # Every open selected invoice, listed or not, for the not-keyed check.
        self.assertEqual(payload["keyed"], [{"creditor": "CRED-B03", "doc_no": "PI-0503", "ref": "REF-503"},
                                            {"creditor": "CRED-B03", "doc_no": "PI-0504", "ref": "REF-504"}])
        status = without_status_run_id((self.archive / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"), run_id)
        for leak in ("CRED-B03", "PI-0503", "Example Supplier", "560"):
            self.assertNotIn(leak, status)

    def test_the_reminder_is_a_to_do_table_one_row_per_invoice(self):
        # Email tables E5: the AP_DUE reminder as a table-first report, the day in the title (G2 L1), one note
        # (G2 L2) and one text line per row for the text-only fallback (G2 L3).
        transport = Transport()
        self.run_reminder(at(21), transport, data=self.foreign_book(), scope=self.FOREIGN_SCOPE)
        payload = json.loads(transport.calls[-1]["body"])
        report = payload["report"]
        self.assertEqual({k: report[k] for k in ("title", "status", "period", "headline", "next", "notes", "kpis")}, {
            "title": "3 supplier invoices to pay, Sat 21 Nov 2026",
            "status": "TO DO",
            "period": "AutoCount data as at 2026-11-21 09:30 SGT",
            "headline": "S$1,440.00 in all; 1 already past its due date.",
            "next": "Pay or schedule each invoice. If one is already paid, ignore its row.",
            "notes": [FOOTER],
            "kpis": [],
        })
        (table,) = report["sections"]
        self.assertEqual((table["heading"], [c["label"] for c in table["columns"]]),
                         ("", ["Supplier", "Invoice", "Due", "Amount (S$)"]))
        self.assertEqual([(r["tag"], r["cells"], r["tones"][2], r.get("sub")) for r in table["rows"]], [
            ("CRED-B03", ["Example Supplier Local", "PI-0503", "Fri 20 Nov 2026, past due", "560.00"], "warn", None),
            ("CRED-B03", ["Example Supplier Local", "PI-0504", "Tue 24 Nov 2026", "210.00"], "none", None),
            ("CRED-B07", ["Example Supplier Euro", "PI-0507", "Wed 25 Nov 2026", "670.00"], "none", "EUR 500.00"),
        ])
        invoice_lines = [line for line in payload["lines"] if line.startswith("- CRED-")]
        self.assertEqual(len(invoice_lines), len(table["rows"]))
        self.assertTrue(tracking.report_fits(report))
        self.assertNotIn("SGD", json.dumps(payload))

    @unittest.skipUnless(shutil.which("node"), "a Node runtime is required to load the shared renderer")
    def test_the_reminder_report_passes_the_senders_check(self):
        transport = Transport()
        self.run_reminder(at(21), transport, data=self.foreign_book(), scope=self.FOREIGN_SCOPE)
        sender = shared_renderer(json.loads(transport.calls[-1]["body"])["report"])
        self.assertEqual(sender["problem"], "")
        self.assertIn("TO DO", sender["text"])
        self.assertIn("Next: Pay or schedule each invoice.", sender["text"])

    def test_a_day_with_nothing_to_list_has_no_report(self):
        transport = Transport()
        self.run_reminder(at(16), transport)
        payload = json.loads(transport.calls[-1]["body"])
        self.assertEqual((payload["lines"], payload["report"]), ([], None))

    FOREIGN_SCOPE = {"creditors": ["CRED-B03", "CRED-B07"]}

    @staticmethod
    def foreign_book():
        """The fake book plus a euro supplier with one invoice due Wed 25 Nov (EUR 500.00 at 1.34)."""
        data = base.fixture_data()
        data["ap_parties"].append(base.party("CRED-B07", "Example Supplier Euro", ccy="EUR"))
        data["ap_invoice"].append(base.debit(507, "CRED-B07", "2026-11-16", "2026-11-25", "500.00", ccy="EUR",
                                             rate="1.34", prefix="PI"))
        return data

    def test_not_before_the_send_hour_and_never_when_off(self):
        transport = Transport()
        self.assertEqual(self.run_reminder(at(17, 8), transport)["reminder_status"], "not_due")
        off = self.settings(scope=self.SCOPE, reminder_on=True, reminder={"enabled": False})
        self.assertEqual(off["reminder"]["webhook_url"], REMINDER_URL)
        result = self.run_at(at(17), settings=off, reminder_transport=transport)
        self.assertEqual((result["status"], result["reminder_status"], result["reminder_http_status"]),
                         ("success", "disabled", None))
        self.assertEqual(transport.calls, [])
        self.assertFalse((self.archive / tracking.REMINDER_STATE_NAME).exists())

    def test_a_failed_send_marks_nothing_and_the_next_hour_tries_again(self):
        transport = Transport([502, OSError("fake timeout"), 200])
        self.assertEqual(self.run_reminder(at(17), transport)["reminder_http_status"], 502)
        second = self.run_reminder(at(17, 10), transport)
        self.assertEqual((second["reminder_status"], second["reminder_http_status"]), ("send_failed", None))
        self.assertEqual(self.run_reminder(at(17, 11), transport)["reminder_status"], "sent")
        self.assertEqual([self.lines(transport, i) for i in range(3)],
                         [[HEADER_0930.replace("09:", hour) % 17, PI_0503, "", FOOTER] for hour in ("09:", "10:", "11:")])

    def test_an_unreadable_state_sends_nothing(self):
        self.archive.mkdir(parents=True)
        path = self.archive / tracking.REMINDER_STATE_NAME
        for broken in ("{not json", json.dumps({"schema": "other", "reminded": {}})):
            path.write_text(broken, encoding="utf-8")
            transport = Transport()
            result = self.run_reminder(at(17), transport)
            self.assertEqual((result["status"], result["reminder_status"]), ("success", "state_unreadable"))
            self.assertEqual(transport.calls, [])
            self.assertEqual(path.read_text(encoding="utf-8"), broken)

    def test_never_sent_from_a_failed_run_or_without_the_secret(self):
        transport = Transport()
        environ = {k: v for k, v in ENV.items() if k != SUMMARY_ENV_VAR}
        self.assertEqual(self.run_reminder(at(17), transport, environ=environ)["reminder_status"], "secret_unavailable")
        source = base.FakeSource(sessions=[base.FakeSession([base.fixture_data()], lock_timeout=True)] * 3)
        with contextlib.redirect_stdout(io.StringIO()):
            result = arap.run_once(self.settings(scope=self.SCOPE, reminder_on=True), source=source, environ=ENV,
                                   clock=lambda: at(17), sleep=lambda _s: None, reminder_transport=transport)
        self.assertEqual(result["reminder_status"], "skipped_failed_run")
        self.assertEqual(transport.calls, [])

    def test_a_reminder_failure_never_changes_the_export(self):
        with mock.patch.object(tracking, "reminder_lines", side_effect=RuntimeError("boom")):
            result = self.run_reminder(at(17), Transport())
        self.assertEqual((result["status"], result["reminder_status"]), ("success", "error"))
        path = self.tmp / "settings.json"
        path.write_text(json.dumps({
            "source": {"server": base.FAKE_SERVER, "expected_database": base.FAKE_DB},
            "output": {"archive_root": str(self.archive)}, "ap_scope": self.SCOPE,
            "reminder": {"enabled": True, "webhook_url": REMINDER_URL, "secret_env_var": SUMMARY_ENV_VAR},
        }), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = arap.main(["--config", str(path)], source=base.FakeSource(
                sessions=[DatedSession(base.fixture_data(), at(18))]), environ=ENV,
                clock=lambda: at(18), reminder_transport=Transport([500]))
        self.assertEqual(code, arap.EXIT_OK)
        written = json.loads((self.archive / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))
        self.assertEqual((written["reminder_status"], written["reminder_http_status"]), ("send_failed", 500))

    def test_a_long_list_fits_and_the_rest_follows_next_day(self):
        data = base.fixture_data()
        data["ap_invoice"] += [base.debit(700 + i, "CRED-B03", "2026-11-16", "2026-11-18", "10.00", prefix="PI")
                               for i in range(45)]
        transport = Transport()
        self.run_reminder(at(17), transport, data=data)
        first = self.lines(transport)
        self.assertTrue(tracking.fits(first), (len(first), len("\n".join(first))))
        self.assertEqual(sum(line.startswith("- CRED-B03") for line in first), tracking.REMINDER_MAX_ITEMS)
        self.assertIn("- +22 more in the next email.", first)  # 46 due: 24 listed
        report = json.loads(transport.calls[-1]["body"])["report"]
        rows = report["sections"][0]["rows"]
        self.assertEqual(len(rows), 25)  # 24 invoices and the "+22 more" row: the sender's row cap
        self.assertEqual(rows[-1], {"cells": ["+22 more in the next email", "", "", ""], "style": "muted"})
        self.assertTrue(tracking.report_fits(report))
        self.run_reminder(at(18), transport, data=data)
        second = self.lines(transport)
        self.assertEqual(sum(line.startswith("- CRED-B03") for line in second), 22)
        self.assertEqual(len(json.loads(transport.calls[-1]["body"])["keyed"]), 47)


if __name__ == "__main__":
    unittest.main()
