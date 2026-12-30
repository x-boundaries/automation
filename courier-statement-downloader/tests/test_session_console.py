"""The sign-in console and session-info.

Scripted cases cover every console outcome with a fake window and a scripted
portal. One real case runs the console end to end against the loopback fake
portal: the plain browser window (headless here, so no one has to close it)
saves the sign-in in the profile, and the bot's own browser then uses it.
"""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from courier_statement_downloader.cli import main
from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.measure import SessionMeter, read_cookie_expiries
from courier_statement_downloader.session import DirectChromeLauncher, SignInConsole, session_info
from courier_statement_downloader.run import StatementRun
from courier_statement_downloader.store import RunLock, StatementStore
from tests.test_config import filled_example
from tests.fixtures.session_fakes import RecordingSender, private_acl, private_profile
from tests.test_run_matrix import STOP, Script, ScriptedPortal, config_for

TODAY = date(2026, 12, 6)
NUMBERS = {"cookies": {"count": 2, "session_only": 0, "earliest_expiry": "2027-01-05",
                       "latest_expiry": "2027-01-05"},
           "storage": {"client_expires_in": 7200, "signed_in_hours_ago": 0.0}}


class FakeMeter:
    """Records each read and whether the run lock was held at the time."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.reads: list[bool] = []

    def read(self, profile: Path) -> dict:
        try:
            with RunLock(self.state_dir):
                held = False
        except CourierError as error:
            held = error.code == "LL_RUN_IN_PROGRESS"
        self.reads.append(held)
        return NUMBERS


class FakeWindow:
    """Stands in for the plain browser window: the person signs in and closes it."""

    def __init__(self, error: Exception | None = None) -> None:
        self.opened: list[tuple[str, Path]] = []
        self.error = error

    def open(self, url: str, profile: Path) -> None:
        self.opened.append((url, profile))
        if self.error:
            raise self.error
        (profile / "Default").mkdir(parents=True, exist_ok=True)


class ConsoleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config = config_for(self.root)
        (self.root / "profile").mkdir()
        self.window = FakeWindow()
        self.lines: list[str] = []
        self.slept: list[float] = []
        self.meter = FakeMeter(self.config.state_dir)
        ScriptedPortal.reset()

    def store(self) -> StatementStore:
        return StatementStore(self.config.state_dir, self.config.staging_dir)

    def console(self, script: Script | None = None, *, acl: dict | None = None, today=TODAY, **kwargs) -> dict:
        portal = ScriptedPortal(script or Script())
        return SignInConsole(self.config, today=lambda: today, launcher=self.window,
                             profile=private_profile(self.root / "profile", acl), portal_factory=portal.factory,
                             meter=self.meter, out=self.lines.append, sleep=self.slept.append, **kwargs).run()

    def info(self) -> dict:
        return session_info(self.config, today=TODAY, profile=private_profile(self.root / "profile"), meter=self.meter)

    def latch_first(self) -> None:
        run = StatementRun(self.config, today=date(2026, 12, 3), portal_factory=ScriptedPortal(Script(
            session_error=STOP)).factory, alert_sender=RecordingSender(), profile=private_profile(self.root / "profile"))
        (self.root / "profile" / "Default").mkdir(exist_ok=True)
        self.assertEqual(run.execute("run")["code"], "LL_SIGN_IN_NEEDED")
        self.assertIsNotNone(self.store().latch())
        ScriptedPortal.reset()

    def test_sign_in_opens_the_sign_in_page_then_checks_and_files(self) -> None:
        result = self.console()
        self.assertEqual(self.window.opened, [("https://portal.example.com/login", self.root / "profile")])
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertEqual(result["check"]["action"], "download")
        self.assertEqual(self.lines[-2], "Signed in as ***ltd. Courier is connected again. Last month's statement is filed.")
        self.assertEqual(self.lines[-1], "This window closes in 15 seconds.")
        self.assertEqual(self.slept, [15])
        self.assertEqual(self.store().last_sign_in(), "2026-12-06")
        self.assertEqual(result["session"], NUMBERS)
        self.assertEqual(self.meter.reads, [True])  # measured while the lock kept the bot out

    def test_on_the_first_of_the_month_the_check_is_one_visit(self) -> None:
        result = self.console(today=date(2026, 12, 1))
        self.assertEqual((result["code"], result["check"]["action"]), ("LL_OK", "keep_alive"))
        self.assertEqual((ScriptedPortal.keep_alives, ScriptedPortal.downloads), (1, []))
        self.assertEqual(self.lines[-2], "Signed in as ***ltd. Courier is connected again.")

    def test_a_new_sign_in_ends_the_latch_and_catches_up(self) -> None:
        self.latch_first()
        result = self.console()
        self.assertEqual(result["code"], "LL_OK", result)
        self.assertIsNone(self.store().latch())
        self.assertEqual(sorted(ScriptedPortal.downloads), ["breakdown", "summary"])

    def test_a_failed_check_is_shown_on_screen_then_the_next_daily_run_emails_once(self) -> None:
        result = self.console(Script(session_error=STOP))
        self.assertEqual(result["code"], "LL_SIGN_IN_NEEDED")
        self.assertEqual(self.lines[-2],
                         "The sign-in did not work. Double-click the shortcut and sign in to Courier again.")
        latch = self.store().latch()
        self.assertEqual(self.store().alert_outcome(int(latch["id"])), "shown")
        # The console closes by itself, so the screen line may go unread: the
        # next daily run sends the latch's one email (alert path only, no
        # portal), and the twelve after it send nothing.
        ScriptedPortal.reset()
        sender = RecordingSender("sent")
        runs = [StatementRun(self.config, today=date(2026, 12, day), portal_factory=ScriptedPortal(Script()).factory,
                             alert_sender=sender, profile=private_profile(self.root / "profile")).execute("run")
                for day in range(7, 20)]
        self.assertEqual({r["action"] for r in runs}, {"latched"})
        self.assertEqual(len(sender.payloads), 1)
        self.assertEqual((runs[0]["alert"], sender.payloads[0]["code"], sender.payloads[0]["since"]),
                         ("sent", "LL_SIGN_IN_NEEDED", TODAY.isoformat()))
        self.assertTrue(all("alert" not in r for r in runs[1:]))
        self.assertEqual(ScriptedPortal.opened, 0)
        self.assertEqual(self.store().alert_outcome(int(latch["id"])), "sent")

    def test_a_check_that_meets_a_changed_page_says_which_step_drifted(self) -> None:
        drift = {"key": "download did not start", "selectors": {"row_month": {"matched": 3, "visible": 3}}}
        error = CourierError("LL_LAYOUT_DRIFT", "download did not start")
        error.drift = drift
        with mock.patch.object(ScriptedPortal, "download", side_effect=error):
            result = self.console()
        self.assertEqual((result["code"], result["check"]["drift"]), ("LL_LAYOUT_DRIFT", drift), result)

    def test_wrong_account_line(self) -> None:
        result = self.console(Script(session_error=("LL_WRONG_ACCOUNT", "")))
        self.assertEqual(result["code"], "LL_WRONG_ACCOUNT")
        self.assertEqual(self.lines[-2], "This sign-in is for a different Courier account. "
                                         "Sign in again with the company account.")

    def test_no_run_saves_the_sign_in_only(self) -> None:
        result = self.console(check=False, close_after=0)
        self.assertEqual(result["code"], "LL_OK")
        self.assertEqual(ScriptedPortal.opened, 0)
        self.assertEqual(self.lines[-1], "Sign-in saved. The daily run uses it from its next start.")
        self.assertEqual(self.slept, [])

    def test_a_folder_that_is_not_private_opens_no_window(self) -> None:
        extra = [{"sid": "S-1-5-32-545", "allow": True, "rights": 1179817, "inherited": False}]
        result = self.console(acl=private_acl(extra))
        self.assertEqual((result["code"], result["acl"]), ("LL_STATE_ERROR", "extra_entry"))
        self.assertEqual(self.window.opened, [])
        self.assertEqual(self.lines[0], "The private session folder is not set up on this PC. "
                                        "Ask the builder to run the set-up.")

    def test_a_window_left_open_saves_nothing(self) -> None:
        self.window = FakeWindow(subprocess.TimeoutExpired("chrome", 3600))
        result = self.console()
        self.assertEqual((result["code"], result["detail"]), ("LL_SIGN_IN_NEEDED", "no_session"))
        self.assertIsNone(self.store().last_sign_in())
        self.assertEqual(ScriptedPortal.opened, 0)

    def test_busy_while_the_bot_runs(self) -> None:
        with RunLock(self.config.state_dir):
            result = self.console(close_after=0)
        self.assertEqual(result["code"], "LL_RUN_IN_PROGRESS")
        self.assertEqual(self.window.opened, [])

    def test_session_info_reads_local_records_and_numbers_only(self) -> None:
        info = self.info()
        self.assertEqual((info["profile"], info["acl"], info["next_action"], info["numbers"]),
                         ("empty", "ok", "download", None))
        self.assertEqual(self.meter.reads, [])  # nothing to measure before a sign-in
        self.latch_first()
        info = self.info()
        self.assertEqual(info["profile"], "signed_in")
        self.assertEqual((info["numbers"], self.meter.reads), (NUMBERS, [True]))
        self.assertEqual(info["latch"], {"code": "LL_SIGN_IN_NEEDED", "reason": "session_refused",
                                         "since": "2026-12-03", "alert": "sent"})
        self.assertEqual(info["next_action"], "latched")
        self.assertEqual(ScriptedPortal.opened, 0)

    def test_session_info_while_the_bot_runs_says_busy(self) -> None:
        (self.root / "profile" / "Default").mkdir()
        with RunLock(self.config.state_dir):
            info = self.info()
        self.assertEqual((info["code"], info["numbers"], self.meter.reads), ("LL_OK", "busy", []))


class CookieNumbersTests(unittest.TestCase):
    def test_reads_expiry_dates_only_for_cookies_the_portal_gets(self) -> None:
        import contextlib
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            (profile / "Default" / "Network").mkdir(parents=True)
            day = 13_420_000_000_000_000  # microseconds since 1601: 2026-04-07 UTC (1775526400 s after 1970)
            with contextlib.closing(sqlite3.connect(profile / "Default" / "Network" / "Cookies")) as db:
                db.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB,"
                           " has_expires INTEGER, expires_utc INTEGER)")
                rows = [("portal.example.com", "canary-name-1", "canary-value-1", b"canary", 1, day),
                        (".example.com", "canary-name-2", "", b"canary", 1, day + 86_400_000_000 * 30),
                        ("portal.example.com", "canary-name-3", "", b"canary", 0, 0),
                        ("other.example.net", "canary-name-4", "", b"canary", 1, day - 86_400_000_000)]
                db.executemany("INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?)", rows)
                db.commit()
            numbers = read_cookie_expiries(profile, "portal.example.com")
        self.assertEqual(numbers, {"count": 3, "session_only": 1, "earliest_expiry": "2026-04-07",
                                   "latest_expiry": "2026-05-07"})
        self.assertNotIn("canary", json.dumps(numbers))

    def test_no_cookie_file_and_an_unreadable_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            self.assertEqual(read_cookie_expiries(profile, "portal.example.com")["count"], 0)
            (profile / "Default" / "Network").mkdir(parents=True)
            (profile / "Default" / "Network" / "Cookies").write_bytes(b"not a database")
            self.assertEqual(read_cookie_expiries(profile, "portal.example.com"), {"count": "unreadable"})

    def test_storage_failure_is_reported_not_raised(self) -> None:
        def broken(config, profile):
            raise RuntimeError("browser gone")

        with tempfile.TemporaryDirectory() as tmp:
            numbers = SessionMeter(config_for(Path(tmp)), storage_reader=broken).read(Path(tmp))
        self.assertEqual(numbers["storage"], "unreadable")


try:
    import playwright  # noqa: F401
    BROWSER_READY = True
except ImportError:  # pragma: no cover
    BROWSER_READY = False


@unittest.skipUnless(BROWSER_READY, "Playwright not installed (CI requires it)")
class RealWindowRoundTrip(unittest.TestCase):
    def test_the_plain_window_saves_a_sign_in_the_bot_can_use(self) -> None:
        from tests.fixtures.synthetic_portal import Scenario, SyntheticPortal, portal_config
        from courier_statement_downloader.config import parse_config

        with tempfile.TemporaryDirectory() as tmp, SyntheticPortal(Scenario(refresh="ok")) as portal:
            root = Path(tmp)
            config = parse_config(portal_config(portal, root))
            config.profile_dir.mkdir(parents=True)
            lines: list[str] = []
            # --dump-dom prints the loaded page and exits: the "person" signs in and closes the window.
            # Chrome's own log goes to stderr, which this test keeps (fake data only) to explain a failure.
            # --no-sandbox is for this test's stand-in window only; the owner's window keeps the sandbox on
            # (DirectChromeLauncher adds no such flag). On the hosted Windows runner, Chrome's sandbox fails
            # now and then ("Sandbox cannot access executable ... chrome.exe ... Access is denied", then the
            # network service crashes and the page never loads), although Users can read and run chrome.exe;
            # granting that access did not stop it. The sandboxed window is checked on the server PC instead
            # (runbook step L1a).
            launcher = DirectChromeLauncher(
                extra_args=("--headless=new", "--dump-dom", "--enable-logging=stderr", "--no-sandbox"),
                timeout_seconds=120)
            windows: list[subprocess.CompletedProcess] = []
            real_run = subprocess.run

            def keep_log(arguments, **kwargs):
                if not any(str(a).startswith("--user-data-dir=") for a in arguments):
                    return real_run(arguments, **kwargs)  # only the sign-in window's run is changed
                kwargs.update(stderr=subprocess.PIPE, text=True, errors="replace")
                windows.append(real_run(arguments, **kwargs))
                return windows[-1]

            with mock.patch("courier_statement_downloader.session.subprocess.run", keep_log):
                result = SignInConsole(config, today=lambda: TODAY, launcher=launcher,
                                       profile=private_profile(config.profile_dir), close_after=0,
                                       out=lines.append).run()
            if result["code"] != "LL_OK":
                saved = sorted(str(p.relative_to(config.profile_dir)) for p in config.profile_dir.rglob("*")
                               if p.is_file() and ("Cookies" in p.name or p.name == "Local State"))
                self.fail(json.dumps({"result": result, "lines": lines, "portal_sign_ins": portal.sign_ins,
                                      "portal_requests": portal.requests[:20], "saved": saved,
                                      "window_exit": [w.returncode for w in windows],
                                      "window_log": [w.stderr[-3000:] for w in windows]}, default=str, indent=1))
            self.assertEqual(portal.sign_ins, 1)
            self.assertIn("Last month's statement is filed.", lines[-1])
            self.assertEqual(result["session"]["cookies"]["count"], 2)  # the sign-in page's two cookies
            self.assertEqual(len(list((root / "staging").rglob("*.pdf"))), 1)
            printed = json.dumps([result, lines])
            for token in portal.tokens_issued:
                self.assertNotIn(token, printed)
            self.assertNotIn("canary-", printed)

    def test_session_info_reads_the_numbers_without_contacting_the_portal(self) -> None:
        from tests.fixtures.synthetic_portal import Scenario, SyntheticPortal, owner_sign_in, portal_config
        from courier_statement_downloader.config import parse_config

        with tempfile.TemporaryDirectory() as tmp, SyntheticPortal(Scenario()) as portal:
            config = parse_config(portal_config(portal, Path(tmp)))
            owner_sign_in(portal, config.profile_dir)
            before = list(portal.requests)
            info = session_info(config, today=TODAY, profile=private_profile(config.profile_dir))
            self.assertEqual(portal.requests, before)  # every browser request was answered locally
            numbers = info["numbers"]
            self.assertEqual(numbers["storage"], {"client_expires_in": 7200, "signed_in_hours_ago": 0.0})
            self.assertEqual((numbers["cookies"]["count"], numbers["cookies"]["session_only"]), (2, 0))
            self.assertEqual(numbers["cookies"]["earliest_expiry"], numbers["cookies"]["latest_expiry"])
            printed = json.dumps(info)
            for token in portal.tokens_issued:
                self.assertNotIn(token, printed)
            self.assertNotIn("canary-", printed)


class CliSessionInfoTests(unittest.TestCase):
    def test_session_info_prints_words_and_days_only(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = filled_example()

            raw["session"]["profile_dir"] = str(root / "profile")
            raw["paths"] = {"state_dir": str(root / "state"), "staging_dir": str(root / "staging")}
            path = root / "courier.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = main(["--config", str(path), "session-info"])
            printed = json.loads(out.getvalue())
            self.assertEqual(status, 0)
            self.assertEqual(printed["profile"], "missing")
            self.assertEqual(set(printed), {"command", "profile", "acl", "last_sign_in", "last_alive", "latch",
                                            "last_guard_stop", "shared_drive", "next_action", "numbers", "code", "message", "exit_status"})
            self.assertIsNone(printed["numbers"])
            self.assertNotIn(str(root), out.getvalue())


class LauncherPlacementTests(unittest.TestCase):
    def test_a_browser_inside_the_profile_folder_is_refused_and_never_started(self) -> None:
        url = "https://portal.example.com/login"
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "profile"
            inside = profile / "browsers" / "chrome-win" / "chrome.exe"
            with mock.patch("courier_statement_downloader.session.subprocess.run") as started:
                with self.assertRaises(CourierError) as caught:
                    DirectChromeLauncher(executable=inside).open(url, profile)
                started.assert_not_called()
            self.assertEqual((caught.exception.code, caught.exception.detail),
                             ("LL_BROWSER_UNAVAILABLE", "browser_in_profile"))
            # beside it, even with a name that starts the same: started as usual
            beside = Path(tmp) / "profile-browsers" / "chrome-win" / "chrome.exe"
            with mock.patch("courier_statement_downloader.session.subprocess.run") as started:
                DirectChromeLauncher(executable=beside).open(url, profile)
                started.assert_called_once()


if __name__ == "__main__":
    unittest.main()
