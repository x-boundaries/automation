"""PlaywrightPortal: the only code that drives the courier portal.

Session mode: a person signed in to the portal in a plain browser window that
the bot does not control (see session.py). The bot opens that same browser
profile (Playwright persistent context, the full Chromium build, headless
unless ``session.headed``) and decides every request the browser starts with
the ReadOnlyGuard:

* writes, page loads (main frame and popups) and every request to an answer
  host are sent by the bot itself with redirects off; a redirect is passed
  back to the browser only when its target is allowed, and a write redirected
  with its method kept (307/308) is always refused, so a redirect target is
  checked before it is requested;
* other reads go out through the browser, which follows their redirects on its
  own; a response for a target the guard refuses stops the run afterwards;
* websockets are never connected; in-page route changes are checked too.

The page may renew its own sign-in once per run (the pinned ``refresh``
write); nothing else can sign in. The bot never opens the sign-in page, never
types anything and never loads, solves, skips or waits on a human check.

Any sign that the saved sign-in has ended stops the run at once with
LL_SIGN_IN_NEEDED and one fixed reason, with no retry and no second page:

* ``login_page``: a page load of, redirect to or in-page route to a sign-in path;
* ``human_check``: a request to a bot-check host, or a captcha frame or marker
  (the refused hCaptcha SDK script load alone is quiet, see guard.py);
* ``session_refused``: an answer host's HTTP 401/403, or its JSON ``ret`` being
  10001, 10004, 42401 or 42402 (the only field of an answer that is read);
* ``refresh_refused``: the renewal answered anything but ``ret`` 0, or a second
  renewal in one run (refused by the guard);
* ``no_session``: the page shows the signed-out state;
* ``unexpected_response``: a 5xx page load, a non-zero ``ret`` on an operation
  the statement page needs (``session.needed_operations``), or the signed-in
  page not showing within one step's time.

The account is checked before anything is listed or downloaded, and a
keep-alive is LL_OK only once it matched. The page shows no account name, so
the check reads the portal's own answer to one pinned read operation
(``account.source``, e.g. ``_m=get_corporate`` on an answer host): from an
HTTP 2xx, ``ret`` 0 answer it reads one configured field only, keeps whether
its sha256 equals ``account.expected_sha256`` and drops the rest. Any answer
in the run whose field is another account stops with LL_WRONG_ACCOUNT; the
signs above and guard refusals win over it. No matching answer within one
step's time is LL_LAYOUT_DRIFT ``account_source`` with a count-only note. The
value itself is never kept or printed.

A statement file may be slow. ``timeouts.download_ms`` counts from the last
step of its download (see FileWait), and the requests the bot sends meanwhile
may take that long too, not only one page step. A file that was asked for and
does not come is LL_FILE_INVALID, because the page did its part. So is a wait
that ends while a request sent after the click has no answer: the page may need
it for the file. That one keeps the selector counts, since it may also be a
request of its own. A click after which the page asks for nothing is
LL_LAYOUT_DRIFT.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from .config import AccountSource, Config
from .errors import CourierError
from .files import parse_month_text, server_name_months
from .guard import REFRESH_PURPOSE, Decision, ReadOnlyGuard, operation_pinned, shown_word

POLL_MS = 100
CAPTCHA_FRAME_HINTS = ("recaptcha", "hcaptcha", "turnstile", "captcha", "arkoselabs")
METHOD_KEEPING_REDIRECTS = (307, 308)
LIST_MONTHS = 12          # with a year picker, read the year before while fewer are listed
YEAR_SETTLE_MS = 2000     # wait at most this long for rows to change after a year switch
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
# Selector keys whose match counts a drift reports (keys only, never the
# selector text); at most MAX_COUNTED elements are checked for visibility.
SESSION_SELECTORS = ("logged_in", "signed_out", "captcha_marker")
STATEMENT_SELECTORS = ("statement_row", "row_month", "year_picker", "summary_download", "breakdown_download")
MAX_COUNTED = 50
REFUSED_STATUSES = (401, 403)                        # an answer host's "not signed in"
REFUSED_RETS = frozenset({10001, 10004, 42401, 42402})  # the portal's "sign-in no longer valid" answers
MAX_ANSWER_BYTES = 256 * 1024                        # a larger answer is not read
# Chromium refuses a profile another browser process holds open.
PROFILE_IN_USE_HINTS = ("processsingleton", "already in use", "profile appears to be in use")


MAX_NOTE_KEYS = 32                                   # key names a drift note shows at most


def account_digest(text: str) -> str:
    """sha256 of the account value, trimmed, single-spaced and lower case."""

    return hashlib.sha256(" ".join((text or "").split()).lower().encode("utf-8")).hexdigest()


def answer_json(body: bytes) -> dict | None:
    """A JSON answer's top-level object, or None (too large, not JSON, not an object)."""

    if len(body) > MAX_ANSWER_BYTES:
        return None
    try:
        data = json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def ret_of(data: dict | None) -> int | None:
    """The answer object's top-level integer ``ret``, or None."""

    ret = data.get("ret") if data is not None else None
    return ret if isinstance(ret, int) and not isinstance(ret, bool) else None


def as_attachment(headers: dict[str, str], sent: list[dict[str, str]]) -> dict[str, str]:
    """An answer's headers with Content-Disposition made ``attachment``, so the
    browser downloads it. Other headers are kept, and so is a file name the
    server gave (the month check reads it).

    ``sent`` is the answer's header list (Playwright's ``headers_array``). The
    first Content-Disposition is read from it, because ``headers`` holds a
    repeated header as one string joined by ", ", which a file name may hold too."""

    kept = {k: v for k, v in headers.items() if k.lower() != "content-disposition"}
    given = next((h["value"] for h in sent if h["name"].lower() == "content-disposition"), "")
    _, _, params = given.partition(";")
    kept["content-disposition"] = "attachment" + ("; " + params.strip() if params.strip() else "")
    return kept


def _value_type(value: object) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string" if value.strip() else "blank"
    if value is None:
        return "null"
    return "list" if isinstance(value, list) else "object" if isinstance(value, dict) else "other"


class AccountAnswerCheck:
    """Owns the account check from the portal's own answer (see the module notes).

    For each HTTP 2xx, ``ret`` 0 answer to the pinned operation it reads one
    field; a string or number is hashed at once and only whether the hash
    matched is kept. For a drift note it keeps counts and the shape of the
    latest such answer along the field path: whether the field is there, its
    type, and the key names of the last object on the path (plain words only,
    the rest counted). Never a value, never any other part of the answer."""

    def __init__(self, source: AccountSource, expected_sha256: str) -> None:
        self._operation = source.operation
        self._field = source.field
        self._expected = expected_sha256
        self.matched = False
        self.mismatched = False
        self._seen = 0
        self._ret_zero = 0
        self._shape: dict[str, object] = {"field_present": False, "field_type": "missing", "keys_at": "",
                                          "data_keys": [], "other_keys": 0}

    def pinned(self, query: str) -> bool:
        return operation_pinned((self._operation,), query)

    def note(self, status: int, data: dict | None) -> None:
        """One answer to the pinned operation: its status and parsed object (or None)."""

        self._seen += 1
        if not (200 <= status < 300 and ret_of(data) == 0):
            return
        self._ret_zero += 1
        node: object = data
        holder, depth, holder_depth = data, 0, 0   # holder: the last object on the path
        for key in self._field:
            if not isinstance(node, dict) or key not in node:
                break
            node, depth = node[key], depth + 1
            if isinstance(node, dict):
                holder, holder_depth = node, depth
        present = depth == len(self._field)
        kind = _value_type(node) if present else "missing"
        names = sorted(k for k in holder if shown_word(k))[:MAX_NOTE_KEYS]
        self._shape = {"field_present": present, "field_type": kind,
                       "keys_at": ".".join(self._field[:holder_depth]), "data_keys": names,
                       "other_keys": len(holder) - len(names)}
        if kind in ("string", "number"):
            if account_digest(str(node)) == self._expected:
                self.matched = True
            else:
                self.mismatched = True

    def drift_note(self) -> dict[str, object]:
        """Counts and key names only: enough to fix ``account.source.field`` in one edit."""

        return {"operation_seen": self._seen, "ret_zero": self._ret_zero, **self._shape}


NOT_ANSWERED = "request not answered"


class FileWait:
    """Owns the wait for one statement file: how long it may still last and what came of it.

    The time limit starts again at each step of the download: the click is
    done, the page asks for the file, the file has arrived. So a slow step never
    uses up the time of the next one. Each step counts once: the wait always ends."""

    def __init__(self, limit_ms: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit_ms = limit_ms
        self.download: Any = None
        self._clock = clock
        self._steps: set[str] = set()
        self._open: set[Any] = set()   # the page's requests sent since the wait began, not ended yet
        self._lost = False
        self._deadline = clock() + limit_ms / 1000

    def _step(self, name: str) -> None:
        if name not in self._steps:
            self._steps.add(name)
            self._deadline = self._clock() + self.limit_ms / 1000

    def clicked(self) -> None:
        self._step("clicked")

    def asked(self) -> None:
        self._step("asked")

    def arrived(self) -> None:
        self._step("arrived")

    def sent(self, request: Any) -> None:
        """The page sent a request. It never makes the wait longer."""

        self._open.add(request)

    def ended(self, request: Any) -> None:
        self._open.discard(request)

    def lost(self) -> None:
        """A request that the bot sent for the page got no answer in time."""

        self._lost = True

    def started(self, download: Any) -> None:
        """The browser has the file (its "download" event); only the first one counts."""

        if self.download is None:
            self.download = download

    @property
    def over(self) -> bool:
        return self.download is not None or self._clock() >= self._deadline

    def error(self) -> CourierError:
        """Why there is no file: it was on its way and did not come, or the page never asked for one."""

        if self.download is not None:
            return CourierError("LL_FILE_INVALID", "download broke off")
        if "asked" in self._steps:
            return CourierError("LL_FILE_INVALID", "file did not come")
        if "clicked" not in self._steps:
            return CourierError("LL_LAYOUT_DRIFT", "download button not clicked")
        # A request that is still open is as unanswered as one whose time ran out: which of the two it is
        # depends only on how long after the click the page sent it.
        if self._lost or self._open:
            return CourierError("LL_FILE_INVALID", NOT_ANSWERED)
        return CourierError("LL_LAYOUT_DRIFT", "download did not start")


class PlaywrightPortal:
    """Owns the browser for one run: persistent context, guard wiring, session
    checks, keep-alive, list and download."""

    def __init__(self, config: Config, guard: ReadOnlyGuard) -> None:
        self._config = config
        self._guard = guard
        self._playwright = None
        self._context = None
        self._page = None
        self._passed: set[Any] = set()
        self._signs: list[str] = []
        self._file_wait: FileWait | None = None  # set only while a statement file is waited for
        self._answer_hosts = frozenset(config.answer_hosts)
        self.account = AccountAnswerCheck(config.account_source, config.expected_account_sha256)
        # Numbers only, for the run's JSON line.
        self.answers = {"read": 0, "renewals": 0, "other_nonzero": 0}

    # --- lifecycle -------------------------------------------------------

    def __enter__(self) -> "PlaywrightPortal":
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise CourierError("LL_BROWSER_UNAVAILABLE", "playwright missing") from exc
        try:
            self._playwright = sync_playwright().start()
            self._context = self._playwright.chromium.launch_persistent_context(
                str(self._config.profile_dir),
                channel="chromium",
                headless=not self._config.headed,
                accept_downloads=True,
                service_workers="block",
                locale="en-SG",
                timezone_id="Asia/Singapore",
            )
        except Exception as exc:
            in_use = any(hint in str(exc).lower() for hint in PROFILE_IN_USE_HINTS)
            self.close()
            if in_use:
                raise CourierError("LL_RUN_IN_PROGRESS", "profile_in_use") from None
            raise CourierError("LL_BROWSER_UNAVAILABLE", "launch") from exc
        self._context.set_default_timeout(self._config.step_ms)
        self._wire(self._context)
        if self._config.has_refresh_write:
            self._guard.open_write(REFRESH_PURPOSE, uses=1)  # the page's own renewal, once per run
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        # Closing the context cleanly lets the browser save a renewed sign-in to the profile.
        for closer in (
            lambda: self._context and self._context.close(),
            lambda: self._playwright and self._playwright.stop(),
        ):
            try:
                closer()
            except Exception:
                pass
        self._context = self._playwright = self._page = None

    # --- guard wiring ----------------------------------------------------

    def _wire(self, context: Any) -> None:
        """Put the guard in front of every request, websocket, response and page."""

        context.route("**/*", self._on_route)
        context.route_web_socket(re.compile(r".*"), self._on_websocket)
        context.on("response", self._on_response)
        context.on("request", self._on_request)
        context.on("requestfinished", self._on_request_end)
        context.on("requestfailed", self._on_request_end)
        context.on("page", self._on_page)
        for page in context.pages:  # the profile's first page exists before the "page" event
            self._on_page(page)

    def _on_request(self, request: Any) -> None:
        if self._file_wait:
            self._file_wait.sent(request)

    def _on_request_end(self, request: Any) -> None:
        if self._file_wait:
            self._file_wait.ended(request)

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

    @staticmethod
    def _resource_type(request: Any) -> str:
        """The browser's label for the request ("script", "document", ...); ""
        when it cannot be read, which the guard never takes for a script."""

        try:
            value = request.resource_type
        except Exception:
            return ""
        return value if isinstance(value, str) else ""

    def _on_route(self, route: Any) -> None:
        request = route.request
        navigation = self._is_main_navigation(request)
        decision = self._guard.decide(request.method, request.url, navigation=navigation,
                                      resource_type=self._resource_type(request))
        self._guard.record(decision)
        if not decision.allowed:
            route.abort("blockedbyclient")
            return
        if decision.category not in ("write", "navigation") and decision.host not in self._answer_hosts:
            self._passed.add(request)
            route.continue_()
            return
        # Writes, page loads and answer-host requests: send with redirects off,
        # check any redirect target before the browser may follow it, and read
        # the answer's status and `ret`.
        wait = self._file_wait
        is_file = decision.reason == "statement_download"
        if wait and is_file:
            wait.asked()
        try:
            response = route.fetch(max_redirects=0, timeout=wait.limit_ms if wait else self._config.step_ms)
        except Exception:
            if wait:
                wait.lost()
            # "aborted" leaves the statement page as it is. "failed" would open the browser's own error
            # page, which the guard takes for a page outside the statement pages.
            route.abort("aborted" if is_file else "failed")
            return
        if 300 <= response.status < 400 and response.headers.get("location"):
            target = urljoin(request.url, response.headers["location"])
            keeps_method = response.status in METHOD_KEEPING_REDIRECTS
            follow = self._guard.decide(request.method if keeps_method else "GET", target, navigation=navigation)
            if decision.category == "write" and keeps_method:
                # Never re-send a write somewhere else, whatever the target.
                self._guard.record(Decision(False, "write", "write_redirect_refused", follow.method,
                                            follow.host, follow.path_shape, follow.captcha, decision.purpose))
                route.abort("blockedbyclient")
                return
            if not follow.allowed:
                if follow.reason == "login_page":
                    self._guard.record(follow)  # the portal sent the browser to its sign-in page
                else:
                    category = "navigation" if navigation else (
                        "write" if decision.category == "write" else follow.category)
                    self._guard.record(Decision(False, category, "redirect_refused", follow.method,
                                                follow.host, follow.path_shape, follow.captcha, decision.purpose))
                route.abort("blockedbyclient")
                return
        else:
            self._note_answer(request.url, decision, response, navigation)
        self._passed.add(request)
        if is_file and 200 <= response.status < 300:
            if wait:
                wait.arrived()
            # A statement file reached by a page load always goes to the download
            # path: a plain or inline PDF would otherwise open in the viewer.
            route.fulfill(response=response, headers=as_attachment(response.headers, response.headers_array))
            return
        route.fulfill(response=response)

    def _note_answer(self, url: str, decision: Decision, response: Any, navigation: bool) -> None:
        """Turn an answer into a sign (see the module notes). Reads the status
        and, from an answer host's JSON, the top-level `ret`; from the pinned
        account operation's answer also the one account field."""

        status = int(response.status)
        if navigation and status >= 500:
            self._sign("unexpected_response")
        if decision.host not in self._answer_hosts:
            return
        self.answers["read"] += 1
        if status in REFUSED_STATUSES:
            self._sign("session_refused")
            return
        try:
            data = answer_json(response.body())
        except Exception:
            data = None
        ret = ret_of(data)
        if decision.category == "read" and self.account.pinned(urlsplit(url).query):
            self.account.note(status, data)
        del data
        if decision.purpose == REFRESH_PURPOSE:
            self.answers["renewals"] += 1
            if ret in REFUSED_RETS:
                self._sign("session_refused")
            elif not (200 <= status < 300 and ret == 0):
                self._sign("refresh_refused")
            return
        if ret in REFUSED_RETS:
            self._sign("session_refused")
        elif ret is not None and ret != 0:
            query = urlsplit(url).query
            if self._config.needed_operations and operation_pinned(self._config.needed_operations, query):
                self._sign("unexpected_response")
            else:
                self.answers["other_nonzero"] += 1

    def _sign(self, reason: str) -> None:
        if reason not in self._signs:
            self._signs.append(reason)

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

    def _check(self, *, look: bool = True) -> None:
        """Stop at once on any sign the session ended, then on any guard refusal.
        A refused hCaptcha SDK script load is not a sign (the guard keeps it
        out of captcha_seen); a captcha frame or marker always is."""

        if self._guard.captcha_seen or (look and self._captcha_on_page()):
            raise CourierError("LL_SIGN_IN_NEEDED", "human_check")
        if self._guard.login_page_seen:
            raise CourierError("LL_SIGN_IN_NEEDED", "login_page")
        if "session_refused" in self._signs:
            raise CourierError("LL_SIGN_IN_NEEDED", "session_refused")
        if self._guard.refresh_refused or "refresh_refused" in self._signs:
            raise CourierError("LL_SIGN_IN_NEEDED", "refresh_refused")
        if "unexpected_response" in self._signs:
            raise CourierError("LL_SIGN_IN_NEEDED", "unexpected_response")
        if self._guard.violations:
            raise CourierError("LL_GUARD_BLOCKED", self._guard.violations[0].reason)
        if self.account.mismatched:  # any answer in this run for another account
            raise CourierError("LL_WRONG_ACCOUNT")

    # --- page helpers ----------------------------------------------------

    def _goto(self, path: str) -> None:
        try:
            self._page.goto(self._config.url(path), wait_until="domcontentloaded")
        except Exception as exc:
            self._check()
            raise CourierError("LL_LAYOUT_DRIFT", "page did not open") from exc
        self._check()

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
        if self._page is None:
            return False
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

    # --- drift -----------------------------------------------------------

    def _note_drift(self, error: CourierError, keys: tuple[str, ...]) -> None:
        """On a layout drift, and on a wait that ends without an answer (the page
        may have changed too), add the drift key and count-only selector numbers
        (matched, visible) so the next run can tell why. No text, no values."""

        if error.drift is not None or (error.code != "LL_LAYOUT_DRIFT" and error.detail != NOT_ANSWERED):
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

    # --- portal steps ----------------------------------------------------

    def open_session(self) -> dict[str, object]:
        """Open the statement page with the saved sign-in, wait for the
        signed-in page and check the account. Returns {"match", "masked"}."""

        try:
            return self._open_session()
        except CourierError as error:
            self._note_drift(error, SESSION_SELECTORS)
            raise

    def _open_session(self) -> dict[str, object]:
        self._goto(self._config.statements_path)

        def state() -> str | None:
            self._check()
            if self._visible("signed_out"):
                return "signed_out"
            if self._visible("logged_in"):
                return "signed_in"
            return None

        outcome = self._wait_for(state, self._config.step_ms)
        self._check()
        if outcome == "signed_out":
            raise CourierError("LL_SIGN_IN_NEEDED", "no_session")
        if outcome is None:
            raise CourierError("LL_SIGN_IN_NEEDED", "unexpected_response")
        return self._check_account()

    def _check_account(self) -> dict[str, object]:
        """Wait up to one step for a matching account answer (it may have come
        already). _check stops first on a session sign, a guard refusal or an
        answer for another account."""

        def matched() -> bool | None:
            self._check()
            return True if self.account.matched else None

        self._wait_for(matched, self._config.step_ms)
        self._check()
        if not self.account.matched:
            error = CourierError("LL_LAYOUT_DRIFT", "account_source")
            error.drift = {"key": "account_source", "selectors": self._selector_counts(SESSION_SELECTORS),
                           "account_source": self.account.drift_note()}
            raise error
        return {"match": True, "masked": self._config.masked_account}

    def keep_alive(self) -> None:
        """Stay on the statement page until its requests settle (one step's time
        at most each), so the page can renew its sign-in. Reads nothing else."""

        for state in ("load", "networkidle"):
            try:
                self._page.wait_for_load_state(state, timeout=self._config.step_ms)
            except Exception:
                pass  # a busy page still ends the visit; the guard and the signs decide
        self._check()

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
        """Months listed on the statement page (already open), newest first as the
        page shows them. With a year picker: the picker's year and, while fewer
        than 12 months are listed, the year before."""

        if not self._has_picker:
            months = [m for m, _ in self._read_rows(None)]
            self._check()
            return months
        year = self._picker_year()
        months = [m for m, _ in self._read_rows(year)]
        if len(months) < LIST_MONTHS and self._select_year(year - 1, missing_ok=True):
            months += [m for m, _ in self._read_rows(year - 1)]
        self._check()
        return months

    def _read_rows(self, year: int | None) -> list[tuple[str, Any]]:
        rows_selector = self._config.selectors["statement_row"]

        def rows_ready() -> int | None:
            self._check()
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
        self._check()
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
            self._check()
            raise CourierError("LL_LAYOUT_DRIFT", "year picker") from exc
        if self._wait_for(lambda: True if self._picker_year() == year else None, self._config.step_ms) is None:
            raise CourierError("LL_LAYOUT_DRIFT", "year picker")
        # Give the rows a moment to change; a stale row is still caught when a
        # download's server-named file shows another month.
        self._wait_for(lambda: True if self._row_texts() != before else None, min(YEAR_SETTLE_MS, self._config.step_ms))
        self._check()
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
        self._check()  # never click once the session has ended or the guard refused something
        self._guard.open_write("statement_export", uses=1)
        wait = self._file_wait = FileWait(self._config.download_ms)
        self._page.on("download", wait.started)
        try:
            # The wait below is for the file. Without no_wait_after, a click that starts the page load
            # itself would wait for the file too, under its own shorter limit.
            button.click(no_wait_after=True)
            wait.clicked()
            while not wait.over:
                self._page.wait_for_timeout(POLL_MS)
            download = wait.download
            if download is None:
                self._check()
                raise wait.error()
            failure = download.failure()
            if failure:
                self._check()
                raise wait.error()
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
            self._check()
            raise wait.error() from exc
        finally:
            self._page.remove_listener("download", wait.started)
            self._file_wait = None
            self._guard.close_write("statement_export")
        self._check()
        return data, named is not None
