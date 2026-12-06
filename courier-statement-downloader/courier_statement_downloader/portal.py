"""PlaywrightPortal: the only code that drives the courier portal.

It opens a fresh browser context (no stored session, service workers off) and
decides every request the browser starts with the ReadOnlyGuard:

* writes and page loads (main frame and popups) are sent by the bot itself
  with redirects off; a redirect is passed back to the browser only when its
  target is allowed, and a write redirected with its method kept (307/308) is
  always refused, so a redirect target is checked before it is requested;
* other reads go out through the browser, which follows their redirects on its
  own; a response for a target the guard refuses stops the run afterwards;
* websockets are never connected; in-page route changes are checked too.

It logs in once, reads the statement rows and clicks only the two download
buttons of one row. Any refused page or write ends the run with
LL_GUARD_BLOCKED; a bot check ends it with LL_CAPTCHA.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any, Callable
from urllib.parse import urljoin

from .config import Config
from .errors import CourierError
from .files import parse_month_text
from .guard import Decision, ReadOnlyGuard, body_markers

POLL_MS = 100
CAPTCHA_FRAME_HINTS = ("recaptcha", "hcaptcha", "turnstile", "captcha", "arkoselabs")
METHOD_KEEPING_REDIRECTS = (307, 308)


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
        self._passed: set[Any] = set()
        # Called just before the submit click; StatementRun uses it to write the
        # day's login record to disk first. If it raises, nothing is submitted.
        self.before_submit: Callable[[], None] | None = None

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
        self._wire(self._context)
        self._page = self._context.new_page()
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

    def _wire(self, context: Any) -> None:
        """Put the guard in front of every request, websocket, response and new page."""

        context.route("**/*", self._on_route)
        context.route_web_socket(re.compile(r".*"), self._on_websocket)
        context.on("response", self._on_response)
        context.on("page", self._on_page)

    @staticmethod
    def _is_main_navigation(request: Any) -> bool:
        """A page load of a top-level page. A navigation whose frame cannot be
        read (a popup's first load) counts as one: fail closed."""

        try:
            if not request.is_navigation_request():
                return False
        except Exception:
            return True
        try:
            return request.frame.parent_frame is None
        except Exception:
            return True

    def _on_route(self, route: Any) -> None:
        request = route.request
        navigation = self._is_main_navigation(request)
        try:
            body = request.post_data_buffer
        except Exception:
            body = None
        decision = self._guard.decide(request.method, request.url, navigation=navigation, body=body)
        self._guard.record(decision)
        if not decision.allowed:
            route.abort("blockedbyclient")
            return
        if decision.category not in ("write", "navigation"):
            self._passed.add(request)
            route.continue_()
            return
        # Writes and page loads: send with redirects off and check any redirect
        # target before the browser may follow it.
        try:
            response = route.fetch(max_redirects=0)
        except Exception:
            route.abort("failed")
            return
        if 300 <= response.status < 400 and response.headers.get("location"):
            target = urljoin(request.url, response.headers["location"])
            keeps_method = response.status in METHOD_KEEPING_REDIRECTS
            follow = self._guard.decide(request.method if keeps_method else "GET", target,
                                        navigation=navigation)
            if decision.category == "write" and keeps_method:
                # Never re-send a write somewhere else, whatever the target.
                self._guard.record(Decision(False, "write", "write_redirect_refused", follow.method,
                                            follow.host, follow.path_shape, follow.captcha))
                route.abort("blockedbyclient")
                return
            if not follow.allowed:
                category = "navigation" if navigation else (
                    "write" if decision.category == "write" else follow.category)
                self._guard.record(Decision(False, category, "redirect_refused", follow.method,
                                            follow.host, follow.path_shape, follow.captcha))
                route.abort("blockedbyclient")
                return
        self._passed.add(request)
        route.fulfill(response=response)

    def _on_websocket(self, ws: Any) -> None:
        # Not calling connect_to_server() keeps the socket away from any server.
        self._guard.record(self._guard.decide("GET", ws.url, navigation=False))

    def _on_response(self, response: Any) -> None:
        request = response.request
        if request in self._passed:
            return
        self._guard.record_leak(request.method, request.url, self._is_main_navigation(request))

    def _on_page(self, page: Any) -> None:
        page.on("framenavigated", self._on_frame_navigated)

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

        def form_state() -> str | None:
            if self._visible("password"):
                return "password"
            if self._visible("password_mode"):
                return "password_mode"
            if self._visible("otp_marker"):
                return "otp"
            return None

        try:
            state = self._wait_for(form_state, self._config.step_ms)
            self._check_guard(during_login=True)
            if state == "otp":
                raise CourierError("LL_OTP_REQUIRED")
            if state is None:
                raise CourierError("LL_LAYOUT_DRIFT", "login form")
            if state == "password_mode":
                self._page.locator(self._config.selectors["password_mode"]).first.click()
                if self._wait_for(lambda: True if self._visible("password") else None, self._config.step_ms) is None:
                    self._check_guard(during_login=True)
                    if self._visible("otp_marker"):
                        raise CourierError("LL_OTP_REQUIRED")
                    raise CourierError("LL_LAYOUT_DRIFT", "login form")
            self._check_guard(during_login=True)
            self._single(self._page, "username").fill(self._credentials.username)
            self._single(self._page, "password").fill(self._credentials.password)
            submit = self._single(self._page, "submit")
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

        # The login write is open only from the submit click to the outcome,
        # once, and only for a body that carries this login's username.
        if self.before_submit is not None:
            self.before_submit()
        self._guard.open_write("login", uses=1, markers=body_markers(self._credentials.username))
        try:
            try:
                submit.click()
            except Exception as exc:
                self._check_guard(during_login=True)
                raise CourierError("LL_LAYOUT_DRIFT", "submit") from exc
            result = self._wait_for(outcome, self._config.step_ms)
        finally:
            self._guard.close_write("login")
        self._check_guard(during_login=True)
        if result == "ok":
            self._logged_in = True
            return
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
        # An export write, if the config has one, is open only for this one file.
        self._guard.open_write("statement_export", uses=1)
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
        finally:
            self._guard.close_write("statement_export")
        self._check_guard()
        return data
