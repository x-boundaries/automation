"""ReadOnlyGuard: default-deny request and navigation policy for the portal.

The bot logs in with an Admin login that could spend money. Every request the
browser starts is decided here before it is sent (the portal module wires it
in; redirects are covered there, see PlaywrightPortal):

* writes (any method except GET/HEAD/OPTIONS) are refused unless they match an
  exact allowlist entry whose step is open: the login entry only from the bot's
  submit click until the login outcome, once, and only with a body carrying the
  bot's own username; the statement export entry only inside one download,
  once. They are refused even then if their path or query names an order,
  wallet, payment, team or similar action;
* main-frame navigations (popups included) and in-page route changes must stay
  on the login, landing, statement or statement-download paths;
* reads go only to the portal host and the configured read hosts. A read to
  the portal host is allowed whatever its path: this assumes the portal never
  changes anything on a GET request;
* websockets never reach a server.

Path templates are a small default-deny language: literal segments plus
``{id}`` and ``{month}``. Nothing else (no regex, no wildcards).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Iterable
from urllib.parse import parse_qsl, quote, quote_plus, urlsplit

READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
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
    def parse(cls, text: object) -> "PathTemplate":
        if not isinstance(text, str) or not text.startswith("/") or len(text) > 256:
            raise TemplateError("path template must be a string starting with /")
        if text == "/":
            return cls(text, ())
        parts = text[1:].split("/")
        for part in parts:
            if part in _SEGMENT_PATTERNS:
                continue
            if part in (".", "..") or not _LITERAL_SEGMENT.match(part):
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
            pattern = _SEGMENT_PATTERNS.get(want)
            if pattern is None:
                if want != got:
                    return False
            elif got in (".", "..") or not pattern.match(got):
                return False
        return True


@dataclass(frozen=True)
class WriteRule:
    purpose: str
    method: str
    host: str
    path: PathTemplate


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


@dataclass
class _WriteWindow:
    uses: int
    markers: tuple[bytes, ...]


def body_markers(text: str) -> tuple[bytes, ...]:
    """The forms a value takes in a request body: raw, form-encoded, JSON-escaped."""

    forms = {text, quote(text, safe=""), quote_plus(text), json.dumps(text)[1:-1]}
    return tuple(sorted(f.encode("utf-8") for f in forms if f))


def path_shape(path: str) -> str:
    """The path with digit runs and opaque segments masked. Never the query."""

    if not path.startswith("/"):
        return "/?"
    shaped = []
    for part in path[1:].split("/")[:12]:
        if len(part) > 24 or re.search(r"[0-9a-f]{12,}", part, re.I):
            shaped.append("{x}")
        else:
            shaped.append(re.sub(r"\d+", "{n}", part))
    return "/" + "/".join(shaped)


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
            if has_forbidden_token(rule.path.text):
                raise ValueError("an allowed write names a forbidden action")
        for host in self._read_hosts | self._download_hosts:
            if host in CAPTCHA_HOSTS:
                raise ValueError("a bot-check host cannot be allowed")
        self.refused: list[Decision] = []
        self.violations: list[Decision] = []
        self._open: dict[str, _WriteWindow] = {}

    # --- write steps -----------------------------------------------------

    def open_write(self, purpose: str, *, uses: int = 1, markers: tuple[bytes, ...] = ()) -> None:
        """Open one step's write entry for a number of uses (and, if given, only
        for bodies carrying one of the markers)."""

        if uses < 1 or (purpose == "login" and not markers):
            raise ValueError("a write step needs uses, and the login step needs a body marker")
        self._open[purpose] = _WriteWindow(uses, tuple(markers))

    def close_write(self, purpose: str) -> None:
        self._open.pop(purpose, None)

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
        shape = path_shape(path)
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
        return Decision(False, "read", "host_not_allowed", method, host, shape)

    def _decide_write(self, method, host, path, query, shape, captcha, body: bytes) -> Decision:
        if has_forbidden_token(path, _query_text(query)):
            return Decision(False, "write", "forbidden_action", method, host, shape, captcha)
        for rule in self._writes:
            if rule.method == method and rule.host == host and rule.path.matches(path):
                window = self._open.get(rule.purpose)
                if window is None or window.uses < 1:
                    return Decision(False, "write", "write_step_closed", method, host, shape)
                if window.markers and not any(m in body for m in window.markers):
                    return Decision(False, "write", "write_body_mismatch", method, host, shape)
                return Decision(True, "write", "allowed_" + rule.purpose, method, host, shape,
                                purpose=rule.purpose)
        for rule in self._quiet_writes:
            if rule.method == method and rule.host == host and rule.path.matches(path):
                return Decision(False, "write", "quiet_refused", method, host, shape)
        return Decision(False, "write", "write_not_allowed", method, host, shape, captcha)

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
