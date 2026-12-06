"""ReadOnlyGuard decision table and path-template reader (default deny)."""

from __future__ import annotations

import unittest

from courier_statement_downloader.guard import (
    Decision,
    PathTemplate,
    body_markers,
    ReadOnlyGuard,
    TemplateError,
    WriteRule,
    has_forbidden_token,
    path_shape,
)

P = PathTemplate.parse
USERNAME = "bot@example.com"
LOGIN_BODY = b'{"u": "bot@example.com", "p": "x"}'


def make_guard(**overrides) -> ReadOnlyGuard:
    settings = dict(
        portal_scheme="https",
        portal_host="portal.example.com",
        read_hosts=["cdn.example.com", "api.example.com"],
        navigation_paths=[P("/login"), P("/settings/statements"), P("/")],
        writes=[
            WriteRule("login", "POST", "api.example.com", P("/api/login")),
            WriteRule("statement_export", "POST", "api.example.com", P("/api/statements/export/{month}")),
        ],
        download_hosts=["files.example.com"],
        download_paths=[P("/statements/files/{id}")],
        quiet_writes=[WriteRule("ignored", "POST", "api.example.com", P("/api/telemetry"))],
    )
    settings.update(overrides)
    return ReadOnlyGuard(**settings)


# (method, url, navigation, allowed, reason)
DECISIONS = [
    # pages
    ("GET", "https://portal.example.com/settings/statements", True, True, "statement_page"),
    ("GET", "https://portal.example.com/login", True, True, "statement_page"),
    ("GET", "https://portal.example.com/", True, True, "statement_page"),
    ("GET", "https://portal.example.com/orders", True, False, "forbidden_action"),
    ("GET", "https://portal.example.com/wallet/topup", True, False, "forbidden_action"),
    ("GET", "https://portal.example.com/settings/team", True, False, "forbidden_action"),
    ("GET", "https://portal.example.com/records", True, False, "page_not_allowed"),
    ("GET", "https://portal.example.com/settings/statements/extra", True, False, "page_not_allowed"),
    ("GET", "https://portal.example.com/settings/statements?tab=wallet", True, False, "forbidden_action"),
    ("GET", "https://portal.example.com/settings/../orders", True, False, "forbidden_action"),
    ("GET", "https://portal.example.com/settings/%2e%2e/records", True, False, "page_not_allowed"),
    ("GET", "https://evil.example.net/settings/statements", True, False, "page_not_allowed"),
    ("GET", "http://portal.example.com/settings/statements", True, False, "scheme_refused"),
    ("GET", "javascript:alert(1)", True, False, "scheme_refused"),
    ("GET", "https://files.example.com/statements/files/abc-123.pdf", True, True, "statement_download"),
    ("GET", "https://files.example.com/statements/files/..", True, False, "page_not_allowed"),
    ("GET", "https://files.example.com/other/abc", True, False, "page_not_allowed"),
    ("GET", "https://files.example.com/statements/files/order-1", True, False, "forbidden_action"),
    # writes
    ("POST", "https://api.example.com/api/login", False, True, "allowed_login"),
    ("post", "https://api.example.com/api/login", False, True, "allowed_login"),
    ("POST", "https://api.example.com/api/login", True, True, "allowed_login"),
    ("POST", "https://api.example.com/api/login?next=order", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/login/extra", False, False, "write_not_allowed"),
    ("PUT", "https://api.example.com/api/login", False, False, "write_not_allowed"),
    ("DELETE", "https://api.example.com/api/login", False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/v3/placeOrder", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/v3/create_payment_intent", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/login?rememberMe=1", False, True, "allowed_login"),
    ("PATCH", "https://api.example.com/api/statements/export/2026-11", False, False, "write_not_allowed"),
    ("POST", "https://other.example.com/api/login", False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/orders", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/v3/wallet/top-up", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/payments", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/v3/submit", False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/statements/export/2026-11", False, True, "allowed_statement_export"),
    ("POST", "https://api.example.com/api/statements/export/202611", False, True, "allowed_statement_export"),
    ("POST", "https://api.example.com/api/statements/export/26-11", False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/statements/export/2026-11/x", False, False, "write_not_allowed"),
    ("POST", "http://api.example.com/api/login", False, False, "scheme_refused"),
    ("POST", "https://api.example.com/api/telemetry", False, False, "quiet_refused"),
    # reads
    ("GET", "https://cdn.example.com/app.js", False, True, "read_host"),
    ("GET", "https://api.example.com/api/orders?page=1", False, True, "read_host"),
    ("GET", "https://tracker.example.net/t.js", False, False, "host_not_allowed"),
    ("GET", "https://www.google.com/recaptcha/api.js", False, False, "captcha_host"),
    ("GET", "https://challenges.cloudflare.com/turnstile/v0/api.js", False, False, "captcha_host"),
    # websockets
    ("GET", "wss://portal.example.com/socket", False, False, "websocket_refused"),
    ("GET", "ws://127.0.0.1/ws", False, False, "websocket_refused"),
]


class GuardDecisionTable(unittest.TestCase):
    def test_decision_table(self) -> None:
        guard = make_guard()
        # The table checks paths and hosts with both write steps open; the step
        # rules themselves are covered by WriteStepTests below.
        guard.open_write("login", uses=99, markers=body_markers(USERNAME))
        guard.open_write("statement_export", uses=99)
        for method, url, navigation, allowed, reason in DECISIONS:
            with self.subTest(method=method, url=url, navigation=navigation):
                decision = guard.decide(method, url, navigation=navigation, body=LOGIN_BODY)
                self.assertEqual((decision.allowed, decision.reason), (allowed, reason))

    def test_captcha_flag_only_for_bot_check_hosts(self) -> None:
        guard = make_guard()
        self.assertTrue(guard.decide("GET", "https://www.google.com/recaptcha/api.js", navigation=False).captcha)
        self.assertTrue(guard.decide("GET", "https://www.google.com/recaptcha/x", navigation=True).captcha)
        self.assertFalse(guard.decide("GET", "https://tracker.example.net/t.js", navigation=False).captcha)

    def test_record_semantics(self) -> None:
        guard = make_guard()
        read = guard.decide("GET", "https://tracker.example.net/t.js", navigation=False)
        page = guard.decide("GET", "https://portal.example.com/orders", navigation=True)
        write = guard.decide("POST", "https://api.example.com/api/v3/submit", navigation=False)
        quiet = guard.decide("POST", "https://api.example.com/api/telemetry", navigation=False)
        socket = guard.decide("GET", "wss://portal.example.com/socket", navigation=False)
        allowed = guard.decide("GET", "https://cdn.example.com/app.js", navigation=False)
        for decision in (read, page, write, quiet, socket, allowed):
            guard.record(decision)
        self.assertEqual(len(guard.refused), 5)
        self.assertEqual([d.reason for d in guard.violations], ["forbidden_action", "write_not_allowed"])
        self.assertFalse(guard.captcha_seen)

    def test_response_after_refusal_is_always_a_violation(self) -> None:
        guard = make_guard()
        guard.record_leak("GET", "https://tracker.example.net/t.js", False)
        guard.record_leak("GET", "https://cdn.example.com/app.js", False)
        self.assertEqual([d.reason for d in guard.violations], ["response_after_refusal"])

    def test_in_page_route_change_is_checked(self) -> None:
        guard = make_guard()
        self.assertTrue(guard.check_page_url("about:blank").allowed)
        self.assertTrue(guard.check_page_url("https://portal.example.com/settings/statements").allowed)
        self.assertFalse(guard.check_page_url("https://portal.example.com/orders/new").allowed)
        self.assertEqual(len(guard.violations), 1)

    def test_summary_never_holds_query_or_raw_ids(self) -> None:
        guard = make_guard()
        guard.record(guard.decide(
            "POST", "https://api.example.com/api/orders/123456789?token=secret-value", navigation=False))
        guard.record(guard.decide(
            "GET", "https://portal.example.com/x/0123456789abcdef0123?session=abc", navigation=True))
        text = repr(guard.summary())
        for leak in ("secret-value", "token", "session", "123456789", "0123456789abcdef"):
            self.assertNotIn(leak, text)

    def test_constructor_refusals(self) -> None:
        with self.assertRaises(ValueError):
            make_guard(portal_scheme="http")
        with self.assertRaises(ValueError):
            make_guard(portal_scheme="ftp")
        with self.assertRaises(ValueError):
            make_guard(writes=[WriteRule("login", "POST", "api.example.com", P("/api/orders/create"))])
        with self.assertRaises(ValueError):
            make_guard(read_hosts=["www.google.com"])
        with self.assertRaises(ValueError):
            make_guard(download_hosts=["challenges.cloudflare.com"])
        # loopback http is allowed for the test portal only
        guard = make_guard(portal_scheme="http", portal_host="127.0.0.1")
        self.assertTrue(guard.decide("GET", "http://127.0.0.1:5555/login", navigation=True).allowed)
        self.assertFalse(guard.decide("GET", "https://127.0.0.1:5555/login", navigation=True).allowed)


class WriteStepTests(unittest.TestCase):
    LOGIN = "https://api.example.com/api/login"
    EXPORT = "https://api.example.com/api/statements/export/2026-11"

    def test_login_write_refused_outside_its_step(self) -> None:
        guard = make_guard()
        decision = guard.decide("POST", self.LOGIN, navigation=False, body=LOGIN_BODY)
        self.assertEqual((decision.allowed, decision.reason), (False, "write_step_closed"))
        guard.record(decision)
        self.assertEqual(len(guard.violations), 1)

    def test_login_write_needs_the_username_in_its_body(self) -> None:
        guard = make_guard()
        guard.open_write("login", uses=1, markers=body_markers(USERNAME))
        order = b'{"op": "placeOrder", "amount": 999}'
        self.assertEqual(guard.decide("POST", self.LOGIN, navigation=False, body=order).reason,
                         "write_body_mismatch")
        self.assertEqual(guard.decide("POST", self.LOGIN, navigation=False, body=None).reason,
                         "write_body_mismatch")
        for body in (LOGIN_BODY, b"u=bot%40example.com&p=x", b"user=bot@example.com"):
            with self.subTest(body=body):
                self.assertTrue(guard.decide("POST", self.LOGIN, navigation=False, body=body).allowed)

    def test_each_step_is_used_once(self) -> None:
        guard = make_guard()
        guard.open_write("login", uses=1, markers=body_markers(USERNAME))
        first = guard.decide("POST", self.LOGIN, navigation=False, body=LOGIN_BODY)
        guard.record(first)
        second = guard.decide("POST", self.LOGIN, navigation=False, body=LOGIN_BODY)
        self.assertTrue(first.allowed)
        self.assertEqual((second.allowed, second.reason), (False, "write_step_closed"))

        guard.open_write("statement_export", uses=1)
        guard.record(guard.decide("POST", self.EXPORT, navigation=False))
        self.assertFalse(guard.decide("POST", self.EXPORT, navigation=False).allowed)
        guard.open_write("statement_export", uses=1)
        guard.close_write("statement_export")
        self.assertFalse(guard.decide("POST", self.EXPORT, navigation=False).allowed)

    def test_steps_do_not_open_each_other(self) -> None:
        guard = make_guard()
        guard.open_write("statement_export", uses=5)
        self.assertEqual(guard.decide("POST", self.LOGIN, navigation=False, body=LOGIN_BODY).reason,
                         "write_step_closed")

    def test_login_step_must_have_a_marker(self) -> None:
        with self.assertRaises(ValueError):
            make_guard().open_write("login", uses=1)
        with self.assertRaises(ValueError):
            make_guard().open_write("statement_export", uses=0)

    def test_leaked_write_response_is_a_violation_even_in_an_open_step(self) -> None:
        guard = make_guard()
        guard.open_write("statement_export", uses=1)
        guard.record_leak("POST", self.EXPORT, False)
        self.assertEqual([d.reason for d in guard.violations], ["response_after_refusal"])

    def test_body_markers(self) -> None:
        self.assertIn(b"bot%40example.com", body_markers(USERNAME))
        self.assertIn(b"bot@example.com", body_markers(USERNAME))
        self.assertIn(b'a\\"b', body_markers('a"b'))  # JSON-escaped form


class PathTemplateReader(unittest.TestCase):
    HOSTILE = [
        None, 123, b"/login", "", "login", "/", "//", "/a//b", "/a/", "/a/*", "/a/.*", "/a/(b)",
        "/a/../b", "/a/./b", "/a/{x}", "/a/{id}{id}", "/a/{ID}", "/a/b%2fc", "/a/b\\c", "/a?b",
        "/a#b", "/a b", "/a/é", "/a/​b", "/a/\nb", "/" + "a" * 300, "/a/{month}x",
    ]

    def test_hostile_templates_are_refused(self) -> None:
        for text in self.HOSTILE:
            with self.subTest(text=text):
                if text == "/":
                    self.assertEqual(P(text).segments, ())
                    continue
                with self.assertRaises(TemplateError):
                    P(text)

    def test_placeholders_match_one_segment(self) -> None:
        template = P("/statements/files/{id}")
        self.assertTrue(template.matches("/statements/files/ab-1_2.pdf"))
        for path in ("/statements/files/", "/statements/files/a/b", "/statements/files/.",
                     "/statements/files/..", "/statements/files/a%2fb", "/statements/files//a",
                     "/statements/files/.hidden", "/Statements/files/a"):
            with self.subTest(path=path):
                self.assertFalse(template.matches(path))
        self.assertTrue(P("/").matches("/"))
        self.assertFalse(P("/").matches("/x"))


class ForbiddenTokens(unittest.TestCase):
    def test_tokens(self) -> None:
        for text in ("/api/orders", "/v1/Order", "/wallet", "/top-up", "/topup", "/payments",
                     "/pay", "/team/invite", "/users/1", "/account/delete", "/checkout", "x=placeOrder", "/reorder", "/CreatePayment",
                     "/api/v1/walletTopUp", "/top_up"):
            with self.subTest(text=text):
                self.assertTrue(has_forbidden_token(text))
        for text in ("/settings/statements", "/login", "/api/session", "/statements/files/abc",
                     "/api/statements/export/2026-11", "/", "rememberMe=1", "/api/v2/auth/token"):
            with self.subTest(text=text):
                self.assertFalse(has_forbidden_token(text))

    def test_path_shape(self) -> None:
        self.assertEqual(path_shape("/api/orders/12345"), "/api/orders/{n}")
        self.assertEqual(path_shape("/f/0123456789abcdef"), "/f/{x}")
        self.assertEqual(path_shape("relative"), "/?")


if __name__ == "__main__":
    unittest.main()
