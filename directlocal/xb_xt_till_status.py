"""#355 slice S1 "Count and close": the XT till status tool.

X-Trekkers trip discount codes (``XT-INV<invoice digits>[-NN]``, made by the
n8n workflow "XT Trip Discount Codes") give one traveller 15% off, 3 uses in
total. Shopify counts only online orders. This tool counts the traveller's
in-store uses from AutoCount till receipts and strikes them off the code:
Shopify ``usageLimit`` = 3 - in-store uses, and the code is closed
(``discountCodeDeactivate``) when online + in-store uses reach 3.

Runs on the AutoCount VM from its own pinned clone, state root, config and
Shopify app, hourly in shop hours. Nothing runs on merge. The default is
``observe`` (reads only, ``would_*`` counts) and the one write switch,
``shopify_write_enabled``, is off. The design is G0 ``355-xt-instore-g0``
(private mailbox 355, plan + addenda r1 and r2); the runbook is
``docs/xt_till_status.md``.

What one run does (``observe`` or ``apply``)
--------------------------------------------
1. Reads the two link ledgers read-only (the #155 sign-up sync's links and
   the member core's active claim links, through the tags tool's readers).
2. Checks the Shopify session (store, domain, the app's scopes) and reads
   every XT code (two searches: the discount tag ``X-Trekkers`` and the code
   name prefix). A code that is not exactly the XT shape (one customer, 15%,
   combines with nothing, one code equal to its title) is left alone.
3. Reads AutoCount read-only over SQL (the read-only login; ``sa`` refused):
   the login's identity, the server clock, the till sync times per outlet,
   the travellers' member records (MemberNo and MemberType only) and their
   receipts (DocKey, day, cancelled flag, sign of total, line discount texts;
   with ``sql.remark_column`` set, only the ``XT-INV`` token of the remark).
4. Counts in-store uses per code (design r1 6.2): one completed receipt
   (not cancelled, total above zero) in the code's days, either naming the
   code in its remark, or carrying the traveller's MemberNo and a member-rate
   line while the traveller was not ``MEMBER`` (the tool's own record of the
   day it first saw them as ``MEMBER``). Each receipt counts once. Recounted
   from the receipts every run, never "add one".
5. Decides per open code: total = online (``asyncUsageCount``) + in-store.
   Total 3 or more: close. Else the limit is 3 - in-store, never above what
   this tool lowered it from and never above 3. No Shopify write at all when
   a till has not synced for ``sync_stale_minutes``, the AutoCount clock is
   more than 10 minutes from the VM's, or a read failed (only an under-count
   is accepted; a code is never closed early).
6. ``apply`` only (switch on, per-run cap, ``STOP`` file): an INTENT row is
   committed before each mutation; an unproven answer stops the run and is
   settled by the next run's read, never by sending again.

Never in S1: any AutoCount write or sign-in, any customer write or tag, any
metafield, raising a limit above 3, reopening a closed code.

Alerts: errors only, one sanitized event (closed codes and whole numbers) to
the n8n workflow "XT Till Status - Error Email", which mails it through
"XB Ops Alert Email" (system ``XT-TILL``), each problem at most once a day.

Privacy: the ledger (private state root on the VM) keeps code IDs and names,
the travellers' MemberNos, this tool's writes and counts. Output carries
codes, counts, code names and MemberNos masked to the last 3 characters.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

_HERE = Path(__file__).resolve().parent
for _path in (_HERE, _HERE.parent / "scripts"):
    if str(_path) not in sys.path:
        sys.path.append(str(_path))

import autocount_stock_balance_hourly as stock  # noqa: E402
import xb_directlocal as dl  # noqa: E402
import xb_member_pos_exceptions as pos  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_tags as tags  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402

CONFIG_SCHEMA = "xb.directlocal.xt_till_status.config.v1"
TOOL = "xb355_xt_till_status"
LEDGER_FILE = "xt_till_status.sqlite3"
LOCK_FILE = "xt_till_status.lock"
ALERT_STATE_FILE = "alert_state.json"
STOP_FILE = "STOP"
SCHEMA_VERSION = 1
TOKEN_CACHE_FILE = "xt_token_cache.bin"
SGT = sync.SGT

USES_PER_CODE = 3
CODE_PERCENTAGE = Decimal("0.15")
CODE_RE = re.compile(r"\AXT-INV[0-9]{1,12}(?:-[0-9]{2})?\Z")
# A code named in a remark: the whole token only (a longer number or a
# trailing "-" or letter is not this code: never guessed, so never counted).
REMARK_TOKEN_RE = re.compile(r"XT-INV[0-9]{1,12}(?:-[0-9]{2})?(?![0-9A-Za-z-])", re.IGNORECASE)
CODE_GID_RE = re.compile(r"\Agid://shopify/DiscountCodeNode/[1-9][0-9]{0,19}\Z")
CUSTOMER_GID_RE = re.compile(r"\Agid://shopify/Customer/[1-9][0-9]{0,19}\Z")
MEMBER = "MEMBER"
NON_MEMBER_TYPES = ("GUEST", "Default")
# The XT discount tag set by the code-making workflow, and the name prefix
# (codes adopted from hand-made ones may lack the tag). Both searches run.
CODE_SEARCHES = ("tag:'X-Trekkers'", "title:XT-INV*")
TYPE_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,19}\Z")
TAG_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,39}\Z")
# Names the traveller type and tag may never take (case and space variants).
RESERVED_TYPES = ("member", "guest", "default")
RESERVED_TAGS = ("member-qualified", "member-bday-month", "member-mg", "x-trekkers")
CLOCK_TOLERANCE = timedelta(minutes=10)
OUTLET_RE = pos.OUTLET_RE
# The remark columns V-XT0 may find on dbo.Pos (the only identifier ever
# inserted into a query text; each gives its own pinned text).
REMARK_COLUMNS = ("Remark", "Remark1", "Remark2", "Remark3", "Remark4", "Note", "Ref", "Description", "Memo")
MEMBER_BATCH = 50

OTHER_TOOL_SCHEMAS = (sync.CONFIG_SCHEMA, tags.CONFIG_SCHEMA, tags.MEMBER_CORE_CONFIG_SCHEMA)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

_CONFIG_REQUIRED = {"schema", "state_root", "autocount_book", "shopify", "member_sync_state_root", "member_core_state_root", "sql",
                    "outlets", "xt_member_type", "shopify_customer_tag"}
_CONFIG_DEFAULTS: dict[str, Any] = {
    # Observe is the default: no Shopify mutation is reachable while this is false.
    "shopify_write_enabled": False,
    # Slice S2 switches. In S1 they exist so the config has one home, and must stay false.
    "ac2_write_enabled": False,
    "create_enabled": False,
    "tag_write_enabled": False,
    "member_rates": [15],
    "max_code_writes_per_run": 20,
    "code_lookback_days": 460,
    "sync_stale_minutes": 120,
    "shopify_max_code_pages": 20,
    "http_timeout_seconds": 30,
    "alert": copy.deepcopy(stock.DEFAULT_SETTINGS["alert"]),
}
_BOUNDS = {
    "max_code_writes_per_run": (1, 50),
    "code_lookback_days": (30, 800),
    "sync_stale_minutes": (30, 720),
    "shopify_max_code_pages": (1, 50),
    "http_timeout_seconds": (5, 60),
}
S2_SWITCHES = ("ac2_write_enabled", "create_enabled", "tag_write_enabled")
_SQL_KEYS = {
    "server": None, "odbc_driver": "ODBC Driver 17 for SQL Server", "expected_database": None, "allowed_databases": None,
    "encrypt": False, "trust_server_certificate": False, "auth_mode": "sql_login", "sql_login": None, "credential_target": None,
    "allow_privileged_identity": False, "lock_timeout_ms": 5000, "query_timeout_seconds": 60, "max_attempts": 3,
    "retry_backoff_seconds": 2, "remark_column": None,
}


@dataclass(frozen=True)
class XtConfig:
    state_root: str
    autocount_book: str
    shopify: sync.ShopifyConnection
    member_sync_state_root: str
    member_core_state_root: str
    sql: Mapping[str, Any]
    outlets: tuple[str, ...]
    xt_member_type: str
    shopify_customer_tag: str
    shopify_write_enabled: bool
    member_rates: tuple[Decimal, ...]
    max_code_writes_per_run: int
    code_lookback_days: int
    sync_stale_minutes: int
    shopify_max_code_pages: int
    http_timeout_seconds: int
    alert: Mapping[str, Any]

    def __repr__(self) -> str:
        return "XtConfig()"

    @property
    def sql_settings(self) -> dict[str, Any]:
        """The SQL block in the stock exporter's shape (``source``,
        ``identity``, ``read``) for its identity check, unchanged."""

        s = self.sql
        return {
            "source": {key: s[key] for key in ("server", "odbc_driver", "expected_database", "allowed_databases", "encrypt",
                                                "trust_server_certificate")},
            "identity": {key: s[key] for key in ("auth_mode", "sql_login", "credential_target", "allow_privileged_identity")},
            "read": {key: s[key] for key in ("lock_timeout_ms", "query_timeout_seconds", "max_attempts", "retry_backoff_seconds")},
        }

    def summary(self) -> dict[str, Any]:
        """PII-free view for ``check-config`` (no server, login or URL)."""

        return {
            "status": "ok", "autocount_book": self.autocount_book, "api_version": self.shopify.api_version,
            "shopify_write_enabled": self.shopify_write_enabled, "s2_switches": {k: False for k in S2_SWITCHES},
            "xt_member_type": self.xt_member_type, "shopify_customer_tag": self.shopify_customer_tag,
            "member_rates": [str(r) for r in self.member_rates], "outlets": len(self.outlets),
            "max_code_writes_per_run": self.max_code_writes_per_run, "code_lookback_days": self.code_lookback_days,
            "sync_stale_minutes": self.sync_stale_minutes, "remark_column": self.sql["remark_column"],
            "sql_auth_mode": self.sql["auth_mode"], "alert_enabled": self.alert["webhook_enabled"],
            "queries_sha256": queries_sha256(self.sql["remark_column"]),
        }


def _require_int(value: Any, code: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise dl.DirectLocalError(code)
    return value


def _parse_sql(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not set(value) <= set(_SQL_KEYS):
        raise dl.DirectLocalError("xt_config_sql_keys_invalid")
    sql = {**_SQL_KEYS, **value}
    for key in ("server", "odbc_driver", "expected_database"):
        if not isinstance(sql[key], str) or not sql[key].strip():
            raise dl.DirectLocalError(f"xt_config_sql_{key}_invalid")
    if sql["allowed_databases"] is None:
        sql["allowed_databases"] = [sql["expected_database"]]
    allowed = sql["allowed_databases"]
    if not isinstance(allowed, list) or not allowed or not all(isinstance(d, str) and d for d in allowed) or sql["expected_database"] not in allowed:
        raise dl.DirectLocalError("xt_config_sql_allowed_databases_invalid")
    for key in ("encrypt", "trust_server_certificate", "allow_privileged_identity"):
        if not isinstance(sql[key], bool):
            raise dl.DirectLocalError(f"xt_config_sql_{key}_invalid")
    if sql["auth_mode"] not in stock.AUTH_MODES:
        raise dl.DirectLocalError("xt_config_sql_auth_mode_invalid")
    if sql["auth_mode"] == "sql_login":
        for key in ("sql_login", "credential_target"):
            if not isinstance(sql[key], str) or not sql[key].strip():
                raise dl.DirectLocalError(f"xt_config_sql_{key}_invalid")
        if sql["sql_login"].strip().casefold() == "sa":
            raise dl.DirectLocalError("xt_config_sql_login_sa_refused")
    elif sql["sql_login"] is not None or sql["credential_target"] is not None:
        raise dl.DirectLocalError("xt_config_sql_login_only_with_sql_login")
    _require_int(sql["lock_timeout_ms"], "xt_config_sql_lock_timeout_ms_invalid", 1, 600000)
    _require_int(sql["query_timeout_seconds"], "xt_config_sql_query_timeout_seconds_invalid", 1, 3600)
    _require_int(sql["max_attempts"], "xt_config_sql_max_attempts_invalid", 1, 10)
    _require_int(sql["retry_backoff_seconds"], "xt_config_sql_retry_backoff_seconds_invalid", 0, 300)
    if sql["remark_column"] is not None and sql["remark_column"] not in REMARK_COLUMNS:
        raise dl.DirectLocalError("xt_config_sql_remark_column_invalid")
    return sql


def check_type_name(value: Any) -> str:
    """The traveller member type (a setting, owner decision D3): a short
    AutoCount code that is not MEMBER, GUEST or Default in any case."""

    if not isinstance(value, str) or not TYPE_NAME_RE.fullmatch(value) or value.strip().casefold() in RESERVED_TYPES:
        raise dl.DirectLocalError("xt_config_xt_member_type_invalid")
    return value


def check_tag_name(value: Any) -> str:
    """The Shopify customer tag of slice S2 (a setting): lower case, and never
    a member tag, the registration tag or the XT discount tag in any form."""

    if not isinstance(value, str) or not TAG_NAME_RE.fullmatch(value):
        raise dl.DirectLocalError("xt_config_shopify_customer_tag_invalid")
    folded = re.sub(r"[\s_-]", "", value.casefold())
    if any(folded == re.sub(r"[\s_-]", "", reserved) for reserved in RESERVED_TAGS):
        raise dl.DirectLocalError("xt_config_shopify_customer_tag_invalid")
    return value


def parse_config(value: Any) -> XtConfig:
    if not isinstance(value, dict):
        raise dl.DirectLocalError("xt_config_invalid")
    if value.get("schema") in OTHER_TOOL_SCHEMAS:
        raise dl.DirectLocalError("xt_config_is_other_tool")
    keys = set(value)
    if not _CONFIG_REQUIRED <= keys or not keys <= _CONFIG_REQUIRED | set(_CONFIG_DEFAULTS):
        raise dl.DirectLocalError("xt_config_keys_invalid")
    if value["schema"] != CONFIG_SCHEMA:
        raise dl.DirectLocalError("xt_config_schema_invalid")
    merged = {**copy.deepcopy(_CONFIG_DEFAULTS), **value}
    book = sync.check_book(merged["autocount_book"])
    for key in ("state_root", "member_sync_state_root", "member_core_state_root"):
        if not isinstance(merged[key], str) or not merged[key]:
            raise dl.DirectLocalError(f"xt_config_{key}_invalid")
    numbers = {key: _require_int(merged[key], f"xt_config_{key}_invalid", low, high) for key, (low, high) in _BOUNDS.items()}
    try:
        shopify = sync._parse_shopify(merged["shopify"], numbers["http_timeout_seconds"])
    except dl.DirectLocalError as exc:
        raise dl.DirectLocalError(exc.code.replace("sync_config_", "xt_config_", 1)) from None
    if not isinstance(merged["shopify_write_enabled"], bool):
        raise dl.DirectLocalError("xt_config_shopify_write_enabled_invalid")
    for key in S2_SWITCHES:
        if merged[key] is not False:  # slice S2 builds these; S1 refuses them on
            raise dl.DirectLocalError(f"xt_config_{key}_not_in_this_slice")
    rates = merged["member_rates"]
    if (not isinstance(rates, list) or not 1 <= len(rates) <= 3
            or any(isinstance(r, bool) or not isinstance(r, (int, float)) or not 0 < r < 100 for r in rates)):
        raise dl.DirectLocalError("xt_config_member_rates_invalid")
    outlets = merged["outlets"]
    if (not isinstance(outlets, list) or not 1 <= len(outlets) <= 10 or len(set(outlets)) != len(outlets)
            or not all(isinstance(o, str) and OUTLET_RE.match(o) for o in outlets)):
        raise dl.DirectLocalError("xt_config_outlets_invalid")
    alert = merged["alert"]
    if not isinstance(alert, dict) or set(alert) != set(stock.DEFAULT_SETTINGS["alert"]):
        raise dl.DirectLocalError("xt_config_alert_invalid")
    try:
        # The stock exporter's alert check, unchanged: https URL without
        # credentials, query or fragment; one secret source when enabled.
        stock._validate_alert_settings(alert, "Password")
    except stock.ConfigError:
        raise dl.DirectLocalError("xt_config_alert_invalid") from None
    return XtConfig(
        state_root=merged["state_root"], autocount_book=book, shopify=shopify, member_sync_state_root=merged["member_sync_state_root"],
        member_core_state_root=merged["member_core_state_root"], sql=_parse_sql(merged["sql"]), outlets=tuple(outlets),
        xt_member_type=check_type_name(merged["xt_member_type"]), shopify_customer_tag=check_tag_name(merged["shopify_customer_tag"]),
        shopify_write_enabled=merged["shopify_write_enabled"], member_rates=tuple(Decimal(str(r)) for r in rates), alert=alert, **numbers,
    )


def load_config(path: str | Path) -> XtConfig:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise dl.DirectLocalError("xt_config_unreadable") from None
    if len(raw) > 65_536:
        raise dl.DirectLocalError("xt_config_invalid")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise dl.DirectLocalError("xt_config_invalid") from None
    return parse_config(value)


def state_root(config: XtConfig) -> Path:
    """The tool's own private root: never another tool's, never an input root."""

    root = dl.validate_state_root(config.state_root)
    for other in (tags.SYNC_LEDGER_FILE, tags.MEMBER_CORE_LEDGER_FILE, tags.TYPE_MOVE_LEDGER_FILE, tags.CORE_LEDGER_FILE, tags.LEDGER_FILE):
        if (root / other).exists():
            raise dl.DirectLocalError("xt_state_root_shared")
    roots = [root.resolve(), Path(config.member_sync_state_root).resolve(), Path(config.member_core_state_root).resolve()]
    if len(set(roots)) != len(roots):
        raise dl.DirectLocalError("xt_state_root_shared")
    dl.verify_private_state(root)
    return root


def mask(member_no: str | None) -> str:
    return sync.mask_last3(member_no)


# --------------------------------------------------------------------------
# AutoCount: pinned read-only SQL (the POS check's receipt pattern)
# --------------------------------------------------------------------------

IDENTITY_QUERY = stock.IDENTITY_QUERY
SESSION_SETUP = pos.SESSION_SETUP
SYNC_QUERY = pos.SYNC_QUERY
CLOCK_QUERY = "SELECT SYSDATETIME() AS ServerNow"
_IN_LIST = ", ".join("?" for _ in range(MEMBER_BATCH))
# MemberNo and MemberType only: no name, phone, email or other column.
MEMBERS_QUERY = "SELECT m.MemberNo, m.MemberType FROM dbo.Member m WHERE m.MemberNo IN (%s)" % _IN_LIST
# One row per discounted line (or one row with Discount NULL). FinalTotal is
# reduced to its sign inside SQL; no amount, item or cashier is read.
RECEIPTS_QUERY = (
    "SELECT p.DocKey, p.DocDate, p.Cancelled, CASE WHEN p.FinalTotal > 0 THEN 1 ELSE 0 END AS IsPositive, p.MemberNo, d.Discount "
    "FROM dbo.Pos p "
    "LEFT JOIN dbo.PosDtl d ON d.DocKey = p.DocKey AND d.Discount IS NOT NULL AND LTRIM(RTRIM(d.Discount)) <> N'' "
    "WHERE p.DocDate >= ? AND p.DocDate < ? AND p.MemberNo IN (%s)" % _IN_LIST
)


def remark_query(column: str) -> str:
    """Receipts whose remark holds ``XT-INV``: only the 24 characters from
    the code's first letter are read, never the rest of the remark."""

    if column not in REMARK_COLUMNS:
        raise dl.DirectLocalError("xt_config_sql_remark_column_invalid")
    return (
        "SELECT p.DocKey, p.DocDate, p.Cancelled, CASE WHEN p.FinalTotal > 0 THEN 1 ELSE 0 END AS IsPositive, "
        "SUBSTRING(p.[%s], PATINDEX(N'%%XT-INV[0-9]%%', p.[%s]), 24) AS RemarkCode "
        "FROM dbo.Pos p WHERE p.DocDate >= ? AND p.DocDate < ? AND PATINDEX(N'%%XT-INV[0-9]%%', p.[%s]) > 0" % (column, column, column)
    )


def all_query_texts(remark_column: str | None = None) -> dict[str, str]:
    texts = {"identity": IDENTITY_QUERY, "clock": CLOCK_QUERY, "sync": SYNC_QUERY, "members": MEMBERS_QUERY, "receipts": RECEIPTS_QUERY}
    if remark_column is not None:
        texts["remark"] = remark_query(remark_column)
    return texts


def queries_sha256(remark_column: str | None = None) -> dict[str, str]:
    return {name: stock.query_sha256(text) for name, text in sorted(all_query_texts(remark_column).items())}


for _column in (None,) + REMARK_COLUMNS:
    for _text in all_query_texts(_column).values():
        pos.assert_read_only(_text)


def _padded(values: list[str]) -> list[Any]:
    return list(values) + [None] * (MEMBER_BATCH - len(values))


def _batches(values: Iterable[str]) -> Iterator[list[str]]:
    items = sorted(set(values))
    for start in range(0, len(items), MEMBER_BATCH):
        yield items[start:start + MEMBER_BATCH]


def build_connection_string(config: XtConfig, password: str | None = None) -> str:
    """ODBC connection string. Never logged, printed or written to any file."""

    s = config.sql
    parts = [
        "DRIVER={%s}" % s["odbc_driver"], "SERVER=%s" % s["server"], "DATABASE=%s" % s["expected_database"], "APP=xb_xt_till_status",
        "ApplicationIntent=ReadOnly", "Encrypt=%s" % ("yes" if s["encrypt"] else "no"),
        "TrustServerCertificate=%s" % ("yes" if s["trust_server_certificate"] else "no"),
    ]
    if s["auth_mode"] == "windows_integrated":
        parts.append("Trusted_Connection=yes")
    else:
        if password is None:
            raise stock.CredentialUnavailableError("No password for the SQL login")
        parts.append("UID=%s" % stock._odbc_value(s["sql_login"]))
        parts.append("PWD=%s" % stock._odbc_value(password))
    return ";".join(parts) + ";"


class SqlSource:
    """One pyodbc connection per attempt (pyodbc is imported only here)."""

    def __init__(self, config: XtConfig, credential_reader: Callable[[str], str] = stock.read_credential_password):
        self.config = config
        self.credential_reader = credential_reader

    def open_session(self) -> "SqlSession":
        password = None
        if self.config.sql["auth_mode"] == "sql_login":
            password = self.credential_reader(self.config.sql["credential_target"])
        try:
            import pyodbc  # type: ignore
        except ImportError as exc:
            raise stock.SourceReadError("pyodbc is not installed") from exc
        try:
            connection = pyodbc.connect(build_connection_string(self.config, password), autocommit=True, timeout=15)
        except pyodbc.Error as exc:
            raise stock.SourceReadError("Could not connect to the configured SQL Server") from exc
        finally:
            password = None
        return SqlSession(connection, self.config, pyodbc.Error)


class SqlSession:
    def __init__(self, connection: Any, config: XtConfig, error_type: Any):
        self.connection = connection
        self.error_type = error_type
        self.remark_column = config.sql["remark_column"]
        connection.timeout = int(config.sql["query_timeout_seconds"])
        self._cursor(SESSION_SETUP[0])
        self._cursor(SESSION_SETUP[1] % int(config.sql["lock_timeout_ms"]))

    def __enter__(self) -> "SqlSession":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        try:
            self.connection.close()
        except Exception:  # noqa: BLE001 - closing a broken connection must not mask the result.
            pass

    def _cursor(self, sql: str, *params: Any) -> Any:
        try:
            cursor = self.connection.cursor()
            cursor.execute(sql, *params)
            return cursor
        except self.error_type as exc:
            raise stock._classify_sql_error(exc) from exc

    def _dicts(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        cursor = self._cursor(sql, *params)
        try:
            columns = [c[0] for c in cursor.description or []]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except self.error_type as exc:
            raise stock._classify_sql_error(exc) from exc

    def read_identity(self) -> dict[str, Any]:
        row = self._cursor(IDENTITY_QUERY).fetchall()[0]
        return {"login": row[0], "user": row[1], "database": row[2], "is_sysadmin": row[3], "is_db_owner": row[4]}

    def read_clock(self) -> Any:
        return self._dicts(CLOCK_QUERY)[0]["ServerNow"]

    def read_sync(self) -> list[dict[str, Any]]:
        return self._dicts(SYNC_QUERY)

    def read_members(self, batch: list[str]) -> list[dict[str, Any]]:
        return self._dicts(MEMBERS_QUERY, *_padded(batch))

    def read_receipts(self, start: datetime, end: datetime, batch: list[str]) -> list[dict[str, Any]]:
        return self._dicts(RECEIPTS_QUERY, start, end, *_padded(batch))

    def read_remarks(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        return self._dicts(remark_query(self.remark_column), start, end) if self.remark_column else []


class ReadFailure(Exception):
    """A read that stops the run before any Shopify write (closed code)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


SQL_FAILURES = {
    stock.FAILURE_IDENTITY: "identity_refused", stock.FAILURE_CREDENTIAL: "credential_unavailable",
    stock.FAILURE_LOCK_TIMEOUT: "sql_lock_timeout",
}


def read_book(source: Any, config: XtConfig, *, numbers: Iterable[str], start: date, end: date, environ: Mapping[str, str] | None,
              sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Identity check first, then clock, sync, members and receipts on one
    connection; bounded retries on a lock timeout only."""

    settings = config.sql_settings
    numbers = list(numbers)
    start_at = datetime.combine(start, datetime.min.time())
    end_at = datetime.combine(end, datetime.min.time())
    for attempt in range(1, config.sql["max_attempts"] + 1):
        if attempt > 1:
            sleep(config.sql["retry_backoff_seconds"])
        try:
            session = source.open_session()
        except stock.CredentialUnavailableError:
            raise ReadFailure("credential_unavailable") from None
        except stock.SourceReadError:
            raise ReadFailure("sql_read_failed") from None
        try:
            with session:
                try:
                    stock.check_identity(session.read_identity(), settings, environ)
                except stock.RunFailure as exc:
                    raise ReadFailure(SQL_FAILURES.get(exc.failure_class, "sql_read_failed")) from None
                clock = session.read_clock()
                sync_rows = session.read_sync()
                members = [row for batch in _batches(numbers) for row in session.read_members(batch)]
                found = sorted({str(row["MemberNo"]) for row in members if row.get("MemberNo") is not None})
                receipts = [row for batch in _batches(found) for row in session.read_receipts(start_at, end_at, batch)]
                remarks = session.read_remarks(start_at, end_at)
        except stock.SourceLockTimeout:
            continue
        except stock.SourceReadError:
            raise ReadFailure("sql_read_failed") from None
        return {"clock": clock, "sync": sync_rows, "members": members, "receipts": receipts, "remarks": remarks}
    raise ReadFailure("sql_lock_timeout")


# --------------------------------------------------------------------------
# Shopify: pinned texts, Admin GraphQL 2026-10
# --------------------------------------------------------------------------

CODES_QUERY = """query XbXtTillCodes($first: Int!, $after: String, $search: String!) {
  codeDiscountNodes(first: $first, after: $after, query: $search) {
    nodes { id codeDiscount { __typename ... on DiscountCodeBasic {
      title status createdAt endsAt usageLimit asyncUsageCount appliesOncePerCustomer
      codes(first: 2) { nodes { code } }
      combinesWith { orderDiscounts productDiscounts shippingDiscounts }
      customerGets { value { __typename ... on DiscountPercentage { percentage } } }
      context { __typename ... on DiscountCustomers { customers { id defaultPhoneNumber { phoneNumber } } } } } } }
    pageInfo { hasNextPage endCursor } }
}"""
LIMIT_MUTATION = """mutation XbXtTillLimit($id: ID!, $basicCodeDiscount: DiscountCodeBasicInput!) {
  discountCodeBasicUpdate(id: $id, basicCodeDiscount: $basicCodeDiscount) {
    codeDiscountNode { id codeDiscount { __typename ... on DiscountCodeBasic { usageLimit status } } } userErrors { field code message } }
}"""
DEACTIVATE_MUTATION = """mutation XbXtTillClose($id: ID!) {
  discountCodeDeactivate(id: $id) {
    codeDiscountNode { id codeDiscount { __typename ... on DiscountCodeBasic { status } } } userErrors { field code message } }
}"""
READ_QUERIES = frozenset({direct.SESSION_QUERY, CODES_QUERY})
MUTATIONS = {"limit": (LIMIT_MUTATION, "discountCodeBasicUpdate"), "close": (DEACTIVATE_MUTATION, "discountCodeDeactivate")}
MUTATION_TEXTS = frozenset(text for text, _field in MUTATIONS.values())
CODES_PAGE = 25
DONE, REJECTED, NOT_WRITTEN, UNCERTAIN = "DONE", "REJECTED", "NOT_WRITTEN", "UNCERTAIN"
THROTTLED = tags.THROTTLED
BUDGET_CODES = tags.BUDGET_CODES


def _scope_sets() -> dict[frozenset[str], str]:
    """The app's scopes (owner input I3: read_customers, write_customers,
    read_discounts, write_discounts). shopify.dev does not say whether a
    write scope also lists its read scope, so both forms are pinned.
    ``write_customers`` is allowed but no customer mutation exists here."""

    sets: dict[frozenset[str], str] = {}
    for customers, label in (({"read_customers"}, "no_customer_write"), ({"read_customers", "write_customers"}, "customer_write_unused"),
                             ({"write_customers"}, "customer_write_unused")):
        for discounts in ({"read_discounts", "write_discounts"}, {"write_discounts"}):
            sets[frozenset(customers | discounts)] = label
    return sets


SCOPE_SETS = _scope_sets()


@dataclass(frozen=True)
class XtCode:
    """One XT code as read. ``problem`` is None for the exact XT shape."""

    gid: str
    name: str
    status: str
    created_day: date | None
    ends_day: date | None
    usage_limit: int | None
    online: int
    customer_gid: str | None
    phone: str | None
    problem: str | None = None

    def __repr__(self) -> str:  # holds a phone
        return "XtCode()"


def _shape(ok: bool) -> None:
    if not ok:
        raise direct.ShopifyDirectError("shopify_response_shape_invalid")


def _sg_day(value: Any) -> date | None:
    if value is None:
        return None
    parsed = dl.parse_created_at(value) if isinstance(value, str) else None
    _shape(parsed is not None)
    return parsed.astimezone(SGT).date()


def parse_code(node: Any) -> XtCode | None:
    """A ``codeDiscountNodes`` entry. None for a code whose name is not an
    XT name (the search is a candidate list only). A wrong shape of a field
    stops the read; an unexpected but readable discount is ``problem``."""

    _shape(isinstance(node, dict) and isinstance(node.get("id"), str) and bool(CODE_GID_RE.fullmatch(node["id"])))
    discount = node.get("codeDiscount")
    _shape(isinstance(discount, dict) and isinstance(discount.get("__typename"), str))
    if discount["__typename"] != "DiscountCodeBasic":
        return None  # XT codes are basic codes; any other kind is not read
    title = discount.get("title")
    _shape(isinstance(title, str))
    if not CODE_RE.fullmatch(title):
        return None
    status = discount.get("status")
    _shape(status in ("ACTIVE", "EXPIRED", "SCHEDULED"))
    limit = discount.get("usageLimit")
    online = discount.get("asyncUsageCount")
    _shape(limit is None or (type(limit) is int and limit >= 0))
    _shape(type(online) is int and online >= 0)
    created, ends = _sg_day(discount.get("createdAt")), _sg_day(discount.get("endsAt"))
    _shape(created is not None)
    codes = (discount.get("codes") or {}).get("nodes")
    _shape(isinstance(codes, list) and all(isinstance(c, dict) and isinstance(c.get("code"), str) for c in codes))
    combines = discount.get("combinesWith")
    _shape(isinstance(combines, dict))
    value = ((discount.get("customerGets") or {}).get("value")) or {}
    context = discount.get("context") or {}
    customers = context.get("customers") if context.get("__typename") == "DiscountCustomers" else None
    problem = None
    percentage = value.get("percentage") if value.get("__typename") == "DiscountPercentage" else None
    try:
        percentage_ok = percentage is not None and not isinstance(percentage, bool) and Decimal(str(percentage)) == CODE_PERCENTAGE
    except InvalidOperation:
        percentage_ok = False
    if [c["code"] for c in codes] != [title]:
        problem = "code_name_mismatch"
    elif not percentage_ok:
        problem = "not_15_percent"
    elif any(combines.get(k) is not False for k in ("orderDiscounts", "productDiscounts", "shippingDiscounts")):
        problem = "combines"
    elif discount.get("appliesOncePerCustomer") is not False:
        problem = "once_per_customer"
    elif not isinstance(customers, list) or len(customers) != 1:
        problem = "not_one_customer"
    customer_gid = phone = None
    if problem is None:
        customer = customers[0]
        _shape(isinstance(customer, dict) and isinstance(customer.get("id"), str) and bool(CUSTOMER_GID_RE.fullmatch(customer["id"])))
        customer_gid = customer["id"]
        number = customer.get("defaultPhoneNumber")
        _shape(number is None or (isinstance(number, dict) and (number.get("phoneNumber") is None or isinstance(number.get("phoneNumber"), str))))
        phone = number.get("phoneNumber") if number else None
    return XtCode(node["id"], title, status, created, ends, limit, online, customer_gid, phone, problem)


def check_write(op: str, gid: Any, value: Any = None) -> None:
    """The one place a mutation's variables are checked, before any INTENT
    row: a code node ID, and for a limit a whole number from 1 to 3."""

    if op not in MUTATIONS:
        raise dl.DirectLocalError("xt_operation_not_offered")
    if not isinstance(gid, str) or not CODE_GID_RE.fullmatch(gid):
        raise dl.DirectLocalError("xt_code_gid_invalid")
    if op == "limit" and (type(value) is not int or not 1 <= value <= USES_PER_CODE):
        raise dl.DirectLocalError("xt_limit_value_invalid")
    if op == "close" and value is not None:
        raise dl.DirectLocalError("xt_limit_value_invalid")


class XtShopifyClient(direct.ShopifyDirectClient):
    """Admin GraphQL client of the XT till status app: two pinned reads and,
    only when ``mutations_enabled`` (``apply`` with the switch on), the two
    pinned code mutations. A mutation is retried only on a throttled answer
    (not executed), never on a transport failure, timeout or 5xx."""

    def __init__(self, *, mutations_enabled: bool, **kwargs: Any):
        super().__init__(**kwargs)
        self.mutations_enabled = bool(mutations_enabled)
        self._mutation_errors: list[str] = []

    def __repr__(self) -> str:
        return "XtShopifyClient()"

    def _query_allowed(self, query: str) -> bool:
        return query in READ_QUERIES or (query in MUTATION_TEXTS and self.mutations_enabled)

    def _retry_allowed(self, query: str, error: direct.ShopifyDirectError) -> bool:
        if query in MUTATION_TEXTS:
            self._mutation_errors.append(error.code)
            return error.code == THROTTLED
        return True

    def verify_session(self, *, store_gid: str) -> str:
        data = self.execute(direct.SESSION_QUERY, {})
        if set(data) != {"shop", "currentAppInstallation"} or data.get("shop") != {"id": store_gid, "myshopifyDomain": self.shop_domain}:
            raise direct.ShopifyDirectError("shopify_store_identity_mismatch")
        installation = data["currentAppInstallation"]
        scopes = installation.get("accessScopes") if isinstance(installation, dict) else None
        _shape(isinstance(scopes, list) and all(isinstance(i, dict) and set(i) == {"handle"} and isinstance(i["handle"], str) for i in scopes))
        handles = [item["handle"] for item in scopes]
        if len(set(handles)) != len(handles) or frozenset(handles) not in SCOPE_SETS:
            raise direct.ShopifyDirectError("shopify_token_scope_not_expected")
        return SCOPE_SETS[frozenset(handles)]

    def codes(self, max_pages: int) -> tuple[dict[str, XtCode], bool]:
        """Every XT code the two searches list, by node ID. ``complete`` is
        false when a search reached the page cap."""

        found: dict[str, XtCode] = {}
        complete = True
        for search in CODE_SEARCHES:
            after = None
            for _ in range(max_pages):
                page = self.execute(CODES_QUERY, {"first": CODES_PAGE, "after": after, "search": search}).get("codeDiscountNodes")
                _shape(isinstance(page, dict) and isinstance(page.get("nodes"), list) and isinstance(page.get("pageInfo"), dict))
                for node in page["nodes"]:
                    code = parse_code(node)
                    if code is not None:
                        found[code.gid] = code
                if page["pageInfo"].get("hasNextPage") is False:
                    break
                after = page["pageInfo"].get("endCursor")
                _shape(isinstance(after, str) and bool(after))
            else:
                complete = False
        return found, complete

    def write(self, op: str, gid: str, value: int | None = None) -> tuple[str, str | None]:
        """One code mutation: ``(state, code)``. Refusals (a variable not
        allowed, mutations off) raise before any HTTP call."""

        check_write(op, gid, value)
        query, payload_field = MUTATIONS[op]
        if not self._query_allowed(query):
            raise direct.ShopifyDirectError("shopify_query_not_pinned")
        variables: dict[str, Any] = {"id": gid}
        if op == "limit":
            variables["basicCodeDiscount"] = {"usageLimit": value}
        sent_before = self.stats.requests
        self._mutation_errors = []
        try:
            data = self.execute(query, variables)
        except direct.ShopifyDirectError as exc:
            if self.stats.requests == sent_before:
                return NOT_WRITTEN, exc.code
            if exc.code in BUDGET_CODES and self._mutation_errors and all(code == THROTTLED for code in self._mutation_errors):
                return NOT_WRITTEN, "shopify_retry_budget_exhausted"
            return UNCERTAIN, exc.code
        payload = data.get(payload_field)
        if set(data) != {payload_field} or not isinstance(payload, dict) or not isinstance(payload.get("userErrors"), list):
            return UNCERTAIN, "code_response_unproven"
        if payload["userErrors"]:
            return REJECTED, "shopify_user_error"  # no message is stored or printed
        node = payload.get("codeDiscountNode")
        discount = node.get("codeDiscount") if isinstance(node, dict) else None
        if not isinstance(node, dict) or node.get("id") != gid or not isinstance(discount, dict):
            return UNCERTAIN, "code_response_unproven"
        if op == "limit" and discount.get("usageLimit") != value:
            return UNCERTAIN, "code_response_unproven"
        if op == "close" and discount.get("status") != "EXPIRED":
            return UNCERTAIN, "code_response_unproven"
        return DONE, None


class XtTokenCache(direct.TokenCache):
    """The #155 DPAPI token cache, checking this app's scope sets."""

    def load(self, now: datetime) -> tuple[str, datetime] | None:
        try:
            if not self.path.exists():
                return None
            raw = self.path.read_bytes()
        except OSError:
            self.note = "token_cache_unreadable"
            return None
        try:
            if len(raw) > direct.TOKEN_CACHE_MAX_BYTES:
                raise direct.ShopifyDirectError("token_cache_unreadable")
            value = json.loads(self.protector.unprotect(raw, self._entropy).decode("utf-8"))
            if not isinstance(value, dict) or set(value) != {"schema", "shop_domain", "expires_at", "scope", "access_token"}:
                raise direct.ShopifyDirectError("token_cache_unreadable")
            if value["schema"] != direct.TOKEN_CACHE_SCHEMA or value["shop_domain"] != self.shop_domain:
                raise direct.ShopifyDirectError("token_cache_unreadable")
            expires_at = dl.parse_created_at(value["expires_at"])
            token = direct._secret(value["access_token"], "token_cache_unreadable")
            if direct._scopes(value["scope"]) not in SCOPE_SETS or expires_at is None:
                raise direct.ShopifyDirectError("token_cache_unreadable")
        except (direct.ShopifyDirectError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            self.note = "token_cache_unreadable"
            self.clear()
            return None
        if now >= expires_at - timedelta(seconds=direct.TOKEN_REFRESH_MARGIN_SECONDS):
            self.note = "token_cache_expired"
            self.clear()
            return None
        return token, expires_at


class XtTokenProvider(direct.ClientCredentialsTokenProvider):
    """The #155 client-credentials grant, for this app's scope sets."""

    def __init__(self, shop_domain: str, client_id: Any, client_secret: Any, **kwargs: Any):
        protector = kwargs.pop("cache_protector", None)
        path = kwargs.pop("cache_path", None)
        super().__init__(shop_domain, client_id, client_secret, **kwargs)
        self.cache = None if protector is None else XtTokenCache(path, protector, shop_domain=shop_domain, client_id=self._client_id)

    def __repr__(self) -> str:
        return "XtTokenProvider()"

    def token(self) -> str:
        now = self._clock()
        if self._token is not None and self._expires_at is not None and now < self._expires_at - timedelta(seconds=direct.TOKEN_REFRESH_MARGIN_SECONDS):
            return self._token
        self._token = self._expires_at = None
        cached = self.cache.load(now) if self.cache is not None else None
        if cached is not None:
            self._token, self._expires_at = cached
            self.cache_hits += 1
            return self._token
        import urllib.parse

        body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": self._client_id, "client_secret": self._client_secret}).encode("ascii")
        self.requests += 1
        response = self._transport(self._url, body, {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}, self._timeout)
        if response.status in (400, 401, 403):
            raise direct.ShopifyDirectError("shopify_client_credentials_rejected")
        if response.status != 200:
            error = direct.http_error(response)
            raise direct.ShopifyDirectError("shopify_token_request_failed", retryable=error.retryable, retry_after_seconds=error.retry_after_seconds)
        try:
            value = json.loads(response.body.decode("utf-8")) if len(response.body) <= 65_536 else None
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            value = None
        if not isinstance(value, dict):
            raise direct.ShopifyDirectError("shopify_token_response_invalid")
        token = direct._secret(value.get("access_token"), "shopify_token_response_invalid")
        expires_in = value.get("expires_in")
        if isinstance(expires_in, bool) or not isinstance(expires_in, int) or not direct.TOKEN_MIN_LIFETIME_SECONDS <= expires_in <= direct.TOKEN_MAX_LIFETIME_SECONDS:
            raise direct.ShopifyDirectError("shopify_token_response_invalid")
        scopes = direct._scopes(value.get("scope"))
        if scopes not in SCOPE_SETS:
            raise direct.ShopifyDirectError("shopify_token_scope_not_expected")
        self._token, self._expires_at = token, now + timedelta(seconds=expires_in)
        if self.cache is not None:
            self.cache.save(token, self._expires_at, scopes)
        return token


def token_provider(connection: sync.ShopifyConnection, environ: Mapping[str, str], transport: Any, clock: Callable[[], datetime], *,
                   root: Path, protector: Any = None) -> Any:
    if connection.auth_method == "admin_api_access_token":
        return direct.StaticTokenProvider(environ.get(connection.auth_env["token_env"]))
    cache_protector = None
    if connection.token_cache == "dpapi_current_user":
        cache_protector = protector if protector is not None else direct.DpapiProtector()
    return XtTokenProvider(
        connection.shop_domain, environ.get(connection.auth_env["client_id_env"]), environ.get(connection.auth_env["client_secret_env"]),
        transport=transport, clock=clock, timeout=connection.http_timeout_seconds, cache_protector=cache_protector,
        cache_path=root / TOKEN_CACHE_FILE,
    )


# --------------------------------------------------------------------------
# Counting (pure): design r1 6.2 and 6.3
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Traveller:
    """A code's AutoCount record as matched: ``member_no`` (None when no
    record), its type today and ``member_since``: the Singapore day this tool
    first saw it as MEMBER (receipts on or after it are member-rate sales)."""

    member_no: str | None
    member_type: str | None
    member_since: date | None
    status: str  # matched, member, no_till_record, no_phone, memberno_conflict, link_conflict, type_other

    def __repr__(self) -> str:
        return "Traveller()"


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def group_receipts(rows: Iterable[Mapping[str, Any]], remarks: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Receipt rows (one per discount line) and remark rows -> one dict per
    DocKey with its discount texts and the remark code token, if any."""

    receipts: dict[Any, dict[str, Any]] = {}
    for row in rows:
        receipt = receipts.setdefault(row["DocKey"], {"doc_key": row["DocKey"], "day": _day(row.get("DocDate")), "cancelled": row.get("Cancelled"),
                                                      "positive": row.get("IsPositive"), "member_no": row.get("MemberNo"),
                                                      "discounts": [], "remark_code": None})
        if row.get("Discount") is not None:
            receipt["discounts"].append(row["Discount"])
    for row in remarks:
        receipt = receipts.setdefault(row["DocKey"], {"doc_key": row["DocKey"], "day": _day(row.get("DocDate")), "cancelled": row.get("Cancelled"),
                                                      "positive": row.get("IsPositive"), "member_no": None, "discounts": [], "remark_code": None})
        match = REMARK_TOKEN_RE.search(str(row.get("RemarkCode") or ""))
        receipt["remark_code"] = match.group(0).upper() if match else None
    return sorted(receipts.values(), key=lambda r: (r["day"] or date.min, str(r["doc_key"])))


def count_uses(codes: list[XtCode], travellers: Mapping[str, Traveller], receipts: list[dict[str, Any]],
               member_rates: Iterable[Decimal]) -> dict[str, int]:
    """In-store uses per code GID. A receipt counts once, for at most one
    code: the code named in its remark; else, by the traveller's MemberNo with
    a member-rate line while not MEMBER, the code of that traveller that ends
    first and still has uses left (else the first that ends). Only completed
    receipts (``Cancelled`` 'F', total above zero) in the code's days count."""

    rates = set(member_rates)
    uses = {code.gid: 0 for code in codes}
    by_name = {code.name: code for code in codes}
    by_member: dict[str, list[XtCode]] = {}
    for code in codes:
        person = travellers.get(code.gid)
        if person is not None and person.member_no is not None:
            by_member.setdefault(sync.member_no_key(person.member_no), []).append(code)

    def in_window(code: XtCode, day: date | None) -> bool:
        return day is not None and code.created_day is not None and code.created_day <= day and (code.ends_day is None or day <= code.ends_day)

    for receipt in receipts:
        if str(receipt["cancelled"] or "").strip() != "F" or receipt["positive"] != 1:
            continue  # voided, a return or a zero receipt: never a use (and never gives one back)
        day = receipt["day"]
        named = by_name.get(receipt["remark_code"]) if receipt["remark_code"] else None
        if named is not None and in_window(named, day):
            uses[named.gid] += 1
            continue
        if not receipt["member_no"] or not any(pos.rate_of(text, rates) is not None for text in receipt["discounts"]):
            continue
        candidates = []
        for code in by_member.get(sync.member_no_key(str(receipt["member_no"])), []):
            person = travellers[code.gid]
            if person.member_type not in NON_MEMBER_TYPES and person.member_type != MEMBER:
                continue  # a type this slice does not know: never counted
            if person.member_since is not None and day is not None and day >= person.member_since:
                continue  # member rate, not an XT use
            if in_window(code, day):
                candidates.append(code)
        if not candidates:
            continue
        candidates.sort(key=lambda c: (c.ends_day or date.max, c.name))
        open_codes = [c for c in candidates if c.online + uses[c.gid] < USES_PER_CODE]
        uses[(open_codes or candidates)[0].gid] += 1
    return uses


@dataclass(frozen=True)
class Plan:
    """One code's Shopify write: ``limit`` (lower, or raise back) or ``close``."""

    code: XtCode
    op: str
    value_before: int | None
    value_after: int | None
    in_store: int
    word: str  # lower, raise, close


def decide(code: XtCode, in_store: int, history: Mapping[str, Any]) -> tuple[Plan | None, str | None]:
    """Design r1 6.3 for one shape-ok ACTIVE code. ``history``: this tool's
    DONE writes for the code (``original``: the limit before its first
    limit write; ``last_limit``: the value it last set). Returns ``(plan,
    alert code)``; the alert code leaves the code alone."""

    limit = code.usage_limit
    last = history.get("last_limit")
    if last is not None and limit != last:
        return None, "limit_changed_outside"  # someone changed it by hand since this tool did
    if last is None and limit != USES_PER_CODE:
        return None, "limit_changed_outside"  # not the XT shape this tool starts from
    total = code.online + in_store
    if total >= USES_PER_CODE:
        return Plan(code, "close", limit, None, in_store, "close"), ("over_three_uses" if total > USES_PER_CODE else None)
    # Never above 3: this tool touches only a code that started at 3 (the
    # check above), so 3 is also the value it first lowered the code from.
    target = USES_PER_CODE - in_store
    if target <= code.online:  # cannot happen while total < 3; never sent below online uses
        return None, None
    if target == limit:
        return None, None
    return Plan(code, "limit", limit, target, in_store, "lower" if target < limit else "raise"), None


# --------------------------------------------------------------------------
# Own ledger
# --------------------------------------------------------------------------

LEDGER_SCHEMA = """
CREATE TABLE meta(
  id INTEGER PRIMARY KEY CHECK (id = 1), tool TEXT NOT NULL CHECK (tool = 'xb355_xt_till_status'), ledger_id TEXT NOT NULL,
  autocount_book TEXT NOT NULL CHECK (autocount_book IN ('AED_TESTINGAPI', 'AED_XBOUNDARIES')),
  store_gid TEXT NOT NULL, shop_domain TEXT NOT NULL, ref_key TEXT NOT NULL CHECK (length(ref_key) = 64), created_at TEXT NOT NULL,
  uses_per_code INTEGER NOT NULL CHECK (uses_per_code = 3));
CREATE TABLE code_writes(
  write_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
  code_gid TEXT NOT NULL CHECK (code_gid GLOB 'gid://shopify/DiscountCodeNode/[1-9]*'),
  code_name TEXT NOT NULL CHECK (code_name GLOB 'XT-INV[0-9]*'),
  op TEXT NOT NULL CHECK (op IN ('limit', 'close', 'undo_limit')),
  value_before INTEGER CHECK (value_before IS NULL OR value_before BETWEEN 0 AND 3),
  value_after INTEGER CHECK (value_after IS NULL OR value_after BETWEEN 1 AND 3),
  in_store INTEGER NOT NULL CHECK (in_store >= 0), online INTEGER NOT NULL CHECK (online >= 0),
  state TEXT NOT NULL CHECK (state IN ('INTENT', 'DONE', 'REJECTED', 'NOT_WRITTEN', 'UNCERTAIN')),
  code TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  CHECK ((op = 'close') = (value_after IS NULL)));
CREATE TABLE travellers(
  code_gid TEXT PRIMARY KEY, member_no TEXT, first_type TEXT, first_seen_at TEXT NOT NULL, member_since TEXT);
CREATE TABLE runs(run_id TEXT PRIMARY KEY, command TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, summary TEXT);
CREATE TABLE reviews(subject TEXT PRIMARY KEY, code TEXT NOT NULL, first_seen_at TEXT NOT NULL);
CREATE TRIGGER meta_immutable BEFORE UPDATE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER code_writes_no_delete BEFORE DELETE ON code_writes BEGIN SELECT RAISE(ABORT, 'code_write_immutable'); END;
CREATE TRIGGER code_writes_binding_immutable BEFORE UPDATE OF write_id, run_id, code_gid, code_name, op, value_before, value_after,
  in_store, online, created_at ON code_writes BEGIN SELECT RAISE(ABORT, 'code_write_immutable'); END;
CREATE TRIGGER code_writes_settled_stay BEFORE UPDATE ON code_writes
  WHEN OLD.state IN ('DONE', 'REJECTED', 'NOT_WRITTEN') BEGIN SELECT RAISE(ABORT, 'code_write_settled'); END;
CREATE TRIGGER code_writes_transition BEFORE UPDATE OF state ON code_writes
  WHEN NOT ((OLD.state = 'INTENT' AND NEW.state IN ('DONE', 'REJECTED', 'NOT_WRITTEN', 'UNCERTAIN'))
         OR (OLD.state = 'UNCERTAIN' AND NEW.state IN ('DONE', 'NOT_WRITTEN')))
  BEGIN SELECT RAISE(ABORT, 'code_write_transition_invalid'); END;
CREATE TRIGGER code_writes_new_is_intent BEFORE INSERT ON code_writes
  WHEN NEW.state <> 'INTENT' BEGIN SELECT RAISE(ABORT, 'code_write_must_start_intent'); END;
CREATE TRIGGER travellers_no_delete BEFORE DELETE ON travellers BEGIN SELECT RAISE(ABORT, 'traveller_immutable'); END;
CREATE TRIGGER travellers_member_since_once BEFORE UPDATE ON travellers
  WHEN OLD.member_since IS NOT NULL OR NEW.code_gid <> OLD.code_gid OR NEW.first_seen_at <> OLD.first_seen_at
    OR NEW.first_type IS NOT OLD.first_type
  BEGIN SELECT RAISE(ABORT, 'traveller_immutable'); END;
CREATE TRIGGER runs_no_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT, 'run_immutable'); END;
CREATE TRIGGER runs_binding_immutable BEFORE UPDATE OF run_id, command, started_at ON runs BEGIN SELECT RAISE(ABORT, 'run_immutable'); END;
CREATE TRIGGER reviews_immutable BEFORE UPDATE ON reviews BEGIN SELECT RAISE(ABORT, 'review_immutable'); END;
CREATE TRIGGER reviews_no_delete BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT, 'review_immutable'); END;
"""


class XtLedger:
    """Single-owner SQLite ledger in the tool's own private root."""

    def __init__(self, root: Path, *, clock: Callable[[], datetime] = dl.utc_now):
        self.root = Path(root)
        self.clock = clock
        self._lock = dl._OwnerLock(self.root / LOCK_FILE)
        self.conn = None
        try:
            self.conn = sqlite3.connect(self.root / LEDGER_FILE, isolation_level=None, timeout=0)
            self.conn.row_factory = sqlite3.Row
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            tables = {row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not (version == 0 and not tables) and (version != SCHEMA_VERSION or "code_writes" not in tables):
                raise dl.DirectLocalError("xt_ledger_not_recognised")
            for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON", "trusted_schema=OFF", "recursive_triggers=ON"):
                self.conn.execute(f"PRAGMA {pragma}")
            if version == 0 and not tables:
                with self.tx() as conn:
                    for statement in dl._split_sql(LEDGER_SCHEMA):
                        conn.execute(statement)
                    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except sqlite3.DatabaseError:
            if self.conn is not None:
                self.conn.close()
            self._lock.release()
            raise dl.DirectLocalError("xt_ledger_not_recognised") from None
        except BaseException:
            if self.conn is not None:
                self.conn.close()
            self._lock.release()
            raise

    def now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            raise dl.DirectLocalError("clock_must_be_timezone_aware")
        return value.astimezone(timezone.utc)

    def close(self) -> None:
        try:
            self.conn.close()
        finally:
            self._lock.release()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def init_meta(self, config: XtConfig) -> dict[str, Any]:
        with self.tx() as conn:
            row = conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()
            if row is not None:
                self._check(row, config)
                return {"status": "existing"}
            conn.execute(
                "INSERT INTO meta(id, tool, ledger_id, autocount_book, store_gid, shop_domain, ref_key, created_at, uses_per_code) "
                "VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
                (TOOL, f"xt-{uuid.uuid4().hex}", config.autocount_book, config.shopify.store_gid, config.shopify.shop_domain,
                 secrets.token_hex(32), dl.ts(self.now()), USES_PER_CODE),
            )
        return {"status": "initialised"}

    @staticmethod
    def _check(row: sqlite3.Row, config: XtConfig) -> None:
        if (row["tool"], row["autocount_book"], row["store_gid"], row["shop_domain"], row["uses_per_code"]) != (
                TOOL, sync.check_book(config.autocount_book), config.shopify.store_gid, config.shopify.shop_domain, USES_PER_CODE):
            raise dl.DirectLocalError("xt_ledger_binding_mismatch")

    def check_binding(self, config: XtConfig) -> None:
        row = self.conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()
        if row is None:
            raise dl.DirectLocalError("xt_ledger_not_initialised")
        self._check(row, config)

    def ref(self, kind: str, value: str) -> str:
        key = self.conn.execute("SELECT ref_key FROM meta WHERE id = 1").fetchone()[0]
        return f"{kind}-" + hmac.new(bytes.fromhex(key), f"{kind}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()[:dl.MEMBER_REF_HEX]

    def start_run(self, command: str) -> str:
        run_id = uuid.uuid4().hex
        with self.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, command, started_at) VALUES (?, ?, ?)", (run_id, command, dl.ts(self.now())))
        return run_id

    def finish_run(self, run_id: str, summary: Mapping[str, Any]) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE runs SET finished_at = ?, summary = ? WHERE run_id = ?", (dl.ts(self.now()), json.dumps(summary, sort_keys=True), run_id))

    def review_once(self, subject: str, code: str) -> bool:
        with self.tx() as conn:
            if conn.execute("SELECT 1 FROM reviews WHERE subject = ?", (subject,)).fetchone() is not None:
                return False
            conn.execute("INSERT INTO reviews(subject, code, first_seen_at) VALUES (?, ?, ?)", (subject, code, dl.ts(self.now())))
        return True

    def open_writes(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM code_writes WHERE state IN ('INTENT', 'UNCERTAIN') ORDER BY rowid").fetchall()

    def add_intent(self, *, run_id: str, plan: Plan, op: str | None = None) -> str:
        write_id = f"xtw-{uuid.uuid4().hex}"
        now = dl.ts(self.now())
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO code_writes(write_id, run_id, code_gid, code_name, op, value_before, value_after, in_store, online, state, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'INTENT', ?, ?)",
                (write_id, run_id, plan.code.gid, plan.code.name, op or plan.op, plan.value_before, plan.value_after, plan.in_store,
                 plan.code.online, now, now),
            )
        return write_id

    def set_outcome(self, write_id: str, state: str, code: str | None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE code_writes SET state = ?, code = ?, updated_at = ? WHERE write_id = ?", (state, code, dl.ts(self.now()), write_id))

    def history(self, code_gid: str) -> dict[str, Any]:
        """This tool's DONE writes for a code: the limit before its first
        limit write, the limit it last set, and whether it closed the code."""

        rows = self.conn.execute("SELECT op, value_before, value_after, in_store FROM code_writes WHERE code_gid = ? AND state = 'DONE' "
                                 "ORDER BY rowid", (code_gid,)).fetchall()
        limits = [row for row in rows if row["op"] in ("limit", "undo_limit")]
        closes = [row for row in rows if row["op"] == "close"]
        return {"original": limits[0]["value_before"] if limits else None, "last_limit": limits[-1]["value_after"] if limits else None,
                "closed_in_store": closes[-1]["in_store"] if closes else None}

    def traveller(self, code_gid: str, member_no: str | None, member_type: str | None, today: date, created_day: date | None) -> date | None:
        """Records the code's traveller and returns ``member_since``: the
        first day this tool saw the record as MEMBER (the code's first day
        when the very first sighting was already MEMBER). Set once."""

        now = dl.ts(self.now())
        with self.tx() as conn:
            row = conn.execute("SELECT * FROM travellers WHERE code_gid = ?", (code_gid,)).fetchone()
            if row is None:
                since = (created_day or today) if member_type == MEMBER else None
                conn.execute("INSERT INTO travellers(code_gid, member_no, first_type, first_seen_at, member_since) VALUES (?, ?, ?, ?, ?)",
                             (code_gid, member_no, member_type, now, since.isoformat() if since else None))
                return since
            if row["member_since"] is not None:
                return date.fromisoformat(row["member_since"])
            if member_type == MEMBER:
                conn.execute("UPDATE travellers SET member_since = ?, member_no = ? WHERE code_gid = ?", (today.isoformat(), member_no, code_gid))
                return today
            if member_no is not None and row["member_no"] != member_no:
                conn.execute("UPDATE travellers SET member_no = ? WHERE code_gid = ?", (member_no, code_gid))
            return None

    def status(self, config: XtConfig) -> dict[str, Any]:
        self.check_binding(config)
        conn = self.conn
        writes = {f"{row[0]}:{row[1]}": row[2] for row in conn.execute("SELECT op, state, COUNT(*) FROM code_writes GROUP BY op, state")}
        return {"status": "ok", "command": "status", "code_writes": writes, "open_writes": len(self.open_writes()),
                "reviews": conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0],
                "runs": conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], "stop_file_present": (self.root / STOP_FILE).exists()}


# --------------------------------------------------------------------------
# Alert (errors only; at most once a day per problem)
# --------------------------------------------------------------------------

ALERT_SCHEMA = "xb.xt.till_status_alert.v1"
ALERT_EVENT = "xt_till_status"
ALERT_USER_AGENT = "xb-xt-till-status/1"
ALERT_STATE_SCHEMA = "xb.xt.till_status_alert_state.v1"
ALERT_PAYLOAD_KEYS = ("schema", "event", "run_id", "status", "failure_code", "alerts", "counts")
FAILURE_CODES = ("shopify_read_failed", "sql_read_failed", "identity_refused", "credential_unavailable", "sql_lock_timeout",
                 "links_unreadable", "ledger_refused", "internal_error")
ALERT_CODES = ("pos_sync_stale", "clock_mismatch", "xt_code_unexpected", "limit_changed_outside", "closed_then_voided", "memberno_conflict",
               "link_conflict", "write_rejected", "write_uncertain", "write_unresolved", "writes_capped", "stop_file_present", "over_three_uses")
EMAIL_COUNT_KEYS = ("codes_read", "codes_open", "in_store_uses", "would_lower", "would_raise", "would_close", "lowered", "raised", "closed")
ALERT_KEEP_DAYS = 8
COUNT_MAX = 1_000_000


def _count(value: Any) -> int:
    return value if type(value) is int and 0 <= value <= COUNT_MAX else 0


def build_alert_payload(run_id: Any, failure_code: str | None, alerts: Iterable[str], counts: Mapping[str, Any]) -> dict[str, Any]:
    """The sanitized event: closed keys, closed codes and whole numbers only."""

    codes = sorted({a for a in alerts if a in ALERT_CODES})[:20]
    failed = failure_code is not None
    return {
        "schema": ALERT_SCHEMA, "event": ALERT_EVENT,
        "run_id": run_id if isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id) else "unknown",
        "status": "failed" if failed else "alerts",
        "failure_code": (failure_code if failure_code in FAILURE_CODES else "internal_error") if failed else None,
        "alerts": codes,
        "counts": {key: _count(counts.get(key)) for key in EMAIL_COUNT_KEYS},
    }


def _load_alert_state(root: Path) -> dict[str, str]:
    try:
        raw = json.loads((root / ALERT_STATE_FILE).read_text(encoding="utf-8"))
        if raw.get("schema") != ALERT_STATE_SCHEMA or not isinstance(raw.get("sent"), dict):
            return {}
        return {str(k): v for k, v in raw["sent"].items() if isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        return {}


def send_alert(config: XtConfig, root: Path, *, run_id: str, now: datetime, failure_code: str | None, alerts: Iterable[str],
               counts: Mapping[str, Any], environ: Mapping[str, str] | None = None, transport: Any = None,
               credential_reader: Any = None) -> str:
    """At most one bounded POST, only for problems not yet emailed today
    (Singapore day). Never raises; never returns the URL, secret or body. A
    failed send leaves the state, so the next run retries."""

    alert = config.alert
    keys_now = sorted({f"failed:{failure_code}"} if failure_code else {f"alert:{a}" for a in alerts if a in ALERT_CODES})
    if not alert["webhook_enabled"]:
        return "disabled"
    if not keys_now:
        return "no_alert"
    try:
        today = now.astimezone(SGT).date()
        sent = {k: v for k, v in _load_alert_state(root).items() if _within(v, today)}
        new = [key for key in keys_now if f"{today.isoformat()}:{key}" not in sent]
        if not new:
            return "suppressed"
        state_path = root / ALERT_STATE_FILE
        tag = (run_id or uuid.uuid4().hex)[:8]
        try:
            # Rewrite first: a folder that cannot be written could not stop an
            # hourly repeat, so nothing is sent.
            stock.replace_atomic(state_path, stock.json_bytes({"schema": ALERT_STATE_SCHEMA, "sent": dict(sorted(sent.items()))}), tag)
        except OSError:
            return "not_sent_state_unwritable"
        secret = stock.read_alert_secret(alert, environ, credential_reader)
        if secret is None:
            return "secret_unavailable"
        new_alerts = [key.split(":", 1)[1] for key in new if key.startswith("alert:")]
        payload = build_alert_payload(run_id, failure_code, new_alerts, counts)
        if tuple(payload) != ALERT_PAYLOAD_KEYS:
            return "error"
        body = json.dumps(payload, ensure_ascii=True).encode("ascii")
        headers = {"Content-Type": "application/json", "User-Agent": ALERT_USER_AGENT, alert["auth_header_name"]: secret}
        try:
            code = (transport or stock.post_alert)(alert["webhook_url"], headers, body, alert["timeout_seconds"])
        except (OSError, ValueError, http.client.HTTPException):
            code = None
        status = stock._http_status(code)
        if status is None or not 200 <= status < 300:
            return "send_failed"
        for key in new:
            sent[f"{today.isoformat()}:{key}"] = dl.ts(now)
        try:
            stock.replace_atomic(state_path, stock.json_bytes({"schema": ALERT_STATE_SCHEMA, "sent": dict(sorted(sent.items()))}), tag)
        except OSError:
            pass  # written moments ago: one repeat at most
        return "sent"
    except Exception:  # noqa: BLE001 - an alert bug must never change the run's result.
        return "error"


def _within(stamp: str, today: date) -> bool:
    parsed = dl.parse_created_at(stamp)
    return parsed is not None and (today - parsed.astimezone(SGT).date()).days <= ALERT_KEEP_DAYS


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------

MAX_REFS = 200


@dataclass
class RunSummary:
    command: str
    counts: dict[str, int] = field(default_factory=dict)
    alerts: list[str] = field(default_factory=list)
    refs: list[dict[str, Any]] = field(default_factory=list)
    stopped: str | None = None

    def count(self, code: str, number: int = 1) -> None:
        self.counts[code] = self.counts.get(code, 0) + number

    def ref(self, code: str, code_name: str, member_no: str | None = None, **extra: Any) -> None:
        if len(self.refs) < MAX_REFS:
            entry: dict[str, Any] = {"code": code, "xt_code": code_name, **extra}
            if member_no:
                entry["member_no_masked"] = mask(member_no)
            self.refs.append(entry)

    def alert(self, code: str) -> None:
        self.count(code)
        if code not in self.alerts:
            self.alerts.append(code)


class XtEngine:
    """One bounded run. ``shopify`` provides ``verify_session``, ``codes``
    and ``write``; ``book`` is called with ``(numbers, start, end)`` and
    returns the SQL snapshot (``read_book``); ``inputs`` returns
    ``(sync_links, active_claims, voided_pairs)``."""

    def __init__(self, config: XtConfig, ledger: XtLedger, *, shopify: Any, book: Callable[[list[str], date, date], dict[str, Any]],
                 inputs: Callable[[], tuple[list, list, list]] | None = None):
        self.config = config
        self.ledger = ledger
        self.shopify = shopify
        self.book = book
        self._inputs = inputs or (lambda: (tags.read_sync_links(config), *tags.read_member_core(config)))

    def _alert_once(self, summary: RunSummary, code: str, subject: str, code_name: str, member_no: str | None = None) -> None:
        summary.count(code)
        if self.ledger.review_once(f"{code}:{subject}", code):
            summary.alert(code)
            summary.ref(code, code_name, member_no)

    def run(self, *, apply: bool) -> dict[str, Any]:
        command = "apply" if apply else "observe"
        if apply and not self.config.shopify_write_enabled:
            raise dl.DirectLocalError("xt_shopify_write_disabled")
        self.ledger.check_binding(self.config)
        run_id = self.ledger.start_run(command)
        summary = RunSummary(command)
        now = self.ledger.now()
        today = now.astimezone(SGT).date()
        failure: str | None = None
        writes_ok = False
        try:
            try:
                links = tags.build_links(*self._inputs())
            except dl.DirectLocalError:
                raise ReadFailure("links_unreadable") from None
            try:
                summary.counts["scope_set:" + self.shopify.verify_session(store_gid=self.config.shopify.store_gid)] = 1
                codes, complete = self.shopify.codes(self.config.shopify_max_code_pages)
            except dl.DirectLocalError:
                raise ReadFailure("shopify_read_failed") from None
            if not complete:
                raise ReadFailure("shopify_read_failed")  # a missing page could hide a code: read again next run
            unresolved = self._settle(codes, summary)
            horizon = today - timedelta(days=self.config.code_lookback_days)
            usable = []
            for code in sorted(codes.values(), key=lambda c: c.name):
                if code.problem is not None:
                    self._alert_once(summary, "xt_code_unexpected", code.gid, code.name)
                    continue
                if code.created_day is None or code.created_day < horizon:
                    continue
                usable.append(code)
            summary.counts["codes_read"] = len(usable)
            travellers, numbers = self._match(usable, links, summary)
            start = min((c.created_day for c in usable), default=today)
            try:
                snapshot = self.book(numbers, start, today + timedelta(days=1))
            except ReadFailure:
                raise
            except Exception:  # noqa: BLE001 - any SQL problem stops the run before a write
                raise ReadFailure("sql_read_failed") from None
            people = self._people(usable, travellers, snapshot["members"], today, summary)
            receipts = group_receipts(snapshot["receipts"], snapshot["remarks"])
            uses = count_uses(usable, people, receipts, self.config.member_rates)
            writes_ok = self._guards(snapshot, now, summary)
            plans = self._plans(usable, uses, unresolved, summary)
            self._write(plans, summary, run_id=run_id, apply=apply and writes_ok)
        except ReadFailure as exc:
            failure = exc.code
            summary.stopped = exc.code
        result = {"status": "ok" if failure is None else "failed", "command": command, "run_id": run_id, "failure_code": failure,
                  "counts": dict(sorted(summary.counts.items())), "alerts": list(summary.alerts), "refs": list(summary.refs),
                  "stopped": summary.stopped, "writes_allowed": writes_ok}
        self.ledger.finish_run(run_id, result)
        return result

    def _settle(self, codes: Mapping[str, XtCode], summary: RunSummary) -> set[str]:
        """Every INTENT or UNCERTAIN write is settled by this run's read,
        before planning. Returns the codes left unresolved (left alone)."""

        unresolved = set()
        for row in self.ledger.open_writes():
            code = codes.get(row["code_gid"])
            if code is None:
                unresolved.add(row["code_gid"])
                self._alert_once(summary, "write_unresolved", row["write_id"], row["code_name"])
                continue
            landed = code.status == "EXPIRED" if row["op"] == "close" else code.usage_limit == row["value_after"]
            self.ledger.set_outcome(row["write_id"], DONE if landed else NOT_WRITTEN, "resolved_by_read")
            summary.count("write_settled_done" if landed else "write_settled_not_written")
        return unresolved

    def _match(self, codes: list[XtCode], links: tags.LinkSet, summary: RunSummary) -> tuple[dict[str, tuple[str, Any]], list[str]]:
        """Each code's customer -> how to find the AutoCount record: a clean
        link (``link``), else the phone's MemberNo in both forms (``phone``).
        Returns the match per code GID and every number to read."""

        matches: dict[str, tuple[str, Any]] = {}
        numbers: set[str] = set()
        for code in codes:
            gid = code.customer_gid
            if gid in links.conflicts:
                matches[code.gid] = ("link_conflict", None)
            elif gid in links.basis:
                member_no = links.basis[gid][0]
                matches[code.gid] = ("link", member_no)
                numbers.add(member_no)
            else:
                digits, state = sync.phone_member_no(code.phone)
                if digits is None:
                    matches[code.gid] = ("no_phone", None)
                    continue
                forms = tuple(f for f in (digits, sync.sg_local(digits)) if f)
                matches[code.gid] = ("phone", forms)
                numbers.update(forms)
        return matches, sorted(numbers)

    def _people(self, codes: list[XtCode], matches: Mapping[str, tuple[str, Any]], members: list[Mapping[str, Any]], today: date,
                summary: RunSummary) -> dict[str, Traveller]:
        book = {}
        for row in members:
            if row.get("MemberNo") is not None:
                book[sync.member_no_key(str(row["MemberNo"]))] = (str(row["MemberNo"]), str(row.get("MemberType") or "").strip())
        people: dict[str, Traveller] = {}
        for code in codes:
            kind, value = matches[code.gid]
            found: list[tuple[str, str]] = []
            if kind == "link":
                found = [book[k] for k in (sync.member_no_key(value),) if k in book]
            elif kind == "phone":
                found = [book[sync.member_no_key(f)] for f in value if sync.member_no_key(f) in book]
            if kind == "link_conflict":
                self._alert_once(summary, "link_conflict", code.gid, code.name)
                status = "link_conflict"
            elif kind == "no_phone":
                status = "no_phone"
            elif len(found) > 1:
                self._alert_once(summary, "memberno_conflict", code.gid, code.name)
                status = "memberno_conflict"
            elif not found:
                status = "no_till_record"
            else:
                status = "matched"
            if status != "matched":
                people[code.gid] = Traveller(None, None, None, status)
                summary.count(f"till_status:{status}")
                continue
            member_no, member_type = found[0]
            since = self.ledger.traveller(code.gid, member_no, member_type, today, code.created_day)
            if member_type == MEMBER:
                status = "member"
            elif member_type not in NON_MEMBER_TYPES:
                status = "type_other"
            summary.count(f"till_status:{status}")
            people[code.gid] = Traveller(member_no, member_type, since, status)
        return people

    def _guards(self, snapshot: Mapping[str, Any], now: datetime, summary: RunSummary) -> bool:
        """Run-level: no Shopify write when a till sync is stale or the
        AutoCount clock is off (design 3.5; counts could be low)."""

        ok = True
        stale_after = now - timedelta(minutes=self.config.sync_stale_minutes)
        latest: dict[str, datetime] = {}
        for row in snapshot["sync"]:
            value = row.get("LastSyncTime")
            if not isinstance(value, datetime):
                continue
            value = value if value.tzinfo else value.replace(tzinfo=SGT)
            code = str(row.get("Location") or "").strip()
            if code not in latest or value > latest[code]:
                latest[code] = value
        stale = [o for o in self.config.outlets if o not in latest or latest[o] < stale_after]
        if stale:
            summary.counts["stale_outlets"] = len(stale)
            summary.alert("pos_sync_stale")
            ok = False
        server = snapshot["clock"]
        if not isinstance(server, datetime) or abs((server if server.tzinfo else server.replace(tzinfo=SGT)) - now) > CLOCK_TOLERANCE:
            summary.alert("clock_mismatch")
            ok = False
        return ok

    def _plans(self, codes: list[XtCode], uses: Mapping[str, int], unresolved: set[str], summary: RunSummary) -> list[Plan]:
        plans = []
        for code in codes:
            in_store = uses.get(code.gid, 0)
            summary.count("in_store_uses", in_store)
            history = self.ledger.history(code.gid)
            if code.status != "ACTIVE":
                closed = history["closed_in_store"]
                if closed is not None and code.online + in_store < USES_PER_CODE:
                    self._alert_once(summary, "closed_then_voided", code.gid, code.name)
                continue
            summary.count("codes_open")
            if code.gid in unresolved:
                continue
            plan, problem = decide(code, in_store, history)
            if problem is not None:
                self._alert_once(summary, problem, code.gid, code.name)
            if plan is not None:
                plans.append(plan)
                summary.count(f"would_{plan.word}")
                summary.ref(f"would_{plan.word}", code.name, in_store=in_store, online=code.online, limit_after=plan.value_after)
        return plans

    def _write(self, plans: list[Plan], summary: RunSummary, *, run_id: str, apply: bool) -> None:
        if not apply or not plans:
            return
        if len(plans) > self.config.max_code_writes_per_run:
            summary.alert("writes_capped")
            summary.counts["writes_capped"] = len(plans) - self.config.max_code_writes_per_run
            plans = plans[:self.config.max_code_writes_per_run]
        for plan in plans:
            if (self.ledger.root / STOP_FILE).exists():
                summary.stopped = "stop_file_present"
                summary.alert("stop_file_present")
                return
            check_write(plan.op, plan.code.gid, plan.value_after)  # before the INTENT row
            write_id = self.ledger.add_intent(run_id=run_id, plan=plan)
            try:
                state, code = self.shopify.write(plan.op, plan.code.gid, plan.value_after)
            except (http.client.HTTPException, OSError):
                state, code = UNCERTAIN, "shopify_transport_unmapped"  # it may have landed
            self.ledger.set_outcome(write_id, state, code)
            if state == DONE:
                word = {"lower": "lowered", "raise": "raised", "close": "closed"}[plan.word]
                summary.count(word)
                summary.ref(word, plan.code.name, limit_after=plan.value_after)
            elif state == REJECTED:
                summary.alert("write_rejected")
                summary.ref("write_rejected", plan.code.name)
            elif state == NOT_WRITTEN:
                summary.count("write_not_written")
                if code in BUDGET_CODES:
                    summary.stopped = code
                    return
            else:
                summary.alert("write_uncertain")
                summary.ref("write_uncertain", plan.code.name)
                summary.stopped = "write_uncertain"
                return

    def undo(self, *, limit: int) -> dict[str, Any]:
        """``undo-shopify``: puts back the limit this tool found (3) on open
        codes whose limit is still the value it set. Closed codes are never
        reopened (assumption A19): they are listed for a hand decision."""

        if not self.config.shopify_write_enabled:
            raise dl.DirectLocalError("xt_shopify_write_disabled")
        self.ledger.check_binding(self.config)
        if self.ledger.open_writes():
            raise dl.DirectLocalError("xt_open_writes_settle_first")
        run_id = self.ledger.start_run("undo-shopify")
        summary = RunSummary("undo-shopify")
        try:
            self.shopify.verify_session(store_gid=self.config.shopify.store_gid)
            codes, _complete = self.shopify.codes(self.config.shopify_max_code_pages)
        except dl.DirectLocalError:
            raise dl.DirectLocalError("xt_shopify_read_failed") from None
        done = 0
        for code in sorted(codes.values(), key=lambda c: c.name):
            history = self.ledger.history(code.gid)
            if history["closed_in_store"] is not None and code.status == "EXPIRED":
                summary.count("closed_by_tool_left_closed")
                summary.ref("closed_by_tool_left_closed", code.name)
                continue
            last, original = history["last_limit"], history["original"]
            if last is None or original is None or last == original or code.status != "ACTIVE":
                continue
            if code.usage_limit != last:
                summary.count("undo_skipped_changed")
                continue
            if done >= limit:
                summary.count("undo_capped")
                continue
            plan = Plan(code, "limit", last, original, 0, "raise")
            check_write("limit", code.gid, original)
            write_id = self.ledger.add_intent(run_id=run_id, plan=plan, op="undo_limit")
            try:
                state, outcome = self.shopify.write("limit", code.gid, original)
            except (http.client.HTTPException, OSError):
                state, outcome = UNCERTAIN, "shopify_transport_unmapped"
            self.ledger.set_outcome(write_id, state, outcome)
            summary.count(f"undo:{state.lower()}")
            summary.ref(f"undo:{state.lower()}", code.name, limit_after=original)
            done += 1
            if state == UNCERTAIN:
                summary.stopped = "write_uncertain"
                break
        result = {"status": "ok", "command": "undo-shopify", "run_id": run_id, "counts": dict(sorted(summary.counts.items())),
                  "refs": summary.refs, "stopped": summary.stopped}
        self.ledger.finish_run(run_id, result)
        return result


# --------------------------------------------------------------------------
# Digest (read only): the daily health and summary view
# --------------------------------------------------------------------------

_DIGEST_CODE_RE = re.compile(r"^[a-z0-9_:]{1,64}$")


def ledger_digest(root: Path, *, hours: int, now: datetime, config: XtConfig) -> dict[str, Any]:
    """Runs, failures and alert codes over the last ``hours``, open writes,
    and the latest run's counts. Codes and whole numbers only."""

    path = Path(root) / LEDGER_FILE
    if not path.is_file():
        raise dl.DirectLocalError("xt_ledger_missing")
    try:
        conn = tags.open_read_only(path)
    except sqlite3.Error:
        raise dl.DirectLocalError("xt_ledger_unreadable") from None
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise dl.DirectLocalError("xt_ledger_not_recognised")
        meta = conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()
        if meta is None:
            raise dl.DirectLocalError("xt_ledger_not_initialised")
        XtLedger._check(meta, config)
        since = dl.ts(now - timedelta(hours=hours))
        completed = unfinished = failed = 0
        alerts: dict[str, int] = {}
        latest: dict[str, Any] = {}
        for row in conn.execute("SELECT finished_at, summary FROM runs WHERE started_at >= ? ORDER BY started_at", (since,)):
            if row["finished_at"] is None:
                unfinished += 1
                continue
            completed += 1
            try:
                stored = json.loads(row["summary"] or "{}")
            except (json.JSONDecodeError, RecursionError):
                stored = {}
            stored = stored if isinstance(stored, dict) else {}
            latest = stored
            if stored.get("status") == "failed":
                failed += 1
            for code in stored.get("alerts") or []:
                if isinstance(code, str) and _DIGEST_CODE_RE.fullmatch(code):
                    alerts[code] = alerts.get(code, 0) + 1
        counts = latest.get("counts") if isinstance(latest.get("counts"), dict) else {}
        open_writes = conn.execute("SELECT COUNT(*) FROM code_writes WHERE state IN ('INTENT', 'UNCERTAIN')").fetchone()[0]
        return {"status": "ok", "command": "digest", "hours": hours, "runs": {"completed": completed, "unfinished": unfinished, "failed": failed},
                "alerts": dict(sorted(alerts.items())), "open_writes": open_writes,
                "latest": {key: _count(counts.get(key)) for key in EMAIL_COUNT_KEYS}}
    except sqlite3.Error:
        raise dl.DirectLocalError("xt_ledger_unreadable") from None
    finally:
        conn.close()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _emit(value: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str) + "\n")


def build_real_engine(config: XtConfig, ledger: XtLedger, *, environ: Mapping[str, str], apply: bool) -> XtEngine:
    transport = direct.UrllibTransport()
    shopify = XtShopifyClient(
        mutations_enabled=apply and config.shopify_write_enabled, shop_domain=config.shopify.shop_domain,
        api_version=config.shopify.api_version, token_provider=token_provider(config.shopify, environ, transport, dl.utc_now, root=ledger.root),
        transport=transport, timeout=config.http_timeout_seconds,
    )
    source = SqlSource(config)
    return XtEngine(config, ledger, shopify=shopify,
                    book=lambda numbers, start, end: read_book(source, config, numbers=numbers, start=start, end=end, environ=environ))


COMMANDS = ("check-config", "init", "status", "observe", "apply", "undo-shopify", "digest")


def main(argv: list[str] | None = None, *, engine_factory: Callable[[XtConfig, XtLedger, bool], XtEngine] | None = None,
         clock: Callable[[], datetime] = dl.utc_now, environ: Mapping[str, str] | None = None, transport: Any = None) -> int:
    parser = argparse.ArgumentParser(description="#355: count XT trip codes' in-store uses and strike them off the Shopify code")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--config", required=True)
    parser.add_argument("--hours", type=int, default=24, help="digest only: the last N hours of runs (1-720)")
    parser.add_argument("--max", type=int, default=0, help="undo-shopify only: at most N codes (1-20)")
    args = parser.parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        config = load_config(args.config)
        if args.command == "check-config":
            _emit(config.summary())
            return 0
        # The write switch is refused before any sign-in, read or ledger write.
        if args.command in ("apply", "undo-shopify") and not config.shopify_write_enabled:
            raise dl.DirectLocalError("xt_shopify_write_disabled")
        if args.command == "undo-shopify" and not 1 <= args.max <= 20:
            raise dl.DirectLocalError("undo_max_invalid")
        root = state_root(config)
        if args.command == "digest":
            if not 1 <= args.hours <= 720:
                raise dl.DirectLocalError("digest_hours_invalid")
            _emit(ledger_digest(root, hours=args.hours, now=clock(), config=config))
            return 0
    except dl.DirectLocalError as exc:
        _emit({"status": "refused", "code": exc.code})
        return 2
    try:
        ledger = XtLedger(root, clock=clock)
    except dl.DirectLocalError as exc:
        if exc.code == "ledger_locked_by_another_owner":
            _emit({"status": "busy", "code": exc.code})  # the hourly run of the hour before is still going
            return 0
        _ledger_alert(config, root, clock, environ, transport, args.command)
        _emit({"status": "refused", "code": exc.code})
        return 2
    try:
        if args.command == "init":
            _emit(ledger.init_meta(config))
            return 0
        try:
            ledger.check_binding(config)
        except dl.DirectLocalError as exc:
            _ledger_alert(config, root, clock, environ, transport, args.command)
            _emit({"status": "refused", "code": exc.code})
            return 2
        if args.command == "status":
            _emit(ledger.status(config))
            return 0
        apply = args.command in ("apply", "undo-shopify")
        factory = engine_factory or (lambda cfg, led, write: build_real_engine(cfg, led, environ=environ, apply=write))
        engine = factory(config, ledger, apply)
        if args.command == "undo-shopify":
            result = engine.undo(limit=args.max)
            _emit(result)
            return 3 if result["stopped"] else 0
        try:
            result = engine.run(apply=apply)
        except dl.DirectLocalError:
            raise
        except Exception:  # noqa: BLE001 - recorded as a code, never a traceback with data
            result = {"status": "failed", "command": args.command, "run_id": None, "failure_code": "internal_error", "counts": {},
                      "alerts": [], "refs": [], "stopped": "internal_error", "writes_allowed": False}
        result["alert_status"] = send_alert(config, root, run_id=result["run_id"] or "", now=clock(), failure_code=result["failure_code"],
                                            alerts=result["alerts"], counts=result["counts"], environ=environ, transport=transport)
        _emit(result)
        if result["status"] == "failed":
            return 1
        return 3 if result["alerts"] or result["stopped"] else 0
    except dl.DirectLocalError as exc:
        _emit({"status": "refused", "code": exc.code})
        return 2
    finally:
        ledger.close()


def _ledger_alert(config: XtConfig, root: Path, clock: Callable[[], datetime], environ: Mapping[str, str], transport: Any, command: str) -> None:
    """A scheduled run whose ledger is refused (not recognised, binding
    mismatch, not initialised) emails ``ledger_refused`` once a day."""

    if command in ("observe", "apply"):
        send_alert(config, root, run_id="", now=clock(), failure_code="ledger_refused", alerts=(), counts={}, environ=environ,
                   transport=transport)


if __name__ == "__main__":
    raise SystemExit(main())
