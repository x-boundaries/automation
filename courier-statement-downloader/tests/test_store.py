"""StatementStore: no-replace staging, review copies, session latch and alert records, run lock."""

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

    def test_latch_holds_until_a_new_sign_in(self) -> None:
        self.assertIsNone(self.store.latch())
        self.store.record_sign_in(date(2026, 12, 1))
        self.assertIsNone(self.store.latch())
        event = self.store.set_latch("LL_SIGN_IN_NEEDED", "session_refused", date(2026, 12, 6))
        fresh = StatementStore(self.root / "state", self.root / "staging")  # a new process
        self.assertEqual(fresh.latch(), {"id": event, "code": "LL_SIGN_IN_NEEDED", "reason": "session_refused",
                                         "since": "2026-12-06"})
        self.assertEqual(fresh.last_sign_in(), "2026-12-01")
        fresh.record_sign_in(date(2026, 12, 8))
        self.assertIsNone(fresh.latch())
        self.assertEqual(fresh.last_sign_in(), "2026-12-08")

    def test_alert_outcome_is_the_newest_record(self) -> None:
        event = self.store.set_latch("LL_WRONG_ACCOUNT", "wrong_account", date(2026, 12, 6))
        self.assertIsNone(self.store.alert_outcome(event))
        self.store.record_alert(event, "pending")  # written before the send: a crash leaves it
        self.assertEqual(self.store.alert_outcome(event), "pending")
        self.store.record_alert(event, "send_failed")
        self.store.record_alert(event, "sent")
        self.assertEqual(self.store.alert_outcome(event), "sent")
        self.assertIsNone(self.store.alert_outcome(event + 1))

    def test_last_alive_day_counts_only_live_sessions(self) -> None:
        self.assertIsNone(self.store.last_alive_day())
        self.store.record_run(date(2026, 12, 3), "run", "keep_alive", None, "LL_OK", None, True)
        self.store.record_run(date(2026, 12, 4), "run", "keep_alive", None, "LL_SIGN_IN_NEEDED", "login_page", False)
        self.store.record_run(date(2026, 12, 5), "run", "latched", None, "LL_SIGN_IN_NEEDED", "login_page", False)
        self.assertEqual(self.store.last_alive_day(), date(2026, 12, 3))

    def test_old_attempts_table_is_left_alone(self) -> None:
        import contextlib
        import sqlite3

        path = self.root / "state" / "courier_state.sqlite3"
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE attempts (id INTEGER PRIMARY KEY, day TEXT, code TEXT)")
            db.execute("INSERT INTO attempts (day, code) VALUES ('2026-12-01', 'LL_LOGIN_FAILED')")
        self.assertIsNone(self.store.latch())
        with contextlib.closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 1)

    def test_no_temporary_files_left(self) -> None:
        self.store.stage("2026-11", "summary", NAME, fake_pdf())
        self.assertFalse([f for f in self.files() if f.endswith(".part")])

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
