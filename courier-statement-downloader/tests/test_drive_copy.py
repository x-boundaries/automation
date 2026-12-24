"""The copy of each filed statement into the shared drive folder (#342 rows 6 and 12).

Every case goes through the real run (run_command with the run matrix's
scripted portal) and looks at a real temporary folder that stands in for the
shared drive. Fake data only.
"""

from __future__ import annotations

import contextlib
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from courier_statement_downloader import drive_copy
from courier_statement_downloader.alert import ALERT_SCHEMA
from courier_statement_downloader.run import run_command
from courier_statement_downloader.session import SignInConsole, session_info
from courier_statement_downloader.status import STATUS_FILENAME, StatusFile
from courier_statement_downloader.store import STATE_FILENAME, StatementStore
from tests.fixtures.fake_files import fake_pdf, fake_xlsx
from tests.fixtures.session_fakes import RecordingSender
from tests.test_run_matrix import (NAMES, STOP, TODAY, Script, ScriptedPortal, config_for, file_month,
                                   signed_in_profile)

BOTH = ("summary", "breakdown")


def names(*months: str) -> list[str]:
    return sorted(f"{m} Courier statement{end}" for m in months for end in (".pdf", " breakdown.xlsx"))


class NoMeter:
    def read(self, profile):
        return None


class DriveCopyCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.drive = self.root / "drive" / "Finance"
        self.drive.mkdir(parents=True)
        self.config = config_for(self.root, drive_dir=self.drive)
        self.store = StatementStore(self.config.state_dir, self.config.staging_dir)
        self.profile = signed_in_profile(self.root)
        self.sender = RecordingSender("sent")
        ScriptedPortal.reset()

    def run_on(self, day: date = TODAY, script: Script | None = None, command: str = "run", config=None, **kwargs):
        return dict(run_command(config or self.config, command, today=day, profile=self.profile,
                                portal_factory=ScriptedPortal(script or Script()).factory,
                                alert_sender=self.sender, **kwargs))

    def in_drive(self) -> list[str]:
        return sorted(p.name for p in self.drive.iterdir())

    def status(self) -> dict:
        return json.loads((self.config.state_dir / STATUS_FILENAME).read_text(encoding="utf-8"))

    def failed(self, result: dict) -> list[tuple[str, str, str]]:
        return [(f["month"], f["kind"], f["reason"]) for f in result["copy"]["failed"]]


class CopyTests(DriveCopyCase):
    def test_nothing_is_copied_until_the_folder_is_set(self) -> None:
        config = config_for(self.root)
        self.assertIsNone(config.drive_dir)
        result = self.run_on(config=config)
        self.assertEqual(result["code"], "LL_OK")
        self.assertNotIn("copy", result)
        self.assertEqual(self.in_drive(), [])
        self.assertEqual(self.status()["schema"], "xb.courier_statements.status.v1")
        self.assertNotIn("copies_waiting", self.status())

    def test_a_good_download_is_copied_the_same_run(self) -> None:
        result = self.run_on()
        self.assertEqual((result["code"], result["exit_status"]), ("LL_OK", 0))
        self.assertEqual(self.in_drive(), names("2026-11"))
        self.assertEqual((self.drive / NAMES["summary"]).read_bytes(), fake_pdf())
        self.assertEqual((self.drive / NAMES["breakdown"]).read_bytes(), fake_xlsx())
        self.assertEqual([(c["month"], c["kind"]) for c in result["copy"]["copied"]],
                         [("2026-11", "summary"), ("2026-11", "breakdown")])
        self.assertEqual(result["copy"]["failed"], [])
        self.assertEqual(self.status()["copies_waiting"], 0)
        self.assertEqual(self.sender.payloads, [])

    def test_files_staged_before_the_folder_was_set_are_copied_by_the_first_run(self) -> None:
        file_month(self.store, "2026-11")
        config = config_for(self.root, drive_dir=self.drive, keep_alive_only=True)
        result = self.run_on(config=config)
        self.assertEqual((result["code"], result["action"]), ("LL_OK", "keep_alive"))
        self.assertEqual(self.in_drive(), names("2026-11"))

    def test_a_copied_file_is_left_to_the_people_who_use_the_folder(self) -> None:
        self.run_on()
        moved = self.drive / NAMES["summary"]
        moved.unlink()  # accounts filed it elsewhere
        result = self.run_on(date(2026, 12, 7))
        self.assertEqual((result["code"], result["copy"]["copied"]), ("LL_OK", []))
        self.assertFalse(moved.exists())

    def test_older_months_arrive_in_any_order(self) -> None:
        file_month(self.store, "2026-11")
        for month in ("2025-03", "2026-02", "2025-01"):
            result = run_command(self.config, "download", month=month, today=TODAY, profile=self.profile,
                                 portal_factory=ScriptedPortal(Script(months=(month,))).factory,
                                 alert_sender=self.sender)
            self.assertEqual(result["code"], "LL_OK")
        self.assertEqual(self.in_drive(), names("2025-01", "2025-03", "2026-02", "2026-11"))

    def test_an_identical_file_already_there_counts_as_copied(self) -> None:
        there = self.drive / NAMES["summary"]
        there.write_bytes(fake_pdf())
        before = there.stat().st_mtime_ns
        result = self.run_on()
        self.assertEqual((result["code"], result["copy"]["failed"]), ("LL_OK", []))
        self.assertEqual(there.stat().st_mtime_ns, before)

    def test_a_different_file_is_never_overwritten_and_the_other_months_still_go(self) -> None:
        file_month(self.store, "2026-09")
        file_month(self.store, "2026-10")
        theirs = self.drive / "2026-09 Courier statement.pdf"
        theirs.write_bytes(b"a person's own file")
        result = self.run_on()
        self.assertEqual((result["code"], result["exit_status"]), ("LL_COPY_FAILED", 30))
        self.assertEqual(self.failed(result), [("2026-09", "summary", "different_file")])
        self.assertEqual(theirs.read_bytes(), b"a person's own file")
        self.assertEqual(self.in_drive(), names("2026-09", "2026-10", "2026-11"))
        # The start of the statement is somebody's file too, unless this job left it.
        for part in (b"", fake_pdf()[:20]):
            theirs.write_bytes(part)
            self.assertEqual(self.failed(self.run_on()), [("2026-09", "summary", "different_file")])
            self.assertEqual(theirs.read_bytes(), part)

    def test_a_missing_folder_is_never_made_and_the_next_run_copies(self) -> None:
        self.drive.rmdir()
        result = self.run_on()
        self.assertEqual(result["code"], "LL_COPY_FAILED")
        self.assertEqual({f[2] for f in self.failed(result)}, {"folder_missing"})
        self.assertFalse(self.drive.exists())
        self.assertEqual(set(self.store.filed("2026-11")), set(BOTH))  # still filed on the PC
        self.drive.mkdir()
        # Nothing is due any more, yet the copy is tried again, with no portal visit.
        opened = ScriptedPortal.opened
        result = self.run_on()
        self.assertEqual((result["code"], result["action"]), ("LL_NOTHING_DUE", "none"))
        self.assertEqual(ScriptedPortal.opened, opened)
        self.assertEqual(self.in_drive(), names("2026-11"))

    def test_the_retry_does_not_wait_for_a_sign_in(self) -> None:
        file_month(self.store, "2026-11")
        self.store.set_latch(*STOP, TODAY)
        result = self.run_on()
        self.assertEqual((result["code"], result["action"]), ("LL_SIGN_IN_NEEDED", "latched"))
        self.assertEqual(self.in_drive(), names("2026-11"))

    def test_download_by_hand_of_a_filed_month_retries_the_copy(self) -> None:
        file_month(self.store, "2026-11")
        result = self.run_on(command="download")
        self.assertEqual((result["code"], ScriptedPortal.opened), ("LL_ALREADY_FILED", 0))
        self.assertEqual(self.in_drive(), names("2026-11"))

    def test_list_and_keep_alive_by_hand_copy_nothing(self) -> None:
        file_month(self.store, "2026-11")
        for command in ("list", "keep-alive"):
            self.assertNotIn("copy", self.run_on(command=command))
        self.assertEqual(self.in_drive(), [])

    def test_a_staged_file_that_changed_or_went_is_not_copied(self) -> None:
        file_month(self.store, "2026-10")
        file_month(self.store, "2026-11")
        (self.config.staging_dir / "2026-10 Courier statement.pdf").write_bytes(b"changed")
        (self.config.staging_dir / NAMES["breakdown"]).unlink()
        result = self.run_on()
        self.assertEqual(self.failed(result), [("2026-10", "summary", "staged_file"),
                                               ("2026-11", "breakdown", "staged_file")])
        self.assertEqual(self.in_drive(), sorted([NAMES["summary"], "2026-10 Courier statement breakdown.xlsx"]))

    def test_a_copy_that_does_not_read_back_is_taken_away_and_tried_again(self) -> None:
        real = drive_copy.write_all
        with mock.patch.object(drive_copy, "write_all", lambda handle, data: real(handle, data[:-5] + b"wrong")):
            result = self.run_on()
        self.assertEqual({f[2] for f in self.failed(result)}, {"readback_mismatch"})
        self.assertEqual(self.in_drive(), [])
        self.assertEqual(self.run_on()["copy"]["failed"], [])
        self.assertEqual((self.drive / NAMES["summary"]).read_bytes(), fake_pdf())

    def test_a_write_error_is_a_failed_copy_and_leaves_no_part(self) -> None:
        def full(handle, data):
            handle.write(data[:20])
            raise OSError("disk full")

        with mock.patch.object(drive_copy, "write_all", full):
            result = self.run_on()
        self.assertEqual(self.in_drive(), [])
        self.assertEqual({f[2] for f in self.failed(result)}, {"write_failed"})
        self.assertNotIn("disk full", json.dumps(result))

    def test_a_run_killed_half_way_through_a_copy_is_finished_by_the_next_one(self) -> None:
        self.leave_half_a_copy()
        self.assertEqual(self.in_drive(), [NAMES["summary"]])
        result = self.run_on()
        self.assertEqual((result["code"], result["copy"]["failed"]), ("LL_OK", []))
        self.assertEqual((self.drive / NAMES["summary"]).read_bytes(), fake_pdf())

    def leave_half_a_copy(self) -> Path:
        """A run killed while it wrote the summary: the folder holds the start of our own file."""
        file_month(self.store, "2026-11")

        def killed(handle, data):
            handle.write(data[:20])
            raise KeyboardInterrupt

        with mock.patch.object(drive_copy, "write_all", killed), self.assertRaises(KeyboardInterrupt):
            self.run_on()
        target = self.drive / NAMES["summary"]
        self.assertEqual(target.read_bytes(), fake_pdf()[:20])
        return target

    def assert_finished(self, target: Path) -> None:
        """The next run completes the unfinished copy."""
        self.assertEqual(self.failed(self.run_on()), [])
        self.assertEqual(target.read_bytes(), fake_pdf())

    def test_an_unfinished_copy_is_overwritten_only_while_it_is_the_start_of_ours(self) -> None:
        # Each case has its own folder and unfinished copy: a refusal clears the unfinished mark,
        # and without the mark any other content is refused before it is compared.
        for index, theirs in enumerate((b"a person's own file", fake_pdf()[:19] + b"?", fake_pdf() + b" with a note")):
            with self.subTest(theirs=theirs[-12:]):
                self.drive = self.root / "drive" / f"Finance {index}"
                self.drive.mkdir()
                self.config = config_for(self.root, drive_dir=self.drive)
                target = self.leave_half_a_copy()
                target.write_bytes(theirs)
                self.assertEqual(self.failed(self.run_on()), [("2026-11", "summary", "different_file")])
                self.assertEqual(target.read_bytes(), theirs)

    def test_an_unfinished_copy_is_still_finished_after_the_folder_was_gone(self) -> None:
        target = self.leave_half_a_copy()
        self.drive.rename(self.root / "away")
        self.assertIn(("2026-11", "summary", "folder_missing"), self.failed(self.run_on()))
        (self.root / "away").rename(self.drive)
        self.assert_finished(target)

    def test_an_unfinished_copy_is_still_finished_after_the_staged_file_was_wrong(self) -> None:
        target = self.leave_half_a_copy()
        staged = self.config.staging_dir / NAMES["summary"]
        staged.write_bytes(b"changed")
        self.assertEqual(self.failed(self.run_on()), [("2026-11", "summary", "staged_file")])
        staged.write_bytes(fake_pdf())
        self.assert_finished(target)

    def test_a_bad_copy_that_could_not_be_taken_away_is_finished_by_the_next_run(self) -> None:
        real_write, real_unlink = drive_copy.write_all, Path.unlink

        def full(handle, data):
            handle.write(data[:20])
            raise OSError("disk full")

        def short(handle, data):
            real_write(handle, data[:20])

        def held(path, *args, **kwargs):   # the folder does not let go of its files
            if path.parent == self.drive:
                raise PermissionError("in use")
            return real_unlink(path, *args, **kwargs)

        file_month(self.store, "2026-11")
        for index, (write, reason) in enumerate(((full, "write_failed"), (short, "readback_mismatch"))):
            with self.subTest(reason):
                self.drive = self.root / "drive" / f"Finance {index}"
                self.drive.mkdir()
                self.config = config_for(self.root, drive_dir=self.drive)
                target = self.drive / NAMES["summary"]
                with mock.patch.object(drive_copy, "write_all", write), mock.patch.object(Path, "unlink", held):
                    self.assertIn(("2026-11", "summary", reason), self.failed(self.run_on()))
                self.assertEqual(target.read_bytes(), fake_pdf()[:20])
                self.assert_finished(target)

    def test_a_state_file_error_during_the_copy_is_the_runs_result(self) -> None:
        file_month(self.store, "2026-11")
        with contextlib.closing(sqlite3.connect(self.config.state_dir / STATE_FILENAME)) as db, db:
            db.execute("CREATE TRIGGER broken BEFORE INSERT ON copies BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
        result = self.run_on(command="download")
        self.assertEqual((result["code"], result["copy_error"]), ("LL_STATE_ERROR", "database"))
        self.assertNotEqual(result["exit_status"], 0)
        # A run the portal had already stopped keeps its own code.
        result = self.run_on(command="download", script=Script(list_error="LL_LAYOUT_DRIFT"), month="2026-10")
        self.assertEqual((result["code"], result["copy_error"]), ("LL_LAYOUT_DRIFT", "database"))

    def test_a_new_folder_gets_every_filed_month(self) -> None:
        self.run_on()
        other = self.root / "drive" / "Other"
        other.mkdir()
        result = self.run_on(config=config_for(self.root, drive_dir=other))
        self.assertEqual(result["code"], "LL_NOTHING_DUE")
        self.assertEqual(sorted(p.name for p in other.iterdir()), names("2026-11"))

    def test_a_stopped_run_keeps_its_own_code(self) -> None:
        self.drive.rmdir()
        file_month(self.store, "2026-10")
        result = self.run_on(script=Script(list_error="LL_LAYOUT_DRIFT"))
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT")
        self.assertEqual({f[0] for f in self.failed(result)}, {"2026-10"})
        self.assertEqual((self.status()["code"], self.status()["copies_waiting"]), ("LL_LAYOUT_DRIFT", 1))


class CopyAlertTests(DriveCopyCase):
    def test_one_alert_names_the_months_and_is_not_repeated(self) -> None:
        file_month(self.store, "2025-03")
        file_month(self.store, "2026-10")
        self.drive.rmdir()
        result = self.run_on()
        self.assertEqual(result["copy"]["alert"], "sent")
        self.assertEqual(self.sender.payloads, [{
            "schema": "xb.courier.copy_alert.v1", "event": "copy_failed", "since": "2026-12-06",
            "failures": [{"month": m, "reason": "folder_missing"} for m in ("2025-03", "2026-10", "2026-11")],
            "more": 0, "portal": "Courier"}])
        for day in (7, 8):
            self.assertNotIn("alert", self.run_on(date(2026, 12, day))["copy"])
        self.assertEqual(len(self.sender.payloads), 1)

    def test_a_failed_copy_is_told_while_last_month_is_not_listed_yet(self) -> None:
        file_month(self.store, "2026-10")
        self.drive.rmdir()
        result = self.run_on(script=Script(months=("2026-10",)))
        self.assertIn("alert_due", result)   # the portal step itself ended LL_NOT_YET_AVAILABLE
        self.assertEqual((result["code"], result["exit_status"], result["copy"]["alert"]),
                         ("LL_COPY_FAILED", 30, "sent"))
        self.assertEqual([p["failures"] for p in self.sender.payloads],
                         [[{"month": "2026-10", "reason": "folder_missing"}]])

    def test_an_alert_that_did_not_go_out_is_sent_by_the_next_run(self) -> None:
        self.drive.rmdir()
        self.sender = RecordingSender("send_failed", "shown", "sent")
        outcomes = [self.run_on(date(2026, 12, day))["copy"].get("alert") for day in (6, 7, 8, 9)]
        self.assertEqual(outcomes, ["send_failed", "shown", "sent", None])

    def test_a_later_failure_after_a_good_copy_alerts_again_and_names_only_the_new_month(self) -> None:
        file_month(self.store, "2026-10")
        theirs = self.drive / "2026-10 Courier statement.pdf"
        theirs.write_bytes(b"theirs")
        self.run_on()
        self.drive.rename(self.root / "gone")
        self.run_on(date(2027, 1, 3), Script(months=("2026-12", "2026-11")))
        self.assertEqual([[f["month"] for f in p["failures"]] for p in self.sender.payloads],
                         [["2026-10"], ["2026-12"]])

    def test_a_long_list_is_cut_and_counted(self) -> None:
        for year in (2024, 2025):
            for month in range(1, 13):
                file_month(self.store, f"{year}-{month:02d}")
        self.drive.rmdir()
        result = self.run_on(command="download", script=Script())
        (payload,) = self.sender.payloads
        self.assertEqual((len(payload["failures"]), payload["more"]), (20, 5))
        self.assertEqual(len({f[0] for f in self.failed(result)}), 25)  # the run's own answer names every month

    def test_a_sign_in_stop_still_sends_its_own_alert(self) -> None:
        file_month(self.store, "2026-10")
        self.drive.rmdir()
        result = self.run_on(script=Script(session_error=STOP))
        self.assertEqual((result["code"], result["alert"], result["copy"]["alert"]),
                         ("LL_SIGN_IN_NEEDED", "sent", "sent"))
        self.assertEqual([p["schema"] for p in self.sender.payloads], [ALERT_SCHEMA, "xb.courier.copy_alert.v1"])


class CopyShownTests(DriveCopyCase):
    def test_the_status_file_counts_the_months_that_wait(self) -> None:
        file_month(self.store, "2026-10")
        self.drive.rmdir()
        clock = StatusFile(self.config.state_dir, clock=lambda: datetime(2026, 12, 6, 1, 31, 7, tzinfo=timezone.utc))
        self.run_on(status_file=clock)
        self.assertEqual(self.status(), {
            "schema": "xb.courier_statements.status.v2", "finished_at": "2026-12-06T09:31:07+08:00",
            "action": "download", "code": "LL_COPY_FAILED", "exit": 30, "keep_alive_only": False,
            "last_filed_month": "2026-11", "missed_months": 0, "copies_waiting": 2})
        text = (self.config.state_dir / STATUS_FILENAME).read_text(encoding="utf-8")
        self.assertNotIn("Finance", text)

    def test_session_info_names_each_waiting_month(self) -> None:
        def info(config):
            return session_info(config, today=TODAY, profile=self.profile, meter=NoMeter())["shared_drive"]

        self.assertIsNone(info(config_for(self.root)))
        file_month(self.store, "2026-10")
        self.assertEqual(info(self.config), {"copied_months": 0, "waiting": [{"month": "2026-10", "reason": None}]})
        (self.drive / "2026-10 Courier statement.pdf").write_bytes(b"theirs")
        self.run_on()
        self.assertEqual(info(self.config), {"copied_months": 1,
                                             "waiting": [{"month": "2026-10", "reason": "different_file"}]})

    def test_the_sign_in_console_says_signed_in_and_not_copied(self) -> None:
        self.drive.rmdir()
        lines: list[str] = []

        class Window:
            def open(self, url, profile):
                pass

        SignInConsole(self.config, today=lambda: TODAY, launcher=Window(), profile=self.profile, meter=NoMeter(),
                      portal_factory=ScriptedPortal(Script()).factory, close_after=0, out=lines.append).run()
        self.assertEqual(lines[-1], "Signed in as ***ltd. Courier is connected again. A statement is not in the "
                                    "shared drive yet; the daily run tries again.")
        self.run_on(date(2026, 12, 7))  # shown on screen is not delivered: the next daily run emails
        self.assertEqual(len(self.sender.payloads), 1)


if __name__ == "__main__":
    unittest.main()
