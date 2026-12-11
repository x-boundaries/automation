"""Strict, default-deny config reader.

The config is a local JSON file on the server PC (never committed with real
values). Unknown keys, wrong types, placeholder values, plain http to a
non-loopback host and allowlist entries outside the closed lists all refuse
the config with LL_CONFIG_INVALID before any browser starts.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .errors import CourierError
from .files import validate_label
from .guard import (LOOPBACK_HOSTS, OPERATION_KEY, PathTemplate, ReadOnlyGuard, ReadRule, TemplateError,
                    WriteRule, has_forbidden_token, parse_host_pattern, parse_region_host)

SCHEMA = "courier-statement-config/v1"
WRITE_PURPOSES = frozenset({"login", "statement_export"})
WRITE_METHODS = frozenset({"POST"})
# Writes the portal fires on its own that stay refused but need not stop the run.
QUIET_PURPOSES = frozenset({"ignored"})
REQUIRED_SELECTORS = (
    "username", "password", "submit", "logged_in", "login_error", "otp_marker",
    "statement_row", "row_month", "summary_download", "breakdown_download",
)
# year_picker: the statement page's year control, when rows show the month name
# only. year_option: how to pick a year in a non-<select> picker; it holds
# {year}. Without year_option the picker is set as a <select> by its label.
OPTIONAL_SELECTORS = ("password_mode", "captcha_marker", "year_picker", "year_option")
PLACEHOLDER = "REPLACE_WITH_"
MAX_FILE_BYTES = 64 * 1024
# Top-level fields of the login request's JSON answer the bot reads (and prints,
# masked unless a short number, true/false or a plain word). Nothing else in
# the answer is read.
LOGIN_RESULT_FIELDS = ("ret", "code", "status", "result", "errno", "error_code", "success")
_RESULT_WORD = re.compile(r"[A-Za-z0-9_.-]{1,32}\Z")


@dataclass(frozen=True)
class LoginResult:
    """How the login request's answer says yes: one field and its success values.
    Any other value of that field is a refusal (LL_LOGIN_FAILED)."""

    field: str
    success: tuple[object, ...]

    def accepts(self, value: object) -> bool:
        # type() keeps true from matching 1 and 0 from matching "0".
        return any(type(want) is type(value) and want == value for want in self.success)


@dataclass(frozen=True)
class Config:
    base_url: str
    scheme: str
    host: str
    login_path: str
    statements_path: str
    landing_paths: tuple[str, ...]
    login_result: LoginResult | None
    read_hosts: tuple[str, ...]
    writes: tuple[WriteRule, ...]
    quiet_writes: tuple[WriteRule, ...]
    download_hosts: tuple[str, ...]
    download_paths: tuple[PathTemplate, ...]
    read_operations: tuple[ReadRule, ...]
    selectors: dict[str, str]
    label: str
    state_dir: Path
    staging_dir: Path
    step_ms: int
    download_ms: int

    def url(self, path: str) -> str:
        return f"{self.scheme}://{self.host_port}{path}"

    @property
    def host_port(self) -> str:
        return urlsplit(self.base_url).netloc

    @property
    def has_login_write(self) -> bool:
        return any(w.purpose == "login" for w in self.writes)

    def build_guard(self, *, capture_login: bool = False) -> ReadOnlyGuard:
        navigation = [PathTemplate.parse(p) for p in (self.login_path, self.statements_path, *self.landing_paths)]
        return ReadOnlyGuard(
            portal_scheme=self.scheme,
            portal_host=self.host,
            read_hosts=self.read_hosts,
            navigation_paths=navigation,
            writes=self.writes,
            download_hosts=self.download_hosts,
            download_paths=self.download_paths,
            quiet_writes=self.quiet_writes,
            capture_login=capture_login,
            read_operations=self.read_operations,
        )


class _Reader:
    def __init__(self) -> None:
        self.where = ""

    def fail(self, what: str) -> CourierError:
        return CourierError("LL_CONFIG_INVALID", what)

    def obj(self, value: Any, keys: set[str], required: set[str], where: str) -> dict:
        if not isinstance(value, dict):
            raise self.fail(where + " must be an object")
        extra = set(value) - keys
        if extra:
            raise self.fail(where + " has unknown keys")
        missing = required - set(value)
        if missing:
            raise self.fail(where + " is missing keys")
        return value

    def text(self, value: Any, where: str, limit: int = 300) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise self.fail(where + " must be a short non-empty string")
        if PLACEHOLDER in value:
            raise self.fail(where + " still holds a placeholder")
        return value

    def host(self, value: Any, where: str, *, allow_digits: bool = False) -> str:
        text = self.text(value, where, 253).lower()
        try:
            return parse_host_pattern(text, allow_digits=allow_digits)
        except ValueError:
            if text in LOOPBACK_HOSTS:
                return text
            raise self.fail(where + " must be a bare host name") from None

    def hosts(self, value: Any, where: str) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) > 20:
            raise self.fail(where + " must be a short list")
        return tuple(self.host(v, where) for v in value)

    def template(self, value: Any, where: str, *, digits: bool = False) -> PathTemplate:
        self.text(value, where, 256)
        try:
            return PathTemplate.parse(value, digits=digits)
        except TemplateError as exc:
            raise self.fail(where + " is not a plain path template") from exc

    def templates(self, value: Any, where: str) -> tuple[PathTemplate, ...]:
        if not isinstance(value, list) or len(value) > 10:
            raise self.fail(where + " must be a short list")
        return tuple(self.template(v, where) for v in value)

    def writes(self, value: Any, where: str, purposes: frozenset[str] = WRITE_PURPOSES,
               *, quiet: bool = False) -> tuple[WriteRule, ...]:
        if not isinstance(value, list) or len(value) > 10:
            raise self.fail(where + " must be a short list")
        rules = []
        for item in value:
            entry = self.obj(item, {"purpose", "method", "host", "path", "operations"},
                             {"purpose", "method", "host", "path"}, where)
            if entry["purpose"] not in purposes or entry["method"] not in WRITE_METHODS:
                raise self.fail(where + " purpose or method is outside the closed list")
            operations = entry.get("operations", [])
            if not isinstance(operations, list) or len(operations) > 10 or not all(
                    isinstance(o, str) and OPERATION_KEY.match(o) and PLACEHOLDER not in o for o in operations):
                raise self.fail(where + " operations must be short query keys (name or name=value)")
            # The courier's login goes to a shared gateway path, so a login entry
            # must pin its operation key; a path-only entry would admit any
            # operation on that path during the login step.
            if entry["purpose"] == "login" and not operations:
                raise self.fail(where + " login entry must pin its operation key")
            rules.append(WriteRule(entry["purpose"], entry["method"],
                                   self.host(entry["host"], where, allow_digits=quiet),
                                   self.template(entry["path"], where, digits=quiet), tuple(operations)))
        return tuple(rules)

    def read_operations(self, value: Any, where: str) -> tuple[ReadRule, ...]:
        """GETs to a host outside read_hosts, each pinned to name=value operation keys."""

        if not isinstance(value, list) or len(value) > 10:
            raise self.fail(where + " must be a short list")
        rules = []
        for item in value:
            entry = self.obj(item, {"host", "path", "operations"}, {"host", "path", "operations"}, where)
            host = self.text(entry["host"], where, 253).lower()
            try:
                parse_region_host(host)
            except ValueError:
                raise self.fail(where + " host must be a bare host name, or start with {region}") from None
            operations = entry["operations"]
            if not isinstance(operations, list) or not 1 <= len(operations) <= 10 or not all(
                    isinstance(o, str) and OPERATION_KEY.match(o) and "=" in o and PLACEHOLDER not in o
                    for o in operations):
                raise self.fail(where + " operations must be 1-10 name=value query keys")
            if has_forbidden_token(*operations):
                raise self.fail(where + " names an action the guard always refuses")
            rules.append(ReadRule(host, self.template(entry["path"], where), tuple(operations)))
        return tuple(rules)

    def login_result(self, value: Any, where: str) -> LoginResult | None:
        if value is None:
            return None
        entry = self.obj(value, {"field", "success"}, {"field", "success"}, where)
        if entry["field"] not in LOGIN_RESULT_FIELDS:
            raise self.fail(where + ".field must be one of " + ", ".join(LOGIN_RESULT_FIELDS))
        success = entry["success"]
        if not isinstance(success, list) or not 1 <= len(success) <= 5 or not all(
                isinstance(v, bool) or (isinstance(v, int) and abs(v) < 10**6)
                or (isinstance(v, str) and _RESULT_WORD.match(v) and PLACEHOLDER not in v) for v in success):
            raise self.fail(where + ".success must be 1-5 short numbers, true/false or plain words")
        return LoginResult(entry["field"], tuple(success))

    def number(self, value: Any, where: str, low: int, high: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
            raise self.fail(where + " is out of range")
        return value

    def folder(self, value: Any, where: str) -> Path:
        path = Path(self.text(value, where, 260))
        if not path.is_absolute():
            raise self.fail(where + " must be an absolute folder")
        return path


def load_config(path: Path) -> Config:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CourierError("LL_CONFIG_INVALID", "config file unreadable") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise CourierError("LL_CONFIG_INVALID", "config file too large")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CourierError("LL_CONFIG_INVALID", "config is not JSON") from exc
    return parse_config(data)


def parse_config(data: Any) -> Config:
    r = _Reader()
    top = r.obj(data, {"schema", "portal", "guard", "selectors", "files", "paths", "timeouts"},
                {"schema", "portal", "guard", "selectors", "files", "paths"}, "config")
    if top["schema"] != SCHEMA:
        raise r.fail("config schema is not " + SCHEMA)

    portal = r.obj(top["portal"], {"base_url", "login_path", "statements_path", "landing_paths", "login_result"},
                   {"base_url", "login_path", "statements_path"}, "portal")
    base_url = r.text(portal["base_url"], "portal.base_url")
    parts = urlsplit(base_url)
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        raise r.fail("portal.base_url must be scheme and host only")
    if scheme != "https" and not (scheme == "http" and host in LOOPBACK_HOSTS):
        raise r.fail("portal.base_url must use https")
    if not host:
        raise r.fail("portal.base_url has no host")
    login_path = r.template(portal["login_path"], "portal.login_path").text
    statements_path = r.template(portal["statements_path"], "portal.statements_path").text
    landing = tuple(t.text for t in r.templates(portal.get("landing_paths", []), "portal.landing_paths"))
    for text in (login_path, statements_path, *landing):
        if "{" in text:
            raise r.fail("page paths must be literal")
        if has_forbidden_token(text):
            raise r.fail("a page path names an action the guard always refuses")

    guard = r.obj(top["guard"], {"read_hosts", "read_operations", "writes", "quiet_writes", "download_hosts",
                                 "download_paths"}, {"writes", "download_paths"}, "guard")
    # The login entry may be missing only for a shape-capture run, which looks for
    # it; list and download refuse to start without it (see StatementRun).
    writes = r.writes(guard["writes"], "guard.writes")

    selectors_raw = r.obj(top["selectors"], set(REQUIRED_SELECTORS) | set(OPTIONAL_SELECTORS),
                          set(REQUIRED_SELECTORS), "selectors")
    selectors = {k: r.text(v, "selectors." + k) for k, v in selectors_raw.items()}
    if "year_option" in selectors and ("year_picker" not in selectors or "{year}" not in selectors["year_option"]):
        raise r.fail("selectors.year_option needs year_picker and must hold {year}")

    files = r.obj(top["files"], {"label"}, {"label"}, "files")
    try:
        label = validate_label(r.text(files["label"], "files.label", 40))
    except ValueError as exc:
        raise r.fail("files.label") from exc

    paths = r.obj(top["paths"], {"state_dir", "staging_dir"}, {"state_dir", "staging_dir"}, "paths")
    timeouts = r.obj(top.get("timeouts", {}), {"step_ms", "download_ms"}, set(), "timeouts")

    config = Config(
        base_url=base_url.rstrip("/"),
        scheme=scheme,
        host=host,
        login_path=login_path,
        statements_path=statements_path,
        landing_paths=landing,
        login_result=r.login_result(portal.get("login_result"), "portal.login_result"),
        read_hosts=r.hosts(guard.get("read_hosts", []), "guard.read_hosts"),
        writes=writes,
        quiet_writes=r.writes(guard.get("quiet_writes", []), "guard.quiet_writes", QUIET_PURPOSES, quiet=True),
        download_hosts=r.hosts(guard.get("download_hosts", []), "guard.download_hosts"),
        download_paths=r.templates(guard["download_paths"], "guard.download_paths"),
        read_operations=r.read_operations(guard.get("read_operations", []), "guard.read_operations"),
        selectors=selectors,
        label=label,
        state_dir=r.folder(paths["state_dir"], "paths.state_dir"),
        staging_dir=r.folder(paths["staging_dir"], "paths.staging_dir"),
        step_ms=r.number(timeouts.get("step_ms", 30000), "timeouts.step_ms", 1000, 120000),
        download_ms=r.number(timeouts.get("download_ms", 60000), "timeouts.download_ms", 1000, 300000),
    )
    try:
        config.build_guard()
    except ValueError as exc:
        raise r.fail("guard settings refused") from exc
    return config
