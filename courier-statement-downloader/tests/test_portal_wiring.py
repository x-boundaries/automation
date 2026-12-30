"""PlaywrightPortal's request and response handlers, driven with stand-in objects.

These cover what the loopback browser tests cannot reach: a read whose
redirect the browser follows on its own (Chromium refuses cross-host loopback
follow-ups from a page the bot served itself), exact redirect handling for
writes and page loads, and how each portal answer turns into a stop reason.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
import tempfile
import time
import unittest

from courier_statement_downloader.config import parse_config
from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.guard import PathTemplate, ReadRule
from courier_statement_downloader.portal import FileWait, PlaywrightPortal, account_digest, answer_json, ret_of

PORTAL = "https://portal.example.com"
API = "https://api.example.com"
RENEW = API + "/index.php/?_m=refresh_token"
CORP = "_m=get_corporate"
FAKE_NAME = "Example Trading Pte Ltd"
OTHER_NAME = "Other Example Sdn Bhd"


def corp_answer(name=FAKE_NAME, ret=0, **data) -> bytes:
    """A fake profile answer: the company name field plus any other data keys."""

    return json.dumps({"ret": ret, "data": {"corp_id": 999, "corp_name": name, **data}}).encode("utf-8")


def wiring_config(root: Path, **guard):
    return parse_config({
        "schema": "courier-statement-config/v2",
        "portal": {"name": "Courier", "base_url": PORTAL, "statements_path": "/settings/statements",
                   "login_paths": ["/login"]},
        "guard": {"read_hosts": ["api.example.com"], "answer_hosts": ["api.example.com"],
                  "writes": [{"purpose": "refresh", "method": "POST", "host": "api.example.com",
                              "path": "/index.php/", "operations": ["_m=refresh_token"]}],
                  "download_paths": ["/files/{id}"], **guard},
        "session": {"profile_dir": str(root / "profile"), "needed_operations": ["_m=statement_list"]},
        "account": {"expected_sha256": account_digest(FAKE_NAME), "masked": "***ltd",
                    "source": {"operation": CORP, "field": "data.corp_name"}},
        "alert": {"enabled": False},
        "selectors": {k: "#" + k for k in ("logged_in", "statement_row", "row_month",
                                            "summary_download", "breakdown_download")},
        "files": {"label": "Courier"},
        "paths": {"state_dir": str(root / "state"), "staging_dir": str(root / "staging")},
    })


class FakeFrame:
    parent_frame = None


class FakeRequest:
    def __init__(self, method: str, url: str, *, navigation: bool = False, frame_unreadable: bool = False,
                 resource_type: str = "other") -> None:
        self.method = method
        self.url = url
        self.resource_type = resource_type
        self._navigation = navigation
        self._frame_unreadable = frame_unreadable

    def is_navigation_request(self) -> bool:
        return self._navigation

    @property
    def frame(self):
        if self._frame_unreadable:
            raise RuntimeError("frame not available yet")
        return FakeFrame()


class FakeResponse:
    def __init__(self, request: FakeRequest | None, status: int = 200, location: str | None = None,
                 body: bytes = b"", headers: dict[str, str] | list[tuple[str, str]] | None = None) -> None:
        self.request = request
        self.status = status
        # As Playwright's APIResponse: headers_array holds every header the server sent, in order; headers has
        # lower-case names and one string each, a repeated header joined by ", " (set-cookie by a newline).
        sent = ([("location", location)] if location else []) + list(
            headers.items() if isinstance(headers, dict) else headers or [])
        self.headers_array = [{"name": name, "value": value} for name, value in sent]
        self.headers: dict[str, str] = {}
        for name, value in sent:
            name = name.lower()
            joint = "\n" if name == "set-cookie" else ", "
            self.headers[name] = self.headers[name] + joint + value if name in self.headers else value
        self._body = body
        self.body_reads = 0

    def body(self) -> bytes:
        self.body_reads += 1
        return self._body


class FakeRoute:
    def __init__(self, request: FakeRequest, response: FakeResponse | None = None, fetch_fails: bool = False) -> None:
        self.request = request
        self._response = response
        self._fetch_fails = fetch_fails
        self.actions: list[str] = []
        self.fulfilled_headers: dict[str, str] | None = None
        self.fetch_timeout: int | None = None

    def fetch(self, max_redirects: int, timeout: int):
        assert max_redirects == 0
        self.fetch_timeout = timeout
        self.actions.append("fetch")
        if self._fetch_fails:
            raise RuntimeError("network")
        return self._response

    def continue_(self) -> None:
        self.actions.append("continue")

    def abort(self, code: str) -> None:
        self.actions.append("abort:" + code)

    def fulfill(self, response, headers: dict[str, str] | None = None) -> None:
        self.actions.append("fulfill")
        self.fulfilled_headers = headers


class FakeWebSocket:
    def __init__(self, url: str) -> None:
        self.url = url
        self.connected = False

    def connect_to_server(self):
        self.connected = True


class FakePage:
    def __init__(self) -> None:
        self.listeners: dict[str, object] = {}

    def on(self, event: str, handler) -> None:
        self.listeners[event] = handler


class FakeWaitPage:
    """Only what the account wait needs: a pause."""

    def wait_for_timeout(self, ms: int) -> None:
        time.sleep(ms / 1000)


class FakeContext:
    """Records what the portal registers on its browser context."""

    def __init__(self, pages=()) -> None:
        self.routes: list[tuple[object, object]] = []
        self.socket_routes: list[tuple[object, object]] = []
        self.listeners: dict[str, object] = {}
        self.pages = list(pages)

    def route(self, pattern, handler) -> None:
        self.routes.append((pattern, handler))

    def route_web_socket(self, pattern, handler) -> None:
        self.socket_routes.append((pattern, handler))

    def on(self, event: str, handler) -> None:
        self.listeners[event] = handler


class FileWaitTests(unittest.TestCase):
    """The time limit and the outcome of one wait, on a clock the test moves (seconds)."""

    def setUp(self) -> None:
        self.now = 0.0
        self.wait = FileWait(10_000, clock=lambda: self.now)

    def test_each_step_starts_the_limit_again_but_only_once(self) -> None:
        for step in (self.wait.clicked, self.wait.asked, self.wait.arrived):
            self.now += 9
            self.assertFalse(self.wait.over)
            step()
        self.now += 9
        for step in (self.wait.clicked, self.wait.asked, self.wait.arrived):
            step()  # a page that repeats a step gets no more time
        self.assertFalse(self.wait.over)
        self.now += 1
        self.assertTrue(self.wait.over)

    def test_the_wait_ends_with_the_first_download(self) -> None:
        self.wait.started("first")
        self.wait.started("second")
        self.assertTrue(self.wait.over)
        self.assertEqual(self.wait.download, "first")

    def test_only_a_page_that_never_asked_for_a_file_is_a_changed_page(self) -> None:
        drift, invalid = "LL_LAYOUT_DRIFT", "LL_FILE_INVALID"
        cases = {"the click did not go through": ((), drift, "download button not clicked"),
                 "clicked only": (("clicked",), drift, "download did not start"),
                 "asked": (("clicked", "asked"), invalid, "file did not come"),
                 "asked, and another request got no answer": (("clicked", "asked", "lost"), invalid,
                                                              "file did not come"),
                 "a request got no answer": (("clicked", "lost"), invalid, "request not answered"),
                 "arrived": (("clicked", "asked", "arrived"), invalid, "file did not come")}
        for name, (steps, code, detail) in cases.items():
            with self.subTest(case=name):
                wait = FileWait(10_000, clock=lambda: self.now)
                for step in steps:
                    getattr(wait, step)()
                self.assertEqual((wait.error().code, wait.error().detail), (code, detail))

    def test_a_request_still_open_when_the_wait_ends_got_no_answer(self) -> None:
        self.wait.clicked()
        self.wait.sent("first")
        self.wait.sent("second")
        self.wait.ended("first")
        self.wait.ended("older than the click")
        self.assertEqual((self.wait.error().code, self.wait.error().detail),
                         ("LL_FILE_INVALID", "request not answered"))
        self.wait.ended("second")
        self.assertEqual(self.wait.error().detail, "download did not start")

    def test_open_requests_never_make_the_wait_longer(self) -> None:
        self.wait.clicked()
        for second in range(1, 10):
            self.now = second
            self.wait.sent(second)
        self.now = 10
        self.assertTrue(self.wait.over)

    def test_a_file_that_breaks_off_is_a_failed_download(self) -> None:
        self.wait.clicked()
        self.wait.started("first")
        self.assertEqual((self.wait.error().code, self.wait.error().detail), ("LL_FILE_INVALID", "download broke off"))


class PortalWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = wiring_config(Path(self._tmp.name))
        self.guard = self.config.build_guard()
        self.portal = PlaywrightPortal(self.config, self.guard)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def route(self, request, response=None, **kwargs) -> FakeRoute:
        route = FakeRoute(request, response, **kwargs)
        self.portal._on_route(route)
        return route

    def reasons(self) -> list[str]:
        return [d.reason for d in self.guard.violations]

    def stop(self) -> tuple[str, str] | None:
        try:
            self.portal._check(look=False)
        except CourierError as error:
            return error.code, error.detail
        return None

    # --- what the portal registers on its browser context ----------------

    def test_context_wiring_sends_everything_through_the_guard(self) -> None:
        first = FakePage()  # the profile's own first page exists before any "page" event
        context = FakeContext(pages=[first])
        self.portal._wire(context)
        self.assertIn("framenavigated", first.listeners)
        # every request
        self.assertEqual([p for p, _ in context.routes], ["**/*"])
        route = FakeRoute(FakeRequest("POST", API + "/api/orders"))
        context.routes[0][1](route)
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        # every websocket, to any address
        [(pattern, on_socket)] = context.socket_routes
        self.assertTrue(isinstance(pattern, re.Pattern) and pattern.fullmatch("wss://ws.example.net/any"))
        socket = FakeWebSocket("wss://ws.example.net/any")
        on_socket(socket)
        self.assertFalse(socket.connected)
        # every response
        context.listeners["response"](FakeResponse(FakeRequest("GET", "https://elsewhere.example.net/x")))
        self.assertEqual(self.reasons()[-1], "response_after_refusal")
        # every new page gets the in-page route check
        page = FakePage()
        context.listeners["page"](page)
        self.assertIn("framenavigated", page.listeners)

    def test_websocket_is_recorded_and_never_connected(self) -> None:
        socket = FakeWebSocket(PORTAL.replace("https", "wss") + "/live")
        self.portal._on_websocket(socket)
        self.assertFalse(socket.connected)
        self.assertEqual([d.reason for d in self.guard.refused], ["websocket_refused"])

    # --- responses the guard never passed --------------------------------

    def test_response_for_a_refused_target_is_a_violation(self) -> None:
        followed = FakeRequest("GET", "https://elsewhere.example.net/pixel.gif")
        self.portal._on_response(FakeResponse(followed))
        self.assertEqual(self.reasons(), ["response_after_refusal"])

    def test_response_for_a_passed_request_is_not_checked_again(self) -> None:
        self.guard.open_write("refresh", uses=1)
        request = FakeRequest("POST", RENEW)
        self.route(request, FakeResponse(None, 200, body=b'{"ret": 0}'))
        self.assertIn(request, self.portal._passed)
        self.portal._on_response(FakeResponse(request))  # its step is used up by now
        self.assertEqual(self.reasons(), [])

    def test_response_for_an_allowed_read_is_fine(self) -> None:
        self.portal._on_response(FakeResponse(FakeRequest("GET", PORTAL + "/assets/app.js")))
        self.assertEqual(self.reasons(), [])

    # --- writes ------------------------------------------------------------

    def test_write_redirect_keeping_the_method_is_never_followed(self) -> None:
        self.guard.open_write("refresh", uses=1)
        route = self.route(FakeRequest("POST", RENEW), FakeResponse(None, 307, "/api/orders"))
        self.assertEqual(route.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["write_redirect_refused"])
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "refresh_refused"))

    def test_write_redirect_to_a_page_get_is_checked(self) -> None:
        self.guard.open_write("refresh", uses=2)
        ok = self.route(FakeRequest("POST", RENEW), FakeResponse(None, 303, PORTAL + "/assets/done.json"))
        self.assertEqual(ok.actions, ["fetch", "fulfill"])
        bad = self.route(FakeRequest("POST", RENEW), FakeResponse(None, 303, "https://elsewhere.example.net/next"))
        self.assertEqual(bad.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["redirect_refused"])

    def test_refused_write_is_never_fetched(self) -> None:
        route = self.route(FakeRequest("POST", API + "/index.php/?_m=login"))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["write_not_allowed"])
        self.assertEqual(self.stop(), ("LL_GUARD_BLOCKED", "write_not_allowed"))

    # --- the page's own renewal -------------------------------------------

    def renewal(self, status: int, body: bytes) -> tuple[str, str] | None:
        self.guard.open_write("refresh", uses=1)
        route = self.route(FakeRequest("POST", RENEW), FakeResponse(None, status, body=body))
        self.assertEqual(route.actions, ["fetch", "fulfill"])
        return self.stop()

    def test_good_renewal_is_no_stop(self) -> None:
        self.assertIsNone(self.renewal(200, b'{"ret": 0, "data": {"access_token": "canary-token-0"}}'))
        self.assertEqual(self.portal.answers, {"read": 1, "renewals": 1, "other_nonzero": 0})

    def test_renewal_answers_that_end_the_session(self) -> None:
        cases = {
            "expired for good 10001": (200, b'{"ret": 10001}', "session_refused"),
            "expired for good 10004": (200, b'{"ret": 10004, "msg": "Fake"}', "session_refused"),
            "not signed in 42401": (200, b'{"ret": 42401}', "session_refused"),
            "HTTP 401": (401, b"", "session_refused"),
            "HTTP 403": (403, b'{"ret": 0}', "session_refused"),
            "another ret": (200, b'{"ret": 5}', "refresh_refused"),
            "server error": (500, b"error", "refresh_refused"),
            "not JSON": (200, b"<html>Fake</html>", "refresh_refused"),
            "no ret": (200, b'{"data": {}}', "refresh_refused"),
            "ret as text": (200, b'{"ret": "0"}', "refresh_refused"),
            "ret as true": (200, b'{"ret": true}', "refresh_refused"),
        }
        for name, (status, body, reason) in cases.items():
            with self.subTest(name=name):
                self.setUp()
                self.assertEqual(self.renewal(status, body), ("LL_SIGN_IN_NEEDED", reason))
                self.tearDown()

    def test_a_second_renewal_is_refused_and_stops_the_run(self) -> None:
        self.portal._config = self.config
        self.guard.open_write("refresh", uses=1)
        first = self.route(FakeRequest("POST", RENEW), FakeResponse(None, 200, body=b'{"ret": 0}'))
        second = self.route(FakeRequest("POST", RENEW), FakeResponse(None, 200, body=b'{"ret": 0}'))
        self.assertEqual((first.actions, second.actions), (["fetch", "fulfill"], ["abort:blockedbyclient"]))
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "refresh_refused"))

    # --- other portal answers ----------------------------------------------

    def answer(self, query: str, status: int, body: bytes) -> FakeRoute:
        return self.route(FakeRequest("GET", API + "/index.php/?" + query), FakeResponse(None, status, body=body))

    def test_answer_host_reads_are_fetched_and_read_for_ret_only(self) -> None:
        route = self.answer("_m=statement_list", 200, b'{"ret": 0, "data": {"rows": 3}}')
        self.assertEqual(route.actions, ["fetch", "fulfill"])
        self.assertIsNone(self.stop())

    def test_answers_that_end_the_session(self) -> None:
        for name, (query, status, body) in {
            "HTTP 401 on any operation": ("_m=banner", 401, b""),
            "HTTP 403": ("_m=statement_list", 403, b""),
            "42401 on any operation": ("_m=banner", 200, b'{"ret": 42401, "msg": "Fake"}'),
            "42402": ("_m=statement_list", 200, b'{"ret": 42402}'),
            "10001": ("_m=statement_list", 200, b'{"ret": 10001}'),
        }.items():
            with self.subTest(name=name):
                self.setUp()
                self.answer(query, status, body)
                self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "session_refused"))
                self.tearDown()

    def test_a_needed_operation_that_fails_is_unexpected(self) -> None:
        self.answer("_m=statement_list&lang=en", 200, b'{"ret": 30005, "msg": "Busy"}')
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "unexpected_response"))

    def test_a_widget_that_fails_is_counted_only(self) -> None:
        self.answer("_m=banner", 200, b'{"ret": 7}')
        self.answer("_m=banner", 200, b"not json")
        self.answer("_m=banner", 200, b'{"ret": 0, "pad": "' + b"x" * 300_000 + b'"}')
        self.assertIsNone(self.stop())
        self.assertEqual(self.portal.answers, {"read": 3, "renewals": 0, "other_nonzero": 1})

    def test_answers_of_other_hosts_are_never_read(self) -> None:
        response = FakeResponse(None, 200, body=b'{"ret": 10001}')
        route = self.route(FakeRequest("GET", PORTAL + "/settings/statements", navigation=True), response)
        self.assertEqual(route.actions, ["fetch", "fulfill"])
        self.assertEqual(response.body_reads, 0)
        self.assertIsNone(self.stop())
        self.assertEqual(self.route(FakeRequest("GET", PORTAL + "/assets/app.js")).actions, ["continue"])

    def test_answer_ret_reads_the_top_level_number_only(self) -> None:
        self.assertEqual(ret_of(answer_json(b'{"ret": 0}')), 0)
        self.assertEqual(ret_of(answer_json(b'\xef\xbb\xbf{"ret": 10001}')), 10001)
        for body in (b'{"data": {"ret": 0}}', b'[{"ret": 0}]', b'{"ret": 1.5}', b'{"ret": null}', b"\xff",
                     b'{"ret": 0, "pad": "' + b"x" * 300_000 + b'"}'):
            with self.subTest(body=body[:30]):
                self.assertIsNone(ret_of(answer_json(body)))

    # --- page loads --------------------------------------------------------

    def test_a_statement_file_page_load_is_always_handed_over_as_a_download(self) -> None:
        file_url = PORTAL + "/files/a1b2c3.pdf"
        for given, sent in (({}, "attachment"),
                            ({"Content-Disposition": "inline"}, "attachment"),
                            ({"content-disposition": 'inline; filename="s.pdf"'}, 'attachment; filename="s.pdf"'),
                            ({"content-disposition": 'attachment; filename="s.pdf"'}, 'attachment; filename="s.pdf"')):
            with self.subTest(given=given):
                response = FakeResponse(None, 200, headers={"content-type": "application/pdf", **given})
                route = self.route(FakeRequest("GET", file_url, navigation=True), response)
                self.assertEqual(route.actions, ["fetch", "fulfill"])
                self.assertEqual(route.fulfilled_headers, {"content-type": "application/pdf",
                                                           "content-disposition": sent})
        # Not a file answer, or not a statement file: the answer goes on as it came.
        for url, status in ((file_url, 404), (file_url, 500), (PORTAL + "/settings/statements", 200)):
            with self.subTest(url=url, status=status):
                route = self.route(FakeRequest("GET", url, navigation=True),
                                   FakeResponse(None, status, headers={"content-type": "text/html"}))
                self.assertEqual((route.actions, route.fulfilled_headers), (["fetch", "fulfill"], None))

    def test_a_repeated_disposition_keeps_the_first_value_only(self) -> None:
        # Two headers reach the page handler joined by ", ", which a file name may hold too: only the header
        # list tells them apart.
        for first, sent in (('inline; filename="a.pdf"', 'attachment; filename="a.pdf"'),
                            ('inline; filename="a, b.pdf"', 'attachment; filename="a, b.pdf"'),
                            ("inline", "attachment"), ("inline;  ", "attachment")):
            with self.subTest(first=first):
                response = FakeResponse(None, 200, headers=[
                    ("Content-Type", "application/pdf"), ("Content-Disposition", first),
                    ("Content-Length", "9"), ("content-disposition", 'attachment; filename="b.pdf"')])
                route = self.route(FakeRequest("GET", PORTAL + "/files/a1b2c3.pdf", navigation=True), response)
                self.assertEqual(route.fulfilled_headers, {"content-type": "application/pdf", "content-length": "9",
                                                           "content-disposition": sent})

    def test_page_redirect_to_an_order_page_is_never_followed(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/settings/statements", navigation=True),
                           FakeResponse(None, 302, "/orders/new"))
        self.assertEqual(route.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["redirect_refused"])

    def test_page_redirect_to_the_sign_in_page_stops_with_login_page(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/settings/statements", navigation=True),
                           FakeResponse(None, 302, "/login?next=%2Fsettings%2Fstatements"))
        self.assertEqual(route.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["login_page"])
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "login_page"))

    def test_the_bot_never_loads_the_sign_in_page(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/login", navigation=True))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "login_page"))

    def test_in_page_route_to_the_sign_in_page_stops_with_login_page(self) -> None:
        frame = FakeFrame()
        frame.url = PORTAL + "/login"
        self.portal._on_frame_navigated(frame)
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "login_page"))

    def test_page_server_error_is_unexpected(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/settings/statements", navigation=True),
                           FakeResponse(None, 503, body=b"busy"))
        self.assertEqual(route.actions, ["fetch", "fulfill"])
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "unexpected_response"))

    def test_popup_first_load_counts_as_a_page_load(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/wallet/topup", navigation=True, frame_unreadable=True))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["forbidden_action"])

    def test_page_fetch_failure_aborts(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/settings/statements", navigation=True), fetch_fails=True)
        self.assertEqual(route.actions, ["fetch", "abort:failed"])

    # --- waiting for a statement file --------------------------------------

    def test_the_wait_knows_every_request_the_page_has_open(self) -> None:
        context = FakeContext()
        self.portal._wire(context)
        for ending in ("requestfinished", "requestfailed"):
            with self.subTest(ending=ending):
                # An image: not one of the requests that the bot sends for the page.
                request = FakeRequest("GET", PORTAL + "/logo.png")
                context.listeners["request"](request)  # no file is waited for: nothing to note
                self.portal._file_wait = wait = FileWait(1000)
                wait.clicked()
                self.assertEqual(wait.error().detail, "download did not start")
                context.listeners["request"](request)
                self.assertEqual(wait.error().detail, "request not answered")
                context.listeners[ending](request)
                self.assertEqual(wait.error().detail, "download did not start")
                self.portal._file_wait = None
                context.listeners[ending](request)

    def test_only_requests_during_a_download_may_take_the_download_limit(self) -> None:
        requests = {"file": FakeRequest("GET", PORTAL + "/files/a1b2c3.pdf", navigation=True),
                    "answer": FakeRequest("GET", API + "/index.php/?_m=statement_list")}
        for name, request in requests.items():
            for waiting, limit in ((False, self.config.step_ms), (True, self.config.download_ms)):
                with self.subTest(request=name, waiting=waiting):
                    self.portal._file_wait = FileWait(self.config.download_ms) if waiting else None
                    route = self.route(request, FakeResponse(None, 200, body=b'{"ret": 0}'))
                    self.assertEqual(route.fetch_timeout, limit)
        self.assertNotEqual(self.config.step_ms, self.config.download_ms)

    def test_a_file_that_gets_no_answer_leaves_the_page_and_fails_the_download(self) -> None:
        self.portal._file_wait = wait = FileWait(1000)
        route = self.route(FakeRequest("GET", PORTAL + "/files/a1b2c3.pdf", navigation=True), fetch_fails=True)
        self.assertEqual(route.actions, ["fetch", "abort:aborted"])  # "failed" would open an error page
        self.assertEqual(self.reasons(), [])
        self.assertEqual(wait.error().code, "LL_FILE_INVALID")

    def test_human_check_host_stops_with_human_check(self) -> None:
        route = self.route(FakeRequest("GET", "https://hcaptcha.com/1/api.js"))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "human_check"))

    def test_refused_human_check_sdk_script_does_not_stop(self) -> None:
        route = self.route(FakeRequest("GET", "https://js.hcaptcha.com/1/api.js?render=explicit",
                                       resource_type="script"))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])  # never loaded
        self.assertIsNone(self.stop())
        self.assertEqual(self.guard.summary()["captcha_script_refused"], 1)

    def test_human_check_sdk_url_loaded_as_anything_but_a_script_stops(self) -> None:
        for resource_type in ("document", "fetch", "other"):
            with self.subTest(resource_type=resource_type):
                self.guard = self.config.build_guard()
                self.portal = PlaywrightPortal(self.config, self.guard)
                route = self.route(FakeRequest("GET", "https://js.hcaptcha.com/1/api.js",
                                               resource_type=resource_type))
                self.assertEqual(route.actions, ["abort:blockedbyclient"])
                self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "human_check"))

    def test_unreadable_resource_type_fails_closed(self) -> None:
        request = FakeRequest("GET", "https://js.hcaptcha.com/1/api.js")
        del request.resource_type  # reading it raises AttributeError
        route = self.route(request)
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "human_check"))

    def test_stop_reasons_have_a_fixed_order(self) -> None:
        # Several signs in one run: the human check wins, then the sign-in page,
        # then a refused session, a refused renewal, an unexpected answer.
        self.portal._sign("unexpected_response")
        self.assertEqual(self.stop()[1], "unexpected_response")
        self.portal._sign("refresh_refused")
        self.assertEqual(self.stop()[1], "refresh_refused")
        self.portal._sign("session_refused")
        self.assertEqual(self.stop()[1], "session_refused")
        self.route(FakeRequest("GET", PORTAL + "/login", navigation=True))
        self.assertEqual(self.stop()[1], "login_page")
        self.route(FakeRequest("GET", "https://www.google.com/recaptcha/api.js"))
        self.assertEqual(self.stop()[1], "human_check")

    # --- reads -------------------------------------------------------------

    def test_allowed_read_goes_through_the_browser(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/assets/app.js"))
        self.assertEqual(route.actions, ["continue"])

    def test_regional_read_operation_goes_through_and_its_writes_do_not(self) -> None:
        rule = ReadRule("{region}-gw.example.com", PathTemplate.parse("/index.php/"), ("_m=country_list",))
        config = replace(self.config, read_operations=(rule,))
        guard = config.build_guard()
        guard.open_write("refresh", uses=1)
        portal = PlaywrightPortal(config, guard)
        gateway = "https://br-gw.example.com/index.php/"
        actions = {}
        for name, request in {
            "country list": FakeRequest("GET", gateway + "?_m=country_list&hlang=es_mx"),
            "other operation": FakeRequest("GET", gateway + "?_m=get_geo_ip_location"),
            "post": FakeRequest("POST", gateway + "?_m=refresh_token"),
        }.items():
            route = FakeRoute(request, FakeResponse(None, 200))
            portal._on_route(route)
            actions[name] = route.actions
        self.assertEqual(actions, {"country list": ["continue"], "other operation": ["abort:blockedbyclient"],
                                   "post": ["abort:blockedbyclient"]})
        self.assertEqual([d.reason for d in guard.violations], ["write_not_allowed"])

    def test_refused_read_is_aborted_without_a_violation(self) -> None:
        route = self.route(FakeRequest("GET", "https://tracker.example.net/t.js"))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.reasons(), [])
        self.assertEqual(len(self.guard.refused), 1)

    # --- the account check: one pinned field of the portal's own profile answer ---

    def corp(self, body: bytes, status: int = 200, query: str = CORP, base: str = API) -> FakeRoute:
        return self.route(FakeRequest("GET", base + "/index.php/?" + query), FakeResponse(None, status, body=body))

    def again(self) -> None:
        self.tearDown()
        self.setUp()

    def check_account(self):
        """Run the account step with a short wait; the stop it raises, or its result."""

        self.portal._config = replace(self.config, step_ms=1000)
        self.portal._page = FakeWaitPage()
        try:
            return self.portal._check_account()
        except CourierError as error:
            return error

    def test_profile_answer_with_the_expected_name_passes(self) -> None:
        route = self.corp(corp_answer("  example   TRADING pte ltd "))
        self.assertEqual(route.actions, ["fetch", "fulfill"])
        self.assertIsNone(self.stop())
        self.assertEqual(self.check_account(), {"match": True, "masked": "***ltd"})
        # Only the outcome of the digest compare is kept, never the value.
        self.assertNotIn("example trading", repr(vars(self.portal.account)).lower())

    def test_profile_answer_for_another_account_stops_with_wrong_account(self) -> None:
        for name, value in {"other name": OTHER_NAME, "a number": 12345}.items():
            with self.subTest(name=name):
                self.again()
                self.corp(corp_answer(value))
                self.assertEqual(self.stop(), ("LL_WRONG_ACCOUNT", ""))
                error = self.check_account()
                self.assertEqual((error.code, error.drift), ("LL_WRONG_ACCOUNT", None))

    def test_two_profile_answers_that_differ_stop_with_wrong_account(self) -> None:
        for order in ((FAKE_NAME, OTHER_NAME), (OTHER_NAME, FAKE_NAME)):
            with self.subTest(order=order):
                self.again()
                for name in order:
                    self.corp(corp_answer(name))
                self.assertEqual(self.stop(), ("LL_WRONG_ACCOUNT", ""))

    def test_session_signs_and_guard_refusals_win_over_the_account(self) -> None:
        self.corp(corp_answer(OTHER_NAME))
        self.route(FakeRequest("POST", API + "/api/unknown-write"))
        self.assertEqual(self.stop(), ("LL_GUARD_BLOCKED", "write_not_allowed"))
        self.answer("_m=banner", 200, b'{"ret": 42401}')
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "session_refused"))
        self.again()
        self.corp(corp_answer(FAKE_NAME, ret=10001))
        self.assertEqual(self.stop(), ("LL_SIGN_IN_NEEDED", "session_refused"))
        self.assertEqual(self.check_account().detail, "session_refused")
        self.again()
        self.corp(b"", status=401)
        self.assertEqual(self.check_account().detail, "session_refused")

    def test_only_the_pinned_operations_answer_is_read_for_the_account(self) -> None:
        # The same field in another operation's answer, the operation pinned twice,
        # a longer operation name, and the pinned operation on a host whose answers
        # are not read: none counts, and none adds a key name to the drift note.
        self.answer("_m=banner", 200, corp_answer())
        self.answer("_m=statement_list", 200, corp_answer())
        self.corp(corp_answer(), query=CORP + "&" + CORP)
        self.corp(corp_answer(), query="_m=get_corporate_list")
        response = FakeResponse(None, 200, body=corp_answer())
        self.assertEqual(self.route(FakeRequest("GET", PORTAL + "/index.php/?" + CORP), response).actions,
                         ["continue"])
        self.assertEqual(response.body_reads, 0)
        self.assertIsNone(self.stop())
        error = self.check_account()
        self.assertEqual((error.code, error.detail), ("LL_LAYOUT_DRIFT", "account_source"))
        self.assertEqual(error.drift["account_source"], {
            "operation_seen": 0, "ret_zero": 0, "field_present": False, "field_type": "missing",
            "keys_at": "", "data_keys": [], "other_keys": 0})

    def test_a_missing_or_unusable_field_is_drift_with_a_count_only_note(self) -> None:
        empty = {"operation_seen": 0, "ret_zero": 0, "field_present": False, "field_type": "missing",
                 "keys_at": "", "data_keys": [], "other_keys": 0}
        seen = {**empty, "operation_seen": 1}
        read = {**seen, "ret_zero": 1, "keys_at": "data", "data_keys": ["corp_id", "corp_name"]}
        cases = {
            "no call": ([], empty),
            "ret not zero": ([(200, corp_answer(ret=30005))], seen),
            "HTTP 500": ([(500, corp_answer())], seen),
            "not JSON": ([(200, b"<html>busy</html>")], seen),
            "oversized": ([(200, corp_answer(pad="x" * 300_000))], seen),
            # Key names show only when they are plain words: ids, emails and
            # long names are counted, never shown.
            "field missing": ([(200, json.dumps({"ret": 0, "data": {
                "corp_id": 999, "corpType": 2, "100234": "x", "someone@example.com": 1, "a" * 40: 1,
            }}).encode("utf-8"))], {**read, "data_keys": ["corpType", "corp_id"], "other_keys": 3}),
            "data not an object": ([(200, json.dumps({"ret": 0, "data": FAKE_NAME}).encode("utf-8"))],
                                   {**seen, "ret_zero": 1, "data_keys": ["data", "ret"]}),
            "field an object": ([(200, corp_answer({"en": FAKE_NAME, "zh": FAKE_NAME}))],
                                {**read, "field_present": True, "field_type": "object", "keys_at": "data.corp_name",
                                 "data_keys": ["en", "zh"]}),
            "field a list": ([(200, corp_answer([FAKE_NAME]))], {**read, "field_present": True, "field_type": "list"}),
            "field null": ([(200, corp_answer(None))], {**read, "field_present": True, "field_type": "null"}),
            "field true": ([(200, corp_answer(True))], {**read, "field_present": True, "field_type": "boolean"}),
            "field blank": ([(200, corp_answer("   "))], {**read, "field_present": True, "field_type": "blank"}),
        }
        for name, (answers, note) in cases.items():
            with self.subTest(case=name):
                self.again()
                for status, body in answers:
                    self.corp(body, status=status)
                self.assertIsNone(self.stop())
                error = self.check_account()
                self.assertEqual((error.code, error.detail), ("LL_LAYOUT_DRIFT", "account_source"))
                self.assertEqual(error.drift["key"], "account_source")
                self.assertEqual(error.drift["account_source"], note)
                self.assertNotIn("example trading", json.dumps(error.drift).lower())

    def test_account_digest_is_normalised(self) -> None:
        self.assertEqual(account_digest("  Example   Trading\nPte LTD "), account_digest("example trading pte ltd"))
        self.assertNotEqual(account_digest("Example Trading Pte Ltd."), account_digest("example trading pte ltd"))


if __name__ == "__main__":
    unittest.main()
