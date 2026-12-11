"""Real Chromium against the loopback fake portal.

Each case proves an outcome end to end: the result code, what was filed and,
for every guard case, that the refused request never reached the server.
CI sets COURIER_REQUIRE_BROWSER=1 so a missing browser fails instead of skipping.
"""

from __future__ import annotations

import contextlib
import copy
from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid

from courier_statement_downloader.config import parse_config
from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.portal import Credentials, PlaywrightPortal
from courier_statement_downloader.run import PASSWORD_VARIABLE, USERNAME_VARIABLE, run_command
from courier_statement_downloader.store import STATE_FILENAME
from tests.fixtures.fake_files import fake_html, fake_pdf, fake_xlsx
from tests.fixtures.synthetic_portal import Scenario, SyntheticPortal, portal_config

try:
    import playwright  # noqa: F401
    BROWSER_READY = True
except ImportError:  # pragma: no cover
    BROWSER_READY = False

if not BROWSER_READY and os.environ.get("COURIER_REQUIRE_BROWSER") == "1":  # pragma: no cover
    raise RuntimeError("Playwright is required for the browser tests in CI")

TODAY = date(2026, 12, 6)
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
EXPORT_WRITE = {"purpose": "statement_export", "method": "POST", "host": "127.0.0.1",
                "path": "/api/statements/export"}


@unittest.skipUnless(BROWSER_READY, "Playwright not installed (CI requires it)")
class PortalSyntheticTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.username = "canary-user-" + uuid.uuid4().hex + "@example.com"
        self.password = "canary-pass-" + uuid.uuid4().hex

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_case(self, scenario: Scenario, command: str = "download", month=None, **overrides):
        scenario.username = self.username
        scenario.password = self.password
        environ = {USERNAME_VARIABLE: self.username, PASSWORD_VARIABLE: overrides.pop("login_password", self.password),
                   "OTHER": "kept"}
        with SyntheticPortal(scenario) as portal:
            section = overrides.pop("portal_section", None)
            data = portal_config(portal, self.root, **overrides)
            if section:
                data["portal"] = dict(section, base_url=portal.base_url)
            config = parse_config(data)
            result = dict(run_command(config, command, today=TODAY, month=month, environ=environ))
        self.assertNotIn(USERNAME_VARIABLE, environ)
        self.assertNotIn(PASSWORD_VARIABLE, environ)
        self.assert_no_canary(json.dumps(result))
        return portal, result

    def assert_no_canary(self, text: str) -> None:
        self.assertNotIn(self.username, text)
        self.assertNotIn(self.password, text)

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

    # --- happy paths -------------------------------------------------------

    def test_download_files_both_statements_with_one_login(self) -> None:
        portal, result = self.run_case(Scenario())
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual([f["server_month_checked"] for f in result["files"]], [False, False])
        self.assertEqual(self.staged(), {
            "2026-11 Courier statement.pdf": fake_pdf("2026-11"),
            "2026-11 Courier statement breakdown.xlsx": fake_xlsx("2026-11"),
        })
        self.assertEqual(self.filed_rows(), [
            ("2026-11", "breakdown", "2026-11 Courier statement breakdown.xlsx"),
            ("2026-11", "summary", "2026-11 Courier statement.pdf"),
        ])
        self.assertEqual(portal.count("POST", "/api/session"), 1)
        self.assertEqual(portal.count("POST", "/api/orders"), 0)
        self.assertEqual(result["guard"]["violations"], 0)
        # canaries: the login reaches only the login request, nowhere on disk
        self.assertEqual(sum(self.password.encode() in b for b in portal.bodies), 1)
        for name, data in self.staged().items():
            self.assert_no_canary(name)
            self.assertNotIn(self.password.encode(), data)
        self.assertNotIn(self.password.encode(), (self.root / "state" / STATE_FILENAME).read_bytes())

        # second run: already filed, no portal contact at all
        portal2, again = self.run_case(Scenario())
        self.assertEqual(again["code"], "LL_ALREADY_FILED")
        self.assertEqual(portal2.requests, [])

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

    # --- login outcomes ----------------------------------------------------

    def test_wrong_password_is_login_failed_and_not_retried_today(self) -> None:
        scenario = Scenario()
        environ = {USERNAME_VARIABLE: self.username, PASSWORD_VARIABLE: "wrong-" + uuid.uuid4().hex}
        with SyntheticPortal(scenario) as portal:
            data = portal_config(portal, self.root)
            data["portal"] = self.result_portal(portal)
            config = parse_config(data)
            result = run_command(config, "download", today=TODAY, environ=environ)
            self.assertEqual(result["code"], "LL_LOGIN_FAILED")
            self.assertEqual(result["login"]["reason"], "answer_refused")
            self.assertNotIn("drift", result)  # only a layout drift prints the drift block
            again = run_command(config, "download", today=TODAY,
                                environ={USERNAME_VARIABLE: "x@example.com", PASSWORD_VARIABLE: "y"})
            self.assertEqual(again["code"], "LL_LOGIN_FAILED")
            self.assertEqual(portal.count("POST", "/api/session"), 1)

    def test_one_time_code_stops_the_run(self) -> None:
        portal, result = self.run_case(Scenario(otp=True))
        self.assertEqual(result["code"], "LL_OTP_REQUIRED")
        self.assertEqual(self.staged(), {})

    # --- login result: the logged-in marker or the login's own answer (11 Dec) --

    RESULT_RULE = {"field": "result", "success": ["ok"]}

    def result_portal(self, portal=None, rule=None) -> dict:
        """The default portal section plus a login_result rule."""

        return {"base_url": portal.base_url if portal else "", "login_path": "/login",
                "statements_path": "/settings/statements", "login_result": rule or self.RESULT_RULE}

    def assert_login_block(self, result, reason: str, answer, *, shown=()) -> None:
        """shown: the markers that must have a first-seen time; the others stay null."""

        login = result["login"]
        self.assertEqual((login["reason"], login["answer"]), (reason, answer), result)
        self.assertEqual(sorted(login["selectors"]), ["logged_in", "login_error", "otp_marker"])
        for counts in login["selectors"].values():
            self.assertEqual(sorted(counts), ["matched", "visible"])
        first = login["first_seen_ms"]
        self.assertEqual(sorted(first), ["logged_in", "login_error"])
        for key, ms in first.items():
            if key in shown:
                self.assertTrue(isinstance(ms, int) and 0 <= ms <= 60000, first)
            else:
                self.assertIsNone(ms, first)
        if result["code"] != "LL_LAYOUT_DRIFT":
            self.assertNotIn("drift", result)  # the login block only, never a drift block
        self.assertNotIn("Wrong login", json.dumps(result))  # never page text
        self.assertNotIn("No account", json.dumps(result))   # never the answer's message

    def test_alert_shown_before_the_logged_in_page_is_a_login(self) -> None:
        # The live portal's error marker was role=alert: a "signing in" toast
        # matched it before the landing page showed, and the run said refused.
        portal, result = self.run_case(Scenario(toast_then_login=True), command="list",
                                       selectors={"login_error": "role=alert"})
        self.assertEqual(result["code"], "LL_OK", result)
        self.assert_login_block(result, "logged_in_shown", {"status": 200, "fields": {"result": "ok"}},
                                shown=("login_error", "logged_in"))
        self.assertTrue(result["login"]["login_error_shown"])
        first = result["login"]["first_seen_ms"]
        # The toast shows at once; the landing page about 1 s later.
        self.assertLess(first["login_error"], first["logged_in"], first)
        self.assertGreaterEqual(first["logged_in"] - first["login_error"], 500, first)
        self.assertEqual(portal.count("POST", "/api/session"), 1)

    def test_refusing_answer_is_login_failed_without_an_error_on_the_page(self) -> None:
        portal, result = self.run_case(Scenario(silent_refusal=True), command="list",
                                       login_password="wrong-" + uuid.uuid4().hex,
                                       portal_section=self.result_portal())
        self.assertEqual(result["code"], "LL_LOGIN_FAILED", result)
        self.assert_login_block(result, "answer_refused", {"status": 200, "fields": {"result": "fail"}})
        self.assertFalse(result["login"]["login_error_shown"])

    def test_http_401_answer_is_login_failed_without_a_result_rule(self) -> None:
        portal, result = self.run_case(Scenario(silent_refusal=True, refusal_status=401), command="list",
                                       login_password="wrong-" + uuid.uuid4().hex)
        self.assertEqual(result["code"], "LL_LOGIN_FAILED", result)
        self.assert_login_block(result, "answer_refused", {"status": 401, "fields": {"result": "fail"}})

    def test_numeric_result_field_decides_and_masks_everything_else(self) -> None:
        rule = {"field": "ret", "success": [0]}
        portal, result = self.run_case(Scenario(numeric_answer=True, echo_in_answer=True), command="list",
                                       login_password="wrong-" + uuid.uuid4().hex,
                                       portal_section=self.result_portal(rule=rule))
        self.assertEqual(result["code"], "LL_LOGIN_FAILED", result)
        # "code" carries the username in this answer: masked; "msg" is never read.
        self.assert_login_block(result, "answer_refused", {"status": 200, "fields": {"ret": 10012, "code": "{v}"}},
                                shown=("login_error",))
        self.assertTrue(result["login"]["login_error_shown"])

    def test_numeric_result_field_success_lists_statements(self) -> None:
        rule = {"field": "ret", "success": [0]}
        portal, result = self.run_case(Scenario(numeric_answer=True), command="list",
                                       portal_section=self.result_portal(rule=rule))
        self.assertEqual(result["code"], "LL_OK", result)
        self.assert_login_block(result, "logged_in_shown", {"status": 200, "fields": {"ret": 0}}, shown=("logged_in",))

    def test_error_shown_without_a_clear_answer_is_unclear_and_stops_the_day(self) -> None:
        # No result rule and HTTP 200: the page's error alone cannot tell a real
        # refusal from another alert, so the run says unclear, not refused.
        portal, result = self.run_case(Scenario(), command="list", login_password="wrong-" + uuid.uuid4().hex,
                                       timeouts={"step_ms": 1500, "download_ms": 1500})
        self.assertEqual((result["code"], result["exit_status"]), ("LL_LOGIN_UNCLEAR", 20), result)
        self.assert_login_block(result, "error_shown_answer_unclear", {"status": 200, "fields": {"result": "fail"}},
                                shown=("login_error",))
        self.assertEqual(result["login"]["selectors"]["login_error"], {"matched": 1, "visible": 1})
        self.assertNotIn("drift", result)
        again_portal, again = self.run_case(Scenario(), command="list")
        self.assertEqual((again["code"], again["detail"]), ("LL_LOGIN_UNCLEAR", "login stopped earlier today"))
        self.assertNotIn("login", again)
        self.assertEqual(again_portal.requests, [])

    def test_accepted_answer_without_the_logged_in_marker_is_unclear(self) -> None:
        portal, result = self.run_case(Scenario(), command="list", portal_section=self.result_portal(),
                                       selectors={"logged_in": "#not-on-page"},
                                       timeouts={"step_ms": 1500, "download_ms": 1500})
        self.assertEqual(result["code"], "LL_LOGIN_UNCLEAR", result)
        self.assert_login_block(result, "answer_accepted_no_logged_in", {"status": 200, "fields": {"result": "ok"}})

    def test_code_page_after_a_refusing_answer_is_still_a_code_page(self) -> None:
        # The code-page answer is not the success value, so it reads as a
        # refusal; the settle time lets the code field show first.
        portal, result = self.run_case(Scenario(otp=True), command="list", portal_section=self.result_portal())
        self.assertEqual(result["code"], "LL_OTP_REQUIRED", result)
        self.assertEqual(result["login"]["reason"], "code_page_shown")

    def test_bot_check_stops_the_run(self) -> None:
        portal, result = self.run_case(Scenario(captcha=True))
        self.assertEqual(result["code"], "LL_CAPTCHA")
        self.assertEqual(portal.count("POST", "/api/session"), 0)
        self.assertNotIn("drift", result)

    # --- statement page outcomes ------------------------------------------

    def test_month_not_listed_yet(self) -> None:
        _, result = self.run_case(Scenario(months=("2026-10", "2026-09")))
        self.assertEqual(result["code"], "LL_NOT_YET_AVAILABLE")
        self.assertFalse(result["alert_due"])
        self.assertEqual(self.staged(), {})

    def test_layout_drift_fails_closed(self) -> None:
        _, result = self.run_case(Scenario(drift=True), timeouts={"step_ms": 1500, "download_ms": 1500})
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT")
        self.assertEqual(self.staged(), {})
        self.assertEqual(result["drift"]["key"], "no statement rows")
        self.assertEqual(result["drift"]["selectors"]["statement_row"], {"matched": 0, "visible": 0})

    # --- drift diagnostics: key and counts only ------------------------------

    def assert_counts_only(self, result) -> None:
        text = json.dumps(result)
        for selector_text in ("#username", "#password", "#use-password", "#otp-input", "Loading", "Log in"):
            self.assertNotIn(selector_text, text)
        for counts in result["drift"]["selectors"].values():
            self.assertEqual(sorted(counts), ["matched", "visible"])
            self.assertTrue(all(isinstance(n, int) for n in counts.values()), counts)

    def test_login_form_that_never_shows_prints_the_drift_key_and_counts(self) -> None:
        portal, result = self.run_case(Scenario(login_never_shows=True), command="list",
                                       timeouts={"step_ms": 1500, "download_ms": 1500})
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT", result)
        self.assertEqual(result["drift"]["key"], "login form")
        none = {"matched": 0, "visible": 0}
        self.assertEqual(result["drift"]["selectors"], {
            "username": {"matched": 1, "visible": 0}, "password": none, "password_mode": none,
            "submit": none, "otp_marker": none, "login_error": none, "logged_in": none,
        })
        self.assert_counts_only(result)
        self.assertEqual(portal.count("POST", "/api/session"), 0)

    def test_two_username_fields_print_the_selector_key(self) -> None:
        portal, result = self.run_case(Scenario(two_username_fields=True), command="list",
                                       timeouts={"step_ms": 1500, "download_ms": 1500})
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT", result)
        self.assertEqual(result["drift"]["key"], "username")
        self.assertEqual(result["drift"]["selectors"]["username"], {"matched": 2, "visible": 2})
        self.assertEqual(result["drift"]["selectors"]["password"], {"matched": 1, "visible": 1})
        self.assert_counts_only(result)
        self.assertEqual(portal.count("POST", "/api/session"), 0)

    def test_download_button_drift_prints_the_statement_counts(self) -> None:
        portal, result = self.run_case(Scenario(), selectors={"summary_download": "button.dl-missing"})
        self.assertEqual(result["code"], "LL_LAYOUT_DRIFT", result)
        self.assertEqual(result["drift"]["key"], "summary_download")
        selectors = result["drift"]["selectors"]
        self.assertEqual(selectors["summary_download"], {"matched": 0, "visible": 0})
        self.assertEqual(selectors["statement_row"], {"matched": 3, "visible": 3})
        self.assertNotIn("username", selectors)  # statement selectors only
        self.assert_counts_only(result)
        self.assertEqual(portal.count("GET", "/statements/files/"), 0)
        self.assertEqual(self.staged(), {})

    def test_login_stopped_earlier_today_prints_no_drift(self) -> None:
        # A statement page that drifts after the login prints its key; the next
        # run the same day is stopped by the day's record, not by a page, so it
        # prints no drift block.
        overrides = dict(command="list", timeouts={"step_ms": 1500, "download_ms": 1500})
        _, first = self.run_case(Scenario(drift=True), **copy.deepcopy(overrides))
        self.assertEqual((first["code"], first["drift"]["key"]), ("LL_LAYOUT_DRIFT", "no statement rows"), first)
        portal, again = self.run_case(Scenario(drift=True), **copy.deepcopy(overrides))
        self.assertEqual((again["code"], again["detail"]), ("LL_LAYOUT_DRIFT", "login stopped earlier today"))
        self.assertNotIn("drift", again)
        self.assertEqual(portal.requests, [])

    # --- the browser looks like the owner's Chrome -----------------------------

    def test_browser_context_uses_singapore_english_and_time(self) -> None:
        scenario = Scenario(username=self.username, password=self.password)
        with SyntheticPortal(scenario) as portal:
            config = parse_config(portal_config(portal, self.root))
            with PlaywrightPortal(config, config.build_guard(), Credentials(self.username, self.password)) as browser:
                browser._goto(config.login_path)
                seen = browser._page.evaluate(
                    "() => [navigator.language, Intl.DateTimeFormat().resolvedOptions().timeZone]")
        self.assertEqual(seen, ["en-SG", "Asia/Singapore"])
        self.assertTrue(portal.languages and all(h.startswith("en-SG") for h in portal.languages), portal.languages)

    def test_invalid_file_files_nothing(self) -> None:
        _, result = self.run_case(Scenario(files={"summary-2026-11": fake_html()}))
        self.assertEqual(result["code"], "LL_FILE_INVALID")
        self.assertEqual(self.staged(), {})
        self.assertEqual(self.filed_rows(), [])

    # --- guard: refused requests never reach the server -------------------

    def test_order_post_fired_by_page_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(post_order_on_load=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(portal.count("POST", "/api/orders"), 0)
        self.assertEqual(self.staged(), {})

    def test_bot_clicking_order_button_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(), selectors={"summary_download": "button.row-order"})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(portal.count("POST", "/api/orders"), 0)
        self.assertEqual(self.staged(), {})

    def test_navigation_to_top_up_page_is_refused(self) -> None:
        portal, result = self.run_case(
            Scenario(), selectors={"summary_download": "a.row-topup"},
            timeouts={"step_ms": 3000, "download_ms": 1500},
        )
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(portal.count("GET", "/wallet"), 0)

    def test_in_page_route_change_to_orders_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(pushstate_on_load=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(self.staged(), {})

    def test_unknown_write_is_refused_and_quiet_list_keeps_it_refused(self) -> None:
        portal, result = self.run_case(Scenario(telemetry_on_load=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED")
        self.assertEqual(portal.count("POST", "/api/telemetry"), 0)

        self._tmp.cleanup()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        quiet = {"quiet_writes": [{"purpose": "ignored", "method": "POST", "host": "127.0.0.1", "path": "/api/telemetry"}]}
        portal, result = self.run_case(Scenario(telemetry_on_load=True), guard=quiet)
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(portal.count("POST", "/api/telemetry"), 0)
        reasons = {r["reason"] for r in result["guard"]["refused"]}
        self.assertIn("quiet_refused", reasons)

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

    # --- G2 replays: write steps, redirects, popups, workers --------------

    def test_order_body_posted_to_the_login_path_after_login_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(order_body_to_login_path=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/api/session"), 1)  # the bot's own login only
        self.assertFalse([b for b in portal.bodies if b"placeOrder" in b])
        self.assertEqual(self.staged(), {})

    def test_login_redirected_to_an_order_path_is_never_resent(self) -> None:
        portal, result = self.run_case(Scenario(login_redirect_to_orders=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/api/orders"), 0)
        reasons = {r["reason"] for r in result["guard"]["refused"]}
        self.assertIn("write_redirect_refused", reasons)

    def test_popup_to_top_up_page_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(popup_on_load=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("GET", "/wallet"), 0)

    def test_service_worker_cannot_register(self) -> None:
        portal, result = self.run_case(Scenario(service_worker_on_load=True))
        self.assertEqual(result["code"], "LL_OK", result)
        # Blocked registration never fetches the worker script.
        self.assertEqual(portal.count("GET", "/sw.js"), 0)

    def test_code_only_login_page_stops_before_any_login(self) -> None:
        portal, result = self.run_case(Scenario(otp_only=True))
        self.assertEqual(result["code"], "LL_OTP_REQUIRED")
        self.assertEqual(portal.count("POST", "/api/session"), 0)

    def test_unclear_result_after_submit_stops_logins_for_the_day(self) -> None:
        # A code page the config does not recognise (wrong code marker) ends as
        # unclear; the next run the same day must not send another login.
        scenario = Scenario(otp=True, username=self.username, password=self.password)
        with SyntheticPortal(scenario) as portal:
            config = parse_config(portal_config(portal, self.root, selectors={"otp_marker": "#not-on-page"},
                                                timeouts={"step_ms": 1500, "download_ms": 1500}))
            codes = []
            for _ in range(2):
                environ = {USERNAME_VARIABLE: self.username, PASSWORD_VARIABLE: self.password}
                codes.append(run_command(config, "download", today=TODAY, environ=environ)["code"])
            self.assertEqual(codes, ["LL_LOGIN_UNCLEAR", "LL_LOGIN_UNCLEAR"])
            self.assertEqual(portal.count("POST", "/api/session"), 1)
            next_day = run_command(config, "list", today=date(2026, 12, 7),
                                   environ={USERNAME_VARIABLE: self.username, PASSWORD_VARIABLE: self.password})
            self.assertEqual(next_day["code"], "LL_LOGIN_UNCLEAR")
            self.assertEqual(next_day["login"]["reason"], "answer_unclear_nothing_shown")
            self.assertEqual(portal.count("POST", "/api/session"), 2)

    def test_refusal_during_a_download_that_completes_is_caught(self) -> None:
        scenario = Scenario(refused_post_on_download=True, username=self.username, password=self.password)
        _, result = self.run_case(Scenario(refused_post_on_download=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(self.staged(), {})
        # The portal step itself must refuse to hand the file back.
        with SyntheticPortal(scenario) as portal:
            config = parse_config(portal_config(portal, self.root))
            guard = config.build_guard()
            with PlaywrightPortal(config, guard, Credentials(self.username, self.password)) as browser:
                browser.login()
                browser.list_statements()
                with self.assertRaises(CourierError) as caught:
                    browser.download("2026-11", "summary")
            self.assertEqual(caught.exception.code, "LL_GUARD_BLOCKED")
            self.assertEqual(portal.count("POST", "/api/unknown-write"), 0)

    # --- L1c: gateway login pinned by its operation key ------------------

    GATEWAY_LOGIN = {"purpose": "login", "method": "POST", "host": "127.0.0.1", "path": "/index.php/",
                     "operations": ["_m=login"]}

    def gateway_case(self, scenario: Scenario, command: str = "list", **overrides):
        overrides.setdefault("guard", {"writes": [self.GATEWAY_LOGIN]})
        overrides.setdefault("portal_section", self.landing_portal())
        return self.run_case(scenario, command=command, **overrides)

    def test_pinned_gateway_login_lists_statements(self) -> None:
        portal, result = self.gateway_case(Scenario(gateway=True))
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(portal.count("POST", "/index.php/?_m=login"), 1)

    def test_other_gateway_operation_in_the_login_step_is_refused(self) -> None:
        # The decoy carries the username, so a path-only login entry would let it through.
        portal, result = self.gateway_case(Scenario(gateway=True, gateway_decoy=True))
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/index.php/?_m=sync_state"), 0)
        self.assertEqual(self.staged(), {})

    # --- L1c: shape capture ------------------------------------------------

    def test_shape_capture_logs_in_once_and_stops_on_the_landing_page(self) -> None:
        portal, result = self.gateway_case(Scenario(gateway=True), command="capture-shapes", guard={"writes": []})
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(portal.count("POST", "/index.php/"), 1)
        self.assertEqual(portal.count("GET", "/settings/statements"), 0)
        login = [s for s in result["shapes"] if s["reason"] == "allowed_login_capture"]
        self.assertEqual([(s["method"], s["host"], s["path"], s["query"]) for s in login],
                         [("POST", "127.0.0.1", "/index.php/", "_m=login")])
        self.assertIn(("GET", "/", True), {(s["method"], s["path"], s["allowed"]) for s in result["shapes"]
                                          if s["category"] == "navigation"})
        self.assertEqual(self.staged(), {})

    def test_shape_capture_admits_only_one_write(self) -> None:
        # Capture cannot tell a pre-login call carrying the username from the login:
        # it lets the first through and refuses the rest, so the run stops.
        portal, result = self.gateway_case(Scenario(gateway=True, gateway_decoy=True), command="capture-shapes",
                                           guard={"writes": []})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/index.php/"), 1)
        self.assertIn("write_step_closed", {s["reason"] for s in result["shapes"]})

    def test_landing_page_write_after_the_login_ends_the_capture(self) -> None:
        portal, result = self.gateway_case(Scenario(gateway=True, landing_post=True), command="capture-shapes",
                                           guard={"writes": []})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/index.php/?_m=login"), 1)
        self.assertEqual(portal.count("POST", "/index.php/?_m=home_feed"), 0)
        writes = {(s["reason"], s["query"]) for s in result["shapes"] if s["category"] == "write"}
        self.assertEqual(writes, {("allowed_login_capture", "_m=login"), ("write_step_closed", "_m=home_feed")})
        # The day's one login is used: a second capture the same day never opens the portal.
        again, second = self.gateway_case(Scenario(gateway=True), command="capture-shapes", guard={"writes": []})
        self.assertEqual(second["code"], "LL_GUARD_BLOCKED", second)
        self.assertEqual(second["detail"], "login stopped earlier today")
        self.assertEqual(again.requests, [])

    def test_username_never_shows_in_the_shapes(self) -> None:
        # A username with no @ and no digits, sent by the page as the bot types it
        # (before the login step opens), is still masked.
        self.username = "fakebotname"
        portal, result = self.gateway_case(Scenario(gateway=True, username_probe=True), command="capture-shapes",
                                           guard={"writes": []})
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(portal.count("GET", "/api/accounts/fakebotname/status"), 1)
        self.assertIn("/api/accounts/{x}/status", {s["path"] for s in result["shapes"]})
        self.assertNotIn("fakebot", json.dumps(result).lower())

    def test_list_refuses_to_start_without_a_login_entry(self) -> None:
        portal, result = self.gateway_case(Scenario(gateway=True), guard={"writes": []})
        self.assertEqual(result["code"], "LL_CONFIG_INVALID", result)
        self.assertEqual(portal.requests, [])

    def landing_portal(self) -> dict:
        return {"base_url": "", "login_path": "/login", "statements_path": "/settings/statements", "landing_paths": ["/"]}

    # --- L1c: quiet telemetry patterns ---------------------------------------

    QUIET = [{"purpose": "ignored", "method": "POST", "host": "127.0.0.1", "path": "/api/v{n}/collect"},
             {"purpose": "ignored", "method": "POST", "host": "127.0.0.1", "path": "/cdn-cgi/rum"},
             {"purpose": "ignored", "method": "POST", "host": "127.0.0.1", "path": "/api/{n}/envelope/"}]

    def test_quiet_telemetry_patterns_are_refused_without_stopping(self) -> None:
        portal, result = self.run_case(Scenario(telemetry_patterns=True), command="list",
                                       guard={"quiet_writes": self.QUIET})
        self.assertEqual(result["code"], "LL_OK", result)
        for path in ("/api/v2/collect", "/cdn-cgi/rum", "/api/4501/envelope/"):
            self.assertEqual(portal.count("POST", path), 0)
        self.assertEqual({r["reason"] for r in result["guard"]["refused"]}, {"quiet_refused"})

    def test_telemetry_without_quiet_entries_stops_the_run(self) -> None:
        _, result = self.run_case(Scenario(telemetry_patterns=True), command="list")
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)

    # --- L1c: year picker -------------------------------------------------------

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
                listed = [m["month"] for m in result["months"]]
                self.assertEqual(listed[:12], list(self.TWO_YEARS[:12]))
                self.assertEqual(listed, list(self.TWO_YEARS))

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

    def fresh_root(self) -> None:
        self._tmp.cleanup()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    # --- L1c: server-named browser download ----------------------------------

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
        self.assertEqual(result["code"], "LL_FILE_INVALID", result)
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

    # --- export write: open only inside one download -------------------

    def test_export_write_is_allowed_once_inside_each_download(self) -> None:
        portal, result = self.run_case(Scenario(export_on_download=1),
                                       guard={"writes": [*self.login_write(), EXPORT_WRITE]})
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(portal.count("POST", "/api/statements/export"), 2)  # summary + breakdown
        self.assertEqual(result["guard"]["violations"], 0)
        self.assertEqual(len(self.staged()), 2)

    def test_export_write_outside_a_download_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(export_on_load=True, export_on_download=1),
                                       guard={"writes": [*self.login_write(), EXPORT_WRITE]})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/api/statements/export"), 0)
        self.assertIn("write_step_closed", {r["reason"] for r in result["guard"]["refused"]})
        self.assertEqual(self.staged(), {})

    def test_second_export_write_in_one_download_is_refused(self) -> None:
        portal, result = self.run_case(Scenario(export_on_download=2),
                                       guard={"writes": [*self.login_write(), EXPORT_WRITE]},
                                       timeouts={"step_ms": 3000, "download_ms": 3000})
        self.assertEqual(result["code"], "LL_GUARD_BLOCKED", result)
        self.assertEqual(portal.count("POST", "/api/statements/export"), 1)
        self.assertEqual(self.staged(), {})

    def test_export_step_closes_when_its_download_ends(self) -> None:
        # A download with no export leaves its step unused; an export sent
        # after that download must still be refused.
        scenario = Scenario(username=self.username, password=self.password)
        with SyntheticPortal(scenario) as portal:
            config = parse_config(portal_config(portal, self.root,
                                                guard={"writes": [*self.login_write(), EXPORT_WRITE]}))
            guard = config.build_guard()
            with PlaywrightPortal(config, guard, Credentials(self.username, self.password)) as browser:
                browser.login()
                browser.list_statements()
                browser.download("2026-11", "summary")
                browser._page.evaluate("() => fetch('/api/statements/export', {method: 'POST', body: '{}'})"
                                       ".then(() => 1, () => 0)")
            self.assertEqual(portal.count("POST", "/api/statements/export"), 0)
            self.assertEqual([d.reason for d in guard.violations], ["write_step_closed"])

    @staticmethod
    def login_write() -> list[dict]:
        return [{"purpose": "login", "method": "POST", "host": "127.0.0.1", "path": "/api/session",
                 "operations": ["_m=login"]}]

    # --- a run killed between submit and result ------------------------

    def test_login_record_is_written_before_the_submit_click(self) -> None:
        # The click itself is the moment the login can leave the PC, so the
        # record must come first. A spy on the real submit button logs the click.
        order: list[str] = []
        real_single = PlaywrightPortal._single

        def spying_single(portal_self, root, key):
            element = real_single(portal_self, root, key)
            if key != "submit":
                return element

            class ClickSpy:
                def click(self, *args, **kwargs):
                    order.append("click")
                    return element.click(*args, **kwargs)

            return ClickSpy()

        scenario = Scenario(username=self.username, password=self.password)
        with SyntheticPortal(scenario) as portal, mock.patch.object(PlaywrightPortal, "_single", spying_single):
            config = parse_config(portal_config(portal, self.root))
            with PlaywrightPortal(config, config.build_guard(), Credentials(self.username, self.password)) as browser:
                browser.before_submit = lambda: order.append("record")
                browser.login()
        self.assertEqual(order, ["record", "click"])
        self.assertEqual(portal.count("POST", "/api/session"), 1)

    def test_run_killed_after_submit_still_uses_up_the_days_login(self) -> None:
        scenario = Scenario(hang_login=True, username=self.username, password=self.password)
        with SyntheticPortal(scenario) as portal:
            raw = portal_config(portal, self.root, timeouts={"step_ms": 60000, "download_ms": 5000})
            config_file = self.root / "courier.json"
            config_file.write_text(json.dumps(raw), encoding="utf-8")
            environ = dict(os.environ, **{USERNAME_VARIABLE: self.username, PASSWORD_VARIABLE: self.password})
            process = subprocess.Popen(
                [sys.executable, "-m", "courier_statement_downloader", "--config", str(config_file), "list"],
                cwd=PACKAGE_ROOT, env=environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 90
                while (portal.count("POST", "/api/session") < 1 and process.poll() is None
                       and time.monotonic() < deadline):
                    time.sleep(0.1)
                self.assertEqual(portal.count("POST", "/api/session"), 1)
                self.assertIsNone(process.poll())  # submitted, still waiting for the result
            finally:
                process.kill()  # TerminateProcess on Windows: no cleanup code runs
                out, err = process.communicate(timeout=60)
            self.assertEqual(out.strip(), b"")  # killed before any result line
            self.assert_no_canary(err.decode("utf-8", "replace"))
            portal.release.set()

            with contextlib.closing(sqlite3.connect(self.root / "state" / STATE_FILENAME)) as db:
                rows = db.execute("SELECT day, code, login_submitted FROM attempts").fetchall()
            self.assertEqual([r[1:] for r in rows], [("LL_RUN_INTERRUPTED", 1)])
            day = date.fromisoformat(rows[0][0])  # the day the killed run used
            again = run_command(parse_config(raw), "list", today=day,
                                environ={USERNAME_VARIABLE: self.username, PASSWORD_VARIABLE: self.password})
            self.assertEqual(again["code"], "LL_RUN_INTERRUPTED", again)
            self.assertEqual(portal.count("POST", "/api/session"), 1)


if __name__ == "__main__":
    unittest.main()
