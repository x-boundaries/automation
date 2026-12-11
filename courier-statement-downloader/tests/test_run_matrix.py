"""StatementRun closure matrix: command x state x portal behaviour, with a scripted portal.

Each row states the code, how many portals were opened, how many logins and
downloads happened and what is filed afterwards. Invariants checked on every
row: at most one login per run, nothing filed unless the result is LL_OK, and
the login is gone from the environment after the run starts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
import tempfile
import unittest

from courier_statement_downloader.config import parse_config
from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.run import PASSWORD_VARIABLE, USERNAME_VARIABLE, run_command
from courier_statement_downloader.store import RunLock, StatementStore
from tests.fixtures.fake_files import fake_html, fake_pdf, fake_xlsx

TODAY = date(2026, 12, 6)
NAMES = {
    "summary": "2026-11 Courier statement.pdf",
    "breakdown": "2026-11 Courier statement breakdown.xlsx",
}


@dataclass
class Script:
    login_error: str | None = None
    list_error: str | None = None
    months: tuple[str, ...] = ("2026-11", "2026-10")
    download_error: str | None = None
    fails_before_submit: bool = False   # the login error comes before the credential is submitted
    crash_after_submit: bool = False    # an unexpected (non-coded) error after the submit
    crash_in_list: bool = False         # an unexpected (non-coded) error after a clean login
    silent_violation: bool = False      # the guard records a refusal during a download that still completes
    files: dict[str, bytes] = field(default_factory=lambda: {"summary": fake_pdf(), "breakdown": fake_xlsx()})


class ScriptedPortal:
    opened = 0
    logins = 0
    landed = 0
    downloads: list[str] = []

    def __init__(self, script: Script) -> None:
        self.script = script

    def factory(self, config, guard, credentials, headed):
        ScriptedPortal.opened += 1
        self.guard = guard
        self.before_submit = None
        assert credentials is not None and "hidden" in repr(credentials)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self) -> None:
        ScriptedPortal.logins += 1
        if self.script.login_error and self.script.fails_before_submit:
            raise CourierError(self.script.login_error)
        self.before_submit()  # the real portal calls it just before the click
        if self.script.crash_after_submit:
            # Error text can carry a URL; it must never reach the result.
            raise RuntimeError("synthetic crash at https://portal.example.com/x?token=fake-123")
        if self.script.login_error:
            raise CourierError(self.script.login_error)

    def wait_for_landing(self) -> None:
        ScriptedPortal.landed += 1

    def list_statements(self) -> list[str]:
        if self.script.crash_in_list:
            raise KeyError("synthetic")
        if self.script.list_error:
            raise CourierError(self.script.list_error)
        return list(self.script.months)

    def download(self, month: str, kind: str) -> bytes:
        ScriptedPortal.downloads.append(kind)
        if self.script.download_error:
            raise CourierError(self.script.download_error)
        if self.script.silent_violation:
            self.guard.record(self.guard.decide("POST", "https://api.example.com/api/v3/submit", navigation=False))
        return self.script.files[kind], False


def config_for(root: Path, writes=None):
    return parse_config({
        "schema": "courier-statement-config/v1",
        "portal": {"base_url": "https://portal.example.com", "login_path": "/login",
                   "statements_path": "/settings/statements"},
        "guard": {"writes": [{"purpose": "login", "method": "POST", "host": "api.example.com", "path": "/api/login",
                              "operations": ["_m=login"]}]
                  if writes is None else writes,
                  "download_paths": ["/files/{id}"]},
        "selectors": {k: "#" + k for k in ("username", "password", "submit", "logged_in", "login_error",
                                            "otp_marker", "statement_row", "row_month",
                                            "summary_download", "breakdown_download")},
        "files": {"label": "Courier"},
        "paths": {"state_dir": str(root / "state"), "staging_dir": str(root / "staging")},
    })


# name: (command, pre-filed kinds, pre-state, script, today, expected code, opened, logins, downloads, filed after)
ROWS = {
    "download fresh": ("download", (), None, Script(), TODAY, "LL_OK", 1, 1, ["summary", "breakdown"], {"summary", "breakdown"}),
    "download already filed": ("download", ("summary", "breakdown"), None, Script(), TODAY, "LL_ALREADY_FILED", 0, 0, [], {"summary", "breakdown"}),
    "download half filed": ("download", ("summary",), None, Script(), TODAY, "LL_OK", 1, 1, ["breakdown"], {"summary", "breakdown"}),
    "download not yet": ("download", (), None, Script(months=("2026-10",)), TODAY, "LL_NOT_YET_AVAILABLE", 1, 1, [], set()),
    "download not yet after 12th": ("download", (), None, Script(months=("2026-10",)), date(2026, 12, 13), "LL_NOT_YET_AVAILABLE", 1, 1, [], set()),
    "download login failed": ("download", (), None, Script(login_error="LL_LOGIN_FAILED"), TODAY, "LL_LOGIN_FAILED", 1, 1, [], set()),
    "download one-time code": ("download", (), None, Script(login_error="LL_OTP_REQUIRED"), TODAY, "LL_OTP_REQUIRED", 1, 1, [], set()),
    "download bot check": ("download", (), None, Script(login_error="LL_CAPTCHA"), TODAY, "LL_CAPTCHA", 1, 1, [], set()),
    "download stopped today": ("download", (), "LL_LOGIN_FAILED", Script(), TODAY, "LL_LOGIN_FAILED", 0, 0, [], set()),
    "download stopped yesterday": ("download", (), "LL_LOGIN_FAILED@yesterday", Script(), TODAY, "LL_OK", 1, 1, ["summary", "breakdown"], {"summary", "breakdown"}),
    "download drift before submit earlier today": ("download", (), "LL_LAYOUT_DRIFT", Script(), TODAY, "LL_OK", 1, 1, ["summary", "breakdown"], {"summary", "breakdown"}),
    "download drift after submit earlier today": ("download", (), "LL_LAYOUT_DRIFT+submitted", Script(), TODAY, "LL_LAYOUT_DRIFT", 0, 0, [], set()),
    "download guard after submit earlier today": ("download", (), "LL_GUARD_BLOCKED+submitted", Script(), TODAY, "LL_GUARD_BLOCKED", 0, 0, [], set()),
    "download not yet after submit earlier today": ("download", (), "LL_NOT_YET_AVAILABLE+submitted", Script(), TODAY, "LL_NOT_YET_AVAILABLE", 0, 0, [], set()),
    "download after interrupted run earlier today": ("download", (), "LL_RUN_INTERRUPTED+submitted", Script(), TODAY, "LL_RUN_INTERRUPTED", 0, 0, [], set()),
    "download crash after submit": ("download", (), None, Script(crash_after_submit=True), TODAY, "LL_UNEXPECTED_ERROR", 1, 1, [], set()),
    "download crash after clean login": ("download", (), None, Script(crash_in_list=True), TODAY, "LL_UNEXPECTED_ERROR", 1, 1, [], set()),
    "download after ok list earlier today": ("download", (), "LL_OK+submitted", Script(), TODAY, "LL_OK", 1, 1, ["summary", "breakdown"], {"summary", "breakdown"}),
    "download silent guard refusal": ("download", (), None, Script(silent_violation=True), TODAY, "LL_GUARD_BLOCKED", 1, 1, ["summary", "breakdown"], set()),
    "download drift": ("download", (), None, Script(list_error="LL_LAYOUT_DRIFT"), TODAY, "LL_LAYOUT_DRIFT", 1, 1, [], set()),
    "download guard": ("download", (), None, Script(download_error="LL_GUARD_BLOCKED"), TODAY, "LL_GUARD_BLOCKED", 1, 1, ["summary"], set()),
    "download invalid summary": ("download", (), None, Script(files={"summary": fake_html(), "breakdown": fake_xlsx()}), TODAY, "LL_FILE_INVALID", 1, 1, ["summary"], set()),
    "download invalid breakdown": ("download", (), None, Script(files={"summary": fake_pdf(), "breakdown": fake_html()}), TODAY, "LL_FILE_INVALID", 1, 1, ["summary", "breakdown"], set()),
    "download no login set": ("download", (), "no-credentials", Script(), TODAY, "LL_CREDENTIALS_MISSING", 0, 0, [], set()),
    "download lock held": ("download", (), "locked", Script(), TODAY, "LL_RUN_IN_PROGRESS", 0, 0, [], set()),
    "download staged file differs": ("download", (), "stray-file", Script(), TODAY, "LL_DUPLICATE_CONFLICT", 1, 1, ["summary", "breakdown"], set()),
    "list fresh": ("list", (), None, Script(), TODAY, "LL_OK", 1, 1, [], set()),
    "list already filed": ("list", ("summary", "breakdown"), None, Script(), TODAY, "LL_OK", 1, 1, [], {"summary", "breakdown"}),
    "list login failed": ("list", (), None, Script(login_error="LL_LOGIN_FAILED"), TODAY, "LL_LOGIN_FAILED", 1, 1, [], set()),
    "list stopped today": ("list", (), "LL_CAPTCHA", Script(), TODAY, "LL_CAPTCHA", 0, 0, [], set()),
    "list drift": ("list", (), None, Script(list_error="LL_LAYOUT_DRIFT"), TODAY, "LL_LAYOUT_DRIFT", 1, 1, [], set()),
    "list no login set": ("list", (), "no-credentials", Script(), TODAY, "LL_CREDENTIALS_MISSING", 0, 0, [], set()),
    "list lock held": ("list", (), "locked", Script(), TODAY, "LL_RUN_IN_PROGRESS", 0, 0, [], set()),
    "capture fresh": ("capture-shapes", (), None, Script(), TODAY, "LL_OK", 1, 1, [], set()),
    "capture login failed": ("capture-shapes", (), None, Script(login_error="LL_LOGIN_FAILED"), TODAY, "LL_LOGIN_FAILED", 1, 1, [], set()),
    "capture stopped today": ("capture-shapes", (), "LL_CAPTCHA", Script(), TODAY, "LL_CAPTCHA", 0, 0, [], set()),
    "capture after a list login today": ("capture-shapes", (), "LL_OK+submitted", Script(), TODAY, "LL_OK", 1, 1, [], set()),
}


class SameDayTests(unittest.TestCase):
    """Two runs in a row on one day: the second may log in only if the first never submitted."""

    def two_runs(self, script: Script) -> tuple[str, str, int]:
        ScriptedPortal.opened = ScriptedPortal.logins = 0
        ScriptedPortal.downloads = []
        with tempfile.TemporaryDirectory() as tmp:
            config = config_for(Path(tmp))
            codes = []
            for _ in range(2):
                environ = {USERNAME_VARIABLE: "bot@example.com", PASSWORD_VARIABLE: "fake-secret-value"}
                codes.append(run_command(config, "download", today=TODAY, environ=environ,
                                         portal_factory=ScriptedPortal(script).factory)["code"])
            return codes[0], codes[1], ScriptedPortal.logins

    def test_unclear_result_after_submit_stops_the_day(self) -> None:
        self.assertEqual(self.two_runs(Script(login_error="LL_LAYOUT_DRIFT")),
                         ("LL_LAYOUT_DRIFT", "LL_LAYOUT_DRIFT", 1))
        self.assertEqual(self.two_runs(Script(list_error="LL_LAYOUT_DRIFT")),
                         ("LL_LAYOUT_DRIFT", "LL_LAYOUT_DRIFT", 1))

    def test_unclear_login_stops_the_day(self) -> None:
        self.assertEqual(self.two_runs(Script(login_error="LL_LOGIN_UNCLEAR")),
                         ("LL_LOGIN_UNCLEAR", "LL_LOGIN_UNCLEAR", 1))

    def test_unexpected_error_after_submit_stops_the_day(self) -> None:
        # G2 probe D: a crash after submit used to leave no record.
        self.assertEqual(self.two_runs(Script(crash_after_submit=True)),
                         ("LL_UNEXPECTED_ERROR", "LL_UNEXPECTED_ERROR", 1))

    def test_unexpected_error_detail_is_the_type_name_only(self) -> None:
        ScriptedPortal.opened = ScriptedPortal.logins = 0
        with tempfile.TemporaryDirectory() as tmp:
            result = run_command(config_for(Path(tmp)), "download", today=TODAY,
                                 environ={USERNAME_VARIABLE: "bot@example.com", PASSWORD_VARIABLE: "fake-secret-value"},
                                 portal_factory=ScriptedPortal(Script(crash_after_submit=True)).factory)
        self.assertEqual((result["code"], result["detail"]), ("LL_UNEXPECTED_ERROR", "RuntimeError"))
        self.assertNotIn("example.com/x", repr(result))
        self.assertNotIn("fake-123", repr(result))

    def test_failure_before_submit_allows_another_try(self) -> None:
        self.assertEqual(self.two_runs(Script(login_error="LL_LAYOUT_DRIFT", fails_before_submit=True)),
                         ("LL_LAYOUT_DRIFT", "LL_LAYOUT_DRIFT", 2))


class RunMatrixTests(unittest.TestCase):
    def test_matrix(self) -> None:
        for name, row in ROWS.items():
            with self.subTest(row=name):
                self.run_row(*row)

    def run_row(self, command, pre_filed, pre_state, script, today, code, opened, logins, downloads, filed_after):
        ScriptedPortal.opened = 0
        ScriptedPortal.logins = 0
        ScriptedPortal.landed = 0
        ScriptedPortal.downloads = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = config_for(root)
            store = StatementStore(config.state_dir, config.staging_dir)
            for kind in pre_filed:
                store.stage("2026-11", kind, NAMES[kind], script.files[kind])
            if pre_state and pre_state.startswith("LL_"):
                code_before, _, when = pre_state.partition("@")
                code_before, plus, _ = code_before.partition("+")
                day = date(2026, 12, 5) if when == "yesterday" else today
                if plus:
                    store.finish_login(store.begin_login(day, command, None), code_before)
                else:
                    store.record_attempt(day, command, None, code_before)
            if pre_state == "stray-file":
                (config.staging_dir / NAMES["summary"]).write_bytes(fake_pdf("other"))
            environ = {} if pre_state == "no-credentials" else {
                USERNAME_VARIABLE: "bot@example.com", PASSWORD_VARIABLE: "fake-secret-value"}
            portal = ScriptedPortal(script)

            def run():
                return run_command(config, command, today=today, environ=environ,
                                   portal_factory=portal.factory)

            if pre_state == "locked":
                with RunLock(config.state_dir):
                    result = run()
            else:
                result = run()

            self.assertEqual(result["code"], code)
            self.assertEqual((ScriptedPortal.opened, ScriptedPortal.logins), (opened, logins))
            self.assertLessEqual(ScriptedPortal.logins, 1)
            self.assertEqual(ScriptedPortal.downloads, downloads)
            self.assertEqual(set(store.filed("2026-11")), filed_after)
            self.assertNotIn(PASSWORD_VARIABLE, environ)
            self.assertNotIn("fake-secret-value", repr(result))
            if code == "LL_NOT_YET_AVAILABLE":
                self.assertEqual(result["alert_due"], today.day > 12)
            if code != "LL_OK" and code != "LL_ALREADY_FILED":
                self.assertEqual(set(store.filed("2026-11")), set(pre_filed))
            if command == "list" and code == "LL_OK":
                self.assertEqual([m["month"] for m in result["months"]], list(script.months))
            if command == "capture-shapes":
                # Capture stops on the page after the login: no listing, no download.
                self.assertEqual(ScriptedPortal.landed, 1 if code == "LL_OK" else 0)
                self.assertNotIn("months", result)
                self.assertIn("shapes", result)
            if code == "LL_RUN_IN_PROGRESS":
                self.assertIsNone(store.login_stopped_today(today))

    def test_list_and_download_need_the_login_entry(self) -> None:
        for command in ("list", "download"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as tmp:
                ScriptedPortal.opened = 0
                config = config_for(Path(tmp), writes=[])
                environ = {USERNAME_VARIABLE: "bot@example.com", PASSWORD_VARIABLE: "fake-secret-value"}
                result = run_command(config, command, today=TODAY, environ=environ,
                                     portal_factory=ScriptedPortal(Script()).factory)
                self.assertEqual(result["code"], "LL_CONFIG_INVALID")
                self.assertEqual(ScriptedPortal.opened, 0)


if __name__ == "__main__":
    unittest.main()
