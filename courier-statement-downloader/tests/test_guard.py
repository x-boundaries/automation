"""ReadOnlyGuard decision table and path-template reader (default deny)."""

from __future__ import annotations

import unittest

from courier_statement_downloader.guard import (
    Decision,
    PathTemplate,
    body_markers,
    ReadOnlyGuard,
    ReadRule,
    TemplateError,
    WriteRule,
    has_forbidden_token,
    parse_host_pattern,
    path_shape,
    query_shape,
)

P = PathTemplate.parse


def Q(text: str) -> PathTemplate:
    """A quiet write's template, which may hold {n} once."""

    return PathTemplate.parse(text, digits=True)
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
        None, 123, b"/login", "", "login", "/", "//", "/a//b", "/a//", "/a/*", "/a/.*", "/a/(b)",
        "/a/../b", "/a/./b", "/a/{x}", "/a/{id}{id}", "/a/{ID}", "/a/b%2fc", "/a/b\\c", "/a?b",
        "/a#b", "/a b", "/a/é", "/a/​b", "/a/\nb", "/" + "a" * 300, "/a/{month}x",
        "/a/{n}{n}", "/a/v{n}x{n}", "/a/{N}", "/a/v{n}*", "/a/{n}/" + "/",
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

    def test_digits_inside_a_segment_and_a_trailing_slash(self) -> None:
        collect = Q("/api/v{n}/collect")
        self.assertTrue(collect.matches("/api/v2/collect"))
        self.assertTrue(collect.matches("/api/v10/collect"))
        for path in ("/api/v/collect", "/api/vx/collect", "/api/2/collect", "/api/v2/collect/",
                     "/api/v2/collect/x", "/api/v2a/collect", "/api/v٢/collect", "/api/v" + "9" * 13 + "/collect"):
            with self.subTest(path=path):
                self.assertFalse(collect.matches(path))
        envelope = Q("/api/{n}/envelope/")
        self.assertTrue(envelope.matches("/api/4501/envelope/"))
        for path in ("/api/4501/envelope", "/api/4501/envelope//", "/api/x/envelope/", "/api/4501/envelope/x"):
            with self.subTest(path=path):
                self.assertFalse(envelope.matches(path))
        self.assertTrue(P("/index.php/").matches("/index.php/"))
        self.assertFalse(P("/index.php/").matches("/index.php"))

    def test_digit_pattern_only_once_and_only_in_quiet_templates(self) -> None:
        for text in ("/api/v{n}/collect", "/api/{n}/envelope/", "/a/{n}"):
            with self.subTest(text=text), self.assertRaises(TemplateError):
                P(text)
        for text in ("/a{n}/b{n}", "/api/v{n}/{n}", "/a/{n}{n}"):
            with self.subTest(text=text), self.assertRaises(TemplateError):
                Q(text)
        self.assertEqual(Q("/api/v{n}/collect").segments, ("api", "v{n}", "collect"))


class HostPatterns(unittest.TestCase):
    def test_digits_only_in_the_first_label_of_a_quiet_write_host(self) -> None:
        self.assertEqual(parse_host_pattern("o{n}.ingest.example.net", allow_digits=True), "o{n}.ingest.example.net")
        for text in ("o{n}.ingest.example.net",):
            with self.assertRaises(ValueError):
                parse_host_pattern(text, allow_digits=False)
        for text in ("ingest.{n}.example.net", "o{n}{n}.example.net", "{n}", "o{n}", "o*.example.net",
                     "o{n}.-x.example.net", "o{N}.example.net"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_host_pattern(text, allow_digits=True)

    def test_quiet_write_host_pattern_matches_digits_only(self) -> None:
        guard = make_guard(quiet_writes=[WriteRule("ignored", "POST", "o{n}.ingest.example.net",
                                                   Q("/api/{n}/envelope/"))])
        quiet = guard.decide("POST", "https://o4501.ingest.example.net/api/77/envelope/", navigation=False)
        self.assertEqual(quiet.reason, "quiet_refused")
        for url in ("https://ox.ingest.example.net/api/77/envelope/",
                    "https://o1.ingest.example.net.evil.test/api/77/envelope/",
                    "https://xo1.ingest.example.net/api/77/envelope/",
                    "https://o1.other.example.net/api/77/envelope/",
                    "https://o1.ingest.example.net/api/77/envelope/x"):
            with self.subTest(url=url):
                self.assertEqual(guard.decide("POST", url, navigation=False).reason, "write_not_allowed")

    def test_allowed_writes_never_take_a_host_pattern(self) -> None:
        with self.assertRaises(ValueError):
            make_guard(writes=[WriteRule("login", "POST", "o{n}.example.com", P("/api/login"))])

    def test_allowed_writes_and_download_paths_never_take_a_digit_pattern(self) -> None:
        with self.assertRaises(ValueError):
            make_guard(writes=[WriteRule("login", "POST", "api.example.com", Q("/api/v{n}/login"))])
        with self.assertRaises(ValueError):
            make_guard(download_paths=[Q("/statements/files/{n}")])


GATEWAY = "https://api.example.com/index.php/"


class OperationPins(unittest.TestCase):
    """A gateway path takes many operations; the login rule pins one by its query key."""

    def guard(self, operations=("_m=login",), **kwargs) -> ReadOnlyGuard:
        guard = make_guard(writes=[WriteRule("login", "POST", "api.example.com", P("/index.php/"),
                                             tuple(operations))], **kwargs)
        guard.open_write("login", uses=2, markers=body_markers(USERNAME))
        return guard

    def test_only_the_pinned_operation_is_allowed(self) -> None:
        guard = self.guard()
        self.assertEqual(guard.decide("POST", GATEWAY + "?_m=login", navigation=False, body=LOGIN_BODY).reason,
                         "allowed_login")
        for query in ("", "?_m=sync_state", "?_m=login&_m=sync_state", "?_m=Login", "?m=login", "?_m=login2",
                      "?_m="):
            with self.subTest(query=query):
                decision = guard.decide("POST", GATEWAY + query, navigation=False, body=LOGIN_BODY)
                self.assertEqual(decision.reason, "write_not_allowed")

    def test_pinned_operation_still_needs_the_step_body_and_clean_words(self) -> None:
        guard = self.guard()
        self.assertEqual(guard.decide("POST", GATEWAY + "?_m=login", navigation=False, body=b"{}").reason,
                         "write_body_mismatch")
        self.assertEqual(guard.decide("POST", GATEWAY + "?_m=login&next=wallet", navigation=False,
                                      body=LOGIN_BODY).reason, "forbidden_action")
        guard.close_write("login")
        self.assertEqual(guard.decide("POST", GATEWAY + "?_m=login", navigation=False, body=LOGIN_BODY).reason,
                         "write_step_closed")

    def test_bare_key_pin(self) -> None:
        guard = self.guard(operations=("auth.login",))
        self.assertTrue(guard.decide("POST", GATEWAY + "?auth.login", navigation=False, body=LOGIN_BODY).allowed)
        self.assertFalse(guard.decide("POST", GATEWAY + "?auth.login=x", navigation=False, body=LOGIN_BODY).allowed)

    def test_pin_naming_a_refused_action_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.guard(operations=("_m=wallet_balance",))


class ShapeCapture(unittest.TestCase):
    def guard(self, **kwargs) -> ReadOnlyGuard:
        guard = make_guard(writes=[], capture_login=True, **kwargs)
        guard.open_write("login", uses=1, markers=body_markers(USERNAME))
        return guard

    def test_capture_admits_one_login_write_carrying_the_username(self) -> None:
        guard = self.guard()
        first = guard.decide("POST", GATEWAY + "?_m=anything", navigation=False, body=LOGIN_BODY)
        self.assertEqual((first.allowed, first.reason), (True, "allowed_login_capture"))
        guard.record(first)
        second = guard.decide("POST", GATEWAY + "?_m=anything", navigation=False, body=LOGIN_BODY)
        self.assertEqual(second.reason, "write_step_closed")

    def test_capture_refuses_everything_else(self) -> None:
        guard = self.guard()
        cases = [
            (GATEWAY + "?_m=sync", b"{}", "write_body_mismatch"),
            ("https://elsewhere.example.net/login", LOGIN_BODY, "write_not_allowed"),
            (GATEWAY + "?_m=placeOrder", LOGIN_BODY, "forbidden_action"),
            ("https://api.example.com/api/telemetry", LOGIN_BODY, "quiet_refused"),
        ]
        for url, body, reason in cases:
            with self.subTest(url=url):
                self.assertEqual(guard.decide("POST", url, navigation=False, body=body).reason, reason)
        guard.close_write("login")
        self.assertEqual(guard.decide("POST", GATEWAY, navigation=False, body=LOGIN_BODY).reason, "write_step_closed")

    def test_capture_lets_only_a_post_through(self) -> None:
        for method in ("PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                decision = self.guard().decide(method, GATEWAY + "?_m=login", navigation=False, body=LOGIN_BODY)
                self.assertEqual((decision.allowed, decision.reason), (False, "write_not_allowed"))

    def test_without_capture_mode_an_unlisted_write_is_refused(self) -> None:
        guard = make_guard(writes=[])
        guard.open_write("login", uses=1, markers=body_markers(USERNAME))
        self.assertEqual(guard.decide("POST", GATEWAY, navigation=False, body=LOGIN_BODY).reason,
                         "write_not_allowed")

    def test_shape_log_holds_keys_and_operation_names_only(self) -> None:
        guard = self.guard()
        url = GATEWAY + "?_m=login&phone=0001112223&mail=bot%40example.com&token=abcDEF123&lang=en"
        guard.record(guard.decide("POST", url, navigation=False, body=LOGIN_BODY))
        guard.record(guard.decide("GET", "https://portal.example.com/", navigation=True))
        log = guard.shape_log()
        self.assertIn({"category": "write", "allowed": True, "reason": "allowed_login_capture", "method": "POST",
                       "host": "api.example.com", "path": "/index.php/",
                       "query": "_m=login&phone={v}&mail={v}&token={v}&lang=en", "count": 1}, log)
        text = repr(log)
        for secret in ("0001112223", "bot@example.com", "bot%40", "abcDEF123", "\"p\""):
            self.assertNotIn(secret, text)
        self.assertEqual(query_shape("a=Bob%20Tan"), "a={v}")

    def test_username_in_a_path_is_masked(self) -> None:
        guard = self.guard()
        for url in ("https://portal.example.com/api/accounts/bot@example.com/status",
                    "https://portal.example.com/api/accounts/bot%40example.com/status",
                    "https://portal.example.com/api/accounts/BOT%40EXAMPLE.COM/status"):
            guard.record(guard.decide("GET", url, navigation=False))
        text = repr(guard.shape_log())
        for leak in ("bot@", "bot%40", "BOT", "example.com/status"):
            self.assertNotIn(leak, text)
        self.assertIn("/api/accounts/{x}/status", text)

    def test_any_email_in_a_path_is_masked(self) -> None:
        # Not the bot's username: any @ or %40 is masked on its own.
        guard = make_guard(writes=[])
        for url in ("https://portal.example.com/api/someone@example.com/x",
                    "https://portal.example.com/api/someone%40example.com/x"):
            guard.record(guard.decide("GET", url, navigation=False))
        self.assertEqual({s["path"] for s in guard.shape_log()}, {"/api/{x}/x"})

    def test_the_login_step_hides_its_username(self) -> None:
        guard = make_guard(writes=[], capture_login=True)
        guard.open_write("login", uses=1, markers=body_markers("fakebotname"))
        guard.close_write("login")
        guard.record(guard.decide("GET", "https://portal.example.com/api/fakebotname/x", navigation=False))
        self.assertEqual(guard.shape_log()[0]["path"], "/api/{x}/x")

    def test_letter_only_token_in_a_query_is_masked(self) -> None:
        guard = make_guard(writes=[])
        guard.record(guard.decide("GET", "https://portal.example.com/api?sess=AbCdEfGhIjKlMnOpQr",
                                  navigation=False))
        self.assertNotIn("AbCdEfGhIjKlMnOpQr", repr(guard.shape_log()))

    def test_bare_key_in_a_query_is_masked(self) -> None:
        guard = make_guard(writes=[])
        for url in ("https://portal.example.com/api?AbCdEfGhIjKl", "https://portal.example.com/api?eyJhbGciOiJ",
                    "https://portal.example.com/api?bot%40example.com", "https://portal.example.com/api?x=1&Ab=CdEf"):
            guard.record(guard.decide("GET", url, navigation=False))
        text = repr(guard.shape_log())
        for leak in ("AbCdEfGhIjKl", "eyJhbGciOiJ", "bot", "CdEf"):
            self.assertNotIn(leak, text)
        self.assertEqual(query_shape("AbCdEfGhIjKl"), "{k}")

    def test_a_plain_word_username_is_masked_wherever_it_appears(self) -> None:
        # A username with no @ and no digits is still never shown, in any case or
        # encoding, from the moment the portal hands it to the guard.
        guard = make_guard(writes=[])
        guard.hide(body_markers("fakebotname"))
        guard.record(guard.decide("GET", "https://portal.example.com/api/fakebotname/exists?u=FakeBotName"
                                  "&FAKEBOTNAME&_m=check", navigation=False))
        log = guard.shape_log()
        self.assertNotIn("fakebot", repr(log).lower())
        self.assertEqual((log[0]["path"], log[0]["query"]), ("/api/{x}/exists", "u={v}&{k}&_m=check"))

    def test_operation_names_still_show(self) -> None:
        self.assertEqual(query_shape("_m=login&lang=en&op=sync_state&a=getTrialRecords&v=wallet-balance"),
                         "_m=login&lang=en&op=sync_state&a=getTrialRecords&v=wallet-balance")
        for value in ("AbCd", "getById", "SG", "abcdefghijklmnopq", "a.b", "x" * 40, "sync__state"):
            with self.subTest(value=value):
                self.assertEqual(query_shape("k=" + value), "k={v}")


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


COUNTRY_LIST = ReadRule("{region}-gw.example.com", P("/index.php/"), ("_m=country_list",))
GW = "https://br-gw.example.com/index.php/"


class RegionalReadOperations(unittest.TestCase):
    """Ruling 8 Dec: a regional gateway's country list is a GET-only, pinned read."""

    def guard(self, **overrides) -> ReadOnlyGuard:
        return make_guard(read_operations=[COUNTRY_LIST], **overrides)

    def test_decisions(self) -> None:
        guard = self.guard(capture_login=True)
        guard.open_write("login", uses=99, markers=body_markers(USERNAME))
        cases = [
            # (method, url, navigation, allowed, reason)
            ("GET", GW + "?_m=country_list&hlang=es_mx&args=x", False, True, "read_operation"),
            ("GET", "https://sg-gw.example.com/index.php/?_m=country_list", False, True, "read_operation"),
            ("GET", GW + "?hlang=es_mx&_m=country_list", False, True, "read_operation"),
            # any other operation, a second pin, no pin, another path: refused reads
            ("GET", GW + "?_m=get_geo_ip_location", False, False, "host_not_allowed"),
            ("GET", GW + "?_m=country_list&_m=login", False, False, "host_not_allowed"),
            ("GET", GW, False, False, "host_not_allowed"),
            ("GET", GW + "?m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://br-gw.example.com/index.php?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://br-gw.example.com/index.php/x/?_m=country_list", False, False, "host_not_allowed"),
            # only GET: HEAD and OPTIONS are not this rule's
            ("HEAD", GW + "?_m=country_list", False, False, "host_not_allowed"),
            ("OPTIONS", GW + "?_m=country_list", False, False, "host_not_allowed"),
            # hosts: an exact suffix on the domain, never a substring
            ("GET", "https://evil-gw.example.com.example.net/index.php/?_m=country_list", False, False,
             "host_not_allowed"),
            ("GET", "https://br-gw.example.community/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://br-gw.example.com.evil.test/index.php/?_m=country_list", False, False,
             "host_not_allowed"),
            ("GET", "https://x.br-gw.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://br-gwx.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://gw.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://b-gw.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://b2-gw.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://br.x-gw.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            # the rest after the first label is exact, not a suffix: another domain ending the same way
            # or an extra label in between is refused
            ("GET", "https://br-gw.evilexample.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://br-gw.x.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            # the region is 2-12 letters only, and the rest of the first label is exact
            ("GET", "https://br2-gw.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://brxgw.example.com/index.php/?_m=country_list", False, False, "host_not_allowed"),
            ("GET", "https://abcdefghijklm-gw.example.com/index.php/?_m=country_list", False, False,
             "host_not_allowed"),
            ("GET", "https://abcdefghijkl-gw.example.com/index.php/?_m=country_list", False, True, "read_operation"),
            ("GET", "http://br-gw.example.com/index.php/?_m=country_list", False, False, "scheme_refused"),
            # writes and page loads to those hosts still follow the existing rules
            ("POST", GW + "?_m=country_list", False, False, "write_not_allowed"),
            ("PUT", GW + "?_m=country_list", False, False, "write_not_allowed"),
            ("GET", GW + "?_m=country_list", True, False, "page_not_allowed"),
        ]
        for method, url, navigation, allowed, reason in cases:
            with self.subTest(method=method, url=url, navigation=navigation):
                decision = guard.decide(method, url, navigation=navigation, body=LOGIN_BODY)
                self.assertEqual((decision.allowed, decision.reason), (allowed, reason))

    def test_a_post_to_a_regional_host_is_a_violation(self) -> None:
        guard = self.guard(capture_login=True)
        guard.open_write("login", uses=1, markers=body_markers(USERNAME))
        guard.record(guard.decide("POST", GW + "?_m=country_list", navigation=False, body=LOGIN_BODY))
        self.assertEqual([d.reason for d in guard.violations], ["write_not_allowed"])

    def test_a_post_to_an_exact_read_operation_host_during_capture_is_a_violation(self) -> None:
        # The capture login may go to the portal, read hosts or allowed-write hosts:
        # never to a read operation's host, even when that host is exact.
        rule = ReadRule("br-gw.example.com", P("/index.php/"), ("_m=country_list",))
        guard = make_guard(read_operations=[rule], capture_login=True)
        guard.open_write("login", uses=1, markers=body_markers(USERNAME))
        guard.record(guard.decide("POST", GW + "?_m=login", navigation=False, body=LOGIN_BODY))
        self.assertEqual([d.reason for d in guard.violations], ["write_not_allowed"])

    def test_without_the_rule_the_regional_read_is_refused(self) -> None:
        decision = make_guard().decide("GET", GW + "?_m=country_list", navigation=False)
        self.assertEqual((decision.allowed, decision.reason), (False, "host_not_allowed"))

    def test_exact_host_rule(self) -> None:
        guard = make_guard(read_operations=[ReadRule("br-gw.example.com", P("/index.php/"), ("_m=country_list",))])
        self.assertTrue(guard.decide("GET", GW + "?_m=country_list", navigation=False).allowed)
        self.assertFalse(guard.decide("GET", "https://sg-gw.example.com/index.php/?_m=country_list",
                                      navigation=False).allowed)

    def test_guard_refuses_wide_or_unsafe_rules(self) -> None:
        bad = {
            "no pin": ReadRule("{region}-gw.example.com", P("/index.php/"), ()),
            "bare name pin": ReadRule("{region}-gw.example.com", P("/index.php/"), ("_m",)),
            "money operation": ReadRule("{region}-gw.example.com", P("/index.php/"), ("_m=wallet_list",)),
            "order path": ReadRule("{region}-gw.example.com", P("/orders"), ("_m=country_list",)),
            "region mid-label": ReadRule("gw-{region}.example.com", P("/index.php/"), ("_m=country_list",)),
            "region over a top domain": ReadRule("{region}-gw.org", P("/index.php/"), ("_m=country_list",)),
            "bare region label": ReadRule("{region}.example.com", P("/index.php/"), ("_m=country_list",)),
            "bare region over a public suffix": ReadRule("{region}.co.uk", P("/index.php/"), ("_m=country_list",)),
            "bot-check host": ReadRule("{region}-api.arkoselabs.com", P("/index.php/"), ("_m=country_list",)),
        }
        for name, rule in bad.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                make_guard(read_operations=[rule])


if __name__ == "__main__":
    unittest.main()
