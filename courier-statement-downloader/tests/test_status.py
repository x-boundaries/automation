"""The daily run's codes-only status file for the server's daily health check (#342 S2).

Every case goes through the real daily run (run_command with the scripted
portal of the run matrix) and reads the file it leaves in the state folder.
Fake data only.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from courier_statement_downloader.errors import CODES
from courier_statement_downloader.run import run_command
from courier_statement_downloader.status import (ACTIONS, STATUS_FILENAME, STATUS_KEYS, STATUS_SCHEMA, StatusFile,
                                                 build_status, newest_filed_month)
from courier_statement_downloader.store import RunLock, StatementStore
from tests.fixtures.session_fakes import RecordingSender
from tests.test_run_matrix import STOP, Script, ScriptedPortal, config_for, file_month, signed_in_profile

# 09:31:07 SGT on the run day: the file carries the clock of the run, in Singapore time.
FINISHED = datetime(2026, 12, 6, 1, 31, 7, tzinfo=timezone.utc)


class StatusFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config = config_for(self.root)
        self.store = StatementStore(self.config.state_dir, self.config.staging_dir)
        self.profile = signed_in_profile(self.root)
        self.path = self.config.state_dir / STATUS_FILENAME
        ScriptedPortal.reset()

    def run_on(self, day: date, script: Script | None = None, command: str = "run", config=None, **kwargs):
        return run_command(config or self.config, command, today=day,
                           portal_factory=ScriptedPortal(script or Script()).factory,
                           alert_sender=RecordingSender(), profile=self.profile,
                           status_file=StatusFile((config or self.config).state_dir, clock=lambda: FINISHED),
                           **kwargs)

    def status(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_a_good_download_day(self) -> None:
        file_month(self.store, "2026-10")
        result = self.run_on(date(2026, 12, 6))
        self.assertEqual((result["code"], result["action"]), ("LL_OK", "download"))
        self.assertNotIn("status_file", result)
        self.assertEqual(self.status(), {
            "schema": STATUS_SCHEMA, "finished_at": "2026-12-06T09:31:07+08:00", "action": "download",
            "code": "LL_OK", "exit": 0, "keep_alive_only": False, "last_filed_month": "2026-11", "missed_months": 0})

    def test_every_daily_outcome_is_written_with_its_exit_status(self) -> None:
        cases = (
            # (filed before, script, day, code, action, exit, last filed month)
            ((), Script(months=("2026-10",)), date(2026, 12, 13), "LL_NOT_YET_AVAILABLE", "download", 10, None),
            ((), Script(session_error=STOP), date(2026, 12, 6), "LL_SIGN_IN_NEEDED", "download", 20, None),
            ((), Script(session_error=("LL_WRONG_ACCOUNT", "")), date(2026, 12, 6), "LL_WRONG_ACCOUNT", "download", 20,
             None),
            ((), Script(list_error="LL_LAYOUT_DRIFT"), date(2026, 12, 6), "LL_LAYOUT_DRIFT", "download", 30, None),
            ((), Script(crash_in_list=True), date(2026, 12, 6), "LL_UNEXPECTED_ERROR", "download", 30, None),
            (("2026-11",), Script(), date(2026, 12, 6), "LL_OK", "keep_alive", 0, "2026-11"),
            ((), Script(), date(2026, 12, 1), "LL_OK", "keep_alive", 0, None),
        )
        for filed, script, day, code, action, exit_status, last in cases:
            with self.subTest(code=code, action=action, day=day), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                config = config_for(root)
                store = StatementStore(config.state_dir, config.staging_dir)
                for month in filed:
                    file_month(store, month)
                self.profile = signed_in_profile(root)
                result = self.run_on(day, script, config=config)
                self.assertEqual((result["code"], result["action"]), (code, action))
                status = json.loads((config.state_dir / STATUS_FILENAME).read_text(encoding="utf-8"))
                self.assertEqual((status["code"], status["action"], status["exit"], status["last_filed_month"]),
                                 (code, action, exit_status, last))
                self.assertEqual(status["exit"], result["exit_status"])

    def test_nothing_due_and_a_latched_day_are_written_too(self) -> None:
        file_month(self.store, "2026-11")
        self.store.record_run(date(2026, 12, 6), "run", "keep_alive", None, "LL_OK", None, True)
        self.assertEqual(self.run_on(date(2026, 12, 6))["code"], "LL_NOTHING_DUE")
        self.assertEqual((self.status()["code"], self.status()["action"]), ("LL_NOTHING_DUE", "none"))
        self.store.set_latch(*STOP, date(2026, 12, 6))
        self.assertEqual(self.run_on(date(2026, 12, 7))["code"], "LL_SIGN_IN_NEEDED")
        self.assertEqual((self.status()["code"], self.status()["action"], self.status()["exit"]),
                         ("LL_SIGN_IN_NEEDED", "latched", 20))
        self.assertEqual(ScriptedPortal.opened, 0)

    def test_months_the_portal_no_longer_lists_are_counted(self) -> None:
        file_month(self.store, "2026-10")
        result = self.run_on(date(2027, 2, 5), Script(months=("2027-01", "2026-12")))
        self.assertEqual(result["missed"], ["2026-11"])
        self.assertEqual((self.status()["missed_months"], self.status()["last_filed_month"]), (1, "2027-01"))

    def test_the_newest_complete_month_ignores_a_half_filed_one(self) -> None:
        file_month(self.store, "2026-10")
        file_month(self.store, "2026-11", kinds=("summary",))
        self.assertEqual(newest_filed_month(self.store.filed_months()), "2026-10")
        self.assertIsNone(newest_filed_month({}))

    def test_keep_alive_only_is_carried(self) -> None:
        config = config_for(self.root, keep_alive_only=True)
        self.run_on(date(2026, 12, 6), config=config)
        self.assertEqual((self.status()["keep_alive_only"], self.status()["action"]), (True, "keep_alive"))

    def test_runs_by_hand_and_a_busy_lock_leave_the_file_alone(self) -> None:
        for command in ("keep-alive", "list", "download"):
            self.run_on(date(2026, 12, 6), command=command)
        self.assertFalse(self.path.exists())
        file_month(self.store, "2026-10")
        self.run_on(date(2026, 12, 6))
        before = self.path.read_bytes()
        with RunLock(self.config.state_dir):
            self.assertEqual(self.run_on(date(2026, 12, 7))["code"], "LL_RUN_IN_PROGRESS")
        self.run_on(date(2026, 12, 7), command="list")
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_file_that_cannot_be_written_never_changes_the_run_result(self) -> None:
        self.path.mkdir(parents=True)  # a folder where the file should be: the replace fails
        result = self.run_on(date(2026, 12, 6))
        self.assertEqual((result["code"], result["exit_status"], result["status_file"]), ("LL_OK", 0, "write_failed"))
        self.assertEqual(set(self.store.filed("2026-11")), {"summary", "breakdown"})
        self.assertEqual([p.name for p in self.config.state_dir.iterdir() if p.name.endswith(".tmp")], [])

    def test_closed_shape_with_no_account_name_path_or_file_name(self) -> None:
        self.run_on(date(2026, 12, 6))
        text = self.path.read_text(encoding="utf-8")
        status = json.loads(text)
        self.assertEqual(tuple(sorted(status)), tuple(sorted(STATUS_KEYS)))
        for needle in ("***ltd", "Courier", "portal.example.com", str(self.root), ".pdf", ".xlsx"):
            self.assertNotIn(needle, text)
        with self.assertRaises(ValueError):
            build_status(finished_at=FINISHED, action="list", code="LL_OK", keep_alive_only=False,
                         last_filed_month=None, missed_months=0)
        with self.assertRaises(ValueError):
            build_status(finished_at=FINISHED, action="none", code="LL_SOMETHING", keep_alive_only=False,
                         last_filed_month=None, missed_months=0)
        self.assertEqual(set(ACTIONS), {"none", "download", "keep_alive", "latched"})
        self.assertEqual(build_status(finished_at=FINISHED, action="none", code="LL_NOTHING_DUE",
                                      keep_alive_only=False, last_filed_month=None, missed_months=500)["missed_months"],
                         120)
        self.assertTrue(all(code in CODES for code in ("LL_OK", "LL_NOTHING_DUE")))

    def test_the_real_clock_is_singapore_time(self) -> None:
        run_command(self.config, "run", today=date(2026, 12, 6), portal_factory=ScriptedPortal(Script()).factory,
                    alert_sender=RecordingSender(), profile=self.profile)
        finished = datetime.fromisoformat(self.status()["finished_at"])
        self.assertEqual(finished.utcoffset().total_seconds(), 8 * 3600)
        self.assertLess(abs((datetime.now(timezone.utc) - finished).total_seconds()), 300)


if __name__ == "__main__":
    unittest.main()
