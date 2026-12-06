"""PlaywrightPortal: the only code that drives the courier portal.

It opens a fresh browser context (no stored session, service workers off),
puts every request, websocket and main-frame URL change through the
ReadOnlyGuard, logs in once, reads the statement rows and clicks only the two
download buttons of one row. Any guard refusal of a page or write ends the run
with LL_GUARD_BLOCKED; a bot check ends it with LL_CAPTCHA.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any

from .config import Config
from .errors import CourierError
from .files import parse_month_text
from .guard import ReadOnlyGuard

POLL_MS = 100
CAPTCHA_FRAME_HINTS = ("recaptcha", "hcaptcha", "turnstile", "captcha", "arkoselabs")


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str

    def __repr__(self) -> str:  # never print the values
        return "Credentials(<hidden>)"


class PlaywrightPortal:
    """Owns the browser for one run: context, guard wiring, login, list, download."""

    def __init__(self, config: Config, guard: ReadOnlyGuard, credentials: Credentials, headed: bool = False) -> None:
        self._config = config
        self._guard = guard
        self._credentials = credentials
        self._headed = headed
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._rows: dict[str, Any] = {}
        self._logged_in = False

    # --- lifecycle -------------------------------------------------------

    def __enter__(self) -> "PlaywrightPortal":
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise CourierError("LL_BROWSER_UNAVAILABLE", "playwright missing") from exc
        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=not self._headed)
            self._context = self._browser.new_context(
                accept_downloads=True,
                service_workers="block",
                locale="en-SG",
                timezone_id="Asia/Singapore",
            )
        except Exception as exc:
            self.close()
            raise CourierError("LL_BROWSER_UNAVAILABLE", "launch") from exc
        self._context.set_default_timeout(self._config.step_ms)
        self._context.route("**/*", self._on_route)
        self._context.route_web_socket(re.compile(r".*"), self._on_websocket)
        self._context.on("response", self._on_response)
        self._page = self._context.new_page()
        self._page.on("framenavigated", self._on_frame_navigated)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        for closer in (
            lambda: self._context and self._context.close(),
            lambda: self._browser and self._browser.close(),
            lambda: self._playwright and self._playwright.stop(),
        ):
            try:
                closer()
            except Exception:
                pass
        self._context = self._browser = self._playwright = self._page = None

    # --- guard wiring ----------------------------------------------------

    def _is_main_navigation(self, request: Any) -> bool:
        try:
            return bool(request.is_navigation_request() and request.frame.parent_frame is None)
        except Exception:
            return False

    def _on_route(self, route: Any) -> None:
        request = route.request
        decision = self._guard.decide(request.method, request.url, navigation=self._is_main_navigation(request))
        self._guard.record(decision)
        if decision.allowed:
            route.continue_()
        else:
            route.abort("blockedbyclient")

    def _on_websocket(self, ws: Any) -> None:
        # Not calling connect_to_server() keeps the socket away from any server.
        self._guard.record(self._guard.decide("GET", ws.url, navigation=False))

    def _on_response(self, response: Any) -> None:
        request = response.request
        self._guard.record_leak(request.method, request.url, self._is_main_navigation(request))

    def _on_frame_navigated(self, frame: Any) -> None:
        if frame.parent_frame is None:
            self._guard.check_page_url(frame.url)

    def _check_guard(self, during_login: bool = False) -> None:
        if self._guard.captcha_seen or (during_login and self._captcha_on_page()):
            raise CourierError("LL_CAPTCHA")
        if self._guard.violations:
            raise CourierError("LL_GUARD_BLOCKED", self._guard.violations[0].reason)

    # --- page helpers ----------------------------------------------------

    def _goto(self, path: str) -> None:
        try:
            self._page.goto(self._config.url(path), wait_until="domcontentloaded")
        except Exception as exc:
            self._check_guard()
            raise CourierError("LL_LAYOUT_DRIFT", "page did not open") from exc
        self._check_guard()

    def _visible(self, key: str) -> bool:
        selector = self._config.selectors.get(key)
        if not selector:
            return False
        try:
            locator = self._page.locator(selector)
            return locator.count() > 0 and locator.first.is_visible()
        except Exception:
            return False

    def _single(self, root: Any, key: str) -> Any:
        locator = root.locator(self._config.selectors[key])
        if locator.count() != 1:
            raise CourierError("LL_LAYOUT_DRIFT", key)
        return locator

    def _captcha_on_page(self) -> bool:
        if self._visible("captcha_marker"):
            return True
        try:
            for frame in self._page.frames:
                if any(hint in (frame.url or "").lower() for hint in CAPTCHA_FRAME_HINTS):
                    return True
        except Exception:
            return False
        return False

    def _wait_for(self, check, timeout_ms: int) -> Any:
        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            outcome = check()
            if outcome is not None:
                return outcome
            if time.monotonic() >= deadline:
                return None
            self._page.wait_for_timeout(POLL_MS)

    # --- portal steps ----------------------------------------------------

    def login(self) -> None:
        """One login attempt. Never enters a one-time code, never solves a bot check."""

        if self._logged_in:
            return
        self._goto(self._config.login_path)
        self._check_guard(during_login=True)
        try:
            if self._config.selectors.get("password_mode"):
                if self._wait_for(lambda: True if self._visible("password_mode") or self._visible("password") else None,
                                  self._config.step_ms) is None:
                    raise CourierError("LL_LAYOUT_DRIFT", "login form")
                if not self._visible("password") and self._visible("password_mode"):
                    self._page.locator(self._config.selectors["password_mode"]).first.click()
            self._check_guard(during_login=True)
            if self._visible("otp_marker") and not self._visible("password"):
                raise CourierError("LL_OTP_REQUIRED")
            self._single(self._page, "username").fill(self._credentials.username)
            self._single(self._page, "password").fill(self._credentials.password)
            self._single(self._page, "submit").click()
        except CourierError:
            raise
        except Exception as exc:
            self._check_guard(during_login=True)
            raise CourierError("LL_LAYOUT_DRIFT", "login form") from exc

        def outcome() -> str | None:
            if self._guard.captcha_seen or self._captcha_on_page():
                return "captcha"
            if self._guard.violations:
                return "guard"
            if self._visible("otp_marker"):
                return "otp"
            if self._visible("login_error"):
                return "failed"
            if self._visible("logged_in"):
                return "ok"
            return None

        result = self._wait_for(outcome, self._config.step_ms)
        if result == "ok":
            self._check_guard(during_login=True)
            self._logged_in = True
            return
        self._check_guard(during_login=True)
        if result == "otp":
            raise CourierError("LL_OTP_REQUIRED")
        if result == "failed":
            raise CourierError("LL_LOGIN_FAILED")
        raise CourierError("LL_LAYOUT_DRIFT", "after login")

    def list_statements(self) -> list[str]:
        """Months listed on the statement page, newest first as the page shows them."""

        self._goto(self._config.statements_path)
        rows_selector = self._config.selectors["statement_row"]

        def rows_ready() -> int | None:
            self._check_guard()
            try:
                count = self._page.locator(rows_selector).count()
            except Exception:
                return None
            return count if count > 0 else None

        count = self._wait_for(rows_ready, self._config.step_ms)
        if not count:
            raise CourierError("LL_LAYOUT_DRIFT", "no statement rows")
        rows = self._page.locator(rows_selector)
        self._rows = {}
        months: list[str] = []
        for index in range(min(count, 60)):
            row = rows.nth(index)
            try:
                text = self._single(row, "row_month").inner_text()
            except CourierError:
                raise
            except Exception as exc:
                raise CourierError("LL_LAYOUT_DRIFT", "row month") from exc
            month = parse_month_text(text)
            if month is None or month in self._rows:
                raise CourierError("LL_LAYOUT_DRIFT", "row month")
            self._rows[month] = row
            months.append(month)
        self._check_guard()
        return months

    def download(self, month: str, kind: str) -> bytes:
        row = self._rows.get(month)
        if row is None:
            raise CourierError("LL_LAYOUT_DRIFT", "row missing")
        key = {"summary": "summary_download", "breakdown": "breakdown_download"}[kind]
        button = self._single(row, key)
        try:
            with self._page.expect_download(timeout=self._config.download_ms) as info:
                button.click()
            download = info.value
            failure = download.failure()
            if failure:
                self._check_guard()
                raise CourierError("LL_FILE_INVALID", "download failed")
            with open(download.path(), "rb") as handle:
                data = handle.read()
        except CourierError:
            raise
        except Exception as exc:
            self._check_guard()
            raise CourierError("LL_LAYOUT_DRIFT", "download did not start") from exc
        self._check_guard()
        return data
