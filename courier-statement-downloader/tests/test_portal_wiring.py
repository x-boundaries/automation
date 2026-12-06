"""PlaywrightPortal's request and response handlers, driven with stand-in objects.

These cover what the loopback browser tests cannot reach: a read whose
redirect the browser follows on its own (Chromium refuses cross-host loopback
follow-ups from a page the bot served itself), and exact redirect handling for
writes and page loads.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from courier_statement_downloader.guard import body_markers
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
    def __init__(self, request: FakeRequest, status: int = 200, location: str | None = None) -> None:
        self.request = request
        self.status = status
        self.headers = {"location": location} if location else {}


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

    # --- responses the guard never passed --------------------------------

    def test_response_for_a_refused_target_is_a_violation(self) -> None:
        followed = FakeRequest("GET", "https://elsewhere.example.net/pixel.gif")
        self.portal._on_response(FakeResponse(followed))
        self.assertEqual(self.reasons(), ["response_after_refusal"])

    def test_response_for_a_passed_request_is_not_checked_again(self) -> None:
        self.guard.open_write("login", uses=1, markers=body_markers("bot@example.com"))
        request = FakeRequest("POST", API + "/api/login", body=LOGIN_BODY)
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
        request = FakeRequest("POST", API + "/api/login", body=LOGIN_BODY)
        route = self.route(request, FakeResponse(None, 307, "/api/login"))
        self.assertEqual(route.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["write_redirect_refused"])

    def test_write_redirect_to_a_page_get_is_checked(self) -> None:
        self.guard.open_write("login", uses=1, markers=body_markers("bot@example.com"))
        ok = self.route(FakeRequest("POST", API + "/api/login", body=LOGIN_BODY),
                        FakeResponse(None, 303, PORTAL + "/assets/done.json"))
        self.assertEqual(ok.actions, ["fetch", "fulfill"])
        self.guard.open_write("login", uses=1, markers=body_markers("bot@example.com"))
        bad = self.route(FakeRequest("POST", API + "/api/login", body=LOGIN_BODY),
                         FakeResponse(None, 303, "https://elsewhere.example.net/next"))
        self.assertEqual(bad.actions, ["fetch", "abort:blockedbyclient"])
        self.assertEqual(self.reasons(), ["redirect_refused"])

    def test_refused_write_is_never_fetched(self) -> None:
        route = self.route(FakeRequest("POST", API + "/api/login", body=LOGIN_BODY))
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

    def test_refused_read_is_aborted_without_a_violation(self) -> None:
        route = self.route(FakeRequest("GET", "https://tracker.example.net/t.js"))
        self.assertEqual(route.actions, ["abort:blockedbyclient"])
        self.assertEqual(self.reasons(), [])
        self.assertEqual(len(self.guard.refused), 1)


if __name__ == "__main__":
    unittest.main()
