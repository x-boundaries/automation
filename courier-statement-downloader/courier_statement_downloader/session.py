"""The sign-in console and the session status.

The sign-in console is the one place a person signs in. It opens the bot's
Chromium build as a plain browser window on the portal's sign-in page, with
the bot's private profile folder. The bot does not control that window: no
Playwright connection, no DevTools port, nothing typed, clicked or read. The
person signs in as usual, including any human check the page shows, and
closes the window. The browser saves the sign-in in the profile.

Then the console records the sign-in (this ends any latch), reads the
session's numbers (SessionMeter: numbers and dates only, the portal is not
contacted) and, unless told not to, runs the bot once with the new sign-in: a
download when one is due, otherwise one keep-alive visit, to check the session
and the account. A stop during that check is shown on screen and latches as
usual; the console sends no email itself, and the next daily run sends the
latch's one email (``shown`` does not count as delivered).

``session-info`` reads the local state (days, codes, a fixed reason word) and
the session's numbers: no portal visit, no cookie name or value, no token.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
import subprocess
import time
from typing import Callable, Protocol

from .config import Config, folder_within
from .drive_copy import DriveFolder
from .errors import CODES, CourierError
from .measure import SessionMeter
from .portal import PlaywrightPortal
from .profile import SessionProfile
from .run import PortalFactory, StatementRun, due_action
from .store import RunLock, StatementStore

SIGN_IN_TIMEOUT_SECONDS = 60 * 60   # a window left open longer is closed; the person tries again
CLOSE_AFTER_SECONDS = 15


class WindowLauncher(Protocol):
    def open(self, url: str, profile: Path) -> None:
        """Open a browser window on ``url`` with ``profile`` and return when it closes."""


def find_chromium() -> Path:
    """The bot's own Chromium build (the full build, not the headless shell)."""

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:  # starts the driver only; no browser
            path = Path(p.chromium.executable_path)
    except Exception as exc:
        raise CourierError("LL_BROWSER_UNAVAILABLE", "chromium") from exc
    if not path.is_file():
        raise CourierError("LL_BROWSER_UNAVAILABLE", "chromium")
    return path


class DirectChromeLauncher:
    """Starts chrome.exe itself as a plain window; waits for it to close."""

    def __init__(self, executable: Path | None = None, extra_args: tuple[str, ...] = (),
                 timeout_seconds: int = SIGN_IN_TIMEOUT_SECONDS) -> None:
        self._executable = executable
        self._extra_args = tuple(extra_args)
        self._timeout = timeout_seconds

    def open(self, url: str, profile: Path) -> None:
        executable = self._executable or find_chromium()
        if folder_within(executable.parent, profile):
            # a browser kept inside the private sign-in folder: refused, nothing started
            raise CourierError("LL_BROWSER_UNAVAILABLE", "browser_in_profile")
        arguments = [str(executable), f"--user-data-dir={profile}", "--no-first-run",
                     "--no-default-browser-check", *self._extra_args, url]
        try:
            subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=self._timeout, check=False)
        except OSError as exc:
            raise CourierError("LL_BROWSER_UNAVAILABLE", "chromium") from exc


class ShownOnScreen:
    """The alert sender of the check after a sign-in: the stop is shown on
    screen and no email is sent now. ``shown`` is not a delivered outcome, so
    the next daily run sends the latch's one email (the console closes by
    itself, and the person may have walked away)."""

    def send(self, payload: dict[str, object]) -> str:
        return "shown"


class SignInConsole:
    def __init__(
        self,
        config: Config,
        *,
        today: Callable[[], date],
        launcher: WindowLauncher | None = None,
        profile: SessionProfile | None = None,
        portal_factory: PortalFactory = PlaywrightPortal,
        meter: SessionMeter | None = None,
        check: bool = True,
        close_after: int = CLOSE_AFTER_SECONDS,
        out: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._today = today
        self._launcher = launcher or DirectChromeLauncher()
        self._profile = profile or SessionProfile(config.profile_dir)
        self._portal_factory = portal_factory
        self._meter = meter or SessionMeter(config)
        self._check = check
        self._close_after = close_after
        self._out = out
        self._sleep = sleep

    def run(self) -> dict[str, object]:
        result: dict[str, object] = {"command": "sign-in", "signed_in": False}
        try:
            code = self._sign_in(result)
        except CourierError as error:
            code = error.code
            if error.detail:
                result["detail"] = error.detail
            self._out(_STOP_LINES.get(code, CODES[code][1]))
        result["code"] = code
        result["message"] = CODES[code][1]
        result["exit_status"] = CODES[code][0]
        if self._close_after > 0:
            self._out(f"This window closes in {self._close_after} seconds.")
            self._sleep(self._close_after)
        return result

    def _sign_in(self, result: dict[str, object]) -> str:
        name = self._config.name
        problem = self._profile.acl_problem()
        if problem is not None:
            result["acl"] = problem
            raise CourierError("LL_STATE_ERROR", "profile_acl")
        with RunLock(self._config.state_dir):
            store = StatementStore(self._config.state_dir, self._config.staging_dir)
            self._out(f"A browser window opens on the {name} sign-in page.")
            self._out("Sign in as usual, including any check the page shows.")
            self._out("When you see your account, close the browser window.")
            try:
                self._launcher.open(self._config.sign_in_url, self._profile.path)
            except subprocess.TimeoutExpired:
                self._out("The browser window was open too long and was closed. Nothing was saved.")
                raise CourierError("LL_SIGN_IN_NEEDED", "no_session") from None
            store.record_sign_in(self._today())
            result["session"] = self._meter.read(self._profile.path)
        result["signed_in"] = True
        if not self._check:
            self._out("Sign-in saved. The daily run uses it from its next start.")
            return "LL_OK"
        self._out(f"Checking the sign-in with {name}...")
        check = StatementRun(self._config, today=self._today(), portal_factory=self._portal_factory,
                             alert_sender=ShownOnScreen(), profile=self._profile).execute("run", visit=True)
        result["check"] = {k: check[k] for k in ("action", "code", "reason", "detail", "account", "month", "drift")
                           if k in check}
        code = str(check["code"])
        self._out(self._check_line(check))
        return code

    def _check_line(self, check: dict[str, object]) -> str:
        name = self._config.name
        code = check["code"]
        account = check.get("account") or {}
        masked = account.get("masked", self._config.masked_account) if isinstance(account, dict) else ""
        if code == "LL_COPY_FAILED":
            return (f"Signed in as {masked}. {name} is connected again. A statement is not in the shared drive yet; "
                    "the daily run tries again.")
        if code in ("LL_OK", "LL_ALREADY_FILED", "LL_NOT_YET_AVAILABLE"):
            line = f"Signed in as {masked}. {name} is connected again."
            if check.get("action") == "download" and code == "LL_OK":
                line += " Last month's statement is filed."
            elif code == "LL_NOT_YET_AVAILABLE":
                line += " Last month's statement is not out yet; the daily run fetches it."
            return line
        if code == "LL_WRONG_ACCOUNT":
            return f"This sign-in is for a different {name} account. Sign in again with the company account."
        if code == "LL_SIGN_IN_NEEDED":
            return f"The sign-in did not work. Double-click the shortcut and sign in to {name} again."
        return f"Signed in, but the check stopped: {CODES[str(code)][1]}"


_STOP_LINES = {
    "LL_RUN_IN_PROGRESS": "The bot or another sign-in window is busy. Try again in a few minutes.",
    "LL_STATE_ERROR": "The private session folder is not set up on this PC. Ask the builder to run the set-up.",
    "LL_BROWSER_UNAVAILABLE": "The browser could not start on this PC. Ask the builder to check the set-up.",
}


def _shared_drive(config: Config, store: StatementStore) -> dict[str, object] | None:
    if config.drive_dir is None:
        return None
    waiting: dict[str, str | None] = {}
    for statement in store.uncopied(DriveFolder(config.drive_dir).key):
        waiting[statement.month] = waiting.get(statement.month) or statement.copy_reason
    return {"copied_months": len(set(store.filed_months()) - set(waiting)),
            "waiting": [{"month": month, "reason": reason} for month, reason in waiting.items()]}


def session_info(config: Config, *, today: date, profile: SessionProfile | None = None,
                 meter: SessionMeter | None = None) -> dict[str, object]:
    """The session's state from the local records and its numbers (SessionMeter):
    days, counts, codes, fixed words and the shapes of the requests that last made
    the guard stop a run (``last_guard_stop``), and the months still to be copied to
    the shared drive folder (``shared_drive``; None while no folder is set). Never visits the portal and never
    reads a cookie name or value or a token. While the bot or the sign-in window
    holds the profile, the numbers read ``"busy"``."""

    profile = profile or SessionProfile(config.profile_dir)
    problem = profile.acl_problem()
    store = StatementStore(config.state_dir, config.staging_dir)
    latch = store.latch()
    last_alive = store.last_alive_day()
    info: dict[str, object] = {
        "command": "session-info",
        "profile": "missing" if problem == "missing" else ("signed_in" if profile.has_sign_in() else "empty"),
        "acl": "ok" if problem is None else problem,
        "last_sign_in": store.last_sign_in(),
        "last_alive": last_alive.isoformat() if last_alive else None,
        "latch": None,
        "last_guard_stop": store.last_guard_stop(),
        "shared_drive": _shared_drive(config, store),
        "next_action": "latched",
    }
    if latch is not None:
        info["latch"] = {"code": latch["code"], "reason": latch["reason"], "since": latch["since"],
                         "alert": store.alert_outcome(int(latch["id"]))}
    else:
        info["next_action"] = due_action(config, store, today)
    info["numbers"] = None
    if problem is None and profile.has_sign_in():
        try:
            with RunLock(config.state_dir):
                info["numbers"] = (meter or SessionMeter(config)).read(profile.path)
        except CourierError as error:
            if error.code != "LL_RUN_IN_PROGRESS":
                raise
            info["numbers"] = "busy"
    info.update(code="LL_OK", message=CODES["LL_OK"][1], exit_status=0)
    return info
