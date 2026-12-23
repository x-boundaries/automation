"""The stored record of what the guard refused when it stopped a run (#342).

The daily task's printed result is not kept, so the state file must say which
request ended a run: method, host and shape, never a value. Every case goes
through the real run (run_command) and reads the state file. Fake data only.
"""

from __future__ import annotations

import contextlib
from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest

from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.run import run_command
from courier_statement_downloader.session import session_info
from courier_statement_downloader.store import STATE_FILENAME, StatementStore
from tests.fixtures.session_fakes import RecordingSender
from tests.test_run_matrix import Script, ScriptedPortal, config_for, signed_in_profile

DAY = date(2026, 12, 23)
UNKNOWN_WRITE = "https://api.example.com/v3/widget/checkEligibility"


class RefusingPortal(ScriptedPortal):
    """The page sends the given requests while the session opens; the portal then
    stops as the real one does (its check raises the first violation)."""

    def __init__(self, requests, crash: Exception | None = None) -> None:
        super().__init__(Script())
        self.requests = requests
        self.crash = crash

    def open_session(self) -> dict:
        for method, url, navigation in self.requests:
            self.guard.record(self.guard.decide(method, url, navigation=navigation))
        if self.crash:
            raise self.crash
        if self.guard.violations:
            raise CourierError("LL_GUARD_BLOCKED", self.guard.violations[0].reason)
        return super().open_session()


class NoMeter:
    def read(self, profile):
        return None


class RefusedRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = config_for(self.root, keep_alive_only=True)
        self.profile = signed_in_profile(self.root)
        self.store = StatementStore(self.config.state_dir, self.config.staging_dir)
        ScriptedPortal.reset()

    def run_on(self, requests, day: date = DAY, crash: Exception | None = None) -> dict:
        return dict(run_command(self.config, "run", today=day, profile=self.profile,
                                portal_factory=RefusingPortal(requests, crash).factory,
                                alert_sender=RecordingSender()))

    def test_the_next_stop_says_which_request_was_refused(self) -> None:
        result = self.run_on([("POST", UNKNOWN_WRITE + "?_m=check_trial&uid=1234567890123&city=Exampletown", False)])
        self.assertEqual((result["code"], result["action"]), ("LL_GUARD_BLOCKED", "keep_alive"))
        stop = self.store.last_guard_stop()
        self.assertEqual(stop, {
            "day": "2026-12-23", "code": "LL_GUARD_BLOCKED",
            "requests": [{"category": "write", "reason": "write_not_allowed", "method": "POST",
                          "host": "api.example.com", "path": "/v{n}/widget/checkEligibility",
                          "query": "_m=check_trial&uid={v}&city={v}", "count": 1}]})
        info = session_info(self.config, today=DAY, profile=self.profile, meter=NoMeter())
        self.assertEqual(info["last_guard_stop"], stop)

    def test_every_stopping_request_is_kept_once_with_its_count(self) -> None:
        self.run_on([("POST", UNKNOWN_WRITE, False), ("GET", "https://portal.example.com/news", True),
                     ("POST", UNKNOWN_WRITE, False)])
        self.assertEqual([(r["reason"], r["method"], r["count"]) for r in self.store.last_guard_stop()["requests"]],
                         [("write_not_allowed", "POST", 2), ("page_not_allowed", "GET", 1)])

    def test_no_value_reaches_the_state_file(self) -> None:
        self.run_on([
            ("POST", "https://api.example.com/v3/member-77001234/pay?token=canary-tok1&mail=person@example.com", False),
            ("POST", "https://api.example.com/u/person%40example.com/abcdef0123456789abcdef?sig=canary-sig2", False)])
        self.assertEqual(len(self.store.last_guard_stop()["requests"]), 2)
        stored = (self.config.state_dir / STATE_FILENAME).read_bytes().decode("latin-1")
        for value in ("canary-", "77001234", "person", "abcdef0123456789"):
            self.assertNotIn(value, stored)

    def test_a_good_run_keeps_no_refusal_and_the_last_stop_stays_readable(self) -> None:
        refused_read = [("GET", "https://tracker.example.net/t.js", False)]  # never stops a run
        self.assertEqual(self.run_on(refused_read, date(2026, 12, 22))["code"], "LL_OK")
        self.assertIsNone(self.store.last_guard_stop())
        self.run_on([("POST", UNKNOWN_WRITE, False)])
        self.assertEqual(self.run_on(refused_read, date(2026, 12, 24))["code"], "LL_OK")
        self.assertEqual(self.store.last_guard_stop()["day"], "2026-12-23")

    def test_kept_whatever_code_the_run_ends_with(self) -> None:
        self.run_on([("POST", UNKNOWN_WRITE, False)], crash=KeyError("synthetic"))
        stop = self.store.last_guard_stop()
        self.assertEqual((stop["code"], len(stop["requests"])), ("LL_UNEXPECTED_ERROR", 1))

    def test_a_flood_of_different_requests_is_capped(self) -> None:
        self.run_on([("POST", f"https://api.example.com/{a}{b}/x", False)
                     for a in "abcdefghijklmnopqrstuvwxyz" for b in "abc"])
        self.assertEqual(len(self.store.last_guard_stop()["requests"]), 20)

    def test_a_state_file_from_before_this_record_is_upgraded_in_place(self) -> None:
        self.store.record_run(date(2026, 12, 22), "run", "keep_alive", None, "LL_OK", None, True)
        with contextlib.closing(sqlite3.connect(self.config.state_dir / STATE_FILENAME)) as db, db:
            db.execute("DROP TABLE refused_requests")
        self.assertIsNone(self.store.last_guard_stop())
        self.assertEqual(self.run_on([("POST", UNKNOWN_WRITE, False)])["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(self.store.last_guard_stop()["day"], "2026-12-23")
        self.assertEqual(self.store.last_alive_day(), date(2026, 12, 22))


if __name__ == "__main__":
    unittest.main()
