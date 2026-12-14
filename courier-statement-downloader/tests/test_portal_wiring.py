"""PlaywrightPortal's request and response handlers, driven with stand-in objects.

These cover what the loopback browser tests cannot reach: a read whose
redirect the browser follows on its own (Chromium refuses cross-host loopback
follow-ups from a page the bot served itself), exact redirect handling for
writes and page loads, and how each portal answer turns into a stop reason.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
import tempfile
import unittest

from courier_statement_downloader.config import parse_config
from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.guard import PathTemplate, ReadRule
from courier_statement_downloader.portal import PlaywrightPortal, account_digest, answer_ret

PORTAL = "https://portal.example.com"
API = "https://api.example.com"
RENEW = API + "/index.php/?_m=refresh_token"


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
        "account": {"expected_sha256": account_digest("Example Trading Pte Ltd"), "masked": "***ltd"},
        "alert": {"enabled": False},
        "selectors": {k: "#" + k for k in ("logged_in", "account_marker", "statement_row", "row_month",
                                            "summary_download", "breakdown_download")},
        "files": {"label": "Courier"},
        "paths": {"state_dir": str(root / "state"), "staging_dir": str(root / "staging")},
    })


class FakeFrame:
    parent_frame = None


class FakeRequest:
    def __init__(self, method: str, url: str, *, navigation: bool = False, frame_unreadable: bool = False) -> None:
        self.method = method
        self.url = url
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
                 body: bytes = b"") -> None:
        self.request = request
        self.status = status
        self.headers = {"location": location} if location else {}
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

    def fetch(self, max_redirects: int):
        assert max_redirects == 0
        self.actions.append("fetch")
        if self._fetch_fails:
            raise RuntimeError("network")
        return self._response

    def continue_(self) -> None:
        self.actions.append("continue")

    def abort(self, code: str) -> None:
        self.actions.append("abort:" + code)

    def fulfill(self, response) -> None:
        self.actions.append("fulfill")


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
        self.assertEqual(answer_ret(b'{"ret": 0}'), 0)
        self.assertEqual(answer_ret(b'\xef\xbb\xbf{"ret": 10001}'), 10001)
        for body in (b'{"data": {"ret": 0}}', b'[{"ret": 0}]', b'{"ret": 1.5}', b'{"ret": null}', b"\xff",
                     b'{"ret": 0, "pad": "' + b"x" * 300_000 + b'"}'):
            with self.subTest(body=body[:30]):
                self.assertIsNone(answer_ret(body))

    # --- page loads --------------------------------------------------------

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

    def test_human_check_host_stops_with_human_check(self) -> None:
        route = self.route(FakeRequest("GET", "https://hcaptcha.com/1/api.js"))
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

    def test_account_digest_is_normalised(self) -> None:
        self.assertEqual(account_digest("  Example   Trading\nPte LTD "), account_digest("example trading pte ltd"))
        self.assertNotEqual(account_digest("Example Trading Pte Ltd."), account_digest("example trading pte ltd"))


if __name__ == "__main__":
    unittest.main()
