"""#268 slice E: the member removals status wrapper (directlocal/xb_member_removals_status.py).

The wrapper runs the removals tool's ``scheduled`` command as a child, then the read-only
``digest --hours 24`` and ``check-config``, and writes a codes-only ``last_run_status.json`` into the
status folder for the daily health check. These tests prove: the child's argv, output and exit
code are passed through; a stop at the time limit, a child that cannot start and a crash are
reported; every status-file case keeps closed keys and codes only; a status-file failure never
changes the exit code; the file is written in place through the exporters' Drive-safe writer (a
verified temp, then the same bytes into the existing file, never a rename: Drive for desktop keeps
a renamed-over file as a numbered copy in the My Drive root); and the shared fixture is exactly
what the writer produces. The real removals CLI answers in ``RealEngineTests`` (in process, against the
removals tests' fake book) and ``RealSubprocessTests`` (real child processes).

No AutoCount, Shopify, network or scheduled task. Fake data only (fake 9-digit numbers).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

import autocount_stock_balance_hourly as stock  # noqa: E402  (the exporters' Drive-safe writer)
import xb_member_benefits as mb  # noqa: E402
import xb_member_removals as mr  # noqa: E402
import xb_member_removals_status as ws  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import test_member_removals as tmr  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "member_removals_status.fake.fixture"
WRAPPER = ROOT / "directlocal" / "xb_member_removals_status.py"
ENGINE = ROOT / "directlocal" / "xb_member_removals.py"
FINISHED = datetime(2026, 12, 21, 1, 40, 31, tzinfo=timezone.utc)  # 09:40:31 Singapore
CONFIG = "C:\\example\\member_removals.json"
FAKE_NO = "900000017"  # a fake 9-digit MemberNo

# What a status file's keys and strings may never hold: paths, MemberNos (any 4+ digit run), masks, keyed refs.
FORBIDDEN_RE = re.compile(r"[0-9]{4}|\*{3}|\b[rom]-[0-9a-f]{20}\b|[\\/]")


def status_strings(status: dict) -> list[str]:
    """Every key and string value of a status file except finished_at (numbers are counts)."""
    found = []

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                found.append(key)
                walk(item)
        elif isinstance(value, str):
            found.append(value)

    walk({k: v for k, v in status.items() if k != "finished_at"})
    return found


def scheduled_answer(*, alerts=(), stopped=None, refs=()) -> str:
    """One result line as xb_member_removals.py scheduled prints it."""
    return json.dumps({"status": "ok", "command": "scheduled", "run_id": "run-" + "a" * 32, "saves": 0, "counts": {"would_expire": 0},
                       "alerts": list(alerts), "refs": list(refs), "stopped": stopped, "run_day": "2026-12-21"},
                      sort_keys=True, separators=(",", ":")) + "\n"


def digest_answer(*, alerts=None, refs=(), completed=24, unfinished=0, window=None, uncertain=0, held=0) -> str:
    return json.dumps({"schema": mr.DIGEST_SCHEMA, "status": "ok", "autocount_book": "AED_TESTINGAPI", "hours": 24, "rule_settings_match": True,
                       "runs": {"completed": completed, "unfinished": unfinished}, "counts": {}, "alerts": alerts or {}, "alert_refs": list(refs),
                       "window": window or {"expired": 0, "revoked": 0, "restored": 0},
                       "open": {"uncertain_writes": uncertain, "held_writes": held, "undo_list": 0}}, sort_keys=True) + "\n"


def check_config_answer(*, expire=False, revoke=False) -> str:
    return json.dumps({"status": "ok", "autocount_book": "AED_TESTINGAPI", "expire_write_enabled": expire, "revoke_write_enabled": revoke,
                       "restore_enabled": False}, sort_keys=True) + "\n"


def refused(code: str) -> str:
    return json.dumps({"status": "refused", "code": code}, sort_keys=True) + "\n"


class FakeRunner:
    """Answers each child by its command (argv[2]); records every argv and timeout."""

    def __init__(self, scheduled=(0, scheduled_answer(), ""), digest=(0, digest_answer(), ""), check=(0, check_config_answer(), "")):
        self.answers = {"scheduled": scheduled, "digest": digest, "check-config": check}
        self.calls: list[tuple[list[str], int]] = []

    def __call__(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        answer = self.answers[argv[2]]
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-removals-status-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.status_dir = self.temp / "drive" / "member_removals_status"
        self.status_dir.mkdir(parents=True)
        self.state_root = self.temp / "state"
        self.state_root.mkdir()
        self.config = self.temp / "member_removals.json"
        self.config.write_text(json.dumps({"schema": mr.CONFIG_SCHEMA, "state_root": str(self.state_root)}), encoding="utf-8")

    def wrap(self, runner, *, apply=False, status_dir=None, folder_factory=ws.StatusFolder):
        out, err = io.StringIO(), io.StringIO()
        run = ws.RemovalsStatusRun(runner=runner, clock=lambda: FINISHED, folder_factory=folder_factory, stdout=out, stderr=err,
                                   python="python-under-test")
        code = run.run(str(self.config), apply=apply, status_dir=str(status_dir or self.status_dir))
        return code, out.getvalue(), err.getvalue()

    def status(self) -> dict:
        return json.loads((self.status_dir / ws.STATUS_NAME).read_text(encoding="utf-8"))

    def status_line(self, err: str) -> str:
        return json.loads(err.strip().splitlines()[-1])["member_removals_status"]

    def assert_private(self, status: dict) -> None:
        self.assertEqual(list(status), list(ws.STATUS_KEYS))
        ws.check_status(status)
        found = [text for text in status_strings(status) if FORBIDDEN_RE.search(text)]
        self.assertEqual(found, [], status)
        self.assertNotIn(FAKE_NO, json.dumps(status))


class ChildTests(Base):
    def test_child_argv_is_scheduled_with_the_same_config_then_the_read_only_answers(self):
        runner = FakeRunner()
        self.wrap(runner)
        self.wrap(runner, apply=True)
        config = str(self.config)
        engine = str(ws.ENGINE_SCRIPT)
        self.assertEqual(ws.ENGINE_SCRIPT, ENGINE.resolve())
        self.assertEqual([call for call, _ in runner.calls], [
            ["python-under-test", engine, "scheduled", "--config", config],
            ["python-under-test", engine, "digest", "--config", config, "--hours", "24"],
            ["python-under-test", engine, "check-config", "--config", config],
            ["python-under-test", engine, "scheduled", "--config", config, "--apply"],
            ["python-under-test", engine, "digest", "--config", config, "--hours", "24"],
            ["python-under-test", engine, "check-config", "--config", config],
        ])
        self.assertEqual([timeout for _, timeout in runner.calls[:3]], [520, 30, 20])
        self.assertLess(ws.RUN_TIMEOUT_SECONDS + ws.DIGEST_TIMEOUT_SECONDS + ws.CHECK_TIMEOUT_SECONDS, 600)  # the task's PT10M

    def test_default_python_is_this_interpreter(self):
        self.assertEqual(ws.RemovalsStatusRun().engine_argv("scheduled", "c.json")[0], sys.executable)

    def test_output_and_exit_code_are_passed_through(self):
        for code in (0, 3, 2, 7):
            with self.subTest(code=code):
                text = scheduled_answer() if code in (0, 3) else refused("removals_write_disabled")
                exit_code, out, err = self.wrap(FakeRunner(scheduled=(code, "first line\n" + text, "child stderr\n")))
                self.assertEqual(exit_code, code)
                self.assertEqual(out, "first line\n" + text)
                self.assertTrue(err.startswith("child stderr\n"))
                self.assertEqual(self.status_line(err), "written")
                self.assertEqual(self.status()["exit"], code)

    def test_read_only_answers_are_not_shown(self):
        _, out, err = self.wrap(FakeRunner(digest=(0, digest_answer(), "digest stderr"), check=(0, check_config_answer(), "check stderr")))
        self.assertNotIn("rule_settings_match", out)
        self.assertNotIn("autocount_book", out)
        self.assertNotIn("digest stderr", err)
        self.assertNotIn("check stderr", err)

    def test_a_stop_at_the_limit_exits_1_and_is_reported(self):
        exit_code, out, _ = self.wrap(FakeRunner(scheduled=(None, "partial\n", "")))
        status = self.status()
        self.assertEqual((exit_code, out), (1, "partial\n"))
        self.assertEqual((status["result"], status["exit"], status["refusal_code"]), ("stopped_at_limit", 1, None))
        self.assert_private(status)

    def test_a_child_that_cannot_start_exits_1_and_is_reported(self):
        for error in (FileNotFoundError("no python"), PermissionError("denied"), subprocess.SubprocessError("odd"), ValueError("bad")):
            with self.subTest(error=type(error).__name__):
                exit_code, out, _ = self.wrap(FakeRunner(scheduled=error, digest=error, check=error))
                status = self.status()
                self.assertEqual((exit_code, out), (1, ""))
                self.assertEqual((status["result"], status["digest_ok"], status["expire_write_enabled"]), ("not_started", False, None))
                self.assert_private(status)

    def test_run_child_stops_a_long_child(self):
        started = time.monotonic()
        code, out, _ = ws.run_child([sys.executable, "-c", "import sys, time; print('started', flush=True); time.sleep(30)"], 2)
        self.assertIsNone(code)
        self.assertIn("started", out)
        self.assertLess(time.monotonic() - started, 20)

    def test_run_child_passes_exit_code_and_output(self):
        code, out, err = ws.run_child([sys.executable, "-c", "import sys; print('{\"status\": \"ok\"}'); sys.stderr.write('e'); sys.exit(3)"], 30)
        self.assertEqual((code, out.strip(), err), (3, '{"status": "ok"}', "e"))

    def test_run_child_raises_when_the_child_cannot_start(self):
        with self.assertRaises(OSError):
            ws.run_child([str(self.temp / "no-such-python.exe"), "x"], 5)


class StatusCaseTests(Base):
    def test_clean_run(self):
        exit_code, _, _ = self.wrap(FakeRunner())
        status = self.status()
        self.assertEqual(exit_code, 0)
        self.assertEqual(status, json.loads(FIXTURE.read_text(encoding="utf-8")))
        self.assert_private(status)

    def test_alerts_count_new_cases_per_member_or_per_run(self):
        refs = [{"ref": "r-" + "1" * 20, "code": "expiry_unreadable", "member_no_masked": "******017"},
                {"ref": "m-" + "2" * 20, "code": "expiry_unreadable", "member_no_masked": "******018"},
                {"ref": "o-" + "3" * 20, "code": "revoke_needs_person", "member_no_masked": "******019"}]
        digest = digest_answer(alerts={"expiry_unreadable": 1, "revoke_needs_person": 1, "member_reads_capped": 3, "removal_surge": 1},
                               refs=refs, completed=23, unfinished=1, window={"expired": 2, "revoked": 1, "restored": 0}, uncertain=1, held=2)
        run_refs = [{"ref": "m-" + "2" * 20, "code": "expiry_unreadable", "member_no_masked": "******018"}]
        exit_code, out, _ = self.wrap(FakeRunner(scheduled=(3, scheduled_answer(alerts=["expiry_unreadable"], refs=run_refs), ""), digest=(0, digest, "")),
                                      apply=True)
        status = self.status()
        self.assertEqual(exit_code, 3)
        self.assertIn("******018", out)  # the tool's own output is passed through unchanged...
        self.assert_private(status)  # ...but never reaches the status file
        self.assertEqual((status["mode"], status["result"]), ("apply", "completed_with_alerts"))
        self.assertEqual(status["runs_24h"], {"completed": 23, "unfinished": 1})
        self.assertEqual(status["removals_24h"], {"expired": 2, "revoked": 1, "restored": 0})
        self.assertEqual(status["open"], {"uncertain": 1, "held": 2})
        alerts = status["alerts_24h"]
        self.assertEqual((alerts["expiry_unreadable"], alerts["revoke_needs_person"], alerts["member_reads_capped"], alerts["removal_surge"]),
                         (2, 1, 3, 1))
        self.assertEqual(sum(alerts.values()), 7)

    def test_unknown_alert_codes_are_counted_as_unknown(self):
        digest = digest_answer(alerts={"bridge_read_failed": 1, "a_new_code": 2, "123456789": 1, "write_uncertain": 1})
        self.wrap(FakeRunner(digest=(0, digest, "")))
        status = self.status()
        self.assertEqual((status["alerts_24h"]["unknown"], status["alerts_24h"]["write_uncertain"]), (4, 1))
        self.assertNotIn("a_new_code", json.dumps(status))
        self.assert_private(status)

    def test_refused_run_keeps_its_code(self):
        for answer, code in ((refused("removal_uncertain_unresolved"), "removal_uncertain_unresolved"),
                             (refused("bridge_read_failed:autocount_login_rejected"), "bridge_read_failed:autocount_login_rejected"),
                             ("no json at all\n", "unreadable_refusal"),
                             (refused("member_" + FAKE_NO), "unreadable_refusal"),
                             (refused("C:\\private\\path"), "unreadable_refusal"),
                             (json.dumps({"status": "ok"}) + "\n", "unreadable_refusal")):
            with self.subTest(code=code, answer=answer):
                exit_code, _, _ = self.wrap(FakeRunner(scheduled=(2, answer, "")))
                status = self.status()
                self.assertEqual((exit_code, status["result"], status["exit"], status["refusal_code"]), (2, "refused", 2, code))
                self.assert_private(status)

    def test_crash_and_no_answer(self):
        for code, text, result in ((1, "Traceback (most recent call last):\n", "crashed"), (-9, "", "crashed"), (7, scheduled_answer(), "crashed"),
                                   (0, "", "no_answer"), (3, refused("x"), "no_answer"), (0, "{not json\n", "no_answer")):
            with self.subTest(code=code, result=result):
                exit_code, _, _ = self.wrap(FakeRunner(scheduled=(code, text, "")))
                status = self.status()
                self.assertEqual((exit_code, status["result"], status["exit"]), (code, result, code))
                self.assert_private(status)

    def test_run_stopped_code_is_kept_when_closed(self):
        for stopped, expected in (("stop_file_present", "stop_file_present"), ("writer_busy", "writer_busy"),
                                  ("uncertain:writer_timeout_exit_unconfirmed", "uncertain:writer_timeout_exit_unconfirmed"),
                                  ("held:" + FAKE_NO, "unreadable_stop"), ("Some Text", "unreadable_stop")):
            with self.subTest(stopped=stopped):
                self.wrap(FakeRunner(scheduled=(0, scheduled_answer(stopped=stopped), "")))
                status = self.status()
                self.assertEqual(status["run_stopped"], expected)
                self.assert_private(status)

    def test_digest_refused_or_silent_gives_digest_ok_false(self):
        for digest in ((2, refused("removals_ledger_not_initialised"), ""), (0, "", ""), (None, "", ""), subprocess.TimeoutExpired("x", 1),
                       (0, json.dumps({"status": "refused"}) + "\n", "")):
            with self.subTest(digest=digest):
                exit_code, _, _ = self.wrap(FakeRunner(digest=digest))
                status = self.status()
                self.assertEqual((exit_code, status["digest_ok"]), (0, False))
                self.assertEqual([status[k] for k in ("runs_24h", "removals_24h", "open", "alerts_24h")], [None] * 4)
                self.assert_private(status)

    def test_switches_from_check_config(self):
        self.wrap(FakeRunner(check=(0, check_config_answer(expire=True), "")), apply=True)
        self.assertEqual((self.status()["expire_write_enabled"], self.status()["revoke_write_enabled"]), (True, False))
        for check in ((2, refused("removals_config_invalid"), ""), (0, json.dumps({"status": "ok", "expire_write_enabled": "yes"}) + "\n", "")):
            with self.subTest(check=check):
                self.wrap(FakeRunner(check=check))
                self.assertIsNone(self.status()["expire_write_enabled"])
                self.assertIsNone(self.status()["revoke_write_enabled"])

    def test_hostile_digest_counts_are_bounded(self):
        digest = json.dumps({"status": "ok", "runs": {"completed": True, "unfinished": -1}, "window": [], "open": {"uncertain_writes": 10 ** 9},
                             "alerts": {"expiry_unreadable": 10 ** 7, "write_held": "2", "unknown_x": 10 ** 6, 5: 1},
                             "alert_refs": [None, {"code": 5}, "x"]}) + "\n"
        self.wrap(FakeRunner(digest=(0, digest, "")))
        status = self.status()
        self.assertEqual(status["runs_24h"], {"completed": 0, "unfinished": 0})
        self.assertEqual(status["open"], {"uncertain": 0, "held": 0})
        self.assertEqual((status["alerts_24h"]["expiry_unreadable"], status["alerts_24h"]["write_held"], status["alerts_24h"]["unknown"]), (0, 0, 10 ** 6))
        self.assert_private(status)


class StatusFolderTests(Base):
    def test_a_status_failure_never_changes_the_exit_code(self):
        missing = self.temp / "missing"
        inside = self.state_root / "health"
        inside.mkdir()
        for folder, line in ((missing, "status_dir_invalid"), (inside, "status_dir_invalid"), (self.state_root, "status_dir_invalid"),
                             (Path("relative-folder"), "status_dir_invalid")):
            with self.subTest(folder=str(folder)):
                exit_code, out, err = self.wrap(FakeRunner(scheduled=(3, scheduled_answer(alerts=["clock_mismatch"]), "")), status_dir=folder)
                self.assertEqual((exit_code, self.status_line(err)), (3, line))
                self.assertIn('"alerts":["clock_mismatch"]', out)
                self.assertFalse((folder / ws.STATUS_NAME).exists())

    def test_write_failure_and_internal_error_keep_the_exit_code(self):
        with mock.patch.object(stock, "overwrite_in_place", side_effect=PermissionError("locked")), mock.patch("time.sleep"):
            exit_code, _, err = self.wrap(FakeRunner(scheduled=(2, refused("clock_mismatch"), "")))
        self.assertEqual((exit_code, self.status_line(err)), (2, "write_failed"))

        def broken(folder, config):
            raise RuntimeError("bug")

        exit_code, _, err = self.wrap(FakeRunner(scheduled=(3, scheduled_answer(alerts=["x"]), "")), folder_factory=broken)
        self.assertEqual((exit_code, self.status_line(err)), (3, "internal_error"))
        with mock.patch.object(ws, "build_status", side_effect=ws.StatusError("status_keys_invalid")):
            exit_code, _, err = self.wrap(FakeRunner())
        self.assertEqual((exit_code, self.status_line(err)), (0, "internal_error"))

    def test_unreadable_config_still_writes_the_status(self):
        self.config.write_text("{not json", encoding="utf-8")
        exit_code, _, err = self.wrap(FakeRunner(scheduled=(2, refused("removals_config_invalid"), "")))
        self.assertEqual((exit_code, self.status_line(err), self.status()["refusal_code"]), (2, "written", "removals_config_invalid"))

    def target(self) -> Path:
        return self.status_dir / ws.STATUS_NAME

    def expected_bytes(self) -> bytes:
        return (json.dumps(self.status(), indent=2) + "\n").encode("ascii")

    def assert_only_the_status_file(self):
        self.assertEqual(sorted(p.name for p in self.status_dir.iterdir()), [ws.STATUS_NAME])

    def test_written_in_place_never_renamed(self):
        """Drive for desktop keeps every file a rename replaces as a numbered copy in the My Drive
        root (#117, 6 Dec 2026): the status file keeps its file identity and nothing is renamed."""
        renames = []

        def record(name):
            def call(src, dst, *args, **kwargs):
                renames.append((name, Path(src).name, Path(dst).name))
                raise AssertionError("rename into the status folder")
            return call

        with mock.patch("os.replace", side_effect=record("replace")), mock.patch("os.rename", side_effect=record("rename")):
            _, _, first = self.wrap(FakeRunner())
            self.assertEqual(renames, [])
            identity = os.stat(self.target()).st_ino
            exit_code, _, second = self.wrap(FakeRunner(scheduled=(3, scheduled_answer(alerts=["clock_mismatch"]), "")))
        self.assertEqual(renames, [])
        self.assertEqual((self.status_line(first), self.status_line(second), exit_code), ("written", "written", 3))
        self.assertEqual(os.stat(self.target()).st_ino, identity)
        self.assertEqual(self.status()["result"], "completed_with_alerts")
        self.assertEqual(self.target().read_bytes(), self.expected_bytes())
        self.assert_only_the_status_file()

    def test_a_target_that_cannot_be_written_keeps_the_old_file_and_removes_the_temp(self):
        self.target().write_bytes(b'{"old": true}\n')
        os.chmod(self.target(), stat.S_IREAD)
        self.addCleanup(os.chmod, self.target(), stat.S_IREAD | stat.S_IWRITE)
        with mock.patch("time.sleep"):  # the writer's retries for a file a sync client holds
            exit_code, _, err = self.wrap(FakeRunner(scheduled=(2, refused("clock_mismatch"), "")))
        self.assertEqual((exit_code, self.status_line(err)), (2, "write_failed"))
        self.assertEqual(self.target().read_bytes(), b'{"old": true}\n')
        self.assert_only_the_status_file()

    def test_a_temp_copy_that_does_not_reread_is_never_written(self):
        self.target().write_bytes(b'{"old": true}\n')

        def bad_copy(path, data):
            stock.write_exclusive(path, data[:-2])

        with mock.patch.object(stock, "copy_bytes_exclusive", side_effect=bad_copy):
            exit_code, _, err = self.wrap(FakeRunner())
        self.assertEqual((exit_code, self.status_line(err)), (0, "write_failed"))
        self.assertEqual(self.target().read_bytes(), b'{"old": true}\n')
        self.assert_only_the_status_file()

    def test_a_target_that_does_not_reread_is_reported_and_the_temp_removed(self):
        def short_write(path, data):
            Path(path).write_bytes(data[:-2])

        with mock.patch.object(stock, "overwrite_in_place", side_effect=short_write):
            exit_code, _, err = self.wrap(FakeRunner(scheduled=(3, scheduled_answer(alerts=["x"]), "")))
        self.assertEqual((exit_code, self.status_line(err)), (3, "write_failed"))
        self.assert_only_the_status_file()

    def test_a_stale_temp_from_a_stopped_run_is_cleared(self):
        stale = self.status_dir / (".%s.%s.tmp" % (ws.STATUS_NAME, ws.TEMP_TAG))
        stale.write_text("left over", encoding="utf-8")
        _, _, err = self.wrap(FakeRunner())
        self.assertEqual(self.status_line(err), "written")
        self.assertEqual(self.target().read_bytes(), self.expected_bytes())
        self.assert_only_the_status_file()

    def test_a_writer_that_cannot_load_never_changes_the_exit_code(self):
        with mock.patch.object(ws, "drive_writer", side_effect=ImportError("writer")):
            exit_code, out, err = self.wrap(FakeRunner(scheduled=(3, scheduled_answer(alerts=["clock_mismatch"]), "")))
        self.assertEqual((exit_code, self.status_line(err)), (3, "internal_error"))
        self.assertIn('"alerts":["clock_mismatch"]', out)
        self.assertFalse(self.target().exists())


class ContractTests(unittest.TestCase):
    def test_fixture_is_the_closed_contract(self):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        ws.check_status(fixture)
        self.assertEqual(list(fixture), list(ws.STATUS_KEYS))
        self.assertEqual(list(fixture["alerts_24h"]), list(ws.ALERTS_KEYS))
        built = ws.build_status(finished=FINISHED, apply=False, run=ws.judge_run(0, json.loads(scheduled_answer())),
                                switches=ws.switches_view(json.loads(check_config_answer())), digest=ws.digest_view(json.loads(digest_answer())))
        self.assertEqual(built, fixture)
        self.assertEqual(FIXTURE.read_text(encoding="ascii"), json.dumps(built, indent=2) + "\n")  # as the writer formats it (any line ending)

    def test_check_status_refuses_shapes_outside_the_contract(self):
        good = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cases = {
            "extra key": dict(good, member_no=FAKE_NO),
            "wrong schema": dict(good, schema="other"),
            "utc time": dict(good, finished_at="2026-12-21T01:40:31+00:00"),
            "mode": dict(good, mode="Apply"),
            "switch": dict(good, expire_write_enabled="false"),
            "result": dict(good, result="ok"),
            "exit 2 not refused": dict(good, exit=2),
            "refused without code": dict(good, result="refused", exit=2),
            "refusal code on a clean run": dict(good, refusal_code="x"),
            "digits in a code": dict(good, result="refused", exit=2, refusal_code="member_" + FAKE_NO),
            "stopped on a refusal": dict(good, result="refused", exit=2, refusal_code="x", run_stopped="writer_busy"),
            "digest block when not ok": dict(good, digest_ok=False),
            "missing alert key": dict(good, alerts_24h={k: 0 for k in ws.ALERT_CODES}),
            "bool count": dict(good, open={"uncertain": True, "held": 0}),
            "negative count": dict(good, runs_24h={"completed": -1, "unfinished": 0}),
        }
        for name, status in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(ws.StatusError):
                    ws.check_status(status)

    def test_alert_codes_are_the_removals_tools_own(self):
        """Every alert literal a scheduled run can raise is in the closed list, and every listed
        code is raised somewhere in the tool (no dead entries)."""
        source = ENGINE.read_text(encoding="utf-8")
        raised = set(re.findall(r'_review\([^\n]*?, "([a-z0-9_]+)", summary', source))
        raised |= set(re.findall(r'summary\.alert\("([a-z0-9_]+)"', source))
        raised |= {f"{family}_{state}" for family in ("write", "restore") for state in ("uncertain", "held")
                   if f'summary.alert(f"{family}_{{outcome.state.lower()}}"' in source}
        raised.add("clock_mismatch")  # raised as _ClockMismatch, reported by summary.alert(exc.code)
        self.assertIn('super().__init__("clock_mismatch")', source)
        self.assertEqual(raised - set(ws.ALERT_CODES), set())
        self.assertEqual(set(ws.ALERT_CODES) - raised, set())
        self.assertEqual(len(ws.ALERT_CODES), len(set(ws.ALERT_CODES)))
        self.assertNotIn(ws.UNKNOWN_ALERT, ws.ALERT_CODES)

    def test_status_side_imports_nothing_from_the_removals_tool(self):
        source = WRAPPER.read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^\s*(import|from)\s+xb_")
        self.assertNotIn("shell=True", source)
        self.assertTrue(source.isascii())

    def test_cli_needs_the_status_folder_and_offers_scheduled_only(self):
        for argv in (["scheduled", "--config", "c.json"], ["expire", "--config", "c.json", "--status-dir", "d"], []):
            with self.subTest(argv=argv), mock.patch.object(ws.RemovalsStatusRun, "run") as run, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                ws.main(argv)
            self.assertEqual(caught.exception.code, 2)
            run.assert_not_called()
        with mock.patch.object(ws.RemovalsStatusRun, "run", return_value=3) as run:
            self.assertEqual(ws.main(["scheduled", "--config", "c.json", "--status-dir", "d", "--apply"]), 3)
        run.assert_called_once_with("c.json", apply=True, status_dir="d")


class RealEngineTests(tmr.Base):
    """The wrapper against the real removals CLI (``xb_member_removals.main``), in process, with the
    removals tests' fake book and a real member core v2 ledger. The runner hands each argv the
    wrapper builds to the real CLI unchanged, so the CLI's own parser proves the argv."""

    def setUp(self):
        super().setUp()
        self.status_dir = self.temp / "drive"
        self.status_dir.mkdir()

    def write_configs(self, **overrides) -> Path:
        core_path = self.temp / "member_benefits.json"
        core_path.write_text(json.dumps(tmr.core_config_value(self.core_root, self.sync_root)), encoding="utf-8")
        value = json.loads((ROOT / "config" / "member_removals.example.json").read_text(encoding="utf-8"))
        value.update(state_root=str(self.root), member_core_config=str(core_path), **overrides)
        path = self.temp / "member_removals.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def runner(self, argv, timeout):
        self.assertEqual(argv[:2], [sys.executable, str(ws.ENGINE_SCRIPT)])
        links = sync.SyncLinks()
        factory = lambda cfg, led: mr.RemovalsEngine(cfg, led, ac2=self.book, sync_links=lambda: links,  # noqa: E731
                                                     writer_probe=lambda pid, created: "exited")
        out = io.StringIO()
        with tmr.private_root_allowed(self.temp / "elsewhere"), contextlib.redirect_stdout(out):
            code = mr.main(argv[2:], engine_factory=factory, clock=lambda: self.now)
        return code, out.getvalue(), ""

    def wrap(self, config: Path, *, apply: bool):
        out, err = io.StringIO(), io.StringIO()
        code = ws.RemovalsStatusRun(runner=self.runner, clock=lambda: self.now, stdout=out, stderr=err).run(
            str(config), apply=apply, status_dir=str(self.status_dir))
        status = json.loads((self.status_dir / ws.STATUS_NAME).read_text(encoding="utf-8"))
        ws.check_status(status)
        strings = status_strings(status)
        for member_no in self.book.members:
            self.assertNotIn(member_no, json.dumps(status))
            self.assertEqual([s for s in strings if member_no[-3:] in s], [])
        self.assertEqual([s for s in strings if FORBIDDEN_RE.search(s)], [])
        return code, out.getvalue(), status

    def test_apply_run_status_and_once_per_case(self):
        path = self.write_configs(expire_write_enabled=True)
        expired = self.book.add(1)
        self.book.add(2, expiry=None)  # expiry_unreadable: one new case
        with tmr.private_root_allowed(self.temp / "elsewhere"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mr.main(["init", "--config", str(path)], clock=lambda: self.now), 0)
        code, out, status = self.wrap(path, apply=True)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out.strip().splitlines()[-1])["alerts"], ["expiry_unreadable"])
        self.assertEqual(self.book.members[expired]["MemberType"], "GUEST")
        self.assertEqual((status["mode"], status["result"], status["exit"], status["expire_write_enabled"], status["revoke_write_enabled"]),
                         ("apply", "completed_with_alerts", 3, True, False))
        self.assertEqual((status["runs_24h"], status["removals_24h"], status["open"]),
                         ({"completed": 1, "unfinished": 0}, {"expired": 1, "revoked": 0, "restored": 0}, {"uncertain": 0, "held": 0}))
        self.assertEqual({k: v for k, v in status["alerts_24h"].items() if v}, {"expiry_unreadable": 1})
        self.assertEqual(status["finished_at"], "2026-11-24T12:00:00+08:00")

        self.now += timedelta(hours=1)  # the next hourly run: the same case is not raised again
        code, _, status = self.wrap(path, apply=True)
        self.assertEqual((code, status["result"]), (0, "completed"))
        self.assertEqual(status["runs_24h"]["completed"], 2)
        self.assertEqual({k: v for k, v in status["alerts_24h"].items() if v}, {"expiry_unreadable": 1})

        self.now += timedelta(hours=24)  # a day later the case has left the 24-hour window
        code, _, status = self.wrap(path, apply=False)
        self.assertEqual((code, status["mode"], status["removals_24h"]["expired"]), (0, "observe", 0))
        self.assertEqual(sum(status["alerts_24h"].values()), 0)

    def test_refused_write_run_keeps_the_refusal_and_the_digest(self):
        path = self.write_configs()
        self.book.add(1)
        with tmr.private_root_allowed(self.temp / "elsewhere"), contextlib.redirect_stdout(io.StringIO()):
            mr.main(["init", "--config", str(path)], clock=lambda: self.now)
        code, out, status = self.wrap(path, apply=True)
        self.assertEqual((code, json.loads(out)), (2, {"status": "refused", "code": "removals_write_disabled"}))
        self.assertEqual((status["result"], status["refusal_code"], status["digest_ok"], status["expire_write_enabled"]),
                         ("refused", "removals_write_disabled", True, False))


class RealSubprocessTests(unittest.TestCase):
    """The wrapper's own command line with real child processes: the real removals CLI refuses a
    config whose member core config is missing (no state root, ledger or login is reached)."""

    def test_real_children_refused_config(self):
        temp = Path(tempfile.mkdtemp(prefix="xb-removals-status-real-"))
        self.addCleanup(shutil.rmtree, temp, True)
        status_dir = temp / "drive"
        status_dir.mkdir()
        value = json.loads((ROOT / "config" / "member_removals.example.json").read_text(encoding="utf-8"))
        value.update(state_root=str(temp / "state"), member_core_config=str(temp / "missing_member_benefits.json"))
        config = temp / "member_removals.json"
        config.write_text(json.dumps(value), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(WRAPPER), "scheduled", "--config", str(config), "--status-dir", str(status_dir)],
                              capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"status": "refused", "code": "removals_member_core_config_refused"})
        self.assertEqual(json.loads(proc.stderr.strip().splitlines()[-1]), {"member_removals_status": "written"})
        status = json.loads((status_dir / ws.STATUS_NAME).read_text(encoding="utf-8"))
        ws.check_status(status)
        self.assertEqual((status["result"], status["refusal_code"], status["digest_ok"], status["expire_write_enabled"]),
                         ("refused", "removals_member_core_config_refused", False, None))
        self.assertFalse((temp / "state").exists())


if __name__ == "__main__":
    unittest.main()
