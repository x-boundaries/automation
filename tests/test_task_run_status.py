"""#325 row 3: the VM jobs' did-it-run wrapper (directlocal/xb_task_run_status.py).

The wrapper runs a VM job's own tool (member sync, member core, member tags, XT till status) as a child and
writes a codes-only ``last_run_status.json`` into a Drive-synced folder for the daily health check. These tests
prove: each job runs exactly its own tool with the task's arguments; the child's output and exit code are passed
through; a refusal, a crash, a stop at the time limit and a child that cannot start are reported; the file is
written in place through the removals wrapper's Drive-safe writer, with closed codes only; a folder inside any
state root, an unreadable config or a failed write never changes the exit code; and the shared fixture is exactly
what the writer produces. ``RealResultLineTests`` reads the result lines the four real tools print (each
tool's own engine and CLI, through its own test harness; the member sync through its real alert wrapper) and
checks the wrapper records each by that tool's own contract, and that the daily health check reads the file as
intended. ``RealChildTests`` runs the real member tags tool as a child process.

No AutoCount, Shopify, network or scheduled task. Fake data only.
"""

from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import xb_task_run_status as tr  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "task_run_status.fake.fixture"
WRAPPER = ROOT / "directlocal" / "xb_task_run_status.py"
FINISHED = datetime(2026, 12, 21, 1, 11, 42, tzinfo=timezone.utc)  # 09:11:42 Singapore
FORBIDDEN_RE = re.compile(r"[0-9]{4}|[\\/]|@")


# -- The real result lines of the four jobs ------------------------------------------------------------------
# Each is (exit code, stdout, stderr) exactly as the wrapper's child gives them, made by the tool's own engine
# and printer through that tool's own test harness (fake Shopify and AutoCount, fake data). The member sync's
# line goes through the real errors-only alert wrapper, which is the child the member sync task runs.

def _harness(module, name: str):
    """A tool's own test harness class, set up outside a test run (its cleanups run in ``_closing``)."""

    case = getattr(module, name)()
    case.setUp()
    return case


@contextlib.contextmanager
def _closing(case):
    try:
        yield case
    finally:
        case.tearDown()
        case.doCleanups()


def _member_sync_line(scenario: str) -> tuple[int, str, str]:
    import test_member_sync as tms
    import xb_member_sync as sync
    import xb_member_sync_alert as alert

    with _closing(_harness(tms, "ChangeLogCursorTests")) as case:
        direction, overrides = "both", {}
        if scenario == "alerts":  # a ChangeLog row the sync cannot read: counted, skipped, alert raised
            case.initialise()
            case.ac2.changelog += [(1, case.member_xml(57)), (2, "<Member Name=" + chr(34) + "x"), (3, case.member_xml(58))]
            direction, overrides = "ac2_to_shopify", {"shopify_create_enabled": False}
        engine = case.engine(**overrides)
        run_out = io.StringIO()
        with contextlib.redirect_stdout(run_out):
            result = engine.run(direction=direction)
            sync._emit(result)
        run_code = 3 if result["alerts"] else 0  # the sync's own exit rule (xb_member_sync.main, command run)
        digest_out = io.StringIO()
        with contextlib.redirect_stdout(digest_out):
            sync._emit(sync.ledger_digest(case.temp, hours=alert.DIGEST_HOURS, now=case.now, config=engine.config))

        def runner(argv, timeout):
            return (run_code, run_out.getvalue(), "") if argv[2] == "run" else (0, digest_out.getvalue(), "")

        out, err = io.StringIO(), io.StringIO()
        code = alert.run(str(case.temp / "no_settings" / "member_sync.json"), "both", now=lambda: case.now,
                         runner=runner, stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()


def _member_core_line(scenario: str = "clean") -> tuple[int, str, str]:
    import test_member_benefits as tmb

    with _closing(_harness(tmb, "CliTests")) as case:
        case.run_main("init")
        if scenario == "stopped":  # an upgrade is due, and the STOP file is in the state root
            case.guest_with_order(1)
            (case.root / tmb.bm.STOP_FILE).write_text("", encoding="ascii")
        code, _, text = case.run_main("apply" if scenario == "stopped" else "observe")
        return code, text, ""


def _member_tags_line() -> tuple[int, str, str]:
    import test_member_tags as tmt

    with _closing(_harness(tmt, "CliTests")) as case:
        with contextlib.redirect_stdout(io.StringIO()):
            case.run_main("init")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = case.run_main("observe")
        return code, out.getvalue(), ""


def _xt_till_line(scenario: str) -> tuple[int, str, str]:
    import test_xt_till_status as txt
    import xb_xt_till_status as xt

    with _closing(_harness(txt, "CliTests")) as case:
        path = str(case.write_config())
        case.main("init", "--config", path)
        holder = xt.XtLedger(case.root, clock=lambda: case.now) if scenario == "busy" else None
        try:
            code, answer = case.main("observe", "--config", path, factory=case.factory)
        finally:
            if holder is not None:
                holder.close()
        return code, json.dumps(answer, sort_keys=True, separators=(",", ":")) + "\n", ""


@functools.lru_cache(maxsize=None)
def real_runs() -> dict[str, tuple[str, str, tuple[int, str, str]]]:
    """{case: (job, mode, (exit, stdout, stderr))} from the real tools."""

    return {
        "member_sync_clean": ("member_sync", "run", _member_sync_line("clean")),
        "member_sync_alerts": ("member_sync", "run", _member_sync_line("alerts")),
        "member_core_clean": ("member_core", "observe", _member_core_line()),
        "member_core_stopped": ("member_core", "apply", _member_core_line("stopped")),
        "member_tags_clean": ("member_tags", "observe", _member_tags_line()),
        "xt_till_status_clean": ("xt_till_status", "observe", _xt_till_line("clean")),
        "xt_till_status_busy": ("xt_till_status", "observe", _xt_till_line("busy")),
    }


class FakeFolder:
    def __init__(self, folder, config, written, error=None):
        self.written, self.error = written, error

    def last(self):
        return self.written[-1] if self.written else None

    def write(self, status):
        tr.check_status(status)
        if self.error:
            raise self.error
        self.written.append(status)


class WrapperTests(unittest.TestCase):
    def make(self, answer, error=None):
        self.calls, self.written = [], []
        self.out, self.err = io.StringIO(), io.StringIO()

        def runner(argv, timeout):
            self.calls.append((argv, timeout))
            if isinstance(answer, BaseException):
                raise answer
            return answer

        return tr.TaskRunStatus(runner=runner, clock=lambda: FINISHED, stdout=self.out, stderr=self.err,
                                python="C:\\Python\\python.exe",
                                folder_factory=lambda folder, config: FakeFolder(folder, config, self.written, error))

    def status_line(self):
        return json.loads(self.err.getvalue().splitlines()[-1])["task_run_status"]

    def test_each_job_runs_its_own_tool_with_the_task_arguments(self):
        cases = {
            ("member_sync", "run"): ["xb_member_sync_alert.py", "run", "--config", "C:\\cfg.json", "--direction", "both"],
            ("member_core", "apply"): ["xb_member_benefits.py", "apply", "--config", "C:\\cfg.json"],
            ("member_tags", "observe"): ["xb_member_tags.py", "observe", "--config", "C:\\cfg.json"],
            ("xt_till_status", "observe"): ["xb_xt_till_status.py", "observe", "--config", "C:\\cfg.json"],
        }
        for (job, mode), expected in cases.items():
            with self.subTest(job=job):
                wrapper = self.make(real_runs()[job + "_clean"][2])
                self.assertEqual(wrapper.run(job, "C:\\cfg.json", mode=mode, status_dir="C:\\status"), 0)
                (argv, timeout), = self.calls
                self.assertEqual(argv[0], "C:\\Python\\python.exe")
                self.assertEqual(Path(argv[1]), ROOT / "directlocal" / expected[0])
                self.assertEqual(argv[2:], expected[1:])
                self.assertEqual(timeout, tr.JOBS[job].timeout)
                self.assertEqual(self.written[0]["job"], job)
                self.assertEqual(self.written[0]["mode"], mode)

    def test_each_timeout_leaves_room_before_the_task_limit(self):
        limits = {"member_sync": 600, "member_core": 600, "member_tags": 1200, "xt_till_status": 900}
        self.assertEqual({job: j.task_limit for job, j in tr.JOBS.items()}, limits)
        for job, j in tr.JOBS.items():
            self.assertLessEqual(j.timeout, j.task_limit - (15 if job == "member_sync" else 30), job)
        # The member sync's own alert wrapper stops the sync at 520 s, then reads a digest and posts; or it also
        # reads the missed matches and posts twice, only when that ends TASK_MARGIN_SECONDS before the task limit.
        # Row 6: the stop comes at least 15 s after the latest end of both, so it never cuts off a due email.
        import xb_member_sync_alert as alert
        latest_end = max(alert.RUN_TIMEOUT_SECONDS + alert.DIGEST_TIMEOUT_SECONDS + alert.SEND_TIMEOUT_MAX,
                         alert.TASK_LIMIT_SECONDS - alert.TASK_MARGIN_SECONDS)
        self.assertGreaterEqual(tr.JOBS["member_sync"].timeout, latest_end + 15)
        # Each installer's ExecutionTimeLimit is the task limit used here.
        installers = {"member_sync": "install_member_sync_task.ps1", "member_core": "install_member_benefits_task.ps1",
                      "member_tags": "install_member_tags_task.ps1", "xt_till_status": "install_xt_till_status_task.ps1"}
        for job, name in installers.items():
            text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
            minutes = limits[job] // 60
            self.assertRegex(text, r"PT%dM" % minutes, job)

    def test_output_and_exit_pass_through_and_the_result_is_recorded(self):
        cases = [
            ((0, '{"status": "ok"}\n', ""), 0, ("completed", 0, None, None)),
            ((3, '{"status": "ok", "stopped": "writer_busy"}\n', ""), 3, ("completed_with_alerts", 3, None, "writer_busy")),
            ((2, '{"status": "refused", "code": "tags_config_invalid"}\n', ""), 2, ("refused", 2, "tags_config_invalid", None)),
            ((2, "no json\n", ""), 2, ("refused", 2, "unreadable_refusal", None)),
            ((1, "Traceback\n", "boom\n"), 1, ("crashed", 1, None, None)),
            ((0, "no answer\n", ""), 0, ("no_answer", 0, None, None)),
            ((None, "partial\n", ""), 1, ("stopped_at_limit", 1, None, None)),
            (OSError("cannot start"), 1, ("not_started", 1, None, None)),
            # A refusal code that could hold part of a member number is never written as given.
            ((2, '{"status": "refused", "code": "member_90000017"}\n', ""), 2, ("refused", 2, "unreadable_refusal", None)),
        ]
        for answer, code, expected in cases:
            with self.subTest(answer=answer):
                wrapper = self.make(answer)
                self.assertEqual(wrapper.run("member_tags", "C:\\cfg.json", mode="observe", status_dir="C:\\s"), code)
                status = self.written[0]
                self.assertEqual((status["result"], status["exit"], status["refusal_code"], status["run_stopped"]), expected)
                if not isinstance(answer, BaseException):
                    self.assertEqual(self.out.getvalue(), answer[1])
                    self.assertTrue(self.err.getvalue().startswith(answer[2]))
                self.assertEqual(self.status_line(), "written")
                for value in status.values():
                    if isinstance(value, str) and value != status["finished_at"]:
                        self.assertIsNone(FORBIDDEN_RE.search(value), value)

    def test_a_status_failure_never_changes_the_exit_code(self):
        for error, line in ((tr.removals.StatusError("status_dir_invalid"), "status_dir_invalid"),
                            (tr.removals.StatusError("write_failed"), "write_failed"),
                            (tr.removals.StatusError("odd"), "internal_error"),
                            (RuntimeError("bug"), "internal_error")):
            with self.subTest(line=line):
                wrapper = self.make((3, '{"status": "ok"}\n', ""), error=error)
                self.assertEqual(wrapper.run("member_core", "C:\\cfg.json", mode="observe", status_dir="C:\\s"), 3)
                self.assertEqual(self.status_line(), line)

    def test_the_fixture_is_what_the_writer_builds(self):
        code, out, _ = real_runs()["member_tags_clean"][2]
        built = tr.build_status(job="member_tags", finished=FINISHED, mode="observe",
                                run=tr.judge_run(tr.JOBS["member_tags"], code, tr.removals.last_json(out)))
        self.assertEqual(built, json.loads(FIXTURE.read_text(encoding="utf-8")))
        self.assertEqual(list(built), list(tr.STATUS_KEYS))

    def test_the_contract_refuses_anything_else(self):
        good = json.loads(FIXTURE.read_text(encoding="utf-8"))
        bad = [dict(good, job="member_removals"), dict(good, mode="run"), dict(good, job="member_sync"),
               dict(good, result="refused"), dict(good, exit=2), dict(good, refusal_code="x"),
               dict(good, result="crashed", run_stopped="x"), dict(good, finished_at="2026-12-21T09:11:42Z"),
               dict(good, busy_since="2026-12-21T09:11:42+08:00"), {k: good[k] for k in reversed(list(good))}, dict(good, extra=None), dict(good, exit=False)]
        for status in bad:
            with self.subTest(status=status):
                with self.assertRaises(tr.removals.StatusError):
                    tr.check_status(status)

    def test_main_refuses_a_mode_the_job_does_not_take(self):
        for argv in (["member_sync", "--config", "c", "--status-dir", "s", "--mode", "observe"],
                     ["member_tags", "--config", "c", "--status-dir", "s", "--mode", "run"],
                     ["member_removals", "--config", "c", "--status-dir", "s"]):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as caught, mock.patch("sys.stderr", io.StringIO()):
                    tr.main(argv)
                self.assertEqual(caught.exception.code, 2)


class RealResultLineTests(unittest.TestCase):
    """Each job's answer is read by that tool's own output contract (G2 r1 M1, L1 on PR 541): the real lines the
    four tools print, through the wrapper, then through the daily health check's reader for that job."""

    EXPECTED = {
        # The member sync says completed / completed_with_alerts (never "ok"), passed through its alert wrapper.
        "member_sync_clean": ("completed", 0),
        "member_sync_alerts": ("completed_with_alerts", 3),
        "member_core_clean": ("completed", 0),
        # Its STOP file ended the run before the save: exit 0 and no alert, only `stopped` says so (#325 row 13).
        "member_core_stopped": ("completed", 0),
        "member_tags_clean": ("completed", 0),
        "xt_till_status_clean": ("completed", 0),
        # The XT till run found another command holding the ledger: nothing done, exit 0 (#508).
        "xt_till_status_busy": ("busy", 0),
    }

    def test_each_real_result_line_is_recorded_by_its_tool_contract(self):
        import xb_daily_health as health

        self.assertEqual(set(real_runs()), set(self.EXPECTED))
        for case, (job, mode, answer) in real_runs().items():
            with self.subTest(case=case):
                out, err, written = io.StringIO(), io.StringIO(), []
                wrapper = tr.TaskRunStatus(runner=lambda argv, timeout: answer, clock=lambda: FINISHED, stdout=out,
                                           stderr=err, folder_factory=lambda f, c: FakeFolder(f, c, written))
                code = wrapper.run(job, "C:\\cfg.json", mode=mode, status_dir="C:\\s")
                result, exit_code = self.EXPECTED[case]
                self.assertEqual((code, answer[0]), (exit_code, exit_code))  # the tool's exit, passed through
                self.assertEqual(out.getvalue(), answer[1])
                (status,) = written
                self.assertEqual((status["result"], status["exit"], status["refusal_code"]), (result, exit_code, None))
                rules = health.TaskRunRules(job)
                self.assertTrue(rules.valid(status), status)
                stopped = case == "member_core_stopped"
                self.assertEqual(status["run_stopped"], "stop_file_present" if stopped else None)
                # OK (not a refused or failed run), or paused by its STOP file.
                self.assertEqual(rules.reasons(status, FINISHED), (["paused_by_stop_file"] if stopped else [], {}))

    def test_a_job_reads_only_its_own_words(self):
        """Default-deny per tool: another tool's word for a finished run, or a busy answer from a job that never
        says busy (or with another exit code), is no answer."""
        cases = [
            ("member_sync", "run", (0, '{"status": "ok"}\n', "")),
            ("member_sync", "run", (0, '{"status": "busy", "code": "ledger_locked_by_another_owner"}\n', "")),
            ("member_tags", "observe", (0, '{"status": "completed"}\n', "")),
            ("member_core", "observe", (3, '{"status": "completed_with_alerts"}\n', "")),
            ("member_tags", "observe", (0, '{"status": "busy", "code": "ledger_locked_by_another_owner"}\n', "")),
            ("xt_till_status", "observe", (3, '{"status": "busy", "code": "ledger_locked_by_another_owner"}\n', "")),
        ]
        for job, mode, answer in cases:
            with self.subTest(job=job, answer=answer):
                written = []
                wrapper = tr.TaskRunStatus(runner=lambda argv, timeout: answer, clock=lambda: FINISHED,
                                           stdout=io.StringIO(), stderr=io.StringIO(),
                                           folder_factory=lambda f, c: FakeFolder(f, c, written))
                self.assertEqual(wrapper.run(job, "C:\\cfg.json", mode=mode, status_dir="C:\\s"), answer[0])
                self.assertEqual(written[0]["result"], "no_answer")

    def test_busy_is_only_an_xt_till_run_that_exited_0(self):
        good = json.loads(FIXTURE.read_text(encoding="utf-8"))
        busy = dict(good, job="xt_till_status", result="busy", busy_since="2026-12-21T08:20:05+08:00")
        tr.check_status(busy)
        for bad in (dict(busy, job="member_tags"), dict(busy, exit=3), dict(busy, run_stopped="writer_busy"),
                    dict(busy, job="member_sync", mode="run"), dict(busy, busy_since=None),
                    dict(busy, busy_since="2026-12-21T09:11:43+08:00"), dict(busy, busy_since="yesterday")):
            with self.subTest(bad=bad), self.assertRaises(tr.removals.StatusError):
                tr.check_status(bad)


class BusySinceTests(unittest.TestCase):
    """Row 8: the wrapper notes since when every XT till run found the ledger held, in the real status folder."""

    BUSY = (0, '{"status": "busy", "code": "ledger_locked_by_another_owner"}\n', "")
    CLEAN = (0, '{"status": "ok"}\n', "")

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-task-run-busy-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.status_dir = self.temp / "status"
        self.status_dir.mkdir()
        self.target = self.status_dir / "last_run_status.json"
        self.config = self.temp / "xt.json"
        self.config.write_text(json.dumps({"state_root": str(self.temp / "state")}), encoding="utf-8")

    def run_at(self, hour, answer, day=21):
        err = io.StringIO()
        clock = datetime(2026, 12, day, hour, 20, 5, tzinfo=tr.removals.SGT)
        wrapper = tr.TaskRunStatus(runner=lambda argv, timeout: answer, clock=lambda: clock, stdout=io.StringIO(), stderr=err)
        self.assertEqual(wrapper.run("xt_till_status", str(self.config), mode="observe", status_dir=str(self.status_dir)),
                         answer[0])
        self.assertEqual(json.loads(err.getvalue().splitlines()[-1]), {"task_run_status": "written"})
        return json.loads(self.target.read_text(encoding="utf-8"))["busy_since"]

    def test_busy_runs_in_a_row_keep_the_first_time_and_any_other_run_clears_it(self):
        self.assertIsNone(self.run_at(10, self.CLEAN))
        first = "2026-12-21T11:20:05+08:00"
        self.assertEqual([self.run_at(hour, self.BUSY) for hour in (11, 12, 22)], [first] * 3)
        self.assertEqual(self.run_at(10, self.BUSY, day=22), first)  # overnight too: no run got through
        self.assertIsNone(self.run_at(11, self.CLEAN, day=22))
        self.assertEqual(self.run_at(12, self.BUSY, day=22), "2026-12-22T12:20:05+08:00")

    def test_an_unusable_last_file_starts_the_count_again(self):
        good = {**json.loads(FIXTURE.read_text(encoding="utf-8")), "job": "xt_till_status", "result": "busy",
                "finished_at": "2026-12-21T11:20:05+08:00", "busy_since": "2026-12-21T09:20:05+08:00"}
        self.target.write_text(json.dumps(good), encoding="utf-8")
        self.assertEqual(self.run_at(12, self.BUSY), good["busy_since"])
        later = dict(good, finished_at="2026-12-21T15:20:05+08:00", busy_since="2026-12-21T14:20:05+08:00")
        for text in ("", "not json", "[]", json.dumps(dict(good, extra=1)), json.dumps(dict(good, busy_since=None)),
                     json.dumps(later)):  # the last one is ahead of this run's clock
            with self.subTest(text=text):
                self.target.write_text(text, encoding="utf-8")
                self.assertEqual(self.run_at(12, self.BUSY), "2026-12-21T12:20:05+08:00")


class FolderTests(unittest.TestCase):
    """The real folder: the removals Drive-safe writer, checked against every state root of the config."""

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-task-run-status-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.status_dir = self.temp / "drive" / "member_tags_status"
        self.status_dir.mkdir(parents=True)
        self.config = self.temp / "member_tags.json"
        self.write_config(state_root=str(self.temp / "tags_state"), member_sync_state_root=str(self.temp / "sync_state"),
                          member_core_state_root=str(self.temp / "core_state"))
        self.status = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def write_config(self, **values):
        self.config.write_text(json.dumps(dict(values, autocount_book="TEST")), encoding="utf-8")

    def test_written_in_place_with_closed_keys(self):
        folder = tr.TaskStatusFolder(str(self.status_dir), str(self.config))
        target = self.status_dir / "last_run_status.json"
        target.write_text("{}", encoding="utf-8")
        before = target.stat()
        folder.write(self.status)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), self.status)
        self.assertEqual(target.stat().st_ino, before.st_ino)  # the same file, never a rename
        self.assertEqual(sorted(p.name for p in self.status_dir.iterdir()), ["last_run_status.json"])

    def test_a_folder_inside_any_state_root_or_an_unreadable_config_is_refused(self):
        for root in ("tags_state", "sync_state", "core_state"):
            inside = self.temp / root / "health"
            inside.mkdir(parents=True)
            with self.subTest(root=root), self.assertRaises(tr.removals.StatusError) as caught:
                tr.TaskStatusFolder(str(inside), str(self.config)).write(self.status)
            self.assertEqual(caught.exception.code, "status_dir_invalid")
        for config in (self.temp / "missing.json", self.temp / "drive"):
            with self.subTest(config=config), self.assertRaises(tr.removals.StatusError):
                tr.TaskStatusFolder(str(self.status_dir), str(config)).write(self.status)
        with self.assertRaises(tr.removals.StatusError):
            tr.TaskStatusFolder("relative", str(self.config)).write(self.status)
        # A sibling whose name starts with a state root's name is not inside it.
        sibling = self.temp / "tags_state-health"
        sibling.mkdir()
        tr.TaskStatusFolder(str(sibling), str(self.config)).write(self.status)

    def test_the_removals_wrapper_keeps_its_own_contract(self):
        removals = json.loads((ROOT / "tests" / "fixtures" / "member_removals_status.fake.fixture").read_text(encoding="utf-8"))
        with self.assertRaises(tr.removals.StatusError):
            tr.TaskStatusFolder(str(self.status_dir), str(self.config)).write(removals)
        with self.assertRaises(tr.removals.StatusError):
            tr.removals.StatusFolder(str(self.status_dir), str(self.config)).write(self.status)


class RealChildTests(unittest.TestCase):
    """The wrapper as the task starts it, with the real member tags tool as its child."""

    def test_a_refused_tags_run_is_passed_through_and_recorded(self):
        temp = Path(tempfile.mkdtemp(prefix="xb-task-run-real-"))
        self.addCleanup(shutil.rmtree, temp, True)
        status_dir = temp / "status"
        status_dir.mkdir()
        config = temp / "member_tags.json"
        config.write_text(json.dumps({"state_root": str(temp / "state")}), encoding="utf-8")  # an incomplete config
        done = subprocess.run([sys.executable, str(WRAPPER), "member_tags", "--config", str(config), "--status-dir",
                               str(status_dir), "--mode", "observe"], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        answer = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(answer["status"], "refused")
        self.assertEqual(json.loads(done.stderr.strip().splitlines()[-1]), {"task_run_status": "written"})
        status = json.loads((status_dir / "last_run_status.json").read_text(encoding="utf-8"))
        tr.check_status(status)
        self.assertEqual((status["job"], status["result"], status["exit"], status["refusal_code"]),
                         ("member_tags", "refused", 2, answer["code"]))


if __name__ == "__main__":
    unittest.main()
