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

It logs in once, reads the statement rows (switching the page's year picker
where rows show the month name only) and clicks only the two download buttons
of one row. Any refused page or write ends the run with LL_GUARD_BLOCKED; a
bot check ends it with LL_CAPTCHA.

The login's result comes from the logged-in marker (success) or from the
login request's own answer (a refusal: HTTP 401/403, or the configured result
field holding another value than its success values). The login-error marker
alone decides nothing, because a portal may show other alerts (a banner, a
"signing in" toast) while it logs in. Anything else at the end of the wait is
LL_LOGIN_UNCLEAR with a fixed reason, never LL_LOGIN_FAILED.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import time
from typing import Any, Callable
from urllib.parse import urljoin

from .config import LOGIN_RESULT_FIELDS, Config
from .errors import CourierError
from .files import parse_month_text, server_name_months
from .guard import Decision, ReadOnlyGuard, body_markers

POLL_MS = 100
CAPTCHA_FRAME_HINTS = ("recaptcha", "hcaptcha", "turnstile", "captcha", "arkoselabs")
METHOD_KEEPING_REDIRECTS = (307, 308)
LIST_MONTHS = 12          # with a year picker, read the year before while fewer are listed
YEAR_SETTLE_MS = 2000     # wait at most this long for rows to change after a year switch
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
# Selector keys whose match counts a login drift reports (keys only, never the
# selector text); at most MAX_COUNTED elements are checked for visibility.
LOGIN_SELECTORS = ("username", "password", "password_mode", "submit", "otp_marker", "login_error",
                   "logged_in", "captcha_marker")
STATEMENT_SELECTORS = ("statement_row", "row_month", "year_picker", "summary_download", "breakdown_download")
MAX_COUNTED = 50
# The login outcome markers counted in the login block.
OUTCOME_SELECTORS = ("logged_in", "login_error", "otp_marker")
REFUSED_STATUSES = (401, 403)   # a login answer with one of these is a refusal
REFUSAL_SETTLE_MS = 2000        # after a refusing answer, time for a code page or the landing page
MAX_ANSWER_BYTES = 256 * 1024   # a larger login answer is not read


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
        # The username never shows in a request shape, even before the login step.
        guard.hide(body_markers(credentials.username))
        self._headed = headed
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._logged_in = False
        self._passed: set[Any] = set()
        # The login request's answer: HTTP status and the raw values of the
        # LOGIN_RESULT_FIELDS it holds (in memory only; printed masked).
        self._login_answer: tuple[int, dict[str, Any]] | None = None
        # Set once the login was submitted: how its result was decided.
        self.login_report: dict[str, Any] | None = None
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
        if decision.purpose == "login":
            self._note_login_answer(response)
        self._passed.add(request)
        route.fulfill(response=response)

    def _note_login_answer(self, response: Any) -> None:
        """Keep the login answer's status and its result fields (top-level JSON
        only, at most MAX_ANSWER_BYTES). The body itself is not kept."""

        fields: dict[str, Any] = {}
        try:
            body = response.body()
            if len(body) <= MAX_ANSWER_BYTES:
                data = json.loads(body.decode("utf-8-sig"))
                if isinstance(data, dict):
                    fields = {k: data[k] for k in LOGIN_RESULT_FIELDS if k in data}
        except Exception:
            fields = {}  # not JSON, or unreadable: the status still counts
        self._login_answer = (int(response.status), fields)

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

    def _note_drift(self, error: CourierError, keys: tuple[str, ...]) -> None:
        """On a layout drift, add the drift key and count-only selector numbers
        (matched, visible) so the next run can tell why. No text, no values."""

        if error.code != "LL_LAYOUT_DRIFT" or error.drift is not None:
            return
        error.drift = {"key": error.detail, "selectors": self._selector_counts(keys)}

    def _selector_counts(self, keys: tuple[str, ...]) -> dict[str, dict[str, int | None]]:
        """Per configured selector key: elements matched and visible. Numbers only."""

        counts: dict[str, dict[str, int | None]] = {}
        for key in keys:
            selector = self._config.selectors.get(key)
            if not selector:
                continue
            try:
                locator = self._page.locator(selector)
                matched = locator.count()
                visible = sum(1 for i in range(min(matched, MAX_COUNTED)) if locator.nth(i).is_visible())
            except Exception:
                matched = visible = None
            counts[key] = {"matched": matched, "visible": visible}
        return counts

    def login(self) -> None:
        try:
            self._login()
        except CourierError as error:
            self._note_drift(error, LOGIN_SELECTORS)
            raise

    def _login(self) -> None:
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

        error_seen = False
        refused_at: float | None = None
        submitted_at = 0.0
        # Milliseconds after the submit click when each marker first showed.
        first_seen: dict[str, int | None] = {"login_error": None, "logged_in": None}

        def seen(key: str) -> bool:
            if not self._visible(key):
                return False
            if first_seen[key] is None:
                first_seen[key] = int((time.monotonic() - submitted_at) * 1000)
            return True

        def outcome() -> str | None:
            # Success only on the logged-in marker; a refusal only from the
            # login answer. The error marker alone never ends the wait.
            nonlocal error_seen, refused_at
            if self._guard.captcha_seen or self._captcha_on_page():
                return "captcha"
            if self._guard.violations:
                return "guard"
            if self._visible("otp_marker"):
                return "otp"
            if seen("logged_in"):
                return "ok"
            if seen("login_error"):
                error_seen = True
            if self._answer_verdict() == "refused":
                refused_at = time.monotonic() if refused_at is None else refused_at
                # The error shown agrees with the answer; otherwise give a code
                # page or the landing page a moment before calling it refused.
                if error_seen or time.monotonic() - refused_at >= REFUSAL_SETTLE_MS / 1000:
                    return "failed"
            return None

        # The login write is open only from the submit click to the outcome,
        # once, and only for a body that carries this login's username.
        if self.before_submit is not None:
            self.before_submit()
        self._guard.open_write("login", uses=1, markers=body_markers(self._credentials.username))
        try:
            submitted_at = time.monotonic()
            try:
                submit.click()
            except Exception as exc:
                self._check_guard(during_login=True)
                raise CourierError("LL_LAYOUT_DRIFT", "submit") from exc
            result = self._wait_for(outcome, self._config.step_ms)
        finally:
            self._guard.close_write("login")
        verdict = self._answer_verdict()
        if result is None and verdict == "refused":
            result = "failed"  # the answer came too near the end of the wait to settle
        reason = {
            "ok": "logged_in_shown", "otp": "code_page_shown", "captcha": "bot_check",
            "guard": "guard_refused", "failed": "answer_refused",
        }.get(result) or self._unclear_reason(verdict, error_seen)
        self.login_report = self._login_report(reason, error_seen, first_seen)
        self._check_guard(during_login=True)
        if result == "ok":
            self._logged_in = True
            return
        if result == "otp":
            raise CourierError("LL_OTP_REQUIRED")
        if result == "failed":
            raise CourierError("LL_LOGIN_FAILED")
        raise CourierError("LL_LOGIN_UNCLEAR", reason)

    def _answer_verdict(self) -> str | None:
        """'refused', 'accepted' or None (no answer yet, or it does not say)."""

        if self._login_answer is None:
            return None
        status, fields = self._login_answer
        if status in REFUSED_STATUSES:
            return "refused"
        rule = self._config.login_result
        if rule is None or not 200 <= status < 300 or rule.field not in fields:
            return None
        value = fields[rule.field]
        if not isinstance(value, (str, int, bool)):
            return None  # an object, list, null or decimal: the answer does not say
        return "accepted" if rule.accepts(value) else "refused"

    def _unclear_reason(self, verdict: str | None, error_seen: bool) -> str:
        if self._login_answer is None:
            return "no_login_answer"
        if verdict == "accepted":
            return "answer_accepted_no_logged_in"
        if error_seen:
            return "error_shown_answer_unclear"
        return "answer_unclear_nothing_shown"

    def _login_report(self, reason: str, error_seen: bool, first_seen: dict[str, int | None]) -> dict[str, Any]:
        """The login block: fixed reason, answer status and masked result
        fields, whether the error marker showed, when each marker first showed
        (ms after the submit click, null if never), outcome marker counts."""

        answer = None
        if self._login_answer is not None:
            status, fields = self._login_answer
            answer = {"status": status, "fields": {k: self._shown_value(v) for k, v in fields.items()}}
        return {"reason": reason, "answer": answer, "login_error_shown": error_seen,
                "first_seen_ms": dict(first_seen), "selectors": self._selector_counts(OUTCOME_SELECTORS)}

    def _shown_value(self, value: Any) -> Any:
        if isinstance(value, bool) or (isinstance(value, int) and abs(value) < 10**6):
            return value
        if isinstance(value, str) and self._guard.shows(value):
            return value
        return "{v}"

    def wait_for_landing(self) -> None:
        """Shape capture ends here: let the page after the login finish loading
        and its requests settle (at most one step's time each), so the shapes
        hold the landing page's own requests too."""

        for state in ("load", "networkidle"):
            try:
                self._page.wait_for_load_state(state, timeout=self._config.step_ms)
            except Exception:
                pass  # a slow or busy landing page still ends the capture; the guard has the shapes
        self._check_guard()

    @property
    def _has_picker(self) -> bool:
        return "year_picker" in self._config.selectors

    def list_statements(self) -> list[str]:
        try:
            return self._list_statements()
        except CourierError as error:
            self._note_drift(error, STATEMENT_SELECTORS)
            raise

    def _list_statements(self) -> list[str]:
        """Months listed on the statement page, newest first as the page shows them.
        With a year picker: the picker's year and, while fewer than 12 months are
        listed, the year before."""

        self._goto(self._config.statements_path)
        if not self._has_picker:
            months = [m for m, _ in self._read_rows(None)]
            self._check_guard()
            return months
        year = self._picker_year()
        months = [m for m, _ in self._read_rows(year)]
        if len(months) < LIST_MONTHS and self._select_year(year - 1, missing_ok=True):
            months += [m for m, _ in self._read_rows(year - 1)]
        self._check_guard()
        return months

    def _read_rows(self, year: int | None) -> list[tuple[str, Any]]:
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
        found: list[tuple[str, Any]] = []
        for index in range(min(count, 60)):
            row = rows.nth(index)
            try:
                text = self._single(row, "row_month").inner_text()
            except CourierError:
                raise
            except Exception as exc:
                raise CourierError("LL_LAYOUT_DRIFT", "row month") from exc
            month = parse_month_text(text, year)
            if month is None or month in dict(found) or (year is not None and not month.startswith(str(year))):
                raise CourierError("LL_LAYOUT_DRIFT", "row month")
            found.append((month, row))
        self._check_guard()
        return found

    def _picker_year(self) -> int:
        picker = self._single(self._page, "year_picker")
        try:
            if "year_option" in self._config.selectors:
                text = picker.inner_text() or picker.input_value()
            else:  # a <select>: its chosen option
                text = picker.locator("option:checked").inner_text()
        except Exception as exc:
            raise CourierError("LL_LAYOUT_DRIFT", "year picker") from exc
        years = set(_YEAR.findall(text or ""))
        if len(years) != 1:
            raise CourierError("LL_LAYOUT_DRIFT", "year picker")
        return int(years.pop())

    def _select_year(self, year: int, *, missing_ok: bool = False) -> bool:
        """Switch the year picker (a page control; any request it sends is still
        decided by the guard). False when the year is not offered and missing_ok."""

        picker = self._single(self._page, "year_picker")
        before = self._row_texts()
        try:
            option_selector = self._config.selectors.get("year_option")
            if option_selector is None:
                labels = [t.strip() for t in picker.locator("option").all_inner_texts()]
                if str(year) not in labels:
                    return self._year_missing(missing_ok)
                picker.select_option(label=str(year))
            else:
                picker.click()
                option = self._page.locator(option_selector.replace("{year}", str(year)))
                if self._wait_for(lambda: option.count() or None, self._config.step_ms) is None:
                    self._page.keyboard.press("Escape")
                    return self._year_missing(missing_ok)
                if option.count() != 1:
                    raise CourierError("LL_LAYOUT_DRIFT", "year option")
                option.click()
        except CourierError:
            raise
        except Exception as exc:
            self._check_guard()
            raise CourierError("LL_LAYOUT_DRIFT", "year picker") from exc
        if self._wait_for(lambda: True if self._picker_year() == year else None, self._config.step_ms) is None:
            raise CourierError("LL_LAYOUT_DRIFT", "year picker")
        # Give the rows a moment to change; a stale row is still caught when a
        # download's server-named file shows another month.
        self._wait_for(lambda: True if self._row_texts() != before else None, min(YEAR_SETTLE_MS, self._config.step_ms))
        self._check_guard()
        return True

    def _year_missing(self, missing_ok: bool) -> bool:
        if missing_ok:
            return False
        raise CourierError("LL_LAYOUT_DRIFT", "year not offered")

    def _row_texts(self) -> list[str]:
        try:
            return self._page.locator(self._config.selectors["statement_row"]).all_inner_texts()
        except Exception:
            return []

    def download(self, month: str, kind: str) -> tuple[bytes, bool]:
        try:
            return self._download(month, kind)
        except CourierError as error:
            self._note_drift(error, STATEMENT_SELECTORS)
            raise

    def _download(self, month: str, kind: str) -> tuple[bytes, bool]:
        """The file's bytes, and whether the server's file name carried dates
        that were checked against the month."""

        year = None
        if self._has_picker:
            year = int(month[:4])
            if self._picker_year() != year:
                self._select_year(year)
        row = dict(self._read_rows(year)).get(month)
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
            try:
                with open(download.path(), "rb") as handle:
                    data = handle.read()
                # The server's own file name (never printed) may carry the
                # statement's dates: both must be in the month asked for.
                named = server_name_months(download.suggested_filename)
            finally:
                try:
                    download.delete()
                except Exception:
                    pass
            if named is not None and named != (month, month):
                raise CourierError("LL_FILE_INVALID", "statement month mismatch")
        except CourierError:
            raise
        except Exception as exc:
            self._check_guard()
            raise CourierError("LL_LAYOUT_DRIFT", "download did not start") from exc
        finally:
            self._guard.close_write("statement_export")
        self._check_guard()
        return data, named is not None
