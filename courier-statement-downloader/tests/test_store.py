"""StatementStore: no-replace staging, review copies, login stop, run lock."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import tempfile
import unittest

from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.store import REVIEW_FOLDER, RunLock, StatementStore
from tests.fixtures.fake_files import fake_pdf

NAME = "2026-11 Courier statement.pdf"


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = StatementStore(self.root / "state", self.root / "staging")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def files(self) -> list[str]:
        folder = self.root / "staging"
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())

    def test_stage_then_same_bytes_is_already_filed(self) -> None:
        self.assertEqual(self.store.stage("2026-11", "summary", NAME, fake_pdf()), "filed")
        self.assertEqual(self.store.stage("2026-11", "summary", NAME, fake_pdf()), "already_filed")
        self.assertEqual(self.files(), [NAME])
        self.assertEqual((self.root / "staging" / NAME).read_bytes(), fake_pdf())
        self.assertEqual(set(self.store.filed("2026-11")), {"summary"})

    def test_different_bytes_go_to_review_and_never_replace(self) -> None:
        self.store.stage("2026-11", "summary", NAME, fake_pdf("a"))
        with self.assertRaises(CourierError) as caught:
            self.store.stage("2026-11", "summary", NAME, fake_pdf("b"))
        self.assertEqual(caught.exception.code, "LL_DUPLICATE_CONFLICT")
        self.assertEqual((self.root / "staging" / NAME).read_bytes(), fake_pdf("a"))
        review = [f for f in self.files() if f.startswith(REVIEW_FOLDER + "/")]
        self.assertEqual(len(review), 1)
        self.assertEqual((self.root / "staging" / review[0]).read_bytes(), fake_pdf("b"))

    def test_file_without_state_row(self) -> None:
        staging = self.root / "staging"
        (staging / NAME).write_bytes(fake_pdf())
        self.assertEqual(self.store.stage("2026-11", "summary", NAME, fake_pdf()), "filed")
        self.assertIn("summary", self.store.filed("2026-11"))

        other = "2026-10 Courier statement.pdf"
        (staging / other).write_bytes(fake_pdf("old"))
        with self.assertRaises(CourierError) as caught:
            self.store.stage("2026-10", "summary", other, fake_pdf("new"))
        self.assertEqual(caught.exception.code, "LL_DUPLICATE_CONFLICT")
        self.assertEqual((staging / other).read_bytes(), fake_pdf("old"))
        self.assertEqual(self.store.filed("2026-10"), {})

    def test_link_never_replaces_a_file_that_appears_meanwhile(self) -> None:
        # Another writer creates the final name between the checks and the link.
        final = self.root / "staging" / NAME
        final.write_bytes(fake_pdf("first"))
        with self.assertRaises(CourierError) as caught:
            self.store._write_no_replace(final, fake_pdf("second"))
        self.assertEqual(caught.exception.code, "LL_DUPLICATE_CONFLICT")
        self.assertEqual(final.read_bytes(), fake_pdf("first"))

    def test_login_submitted_makes_any_other_result_a_stop(self) -> None:
        day = date(2026, 12, 6)
        self.store.record_attempt(day, "download", "2026-11", "LL_LAYOUT_DRIFT")
        self.store.finish_login(self.store.begin_login(day, "list", None), "LL_OK")
        self.assertIsNone(self.store.login_stopped_today(day))
        self.store.finish_login(self.store.begin_login(day, "download", "2026-11"), "LL_LAYOUT_DRIFT")
        self.assertEqual(self.store.login_stopped_today(day), "LL_LAYOUT_DRIFT")
        self.assertIsNone(self.store.login_stopped_today(date(2026, 12, 7)))

    def test_login_record_on_disk_before_submit_stops_the_day_until_finished(self) -> None:
        # A run killed after begin_login never finishes its row.
        day = date(2026, 12, 6)
        self.store.begin_login(day, "download", "2026-11")
        fresh = StatementStore(self.root / "state", self.root / "staging")  # a new process
        self.assertEqual(fresh.login_stopped_today(day), "LL_RUN_INTERRUPTED")
        self.assertIsNone(fresh.login_stopped_today(date(2026, 12, 7)))

    def test_no_temporary_files_left(self) -> None:
        self.store.stage("2026-11", "summary", NAME, fake_pdf())
        self.assertFalse([f for f in self.files() if f.endswith(".part")])

    def test_login_stop_is_per_day(self) -> None:
        day = date(2026, 12, 6)
        self.store.record_attempt(day, "download", "2026-11", "LL_LAYOUT_DRIFT")
        self.assertIsNone(self.store.login_stopped_today(day))
        for code in ("LL_LOGIN_FAILED", "LL_OTP_REQUIRED", "LL_CAPTCHA"):
            with self.subTest(code=code):
                other_day = date(2026, 12, {"LL_LOGIN_FAILED": 7, "LL_OTP_REQUIRED": 8, "LL_CAPTCHA": 9}[code])
                self.store.record_attempt(other_day, "list", None, code)
                self.assertEqual(self.store.login_stopped_today(other_day), code)
                self.assertIsNone(self.store.login_stopped_today(date(2026, 12, 10)))

    def test_run_lock_refuses_a_second_holder(self) -> None:
        folder = self.root / "state"
        with RunLock(folder):
            with self.assertRaises(CourierError) as caught:
                with RunLock(folder):
                    pass
            self.assertEqual(caught.exception.code, "LL_RUN_IN_PROGRESS")
        with RunLock(folder):
            pass


if __name__ == "__main__":
    unittest.main()
