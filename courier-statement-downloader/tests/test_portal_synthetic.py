"""Real Chromium against the loopback fake portal, in session mode.

A test harness plays the person: it opens the fake sign-in page once in the
bot's profile folder (the bot's own code never does). Each case then proves an
outcome end to end: the result code, what was filed, whether the run latched
and sent its one alert event, and, for every guard case, that the refused
request never reached the server. Every session token the fake portal issues
holds a canary that must never show in a result, the state file, the staging
folder or an alert event. CI sets COURIER_REQUIRE_BROWSER=1 so a missing
browser fails instead of skipping.
"""

from __future__ import annotations

import contextlib
from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from courier_statement_downloader.config import parse_config
from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.portal import PlaywrightPortal
from courier_statement_downloader.run import run_command
from courier_statement_downloader.store import STATE_FILENAME, StatementStore
from tests.fixtures.fake_files import fake_html, fake_pdf, fake_xlsx
from tests.fixtures.session_fakes import RecordingSender, private_profile
from tests.fixtures.synthetic_portal import (FAKE_ACCOUNT_NAME, OTHER_ACCOUNT_NAME, STORE_KEYS, TELEMETRY_PATHS,
                                             FakeFileStore, Scenario, SyntheticPortal, owner_sign_in,
                                             portal_config)

try:
    import playwright  # noqa: F401
    BROWSER_READY = True
except ImportError:  # pragma: no cover
    BROWSER_READY = False

if not BROWSER_READY and os.environ.get("COURIER_REQUIRE_BROWSER") == "1":  # pragma: no cover
    raise RuntimeError("Playwright is required for the browser tests in CI")

TODAY = date(2026, 12, 6)
EXPORT_WRITE = {"purpose": "statement_export", "method": "POST", "host": "127.0.0.1",
                "path": "/api/statements/export"}
REFRESH_WRITE = {"purpose": "refresh", "method": "POST", "host": "127.0.0.1", "path": "/index.php/",
                 "operations": ["_m=refresh_token"]}
RENEW = "/index.php/?_m=refresh_token"
CORP = "/index.php/?_m=get_corporate"
SHORT = {"step_ms": 1500, "download_ms": 1500}
# For a case whose file never comes: only the wait for the file is short.
NO_FILE = {"step_ms": 30000, "download_ms": 5000}


@unittest.skipUnless(BROWSER_READY, "Playwright not installed (CI requires it)")
class PortalSyntheticTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.sender = RecordingSender()
        self.results: list[str] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def fresh_root(self) -> None:
        self._tmp.cleanup()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.sender = RecordingSender()

    @contextlib.contextmanager
    def session(self, scenario: Scenario, sign_in: bool = True, **overrides):
        """A running fake portal, its config and (by default) the person's sign-in."""

        with SyntheticPortal(scenario) as portal:
            config = parse_config(portal_config(portal, self.root, **overrides))
            if sign_in:
                owner_sign_in(portal, config.profile_dir)
            yield portal, config
            self.assert_no_secrets(portal)

    def run_bot(self, config, command: str = "download", month=None, today=TODAY) -> dict:
        result = dict(run_command(config, command, today=today, month=month, alert_sender=self.sender,
                                  profile=private_profile(config.profile_dir)))
        self.results.append(json.dumps(result))
        return result

    def run_case(self, scenario: Scenario, command: str = "download", month=None, sign_in: bool = True, **overrides):
        with self.session(scenario, sign_in=sign_in, **overrides) as (portal, config):
            result = self.run_bot(config, command, month)
        return portal, result

    def assert_no_secrets(self, portal: SyntheticPortal) -> None:
        """No session token, no account name (ours or another), no other value of
        the profile answer: not in a result, the state file, a filed statement or
        an alert event."""

        places = list(self.results) + [json.dumps(p) for p in self.sender.payloads]
        state = self.root / "state" / STATE_FILENAME
        if state.exists():
            places.append(state.read_bytes().decode("latin-1"))
        places += [name + data.decode("latin-1") for name, data in self.staged().items()]
        for text in places:
            self.assertNotIn("canary-", text)
            for token in portal.tokens_issued:
                self.assertNotIn(token, text)
            for name in (FAKE_ACCOUNT_NAME, OTHER_ACCOUNT_NAME):
                self.assertNotIn(name, text)
                self.assertNotIn(name.lower(), text)

    def staged(self) -> dict[str, bytes]:
        folder = self.root / "staging"
        if not folder.exists():
            return {}
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def filed_rows(self) -> list[tuple]:
        db = self.root / "state" / STATE_FILENAME
        if not db.exists():
            return []
        with contextlib.closing(sqlite3.connect(db)) as connection:
            return connection.execute("SELECT month, kind, filename FROM filed ORDER BY kind").fetchall()

    def latch(self):
        return StatementStore(self.root / "state", self.root / "staging").latch()

    # --- happy paths -------------------------------------------------------

    def test_download_files_both_statements_with_the_saved_sign_in(self) -> None:
        with self.session(Scenario()) as (portal, config):
            result = self.run_bot(config)
            self.assertEqual(result["code"], "LL_OK", result)
            self.assertEqual(result["account"], {"match": True, "masked": "***ltd"})
            self.assertEqual([f["server_month_checked"] for f in result["files"]], [False, False])
            self.assertEqual(self.staged(), {
                "2026-11 Courier statement.pdf": fake_pdf("2026-11"),
                "2026-11 Courier statement breakdown.xlsx": fake_xlsx("2026-11"),
            })
            self.assertEqual(self.filed_rows(), [
                ("2026-11", "breakdown", "2026-11 Courier statement breakdown.xlsx"),
                ("2026-11", "summary", "2026-11 Courier statement.pdf"),
            ])
            self.assertEqual(portal.sign_ins, 1)  # the person's own; the bot never opens the sign-in page
            self.assertEqual(portal.count("POST", "/api/orders"), 0)
            self.assertEqual(result["guard"]["violations"], 0)
            self.assertIsNone(self.latch())

            # second run: already filed, no portal contact at all
            before = len(portal.requests)
            again = self.run_bot(config)
            self.assertEqual(again["code"], "LL_ALREADY_FILED")
            self.assertEqual(len(portal.requests), before)

    def test_list_reports_months_and_downloads_nothing(self) -> None:
        portal, result = self.run_case(Scenario(), command="list")
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual([m["month"] for m in result["months"]], ["2026-11", "2026-10", "2026-09"])
        self.assertEqual(portal.count("GET", "/statements/files/"), 0)
        self.assertEqual(self.staged(), {})

    def test_older_month_by_flag(self) -> None:
        _, result = self.run_case(Scenario(), month="2026-09")
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertIn("2026-09 Courier statement.pdf", self.staged())

    # --- keep-alive and the page's own renewal ---------------------------------

    def test_keep_alive_visits_the_statement_page_only(self) -> None:
        with self.session(Scenario(refresh="ok")) as (portal, config):
            before = len(portal.requests)
            result = self.run_bot(config, "keep-alive")
            self.assertEqual((result["code"], result["action"]), ("LL_OK", "keep_alive"), result)
            visit = portal.requests[before:]
            self.assertEqual({(m, p) for m, p in visit}, {
                ("GET", "/settings/statements"), ("POST", RENEW), ("GET", CORP),
                ("GET", "/index.php/?_m=banner"), ("GET", "/index.php/?_m=statement_list")})
            self.assertEqual([m for m, _ in visit].count("POST"), 1)  # the renewal and no other write
            self.assertEqual(portal.count("GET", "/statements/files/"), 0)
            self.assertEqual(self.staged(), {})
            self.assertNotIn("months", result)

    def test_renewed_sign_in_reaches_the_profile(self) -> None:
        # The fake portal accepts only its newest token: a second visit passes
        # only if the token the page renewed in the first was saved to the profile.
        with self.session(Scenario(refresh="ok")) as (portal, config):
            first = self.run_bot(config, "keep-alive")
            second = self.run_bot(config, "keep-alive")
            self.assertEqual((first["code"], second["code"]), ("LL_OK", "LL_OK"), (first, second))
            self.assertEqual(len(portal.tokens_issued), 3)  # the sign-in, then one renewal per visit
            self.assertEqual(portal.count("POST", RENEW), 2)

    def test_the_page_may_renew_only_once_per_run(self) -> None:
        portal, result = self.run_case(Scenario(refresh="twice"), command="keep-alive")
        self.assertEqual((result["code"], result.get("reason")), ("LL_SIGN_IN_NEEDED", "refresh_refused"), result)
        self.assertEqual(portal.count("POST", RENEW), 1)
        self.assertEqual(len(self.sender.payloads), 1)

    def test_daily_run_keeps_alive_on_the_first_and_downloads_from_the_second(self) -> None:
        with self.session(Scenario(refresh="ok")) as (portal, config):
            days = [self.run_bot(config, "run", today=date(2026, 12, d)) for d in (1, 1, 2, 2)]
            self.assertEqual([(r["action"], r["code"]) for r in days], [
                ("keep_alive", "LL_OK"), ("none", "LL_NOTHING_DUE"), ("download", "LL_OK"), ("none", "LL_NOTHING_DUE")])
            self.assertEqual(len(self.staged()), 2)
            self.assertEqual(portal.count("GET", "/settings/statements"), 2)

    # --- the session ends: stop at once, latch, one alert ----------------------

    ENDINGS = {
        "redirect to the sign-in page": (Scenario(expiry="redirect_login"), "login_page"),
        "in-page route to the sign-in page": (Scenario(expiry="spa_login"), "login_page"),
        "human check on the page": (Scenario(expiry="human_check"), "human_check"),
        "answer 42401": (Scenario(expiry="api_42401"), "session_refused"),
        "answer HTTP 401": (Scenario(expiry="api_401"), "session_refused"),
        "signed-out page": (Scenario(expiry="signed_out"), "no_session"),
        "page server error": (Scenario(expiry="server_error"), "unexpected_response"),
        "signed-in page never shows": (Scenario(expiry="no_marker"), "unexpected_response"),
        "needed answer fails": (Scenario(expiry="api_needed_other"), "unexpected_response"),
        "renewal expired 10001": (Scenario(refresh="10001"), "session_refused"),
        "renewal expired 10004": (Scenario(refresh="10004"), "session_refused"),
        "renewal refused": (Scenario(refresh="bad"), "refresh_refused"),
        "renewal server error": (Scenario(refresh="http_500"), "refresh_refused"),
    }

    def test_every_way_a_session_ends_stops_with_one_alert(self) -> None:
        for name, (scenario, reason) in self.ENDINGS.items():
            with self.subTest(ending=name):
                self.fresh_root()
                with self.session(scenario, timeouts=SHORT) as (portal, config):
                    result = self.run_bot(config)
                    self.assertEqual((result["code"], result.get("reason")), ("LL_SIGN_IN_NEEDED", reason), result)
                    self.assertEqual(result["alert"], "sent")
                    self.assertEqual(portal.count("GET", "/statements/files/"), 0)
                    self.assertEqual(portal.sign_ins, 1)
                    self.assertEqual(self.staged(), {})
                    self.assertEqual(self.latch()["reason"], reason)
                    [event] = self.sender.payloads
                    self.assertEqual((event["code"], event["reason"], event["since"], event["account"],
                                      event["portal"]), ("LL_SIGN_IN_NEEDED", reason, "2026-12-06", "***ltd",
                                                         "Courier"))
                    # latched: the next runs never contact the portal and send nothing
                    before = len(portal.requests)
                    for _ in range(2):
                        again = self.run_bot(config, "run")
                        self.assertEqual((again["code"], again["action"]), ("LL_SIGN_IN_NEEDED", "latched"))
                    self.assertEqual(len(portal.requests), before)
                    self.assertEqual(len(self.sender.payloads), 1)

    def test_a_revoked_session_is_seen_as_the_sign_in_page(self) -> None:
        with self.session(Scenario()) as (portal, config):
            portal.token = ""  # the portal ends the session on its side
            result = self.run_bot(config, "keep-alive")
            self.assertEqual((result["code"], result["reason"]), ("LL_SIGN_IN_NEEDED", "login_page"), result)
            self.assertEqual(portal.sign_ins, 1)

    def test_a_failing_widget_does_not_stop_the_run(self) -> None:
        _, result = self.run_case(Scenario(expiry="api_other"))
        self.assertEqual(result["code"], "LL_OK", result)

    def test_no_saved_sign_in_opens_no_browser(self) -> None:
        portal, result = self.run_case(Scenario(), sign_in=False)
        self.assertEqual((result["code"], result["reason"]), ("LL_SIGN_IN_NEEDED", "no_session"), result)
        self.assertEqual(portal.requests, [])
        self.assertEqual(len(self.sender.payloads), 1)

    def test_wrong_account_stops_without_showing_the_account(self) -> None:
        portal, result = self.run_case(Scenario(account_name=OTHER_ACCOUNT_NAME))
        self.assertEqual(result["code"], "LL_WRONG_ACCOUNT", result)
        self.assertNotIn("account", result)
        self.assertNotIn(OTHER_ACCOUNT_NAME, json.dumps(result))
        self.assertEqual(self.sender.payloads[0]["reason"], "wrong_account")
        self.assertEqual(portal.count("GET", "/statements/files/"), 0)
        self.assertEqual(self.staged(), {})

    def test_a_new_sign_in_ends_the_latch_and_catches_up(self) -> None:
        with self.session(Scenario(expiry="redirect_login")) as (portal, config):
            self.assertEqual(self.run_bot(config, "run")["code"], "LL_SIGN_IN_NEEDED")
            portal.scenario.expiry = ""
            owner_sign_in(portal, config.profile_dir)
            StatementStore(config.state_dir, config.staging_dir).record_sign_in(TODAY)
            result = self.run_bot(config, "run")
            self.assertEqual((result["code"], result["action"]), ("LL_OK", "download"), result)
            self.assertEqual(len(self.staged()), 2)
            self.assertEqual(len(self.sender.payloads), 1)

    # --- statement page outcomes ------------------------------------------

    def test_month_not_listed_yet(self) -> None:
        _, result = self.run_case(Scenario(months=("2026-10", "2026-09")))
        self.assertEqual(result["code"], "LL_NOT_YET_AVAILABLE")
        self.assertFalse(result["alert_due"])
        self.assertEqual(self.staged(), {})
        self.assertIsNone(self.latch())

    def test_layout_drift_fails_closed(self) -> None:
        _, result = self.run_case(Scenario(drift=True), timeouts=SHORT)
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT")
        self.assertEqual(self.staged(), {})
        self.assertEqual(result["drift"]["key"], "no statement rows")
        self.assertEqual(result["drift"]["selectors"]["statement_row"], {"matched": 0, "visible": 0})
        self.assertIsNone(self.latch())

    # --- the account check: the portal's own profile answer ----------------

    def test_keep_alive_checks_the_account_from_the_profile_answer(self) -> None:
        portal, result = self.run_case(Scenario(), command="keep-alive")
        self.assertEqual((result["code"], result["action"]), ("LL_OK", "keep_alive"), result)
        self.assertEqual(result["account"], {"match": True, "masked": "***ltd"})
        self.assertEqual(portal.count("GET", CORP), 1)

    def test_profile_answer_for_another_account_stops_before_any_download(self) -> None:
        for name, scenario in {
            "another name": Scenario(account_name=OTHER_ACCOUNT_NAME),
            "a second answer differs": Scenario(corporate="twice_differ"),
        }.items():
            for command in ("keep-alive", "download"):
                with self.subTest(case=name, command=command):
                    self.fresh_root()
                    portal, result = self.run_case(scenario, command=command, timeouts=SHORT)
                    self.assertEqual(result["code"], "LL_WRONG_ACCOUNT", result)
                    self.assertNotIn("account", result)
                    self.assertEqual(result["alert"], "sent")
                    self.assertEqual(self.latch()["code"], "LL_WRONG_ACCOUNT")
                    self.assertEqual(portal.count("GET", "/statements/files/"), 0)
                    self.assertEqual(self.staged(), {})

    def test_profile_answer_that_ends_the_session_wins(self) -> None:
        portal, result = self.run_case(Scenario(corporate="ret_10001"), command="keep-alive", timeouts=SHORT)
        self.assertEqual((result["code"], result.get("reason")), ("LL_SIGN_IN_NEEDED", "session_refused"), result)
        self.assertEqual(self.latch()["reason"], "session_refused")
        self.assertEqual(len(self.sender.payloads), 1)

    def test_missing_or_unusable_account_field_is_drift_with_a_count_only_note(self) -> None:
        seen = {"operation_seen": 1, "ret_zero": 0, "field_present": False, "field_type": "missing",
                "keys_at": "", "data_keys": [], "other_keys": 0}
        cases = {
            "no profile call": ("none", {**seen, "operation_seen": 0}),
            "name only in another answer": ("elsewhere", {**seen, "operation_seen": 0}),
            "answer not ret 0": ("ret_other", seen),
            "answer too large": ("oversized", seen),
            "field missing": ("field_missing", {**seen, "ret_zero": 1, "keys_at": "data",
                                                "data_keys": ["corp_id", "im_token"]}),
            "field an object": ("field_object", {**seen, "ret_zero": 1, "field_present": True,
                                                 "field_type": "object", "keys_at": "data.corp_name",
                                                 "data_keys": ["en"]}),
        }
        for name, (mode, note) in cases.items():
            for command in ("keep-alive", "download"):
                with self.subTest(case=name, command=command):
                    self.fresh_root()
                    portal, result = self.run_case(Scenario(corporate=mode), command=command, timeouts=SHORT)
                    self.assertEqual((result["code"], result["drift"]["key"]), ("LL_LAYOUT_DRIFT", "account_source"),
                                     result)
                    self.assertEqual(result["drift"]["account_source"], note)
                    self.assertEqual(result["drift"]["selectors"]["logged_in"], {"matched": 1, "visible": 1})
                    self.assertIsNone(self.latch())  # a drift never latches and sends no email
                    self.assertEqual(self.sender.payloads, [])
                    self.assertEqual(portal.count("GET", "/statements/files/"), 0)
                    self.assertEqual(self.staged(), {})

    def test_download_button_drift_prints_the_statement_counts(self) -> None:
        _, result = self.run_case(Scenario(), selectors={"summary_download": "button.missing"}, timeouts=SHORT)
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT", result)
        self.assertEqual(result["drift"]["key"], "summary_download")
        self.assertEqual(result["drift"]["selectors"]["statement_row"], {"matched": 3, "visible": 3})
        self.assertNotIn("button.missing", json.dumps(result))

    def test_browser_context_uses_singapore_english_and_time(self) -> None:
        with self.session(Scenario()) as (portal, config):
            before = len(portal.languages)  # the person's own sign-in window is not the bot
            with PlaywrightPortal(config, config.build_guard()) as browser:
                browser.open_session()
                seen = browser._page.evaluate(
                    "() => [navigator.language, Intl.DateTimeFormat().resolvedOptions().timeZone]")
            self.assertEqual(seen, ["en-SG", "Asia/Singapore"])
            bot = portal.languages[before:]
            self.assertTrue(bot and all(h.startswith("en-SG") for h in bot), bot)

    def test_invalid_file_files_nothing(self) -> None:
        _, result = self.run_case(Scenario(files={"summary-2026-11": fake_html()}))
        self.assertEqual((result["code"], result["detail"]), ("LL_FILE_INVALID", "not a valid summary file"))
        self.assertEqual(self.staged(), {})
        self.assertEqual(self.filed_rows(), [])

    # --- guard: refused requests never reach the server -------------------

    def test_order_post_fired_by_page_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(post_order_on_load=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(portal.count("POST", "/api/orders"), 0)
        self.assertEqual(self.staged(), {})
        self.assertIsNone(self.latch())

    def test_bot_clicking_order_button_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(), selectors={"summary_download": "button.row-order"},
                                       timeouts=NO_FILE)
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(portal.count("POST", "/api/orders"), 0)
        self.assertEqual(self.staged(), {})

    def test_navigation_to_top_up_page_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(), selectors={"summary_download": "a.row-topup"},
                                       timeouts={"step_ms": 3000, "download_ms": 1500})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(portal.count("GET", "/wallet"), 0)

    def test_in_page_route_change_to_orders_is_refused(self) -> None:
        _, result = self.run_case(Scenario(pushstate_on_load=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(self.staged(), {})

    def test_unknown_write_is_refused_and_quiet_list_keeps_it_refused(self) -> None:
        portal, result = self.run_case(Scenario(telemetry_on_load=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(portal.count("POST", "/api/telemetry"), 0)
        stop = StatementStore(self.root / "state", self.root / "staging").last_guard_stop()
        self.assertEqual([(r["reason"], r["method"], r["host"], r["path"]) for r in stop["requests"]],
                         [("write_not_allowed", "POST", "{n}.{n}.{n}.{n}", "/api/telemetry")])  # host digits masked

        self.fresh_root()
        quiet = {"quiet_writes": [{"purpose": "ignored", "method": "POST", "host": "127.0.0.1",
                                   "path": "/api/telemetry"}]}
        portal, result = self.run_case(Scenario(telemetry_on_load=True), guard=quiet)
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(portal.count("POST", "/api/telemetry"), 0)
        self.assertIn("quiet_refused", {r["reason"] for r in result["guard"]["refused"]})

    def test_websocket_is_taken_by_the_guard(self) -> None:
        # Chromium itself also blocks a loopback socket from these pages, so the
        # server count alone proves nothing: the guard must have taken the socket.
        # (Not connecting it onward is checked in test_portal_wiring.)
        portal, result = self.run_case(Scenario(websocket_on_load=True))
        self.assertEqual(result["code"], "LL_OK", result)
        taken = [r for r in result["guard"]["refused"] if r["reason"] == "websocket_refused"]
        self.assertEqual([(r["host"], r["path"]) for r in taken], [("127.0.0.1", "/ws")])
        self.assertEqual(portal.count("GET", "/ws"), 0)

    def test_download_redirect_to_orders_is_refused_before_it_is_sent(self) -> None:
        portal, result = self.run_case(Scenario(redirect_downloads=True),
                                       timeouts={"step_ms": 3000, "download_ms": 1500})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("GET", "/orders"), 0)
        self.assertEqual(self.staged(), {})

    def test_order_body_posted_to_the_renewal_path_is_refused(self) -> None:
        # The page's one renewal is open for the visit; a second POST to that path,
        # whatever its body, is refused before it is sent.
        portal, result = self.run_case(Scenario(refresh="ok", order_to_refresh_path=True))
        self.assertEqual(result["code"], "LL_SIGN_IN_NEEDED", result)
        self.assertEqual(result["reason"], "refresh_refused")
        self.assertEqual(portal.count("POST", RENEW), 1)
        self.assertEqual(self.staged(), {})

    def test_renewal_redirected_to_an_order_path_is_never_resent(self) -> None:
        portal, result = self.run_case(Scenario(refresh="ok", refresh_redirect_to_orders=True))
        self.assertEqual(result["code"], "LL_SIGN_IN_NEEDED", result)
        self.assertEqual(portal.count("POST", "/api/orders"), 0)
        self.assertIn("write_redirect_refused", {r["reason"] for r in result["guard"]["refused"]})

    def test_popup_to_top_up_page_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(popup_on_load=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("GET", "/wallet"), 0)

    def test_service_worker_cannot_register(self) -> None:
        portal, result = self.run_case(Scenario(service_worker_on_load=True))
        self.assertEqual(result["code"], "LL_OK", result)
        # Blocked registration never fetches the worker script.
        self.assertEqual(portal.count("GET", "/sw.js"), 0)

    def test_refusal_during_a_download_that_completes_is_caught(self) -> None:
        _, result = self.run_case(Scenario(refused_post_on_download=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(self.staged(), {})
        # The portal step itself must refuse to hand the file back.
        self.fresh_root()
        with self.session(Scenario(refused_post_on_download=True)) as (portal, config):
            guard = config.build_guard()
            with PlaywrightPortal(config, guard) as browser:
                browser.open_session()
                browser.list_statements()
                with self.assertRaises(CourierError) as caught:
                    browser.download("2026-11", "summary")
            self.assertEqual(caught.exception.code, "LL_GUARD_BLOCKED")
            self.assertEqual(portal.count("POST", "/api/unknown-write"), 0)

    # --- the human-check SDK preload ------------------------------------------

    def test_refused_human_check_sdk_preload_does_not_stop_the_run(self) -> None:
        # The app preloads the hCaptcha SDK script (three times, as seen live). The guard refuses
        # every load, so no script runs and no challenge can show; the run goes on.
        for command, files in (("keep-alive", 0), ("download", 2)):
            with self.subTest(command=command):
                self.fresh_root()
                _, result = self.run_case(Scenario(human_check_load="sdk_script"), command=command)
                self.assertEqual(result["code"], "LL_OK", result)
                self.assertEqual(result["account"], {"match": True, "masked": "***ltd"})
                self.assertEqual(result["guard"]["captcha_script_refused"], 3)
                self.assertEqual(result["guard"]["violations"], 0)
                self.assertEqual([(r["reason"], r["host"], r["path"], r["count"]) for r in result["guard"]["refused"]],
                                 [("captcha_script_refused", "js.hcaptcha.com", "/{n}/api.js", 3)])
                self.assertEqual(len(self.staged()), files)
                self.assertIsNone(self.latch())
                self.assertEqual(self.sender.payloads, [])

    HUMAN_CHECK_STOPS = {
        "challenge frame after the refused script": "sdk_script_then_frame",
        "another path on the script host": "other_sdk_path",
        "the script URL fetched, not loaded as a script": "sdk_url_by_fetch",
        "another bot-check host's script": "other_check_script",
    }

    def test_any_other_human_check_request_still_stops(self) -> None:
        for name, load in self.HUMAN_CHECK_STOPS.items():
            with self.subTest(case=name):
                self.fresh_root()
                with self.session(Scenario(human_check_load=load), timeouts=SHORT) as (portal, config):
                    result = self.run_bot(config)
                    self.assertEqual((result["code"], result.get("reason")), ("LL_SIGN_IN_NEEDED", "human_check"),
                                     result)
                    self.assertEqual(result["alert"], "sent")
                    self.assertEqual(portal.count("GET", "/statements/files/"), 0)
                    self.assertEqual(self.staged(), {})
                    self.assertEqual(self.latch()["reason"], "human_check")

    # Every other stop, with the refused SDK script on the same page.
    STOPS_WITH_SDK_SCRIPT = {
        "redirect to the sign-in page": (dict(expiry="redirect_login"), "LL_SIGN_IN_NEEDED", "login_page"),
        "in-page route to the sign-in page": (dict(expiry="spa_login"), "LL_SIGN_IN_NEEDED", "login_page"),
        "human check on the page": (dict(expiry="human_check"), "LL_SIGN_IN_NEEDED", "human_check"),
        "answer 42401": (dict(expiry="api_42401"), "LL_SIGN_IN_NEEDED", "session_refused"),
        "answer 42402": (dict(expiry="api_42402"), "LL_SIGN_IN_NEEDED", "session_refused"),
        "answer HTTP 401": (dict(expiry="api_401"), "LL_SIGN_IN_NEEDED", "session_refused"),
        "answer HTTP 403": (dict(expiry="api_403"), "LL_SIGN_IN_NEEDED", "session_refused"),
        "renewal refused": (dict(refresh="bad"), "LL_SIGN_IN_NEEDED", "refresh_refused"),
        "second renewal": (dict(refresh="twice"), "LL_SIGN_IN_NEEDED", "refresh_refused"),
        "order write from the page": (dict(post_order_on_load=True), "LL_GUARD_BLOCKED", "forbidden_action"),
    }

    def test_every_other_stop_still_stops_with_the_sdk_script_refused(self) -> None:
        for name, (fields, code, reason) in self.STOPS_WITH_SDK_SCRIPT.items():
            with self.subTest(case=name):
                self.fresh_root()
                scenario = Scenario(human_check_load="sdk_script", **fields)
                with self.session(scenario, timeouts=SHORT) as (portal, config):
                    result = self.run_bot(config)
                    self.assertEqual(result["code"], code, result)
                    if code == "LL_SIGN_IN_NEEDED":
                        self.assertEqual(result["reason"], reason, result)
                    else:  # a guard block carries no reason in the result; the guard summary has it
                        self.assertGreaterEqual(result["guard"]["violations"], 1, result)
                        self.assertIn(reason, {r["reason"] for r in result["guard"]["refused"]}, result)
                    self.assertEqual(portal.count("GET", "/statements/files/"), 0)
                    self.assertEqual(portal.count("POST", "/api/orders"), 0)
                    self.assertEqual(self.staged(), {})

    # --- quiet telemetry patterns -------------------------------------------

    QUIET = [{"purpose": "ignored", "method": "POST", "host": "127.0.0.1", "path": "/api/v{n}/collect"},
             {"purpose": "ignored", "method": "POST", "host": "127.0.0.1", "path": "/cdn-cgi/rum"},
             {"purpose": "ignored", "method": "POST", "host": "127.0.0.1", "path": "/api/{n}/envelope/"},
             {"purpose": "ignored", "method": "POST", "host": "127.0.0.1",
              "path": "/v{n}/projects/example-app/installations/{id}/authTokens:generate"}]

    def test_quiet_telemetry_patterns_are_refused_without_stopping(self) -> None:
        portal, result = self.run_case(Scenario(telemetry_patterns=True), command="list",
                                       guard={"quiet_writes": self.QUIET})
        self.assertEqual(result["code"], "LL_OK", result)
        for path in TELEMETRY_PATHS:
            self.assertEqual(portal.count("POST", path), 0)
        self.assertEqual({r["reason"] for r in result["guard"]["refused"]}, {"quiet_refused"})

    def test_the_token_request_alone_stops_the_run_when_it_is_not_listed(self) -> None:
        portal, result = self.run_case(Scenario(telemetry_patterns=True), command="list",
                                       guard={"quiet_writes": self.QUIET[:-1]})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual({r["path"].rpartition("/")[2] for r in result["guard"]["refused"]
                          if r["reason"] != "quiet_refused"}, {"authTokens:generate"})
        self.assertEqual(portal.count("POST", TELEMETRY_PATHS[-1]), 0)

    def test_telemetry_without_quiet_entries_stops_the_run(self) -> None:
        _, result = self.run_case(Scenario(telemetry_patterns=True), command="list")
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)

    # --- year picker -------------------------------------------------------

    TWO_YEARS = tuple(f"2026-{m:02d}" for m in range(11, 0, -1)) + tuple(f"2025-{m:02d}" for m in range(12, 0, -1))
    PICKERS = {"select": {"year_picker": "#year"},
               "combobox": {"year_picker": "#year-box", "year_option": 'role=option[name="{year}"]'}}

    def test_month_name_rows_take_the_year_from_the_picker(self) -> None:
        for kind, selectors in self.PICKERS.items():
            with self.subTest(picker=kind):
                self.fresh_root()
                _, result = self.run_case(Scenario(year_picker=kind, months=self.TWO_YEARS), command="list",
                                          selectors=selectors)
                self.assertEqual(result["code"], "LL_OK", result)
                self.assertEqual([m["month"] for m in result["months"]], list(self.TWO_YEARS))

    def test_download_switches_to_the_months_year(self) -> None:
        for kind, selectors in self.PICKERS.items():
            with self.subTest(picker=kind):
                self.fresh_root()
                _, result = self.run_case(Scenario(year_picker=kind, months=self.TWO_YEARS), month="2025-11",
                                          selectors=selectors)
                self.assertEqual(result["code"], "LL_OK", result)
                self.assertEqual(self.staged()["2025-11 Courier statement.pdf"], fake_pdf("2025-11"))

    def test_one_year_only_lists_what_is_there(self) -> None:
        months = tuple(f"2026-{m:02d}" for m in range(11, 0, -1))
        _, result = self.run_case(Scenario(year_picker="select", months=months), command="list",
                                  selectors=self.PICKERS["select"])
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual([m["month"] for m in result["months"]], list(months))

    def test_dated_row_outside_the_pickers_year_is_drift(self) -> None:
        months = tuple(f"2026-{m:02d}" for m in range(11, 0, -1))
        _, result = self.run_case(Scenario(year_picker="select", months=months, stray_dated_row="2025-12"),
                                  command="list", selectors=self.PICKERS["select"])
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT", result)

    def test_month_name_rows_without_a_picker_are_drift(self) -> None:
        _, result = self.run_case(Scenario(year_picker="select", months=self.TWO_YEARS), command="list")
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT", result)

    # --- server-named browser download ----------------------------------

    def test_server_named_download_is_filed_under_our_name(self) -> None:
        portal, result = self.run_case(Scenario(blob_download=True))
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(sorted(self.staged()), ["2026-11 Courier statement breakdown.xlsx",
                                                 "2026-11 Courier statement.pdf"])
        self.assertEqual(portal.count("GET", "/statements/files/"), 0)
        self.assertEqual([f["server_month_checked"] for f in result["files"]], [True, True])
        for text in (json.dumps(result), *self.staged()):
            self.assertNotIn("Statement_en", text)
            self.assertNotIn("00000999", text)

    def test_server_name_for_another_month_files_nothing(self) -> None:
        _, result = self.run_case(Scenario(blob_download=True, server_name_month="2026-10"))
        self.assertEqual((result["code"], result["detail"]), ("LL_FILE_INVALID", "statement month mismatch"), result)
        self.assertEqual(self.staged(), {})

    def test_server_name_ending_in_another_month_files_nothing(self) -> None:
        _, result = self.run_case(Scenario(blob_download=True, server_name_to_month="2026-12"))
        self.assertEqual(result["code"], "LL_FILE_INVALID", result)
        self.assertEqual(self.staged(), {})

    def test_browser_copy_of_each_download_is_deleted(self) -> None:
        from playwright.sync_api import Download

        original = Download.delete
        left_behind: list[bool] = []

        def delete_and_look(download) -> None:
            path = download.path()
            original(download)
            left_behind.append(os.path.exists(path))

        for scenario in (Scenario(), Scenario(blob_download=True)):
            with self.subTest(blob=scenario.blob_download):
                self.fresh_root()
                left_behind.clear()
                with mock.patch.object(Download, "delete", delete_and_look):
                    _, result = self.run_case(scenario)
                self.assertEqual(result["code"], "LL_OK", result)
                self.assertEqual(left_behind, [False, False])

    # --- slow statement files -------------------------------------------

    SUMMARY = "summary-2026-11"

    def test_a_slow_statement_file_is_still_filed(self) -> None:
        cases = {
            # The file takes longer than one page step, well inside the download limit.
            "slower than a page step": (Scenario(answer_late_ms={self.SUMMARY: 4500}),
                                        {"step_ms": 3500, "download_ms": 15000}),
            "slower than a page step, made in the page": (
                Scenario(blob_download=True, answer_late_ms={self.SUMMARY: 4500}),
                {"step_ms": 3500, "download_ms": 15000}),
            # Late twice, as on a busy PC: together over the download limit, each step well inside it.
            "asked late, then slow": (Scenario(ask_late_ms=4500, answer_late_ms={self.SUMMARY: 4500}),
                                      {"step_ms": 5000, "download_ms": 7500}),
            # The click starts the page load itself: the click must not wait for the file under its own limit.
            "loaded by the click itself": (Scenario(ask_in_click=True, answer_late_ms={self.SUMMARY: 4500}),
                                           {"step_ms": 3500, "download_ms": 15000}),
        }
        for name, (scenario, timeouts) in cases.items():
            with self.subTest(case=name):
                self.fresh_root()
                _, result = self.run_case(scenario, timeouts=timeouts)
                self.assertEqual(result["code"], "LL_OK", result)
                self.assertEqual(self.staged()["2026-11 Courier statement.pdf"], fake_pdf("2026-11"))
                self.assertEqual(len(self.staged()), 2)

    def test_a_page_that_freezes_as_the_bot_clicks_is_waited_for(self) -> None:
        # A busy PC can stop the browser for seconds. The real limits (30 and 60 seconds) sit that out, so the
        # fake portal's config must not set tighter ones by default.
        portal, result = self.run_case(Scenario(freeze_ms=6500))
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(len(self.staged()), 2)

    def test_a_file_that_does_not_come_in_time_is_a_failed_download_not_a_changed_page(self) -> None:
        # "asked later": the request is still open when the wait since the click is over.
        cases = {"a file link": (Scenario(), "file did not come"),
                 "made in the page": (Scenario(blob_download=True), "request not answered"),
                 "made in the page, asked later": (Scenario(blob_download=True, ask_late_ms=500),
                                                   "request not answered")}
        for name, (scenario, detail) in cases.items():
            with self.subTest(case=name):
                self.fresh_root()
                scenario.answer_late_ms = {self.SUMMARY: 30000}
                _, result = self.run_case(scenario, timeouts=NO_FILE)
                self.assertEqual((result["code"], result.get("detail")), ("LL_FILE_INVALID", detail), result)
                # Not known to be the file's own request: the page's counts say whether it still looks the same.
                self.assertEqual("drift" in result, detail == "request not answered", result)
                if "drift" in result:
                    self.assertEqual(result["drift"]["key"], detail)
                    self.assertEqual(result["drift"]["selectors"]["summary_download"], {"matched": 3, "visible": 3})
                self.assertEqual(self.staged(), {})
                self.assertEqual(self.filed_rows(), [])
                self.assertIsNone(self.latch())
                self.assertEqual(self.sender.payloads, [])

    def test_a_click_that_asks_for_no_file_is_a_changed_page(self) -> None:
        portal, result = self.run_case(Scenario(), selectors={"summary_download": "td.month"}, timeouts=NO_FILE)
        self.assertEqual((result["code"], result["drift"]["key"]),
                         ("LL_LAYOUT_DRIFT", "download did not start"), result)
        self.assertEqual(portal.count("GET", "/statements/files/"), 0)
        self.assertEqual(self.staged(), {})

    # --- export write: open only inside one download -------------------

    def test_export_write_is_allowed_once_inside_each_download(self) -> None:
        portal, result = self.run_case(Scenario(export_on_download=1),
                                       guard={"writes": [REFRESH_WRITE, EXPORT_WRITE]})
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(portal.count("POST", "/api/statements/export"), 2)  # summary + breakdown
        self.assertEqual(result["guard"]["violations"], 0)
        self.assertEqual(len(self.staged()), 2)

    def test_export_write_outside_a_download_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(export_on_load=True, export_on_download=1),
                                       guard={"writes": [REFRESH_WRITE, EXPORT_WRITE]})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/api/statements/export"), 0)
        self.assertIn("write_step_closed", {r["reason"] for r in result["guard"]["refused"]})
        self.assertEqual(self.staged(), {})

    def test_second_export_write_in_one_download_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(export_on_download=2),
                                       guard={"writes": [REFRESH_WRITE, EXPORT_WRITE]},
                                       timeouts={"step_ms": 3000, "download_ms": 3000})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/api/statements/export"), 1)
        self.assertEqual(self.staged(), {})

    def test_export_step_closes_when_its_download_ends(self) -> None:
        # A download with no export leaves its step unused; an export sent
        # after that download must still be refused.
        with self.session(Scenario(), guard={"writes": [REFRESH_WRITE, EXPORT_WRITE]}) as (portal, config):
            guard = config.build_guard()
            with PlaywrightPortal(config, guard) as browser:
                browser.open_session()
                browser.list_statements()
                browser.download("2026-11", "summary")
                browser._page.evaluate("() => fetch('/api/statements/export', {method: 'POST', body: '{}'})"
                                       ".then(() => 1, () => 0)")
            self.assertEqual(portal.count("POST", "/api/statements/export"), 0)
            self.assertEqual([d.reason for d in guard.violations], ["write_step_closed"])

    # --- statement files on a file store (a pre-signed object URL) --------

    # The live portal sends the browser to an object store whose key starts
    # with "/", so the URL path starts with "//".
    STORE_GUARD = {"download_hosts": ["localhost"], "download_paths": ["//statement/{id}/{id}/{id}/{id}"]}
    STORE_PATHS = sorted("//statement/101/202/303/" + key for key in STORE_KEYS.values())

    def run_store_case(self, headers: str = "attachment", *, popup: bool = False, prefix: str = "//",
                       guard: dict | None = None, **overrides):
        scenario = Scenario(file_store_popup=popup)
        with FakeFileStore(scenario, headers, prefix) as store:
            scenario.file_store = store.urls
            portal, result = self.run_case(scenario, guard=self.STORE_GUARD if guard is None else guard,
                                           **overrides)
        return store, portal, result

    def assert_store_files_filed(self, store: FakeFileStore, result: dict) -> None:
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(result["guard"]["violations"], 0)
        self.assertEqual(self.staged(), {
            "2026-11 Courier statement.pdf": fake_pdf("2026-11"),
            "2026-11 Courier statement breakdown.xlsx": fake_xlsx("2026-11"),
        })
        # The store got the exact "//" path, signed, and never the portal's cookies.
        self.assertEqual(sorted(h["path"] for h in store.hits), self.STORE_PATHS)
        self.assertTrue(all(h["signed"] and not h["cookie"] for h in store.hits), store.hits)

    def test_statement_files_from_a_double_slash_file_store_path(self) -> None:
        store, _, result = self.run_store_case("attachment")
        self.assert_store_files_filed(store, result)

    def test_plain_or_inline_pdf_from_the_file_store_is_still_a_download(self) -> None:
        # A PDF answered without "attachment" would open in the browser's viewer.
        for headers in ("plain", "inline"):
            with self.subTest(headers=headers):
                self.fresh_root()
                store, _, result = self.run_store_case(headers)
                self.assert_store_files_filed(store, result)

    def test_file_store_url_in_a_popup_is_a_download(self) -> None:
        store, _, result = self.run_store_case("plain", popup=True)
        self.assert_store_files_filed(store, result)

    def test_server_file_name_from_the_file_store_is_still_month_checked(self) -> None:
        store, _, result = self.run_store_case("inline_named")
        self.assert_store_files_filed(store, result)
        self.assertEqual([f["server_month_checked"] for f in result["files"]], [True, True])

    def test_triple_slash_file_store_path_is_refused_before_it_is_sent(self) -> None:
        store, _, result = self.run_store_case(prefix="///", timeouts=NO_FILE)
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertIn("page_not_allowed", {r["reason"] for r in result["guard"]["refused"]})
        self.assertEqual(store.hits, [])
        self.assertEqual(self.staged(), {})

    def test_file_store_without_its_config_entries_is_refused_before_it_is_sent(self) -> None:
        store, _, result = self.run_store_case(guard={"download_paths": ["/statements/files/{id}"]},
                                               timeouts=NO_FILE)
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertIn("page_not_allowed", {r["reason"] for r in result["guard"]["refused"]})
        self.assertEqual(store.hits, [])
        self.assertEqual(self.staged(), {})


if __name__ == "__main__":
    unittest.main()
