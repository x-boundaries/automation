"""ReadOnlyGuard: default-deny request and navigation policy for the portal.

The bot logs in with an Admin login that could spend money. Every request the
browser starts is decided here before it is sent (the portal module wires it
in; redirects are covered there, see PlaywrightPortal):

* writes (any method except GET/HEAD/OPTIONS) are refused unless they match an
  exact allowlist entry (method, host, path and, where the entry pins them,
  the operation query keys of a gateway path) whose step is open: the login
  entry only from the bot's
  submit click until the login outcome, once, and only with a body carrying the
  bot's own username; the statement export entry only inside one download,
  once. They are refused even then if their path or query names an order,
  wallet, payment, team or similar action;
* main-frame navigations (popups included) and in-page route changes must stay
  on the login, landing, statement or statement-download paths;
* reads go only to the portal host and the configured read hosts. A read to
  the portal host is allowed whatever its path: this assumes the portal never
  changes anything on a GET request. A GET to another host is allowed only as a
  configured read operation: exact path, a pinned name=value operation key, and
  a host that is exact or ``{region}`` (2-12 lower-case letters) followed by an
  exact rest ("{region}-gw.example.com");
* websockets never reach a server.

In shape-capture mode (a first run against a portal whose login request is
not known yet) the login step also admits one write to a configured host
whose body carries the bot's username and that names no refused action.
Every decision is kept as a shape (method, host, path shape and query keys,
never bodies). A shape shows a query name or value only when it is a short
plain word (see _PLAIN_WORD), and never any text holding an @, %40 or the
bot's username: everything else is masked.

Path templates are a small default-deny language: literal segments, ``{id}``
and ``{month}`` as whole segments, and an optional trailing slash (a
telemetry path such as ``/api/{n}/envelope/`` ends with one; matching stays
exact, so ``/a/`` matches only ``/a/``). Quiet-write templates may also hold
``{n}`` (1-12 ASCII digits) once, inside one segment, and their host may hold
``{n}`` once in its first label. Nothing else (no regex, no wildcards).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import re
from typing import Iterable
from urllib.parse import parse_qsl, quote, quote_plus, urlsplit

READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
WRITE_CAPTURE_METHODS = frozenset({"POST"})
MAX_SHAPES = 300
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})

# A write, navigation or download whose path or query holds one of these tokens
# is refused even when an allowlist entry would match, so a too-wide entry can
# never open an order, top-up, payment or account change.
FORBIDDEN_STEMS = (
    "order", "wallet", "topup", "recharge", "payment", "checkout", "booking",
    "quotation", "quote", "driver", "invite", "member", "team", "delete",
    "remove", "cancel", "card", "password", "profile", "address", "coupon",
    "voucher", "subscription", "refund", "transfer", "withdraw", "deposit",
    "purchase", "credit",
)
FORBIDDEN_TOKENS = frozenset({"pay", "top", "user", "users", "admin", "role", "roles"})
# Money actions are refused wherever they appear inside a token ("placeorder",
# "reorder", "createpayment"); a false match only refuses, never allows.
FORBIDDEN_INSIDE = ("order", "wallet", "topup", "payment", "checkout", "recharge", "withdraw",
                    "refund", "purchase")

# Hosts that serve bot checks. A request to one is refused and ends the login
# with LL_CAPTCHA: the bot never solves or bypasses a bot check.
CAPTCHA_HOSTS = frozenset({
    "www.google.com", "www.gstatic.com", "www.recaptcha.net", "recaptcha.net",
    "hcaptcha.com", "js.hcaptcha.com", "api.hcaptcha.com", "newassets.hcaptcha.com",
    "challenges.cloudflare.com", "geo.captcha-delivery.com", "client-api.arkoselabs.com",
})

_SEGMENT_PATTERNS = {
    "{id}": re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]{0,127}\Z"),
    "{month}": re.compile(r"(?:\d{4}-\d{2}|\d{6})\Z"),
}
_LITERAL_SEGMENT = re.compile(r"[A-Za-z0-9._~-]{1,128}\Z")
_DIGITS_SEGMENT = re.compile(r"([A-Za-z0-9._~-]{0,64})\{n\}([A-Za-z0-9._~-]{0,64})\Z")
_HOST_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\Z")
# A read operation's host may start with {region}: 2-12 lower-case ASCII letters.
REGION = "{region}"
_REGION_NAME = re.compile(r"[a-z]{2,12}")
# Operation keys: a query name alone, or name=value, as a gateway path uses them.
OPERATION_KEY = re.compile(r"[A-Za-z0-9_.\[\]-]{1,64}(=[A-Za-z0-9_.-]{1,64})?\Z")
# Query names and values shown in a shape log: a short plain word only, so an
# operation name such as "login", "sync_state" or "getTrialRecords" shows and
# ids, phone numbers, emails and tokens (mixed-case or not) are masked. One
# letter alone, or up to 4 words of lower-case letters, each later word joined
# by "_", "." or "-" and/or starting with a capital: the first word 2-12
# letters (it may start with a capital), each later one 2-12 after its joiner.
# A name may start with "_" ("_m").
_PLAIN_WORD = re.compile(r"_?(?:[A-Za-z]|[A-Za-z][a-z]{1,11}(?:(?:[._-][A-Z]?|[A-Z])[a-z]{2,11}){0,3})\Z")
MAX_SHOWN = 32
_SHORT_NUMBER = re.compile(r"-?\d{1,6}\Z")
_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


class TemplateError(ValueError):
    pass


@dataclass(frozen=True)
class PathTemplate:
    """An exact path, segment by segment; a placeholder matches one segment."""

    text: str
    segments: tuple[str, ...]

    @classmethod
    def parse(cls, text: object, *, digits: bool = False) -> "PathTemplate":
        """digits: the template is a quiet write's and may hold ``{n}`` once."""

        if not isinstance(text, str) or not text.startswith("/") or len(text) > 256:
            raise TemplateError("path template must be a string starting with /")
        if text == "/":
            return cls(text, ())
        if text.count("{n}") > (1 if digits else 0):
            raise TemplateError("{n} only once, and only in a quiet write's path")
        parts = text[1:].split("/")
        for index, part in enumerate(parts):
            if part in _SEGMENT_PATTERNS:
                continue
            if part == "" and index == len(parts) - 1 and index > 0:
                continue  # one trailing slash
            if part in (".", ".."):
                raise TemplateError("path template segment is not a plain literal or placeholder")
            if _LITERAL_SEGMENT.match(part) or _DIGITS_SEGMENT.match(part):
                continue
            raise TemplateError("path template segment is not a plain literal or placeholder")
        return cls(text, tuple(parts))

    def matches(self, path: str) -> bool:
        if not _path_is_plain(path):
            return False
        if path == "/":
            return self.segments == ()
        parts = path[1:].split("/")
        if len(parts) != len(self.segments):
            return False
        for want, got in zip(self.segments, parts):
            if not _segment_matches(want, got):
                return False
        return True


def _segment_matches(want: str, got: str) -> bool:
    pattern = _SEGMENT_PATTERNS.get(want)
    if pattern is not None:
        return got not in (".", "..") and bool(pattern.match(got))
    digits = _DIGITS_SEGMENT.match(want)
    if digits:
        prefix, suffix = digits.groups()
        middle = got[len(prefix):len(got) - len(suffix)] if len(got) > len(prefix) + len(suffix) else ""
        return (got.startswith(prefix) and got.endswith(suffix) and middle.isdigit()
                and middle.isascii() and len(middle) <= 12)
    return want == got


def parse_host_pattern(text: str, *, allow_digits: bool) -> str:
    """A bare host name; with allow_digits, ``{n}`` may stand once inside the
    first label ("o{n}.ingest.example.net"). Raises ValueError otherwise."""

    labels = text.split(".")
    if len(labels) < 2 or len(text) > 253:
        raise ValueError("host pattern")
    for index, label in enumerate(labels):
        if "{n}" in label:
            if not allow_digits or index != 0 or text.count("{n}") != 1:
                raise ValueError("host pattern")
            label = label.replace("{n}", "0")
        if not _HOST_LABEL.match(label):
            raise ValueError("host pattern")
    return text


def parse_region_host(text: str) -> str:
    """A read operation's host: a bare host name, or one whose first label
    starts with ``{region}`` ("{region}-gw.example.com"). Raises ValueError otherwise."""

    if text.count(REGION) > 1 or (REGION in text and not text.startswith(REGION)):
        raise ValueError("host pattern")
    if text.startswith(REGION + "."):
        raise ValueError("host pattern")  # a bare {region} label would match any name one level under the rest
    parse_host_pattern(text.replace(REGION, "aa", 1), allow_digits=False)
    if REGION in text and "." not in text[len(REGION):].partition(".")[2]:
        raise ValueError("host pattern")  # the rest must be a whole domain, not one label
    return text


def host_matches(pattern: str, host: str) -> bool:
    if pattern.startswith(REGION):
        # Exact after the region: the rest of the first label and every later
        # label must match, so "{region}-gw.example.com" never matches
        # "eu-gw.example.com.other.net" or "eu-gw.example.community".
        want_first, _, want_rest = pattern.partition(".")
        got_first, _, got_rest = host.partition(".")
        suffix = want_first[len(REGION):]
        region = got_first[:len(got_first) - len(suffix)] if got_first.endswith(suffix) else ""
        return want_rest == got_rest and bool(_REGION_NAME.fullmatch(region))
    if "{n}" not in pattern:
        return pattern == host
    want_first, _, want_rest = pattern.partition(".")
    got_first, _, got_rest = host.partition(".")
    return want_rest == got_rest and _segment_matches(want_first, got_first)


@dataclass(frozen=True)
class WriteRule:
    purpose: str
    method: str
    host: str                       # exact, or a {n} pattern for quiet writes
    path: PathTemplate
    operations: tuple[str, ...] = ()  # pinned operation keys; empty = path only

    def matches(self, method: str, host: str, path: str, query: str) -> bool:
        if self.method != method or not host_matches(self.host, host) or not self.path.matches(path):
            return False
        return not self.operations or _operation_pinned(self.operations, query)


@dataclass(frozen=True)
class ReadRule:
    """A GET to a host outside read_hosts, allowed only for pinned operations
    (a gateway's regional country list, say). Never a write or a page load."""

    host: str                       # exact, or "{region}..." (see parse_region_host)
    path: PathTemplate
    operations: tuple[str, ...]     # name=value pins; one must be in the query, once

    def matches(self, method: str, host: str, path: str, query: str) -> bool:
        return (method == "GET" and host_matches(self.host, host) and self.path.matches(path)
                and _operation_pinned(self.operations, query))


def _operation_pinned(operations: tuple[str, ...], query: str) -> bool:
    """True when the query carries one pinned key, and that key appears once."""

    pairs = parse_qsl(query, keep_blank_values=True)
    for key in operations:
        name, _, value = key.partition("=")
        values = [v for k, v in pairs if k == name]
        if values == [value]:
            return True
    return False


@dataclass(frozen=True)
class Decision:
    allowed: bool
    category: str   # write | navigation | read | websocket
    reason: str
    method: str
    host: str
    path_shape: str
    captcha: bool = False
    purpose: str = ""
    query_shape: str = ""


@dataclass
class _WriteWindow:
    uses: int
    markers: tuple[bytes, ...]


def body_markers(text: str) -> tuple[bytes, ...]:
    """The forms a value takes in a request body: raw, form-encoded, JSON-escaped."""

    forms = {text, quote(text, safe=""), quote_plus(text), json.dumps(text)[1:-1]}
    return tuple(sorted(f.encode("utf-8") for f in forms if f))


def _holds_hidden(text: str, hidden: tuple[str, ...]) -> bool:
    """True when the text may carry the login: an @ (raw or %40) or one of the
    username's forms, in any case."""

    lowered = text.lower()
    return "@" in lowered or "%40" in lowered or any(h in lowered for h in hidden)


def path_shape(path: str, hidden: Iterable[str] = ()) -> str:
    """The path with digit runs, opaque segments and anything that may carry
    the login masked. Never the query."""

    if not path.startswith("/"):
        return "/?"
    hidden = tuple(hidden)
    shaped = []
    for part in path[1:].split("/")[:12]:
        if len(part) > 24 or re.search(r"[0-9a-f]{12,}", part, re.I) or _holds_hidden(part, hidden):
            shaped.append("{x}")
        else:
            shaped.append(re.sub(r"\d+", "{n}", part))
    return "/" + "/".join(shaped)


def _shown(text: str, hidden: tuple[str, ...]) -> bool:
    return len(text) <= MAX_SHOWN and bool(_PLAIN_WORD.match(text)) and not _holds_hidden(text, hidden)


def query_shape(query: str, hidden: Iterable[str] = ()) -> str:
    """Query keys for a shape log. A name or value shows only when it is a
    short plain word (an operation name) and holds nothing of the login; other
    names show as {k} and other values as {v}."""

    hidden = tuple(hidden)
    shaped = []
    for name, value in parse_qsl(query, keep_blank_values=True)[:20]:
        name = name if _shown(name, hidden) else "{k}"
        if value == "":
            shaped.append(name)
        else:
            shaped.append(name + "=" + (value if _shown(value, hidden) else "{v}"))
    return "&".join(shaped)


def _path_is_plain(path: str) -> bool:
    if not path.startswith("/") or "//" in path or "\\" in path or "%" in path:
        return False
    return all(part not in (".", "..") for part in path.split("/"))


def has_forbidden_token(*texts: str) -> bool:
    for text in texts:
        for token in _TOKEN_SPLIT.split(_CAMEL.sub(" ", text).lower()):
            if not token:
                continue
            if token in FORBIDDEN_TOKENS or token.startswith(FORBIDDEN_STEMS):
                return True
        squashed = _TOKEN_SPLIT.sub("", text.lower())
        if any(word in squashed for word in FORBIDDEN_INSIDE):
            return True
    return False


def _query_text(query: str) -> str:
    return " ".join(k + " " + v for k, v in parse_qsl(query, keep_blank_values=True))


class ReadOnlyGuard:
    """Owns the request and navigation policy and the record of what it refused."""

    def __init__(
        self,
        *,
        portal_scheme: str,
        portal_host: str,
        read_hosts: Iterable[str],
        navigation_paths: Iterable[PathTemplate],
        writes: Iterable[WriteRule],
        download_hosts: Iterable[str],
        download_paths: Iterable[PathTemplate],
        quiet_writes: Iterable[WriteRule] = (),
        capture_login: bool = False,
        read_operations: Iterable[ReadRule] = (),
    ) -> None:
        if portal_scheme not in ("https", "http"):
            raise ValueError("portal scheme must be https")
        if portal_scheme == "http" and portal_host not in LOOPBACK_HOSTS:
            raise ValueError("plain http is allowed only for a loopback test portal")
        self._scheme = portal_scheme
        self._portal_host = portal_host
        self._read_hosts = frozenset({portal_host, *read_hosts})
        self._navigation_paths = tuple(navigation_paths)
        self._writes = tuple(writes)
        self._download_hosts = frozenset({portal_host, *download_hosts})
        self._download_paths = tuple(download_paths)
        self._quiet_writes = tuple(quiet_writes)
        for rule in self._writes:
            if has_forbidden_token(rule.path.text, *rule.operations) or "{n}" in rule.host + rule.path.text:
                raise ValueError("an allowed write names a forbidden action or a digit pattern")
        if any("{n}" in t.text for t in self._download_paths):
            raise ValueError("a download path cannot hold a digit pattern")
        self._capture_login = capture_login
        # Hosts a shape-capture login write may go to: the ones the config names.
        self._capture_hosts = frozenset({portal_host, *read_hosts, *(r.host for r in self._writes)})
        for host in self._read_hosts | self._download_hosts:
            if host in CAPTCHA_HOSTS:
                raise ValueError("a bot-check host cannot be allowed")
        self._read_operations = tuple(read_operations)
        for rule in self._read_operations:
            parse_region_host(rule.host)
            if (not rule.operations or not all("=" in o for o in rule.operations)
                    or has_forbidden_token(rule.path.text, *rule.operations)
                    or any(host_matches(rule.host, h) for h in CAPTCHA_HOSTS)):
                raise ValueError("a read operation needs name=value pins, no forbidden action, no bot-check host")
        self.refused: list[Decision] = []
        self.violations: list[Decision] = []
        self._open: dict[str, _WriteWindow] = {}
        self._shapes: dict[tuple, int] = {}
        # The username's forms (lower case), masked in every shape for the whole run.
        self._hidden: tuple[str, ...] = ()

    # --- write steps -----------------------------------------------------

    def open_write(self, purpose: str, *, uses: int = 1, markers: tuple[bytes, ...] = ()) -> None:
        """Open one step's write entry for a number of uses (and, if given, only
        for bodies carrying one of the markers)."""

        if uses < 1 or (purpose == "login" and not markers):
            raise ValueError("a write step needs uses, and the login step needs a body marker")
        self._open[purpose] = _WriteWindow(uses, tuple(markers))
        self.hide(markers)

    def hide(self, markers: Iterable[bytes]) -> None:
        """Mask these forms of the login (see body_markers) in every later shape."""

        forms = {m.decode("utf-8", "replace").lower() for m in markers}
        self._hidden = tuple(sorted(set(self._hidden) | {f for f in forms if len(f) >= 3}))

    def close_write(self, purpose: str) -> None:
        self._open.pop(purpose, None)

    def shows(self, text: str) -> bool:
        """True when a short value may be printed: a plain word (as in a query
        shape) or a number of at most 6 digits, holding nothing of the login."""

        return (_shown(text, self._hidden)
                or (bool(_SHORT_NUMBER.match(text)) and not _holds_hidden(text, self._hidden)))

    # --- decisions -------------------------------------------------------

    def decide(self, method: str, url: str, *, navigation: bool, body: bytes | None = None) -> Decision:
        method = (method or "").upper()
        try:
            parts = urlsplit(url)
            scheme = parts.scheme.lower()
            host = (parts.hostname or "").lower()
            path = parts.path or "/"
            query = parts.query
        except ValueError:
            return Decision(False, "navigation" if navigation else "read", "unparsable_url", method, "", "/?")
        decision = self._decide(method, scheme, host, path, query, navigation, body)
        return replace(decision, query_shape=query_shape(query, self._hidden))

    def _decide(self, method, scheme, host, path, query, navigation, body) -> Decision:
        shape = path_shape(path, self._hidden)
        captcha = host in CAPTCHA_HOSTS
        is_write = method not in READ_METHODS
        category = "write" if is_write else ("navigation" if navigation else "read")

        if scheme in ("ws", "wss"):
            return Decision(False, "websocket", "websocket_refused", method, host, shape)
        if scheme != self._scheme or (scheme == "http" and host not in LOOPBACK_HOSTS):
            return Decision(False, category, "scheme_refused", method, host, shape, captcha)
        if is_write:
            return self._decide_write(method, host, path, query, shape, captcha, body or b"")
        if navigation:
            return self._decide_navigation(method, host, path, query, shape, captcha)
        if captcha:
            return Decision(False, "read", "captcha_host", method, host, shape, True)
        if host in self._read_hosts or host in self._download_hosts:
            return Decision(True, "read", "read_host", method, host, shape)
        if any(rule.matches(method, host, path, query) for rule in self._read_operations):
            return Decision(True, "read", "read_operation", method, host, shape)
        return Decision(False, "read", "host_not_allowed", method, host, shape)

    def _decide_write(self, method, host, path, query, shape, captcha, body: bytes) -> Decision:
        if has_forbidden_token(path, _query_text(query)):
            return Decision(False, "write", "forbidden_action", method, host, shape, captcha)
        for rule in self._writes:
            if rule.matches(method, host, path, query):
                return self._open_step(rule.purpose, "allowed_" + rule.purpose, method, host, shape, body)
        for rule in self._quiet_writes:
            if rule.matches(method, host, path, query):
                return Decision(False, "write", "quiet_refused", method, host, shape)
        if self._capture_login and method in WRITE_CAPTURE_METHODS and host in self._capture_hosts:
            return self._open_step("login", "allowed_login_capture", method, host, shape, body)
        return Decision(False, "write", "write_not_allowed", method, host, shape, captcha)

    def _open_step(self, purpose, reason, method, host, shape, body: bytes) -> Decision:
        window = self._open.get(purpose)
        if window is None or window.uses < 1:
            return Decision(False, "write", "write_step_closed", method, host, shape)
        if window.markers and not any(m in body for m in window.markers):
            return Decision(False, "write", "write_body_mismatch", method, host, shape)
        return Decision(True, "write", reason, method, host, shape, purpose=purpose)

    def _decide_navigation(self, method, host, path, query, shape, captcha) -> Decision:
        if has_forbidden_token(path, _query_text(query)):
            return Decision(False, "navigation", "forbidden_action", method, host, shape, captcha)
        if host == self._portal_host and any(t.matches(path) for t in self._navigation_paths):
            return Decision(True, "navigation", "statement_page", method, host, shape)
        if host in self._download_hosts and any(t.matches(path) for t in self._download_paths):
            return Decision(True, "navigation", "statement_download", method, host, shape)
        return Decision(False, "navigation", "page_not_allowed", method, host, shape, captcha)

    def check_page_url(self, url: str) -> Decision:
        """Check a URL the page reached without a network request (an in-page route change)."""

        if url in ("about:blank", ""):
            return Decision(True, "navigation", "blank", "GET", "", "/")
        decision = self.decide("GET", url, navigation=True)
        self.record(decision)
        return decision

    # --- record ----------------------------------------------------------

    def record(self, decision: Decision) -> None:
        """Remember a refusal. A refused navigation or write ends the run, except
        writes the config lists as quiet (still refused, not alarming)."""

        self._keep_shape(decision)
        if decision.allowed:
            window = self._open.get(decision.purpose) if decision.purpose else None
            if window is not None:
                window.uses -= 1  # an allowed write uses up its step
            return
        self.refused.append(decision)
        if decision.category in ("navigation", "write") and decision.reason != "quiet_refused":
            self.violations.append(decision)

    def record_leak(self, method: str, url: str, navigation: bool) -> None:
        """A response arrived for a request the guard did not pass (a redirect
        the browser followed on its own): a violation unless the target is an
        allowed read or page. Writes are never allowed this way."""

        decision = self.decide(method, url, navigation=navigation)
        if not decision.allowed or decision.category == "write":
            leak = Decision(False, decision.category, "response_after_refusal", decision.method,
                            decision.host, decision.path_shape, decision.captcha)
            self.refused.append(leak)
            self.violations.append(leak)
            self._keep_shape(replace(leak, query_shape=decision.query_shape))

    def _keep_shape(self, d: Decision) -> None:
        key = (d.category, d.allowed, d.reason, d.method, d.host, d.path_shape, d.query_shape)
        if key in self._shapes or len(self._shapes) < MAX_SHAPES:
            self._shapes[key] = self._shapes.get(key, 0) + 1

    def shape_log(self) -> list[dict[str, object]]:
        """Every request the guard decided, as shapes only (see query_shape)."""

        return [
            {"category": k[0], "allowed": k[1], "reason": k[2], "method": k[3], "host": k[4],
             "path": k[5], "query": k[6], "count": n}
            for k, n in self._shapes.items()
        ]

    @property
    def captcha_seen(self) -> bool:
        return any(d.captcha for d in self.refused)

    def summary(self) -> dict[str, object]:
        counts: dict[tuple, int] = {}
        for d in self.refused:
            key = (d.category, d.reason, d.method, d.host, d.path_shape)
            counts[key] = counts.get(key, 0) + 1
        return {
            "violations": len(self.violations),
            "refused": [
                {"category": k[0], "reason": k[1], "method": k[2], "host": k[3], "path": k[4], "count": n}
                for k, n in sorted(counts.items())
            ][:50],
        }
