"""ReadOnlyGuard decision table and path-template reader (default deny)."""

from __future__ import annotations

import unittest

from courier_statement_downloader.guard import (
    PathTemplate,
    ReadOnlyGuard,
    ReadRule,
    TemplateError,
    WriteRule,
    has_forbidden_token,
    operation_pinned,
    parse_host_pattern,
    path_shape,
    query_shape,
)

P = PathTemplate.parse


def Q(text: str) -> PathTemplate:
    """A quiet write's template, which may hold {n} once and a fixed part with one ":"."""

    return PathTemplate.parse(text, digits=True, colon=True)


GATEWAY = "https://api.example.com/index.php/"
RENEW = GATEWAY + "?_m=refresh_token"
REFRESH = WriteRule("refresh", "POST", "api.example.com", P("/index.php/"), ("_m=refresh_token",))


def make_guard(**overrides) -> ReadOnlyGuard:
    settings = dict(
        portal_scheme="https",
        portal_host="portal.example.com",
        read_hosts=["cdn.example.com", "api.example.com"],
        navigation_paths=[P("/settings/statements"), P("/")],
        writes=[REFRESH, WriteRule("statement_export", "POST", "api.example.com",
                                   P("/api/statements/export/{month}"))],
        download_hosts=["files.example.com"],
        download_paths=[P("/statements/files/{id}")],
        quiet_writes=[WriteRule("ignored", "POST", "api.example.com", P("/api/telemetry"))],
        login_paths=[P("/login"), P("/sign-in")],
    )
    settings.update(overrides)
    return ReadOnlyGuard(**settings)


# (method, url, navigation, allowed, reason)
DECISIONS = [
    # pages
    ("GET", "https://portal.example.com/settings/statements", True, True, "statement_page"),
    ("GET", "https://portal.example.com/", True, True, "statement_page"),
    # the sign-in pages: never a page the bot may load
    ("GET", "https://portal.example.com/login", True, False, "login_page"),
    ("GET", "https://portal.example.com/sign-in", True, False, "login_page"),
    ("GET", "https://portal.example.com/login?next=/settings/statements", True, False, "login_page"),
    ("GET", "https://other.example.com/login", True, False, "page_not_allowed"),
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
    # writes: the page's own renewal, pinned to its one operation
    ("POST", RENEW, False, True, "allowed_refresh"),
    ("post", RENEW, False, True, "allowed_refresh"),
    ("POST", RENEW + "&lang=en", False, True, "allowed_refresh"),
    ("POST", GATEWAY, False, False, "write_not_allowed"),
    ("POST", GATEWAY + "?_m=login", False, False, "write_not_allowed"),
    ("POST", GATEWAY + "?_m=refresh_token&_m=sync_state", False, False, "write_not_allowed"),
    ("POST", GATEWAY + "?_m=refresh_token&next=order", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/index.php/x?_m=refresh_token", False, False, "write_not_allowed"),
    ("POST", "https://other.example.com/index.php/?_m=refresh_token", False, False, "write_not_allowed"),
    ("PUT", RENEW, False, False, "write_not_allowed"),
    ("DELETE", RENEW, False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/login", False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/v3/placeOrder", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/v3/create_payment_intent", False, False, "forbidden_action"),
    ("PATCH", "https://api.example.com/api/statements/export/2026-11", False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/orders", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/v3/wallet/top-up", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/payments", False, False, "forbidden_action"),
    ("POST", "https://api.example.com/api/v3/submit", False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/statements/export/2026-11", False, True, "allowed_statement_export"),
    ("POST", "https://api.example.com/api/statements/export/202611", False, True, "allowed_statement_export"),
    ("POST", "https://api.example.com/api/statements/export/26-11", False, False, "write_not_allowed"),
    ("POST", "https://api.example.com/api/statements/export/2026-11/x", False, False, "write_not_allowed"),
    ("POST", "http://api.example.com/index.php/?_m=refresh_token", False, False, "scheme_refused"),
    ("POST", "https://api.example.com/api/telemetry", False, False, "quiet_refused"),
    # reads
    ("GET", "https://cdn.example.com/app.js", False, True, "read_host"),
    ("GET", "https://api.example.com/api/orders?page=1", False, True, "read_host"),
    ("GET", GATEWAY + "?_m=statement_list", False, True, "read_host"),
    ("GET", "https://tracker.example.net/t.js", False, False, "host_not_allowed"),
    ("GET", "https://www.google.com/recaptcha/api.js", False, False, "captcha_host"),
    ("GET", "https://hcaptcha.com/1/api.js", False, False, "captcha_host"),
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
        guard.open_write("refresh", uses=99)
        guard.open_write("statement_export", uses=99)
        for method, url, navigation, allowed, reason in DECISIONS:
            with self.subTest(method=method, url=url, navigation=navigation):
                decision = guard.decide(method, url, navigation=navigation)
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
        self.assertFalse(guard.login_page_seen)
        self.assertFalse(guard.refresh_refused)

    def test_sign_in_page_is_seen_from_a_load_or_an_in_page_route(self) -> None:
        guard = make_guard()
        guard.record(guard.decide("GET", "https://portal.example.com/login", navigation=True))
        self.assertTrue(guard.login_page_seen)
        guard = make_guard()
        self.assertFalse(guard.check_page_url("https://portal.example.com/sign-in").allowed)
        self.assertTrue(guard.login_page_seen)
        # Without sign-in paths in the guard, the same page is just not allowed.
        guard = make_guard(login_paths=[])
        guard.record(guard.decide("GET", "https://portal.example.com/login", navigation=True))
        self.assertFalse(guard.login_page_seen)
        self.assertEqual(guard.violations[0].reason, "page_not_allowed")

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
            make_guard(writes=[WriteRule("statement_export", "POST", "api.example.com", P("/api/orders/create"))])
        with self.assertRaises(ValueError):
            make_guard(read_hosts=["www.google.com"])
        with self.assertRaises(ValueError):
            make_guard(download_hosts=["challenges.cloudflare.com"])
        # loopback http is allowed for the test portal only
        guard = make_guard(portal_scheme="http", portal_host="127.0.0.1")
        self.assertTrue(guard.decide("GET", "http://127.0.0.1:5555/settings/statements", navigation=True).allowed)
        self.assertFalse(guard.decide("GET", "https://127.0.0.1:5555/settings/statements", navigation=True).allowed)

    def test_renewal_write_is_pinned_to_its_one_operation(self) -> None:
        bad = {
            "no pin": WriteRule("refresh", "POST", "api.example.com", P("/index.php/"), ()),
            "another operation": WriteRule("refresh", "POST", "api.example.com", P("/index.php/"), ("_m=login",)),
            "two operations": WriteRule("refresh", "POST", "api.example.com", P("/index.php/"),
                                        ("_m=refresh_token", "_m=sync_state")),
            "not a post": WriteRule("refresh", "PUT", "api.example.com", P("/index.php/"), ("_m=refresh_token",)),
        }
        for name, rule in bad.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                make_guard(writes=[rule])
        with self.assertRaises(ValueError):
            make_guard(writes=[REFRESH, REFRESH])


class WriteStepTests(unittest.TestCase):
    EXPORT = "https://api.example.com/api/statements/export/2026-11"

    def test_renewal_refused_outside_its_step(self) -> None:
        guard = make_guard()
        decision = guard.decide("POST", RENEW, navigation=False)
        self.assertEqual((decision.allowed, decision.reason, decision.purpose), (False, "write_step_closed", "refresh"))
        guard.record(decision)
        self.assertEqual(len(guard.violations), 1)
        self.assertTrue(guard.refresh_refused)

    def test_the_page_may_renew_once_per_run(self) -> None:
        guard = make_guard()
        guard.open_write("refresh", uses=1)
        first = guard.decide("POST", RENEW, navigation=False)
        guard.record(first)
        second = guard.decide("POST", RENEW, navigation=False)
        guard.record(second)
        self.assertEqual((first.allowed, first.purpose), (True, "refresh"))
        self.assertEqual((second.allowed, second.reason), (False, "write_step_closed"))
        self.assertTrue(guard.refresh_refused)
        self.assertEqual([d.reason for d in guard.violations], ["write_step_closed"])

    def test_other_refused_writes_are_not_a_refused_renewal(self) -> None:
        guard = make_guard()
        guard.open_write("refresh", uses=1)
        guard.record(guard.decide("POST", GATEWAY + "?_m=login", navigation=False))
        guard.record(guard.decide("POST", self.EXPORT, navigation=False))
        self.assertFalse(guard.refresh_refused)
        self.assertEqual(len(guard.violations), 2)

    def test_each_step_is_used_once(self) -> None:
        guard = make_guard()
        guard.open_write("statement_export", uses=1)
        guard.record(guard.decide("POST", self.EXPORT, navigation=False))
        self.assertFalse(guard.decide("POST", self.EXPORT, navigation=False).allowed)
        guard.open_write("statement_export", uses=1)
        guard.close_write("statement_export")
        self.assertFalse(guard.decide("POST", self.EXPORT, navigation=False).allowed)

    def test_steps_do_not_open_each_other(self) -> None:
        guard = make_guard()
        guard.open_write("statement_export", uses=5)
        self.assertEqual(guard.decide("POST", RENEW, navigation=False).reason, "write_step_closed")
        guard = make_guard()
        guard.open_write("refresh", uses=5)
        self.assertEqual(guard.decide("POST", self.EXPORT, navigation=False).reason, "write_step_closed")

    def test_a_step_needs_uses(self) -> None:
        with self.assertRaises(ValueError):
            make_guard().open_write("statement_export", uses=0)

    def test_leaked_write_response_is_a_violation_even_in_an_open_step(self) -> None:
        guard = make_guard()
        guard.open_write("statement_export", uses=1)
        guard.record_leak("POST", self.EXPORT, False)
        self.assertEqual([d.reason for d in guard.violations], ["response_after_refusal"])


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


class ColonInQuietPaths(unittest.TestCase):
    """A web service may name its action after a colon ("authTokens:generate"). Only a quiet
    write's path may say so, spelled out in full; the request stays refused."""

    TOKEN_PATH = "/v{n}/projects/example-app/installations/{id}/authTokens:generate"
    HOST = "installations.example.net"
    URL = "https://installations.example.net/v1/projects/example-app/installations/cFakeInstall-Id_abcde/"

    def guard(self) -> ReadOnlyGuard:
        return make_guard(quiet_writes=[WriteRule("ignored", "POST", self.HOST, Q(self.TOKEN_PATH))])

    def test_the_listed_request_stays_refused_and_does_not_stop_the_run(self) -> None:
        guard = self.guard()
        decision = guard.decide("POST", self.URL + "authTokens:generate", navigation=False)
        guard.record(decision)
        self.assertEqual((decision.allowed, decision.reason), (False, "quiet_refused"))
        self.assertEqual((len(guard.refused), guard.violations, guard.stop_shapes()), (1, [], []))

    def test_anything_else_still_stops_the_run(self) -> None:
        listed = self.URL + "authTokens:generate"
        cases = {
            "another action": ("POST", self.URL + "authTokens:revoke"),
            "a longer action": ("POST", listed + "All"),
            "no action": ("POST", self.URL + "authTokens"),
            "another name before the colon": ("POST", self.URL + "tokens:generate"),
            "an encoded colon": ("POST", self.URL + "authTokens%3Agenerate"),
            "a further part": ("POST", listed + "/x"),
            "a trailing slash": ("POST", listed + "/"),
            "another project": ("POST", listed.replace("example-app", "other-app")),
            "another host": ("POST", listed.replace("installations.example.net", "other.example.net")),
            "a host that only starts the same": ("POST", listed.replace("example.net", "example.net.evil.test")),
            "a colon in the installation id": ("POST", listed.replace("cFake", "c:Fake")),
            "PUT": ("PUT", listed),
            "PATCH": ("PATCH", listed),
            "DELETE": ("DELETE", listed),
        }
        for name, (method, url) in cases.items():
            with self.subTest(name=name):
                guard = self.guard()
                decision = guard.decide(method, url, navigation=False)
                guard.record(decision)
                self.assertEqual((decision.allowed, decision.reason), (False, "write_not_allowed"))
                self.assertEqual(len(guard.violations), 1)

    def test_a_money_action_after_the_colon_is_never_quiet(self) -> None:
        guard = make_guard(quiet_writes=[WriteRule("ignored", "POST", self.HOST, Q("/v1/wallet:topup"))])
        guard.record(guard.decide("POST", "https://installations.example.net/v1/wallet:topup", navigation=False))
        self.assertEqual([d.reason for d in guard.violations], ["forbidden_action"])

    def test_only_one_colon_between_plain_text(self) -> None:
        self.assertEqual(Q("/a/b:c").segments, ("a", "b:c"))
        for text in ("/a/:c", "/a/b:", "/a/:", "/a/b:c:d", "/a/b::c", "/a/{id}:c", "/a/b:{id}", "/a/v{n}:c",
                     "/a/b:{n}", "/a/b:*", "/a/b:c%20", "/a/b: c", "/a/b:" + "c" * 65):
            with self.subTest(text=text), self.assertRaises(TemplateError):
                Q(text)

    def test_the_guard_refuses_a_colon_in_every_other_kind_of_entry(self) -> None:
        colon = Q("/a/b:c")
        for name, overrides in {
            "page": {"navigation_paths": [colon]},
            "sign-in page": {"login_paths": [colon]},
            "download": {"download_paths": [colon]},
            "allowed write": {"writes": [WriteRule("statement_export", "POST", "api.example.com", colon)]},
            "read operation": {"read_operations": [ReadRule("gw.example.com", colon, ("_m=country_list",))]},
        }.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                make_guard(**overrides)
        with self.assertRaises(TemplateError):
            P("/a/b:c")
        with self.assertRaises(TemplateError):
            D("//a/b:c")


def D(text: str) -> PathTemplate:
    """A download path's template, which may start with exactly one "//"."""

    return PathTemplate.parse(text, leading_empty=True)


# A pre-signed object URL: its key starts with "/", so its path starts with "//".
STORE_FILE = "//statement/101/202/303/a1b2c3d4e5f60718293a4b5c6d7e8f90.pdf"
STORE_QUERY = ("?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=EXAMPLEKEYID%2F20261216%2Fs3"
               "&X-Amz-Date=20261216T143700Z&X-Amz-Expires=300&X-Amz-SignedHeaders=host"
               "&X-Amz-Signature=" + "0123456789abcdef" * 4)


class DoubleSlashDownloadPaths(unittest.TestCase):
    STORE = "//statement/{id}/{id}/{id}/{id}"

    def test_a_download_template_may_start_with_one_double_slash(self) -> None:
        store = D(self.STORE)
        self.assertEqual(store.segments, ("", "statement", "{id}", "{id}", "{id}", "{id}"))
        self.assertTrue(store.matches(STORE_FILE))
        for path in ("/statement/101/202/303/a.pdf", "///statement/101/202/303/a.pdf",
                     "////statement/101/202/303/a.pdf", "//statement//101/202/303/a.pdf",
                     "//statement/101/202/303//a.pdf", "//statement/101/202/303/a.pdf/",
                     "//statement/../202/303/a.pdf", "//statement/101/202/303/..", "//statement/./202/303/a.pdf",
                     "//statement/101/202/303/a%2Fb.pdf", "//statement/101/202/303/a b.pdf",
                     "//statement/101/202/303/a\\b.pdf", "//statement/101/202/303", "//statement/101/202/303/a/b",
                     "//Statement/101/202/303/a.pdf", "//", "/", ""):
            with self.subTest(path=path):
                self.assertFalse(store.matches(path))

    def test_the_double_slash_needs_the_flag(self) -> None:
        with self.assertRaises(TemplateError):
            P(self.STORE)
        with self.assertRaises(TemplateError):
            Q("//statement/{id}")

    def test_hostile_double_slash_templates_are_still_refused(self) -> None:
        for text in ("//", "///", "///statement/{id}", "//statement//{id}", "//statement/../{id}",
                     "//statement/./{id}", "//statement/{x}", "//statement/.*", "//statement/a%2fb",
                     "//statement/{n}", "//" + "a" * 300, "/statement//{id}"):
            with self.subTest(text=text), self.assertRaises(TemplateError):
                D(text)
        for text in PathTemplateReader.HOSTILE:
            if text == "/":
                continue
            with self.subTest(text=text), self.assertRaises(TemplateError):
                D(text)

    def test_single_slash_templates_are_unchanged_by_the_flag(self) -> None:
        plain = D("/statements/files/{id}")
        self.assertEqual(plain.segments, P("/statements/files/{id}").segments)
        self.assertTrue(plain.matches("/statements/files/a.pdf"))
        self.assertFalse(plain.matches("//statements/files/a.pdf"))

    def test_guard_decisions_for_a_file_store(self) -> None:
        guard = make_guard(download_hosts=["files.example.com"], download_paths=[D(self.STORE)])
        cases = [
            ("https://files.example.com" + STORE_FILE + STORE_QUERY, True, "statement_download"),
            ("https://files.example.com" + STORE_FILE, True, "statement_download"),
            ("https://files.example.com/" + STORE_FILE + STORE_QUERY, False, "page_not_allowed"),
            ("https://files.example.com" + STORE_FILE.replace("/statement/", "/statement//") + STORE_QUERY,
             False, "page_not_allowed"),
            ("https://files.example.com" + STORE_FILE[1:] + STORE_QUERY, False, "page_not_allowed"),
            ("https://files.example.com//statement/101/202/303/order-1.pdf" + STORE_QUERY, False, "forbidden_action"),
            ("https://files.example.com" + STORE_FILE + STORE_QUERY + "&next=wallet", False, "forbidden_action"),
            ("https://other.example.net" + STORE_FILE + STORE_QUERY, False, "page_not_allowed"),
            ("http://files.example.com" + STORE_FILE + STORE_QUERY, False, "scheme_refused"),
            # the page and sign-in templates still refuse "//"
            ("https://portal.example.com//settings/statements", False, "page_not_allowed"),
            ("https://portal.example.com//login", False, "page_not_allowed"),
        ]
        for url, allowed, reason in cases:
            with self.subTest(url=url):
                decision = guard.decide("GET", url, navigation=True)
                self.assertEqual((decision.allowed, decision.reason), (allowed, reason))
        # A write to the file store's path is never a download.
        write = guard.decide("POST", "https://files.example.com" + STORE_FILE + STORE_QUERY, navigation=False)
        self.assertEqual((write.allowed, write.reason), (False, "write_not_allowed"))

    def test_shape_of_a_file_store_url_masks_the_key_and_signature(self) -> None:
        guard = make_guard(download_hosts=["files.example.com"], download_paths=[D(self.STORE)])
        decision = guard.decide("GET", "https://files.example.com" + STORE_FILE + STORE_QUERY, navigation=True)
        self.assertEqual(decision.path_shape, "//statement/{n}/{n}/{n}/{x}")
        self.assertNotIn("0123456789abcdef", decision.query_shape)
        self.assertNotIn("EXAMPLEKEYID", decision.query_shape)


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
            make_guard(writes=[WriteRule("statement_export", "POST", "o{n}.example.com", P("/api/export"))])

    def test_allowed_writes_and_download_paths_never_take_a_digit_pattern(self) -> None:
        with self.assertRaises(ValueError):
            make_guard(writes=[WriteRule("statement_export", "POST", "api.example.com", Q("/api/v{n}/export"))])
        with self.assertRaises(ValueError):
            make_guard(download_paths=[Q("/statements/files/{n}")])


class OperationPins(unittest.TestCase):
    """A gateway path takes many operations; a rule pins one by its query key."""

    def test_operation_pinned(self) -> None:
        self.assertTrue(operation_pinned(("_m=statement_list",), "_m=statement_list&lang=en"))
        self.assertTrue(operation_pinned(("auth.login",), "auth.login"))
        for query in ("", "_m=sync_state", "_m=statement_list&_m=sync_state", "_m=Statement_list", "m=statement_list",
                      "_m=statement_list2", "_m="):
            with self.subTest(query=query):
                self.assertFalse(operation_pinned(("_m=statement_list",), query))
        self.assertFalse(operation_pinned(("auth.login",), "auth.login=x"))

    def test_pin_naming_a_refused_action_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            make_guard(writes=[WriteRule("statement_export", "POST", "api.example.com", P("/index.php/"),
                                         ("_m=wallet_balance",))])


class ShapeLog(unittest.TestCase):
    def test_shape_log_holds_keys_and_operation_names_only(self) -> None:
        guard = make_guard()
        guard.open_write("refresh", uses=1)
        url = RENEW + "&phone=0001112223&mail=bot%40example.com&token=abcDEF123&lang=en"
        guard.record(guard.decide("POST", url, navigation=False))
        guard.record(guard.decide("GET", "https://portal.example.com/", navigation=True))
        log = guard.shape_log()
        self.assertIn({"category": "write", "allowed": True, "reason": "allowed_refresh", "method": "POST",
                       "host": "api.example.com", "path": "/index.php/",
                       "query": "_m=refresh_token&phone={v}&mail={v}&token={v}&lang=en", "count": 1}, log)
        text = repr(log)
        for secret in ("0001112223", "bot@example.com", "bot%40", "abcDEF123"):
            self.assertNotIn(secret, text)
        self.assertEqual(query_shape("a=Bob%20Tan"), "a={v}")

    def test_any_email_in_a_path_is_masked(self) -> None:
        guard = make_guard()
        for url in ("https://portal.example.com/api/someone@example.com/x",
                    "https://portal.example.com/api/someone%40example.com/x",
                    "https://portal.example.com/api/SOMEONE%40EXAMPLE.COM/x"):
            guard.record(guard.decide("GET", url, navigation=False))
        self.assertEqual({s["path"] for s in guard.shape_log()}, {"/api/{x}/x"})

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
        guard = self.guard()
        guard.open_write("refresh", uses=99)
        cases = [
            # (method, url, navigation, allowed, reason)
            ("GET", GW + "?_m=country_list&hlang=es_mx&args=x", False, True, "read_operation"),
            ("GET", "https://sg-gw.example.com/index.php/?_m=country_list", False, True, "read_operation"),
            ("GET", GW + "?hlang=es_mx&_m=country_list", False, True, "read_operation"),
            # any other operation, a second pin, no pin, another path: refused reads
            ("GET", GW + "?_m=get_geo_ip_location", False, False, "host_not_allowed"),
            ("GET", GW + "?_m=country_list&_m=refresh_token", False, False, "host_not_allowed"),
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
                decision = guard.decide(method, url, navigation=navigation)
                self.assertEqual((decision.allowed, decision.reason), (allowed, reason))

    def test_a_post_to_a_regional_host_is_a_violation(self) -> None:
        guard = self.guard()
        guard.open_write("refresh", uses=1)
        guard.record(guard.decide("POST", GW + "?_m=refresh_token", navigation=False))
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


SDK_SCRIPT = "https://js.hcaptcha.com/1/api.js?onload=hcLoaded&custom=true&render=explicit&sentry=false"


class HumanCheckScriptTests(unittest.TestCase):
    """The portal's app preloads the hCaptcha SDK script. The guard refuses it
    (it never loads), records it as quiet and does not stop the run. Any other
    sign of a human check still stops."""

    def test_refused_sdk_script_load_is_quiet(self) -> None:
        guard = make_guard()
        for _ in range(3):
            decision = guard.decide("GET", SDK_SCRIPT, navigation=False, resource_type="script")
            self.assertEqual((decision.allowed, decision.reason, decision.captcha),
                             (False, "captcha_script_refused", False))
            guard.record(decision)
        self.assertFalse(guard.captcha_seen)
        self.assertEqual(guard.violations, [])
        self.assertEqual(len(guard.refused), 3)
        summary = guard.summary()
        self.assertEqual(summary["captcha_script_refused"], 3)
        self.assertEqual(summary["violations"], 0)
        self.assertEqual([(r["reason"], r["host"], r["path"], r["count"]) for r in summary["refused"]],
                         [("captcha_script_refused", "js.hcaptcha.com", "/{n}/api.js", 3)])
        for version in ("https://js.hcaptcha.com/2/api.js", "https://js.hcaptcha.com/123456789012/api.js"):
            with self.subTest(url=version):
                self.assertEqual(guard.decide("GET", version, navigation=False, resource_type="script").reason,
                                 "captcha_script_refused")

    def test_quiet_script_does_not_depend_on_the_portal_scheme(self) -> None:
        # A loopback test portal is plain http; the script itself is pinned to https.
        guard = make_guard(portal_scheme="http", portal_host="127.0.0.1")
        self.assertEqual(guard.decide("GET", SDK_SCRIPT, navigation=False, resource_type="script").reason,
                         "captcha_script_refused")
        plain = guard.decide("GET", "http://js.hcaptcha.com/1/api.js", navigation=False, resource_type="script")
        self.assertEqual((plain.reason, plain.captcha), ("scheme_refused", True))

    # (method, url, navigation, resource_type, reason): each still sets captcha_seen
    STILL_STOPS = [
        # the same script URL, but not a script load (or the type is unknown)
        ("GET", SDK_SCRIPT, False, "", "captcha_host"),
        ("GET", SDK_SCRIPT, False, "document", "captcha_host"),    # an iframe
        ("GET", SDK_SCRIPT, False, "fetch", "captcha_host"),
        ("GET", SDK_SCRIPT, False, "xhr", "captcha_host"),
        ("GET", SDK_SCRIPT, True, "script", "page_not_allowed"),   # a page load
        ("HEAD", SDK_SCRIPT, False, "script", "captcha_host"),
        ("POST", SDK_SCRIPT, False, "script", "write_not_allowed"),
        ("GET", "http://js.hcaptcha.com/1/api.js", False, "script", "scheme_refused"),
        # any other path on the SDK host
        ("GET", "https://js.hcaptcha.com/1/secure-api.js", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/api.js", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/v1/api.js", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/1/api.js/x", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/1/API.js", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/1234567890123/api.js", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/1//api.js", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/%31/api.js", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/x/../1/api.js", False, "script", "captcha_host"),
        ("GET", "https://js.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html", False, "script", "captcha_host"),
        # the same path on any other bot-check host
        ("GET", "https://hcaptcha.com/1/api.js", False, "script", "captcha_host"),
        ("GET", "https://api.hcaptcha.com/1/api.js", False, "script", "captcha_host"),
        ("GET", "https://newassets.hcaptcha.com/1/api.js", False, "script", "captcha_host"),
        ("GET", "https://www.google.com/recaptcha/api.js", False, "script", "captcha_host"),
        ("GET", "https://challenges.cloudflare.com/turnstile/v0/api.js", False, "script", "captcha_host"),
        # the challenge itself
        ("GET", "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html", False, "document",
         "captcha_host"),
        ("POST", "https://api.hcaptcha.com/checksiteconfig?v=1&host=portal.example.com", False, "fetch",
         "write_not_allowed"),
    ]

    def test_every_other_human_check_request_still_stops(self) -> None:
        for method, url, navigation, resource_type, reason in self.STILL_STOPS:
            with self.subTest(method=method, url=url, navigation=navigation, resource_type=resource_type):
                guard = make_guard()
                decision = guard.decide(method, url, navigation=navigation, resource_type=resource_type)
                self.assertEqual((decision.allowed, decision.reason, decision.captcha), (False, reason, True))
                guard.record(decision)
                self.assertTrue(guard.captcha_seen)
                self.assertEqual(guard.summary()["captcha_script_refused"], 0)

    def test_quiet_script_never_hides_a_later_human_check(self) -> None:
        guard = make_guard()
        guard.record(guard.decide("GET", SDK_SCRIPT, navigation=False, resource_type="script"))
        self.assertFalse(guard.captcha_seen)
        guard.record(guard.decide("GET", "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html",
                                  navigation=False, resource_type="document"))
        self.assertTrue(guard.captcha_seen)

    def test_sdk_script_that_answered_anyway_is_a_violation(self) -> None:
        # A response for the script means it was not stopped: never quiet.
        guard = make_guard()
        guard.record_leak("GET", SDK_SCRIPT, False)
        self.assertEqual([(d.reason, d.captcha) for d in guard.violations], [("response_after_refusal", True)])
        self.assertTrue(guard.captcha_seen)

    def test_quiet_script_does_not_open_the_sdk_host_anywhere_else(self) -> None:
        for field in ("read_hosts", "download_hosts"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                make_guard(**{field: ["js.hcaptcha.com"]})
        with self.assertRaises(ValueError):
            make_guard(read_operations=[ReadRule("js.hcaptcha.com", P("/1/api.js"), ("onload=x",))])


if __name__ == "__main__":
    unittest.main()
