"""The member sync run with an errors-only alert (directlocal/xb_member_sync_alert.py; #155, owner 6 Dec 2026).

Offline: no AutoCount, Shopify, n8n, Credential Manager or network. The sync child and the POST are
fakes except in the end-to-end tests, which run the real xb_member_sync.py on a config it refuses.
Every value here is synthetic.
"""

import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "directlocal") not in sys.path:
    sys.path.insert(0, str(ROOT / "directlocal"))

import xb_directlocal  # noqa: E402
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
NAMED_UNEXPECTED = ("changelog_id_reset_detected", "changelog_row_unparsed", "member_linked_to_other_customer",
                    "shopify_customer_linked_to_other_member", "ac2_member_hold_stuck", "created_time_missing")


def refused(code):
    return json.dumps({"code": code, "status": "refused"}) + "\n"


def completed(status="completed", alerts=(), counts=None, create_enabled=False):
    return {"schema": "xb.directlocal.member_sync.summary.v1", "status": status, "direction": "both", "alerts": list(alerts),
            "shopify_create_enabled": create_enabled, "counts": counts or {}, "refs": {"x": [CANARY]}}


def digest(unfinished=0, uncertain=0):
    return {"status": "ok", "runs": {"completed": 4, "unfinished": unfinished}, "open": {"uncertain_writes": uncertain},
            "alert_refs": {"x": [CANARY]}}


class FakeRunner:
    """Answers the run and the digest children; records every argv."""

    def __init__(self, run_code=0, run_answer=None, run_text=None, digest_code=0, digest_answer=None):
        self.calls = []
        self.run_code, self.digest_code = run_code, digest_code
        self.run_text = run_text if run_text is not None else (
            "progress " + CANARY + "\n" + json.dumps(run_answer if run_answer is not None else completed()) + "\n")
        self.digest_answer = digest_answer if digest_answer is not None else digest()

    def __call__(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        if argv[2] == "run":
            return self.run_code, self.run_text, "child stderr " + CANARY + "\n"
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

    def go(self, runner, poster=None, now=DAY1, cred_reader=None):
        out, err = io.StringIO(), io.StringIO()
        poster = poster if poster is not None else FakePoster()
        code = alert.run(str(self.config), "both", now=lambda: now, runner=runner, cred_reader=cred_reader or self.cred_reader,
                         poster=poster, stdout=out, stderr=err)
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
        mixed = completed("completed_with_alerts", ["possible_duplicate_member", "created_time_missing", "changelog_row_unparsed",
                                                    "created_time_missing", "Bad Code", 7, "create_rate_capped"])
        self.assertEqual(alert.judge_run(3, mixed), {"possible_duplicate_member": None, "alert_unexpected": [
            "changelog_row_unparsed", "created_time_missing", alert.UNREADABLE_ALERT]})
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
        (run_argv, run_timeout), (digest_argv, digest_timeout) = runner.calls
        self.assertEqual(run_argv[0], sys.executable)
        self.assertEqual(Path(run_argv[1]), ROOT / "directlocal" / "xb_member_sync.py")
        self.assertEqual(run_argv[2:], ["run", "--config", str(self.config), "--direction", "both"])
        self.assertEqual(digest_argv[2:], ["digest", "--config", str(self.config), "--hours", "1"])
        self.assertEqual((run_timeout, digest_timeout), (alert.RUN_TIMEOUT_SECONDS, alert.DIGEST_TIMEOUT_SECONDS))
        self.assertFalse((self.out_dir / alert.STATE_NAME).exists())

    def test_staff_alerts_keep_exit_3_and_send_nothing(self):
        runner = FakeRunner(3, completed("completed_with_alerts", ["waiting_for_staff"]))
        code, status, *_rest, poster = self.go(runner)
        self.assertEqual((code, status["member_sync_error_alert"], poster.posts), (3, "none", []))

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
        runner = FakeRunner(3, completed("completed_with_alerts", ["created_time_missing"] + many + ["waiting_for_staff"]))
        _code, status, *_rest, poster = self.go(runner)
        (post,) = poster.posts
        self.assertEqual((status["codes"], post["body"]["codes"]), (["alert_unexpected"], ["alert_unexpected"]))
        self.assertEqual(post["body"]["unexpected_alerts"], ["created_time_missing"] + many[:4])
        _code, status, *_rest, poster = self.go(runner, now=DAY1_LATER)  # the rest go out at the next run
        self.assertEqual(poster.posts[0]["body"]["unexpected_alerts"], many[4:])
        _code, status, *_rest, poster = self.go(runner, now=DAY1_LATER)
        self.assertEqual((status["member_sync_error_alert"], poster.posts), ("already_sent_today", []))
        later = FakeRunner(3, completed("completed_with_alerts", ["created_time_missing", "changelog_id_reset_detected"]))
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


if __name__ == "__main__":
    unittest.main()
