"""The member sync run with an errors-only alert (directlocal/xb_member_sync_alert.py; #155, owner 6 Dec 2026).

Offline: no AutoCount, Shopify, n8n, Credential Manager or network. The sync child and the POST are
fakes except in the end-to-end tests, which run the real xb_member_sync.py on a config it refuses.
Every value here is synthetic.
"""

import io
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "n8n-workflows" / "member_sync_error_alert.workflow.json"
for folder in (ROOT / "directlocal", ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import test_member_sync as ms  # noqa: E402  (its made-up numbers and records)
import xb_directlocal  # noqa: E402
import xb_member_import_sitting as sitting  # noqa: E402
import xb_member_match as member_match  # noqa: E402
import xb_member_sync as member_sync  # noqa: E402
import xb_member_sync_alert as alert  # noqa: E402

SGT = timezone(timedelta(hours=8))
DAY1 = datetime(2026, 12, 7, 9, 5, tzinfo=SGT)
DAY1_LATER = datetime(2026, 12, 7, 23, 50, tzinfo=SGT)
DAY2 = datetime(2026, 12, 8, 0, 5, tzinfo=SGT)
CANARY = "M-FAKE-00123"
SECRET = "FAKE-SECRET-VALUE"
URL = "https://n8n.example.com/webhook/member-sync-alert-fake"
# Real refusal codes, made by the sync's own bridge reader (xb_directlocal.bridge_failure_code).
LOGIN_REJECTED = xb_directlocal.bridge_failure_code(b'{"error":"autocount_login_rejected"}\n', 1)
SQL_FAILED = xb_directlocal.bridge_failure_code(b'{"error":"autocount_sql_connection_failed"}\n', 1)
BRIDGE_CRASHED = xb_directlocal.bridge_failure_code(b"", 0xE0434352)
# The run alerts G2 found silent under the first design (Controller, 7 Dec 2026: default-deny).
# #268 row 23: created_time_missing left this list; its pair is a missed-match case (MissedMatchTests).
NAMED_UNEXPECTED = ("changelog_id_reset_detected", "changelog_row_unparsed", "member_linked_to_other_customer",
                    "shopify_customer_linked_to_other_member", "ac2_member_hold_stuck", "missed_match_unrecorded")


def refused(code):
    return json.dumps({"code": code, "status": "refused"}) + "\n"


def completed(status="completed", alerts=(), counts=None, create_enabled=False):
    return {"schema": "xb.directlocal.member_sync.summary.v1", "status": status, "direction": "both", "alerts": list(alerts),
            "shopify_create_enabled": create_enabled, "counts": counts or {}, "refs": {"x": [CANARY]}}


def digest(unfinished=0, uncertain=0):
    return {"status": "ok", "runs": {"completed": 4, "unfinished": unfinished}, "open": {"uncertain_writes": uncertain},
            "alert_refs": {"x": [CANARY]}}


def missed(*cases, open_count=None):
    """What ``xb_member_sync.py missed-matches`` prints (#268 row 23)."""

    return {"status": "ok", "open_count": len(cases) if open_count is None else open_count, "open": list(cases),
            "dismissed": 0, "closed_by_link": 0}


def case(n, code="memberno_exists_outside_window", member_created_day="2026-12-05", names_match=True):
    return {"case_ref": "c-%020x" % n, "member_ref": "m-%020x" % (n + 1000), "customer_masked": "***%03d" % n,
            "member_no_masked": "*******%03d" % n, "code": code, "signed_up_day": "2026-12-03",
            "member_created_day": member_created_day, "names_match": names_match, "found_day": "2026-12-06"}


class FakeRunner:
    """Answers the run, digest and missed-matches children; records every argv."""

    def __init__(self, run_code=0, run_answer=None, run_text=None, digest_code=0, digest_answer=None, missed_code=0, missed_answer=None):
        self.calls = []
        self.run_code, self.digest_code, self.missed_code = run_code, digest_code, missed_code
        self.run_text = run_text if run_text is not None else (
            "progress " + CANARY + "\n" + json.dumps(run_answer if run_answer is not None else completed()) + "\n")
        self.digest_answer = digest_answer if digest_answer is not None else digest()
        self.missed_answer = missed_answer if missed_answer is not None else missed()

    def __call__(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        if argv[2] == "run":
            return self.run_code, self.run_text, "child stderr " + CANARY + "\n"
        if argv[2] == "missed-matches":
            return self.missed_code, json.dumps(self.missed_answer) + "\n", ""
        return self.digest_code, json.dumps(self.digest_answer) + "\n", ""

    def commands(self):
        return [argv[2] for argv, _ in self.calls]


class FakePoster:
    def __init__(self, answer=200):
        self.answer, self.posts = answer, []

    def __call__(self, url, headers, body, timeout):
        self.posts.append({"url": url, "headers": dict(headers), "body": json.loads(body.decode("utf-8")), "timeout": timeout})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class WrapperTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.state_root = base / "sync-state"
        self.state_root.mkdir()
        self.out_dir = base / "alert-state"
        self.out_dir.mkdir()
        self.config = base / "member_sync.json"
        self.config.write_text(json.dumps({"state_root": str(self.state_root)}), encoding="utf-8")
        self.write_settings()
        self.secrets = []

    def write_settings(self, **send):
        value = {"schema": alert.SETTINGS_SCHEMA, "output_dir": str(self.out_dir),
                 "send": {"enabled": True, "webhook_url": URL, "auth_header_name": "X-Fake-Alert-Token",
                          "secret_credential_target": "XB member sync alert fake", "timeout_seconds": 10, **send}}
        (self.config.parent / alert.SETTINGS_NAME).write_text(json.dumps(value), encoding="utf-8")
        return value

    def cred_reader(self, target):
        self.secrets.append(target)
        return SECRET

    def go(self, runner, poster=None, now=DAY1, cred_reader=None, clock=None):
        out, err = io.StringIO(), io.StringIO()
        poster = poster if poster is not None else FakePoster()
        code = alert.run(str(self.config), "both", now=lambda: now, runner=runner, cred_reader=cred_reader or self.cred_reader,
                         poster=poster, stdout=out, stderr=err, clock=clock)
        status = json.loads(err.getvalue().splitlines()[-1])
        return code, status, out.getvalue(), err.getvalue(), poster


class JudgeTests(unittest.TestCase):
    def test_a_clean_run_and_staff_only_alerts_are_not_problems(self):
        self.assertEqual(alert.judge_run(0, completed()), {})
        staff = completed("completed_with_alerts", list(alert.STAFF_ALERTS) + ["memberno_conflict", "memberno_exists_outside_window"])
        self.assertEqual(alert.judge_run(3, staff), {})
        self.assertEqual(alert.judge_run(0, completed(counts={"shopify_customer_created": 2}, create_enabled=True)), {})

    def test_run_outcomes(self):
        self.assertEqual(alert.judge_run(None, None), {"sync_timed_out": None})
        self.assertEqual((LOGIN_REJECTED, SQL_FAILED, BRIDGE_CRASHED),
                         ("bridge_read_failed:autocount_login_rejected", "bridge_read_failed:autocount_sql_connection_failed",
                          "bridge_read_failed:output_empty:xe0434352:l0"))
        for code in (LOGIN_REJECTED, SQL_FAILED, BRIDGE_CRASHED, "run_not_sealed:unchained_page_capture", "x" * 80):
            self.assertEqual(alert.judge_run(2, {"status": "refused", "code": code}), {"sync_refused": code})
        for answer in (None, {"status": "refused"}, {"status": "refused", "code": "Not A Code"}, {"status": "ok", "code": "x"},
                       {"status": "refused", "code": "x" * 81}, {"status": "refused", "code": "a/b"}):
            self.assertEqual(alert.judge_run(2, answer), {"sync_refused": alert.UNREADABLE_REFUSAL}, answer)
        self.assertEqual(alert.judge_run(1, None), {"sync_crashed": 1})
        self.assertEqual(alert.judge_run(-1073741510, None), {"sync_crashed": -1073741510})
        self.assertEqual(alert.judge_run(2 ** 40, None), {"sync_crashed": -1})
        for code in (0, 3):
            self.assertEqual(alert.judge_run(code, None), {"sync_no_answer": None})
            self.assertEqual(alert.judge_run(code, {"status": "refused", "code": "x"}), {"sync_no_answer": None})

    def test_alerts_that_need_fixing(self):
        cases = [
            (["possible_duplicate_member"], {"possible_duplicate_member": None}),
            (["member_type_unknown", "waiting_for_staff"], {"member_type_unknown": None}),
        ]
        for alerts, expected in cases:
            self.assertEqual(alert.judge_run(3, completed("completed_with_alerts", alerts)), expected, alerts)

    def test_every_other_alert_is_emailed_default_deny(self):
        for code in NAMED_UNEXPECTED + ("a_code_added_later",):
            answer = completed("completed_with_alerts", [code, "waiting_for_staff", "memberno_conflict"])
            self.assertEqual(alert.judge_run(3, answer), {"alert_unexpected": [code]}, code)
        mixed = completed("completed_with_alerts", ["possible_duplicate_member", "ac2_member_hold_stuck", "changelog_row_unparsed",
                                                    "ac2_member_hold_stuck", "Bad Code", 7, "create_rate_capped"])
        self.assertEqual(alert.judge_run(3, mixed), {"possible_duplicate_member": None, "alert_unexpected": [
            "ac2_member_hold_stuck", "changelog_row_unparsed", alert.UNREADABLE_ALERT]})
        for code in NAMED_UNEXPECTED:
            self.assertFalse(alert.is_staff_or_own(code), code)

    def test_shopify_writes(self):
        self.assertEqual(alert.judge_run(0, completed(counts={"shopify_customer_created": 1})), {"shopify_write": None})
        self.assertEqual(alert.judge_run(0, completed(counts={"shopify_create_uncertain": 1}, create_enabled=True)),
                         {"shopify_write": None})
        self.assertEqual(alert.judge_run(0, completed(counts={"shopify_customer_created": True})), {})
        bad = completed(counts={"shopify_customer_created": 1})
        bad["shopify_create_enabled"] = "true"
        self.assertEqual(alert.judge_run(0, bad), {"shopify_write": None})

    def test_digest(self):
        self.assertEqual(alert.judge_digest(digest()), {})
        self.assertEqual(alert.judge_digest(digest(2, 3)), {"runs_unfinished": 2, "uncertain_writes": 3})
        for bad in (None, [], {"status": "refused", "code": "x"}, {"runs": {"unfinished": 1}}):
            self.assertEqual(alert.judge_digest(bad), {"digest_failed": None}, bad)

    def test_the_task_limit_still_ends_after_the_child_digest_and_post(self):
        self.assertLess(alert.RUN_TIMEOUT_SECONDS + alert.DIGEST_TIMEOUT_SECONDS + alert.SEND_TIMEOUT_MAX, 600)


class RunTests(WrapperTestCase):
    def test_clean_run_passes_output_through_and_sends_nothing(self):
        runner = FakeRunner()
        code, status, out, err, poster = self.go(runner)
        self.assertEqual(code, 0)
        self.assertEqual(status, {"member_sync_error_alert": "none", "http_status": None, "codes": []})
        self.assertEqual(out, runner.run_text)
        self.assertTrue(err.startswith("child stderr " + CANARY + "\n"))
        self.assertEqual(poster.posts, [])
        self.assertEqual(self.secrets, [])
        (run_argv, run_timeout), (digest_argv, digest_timeout), (missed_argv, missed_timeout) = runner.calls
        self.assertEqual(run_argv[0], sys.executable)
        self.assertEqual(Path(run_argv[1]), ROOT / "directlocal" / "xb_member_sync.py")
        self.assertEqual(run_argv[2:], ["run", "--config", str(self.config), "--direction", "both"])
        self.assertEqual(digest_argv[2:], ["digest", "--config", str(self.config), "--hours", "1"])
        self.assertEqual(missed_argv[2:], ["missed-matches", "--config", str(self.config)])  # #268 row 23: read-only
        self.assertEqual((run_timeout, digest_timeout, missed_timeout),
                         (alert.RUN_TIMEOUT_SECONDS, alert.DIGEST_TIMEOUT_SECONDS, alert.MISSED_TIMEOUT_SECONDS))
        self.assertFalse((self.out_dir / alert.STATE_NAME).exists())
        self.assertFalse((self.out_dir / alert.MISSED_STATE_NAME).exists())  # no open case: nothing written

    def test_staff_alerts_keep_exit_3_and_send_nothing(self):
        runner = FakeRunner(3, completed("completed_with_alerts", ["waiting_for_staff"]))
        code, status, *_rest, poster = self.go(runner)
        self.assertEqual((code, status["member_sync_error_alert"], poster.posts), (3, "none", []))

    def sitting(self, phase="calls"):
        """A live import sitting (#268 row 55) in this process: its own lock and its record."""

        (self.state_root / sitting.SITTING_FILE).write_text(json.dumps(
            {"schema": sitting.SITTING_SCHEMA, "sitting_id": "sitting-" + "0" * 32, "phase": phase}), encoding="utf-8")
        return xb_directlocal._OwnerLock(self.state_root / sitting.SITTING_LOCK_FILE)

    def test_a_run_held_by_a_live_import_sitting_sends_nothing(self):
        lock = self.sitting()
        try:
            code, status, _out, err, poster = self.go(FakeRunner(2, run_text=refused(sitting.LOCK_BUSY)))
        finally:
            lock.release()
        self.assertEqual((code, status["codes"], poster.posts), (2, [], []))  # the exit code is the sync's own, as before
        self.assertIn('{"member_sync_held": "import_sitting"}', err)

    def test_a_locked_ledger_without_a_live_sitting_is_still_sent(self):
        self.sitting().release()  # the record a crash leaves; nothing is held
        for name in ("left behind", "no record", "waiting"):
            with self.subTest(name=name):
                lock = self.sitting("waiting") if name == "waiting" else None
                if name == "no record":
                    (self.state_root / sitting.SITTING_FILE).unlink()
                (self.out_dir / alert.STATE_NAME).unlink(missing_ok=True)
                _code, status, _out, _err, poster = self.go(FakeRunner(2, run_text=refused(sitting.LOCK_BUSY)))
                if lock is not None:
                    lock.release()
                self.assertEqual((status["codes"], len(poster.posts)), (["sync_refused"], 1))

    def test_a_sitting_check_that_fails_itself_is_still_sent(self):
        # #268 row 62: the lock is held, but the sitting's record cannot be used. When in doubt, the email goes out.
        lock = self.sitting()
        (self.state_root / sitting.SITTING_FILE).write_text(json.dumps({"schema": sitting.SITTING_SCHEMA, "sitting_id": "sitting-" + "0" * 32}), encoding="utf-8")
        try:
            with self.assertRaises(KeyError):
                sitting.sitting_status(self.state_root)
            _code, status, _out, _err, poster = self.go(FakeRunner(2, run_text=refused(sitting.LOCK_BUSY)))
        finally:
            lock.release()
        self.assertEqual((status["codes"], len(poster.posts)), (["sync_refused"], 1))

    def test_another_problem_during_a_sitting_is_still_sent(self):
        lock = self.sitting()
        try:
            _code, status, _out, _err, poster = self.go(FakeRunner(2, run_text=refused("sync_config_unreadable")))
        finally:
            lock.release()
        self.assertEqual((status["codes"], len(poster.posts)), (["sync_refused"], 1))

    def test_a_refusal_is_sent_once_per_day_and_again_the_next_day(self):
        runner = FakeRunner(2, run_text=json.dumps({"code": "autocount_login_failed", "status": "refused"}) + "\n")
        code, status, _out, _err, poster = self.go(runner)
        self.assertEqual(code, 2)
        self.assertEqual(runner.commands(), ["run"])  # no digest after a refused run
        self.assertEqual(status, {"member_sync_error_alert": "sent", "http_status": 200, "codes": ["sync_refused"]})
        (post,) = poster.posts
        self.assertEqual(post["url"], URL)
        self.assertEqual(post["timeout"], 10)
        self.assertEqual(post["headers"], {"Content-Type": "application/json", "User-Agent": alert.USER_AGENT,
                                           "X-Fake-Alert-Token": SECRET})
        self.assertEqual(post["body"], {
            "schema": alert.EVENT_SCHEMA, "event": alert.EVENT_NAME, "run_day_local": "2026-12-07", "run_time_local": "09:05",
            "codes": ["sync_refused"], "refusal_code": "autocount_login_failed", "exit_code": None,
            "runs_unfinished": None, "uncertain_writes": None, "unexpected_alerts": None})
        self.assertEqual(self.secrets, ["XB member sync alert fake"])
        state = json.loads((self.out_dir / alert.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual((state["day"], state["sent"]), ("2026-12-07", ["sync_refused:autocount_login_failed"]))

        code, status, *_rest, poster = self.go(runner, now=DAY1_LATER)
        self.assertEqual((code, status["member_sync_error_alert"], poster.posts), (2, "already_sent_today", []))

        other = FakeRunner(2, run_text=json.dumps({"code": "sync_config_unreadable", "status": "refused"}) + "\n")
        _code, status, *_rest, poster = self.go(other, now=DAY1_LATER)
        self.assertEqual(status["member_sync_error_alert"], "sent")  # another refusal code is another problem
        self.assertEqual(poster.posts[0]["body"]["refusal_code"], "sync_config_unreadable")

        _code, status, *_rest, poster = self.go(runner, now=DAY2)
        self.assertEqual((status["member_sync_error_alert"], len(poster.posts)), ("sent", 1))

    def test_two_different_autocount_refusals_the_same_day_are_both_sent(self):
        _code, status, *_rest, poster = self.go(FakeRunner(2, run_text=refused(LOGIN_REJECTED)))
        self.assertEqual((status["member_sync_error_alert"], poster.posts[0]["body"]["refusal_code"]), ("sent", LOGIN_REJECTED))
        code, status, *_rest, poster = self.go(FakeRunner(2, run_text=refused(SQL_FAILED)), now=DAY1_LATER)
        self.assertEqual((code, status["member_sync_error_alert"]), (2, "sent"))
        self.assertEqual(poster.posts[0]["body"]["refusal_code"], SQL_FAILED)
        _code, status, *_rest, poster = self.go(FakeRunner(2, run_text=refused(LOGIN_REJECTED)), now=DAY1_LATER)
        self.assertEqual((status["member_sync_error_alert"], poster.posts), ("already_sent_today", []))
        state = json.loads((self.out_dir / alert.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(state["sent"], sorted(["sync_refused:" + LOGIN_REJECTED, "sync_refused:" + SQL_FAILED]))
        self.assertEqual(state["last"], {"at": "2026-12-07T23:50", "status": "already_sent_today", "http_status": None,
                                         "codes": ["sync_refused"]})

    def test_unexpected_alerts_are_sent_once_per_code_per_day_five_at_a_time(self):
        many = ["zz_new_%d" % i for i in range(7)]
        runner = FakeRunner(3, completed("completed_with_alerts", ["ac2_member_hold_stuck"] + many + ["waiting_for_staff"]))
        _code, status, *_rest, poster = self.go(runner)
        (post,) = poster.posts
        self.assertEqual((status["codes"], post["body"]["codes"]), (["alert_unexpected"], ["alert_unexpected"]))
        self.assertEqual(post["body"]["unexpected_alerts"], ["ac2_member_hold_stuck"] + many[:4])
        _code, status, *_rest, poster = self.go(runner, now=DAY1_LATER)  # the rest go out at the next run
        self.assertEqual(poster.posts[0]["body"]["unexpected_alerts"], many[4:])
        _code, status, *_rest, poster = self.go(runner, now=DAY1_LATER)
        self.assertEqual((status["member_sync_error_alert"], poster.posts), ("already_sent_today", []))
        later = FakeRunner(3, completed("completed_with_alerts", ["ac2_member_hold_stuck", "changelog_id_reset_detected"]))
        _code, status, *_rest, poster = self.go(later, now=DAY1_LATER)
        self.assertEqual(poster.posts[0]["body"]["unexpected_alerts"], ["changelog_id_reset_detected"])

    def test_only_new_problems_are_sent_the_same_day(self):
        self.go(FakeRunner(digest_answer=digest(unfinished=1)))
        runner = FakeRunner(3, completed("completed_with_alerts", ["possible_duplicate_member"]), digest_answer=digest(1, 2))
        _code, status, *_rest, poster = self.go(runner, now=DAY1_LATER)
        self.assertEqual(status["codes"], ["runs_unfinished", "uncertain_writes", "possible_duplicate_member"])
        (post,) = poster.posts
        self.assertEqual(post["body"]["codes"], ["uncertain_writes", "possible_duplicate_member"])
        self.assertEqual((post["body"]["runs_unfinished"], post["body"]["uncertain_writes"]), (None, 2))

    def test_a_run_stopped_at_the_timeout_returns_1_and_is_sent(self):
        runner = FakeRunner()
        runner.run_code = None
        code, status, *_rest, poster = self.go(runner)
        self.assertEqual(alert.EXIT_STOPPED, 1)  # the runbook: the task's last result is then 1
        self.assertEqual(code, 1)
        self.assertEqual(runner.commands(), ["run"])
        self.assertEqual(poster.posts[0]["body"]["codes"], ["sync_timed_out"])
        self.assertEqual(status["member_sync_error_alert"], "sent")

    def test_a_crash_keeps_its_exit_code(self):
        code, _status, *_rest, poster = self.go(FakeRunner(1, run_text="Traceback " + CANARY + "\n"))
        self.assertEqual(code, 1)
        self.assertEqual((poster.posts[0]["body"]["codes"], poster.posts[0]["body"]["exit_code"]), (["sync_crashed"], 1))

    def test_a_child_that_cannot_start_is_a_crash(self):
        def runner(argv, timeout):
            raise OSError("cannot start")

        code, status, *_rest, poster = self.go(runner)
        self.assertEqual(code, -1)
        self.assertEqual((status["codes"], poster.posts[0]["body"]["exit_code"]), (["sync_crashed"], -1))

    def test_a_failed_digest_is_a_problem(self):
        for runner in (FakeRunner(digest_code=2, digest_answer={"status": "refused", "code": "x"}),
                       FakeRunner(digest_answer={"status": "refused", "code": "x"})):
            self.tearDown_state()
            code, status, *_rest = self.go(runner)
            self.assertEqual((code, status["codes"]), (0, ["digest_failed"]))

    def tearDown_state(self):
        (self.out_dir / alert.STATE_NAME).unlink(missing_ok=True)

    def test_the_event_carries_no_member_data(self):
        runner = FakeRunner(3, completed("completed_with_alerts", ["possible_duplicate_member", "member_type_unknown"],
                                         counts={"shopify_create_uncertain": 1}), digest_answer=digest(1, 1))
        *_rest, poster = self.go(runner)
        (post,) = poster.posts
        self.assertEqual(sorted(post["body"]), sorted(alert.EVENT_KEYS))
        sent = json.dumps(post["body"])
        for leak in (CANARY, "refs", str(self.config), self.tmp.name):
            self.assertNotIn(leak, sent)
        state = (self.out_dir / alert.STATE_NAME).read_text(encoding="utf-8")
        for leak in (CANARY, SECRET):
            self.assertNotIn(leak, state)

    def test_send_failures_never_change_the_exit_and_are_retried_next_run(self):
        runner = FakeRunner(2, run_text=json.dumps({"code": "x", "status": "refused"}) + "\n")
        for answer, expected in ((400, ("send_failed", 400)), (500, ("send_failed", 500)), (502, ("send_failed", 502)),
                                 (201, ("send_failed", 201)), (OSError("no answer"), ("send_failed", None)),
                                 (True, ("send_failed", None))):
            code, status, *_rest, poster = self.go(runner, poster=FakePoster(answer))
            self.assertEqual((code, status["member_sync_error_alert"], status["http_status"]), (2,) + expected)
            self.assertEqual(len(poster.posts), 1)
        state = json.loads((self.out_dir / alert.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual((state["sent"], state["last"]["status"]), ([], "send_failed"))
        _code, status, *_rest = self.go(runner)
        self.assertEqual(status["member_sync_error_alert"], "sent")

    def test_a_missing_secret_sends_nothing(self):
        def no_secret(target):
            raise RuntimeError("no credential")

        runner = FakeRunner(2, run_text=json.dumps({"code": "x", "status": "refused"}) + "\n")
        code, status, *_rest, poster = self.go(runner, cred_reader=no_secret)
        self.assertEqual((code, status["member_sync_error_alert"], poster.posts), (2, "secret_unavailable", []))
        state = json.loads((self.out_dir / alert.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual((state["sent"], state["last"]["status"], state["last"]["codes"]), ([], "secret_unavailable", ["sync_refused"]))

    def test_settings_problems_never_stop_the_sync(self):
        runner = FakeRunner(2, run_text=json.dumps({"code": "x", "status": "refused"}) + "\n")
        settings = self.config.parent / alert.SETTINGS_NAME
        cases = []
        settings.unlink()
        cases.append(("settings_missing", None))
        cases.append(("settings_refused", "{not json"))
        cases.append(("settings_refused", json.dumps({"schema": alert.SETTINGS_SCHEMA})))
        for expected, text in cases:
            if text is not None:
                settings.write_text(text, encoding="utf-8")
            code, status, *_rest, poster = self.go(runner)
            self.assertEqual((code, status["member_sync_error_alert"], poster.posts), (2, expected, []), expected)
            self.assertFalse((self.out_dir / alert.STATE_NAME).exists())  # no folder known yet: stderr only
        self.write_settings(enabled=False)
        code, status, *_rest, poster = self.go(runner)
        self.assertEqual((code, status["member_sync_error_alert"], poster.posts, self.secrets), (2, "disabled", [], []))
        state = json.loads((self.out_dir / alert.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual((state["sent"], state["last"]["status"]), ([], "disabled"))
        self.write_settings(enabled=True, webhook_url="https://n8n.example.com/webhook/REPLACE_WITH_PATH")
        self.assertEqual(self.go(runner)[1]["member_sync_error_alert"], "settings_refused")

    def test_the_output_folder_must_exist_outside_the_sync_state(self):
        runner = FakeRunner(2, run_text=json.dumps({"code": "x", "status": "refused"}) + "\n")
        (self.state_root / "inner").mkdir()
        for folder in (self.state_root, self.state_root / "inner", self.out_dir / "missing"):
            settings = self.write_settings()
            settings["output_dir"] = str(folder)
            (self.config.parent / alert.SETTINGS_NAME).write_text(json.dumps(settings), encoding="utf-8")
            code, status, *_rest, poster = self.go(runner)
            self.assertEqual((code, status["member_sync_error_alert"], poster.posts), (2, "output_dir_invalid", []), folder)

    def test_a_state_folder_that_cannot_be_written(self):
        (self.out_dir / alert.STATE_NAME).mkdir()
        runner = FakeRunner(2, run_text=json.dumps({"code": "x", "status": "refused"}) + "\n")
        code, status, *_rest = self.go(runner)
        self.assertEqual((code, status["member_sync_error_alert"], status["http_status"]), (2, "state_write_failed", 200))

    def test_an_alert_bug_is_contained(self):
        runner = FakeRunner(2, run_text=json.dumps({"code": "x", "status": "refused"}) + "\n")

        def broken(*args, **kwargs):
            raise ValueError("bug")

        original = alert.build_event
        alert.build_event = broken
        self.addCleanup(setattr, alert, "build_event", original)
        code, status, *_rest, poster = self.go(runner)
        self.assertEqual((code, status["member_sync_error_alert"], poster.posts), (2, "internal_error", []))
        state = json.loads((self.out_dir / alert.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual((state["sent"], state["last"]["status"]), ([], "internal_error"))

    def test_the_status_line_uses_closed_values(self):
        self.assertEqual(len(set(alert.ALERT_STATUSES)), len(alert.ALERT_STATUSES))
        _code, status, _out, err, _poster = self.go(FakeRunner(digest_answer=digest(1)))
        self.assertIn(status["member_sync_error_alert"], alert.ALERT_STATUSES)
        self.assertEqual(err.splitlines()[-1], json.dumps(status, sort_keys=True, separators=(",", ":")))


class SettingsTests(WrapperTestCase):
    def test_check_settings_command(self):
        out = io.StringIO()
        original, sys.stdout = sys.stdout, out
        try:
            self.assertEqual(alert.main(["check-settings", "--config", str(self.config)]), 0)
            self.write_settings(timeout_seconds=60)
            self.assertEqual(alert.main(["check-settings", "--config", str(self.config)]), 2)
        finally:
            sys.stdout = original
        first, second = (json.loads(line) for line in out.getvalue().splitlines())
        self.assertEqual(first, {"status": "ok", "send_enabled": True})
        self.assertEqual(second, {"status": "refused", "code": "settings_send_timeout_invalid"})

    def test_settings_are_closed(self):
        good = self.write_settings()
        alert.parse_settings(good)
        bad_send = [
            {"enabled": "yes"}, {"webhook_url": "http://n8n.example.com/webhook/x"},
            {"webhook_url": "https://n8n.example.com/api/v1/x"}, {"auth_header_name": "Authorization"},
            {"secret_credential_target": ""}, {"timeout_seconds": 4}, {"timeout_seconds": True},
        ]
        for change in bad_send:
            value = json.loads(json.dumps(good))
            value["send"].update(change)
            with self.assertRaises(alert.AlertError, msg=change):
                alert.parse_settings(value)
        for change in ({"output_dir": "relative"}, {"output_dir": str(self.out_dir) + "/../x"}, {"extra": 1},
                       {"schema": "other"}):
            with self.assertRaises(alert.AlertError, msg=change):
                alert.parse_settings({**good, **change})

    def test_example_settings_parse_and_send_nothing(self):
        example = json.loads((ROOT / "config" / "member_sync_error_alert.example.json").read_text(encoding="utf-8"))
        self.assertIs(alert.parse_settings(example)["send"]["enabled"], False)
        self.assertIn("REPLACE_WITH_", example["send"]["webhook_url"])


class EndToEndTests(WrapperTestCase):
    """The real xb_member_sync.py as the child, on configs it refuses before any login."""

    def run_real(self, config_text):
        if config_text is None:
            self.config.unlink()
        else:
            self.config.write_text(config_text, encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        poster = FakePoster()
        code = alert.run(str(self.config), "both", now=lambda: DAY1, cred_reader=self.cred_reader, poster=poster,
                         stdout=out, stderr=err)
        return code, out.getvalue(), json.loads(err.getvalue().splitlines()[-1]), poster

    def test_a_refused_config_is_passed_through_and_alerted(self):
        for text, refusal in ((None, "sync_config_unreadable"), ('{"schema":"nope"}', "sync_config_keys_invalid")):
            self.tearDown_state()
            code, out, status, poster = self.run_real(text)
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(out.splitlines()[-1]), {"code": refusal, "status": "refused"})
            self.assertEqual(status, {"member_sync_error_alert": "sent", "http_status": 200, "codes": ["sync_refused"]})
            self.assertEqual(poster.posts[0]["body"]["refusal_code"], refusal)

    def tearDown_state(self):
        (self.out_dir / alert.STATE_NAME).unlink(missing_ok=True)

    def test_the_wrapper_runs_as_a_script(self):
        import subprocess

        self.config.write_text('{"schema":"nope"}', encoding="utf-8")
        self.write_settings(enabled=False)
        done = subprocess.run([sys.executable, str(ROOT / "directlocal" / "xb_member_sync_alert.py"), "run", "--config",
                               str(self.config), "--direction", "both"], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(json.loads(done.stdout.splitlines()[-1]), {"code": "sync_config_keys_invalid", "status": "refused"})
        self.assertEqual(json.loads(done.stderr.splitlines()[-1]),
                         {"member_sync_error_alert": "disabled", "http_status": None, "codes": ["sync_refused"]})


TUE = datetime(2026, 12, 8, 10, 0, tzinfo=SGT)
TUE_LATER = datetime(2026, 12, 8, 22, 0, tzinfo=SGT)
WED = datetime(2026, 12, 9, 10, 0, tzinfo=SGT)
MON = datetime(2026, 12, 14, 8, 5, tzinfo=SGT)
MON_LATER = datetime(2026, 12, 14, 16, 0, tzinfo=SGT)


class MissedMatchTests(WrapperTestCase):
    """#268 row 23 (owner INT-AUT268-008, 22 Dec 2026): open missed matches go to the owner through
    the same webhook, once on the day each is found and again every Monday until linked or
    dismissed. No open case, no email. The error alert route is unchanged beside it."""

    def missed_posts(self, poster):
        return [post["body"] for post in poster.posts if post["body"]["schema"] == alert.MISSED_EVENT_SCHEMA]

    def missed_status(self, err):
        return json.loads(err.splitlines()[-2])

    def test_a_new_case_is_sent_once_and_reminded_on_monday_until_it_closes(self):
        runner = FakeRunner(3, completed("completed_with_alerts", ["memberno_exists_outside_window"]), missed_answer=missed(case(1)))
        code, status, _out, err, poster = self.go(runner, now=TUE)
        self.assertEqual((code, status["codes"]), (3, []))  # no error email: the case goes the missed-match route
        (body,) = self.missed_posts(poster)
        self.assertEqual(body, {"schema": alert.MISSED_EVENT_SCHEMA, "event": alert.MISSED_EVENT_NAME, "kind": "new",
                                "run_day_local": "2026-12-08", "run_time_local": "10:00", "open_count": 1, "more": 0, "cases": [case(1)]})
        self.assertEqual(poster.posts[0]["headers"]["X-Fake-Alert-Token"], SECRET)
        self.assertEqual(self.missed_status(err), {"member_sync_missed_match": "sent", "http_status": 200, "open_cases": 1})
        for when in (TUE_LATER, WED):  # sent once: the same day and the next days stay quiet
            _c, _s, _o, err, poster = self.go(runner, now=when)
            self.assertEqual((poster.posts, self.missed_status(err)["member_sync_missed_match"]), ([], "none"))
        runner.missed_answer = missed(case(1), case(2))
        _c, _s, _o, _e, poster = self.go(runner, now=WED)
        self.assertEqual([c["case_ref"] for b in self.missed_posts(poster) for c in b["cases"]], [case(2)["case_ref"]])  # only the new one
        _c, _s, _o, _e, poster = self.go(runner, now=MON)
        (body,) = self.missed_posts(poster)
        self.assertEqual((body["kind"], [c["case_ref"] for c in body["cases"]]), ("monday", [case(1)["case_ref"], case(2)["case_ref"]]))
        _c, _s, _o, _e, poster = self.go(runner, now=MON_LATER)
        self.assertEqual(poster.posts, [])  # one reminder per Monday
        runner.missed_answer = missed(case(2))  # case 1 linked or dismissed
        self.go(runner, now=MON_LATER)
        state = json.loads((self.out_dir / alert.MISSED_STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual((state["announced"], state["monday"]), ([case(2)["case_ref"]], "2026-12-14"))
        runner.missed_answer = missed()
        _c, _s, _o, err, poster = self.go(runner, now=datetime(2026, 12, 21, 8, 5, tzinfo=SGT))  # a Monday with no open case
        self.assertEqual((poster.posts, self.missed_status(err)["member_sync_missed_match"]), ([], "none"))

    def test_no_open_case_no_email_and_no_state(self):
        _c, _s, _o, err, poster = self.go(FakeRunner(), now=MON)
        self.assertEqual((poster.posts, self.missed_status(err)), ([], {"member_sync_missed_match": "none", "http_status": None, "open_cases": 0}))
        self.assertFalse((self.out_dir / alert.MISSED_STATE_NAME).exists())

    def test_ten_cases_per_email_the_rest_at_the_next_run(self):
        runner = FakeRunner(missed_answer=missed(*[case(n) for n in range(1, 13)]))
        _c, _s, _o, _e, poster = self.go(runner, now=TUE)
        (body,) = self.missed_posts(poster)
        self.assertEqual((len(body["cases"]), body["more"], body["open_count"]), (10, 2, 12))
        _c, _s, _o, _e, poster = self.go(runner, now=TUE_LATER)
        (body,) = self.missed_posts(poster)
        self.assertEqual(([c["case_ref"] for c in body["cases"]], body["more"]), ([case(11)["case_ref"], case(12)["case_ref"]], 0))

    def test_a_failed_send_is_tried_again_and_off_sends_nothing(self):
        runner = FakeRunner(missed_answer=missed(case(1)))
        for answer in (500, 400, OSError("network")):
            _c, _s, _o, err, poster = self.go(runner, poster=FakePoster(answer), now=TUE)
            self.assertEqual(self.missed_status(err)["member_sync_missed_match"], "send_failed")
        _c, _s, _o, err, _p = self.go(runner, now=TUE, cred_reader=lambda target: (_ for _ in ()).throw(OSError("no secret")))
        self.assertEqual(self.missed_status(err)["member_sync_missed_match"], "secret_unavailable")
        self.write_settings(enabled=False)
        _c, _s, _o, err, poster = self.go(runner, now=TUE)
        self.assertEqual((poster.posts, self.missed_status(err)["member_sync_missed_match"]), ([], "disabled"))
        self.write_settings()
        _c, _s, _o, _e, poster = self.go(runner, now=TUE)
        self.assertEqual(len(self.missed_posts(poster)), 1)

    def test_a_list_that_does_not_answer_or_fit_is_an_error_alert(self):
        leaky = dict(case(1), name="Alpha Tester")
        full_number = dict(case(1), member_no_masked="65" + "8000" + "0001")  # a whole (fake) number, never masked
        gid = dict(case(1), case_ref="gid://shopify/Customer/700001")
        for code, answer in ((2, {"status": "refused", "code": "sync_ledger_missing"}), (0, {"status": "ok"}), (0, missed(leaky)),
                             (0, missed(full_number)), (0, missed(gid)), (0, missed(case(1), case(1))), (0, missed(case(1), open_count=0)),
                             (0, missed(dict(case(1), code="memberno_and_created_time_match"))), (0, missed(dict(case(1), names_match="yes")))):
            with self.subTest(answer=answer):
                tmp_state = self.out_dir / alert.STATE_NAME
                tmp_state.unlink(missing_ok=True)
                _c, status, _o, err, poster = self.go(FakeRunner(missed_code=code, missed_answer=answer), now=TUE)
                self.assertEqual(status["codes"], ["missed_matches_failed"])
                self.assertEqual([p["body"]["schema"] for p in poster.posts], [alert.EVENT_SCHEMA])
                self.assertNotIn("Alpha", json.dumps(poster.posts))

    def test_not_read_after_a_run_that_did_not_complete_or_without_time(self):
        for runner in (FakeRunner(2, run_text=json.dumps({"status": "refused", "code": "x"}) + "\n"), FakeRunner(None)):
            _c, _s, _o, err, _p = self.go(runner, now=TUE)
            self.assertNotIn("missed-matches", runner.commands())
            self.assertEqual(self.missed_status(err)["member_sync_missed_match"], "skipped_not_completed")
        ticks = iter([0.0, 516.0])  # started, then after the digest: no room for the read and two POSTs
        runner = FakeRunner(missed_answer=missed(case(1)))
        _c, _s, _o, err, poster = self.go(runner, now=TUE, clock=lambda: next(ticks))
        self.assertEqual((runner.commands(), poster.posts), (["run", "digest"], []))
        self.assertEqual(self.missed_status(err)["member_sync_missed_match"], "skipped_no_time")
        ticks = iter([0.0, 515.0])
        _c, _s, _o, _e, poster = self.go(runner, now=TUE, clock=lambda: next(ticks))
        self.assertEqual(len(self.missed_posts(poster)), 1)

    def test_the_task_limit_holds_with_the_read_and_both_posts(self):
        latest_digest_end = alert.RUN_TIMEOUT_SECONDS + alert.DIGEST_TIMEOUT_SECONDS
        self.assertLess(alert.RUN_TIMEOUT_SECONDS + alert.DIGEST_TIMEOUT_SECONDS + alert.SEND_TIMEOUT_MAX, 600)  # no read: as before
        budget = alert.TASK_LIMIT_SECONDS - alert.TASK_MARGIN_SECONDS - alert.MISSED_TIMEOUT_SECONDS - 2 * alert.SEND_TIMEOUT_MAX
        self.assertLess(budget, latest_digest_end)  # a slow run skips the read rather than run past the limit
        self.assertGreater(budget, 0)

    def test_both_routes_in_one_run_and_no_member_data_beyond_the_case(self):
        runner = FakeRunner(3, completed("completed_with_alerts", ["possible_duplicate_member", "created_time_missing"]),
                            missed_answer=missed(case(1, code="created_time_missing", member_created_day=None, names_match=False)))
        _c, status, _o, _e, poster = self.go(runner, now=TUE)
        self.assertEqual(status["codes"], ["possible_duplicate_member"])  # created_time_missing is not an unexpected alert any more
        self.assertEqual([p["body"]["schema"] for p in poster.posts], [alert.EVENT_SCHEMA, alert.MISSED_EVENT_SCHEMA])
        text = json.dumps(poster.posts[1]["body"])
        self.assertNotIn(CANARY, text)
        self.assertEqual(set(poster.posts[1]["body"]["cases"][0]), set(alert.MISSED_CASE_KEYS))

    def test_the_wrapper_takes_every_case_code_the_sync_keeps(self):
        self.assertEqual(alert.MISSED_CODES, member_sync.MISSED_MATCH_CODES)
        near = case(1, code="memberno_one_slip_away")
        _c, status, _o, err, poster = self.go(FakeRunner(missed_answer=missed(near)), now=TUE)
        self.assertEqual((status["codes"], self.missed_status(err)["member_sync_missed_match"]), ([], "sent"))
        self.assertEqual([c["code"] for b in self.missed_posts(poster) for c in b["cases"]], ["memberno_one_slip_away"])

    def test_each_sign_up_without_a_member_is_emailed_also_a_second_one_that_day_after_a_failed_post_and_on_monday(self):  # row 83
        first, second = (case(n, code="sign_up_without_member") for n in (1, 2))
        runner = FakeRunner(missed_answer=missed(first))
        self.go(runner, poster=FakePoster(500), now=TUE)
        sent = []
        for cases in ((first,), (first, second), (first, second)):
            runner.missed_answer = missed(*cases)
            _c, status, _o, _e, poster = self.go(runner, now=TUE)
            self.assertEqual(status["codes"], [])
            sent += [[c["case_ref"] for c in body["cases"]] for body in self.missed_posts(poster)]
        self.assertEqual(sent, [[first["case_ref"]], [second["case_ref"]]])
        _c, _s, _o, _e, poster = self.go(runner, now=MON_LATER)
        (body,) = self.missed_posts(poster)
        self.assertEqual((body["kind"], len(body["cases"])), ("monday", 2))

    def test_a_deleted_member_is_emailed_once_and_never_on_a_monday_again(self):  # row 151
        gone, pair = dict(case(1, code="linked_member_deleted", member_created_day=None, names_match=False), signed_up_day=None), case(2)
        runner = FakeRunner(missed_answer=missed(gone))
        _c, _s, _o, _e, poster = self.go(runner, poster=FakePoster(500), now=TUE)
        self.assertEqual(len(self.missed_posts(poster)), 1)
        sent = []
        for now, cases in ((TUE, (gone,)), (TUE, (gone, pair)), (MON_LATER, (gone, pair)), (MON_LATER, (gone, pair))):
            runner.missed_answer = missed(*cases)
            _c, status, _o, _e, poster = self.go(runner, now=now)
            self.assertEqual(status["codes"], [])
            sent += [(body["kind"], body["open_count"], [c["case_ref"] for c in body["cases"]]) for body in self.missed_posts(poster)]
        self.assertEqual(sent, [("new", 1, [gone["case_ref"]]), ("new", 1, [pair["case_ref"]]), ("monday", 1, [pair["case_ref"]])])

    def test_a_member_deleted_on_a_monday_goes_with_the_reminder_or_alone(self):  # row 151
        gone, pair = case(1, code="linked_member_deleted"), case(2)
        for cases, kind in (((gone,), "new"), ((pair, gone), "monday")):
            with self.subTest(kind):
                (self.out_dir / alert.MISSED_STATE_NAME).unlink(missing_ok=True)
                runner = FakeRunner(missed_answer=missed(*cases))
                _c, _s, _o, _e, poster = self.go(runner, now=MON_LATER)
                (body,) = self.missed_posts(poster)
                self.assertEqual((body["kind"], body["open_count"], [c["case_ref"] for c in body["cases"]]), (kind, len(cases), [c["case_ref"] for c in cases]))
                _c, _s, _o, _e, poster = self.go(runner, now=MON_LATER)
                self.assertEqual(self.missed_posts(poster), [])

    def test_the_questions_of_the_matching_rule_are_taken_and_masked(self):  # row 82
        for code in member_match.QUESTION_CODES:
            with self.subTest(code=code):
                (self.out_dir / alert.MISSED_STATE_NAME).unlink(missing_ok=True)
                question = case(1, code=code)
                _c, status, _o, err, poster = self.go(FakeRunner(missed_answer=missed(question)), now=TUE)
                self.assertEqual((status["codes"], self.missed_status(err)["member_sync_missed_match"]), ([], "sent"))
                self.assertEqual([c for b in self.missed_posts(poster) for c in b["cases"]], [question])
        full_number = "65" + "8000" + "0001"
        for bad in (dict(case(1, code="match_other_mobile"), member_no_masked=full_number), dict(case(1, code="match_other_mobile"), customer_masked=full_number),
                    case(1, code="match_something_else"), case(1, code="pair_already_answered"), case(1, code="side_already_linked")):
            with self.subTest(bad=bad):
                (self.out_dir / alert.STATE_NAME).unlink(missing_ok=True)
                _c, status, _o, _e, poster = self.go(FakeRunner(missed_answer=missed(bad)), now=TUE)
                self.assertEqual((status["codes"], self.missed_posts(poster)), (["missed_matches_failed"], []))
                self.assertNotIn(full_number, json.dumps(poster.posts))

    def test_every_question_the_rule_gives_passes_the_list_the_wrapper_and_the_workflows_mask(self):
        """The real chain for odd member numbers: the rule, the question file, ``missed-matches``, the wrapper."""

        code = json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]
        code = next(node for node in code if node["name"] == "Validate Alert Event")["parameters"]["jsCode"]
        self.assertIn("/" + alert.MASKED_RE["member_no_masked"].pattern + "/.test(c.member_no_masked)", code)
        eight = ms.local(7)
        masks = {eight + " W": "*******07W", eight + "-1": "*******071", eight + "/2": "*******072", eight + " (W)": "*********07W", eight + " \u592b": "*******007",
                 " " + ms.sg(7): "********007", "+" + ms.sg(7): "********007", ms.sg(7) + "1234": "***********234", ms.em(7): None, "A long name typed as a number": "*****************ber",
                 "XB-2024-00123": "**********123", "A1": "***", "ABC": "***", "\u592b": "***"}
        customer = member_sync.match_customer(ms.customer(7, first="Alpha", last="Tester", phone="+" + ms.sg(7), email=ms.em(7)))
        folder = Path(tempfile.mkdtemp())
        ledger = member_sync.SyncLedger(folder, clock=lambda: ms.T0, check_custody=False)
        try:
            ledger.init_meta(autocount_book=ms.TEST_BOOK, store_gid=ms.STORE, shop_domain=ms.DOMAIN)
            for number in masks:
                member = member_sync.Ac2Member(number, "ALPHA OTHER", ms.sg(7), None, member_type="MEMBER", is_active="T")
                (answer,) = member_match.decide([customer], [member_sync.match_member(member)])
                self.assertIsNotNone(answer.question, ascii(number))
                ledger.record_missed_match(customer.key, number, answer.question, signed_up=ms.T0, member_created=ms.T0, names_match=True)
            report = member_sync.missed_matches_report(folder, ms.make_config())
            refs = {number: ledger.ref("m", member_sync.member_no_key(number)) for number in masks}
        finally:
            ledger.close()
            shutil.rmtree(folder, ignore_errors=True)
        shown = {item["member_ref"]: item["member_no_masked"] for item in report["open"]}
        for number, mask in masks.items():
            with self.subTest(number=ascii(number)):
                found = shown[refs[number]]
                self.assertRegex(found, alert.MASKED_RE["member_no_masked"])
                self.assertEqual(found, mask or "*" * min(len(number) - 3, 17) + number[-3:])
        judged = alert.judge_missed_matches(json.loads(json.dumps(report)))
        self.assertEqual((len(judged["cases"]), judged["refused"]), (len(masks), 0))

    def test_one_bad_case_never_holds_back_the_others(self):
        full_number = "65" + "8000" + "0001"
        for bad in (dict(case(2), member_no_masked=full_number), case(2, code="match_something_else"), dict(case(2), name="Alpha Tester"), "text"):
            with self.subTest(bad=bad):
                for name in (alert.MISSED_STATE_NAME, alert.STATE_NAME):
                    (self.out_dir / name).unlink(missing_ok=True)
                _c, status, _o, err, poster = self.go(FakeRunner(missed_answer=missed(case(1), bad, case(3, code="match_near_mobile"))), now=TUE)
                (body,) = self.missed_posts(poster)
                self.assertEqual(([c["case_ref"] for c in body["cases"]], body["open_count"]), ([case(1)["case_ref"], case(3)["case_ref"]], 3))
                self.assertEqual((status["codes"], self.missed_status(err)["member_sync_missed_match"]), (["missed_matches_failed"], "sent"))  # and it is said
                self.assertNotIn(full_number, json.dumps(poster.posts))
                self.assertNotIn("Alpha", json.dumps(poster.posts))

    def test_a_near_case_replaced_by_the_right_number_is_sent_again_once(self):
        near, right = case(2, code="memberno_one_slip_away"), case(1)  # a near number has a case ref of its own
        for when, later in ((TUE, TUE_LATER), (MON, MON_LATER)):  # announced as new, and in a Monday reminder
            with self.subTest(when=when):
                (self.out_dir / alert.MISSED_STATE_NAME).unlink(missing_ok=True)
                runner = FakeRunner(missed_answer=missed(near))
                sent = []
                for answer in (near, near, right, right):
                    runner.missed_answer = missed(answer)
                    _c, _s, _o, _e, poster = self.go(runner, now=when if not sent else later)
                    sent.append([c["code"] for b in self.missed_posts(poster) for c in b["cases"]])
                self.assertEqual(sent, [["memberno_one_slip_away"], [], ["memberno_exists_outside_window"], []])

    def test_a_case_found_while_an_email_is_unanswered_goes_in_an_email_of_its_own(self):  # row 74
        """The real sender: a repeat of the same key within 60 minutes is answered 200 and not mailed."""

        for first, later in ((TUE, TUE_LATER), (MON, MON_LATER)):
            with self.subTest(first=first):
                (self.out_dir / alert.MISSED_STATE_NAME).unlink(missing_ok=True)
                mailed, keys = [], set()

                def sender(event):
                    key = event["run_day_local"] if event["kind"] == "monday" else event["cases"][0]["case_ref"]
                    if key not in keys:
                        keys.add(key)
                        mailed.extend(c["case_ref"] for c in event["cases"])

                runner = FakeRunner(missed_answer=missed(case(1)))
                _c, _s, _o, err, poster = self.go(runner, poster=FakePoster(OSError("no answer")), now=first)
                self.assertEqual(self.missed_status(err)["member_sync_missed_match"], "send_failed")
                for body in self.missed_posts(poster):
                    sender(body)
                runner.missed_answer = missed(case(1), case(2))
                for _ in range(3):
                    _c, _s, _o, _e, poster = self.go(runner, now=later)
                    for body in self.missed_posts(poster):
                        sender(body)
                self.assertEqual(mailed, [case(1)["case_ref"], case(2)["case_ref"]])

    def test_an_answered_email_leaves_nothing_for_a_later_one_to_repeat(self):  # row 74
        def cases_sent(answer, now, poster=None):
            _c, _s, _o, _e, poster = self.go(FakeRunner(missed_answer=missed(*answer)), poster=poster, now=now)
            return [[c["case_ref"] for c in body["cases"]] for body in self.missed_posts(poster)]

        one, two, three = (case(n) for n in (1, 2, 3))
        refs = [item["case_ref"] for item in (one, two, three)]
        cases_sent([one], TUE, FakePoster(OSError("no answer")))
        self.assertEqual(cases_sent([one], TUE), [refs[:1]])  # the retry is answered
        self.assertEqual(cases_sent([two], TUE), [refs[1:2]])  # case 1 was linked
        self.assertEqual(cases_sent([one, two, three], TUE_LATER), [[refs[0], refs[2]]])  # and undone: one email, not two

    def test_a_missed_match_bug_never_changes_the_exit(self):
        runner = FakeRunner(3, completed("completed_with_alerts", ["memberno_conflict"]), missed_answer=missed(case(1)))
        original = alert.build_missed_event
        alert.build_missed_event = lambda *a, **k: 1 / 0
        try:
            code, _s, _o, err, _p = self.go(runner, now=TUE)
        finally:
            alert.build_missed_event = original
        self.assertEqual((code, self.missed_status(err)["member_sync_missed_match"]), (3, "internal_error"))


if __name__ == "__main__":
    unittest.main()
