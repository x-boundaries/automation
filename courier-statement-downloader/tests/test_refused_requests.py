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

    def kept(self, method: str, url: str) -> dict:
        self.run_on([(method, url, False)])
        (request,) = self.store.last_guard_stop()["requests"]
        return request

    def test_digits_in_the_host_name_are_masked(self) -> None:
        self.assertEqual(self.kept("POST", "https://shop-4071.eu2.example.com/v3/ping")["host"],
                         "shop-{n}.eu{n}.example.com")

    def test_a_path_part_that_is_not_a_plain_word_is_masked(self) -> None:
        self.assertEqual(self.kept("POST", "https://api.example.com/v3/widget/index.php/ORD-88/jtan-7/kX9b/")["path"],
                         "/v{n}/widget/index.php/{x}/{x}/{x}/")
        self.assertEqual(self.kept("POST", "https://api.example.com/123/checkEligibility")["path"],
                         "/{n}/checkEligibility")

    def test_the_action_of_a_refused_web_service_request_is_named(self) -> None:
        base = "https://service.example.com/v1/projects/example-courier-app/"
        for sent, kept in (
                ("installations/cExampleInstallation/authTokens:generate", "installations/{x}/authTokens:generate"),
                ("installations/cEx4mple_Inst4ll4tion1/authTokens:revoke", "installations/{x}/authTokens:revoke"),
                ("installations", "installations"),
                ("namespaces/firebase:fetch", "namespaces/firebase:fetch"),
                ("recommendations/list", "recommendations/list"),
                ("accounts:signUp", "accounts:signUp"),
                ("accounts:signInWithIdp", "accounts:signInWithIdp"),
                ("signUp", "signUp"),
                ("lookAt", "lookAt"),
                ("listOfOrders", "listOfOrders"),
                ("logOn", "logOn"),
                ("goTo", "goTo"),
                ("widgets/getById", "widgets/getById")):
            with self.subTest(sent):
                self.assertEqual(self.kept("POST", base + sent)["path"], "/v{n}/projects/{x}/" + kept)

    def test_the_part_after_projects_or_installations_is_always_masked(self) -> None:
        # Each of these would show anywhere else in a path.
        for name in ("projects", "Projects", "installations"):
            for value in ("example", "examplecourier", "example:courier", "exampleSignUp"):
                for slashes in ("/", "//", "///"):
                    with self.subTest(name=name, value=value, slashes=slashes):
                        self.assertEqual(
                            self.kept("POST", f"https://api.example.com/{name}{slashes}{value}/ping/")["path"],
                            f"/{name}{slashes}{{x}}/ping/")

    def test_a_project_name_is_masked_when_the_part_before_it_is_masked_too(self) -> None:
        for before, kept in (("PROJECTS/", "{x}/"), ("PROJECTS//", "{x}//"),
                             ("projects/projects/", "projects/{x}/"), ("projects//projects/", "projects//{x}/")):
            with self.subTest(before):
                self.assertEqual(self.kept("POST", f"https://api.example.com/{before}examplecourier/ping")["path"],
                                 f"/{kept}{{x}}/ping")

    def test_a_two_letter_word_shows_only_when_it_is_a_usual_one_in_an_action_name(self) -> None:
        # Made-up tokens, ids, names and an email: each was masked before "signUp" could show, and still is.
        for part in ("abCdEfGh", "qzUpKvInXw", "upInToByIdOn", "exampleUpX", "exampleInJ", "eXampleUp",
                     "exampleUp7", "ex4mpleIn", "EXAMPLEUp", "exampleUP", "exampleGo", "exampleLiMei",
                     "ExampleInPerson", "Example-In-Person", "example-In-Person",
                     "exampleUp@example.com", "exampleUp%40example",
                     "exampleword:exampleQz", "signUp:signIn:signUp", "exampleOneInTwoByThree",
                     "oneInTwoOnUp", "oneTwoThreeFourFive"):
            with self.subTest(part):
                self.assertEqual(self.kept("POST", f"https://api.example.com/v3/{part}/ping")["path"],
                                 "/v{n}/{x}/ping")

    def test_only_plain_words_show_around_a_colon_or_at_length(self) -> None:
        for part in ("jtan-7:generate", "generate:kX9b", "a1:b2", "one:two:three", ":generate", "generate:",
                     "generate%3Aexample", "abcdefghijklmnopq", "exampleword:exampleword2",
                     "examplewords:examplewords"):   # the last is 25 characters: over 24 never shows
            with self.subTest(part):
                self.assertEqual(self.kept("POST", f"https://api.example.com/v3/{part}/ping")["path"],
                                 "/v{n}/{x}/ping")

    def test_a_stop_kept_by_an_older_version_is_shown_masked_too(self) -> None:
        older = {"category": "write", "reason": "write_not_allowed", "method": "POST", "host": "eu2.example.com",
                 "path": "/v{n}/projects/example-{n}/installations/cEx{n}mpleInst{n}ll/authTokens:generate",
                 "query": "_m=check_trial&jane&city=x", "count": 3}
        self.store.record_run(DAY, "run", "keep_alive", None, "LL_GUARD_BLOCKED", "write_not_allowed", False, [older])
        info = session_info(self.config, today=DAY, profile=self.profile, meter=NoMeter())
        self.assertEqual(info["last_guard_stop"]["requests"], [dict(
            older, host="eu{n}.example.com", path="/v{n}/projects/{x}/installations/{x}/authTokens:generate",
            query="_m=check_trial&{k}&city={v}")])

    def test_a_bare_query_word_is_masked(self) -> None:
        self.assertEqual(self.kept("POST", UNKNOWN_WRITE + "?johntan&city=x&_m=check_trial&jane=")["query"],
                         "{k}&city={v}&_m=check_trial&{k}")

    def test_an_unknown_method_is_masked(self) -> None:
        self.assertEqual(self.kept("JOHNTAN", UNKNOWN_WRITE)["method"], "{m}")
        for method in ("PUT", "PATCH", "DELETE"):
            self.assertEqual(self.kept(method, UNKNOWN_WRITE)["method"], method)

    def test_two_stops_stay_apart_and_the_newest_is_shown(self) -> None:
        self.run_on([("POST", "https://api.example.com/first/ping", False)], date(2026, 12, 21))
        self.run_on([("POST", "https://api.example.com/second/ping", False)] * 2, date(2026, 12, 22))
        stop = self.store.last_guard_stop()
        self.assertEqual((stop["day"], [(r["path"], r["count"]) for r in stop["requests"]]),
                         ("2026-12-22", [("/second/ping", 2)]))

    def test_a_repeat_after_the_cap_is_still_counted(self) -> None:
        flood = [("POST", f"https://api.example.com/{a}/ping", False) for a in "abcdefghijklmnopqrstuvwxy"]
        self.run_on(flood + [flood[0], flood[19], flood[19], flood[24]])
        requests = self.store.last_guard_stop()["requests"]
        self.assertEqual([(r["path"], r["count"]) for r in requests],
                         [(f"/{a}/ping", {"a": 2, "t": 3}.get(a, 1)) for a in "abcdefghijklmnopqrst"])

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
