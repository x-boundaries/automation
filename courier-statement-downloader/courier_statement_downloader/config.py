"""Strict, default-deny config reader.

The config is a local JSON file on the server PC (never committed with real
values). Unknown keys, wrong types, placeholder values, plain http to a
non-loopback host and allowlist entries outside the closed lists all refuse
the config with LL_CONFIG_INVALID before any browser starts.

Schema v2 is session mode: a person signs in in a plain browser window and the
bot reuses that saved sign-in. The old v1 config (the bot's own password login)
is refused, so a stale config can never run.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .errors import CourierError
from .files import validate_label
from .guard import (LOOPBACK_HOSTS, OPERATION_KEY, REFRESH_OPERATION, REFRESH_PURPOSE, PathTemplate, ReadOnlyGuard,
                    ReadRule, TemplateError, WriteRule, has_forbidden_token, parse_host_pattern, parse_region_host)

SCHEMA = "courier-statement-config/v2"
WRITE_PURPOSES = frozenset({REFRESH_PURPOSE, "statement_export"})
WRITE_METHODS = frozenset({"POST"})
# Writes the portal fires on its own that stay refused but need not stop the run.
QUIET_PURPOSES = frozenset({"ignored"})
REQUIRED_SELECTORS = (
    "logged_in", "statement_row", "row_month", "summary_download", "breakdown_download",
)
# signed_out: the page's not-signed-in state. captcha_marker: a human check on
# the page. year_picker: the statement page's year control, when rows show the
# month name only. year_option: how to pick a year in a non-<select> picker; it
# holds {year}. Without year_option the picker is set as a <select> by its label.
OPTIONAL_SELECTORS = ("signed_out", "captcha_marker", "year_picker", "year_option")
PLACEHOLDER = "REPLACE_WITH_"
MAX_FILE_BYTES = 64 * 1024
_NAME = re.compile(r"[A-Z][A-Za-z]{1,19}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_MASKED = re.compile(r"\*\*\*[a-z0-9]{3}\Z")
_HEADER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{1,40}\Z")
_CREDENTIAL_TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{2,80}\Z")
# account.source: one name=value query pin of plain ASCII word characters, and
# a field path of 1-4 plain keys joined by dots.
_SOURCE_OPERATION = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}=[A-Za-z0-9_]{1,64}\Z")
_FIELD_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}\Z")
MAX_FIELD_DEPTH = 4
# The account field is read and hashed, so it may never name a credential:
# any of these inside the operation or a field key refuses the config.
SECRET_WORDS = ("token", "password", "secret", "key", "cookie", "session", "auth")


@dataclass(frozen=True)
class AccountSource:
    """Where the account check reads the account: one field of the portal's
    own JSON answer to one pinned read operation (see portal.AccountAnswerCheck)."""

    operation: str             # name=value, e.g. "_m=get_corporate"
    field: tuple[str, ...]     # the dotted path's keys, e.g. ("data", "corp_name")

    @property
    def field_text(self) -> str:
        return ".".join(self.field)


def names_secret(*texts: str) -> bool:
    return any(word in text.lower() for text in texts for word in SECRET_WORDS)


@dataclass(frozen=True)
class AlertSettings:
    """Where the sign-in email goes: an n8n webhook on this PC (loopback only)."""

    enabled: bool
    webhook_url: str = ""
    auth_header_name: str = ""
    credential_target: str = ""   # Windows Credential Manager entry holding the header's secret
    timeout_seconds: int = 20


@dataclass(frozen=True)
class Config:
    name: str
    base_url: str
    scheme: str
    host: str
    statements_path: str
    landing_paths: tuple[str, ...]
    login_paths: tuple[str, ...]
    read_hosts: tuple[str, ...]
    writes: tuple[WriteRule, ...]
    quiet_writes: tuple[WriteRule, ...]
    download_hosts: tuple[str, ...]
    download_paths: tuple[PathTemplate, ...]
    read_operations: tuple[ReadRule, ...]
    answer_hosts: tuple[str, ...]
    profile_dir: Path
    headed: bool
    check_days: int
    keep_alive_only: bool
    needed_operations: tuple[str, ...]
    expected_account_sha256: str
    masked_account: str
    account_source: AccountSource
    alert: AlertSettings
    selectors: dict[str, str]
    label: str
    state_dir: Path
    staging_dir: Path
    drive_dir: Path | None   # the shared drive folder each filed statement is copied to; None: no copy
    step_ms: int
    download_ms: int

    def url(self, path: str) -> str:
        return f"{self.scheme}://{self.host_port}{path}"

    @property
    def host_port(self) -> str:
        return urlsplit(self.base_url).netloc

    @property
    def sign_in_url(self) -> str:
        """The page the person's own browser window opens."""
        return self.url(self.login_paths[0])

    @property
    def has_refresh_write(self) -> bool:
        return any(w.purpose == REFRESH_PURPOSE for w in self.writes)

    def build_guard(self) -> ReadOnlyGuard:
        navigation = [PathTemplate.parse(p) for p in (self.statements_path, *self.landing_paths)]
        return ReadOnlyGuard(
            portal_scheme=self.scheme,
            portal_host=self.host,
            read_hosts=self.read_hosts,
            navigation_paths=navigation,
            writes=self.writes,
            download_hosts=self.download_hosts,
            download_paths=self.download_paths,
            quiet_writes=self.quiet_writes,
            read_operations=self.read_operations,
            login_paths=[PathTemplate.parse(p) for p in self.login_paths],
        )


class _Reader:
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

    def matching(self, value: Any, pattern: re.Pattern[str], where: str) -> str:
        text = self.text(value, where, 128)
        if not pattern.match(text):
            raise self.fail(where + " has the wrong form")
        return text

    def flag(self, value: Any, where: str) -> bool:
        if not isinstance(value, bool):
            raise self.fail(where + " must be true or false")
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

    def template(self, value: Any, where: str, *, quiet: bool = False, leading_empty: bool = False) -> PathTemplate:
        self.text(value, where, 256)
        try:
            return PathTemplate.parse(value, digits=quiet, colon=quiet, leading_empty=leading_empty)
        except TemplateError as exc:
            raise self.fail(where + " is not a plain path template") from exc

    def templates(self, value: Any, where: str, *, leading_empty: bool = False) -> tuple[PathTemplate, ...]:
        if not isinstance(value, list) or len(value) > 10:
            raise self.fail(where + " must be a short list")
        return tuple(self.template(v, where, leading_empty=leading_empty) for v in value)

    def page_paths(self, value: Any, where: str, *, at_least: int = 0) -> tuple[str, ...]:
        paths = tuple(t.text for t in self.templates(value, where))
        if len(paths) < at_least:
            raise self.fail(where + " needs at least one path")
        for text in paths:
            if "{" in text:
                raise self.fail("page paths must be literal")
            if has_forbidden_token(text):
                raise self.fail("a page path names an action the guard always refuses")
        return paths

    def operations(self, value: Any, where: str, *, pinned: bool) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) > 10 or not all(
                isinstance(o, str) and OPERATION_KEY.match(o) and PLACEHOLDER not in o
                and (not pinned or "=" in o) for o in value):
            raise self.fail(where + " operations must be short query keys" + (" (name=value)" if pinned else ""))
        return tuple(value)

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
            operations = self.operations(entry.get("operations", []), where, pinned=False)
            # The renewal goes to a shared gateway path: its entry pins exactly the
            # one renewal operation, so no other operation on that path can pass.
            if entry["purpose"] == REFRESH_PURPOSE and operations != (REFRESH_OPERATION,):
                raise self.fail(where + " renewal entry must pin " + REFRESH_OPERATION + " and nothing else")
            rules.append(WriteRule(entry["purpose"], entry["method"],
                                   self.host(entry["host"], where, allow_digits=quiet),
                                   self.template(entry["path"], where, quiet=quiet), operations))
        if sum(1 for rule in rules if rule.purpose == REFRESH_PURPOSE) > 1:
            raise self.fail(where + " holds more than one renewal entry")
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
            operations = self.operations(entry["operations"], where, pinned=True)
            if not operations:
                raise self.fail(where + " operations must be 1-10 name=value query keys")
            if has_forbidden_token(*operations):
                raise self.fail(where + " names an action the guard always refuses")
            rules.append(ReadRule(host, self.template(entry["path"], where), operations))
        return tuple(rules)

    def account_source(self, value: Any) -> AccountSource:
        """Default deny: exactly {operation, field}, each in its plain form, naming
        no credential and no action the guard always refuses."""

        entry = self.obj(value, {"operation", "field"}, {"operation", "field"}, "account.source")
        operation = self.text(entry["operation"], "account.source.operation", 128)
        if (not _SOURCE_OPERATION.match(operation) or has_forbidden_token(operation)
                or names_secret(operation)):
            raise self.fail("account.source.operation must be one plain name=value pin naming no action or secret")
        field = tuple(self.text(entry["field"], "account.source.field", 200).split("."))
        if (not 1 <= len(field) <= MAX_FIELD_DEPTH or not all(_FIELD_KEY.match(key) for key in field)
                or names_secret(*field)):
            raise self.fail("account.source.field must be 1-4 plain keys joined by dots, naming no secret")
        return AccountSource(operation, field)

    def number(self, value: Any, where: str, low: int, high: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
            raise self.fail(where + " is out of range")
        return value

    def folder(self, value: Any, where: str) -> Path:
        path = Path(self.text(value, where, 260))
        if not path.is_absolute():
            raise self.fail(where + " must be an absolute folder")
        return path

    def alert(self, value: Any) -> AlertSettings:
        entry = self.obj(value, {"enabled", "webhook_url", "auth_header_name", "credential_target", "timeout_seconds"},
                         {"enabled"}, "alert")
        if not self.flag(entry["enabled"], "alert.enabled"):
            if set(entry) != {"enabled"}:
                raise self.fail("alert: a switched-off alert holds no other keys")
            return AlertSettings(False)
        self.obj(entry, set(entry), {"webhook_url", "auth_header_name", "credential_target"}, "alert")
        url = self.text(entry["webhook_url"], "alert.webhook_url", 300)
        parts = urlsplit(url)
        # The n8n webhook on this PC only: never through a tunnel or a public name.
        if (parts.scheme != "http" or (parts.hostname or "") != "127.0.0.1" or not parts.port
                or not parts.path.startswith("/webhook/") or parts.query or parts.fragment
                or parts.username or parts.password):
            raise self.fail("alert.webhook_url must be http://127.0.0.1:<port>/webhook/<path>")
        return AlertSettings(
            True, url,
            self.matching(entry["auth_header_name"], _HEADER_NAME, "alert.auth_header_name"),
            self.matching(entry["credential_target"], _CREDENTIAL_TARGET, "alert.credential_target"),
            self.number(entry.get("timeout_seconds", 20), "alert.timeout_seconds", 1, 60),
        )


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


# The repository clone this package runs from: the private sign-in folder never sits in it.
REPO_ROOT = Path(__file__).resolve().parents[2]


def folder_within(inner: Path, outer: Path) -> bool:
    """True when folder ``inner`` is ``outer`` or inside it. Compares the
    written paths (case-insensitive on Windows); reads nothing from disk."""

    a = os.path.normcase(os.path.normpath(str(inner)))
    b = os.path.normcase(os.path.normpath(str(outer)))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def parse_config(data: Any) -> Config:
    r = _Reader()
    top = r.obj(data, {"schema", "portal", "guard", "session", "account", "alert", "selectors", "files", "paths",
                       "timeouts"},
                {"schema", "portal", "guard", "session", "account", "alert", "selectors", "files", "paths"}, "config")
    if top["schema"] != SCHEMA:
        raise r.fail("config schema is not " + SCHEMA)

    portal = r.obj(top["portal"], {"name", "base_url", "statements_path", "landing_paths", "login_paths"},
                   {"name", "base_url", "statements_path", "login_paths"}, "portal")
    name = r.matching(portal["name"], _NAME, "portal.name")
    base_url = r.text(portal["base_url"], "portal.base_url")
    parts = urlsplit(base_url)
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        raise r.fail("portal.base_url must be scheme and host only")
    if scheme != "https" and not (scheme == "http" and host in LOOPBACK_HOSTS):
        raise r.fail("portal.base_url must use https")
    if not host:
        raise r.fail("portal.base_url has no host")
    statements_path = r.page_paths([portal["statements_path"]], "portal.statements_path")[0]
    landing = r.page_paths(portal.get("landing_paths", []), "portal.landing_paths")
    # The sign-in page paths: the person's window opens the first one; the bot
    # stops on any of them. They may name "login", so only the literal rule applies.
    login_paths = tuple(t.text for t in r.templates(portal["login_paths"], "portal.login_paths"))
    if not login_paths or any("{" in p for p in login_paths):
        raise r.fail("portal.login_paths must be 1-10 literal paths")
    if set(login_paths) & {statements_path, *landing}:
        raise r.fail("a sign-in path cannot also be a statement or landing page")

    guard = r.obj(top["guard"], {"read_hosts", "read_operations", "writes", "quiet_writes", "download_hosts",
                                 "download_paths", "answer_hosts"}, {"writes", "download_paths"}, "guard")
    writes = r.writes(guard["writes"], "guard.writes")
    read_hosts = r.hosts(guard.get("read_hosts", []), "guard.read_hosts")
    answer_hosts = r.hosts(guard.get("answer_hosts", [host]), "guard.answer_hosts")
    if not set(answer_hosts) <= {host, *read_hosts} or not answer_hosts:
        raise r.fail("guard.answer_hosts must be the portal host or read hosts")
    refresh_hosts = {w.host for w in writes if w.purpose == REFRESH_PURPOSE}
    if not refresh_hosts:
        raise r.fail("guard.writes needs the renewal entry (" + REFRESH_OPERATION + ")")
    if not refresh_hosts <= set(answer_hosts):
        raise r.fail("the renewal entry's host must be one of guard.answer_hosts, so its answer is read")

    session = r.obj(top["session"], {"profile_dir", "headed", "check_days", "keep_alive_only", "needed_operations"},
                    {"profile_dir"}, "session")
    needed_operations = r.operations(session.get("needed_operations", []), "session.needed_operations", pinned=True)
    if has_forbidden_token(*needed_operations):
        raise r.fail("session.needed_operations names an action the guard always refuses")
    account = r.obj(top["account"], {"expected_sha256", "masked", "source"}, {"expected_sha256", "masked", "source"},
                    "account")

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

    paths = r.obj(top["paths"], {"state_dir", "staging_dir", "drive_dir"}, {"state_dir", "staging_dir"}, "paths")
    timeouts = r.obj(top.get("timeouts", {}), {"step_ms", "download_ms"}, set(), "timeouts")

    config = Config(
        name=name,
        base_url=base_url.rstrip("/"),
        scheme=scheme,
        host=host,
        statements_path=statements_path,
        landing_paths=landing,
        login_paths=login_paths,
        read_hosts=read_hosts,
        writes=writes,
        quiet_writes=r.writes(guard.get("quiet_writes", []), "guard.quiet_writes", QUIET_PURPOSES, quiet=True),
        download_hosts=r.hosts(guard.get("download_hosts", []), "guard.download_hosts"),
        # A file store's key may itself start with "/" (path "//..."): only here.
        download_paths=r.templates(guard["download_paths"], "guard.download_paths", leading_empty=True),
        read_operations=r.read_operations(guard.get("read_operations", []), "guard.read_operations"),
        answer_hosts=answer_hosts,
        profile_dir=r.folder(session["profile_dir"], "session.profile_dir"),
        headed=r.flag(session.get("headed", False), "session.headed"),
        check_days=r.number(session.get("check_days", 1), "session.check_days", 1, 7),
        keep_alive_only=r.flag(session.get("keep_alive_only", False), "session.keep_alive_only"),
        needed_operations=needed_operations,
        expected_account_sha256=r.matching(account["expected_sha256"], _SHA256, "account.expected_sha256"),
        masked_account=r.matching(account["masked"], _MASKED, "account.masked"),
        account_source=r.account_source(account["source"]),
        alert=r.alert(top["alert"]),
        selectors=selectors,
        label=label,
        state_dir=r.folder(paths["state_dir"], "paths.state_dir"),
        staging_dir=r.folder(paths["staging_dir"], "paths.staging_dir"),
        drive_dir=None if paths.get("drive_dir") is None else r.folder(paths["drive_dir"], "paths.drive_dir"),
        step_ms=r.number(timeouts.get("step_ms", 30000), "timeouts.step_ms", 1000, 120000),
        download_ms=r.number(timeouts.get("download_ms", 60000), "timeouts.download_ms", 1000, 300000),
    )
    # The private sign-in folder stands alone: the staging folder is copied on
    # to shared storage, the state and repository folders have wider access.
    for where, other in (("paths.state_dir", config.state_dir), ("paths.staging_dir", config.staging_dir),
                         ("the repository clone", REPO_ROOT)):
        if folder_within(config.profile_dir, other) or folder_within(other, config.profile_dir):
            raise r.fail("session.profile_dir must be apart from " + where)
    # The shared drive folder is read by other people: nothing private, and no git folder, may be in it or around it.
    for where, other in (("session.profile_dir", config.profile_dir), ("paths.state_dir", config.state_dir),
                         ("paths.staging_dir", config.staging_dir), ("the repository clone", REPO_ROOT)):
        if config.drive_dir is not None and (folder_within(config.drive_dir, other)
                                             or folder_within(other, config.drive_dir)):
            raise r.fail("paths.drive_dir must be apart from " + where)
    try:
        config.build_guard()
    except ValueError as exc:
        raise r.fail("guard settings refused") from exc
    return config
