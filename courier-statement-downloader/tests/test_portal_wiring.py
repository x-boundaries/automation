"""PlaywrightPortal's request and response handlers, driven with stand-in objects.

These cover what the loopback browser tests cannot reach: a read whose
redirect the browser follows on its own (Chromium refuses cross-host loopback
follow-ups from a page the bot served itself), and exact redirect handling for
writes and page loads.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
import tempfile
import unittest

from courier_statement_downloader.guard import PathTemplate, ReadRule, body_markers
from courier_statement_downloader.portal import Credentials, PlaywrightPortal
from tests.test_run_matrix import config_for

PORTAL = "https://portal.example.com"
API = "https://api.example.com"
LOGIN_BODY = b'{"u": "bot@example.com"}'


class FakeFrame:
    parent_frame = None


class FakeRequest:
    def __init__(self, method: str, url: str, *, navigation: bool = False, frame_unreadable: bool = False,
                 body: bytes | None = None) -> None:
        self.method = method
        self.url = url
        self.post_data_buffer = body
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
    def __init__(self, request: FakeRequest, status: int = 200, location: str | None = None,
                 body: bytes = b"") -> None:
        self.request = request
        self.status = status
        self.headers = {"location": location} if location else {}
        self._body = body

    def body(self) -> bytes:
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

    def __init__(self) -> None:
        self.routes: list[tuple[object, object]] = []
        self.socket_routes: list[tuple[object, object]] = []
        self.listeners: dict[str, object] = {}

    def route(self, pattern, handler) -> None:
        self.routes.append((pattern, handler))

    def route_web_socket(self, pattern, handler) -> None:
        self.socket_routes.append((pattern, handler))

    def on(self, event: str, handler) -> None:
        self.listeners[event] = handler


class PortalWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        config = config_for(Path(self._tmp.name))
        self.guard = config.build_guard()
        self.portal = PlaywrightPortal(config, self.guard, Credentials("bot@example.com", "x"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def route(self, request, response=None, **kwargs) -> FakeRoute:
        route = FakeRoute(request, response, **kwargs)
        self.portal._on_route(route)
        return route

    def reasons(self) -> list[str]:
        return [d.reason for d in self.guard.violations]

    # --- what the portal registers on its browser context ----------------

    def test_context_wiring_sends_everything_through_the_guard(self) -> None:
        context = FakeContext()
        self.portal._wire(context)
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
        self.guard.open_write("login", uses=1, markers=body_markers("bot@example.com"))
        request = FakeRequest("POST", API + "/api/login?_m=login", body=LOGIN_BODY)
        self.route(request, FakeResponse(None, 200))
        self.assertIn(request, self.portal._passed)
        self.portal._on_response(FakeResponse(request))  # its step is used up by now
        self.assertEqual(self.reasons(), [])

    def test_response_for_an_allowed_read_is_fine(self) -> None:
        self.portal._on_response(FakeResponse(FakeRequest("GET", PORTAL + "/assets/app.js")))
        self.assertEqual(self.reasons(), [])

    # --- writes ------------------------------------------------------------

    def test_write_redirect_keeping_the_method_is_never_followed(self) -> None:
        self.guard.open_write("login", uses=1, markers=body_markers("bot@example.com"))
        request = FakeRequest("POST", API + "/api/login?_m=login", body=LOGIN_BODY)
        route = self.route(request, FakeResponse(None, 307, "/api/login"))
        self.assertEqual(route.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["write_redirect_refused"])

    def test_write_redirect_to_a_page_get_is_checked(self) -> None:
        self.guard.open_write("login", uses=1, markers=body_markers("bot@example.com"))
        ok = self.route(FakeRequest("POST", API + "/api/login?_m=login", body=LOGIN_BODY),
                        FakeResponse(None, 303, PORTAL + "/assets/done.json"))
        self.assertEqual(ok.actions, ["fetch", "fulfill"])
        self.guard.open_write("login", uses=1, markers=body_markers("bot@example.com"))
        bad = self.route(FakeRequest("POST", API + "/api/login?_m=login", body=LOGIN_BODY),
                         FakeResponse(None, 303, "https://elsewhere.example.net/next"))
        self.assertEqual(bad.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["redirect_refused"])

    # --- the login answer ----------------------------------------------------

    def login_answer(self, status: int, body: bytes):
        self.guard.open_write("login", uses=1, markers=body_markers("bot@example.com"))
        route = self.route(FakeRequest("POST", API + "/api/login?_m=login", body=LOGIN_BODY),
                           FakeResponse(None, status, body=body))
        self.assertEqual(route.actions, ["fetch", "fulfill"])
        return self.portal._login_answer

    def test_login_answer_keeps_the_status_and_result_fields_only(self) -> None:
        body = b'{"ret": 10012, "msg": "Fake message", "data": {"token": "fake-token"}, "success": false}'
        self.assertEqual(self.login_answer(200, body), (200, {"ret": 10012, "success": False}))

    def test_login_answer_that_is_not_json_or_too_large_keeps_the_status(self) -> None:
        self.assertEqual(self.login_answer(401, b"<html>Fake</html>"), (401, {}))
        self.assertEqual(self.login_answer(200, b'{"ret": 0, "pad": "' + b"x" * 300_000 + b'"}'), (200, {}))
        self.assertEqual(self.login_answer(200, b'[{"ret": 0}]'), (200, {}))

    def test_other_answers_are_not_read_as_the_login(self) -> None:
        self.route(FakeRequest("GET", PORTAL + "/login", navigation=True),
                   FakeResponse(None, 200, body=b'{"ret": 0}'))
        self.assertIsNone(self.portal._login_answer)

    def test_refused_write_is_never_fetched(self) -> None:
        route = self.route(FakeRequest("POST", API + "/api/login?_m=login", body=LOGIN_BODY))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["write_step_closed"])

    # --- page loads --------------------------------------------------------

    def test_page_redirect_to_an_order_page_is_never_followed(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/settings/statements", navigation=True),
                           FakeResponse(None, 302, "/orders/new"))
        self.assertEqual(route.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["redirect_refused"])

    def test_page_redirect_to_login_is_followed(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/settings/statements", navigation=True),
                           FakeResponse(None, 302, "/login"))
        self.assertEqual(route.actions, ["fetch", "fulfill"])
        self.assertEqual(self.reasons(), [])

    def test_popup_first_load_counts_as_a_page_load(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/wallet/topup", navigation=True, frame_unreadable=True))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["forbidden_action"])

    def test_page_fetch_failure_aborts(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/login", navigation=True), fetch_fails=True)
        self.assertEqual(route.actions, ["fetch", "abort:failed"])

    # --- reads -------------------------------------------------------------

    def test_allowed_read_goes_through_the_browser(self) -> None:
        route = self.route(FakeRequest("GET", PORTAL + "/assets/app.js"))
        self.assertEqual(route.actions, ["continue"])

    def test_regional_read_operation_goes_through_and_its_writes_do_not(self) -> None:
        rule = ReadRule("{region}-gw.example.com", PathTemplate.parse("/index.php/"), ("_m=country_list",))
        config = replace(config_for(Path(self._tmp.name)), read_operations=(rule,))
        guard = config.build_guard(capture_login=True)
        portal = PlaywrightPortal(config, guard, Credentials("bot@example.com", "x"))
        gateway = "https://br-gw.example.com/index.php/"
        actions = {}
        for name, request in {
            "country list": FakeRequest("GET", gateway + "?_m=country_list&hlang=es_mx"),
            "other operation": FakeRequest("GET", gateway + "?_m=get_geo_ip_location"),
            "post": FakeRequest("POST", gateway + "?_m=country_list", body=LOGIN_BODY),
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


if __name__ == "__main__":
    unittest.main()
