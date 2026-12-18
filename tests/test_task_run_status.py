"""#325 row 3: the VM jobs' did-it-run wrapper (directlocal/xb_task_run_status.py).

The wrapper runs a VM job's own tool (member sync, member core, member tags, XT till status) as a child and
writes a codes-only ``last_run_status.json`` into a Drive-synced folder for the daily health check. These tests
prove: each job runs exactly its own tool with the task's arguments; the child's output and exit code are passed
through; a refusal, a crash, a stop at the time limit and a child that cannot start are reported; the file is
written in place through the removals wrapper's Drive-safe writer, with closed codes only; a folder inside any
state root, an unreadable config or a failed write never changes the exit code; and the shared fixture is exactly
what the writer produces. ``RealChildTests`` runs the real member tags tool as a child process.

No AutoCount, Shopify, network or scheduled task. Fake data only.
"""

from __future__ import annotations

import io
import json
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

import xb_task_run_status as tr  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "task_run_status.fake.fixture"
WRAPPER = ROOT / "directlocal" / "xb_task_run_status.py"
FINISHED = datetime(2026, 12, 21, 1, 11, 42, tzinfo=timezone.utc)  # 09:11:42 Singapore
FORBIDDEN_RE = re.compile(r"[0-9]{4}|[\\/]|@")


class FakeFolder:
    def __init__(self, folder, config, written, error=None):
        self.written, self.error = written, error

    def write(self, status):
        tr.check_status(status)
        if self.error:
            raise self.error
        self.written.append(status)


class WrapperTests(unittest.TestCase):
    def make(self, answer=(0, '{"status": "ok", "alerts": [], "stopped": null}\n', "err line\n"), error=None):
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
                wrapper = self.make()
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
            self.assertLessEqual(j.timeout, j.task_limit - 30, job)
        # The member sync's own alert wrapper stops the sync at 520 s, then reads a digest and posts.
        import xb_member_sync_alert as alert
        self.assertGreaterEqual(tr.JOBS["member_sync"].timeout,
                                alert.RUN_TIMEOUT_SECONDS + alert.DIGEST_TIMEOUT_SECONDS + alert.SEND_TIMEOUT_MAX)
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
        built = tr.build_status(job="member_tags", finished=FINISHED, mode="observe",
                                run=tr.removals.judge_run(0, {"status": "ok"}))
        self.assertEqual(built, json.loads(FIXTURE.read_text(encoding="utf-8")))
        self.assertEqual(list(built), list(tr.STATUS_KEYS))

    def test_the_contract_refuses_anything_else(self):
        good = json.loads(FIXTURE.read_text(encoding="utf-8"))
        bad = [dict(good, job="member_removals"), dict(good, mode="run"), dict(good, job="member_sync"),
               dict(good, result="refused"), dict(good, exit=2), dict(good, refusal_code="x"),
               dict(good, result="crashed", run_stopped="x"), dict(good, finished_at="2026-12-21T09:11:42Z"),
               {k: good[k] for k in reversed(list(good))}, dict(good, extra=None), dict(good, exit=False)]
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
