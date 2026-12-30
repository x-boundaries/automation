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
   receipts (DocKey, ring time, cancelled flag, sign of total, line discount texts;
   with ``sql.remark_column`` set, only the ``XT-INV`` token of the remark).
4. Counts in-store uses per code (design r1 6.2): one completed receipt
   (not cancelled, total above zero) in the code's days, either naming the
   code in its remark, or carrying the traveller's MemberNo and a member-rate
   line on a day the traveller was not ``MEMBER`` (the tool's own history of
   the days it saw the record as ``MEMBER`` and as another type, table
   ``type_spans``). When the membership ends (the record's type is changed,
   nothing else), sales count again (INT-AUT355-007). Each receipt counts
   once. Recounted from the receipts every run, never "add one".
5. Decides per open code: total = online (``asyncUsageCount``) + in-store.
   Total 3 or more: close. Else the limit is 3 - in-store, never above what
   this tool lowered it from and never above 3. No Shopify write at all when
   a till has not synced for ``sync_stale_minutes`` (or its outlet's
   ``outlet_stale_minutes``; of its shop's open minutes when ``outlet_hours``
   gives them), the AutoCount clock is
   more than 10 minutes from the VM's, or a read failed (only an under-count
   is accepted; a code is never closed early).
6. ``apply`` only (switch on, per-run cap, ``STOP`` file): an INTENT row is
   committed before each mutation; an unproven answer stops the run and is
   settled by the next run's read, never by sending again.

Slice S2 "Traveller type and tag" (G0 addendum r2 sections 2-4), after the
code writes and only with its own switches (all off by default):
7. ``ac2_write_enabled``: a traveller with a live code (ACTIVE, under 3 uses,
   not past its end day) whose till record is ``GUEST`` or ``Default`` is
   moved to the traveller type (``xt_member_type``, a setting); when the code
   is no longer live the record moves to ``GUEST`` (owner rule); ``MEMBER`` is
   never a source or a target. A record a staff member gave the traveller
   type is adopted when its MemberNo is the code customer's phone number.
   Each move is one fenced child (``scripts/ac2_xt_till_status_bridge.ps1``,
   profile ``xt_status_p1``) under the shared type-move lock, with an INTENT
   row first and a read-back of every column after (see ``xb_xt_till_moves``).
8. ``create_enabled`` (needs ``ac2_write_enabled``): a traveller with a phone
   and no till record gets one, by the #155 sync's create rules.
9. ``tag_write_enabled``: the configured Shopify customer tag is added while
   a period of the type is open and the code is live, and removed after.
``ac2_write_enabled`` is refused until slice S3 (member core and tags tool
read the type) is merged, and ``create_enabled`` until S4 (#155 link) too:
the two module flags below are removed by those slices.

#355 no-phone slice S2, only with ``code_phone_enabled`` (off by default):
10. The codes read also asks for the code's metafield ``xb_xt.traveller_phone``
    (the traveller's phone from the XT intake sheet, which the n8n workflow
    "XT Trip Discount Codes" stores on the code; read with the Shopify
    phone's normaliser: any member number it gives, Singapore or foreign,
    INT-AUT355-005, so ``+65`` and 8 digits or 8 digits alone both work, and
    ``+44`` and 10 digits gives ``44`` and the 10 digits). A customer with no
    link and no Shopify phone is matched by it on all their codes; the
    Shopify phone always wins. Safe side: two different code phones on one
    customer match nothing (``code_phone_conflict``), and a code phone that
    another customer also holds (on any code, as a Shopify phone or as a
    link) matches nobody (``phone_shared``). Off, the tool sends today's
    query and matches as before.

#508 "Add a missed in-store use", by hand with the owner's OK for that case:
11. ``add-use --code XT-INV... --receipt <DocNo> [--apply]`` adds one till
    receipt the till could not link to the traveller (no member number on
    it) as an in-store use of the code. It reads only (the code, the links
    and the receipt by number, two more pinned ``SELECT`` texts) and refuses
    with a plain reason unless the code is an open XT code, the receipt has
    no member number on it, is completed, above zero, has a member-rate
    line, was rung in the code's days, is not counted already for any code
    and the code has a use left. A receipt number that names several
    receipts (another outlet, or a till counter that started again) is
    taken only when exactly one of them could be in the code's days.
    Added uses count before any member receipt picks one of a traveller's
    codes, so a member receipt never lands on a code an added use filled.
    It writes only its own ledger row (no name or phone), never Shopify or
    AutoCount. Every run then counts it like a matched receipt (recounted,
    so a void drops it); ``remove-use`` takes it back. The ledger stays at
    version 2 (a new table), so the member tools keep reading it.

Never: a ``MEMBER`` move, any other customer field or tag, any metafield
write, raising a limit above 3, reopening a closed code.

Alerts: errors only, one sanitized event (closed codes and whole numbers) to
the n8n workflow "XT Till Status - Error Email", which mails it through
"XB Ops Alert Email" (system ``XT-TILL``), each problem at most once a day.

Privacy: the ledger (private state root on the VM) keeps code IDs and names,
the travellers' MemberNos and the days they were seen as ``MEMBER`` or not,
this tool's writes and counts, and added uses' receipt keys and numbers with
the job tag that added them. Output carries codes, counts, code names and
MemberNos masked to the last 3 characters.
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
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from datetime import time as time_of_day
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, ContextManager, Iterable, Iterator, Mapping

_HERE = Path(__file__).resolve().parent
for _path in (_HERE, _HERE.parent / "scripts"):
    if str(_path) not in sys.path:
        sys.path.append(str(_path))

import autocount_stock_balance_hourly as stock  # noqa: E402
import xb_directlocal as dl  # noqa: E402
import xb_member_pos_exceptions as pos  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_tags as tags  # noqa: E402
import xb_member_type_move as tm  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402
import xb_xt_till_moves as mv  # noqa: E402

CONFIG_SCHEMA = mv.CONFIG_SCHEMA  # one home: the member tools read it too (slice S3)
TOOL = "xb355_xt_till_status"
LEDGER_FILE = "xt_till_status.sqlite3"
LOCK_FILE = "xt_till_status.lock"
ALERT_STATE_FILE = "alert_state.json"
STOP_FILE = "STOP"
SCHEMA_VERSION = 2
LEDGER_VERSIONS = (1, 2)  # 1: slice S1, upgraded in place on open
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
TAG_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,39}\Z")
# Names the tag may never take (case and space variants); the type's rule is
# xb_xt_till_moves.check_type_name.
RESERVED_TAGS = ("member-qualified", "member-bday-month", "member-mg", "x-trekkers")
CLOCK_TOLERANCE = timedelta(minutes=10)
OUTLET_RE = pos.OUTLET_RE
# The remark columns V-XT0 may find on dbo.Pos (the only identifier ever
# inserted into a query text; each gives its own pinned text). V-XT0 (1 Dec
# 2026): the till's remark is dbo.Pos.Remarks (nvarchar 100), with no XT-INV
# text in 120 days, so remark counting stays off (a backup only).
REMARK_COLUMNS = ("Remarks", "Remark", "Remark1", "Remark2", "Remark3", "Remark4", "Note", "Ref", "Description", "Memo")
MEMBER_BATCH = 50

OTHER_TOOL_SCHEMAS = (sync.CONFIG_SCHEMA, tags.CONFIG_SCHEMA, tags.MEMBER_CORE_CONFIG_SCHEMA)

# The two dependencies of slice S2 (G0 addendum r2 section 5) are merged: the
# member tools' slice S3 (each AutoCount move waits for the member core to say
# it knows the type, MEMBER_CORE_FRESH below) and the sign-up sync's slice S4
# (it links a later sign-up to a record this tool created, from this ledger;
# its xt_state_root setting must be live before create_enabled, step S2-L6).
# #355 slice S3: the member core records the traveller type it knows on each
# run (its ledger's traveller_member_type row; it runs every 15 minutes). An
# AutoCount move needs that row to name this tool's type and to be at most
# this old, and to be from the member core's latest observe or apply run (a
# member core rolled back to older code leaves the row behind but records its
# runs; G2 M1); else the move waits (alert member_core_not_ready). Without
# this, a traveller's S$300 order read by a member core that does not know the
# type is settled "not in scope" for good and never upgraded.
MEMBER_CORE_FRESH = timedelta(hours=24)


def member_core_ready(config: "XtConfig", now: datetime,
                      read: Callable[[], tuple[str | None, str | None, str | None]] | None = None) -> bool:
    """#355 slice S3: the member core's ledger names this tool's traveller
    type, in a row written within ``MEMBER_CORE_FRESH`` and no earlier than
    the start of the member core's latest observe or apply run (read only; a
    read failure, a missing value or an unreadable time is "not ready",
    never a guess)."""

    try:
        value, written, run_started = (read or (lambda: tags.read_member_core_traveller_type(config)))()
    except dl.DirectLocalError:
        return False
    at = dl.parse_created_at(written) if isinstance(written, str) else None
    run_at = dl.parse_created_at(run_started) if isinstance(run_started, str) else None
    return (value == config.xt_member_type and at is not None and run_at is not None and at >= run_at
            and -CLOCK_TOLERANCE <= now - at <= MEMBER_CORE_FRESH)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

_CONFIG_REQUIRED = {"schema", "state_root", "autocount_book", "shopify", "member_sync_state_root", "member_core_state_root", "sql",
                    "outlets", "xt_member_type", "xt_member_type_max_length", "shopify_customer_tag"}
_CONFIG_DEFAULTS: dict[str, Any] = {
    # Observe is the default: no Shopify mutation is reachable while this is false.
    "shopify_write_enabled": False,
    # Slice S2 switches (off by default): the AutoCount type moves, the
    # creates (need the moves) and the Shopify customer tag.
    "ac2_write_enabled": False,
    "create_enabled": False,
    "tag_write_enabled": False,
    # #355 no-phone slice S2 (off by default): also match a traveller by the
    # phone stored on the code (metafield xb_xt.traveller_phone).
    "code_phone_enabled": False,
    # Slice S2 AutoCount child (as the removals tool): the shared type-move
    # lock, the AutoCount sign-in from Windows Credential Manager, the write
    # deadline, and the caps (G0 addendum r2 sections 3 and 5).
    "type_move_state_root": None,
    "ac2_credential_target": None,
    "ac2_login_mode": None,
    "ac2_refused_user_ids": [],
    "write_deadline_seconds": 120,
    # Each move starts up to two AutoCount children (a read, then the save); these keep a run well
    # inside the task's 15-minute limit.
    "max_on_per_run": 5,
    "max_off_per_run": 5,
    "max_creates_per_run": 3,
    "max_moves_per_day": 60,
    "surge_stop_count": 30,
    "max_tag_writes_per_run": 20,
    "member_rates": [15],
    "max_code_writes_per_run": 20,
    "code_lookback_days": 460,
    # V-XT0: one outlet was about two hours behind on a shop day.
    "sync_stale_minutes": 240,
    # Shop hours per outlet in Singapore time: only open minutes count towards
    # ``sync_stale_minutes`` (a till syncs only while its shop is open). Either
    # ["HH:MM", "HH:MM"] (every day) or {"mon": ["HH:MM", "HH:MM"], ...} (per
    # weekday; a weekday left out is closed). An outlet left out counts every hour.
    "outlet_hours": {},
    # #355: a longer allowance, in open minutes, for a quiet outlet whose till
    # is often off on an open day with no sales ({"<outlet>": minutes}). Only
    # for an outlet with ``outlet_hours``; others use ``sync_stale_minutes``.
    "outlet_stale_minutes": {},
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
    "write_deadline_seconds": (30, 600),
    "max_on_per_run": (1, 50),
    "max_off_per_run": (1, 50),
    "max_creates_per_run": (1, 20),
    "max_moves_per_day": (1, 200),
    "surge_stop_count": (1, 200),
    "max_tag_writes_per_run": (1, 50),
}
S2_SWITCHES = ("ac2_write_enabled", "create_enabled", "tag_write_enabled")
_SQL_KEYS = {
    "server": None, "odbc_driver": "ODBC Driver 17 for SQL Server", "expected_database": None, "allowed_databases": None,
    "encrypt": False, "trust_server_certificate": False, "auth_mode": "sql_login", "sql_login": None, "credential_target": None,
    "allow_privileged_identity": False, "lock_timeout_ms": 5000, "query_timeout_seconds": 60, "max_attempts": 3,
    "retry_backoff_seconds": 2, "remark_column": None,
}


OutletHours = Mapping[int, tuple[time_of_day, time_of_day]]  # weekday (Monday 0) -> open, close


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
    ac2_write_enabled: bool = False
    create_enabled: bool = False
    tag_write_enabled: bool = False
    type_move_state_root: str | None = None
    ac2_credential_target: str | None = None
    ac2_login_mode: str | None = None
    ac2_refused_user_ids: tuple[str, ...] = ()
    write_deadline_seconds: int = 120
    max_on_per_run: int = 5
    max_off_per_run: int = 5
    max_creates_per_run: int = 3
    max_moves_per_day: int = 60
    surge_stop_count: int = 30
    max_tag_writes_per_run: int = 20
    outlet_hours: Mapping[str, OutletHours] = field(default_factory=dict)
    outlet_stale_minutes: Mapping[str, int] = field(default_factory=dict)
    code_phone_enabled: bool = False

    @property
    def any_write_enabled(self) -> bool:
        return self.shopify_write_enabled or self.ac2_write_enabled or self.tag_write_enabled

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
            "shopify_write_enabled": self.shopify_write_enabled, "s2_switches": {k: getattr(self, k) for k in S2_SWITCHES},
            "code_phone_enabled": self.code_phone_enabled,
            "type_move_lock": self.type_move_state_root is not None,
            "ac2_credential": "credential_manager" if self.ac2_credential_target else "owner_console_environment",
            "ac2_login_mode": self.ac2_login_mode,
            "caps": {key: getattr(self, key) for key in ("max_on_per_run", "max_off_per_run", "max_creates_per_run", "max_moves_per_day",
                                                         "surge_stop_count", "max_tag_writes_per_run")},
            "xt_member_type": self.xt_member_type, "shopify_customer_tag": self.shopify_customer_tag,
            "member_rates": [str(r) for r in self.member_rates], "outlets": len(self.outlets),
            "max_code_writes_per_run": self.max_code_writes_per_run, "code_lookback_days": self.code_lookback_days,
            "sync_stale_minutes": self.sync_stale_minutes, "outlet_hours": len(self.outlet_hours),
            "outlet_stale_minutes": len(self.outlet_stale_minutes), "remark_column": self.sql["remark_column"],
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
    if shopify.token_cache != "none":  # one fresh token per run; nothing is cached on disk
        raise dl.DirectLocalError("xt_config_shopify_token_cache_not_used")
    if not isinstance(merged["shopify_write_enabled"], bool):
        raise dl.DirectLocalError("xt_config_shopify_write_enabled_invalid")
    for key in S2_SWITCHES:
        if not isinstance(merged[key], bool):
            raise dl.DirectLocalError(f"xt_config_{key}_invalid")
    if not isinstance(merged["code_phone_enabled"], bool):
        raise dl.DirectLocalError("xt_config_code_phone_enabled_invalid")
    if merged["create_enabled"] and not merged["ac2_write_enabled"]:
        raise dl.DirectLocalError("xt_config_create_needs_ac2_write")
    ac2 = _parse_ac2(merged, live=book == sync.LIVE_BOOK)
    rates = merged["member_rates"]
    if (not isinstance(rates, list) or not 1 <= len(rates) <= 3
            or any(isinstance(r, bool) or not isinstance(r, (int, float)) or not 0 < r < 100 for r in rates)):
        raise dl.DirectLocalError("xt_config_member_rates_invalid")
    outlets = merged["outlets"]
    if (not isinstance(outlets, list) or not 1 <= len(outlets) <= 10 or len(set(outlets)) != len(outlets)
            or not all(isinstance(o, str) and OUTLET_RE.match(o) for o in outlets)):
        raise dl.DirectLocalError("xt_config_outlets_invalid")
    hours = _parse_outlet_hours(merged["outlet_hours"], outlets)
    allowances = _parse_outlet_stale_minutes(merged["outlet_stale_minutes"], hours)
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
        xt_member_type=mv.check_type_name(merged["xt_member_type"], merged["xt_member_type_max_length"]), shopify_customer_tag=check_tag_name(merged["shopify_customer_tag"]),
        shopify_write_enabled=merged["shopify_write_enabled"], member_rates=tuple(Decimal(str(r)) for r in rates), alert=alert, **numbers,
        **{key: merged[key] for key in S2_SWITCHES}, **ac2, outlet_hours=hours,
        outlet_stale_minutes=allowances, code_phone_enabled=merged["code_phone_enabled"],
    )


_HHMM_RE = re.compile(r"\A([01][0-9]|2[0-3]):([0-5][0-9])\Z")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # date.weekday() order
OUTLET_STALE_BOUNDS = (30, 5040)  # half an hour to 12 whole open days of 7 h


def _parse_window(window: Any) -> tuple[time_of_day, time_of_day]:
    if not isinstance(window, list) or len(window) != 2 or not all(isinstance(t, str) and _HHMM_RE.match(t) for t in window):
        raise dl.DirectLocalError("xt_config_outlet_hours_invalid")
    opens, closes = (time_of_day(int(t[:2]), int(t[3:])) for t in window)
    if not opens < closes:
        raise dl.DirectLocalError("xt_config_outlet_hours_invalid")
    return opens, closes


def _parse_outlet_hours(value: Any, outlets: list[str]) -> dict[str, OutletHours]:
    """``{"<outlet>": ["HH:MM", "HH:MM"]}`` (the same window every day) or
    ``{"<outlet>": {"mon": ["HH:MM", "HH:MM"], ...}}`` (per weekday, ``mon``
    to ``sun``; a weekday left out is closed, at least one day). Each a
    configured outlet, open before close on the same day (no shop is open
    past midnight). Returned as weekday number -> window."""

    if not isinstance(value, dict) or not set(value) <= set(outlets):
        raise dl.DirectLocalError("xt_config_outlet_hours_invalid")
    hours: dict[str, OutletHours] = {}
    for outlet, spec in value.items():
        if isinstance(spec, list):
            window = _parse_window(spec)
            hours[outlet] = dict.fromkeys(range(7), window)
        elif isinstance(spec, dict) and spec and set(spec) <= set(WEEKDAYS):
            hours[outlet] = {WEEKDAYS.index(day): _parse_window(window) for day, window in spec.items()}
        else:
            raise dl.DirectLocalError("xt_config_outlet_hours_invalid")
    return hours


def _parse_outlet_stale_minutes(value: Any, hours: Mapping[str, OutletHours]) -> dict[str, int]:
    """``{"<outlet>": minutes}``: only for an outlet with shop hours (a long
    allowance on clock time would hide a real fault overnight)."""

    if not isinstance(value, dict) or not set(value) <= set(hours):
        raise dl.DirectLocalError("xt_config_outlet_stale_minutes_invalid")
    return {outlet: _require_int(minutes, "xt_config_outlet_stale_minutes_invalid", *OUTLET_STALE_BOUNDS)
            for outlet, minutes in value.items()}


def sync_lag(last: datetime, now: datetime, hours: OutletHours | None, limit: timedelta) -> timedelta:
    """How far a till's last finished sync is behind ``now``. With shop hours
    only the open minutes between the two count, each day in its weekday's
    window (a closed weekday adds none): a till syncs only while its shop is
    open, so a shut shop is no lag (owner choice A, 9 Dec 2026; weekdays #355).
    The sum stops once it is over ``limit``. A sync time ahead of ``now`` is no lag."""

    if hours is None:
        return now - last
    start, end = last.astimezone(SGT), now.astimezone(SGT)
    lag = timedelta(0)
    day = start.date()
    while day <= end.date() and lag <= limit:
        if day.weekday() in hours:
            opens, closes = hours[day.weekday()]
            window = (max(start, datetime.combine(day, opens, SGT)), min(end, datetime.combine(day, closes, SGT)))
            if window[1] > window[0]:
                lag += window[1] - window[0]
        day += timedelta(days=1)
    return lag


def _parse_ac2(merged: Mapping[str, Any], *, live: bool) -> dict[str, Any]:
    """The S2 AutoCount child settings, by the removals tool's rules. On the
    live book with ``ac2_write_enabled``: the shared type-move lock, the live
    Credential Manager target and a login mode are required."""

    writes = live and merged["ac2_write_enabled"]
    move_root = merged["type_move_state_root"]
    if move_root is not None and (not isinstance(move_root, str) or not move_root):
        raise dl.DirectLocalError("xt_config_type_move_state_root_invalid")
    if writes and move_root is None:
        raise dl.DirectLocalError("xt_config_type_move_state_root_required")
    target = merged["ac2_credential_target"]
    if target is not None and (not isinstance(target, str) or not sync.CREDENTIAL_TARGET_RE.fullmatch(target)):
        raise dl.DirectLocalError("xt_config_ac2_credential_target_invalid")
    if writes and target != sync.LIVE_CREDENTIAL_TARGET:
        raise dl.DirectLocalError("xt_config_ac2_credential_target_live_required")
    if not live and target is not None and target.strip().casefold() == sync.LIVE_CREDENTIAL_TARGET.casefold():
        raise dl.DirectLocalError("xt_config_ac2_credential_target_live_only")
    login_mode = merged["ac2_login_mode"]
    if login_mode is not None and login_mode not in sync.AC2_LOGIN_MODES:
        raise dl.DirectLocalError("xt_config_ac2_login_mode_invalid")
    if writes and login_mode is None:
        raise dl.DirectLocalError("xt_config_ac2_login_mode_live_required")
    refused = merged["ac2_refused_user_ids"]
    if not isinstance(refused, list) or len(refused) > 10 or any(not isinstance(u, str) or not sync.AC2_USER_ID_RE.fullmatch(u) for u in refused):
        raise dl.DirectLocalError("xt_config_ac2_refused_user_ids_invalid")
    if login_mode == "owner_shared" and refused:
        raise dl.DirectLocalError("xt_config_ac2_refused_user_ids_owner_shared_refused")
    if writes and login_mode == "dedicated" and not refused:
        raise dl.DirectLocalError("xt_config_ac2_refused_user_ids_live_required")
    return {"type_move_state_root": move_root, "ac2_credential_target": target, "ac2_login_mode": login_mode, "ac2_refused_user_ids": tuple(refused)}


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
    if config.type_move_state_root is not None:
        roots.append(Path(config.type_move_state_root).resolve())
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
# A receipt's day is the day it was rung at the till: Pos.CreatedTime (#355,
# VM read 15 Dec 2026: never NULL, never batched by sync, always inside its
# till session). Pos.DocDate is the day the till's POS counter was opened and
# stays on it while the counter is left open (up to 7 days seen), so it is
# never the day. A receipt with no ring time is still read, by its DocDate, so
# the run can show it (``receipt_time_missing``) instead of missing it silently;
# it never counts. Parameters: start, end, start, end.
RECEIPT_WINDOW = "(p.CreatedTime >= ? AND p.CreatedTime < ?) OR (p.CreatedTime IS NULL AND p.DocDate >= ? AND p.DocDate < ?)"
# One row per discounted line (or one row with Discount NULL). Pos.Total (the
# column V-XT0 counted receipts with) is reduced to its sign inside SQL; no
# amount, item or cashier is read.
RECEIPTS_QUERY = (
    "SELECT p.DocKey, p.CreatedTime, p.Cancelled, CASE WHEN p.Total > 0 THEN 1 ELSE 0 END AS IsPositive, p.MemberNo, d.Discount "
    "FROM dbo.Pos p "
    "LEFT JOIN dbo.PosDtl d ON d.DocKey = p.DocKey AND d.Discount IS NOT NULL AND LTRIM(RTRIM(d.Discount)) <> N'' "
    "WHERE (%s) AND p.MemberNo IN (%s)" % (RECEIPT_WINDOW, _IN_LIST)
)


# #508 "add this use": a receipt added to a code by hand, read by its own key
# every run (a void drops the use), and read once by its receipt number when
# it is added. The same columns as RECEIPTS_QUERY (no amount, item, cashier,
# remark or customer column); MemberNo only to show whether staff put a member
# on the receipt. Never a window: the code's days are checked in Python.
_ADDED_RECEIPT_SELECT = (
    "SELECT p.DocKey, p.CreatedTime, p.Cancelled, CASE WHEN p.Total > 0 THEN 1 ELSE 0 END AS IsPositive, p.MemberNo, d.Discount "
    "FROM dbo.Pos p "
    "LEFT JOIN dbo.PosDtl d ON d.DocKey = p.DocKey AND d.Discount IS NOT NULL AND LTRIM(RTRIM(d.Discount)) <> N'' "
)
ADDED_RECEIPTS_QUERY = _ADDED_RECEIPT_SELECT + "WHERE p.DocKey IN (%s)" % _IN_LIST
# dbo.Pos.DocNo is nvarchar(30) (VM read, 15 Dec 2026). Whether it is unique
# across outlets and over time is not known (runbook step AU-V1): a number
# that names several receipts is taken only when exactly one could be in the
# code's days, else refused (``receipt_ambiguous``), never guessed.
NAMED_RECEIPT_QUERY = _ADDED_RECEIPT_SELECT + "WHERE p.DocNo = ?"


def remark_query(column: str) -> str:
    """Receipts whose remark holds ``XT-INV``: only the 24 characters from
    the code's first letter are read, never the rest of the remark."""

    if column not in REMARK_COLUMNS:
        raise dl.DirectLocalError("xt_config_sql_remark_column_invalid")
    return (
        "SELECT p.DocKey, p.CreatedTime, p.Cancelled, CASE WHEN p.Total > 0 THEN 1 ELSE 0 END AS IsPositive, "
        "SUBSTRING(p.[%s], PATINDEX(N'%%XT-INV[0-9]%%', p.[%s]), 24) AS RemarkCode "
        "FROM dbo.Pos p WHERE (%s) AND PATINDEX(N'%%XT-INV[0-9]%%', p.[%s]) > 0" % (column, column, RECEIPT_WINDOW, column)
    )


def all_query_texts(remark_column: str | None = None) -> dict[str, str]:
    texts = {"identity": IDENTITY_QUERY, "clock": CLOCK_QUERY, "sync": SYNC_QUERY, "members": MEMBERS_QUERY, "receipts": RECEIPTS_QUERY,
             "added_receipts": ADDED_RECEIPTS_QUERY, "named_receipt": NAMED_RECEIPT_QUERY}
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
        return self._dicts(RECEIPTS_QUERY, start, end, start, end, *_padded(batch))

    def read_remarks(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        return self._dicts(remark_query(self.remark_column), start, end, start, end) if self.remark_column else []

    def read_receipts_by_key(self, batch: list[int]) -> list[dict[str, Any]]:
        return self._dicts(ADDED_RECEIPTS_QUERY, *_padded(batch))

    def read_receipt_by_no(self, doc_no: str) -> list[dict[str, Any]]:
        return self._dicts(NAMED_RECEIPT_QUERY, doc_no)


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
              sleep: Callable[[float], None] = time.sleep, doc_keys: Iterable[int] = (), doc_no: str | None = None) -> dict[str, Any]:
    """Identity check first, then clock, sync, members and receipts on one
    connection; bounded retries on a lock timeout only. #508: ``doc_keys``
    (the receipts added by hand) and ``doc_no`` (a receipt being added) are
    read in the same session; with neither, exactly the reads before #508."""

    settings = config.sql_settings
    numbers = list(numbers)
    doc_keys = list(doc_keys)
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
                added = [row for batch in _batches(doc_keys) for row in session.read_receipts_by_key(batch)]
                named = session.read_receipt_by_no(doc_no) if doc_no is not None else []
        except stock.SourceLockTimeout:
            continue
        except stock.SourceReadError:
            raise ReadFailure("sql_read_failed") from None
        return {"clock": clock, "sync": sync_rows, "members": members, "receipts": receipts, "remarks": remarks, "added": added,
                "named": named}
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
      context { __typename ... on DiscountCustomers { customers { id tags defaultPhoneNumber { phoneNumber } } } } } } }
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
# #355 no-phone slice S2: today's query plus the code node's traveller phone
# metafield, sent only with ``code_phone_enabled`` (DiscountCodeNode needs
# read_discounts, which the app has; nothing else is asked for).
CODE_PHONE_NAMESPACE, CODE_PHONE_KEY = "xb_xt", "traveller_phone"
PHONE_MATCHES = ("phone", "code_phone")  # the match kinds that find a record by a phone number
CODES_QUERY_WITH_PHONE = CODES_QUERY.replace(
    "nodes { id codeDiscount {",
    'nodes { id metafield(namespace: "%s", key: "%s") { value } codeDiscount {' % (CODE_PHONE_NAMESPACE, CODE_PHONE_KEY), 1)
READ_QUERIES = frozenset({direct.SESSION_QUERY, CODES_QUERY, CODES_QUERY_WITH_PHONE, mv.CUSTOMER_QUERY})
MUTATIONS = {"limit": (LIMIT_MUTATION, "discountCodeBasicUpdate"), "close": (DEACTIVATE_MUTATION, "discountCodeDeactivate")}
MUTATION_TEXTS = frozenset(text for text, _field in MUTATIONS.values())
TAG_LIST_MAX = 250
CODES_PAGE = 25
DONE, REJECTED, NOT_WRITTEN, UNCERTAIN = "DONE", "REJECTED", "NOT_WRITTEN", "UNCERTAIN"
THROTTLED = tags.THROTTLED
BUDGET_CODES = tags.BUDGET_CODES


def _scope_sets() -> dict[frozenset[str], str]:
    """The app's scopes (owner input I3: read_customers, write_customers,
    read_discounts, write_discounts). shopify.dev does not say whether a
    write scope also lists its read scope, so both forms are pinned.
    ``write_customers`` is needed only by the slice S2 tag writes (label
    ``customer_write``); without it they are refused with ``tag_scope_missing``."""

    sets: dict[frozenset[str], str] = {}
    for customers, label in (({"read_customers"}, "no_customer_write"), ({"read_customers", "write_customers"}, "customer_write"),
                             ({"write_customers"}, "customer_write")):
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
    customer_tags: tuple[str, ...] | None = None  # None: not read (slice S2 reads the customer's tags with the code)
    # #355 no-phone slice S2: the traveller phone stored on the code, in the
    # MemberNo form (None: not read, absent or invalid); ``code_phone_invalid``:
    # a value was there but not in that form (treated as absent, counted).
    code_phone: str | None = None
    code_phone_invalid: bool = False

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


def parse_code_phone(node: Mapping[str, Any]) -> tuple[str | None, bool]:
    """``(member_no, invalid)`` from the code node's ``metafield``, read with
    the same normaliser as the Shopify phone (``phone_member_no``): any
    member number it gives is used, Singapore or foreign (owner decision
    INT-AUT355-005, 18 Dec 2026). ``+65`` and 8 digits, 8 digits alone or
    ``65`` and 8 digits give ``65`` + 8 digits, and the match tries both
    MemberNo forms; a foreign number keeps its country code and has one
    form, as for the Shopify phone. A blank value is absent; a value the
    normaliser refuses is treated as absent and marked invalid, never
    guessed. A bad value never stops the read: it is the sheet's data, not
    Shopify's shape."""

    metafield = node.get("metafield")
    if metafield is None:
        return None, False
    value = metafield.get("value") if isinstance(metafield, dict) else None
    if not isinstance(value, str):
        return None, True
    digits, state = sync.phone_member_no(value)
    if state == "absent":
        return None, False
    if state == "ok" and digits is not None:
        return digits, False
    return None, True


def parse_code(node: Any, *, read_code_phone: bool = False) -> XtCode | None:
    """A ``codeDiscountNodes`` entry. None for a code whose name is not an
    XT name (the search is a candidate list only). A wrong shape of a field
    stops the read; an unexpected but readable discount is ``problem``.
    ``read_code_phone``: also take the traveller phone metafield (only the
    query sent with ``code_phone_enabled`` asks for it)."""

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
        listed = customer.get("tags")
        _shape(isinstance(listed, list) and len(listed) <= TAG_LIST_MAX and all(isinstance(t, str) for t in listed))
        code_phone, code_phone_invalid = parse_code_phone(node) if read_code_phone else (None, False)
        return XtCode(node["id"], title, status, created, ends, limit, online, customer_gid, phone, problem, tuple(listed),
                      code_phone=code_phone, code_phone_invalid=code_phone_invalid)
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
    """Admin GraphQL client of the XT till status app: three pinned reads and,
    only when ``mutations_enabled`` (``apply`` with the switch on), the two
    pinned code mutations, and only when ``tag_mutations_enabled`` the two
    pinned tag mutations (slice S2). A mutation is retried only on a
    throttled answer (not executed), never on a transport failure, timeout
    or 5xx."""

    def __init__(self, *, mutations_enabled: bool, tag_mutations_enabled: bool = False, customer_tag: str | None = None,
                 code_phone_enabled: bool = False, **kwargs: Any):
        super().__init__(**kwargs)
        self.mutations_enabled = bool(mutations_enabled)
        self.code_phone_enabled = code_phone_enabled is True
        self.tag_mutations_enabled = bool(tag_mutations_enabled)
        self.customer_tag = customer_tag
        self._mutation_errors: list[str] = []

    def __repr__(self) -> str:
        return "XtShopifyClient()"

    def _query_allowed(self, query: str) -> bool:
        return (query in READ_QUERIES or (query in MUTATION_TEXTS and self.mutations_enabled)
                or (query in mv.TAG_MUTATION_TEXTS and self.tag_mutations_enabled))

    def _retry_allowed(self, query: str, error: direct.ShopifyDirectError) -> bool:
        if query in MUTATION_TEXTS or query in mv.TAG_MUTATION_TEXTS:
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
        query = CODES_QUERY_WITH_PHONE if self.code_phone_enabled else CODES_QUERY
        for search in CODE_SEARCHES:
            after = None
            for _ in range(max_pages):
                page = self.execute(query, {"first": CODES_PAGE, "after": after, "search": search}).get("codeDiscountNodes")
                _shape(isinstance(page, dict) and isinstance(page.get("nodes"), list) and isinstance(page.get("pageInfo"), dict))
                for node in page["nodes"]:
                    code = parse_code(node, read_code_phone=self.code_phone_enabled)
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

    def customer(self, gid: str) -> mv.Customer | None:
        """Slice S2 create: the code customer's names, email and phone."""

        if not isinstance(gid, str) or not CUSTOMER_GID_RE.fullmatch(gid):
            raise dl.DirectLocalError("xt_tag_customer_invalid")
        try:
            return mv.parse_customer(self.execute(mv.CUSTOMER_QUERY, {"id": gid}), gid)
        except direct.ShopifyDirectError:
            raise
        except dl.DirectLocalError as exc:
            raise direct.ShopifyDirectError(exc.code) from None

    def set_tag(self, op: str, gid: str, tag: str) -> tuple[str, str | None]:
        """One tag mutation with exactly the configured tag: ``(state, code)``,
        as ``write``. DONE only when the answer lists the customer's tags
        with the tag present (add) or absent (remove)."""

        mv.check_tag_write(op, gid, tag, self.customer_tag or "")
        query, payload_field = mv.TAG_MUTATIONS[op]
        if not self._query_allowed(query):
            raise direct.ShopifyDirectError("shopify_query_not_pinned")
        sent_before = self.stats.requests
        self._mutation_errors = []
        try:
            data = self.execute(query, {"id": gid, "tags": [tag]})
        except direct.ShopifyDirectError as exc:
            if self.stats.requests == sent_before:
                return NOT_WRITTEN, exc.code
            if exc.code in BUDGET_CODES and self._mutation_errors and all(code == THROTTLED for code in self._mutation_errors):
                return NOT_WRITTEN, "shopify_retry_budget_exhausted"
            return UNCERTAIN, exc.code
        payload = data.get(payload_field)
        if set(data) != {payload_field} or not isinstance(payload, dict) or not isinstance(payload.get("userErrors"), list):
            return UNCERTAIN, "tag_response_unproven"
        if payload["userErrors"]:
            return REJECTED, "shopify_user_error"
        node = payload.get("node")
        listed = node.get("tags") if isinstance(node, dict) else None
        if not isinstance(node, dict) or node.get("id") != gid or not isinstance(listed, list):
            return UNCERTAIN, "tag_response_unproven"
        if (tag in listed) != (op == "add"):
            return UNCERTAIN, "tag_response_unproven"
        return DONE, None


class XtTokenProvider(direct.ClientCredentialsTokenProvider):
    """The #155 client-credentials grant, for this app's scope sets. No
    token cache: one fresh token per hourly run, kept in memory only."""

    def __repr__(self) -> str:
        return "XtTokenProvider()"

    def token(self) -> str:
        now = self._clock()
        if self._token is not None and self._expires_at is not None and now < self._expires_at - timedelta(seconds=direct.TOKEN_REFRESH_MARGIN_SECONDS):
            return self._token
        self._token = self._expires_at = None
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
        return token


def token_provider(connection: sync.ShopifyConnection, environ: Mapping[str, str], transport: Any, clock: Callable[[], datetime]) -> Any:
    if connection.auth_method == "admin_api_access_token":
        return direct.StaticTokenProvider(environ.get(connection.auth_env["token_env"]))
    return XtTokenProvider(
        connection.shop_domain, environ.get(connection.auth_env["client_id_env"]), environ.get(connection.auth_env["client_secret_env"]),
        transport=transport, clock=clock, timeout=connection.http_timeout_seconds,
    )


# --------------------------------------------------------------------------
# Counting (pure): design r1 6.2 and 6.3
# --------------------------------------------------------------------------

KIND_MEMBER = "member"
KIND_OTHER = "other"


def type_kind(member_type: str | None, xt_type: str | None) -> str | None:
    """What a record's type says about the membership: ``member``; ``other``
    (``GUEST``, ``Default`` or the traveller type: not a membership); None, a
    type this tool does not know, which says nothing."""

    if member_type == MEMBER:
        return KIND_MEMBER
    if member_type in NON_MEMBER_TYPES or (member_type is not None and member_type == xt_type):
        return KIND_OTHER
    return None


@dataclass(frozen=True)
class TypeSpan:
    """One stretch of runs that saw a code's record as one kind: the first
    and the last Singapore day of those sightings (``type_spans`` row)."""

    kind: str  # KIND_MEMBER, KIND_OTHER
    member_no: str
    first_day: date
    last_day: date


@dataclass(frozen=True)
class MemberDays:
    """The days a code's traveller counts as ``MEMBER``: ``(start, end)``
    pairs, ``end`` being the first day that is not one. ``start`` None: from
    the code's first day; ``end`` None: still a member."""

    ranges: tuple[tuple[date | None, date | None], ...] = ()

    def covers(self, day: date) -> bool:
        return any((start is None or start <= day) and (end is None or day < end) for start, end in self.ranges)


def see_type(spans: tuple[TypeSpan, ...], member_no: str, kind: str | None, today: date) -> tuple[TypeSpan, ...]:
    """The history after a run on ``today`` saw the record as ``kind``. Only
    the newest span's last day ever moves, and only later; else a span is
    added. An unknown type (None) changes nothing, and another record that is
    not a ``MEMBER`` never ends a membership."""

    if kind is None:
        return spans
    if spans:
        last = spans[-1]
        same_record = sync.member_no_key(last.member_no) == sync.member_no_key(member_no)
        if last.kind == kind and same_record:
            return spans[:-1] + (replace(last, last_day=max(last.last_day, today)),)
        if last.kind == KIND_MEMBER and kind == KIND_OTHER and not same_record:
            return spans
    return spans + (TypeSpan(kind, member_no, today, today),)


def member_days(spans: tuple[TypeSpan, ...]) -> MemberDays:
    """The member days a history gives. A day nobody saw next to a member
    span is a member day (only an under-count is accepted): a membership
    starts the day after the record was last seen as another type, and ends
    on the first day it was seen as another type, never on a day it was also
    seen as ``MEMBER``."""

    ranges: list[tuple[date | None, date | None]] = []
    for index, span in enumerate(spans):
        if span.kind != KIND_MEMBER:
            continue
        start = min(span.first_day, spans[index - 1].last_day + timedelta(days=1)) if index else None
        end = None
        if index + 1 < len(spans):
            after = spans[index + 1]
            end = after.first_day if after.kind == KIND_MEMBER else max(after.first_day, span.last_day + timedelta(days=1))
        ranges.append((start, end))
    return MemberDays(tuple(ranges))


@dataclass(frozen=True)
class Traveller:
    """A code's AutoCount record as matched: ``member_no`` (None when no
    record), its type today and the days it counts as ``MEMBER`` (receipts
    rung on them are member-rate sales, never uses)."""

    member_no: str | None
    member_type: str | None
    member_days: MemberDays
    status: str  # matched, member, xt_type, no_till_record, no_phone, memberno_conflict, link_conflict, type_other, phone_shared, code_phone_conflict, pair_taken_apart

    def __repr__(self) -> str:
        return "Traveller()"


def ring_day(value: Any) -> date | None:
    """The Singapore day a receipt was rung at the till (``Pos.CreatedTime``;
    AutoCount gives it in Singapore time, without a zone). None: no ring time."""

    if not isinstance(value, datetime):
        return None
    return value.astimezone(SGT).date() if value.tzinfo else value.date()


def group_receipts(rows: Iterable[Mapping[str, Any]], remarks: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Receipt rows (one per discount line) and remark rows -> one dict per
    DocKey with its ring day (None when the till gave no ring time: never a
    use), discount texts and the remark code token, if any."""

    receipts: dict[Any, dict[str, Any]] = {}
    for row in rows:
        receipt = receipts.setdefault(row["DocKey"], {"doc_key": row["DocKey"], "day": ring_day(row.get("CreatedTime")),
                                                      "cancelled": row.get("Cancelled"),
                                                      "positive": row.get("IsPositive"), "member_no": row.get("MemberNo"),
                                                      "discounts": [], "remark_code": None})
        if row.get("Discount") is not None:
            receipt["discounts"].append(row["Discount"])
    for row in remarks:
        receipt = receipts.setdefault(row["DocKey"], {"doc_key": row["DocKey"], "day": ring_day(row.get("CreatedTime")),
                                                      "cancelled": row.get("Cancelled"),
                                                      "positive": row.get("IsPositive"), "member_no": None, "discounts": [], "remark_code": None})
        match = REMARK_TOKEN_RE.search(str(row.get("RemarkCode") or ""))
        receipt["remark_code"] = match.group(0).upper() if match else None
    return sorted(receipts.values(), key=lambda r: (r["day"] or date.min, str(r["doc_key"])))


def in_code_days(code: XtCode, day: date | None) -> bool:
    """A ring day from the code's first day to its end day (both included)."""

    return day is not None and code.created_day is not None and code.created_day <= day and (code.ends_day is None or day <= code.ends_day)


def receipt_completed(receipt: Mapping[str, Any]) -> bool:
    """Completed (``Cancelled`` 'F') with a total above zero: a voided, a
    return or a zero receipt is never a use (and never gives one back)."""

    return str(receipt["cancelled"] or "").strip() == "F" and receipt["positive"] == 1


def remark_named(receipt: Mapping[str, Any], by_name: Mapping[str, XtCode]) -> XtCode | None:
    """The code a completed receipt names in its remark, when it was rung
    in that code's days; else None."""

    named = by_name.get(receipt["remark_code"]) if receipt["remark_code"] else None
    return named if named is not None and receipt_completed(receipt) and in_code_days(named, receipt["day"]) else None


def count_uses(codes: list[XtCode], travellers: Mapping[str, Traveller], receipts: list[dict[str, Any]],
               member_rates: Iterable[Decimal], xt_type: str | None = None, attribution: dict[Any, str] | None = None,
               added: Mapping[Any, str] | None = None) -> dict[str, int]:
    """In-store uses per code GID. A receipt counts once, for at most one
    code: the code named in its remark; else a use added by hand (#508,
    ``added``: DocKey -> code GID, each one already passed
    ``added_use_problem`` and is named in no remark); else, by the
    traveller's MemberNo with a member-rate line on a day that is not one of
    the code's member days, the code of that traveller that ends first and
    still has uses left (else the first that ends). Only completed receipts
    (``Cancelled`` 'F', total above zero) in the code's days count. A record
    of the traveller type (``xt_type``, slice S2) is not ``MEMBER``. ``attribution`` (#508), when
    given, gets each counted receipt's DocKey -> the code GID it counted for.

    Uses fixed to a code (a remark, an added use) count first; only then do
    the member receipts pick a code. So a member receipt never takes a use
    a fixed one needs, and one traveller's second code is lowered instead of
    the first going over 3 (PR 511 G2 L3)."""

    rates = set(member_rates)
    uses = {code.gid: 0 for code in codes}
    counted = attribution if attribution is not None else {}
    by_name = {code.name: code for code in codes}
    by_member: dict[str, list[XtCode]] = {}
    for code in codes:
        person = travellers.get(code.gid)
        if person is not None and person.member_no is not None:
            by_member.setdefault(sync.member_no_key(person.member_no), []).append(code)

    for receipt in receipts:
        named = remark_named(receipt, by_name)
        if named is not None:
            uses[named.gid] += 1
            counted[receipt["doc_key"]] = named.gid
    for doc_key, gid in (added or {}).items():
        if gid in uses and doc_key not in counted:
            uses[gid] += 1
            counted[doc_key] = gid

    for receipt in receipts:
        if receipt["doc_key"] in counted or not receipt_completed(receipt):
            continue
        day = receipt["day"]
        if not receipt["member_no"] or not any(pos.rate_of(text, rates) is not None for text in receipt["discounts"]):
            continue
        candidates = []
        for code in by_member.get(sync.member_no_key(str(receipt["member_no"])), []):
            person = travellers[code.gid]
            if type_kind(person.member_type, xt_type) is None:
                continue  # a type this tool does not know: never counted
            if day is not None and person.member_days.covers(day):
                continue  # member rate, not an XT use
            if in_code_days(code, day):
                candidates.append(code)
        if not candidates:
            continue
        candidates.sort(key=lambda c: (c.ends_day or date.max, c.name))
        open_codes = [c for c in candidates if c.online + uses[c.gid] < USES_PER_CODE]
        chosen = (open_codes or candidates)[0]
        uses[chosen.gid] += 1
        counted[receipt["doc_key"]] = chosen.gid
    return uses


# #508: what ``add-use`` checks, shown by its dry run in this order.
ADD_USE_CHECKS = ("code_open", "receipt_found", "no_member_no", "receipt_completed", "receipt_above_zero", "member_rate_line",
                  "in_code_days", "traveller_not_member", "not_counted", "uses_left")
# The receipt number as staff see it (dbo.Pos.DocNo, nvarchar 30). Sent only
# as a SQL parameter; the pattern keeps a typo or pasted text out.
RECEIPT_NO_RE = re.compile(r"\A[0-9A-Za-z][0-9A-Za-z/_.-]{0,29}\Z")
# The job tag of who ran it (for example the Controller job id): lower case,
# digits and hyphens, never a person's name or a phone.
USE_BY_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{1,39}\Z")


def _use_arguments(code_name: Any, receipt: Any, by: Any) -> tuple[str, str, str]:
    """``add-use`` / ``remove-use`` arguments: an XT code name (any case),
    a receipt number and a job tag, all required; else ``xt_arguments_invalid``."""

    if not all(isinstance(value, str) for value in (code_name, receipt, by)):
        raise dl.DirectLocalError("xt_arguments_invalid")
    name, doc_no = code_name.strip().upper(), receipt.strip()
    if not CODE_RE.fullmatch(name) or not RECEIPT_NO_RE.fullmatch(doc_no) or not USE_BY_RE.fullmatch(by):
        raise dl.DirectLocalError("xt_arguments_invalid")
    return name, doc_no, by


def _with_added_rows(snapshot: Mapping[str, Any], extra: Iterable[Mapping[str, Any]] = ()) -> list[Mapping[str, Any]]:
    """The member receipts' rows plus the #508 rows (added uses, a receipt
    being added) of receipts not already among them: one receipt, one set of
    rows. A receipt with the traveller's member number is already there."""

    rows = list(snapshot["receipts"])
    for source in (snapshot.get("added") or [], extra):
        seen = {row["DocKey"] for row in rows}  # taken per source, so every line of a new receipt is kept
        rows.extend(row for row in source if row["DocKey"] not in seen)
    return rows


def added_use_problem(code: XtCode, person: Traveller | None, receipt: Mapping[str, Any] | None, member_rates: Iterable[Decimal],
                      xt_type: str | None) -> str | None:
    """#508: why a receipt added by hand to ``code`` is not a use (None: it
    is). The checks of a matched receipt (design r1 6.2): completed
    (``Cancelled`` 'F'), total above zero, a member-rate line, rung in the
    code's days, and, when the code's traveller is matched to a till record,
    not a ``MEMBER`` that day (the member rate) and not a type this tool does
    not know. Plus no member number on the receipt: a receipt with one is
    counted by its number or not at all, and a mistyped receipt number most
    likely names a member's sale. ``add-use`` refuses with this reason; every
    run leaves the use uncounted with it (a later void drops the use)."""

    if receipt is None:
        return "receipt_not_found"
    if str(receipt["member_no"] or "").strip():
        return "receipt_has_member_no"
    day = receipt["day"]
    if day is None:
        return "receipt_time_missing"
    if str(receipt["cancelled"] or "").strip() != "F":
        return "receipt_cancelled"
    if receipt["positive"] != 1:
        return "receipt_not_above_zero"
    rates = set(member_rates)
    if not any(pos.rate_of(text, rates) is not None for text in receipt["discounts"]):
        return "receipt_no_member_rate_line"
    if not in_code_days(code, day):
        return "receipt_outside_code_days"
    if person is not None and person.member_no is not None:
        if type_kind(person.member_type, xt_type) is None:
            return "traveller_type_other"
        if person.member_days.covers(day):
            return "traveller_member"
    return None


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

# Slice S2 (ledger v2): added in place to a v1 ledger, in one transaction.
# MEMBER is refused as a source or a target by CHECKs (r2 section 2); each
# move kind's shape is bound; a period is one stretch of the traveller type
# on one record (at most one open per MemberNo).
LEDGER_SCHEMA_S2 = """
CREATE TABLE periods(
  period_id TEXT PRIMARY KEY CHECK (period_id GLOB 'xp-[0-9a-f]*' AND length(period_id) = 35),
  member_no TEXT NOT NULL CHECK (length(member_no) BETWEEN 1 AND 40),
  xt_type TEXT NOT NULL CHECK (upper(trim(xt_type)) NOT IN ('MEMBER', 'GUEST', 'DEFAULT') AND length(xt_type) BETWEEN 1 AND 20),
  origin TEXT NOT NULL CHECK (origin IN ('moved', 'created', 'adopted')),
  original_type TEXT NOT NULL CHECK (original_type IN ('GUEST', 'Default')),
  customer_gid TEXT NOT NULL CHECK (customer_gid GLOB 'gid://shopify/Customer/[1-9]*'),
  code_gid TEXT NOT NULL CHECK (code_gid GLOB 'gid://shopify/DiscountCodeNode/[1-9]*'),
  opened_move_id TEXT, opened_at TEXT NOT NULL,
  closed_at TEXT, close_reason TEXT CHECK (close_reason IS NULL OR close_reason IN ('moved_off', 'became_member', 'staff_changed', 'undone')),
  closed_move_id TEXT,
  CHECK ((closed_at IS NULL) = (close_reason IS NULL)),
  CHECK ((origin = 'adopted') = (opened_move_id IS NULL)));
CREATE UNIQUE INDEX periods_one_open ON periods(member_no) WHERE closed_at IS NULL;
CREATE TABLE type_moves(
  move_id TEXT PRIMARY KEY CHECK (move_id GLOB 'xm-[0-9a-f]*' AND length(move_id) = 35), run_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('on', 'off', 'create')),
  reason TEXT NOT NULL CHECK (reason IN ('trip', 'trip_end', 'undo')),
  member_no TEXT NOT NULL CHECK (length(member_no) BETWEEN 1 AND 40), alt_member_no TEXT,
  from_type TEXT, to_type TEXT NOT NULL, xt_type TEXT NOT NULL,
  expected_last_modified_local TEXT, period_id TEXT, customer_gid TEXT NOT NULL CHECK (customer_gid GLOB 'gid://shopify/Customer/[1-9]*'),
  code_gid TEXT CHECK (code_gid IS NULL OR code_gid GLOB 'gid://shopify/DiscountCodeNode/[1-9]*'),
  register_date TEXT, salt TEXT NOT NULL CHECK (length(salt) = 32), day_local TEXT NOT NULL, deadline_at TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('INTENT', 'DONE', 'SKIPPED', 'NOT_WRITTEN', 'UNCERTAIN', 'HELD')),
  code TEXT, post_last_modified_local TEXT, child_pid INTEGER, child_created TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  CHECK (upper(trim(coalesce(from_type, ''))) <> 'MEMBER' AND upper(trim(to_type)) <> 'MEMBER'),
  CHECK (upper(trim(xt_type)) NOT IN ('MEMBER', 'GUEST', 'DEFAULT')),
  CHECK ((kind = 'on' AND reason = 'trip' AND from_type IN ('GUEST', 'Default') AND to_type = xt_type
          AND expected_last_modified_local IS NOT NULL AND period_id IS NULL AND alt_member_no IS NULL AND register_date IS NULL)
      OR (kind = 'off' AND reason IN ('trip_end', 'undo') AND from_type = xt_type AND to_type IN ('GUEST', 'Default')
          AND period_id IS NOT NULL AND expected_last_modified_local IS NULL AND alt_member_no IS NULL AND register_date IS NULL)
      OR (kind = 'create' AND reason = 'trip' AND from_type IS NULL AND to_type = xt_type AND period_id IS NULL
          AND expected_last_modified_local IS NULL AND register_date IS NOT NULL)));
CREATE TABLE move_releases(
  move_id TEXT PRIMARY KEY, finding TEXT NOT NULL CHECK (finding IN ('as_intended', 'not_as_intended')),
  member_read_digest TEXT NOT NULL, run_id TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE tag_writes(
  write_id TEXT PRIMARY KEY CHECK (write_id GLOB 'xg-[0-9a-f]*' AND length(write_id) = 35), run_id TEXT NOT NULL,
  customer_gid TEXT NOT NULL CHECK (customer_gid GLOB 'gid://shopify/Customer/[1-9]*'),
  op TEXT NOT NULL CHECK (op IN ('add', 'remove')), tag TEXT NOT NULL, period_id TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('INTENT', 'DONE', 'REJECTED', 'NOT_WRITTEN', 'UNCERTAIN')),
  code TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TRIGGER periods_no_delete BEFORE DELETE ON periods BEGIN SELECT RAISE(ABORT, 'period_immutable'); END;
CREATE TRIGGER periods_binding_immutable BEFORE UPDATE OF period_id, member_no, xt_type, origin, original_type, customer_gid, code_gid,
  opened_move_id, opened_at ON periods BEGIN SELECT RAISE(ABORT, 'period_immutable'); END;
CREATE TRIGGER periods_closed_stay BEFORE UPDATE ON periods WHEN OLD.closed_at IS NOT NULL BEGIN SELECT RAISE(ABORT, 'period_closed'); END;
CREATE TRIGGER type_moves_no_delete BEFORE DELETE ON type_moves BEGIN SELECT RAISE(ABORT, 'type_move_immutable'); END;
CREATE TRIGGER type_moves_new_is_intent BEFORE INSERT ON type_moves
  WHEN NEW.state <> 'INTENT' BEGIN SELECT RAISE(ABORT, 'type_move_must_start_intent'); END;
CREATE TRIGGER type_moves_binding_immutable BEFORE UPDATE OF move_id, run_id, kind, reason, member_no, alt_member_no, from_type, to_type,
  xt_type, expected_last_modified_local, period_id, customer_gid, code_gid, register_date, salt, day_local, deadline_at, created_at ON type_moves
  BEGIN SELECT RAISE(ABORT, 'type_move_immutable'); END;
CREATE TRIGGER type_moves_settled_stay BEFORE UPDATE ON type_moves
  WHEN OLD.state IN ('DONE', 'SKIPPED', 'NOT_WRITTEN', 'HELD') BEGIN SELECT RAISE(ABORT, 'type_move_settled'); END;
CREATE TRIGGER type_moves_transition BEFORE UPDATE OF state ON type_moves
  WHEN NOT ((OLD.state = 'INTENT' AND NEW.state IN ('DONE', 'SKIPPED', 'NOT_WRITTEN', 'UNCERTAIN', 'HELD'))
         OR (OLD.state = 'UNCERTAIN' AND NEW.state IN ('DONE', 'NOT_WRITTEN', 'HELD')))
  BEGIN SELECT RAISE(ABORT, 'type_move_transition_invalid'); END;
CREATE TRIGGER move_releases_held_only BEFORE INSERT ON move_releases
  WHEN NOT EXISTS (SELECT 1 FROM type_moves m WHERE m.move_id = NEW.move_id AND m.state = 'HELD')
  BEGIN SELECT RAISE(ABORT, 'release_not_held'); END;
CREATE TRIGGER move_releases_immutable BEFORE UPDATE ON move_releases BEGIN SELECT RAISE(ABORT, 'release_immutable'); END;
CREATE TRIGGER move_releases_no_delete BEFORE DELETE ON move_releases BEGIN SELECT RAISE(ABORT, 'release_immutable'); END;
CREATE TRIGGER tag_writes_no_delete BEFORE DELETE ON tag_writes BEGIN SELECT RAISE(ABORT, 'tag_write_immutable'); END;
CREATE TRIGGER tag_writes_new_is_intent BEFORE INSERT ON tag_writes
  WHEN NEW.state <> 'INTENT' BEGIN SELECT RAISE(ABORT, 'tag_write_must_start_intent'); END;
CREATE TRIGGER tag_writes_binding_immutable BEFORE UPDATE OF write_id, run_id, customer_gid, op, tag, period_id, created_at ON tag_writes
  BEGIN SELECT RAISE(ABORT, 'tag_write_immutable'); END;
CREATE TRIGGER tag_writes_settled_stay BEFORE UPDATE ON tag_writes
  WHEN OLD.state IN ('DONE', 'REJECTED', 'NOT_WRITTEN') BEGIN SELECT RAISE(ABORT, 'tag_write_settled'); END;
CREATE TRIGGER tag_writes_transition BEFORE UPDATE OF state ON tag_writes
  WHEN NOT ((OLD.state = 'INTENT' AND NEW.state IN ('DONE', 'REJECTED', 'NOT_WRITTEN', 'UNCERTAIN'))
         OR (OLD.state = 'UNCERTAIN' AND NEW.state IN ('DONE', 'NOT_WRITTEN')))
  BEGIN SELECT RAISE(ABORT, 'tag_write_transition_invalid'); END;
"""
# #508 "add this use": a till receipt added to a code by hand (owner's OK per
# case). Added in place to a version 2 ledger with no version change: the
# member sign-up sync reads this ledger and accepts only version 2
# (xb_member_sync.XT_LEDGER_VERSION), and older XT code accepts a version 2
# ledger with this extra table (it then counts no added use: the safe side).
# No name or phone: the code, the receipt's key and number, the job tag.
# At most one active use per receipt; a removed use stays removed (adding it
# again is a new row).
LEDGER_SCHEMA_ADDED = """
CREATE TABLE added_uses(
  use_id TEXT PRIMARY KEY CHECK (use_id GLOB 'xa-[0-9a-f]*' AND length(use_id) = 35),
  code_gid TEXT NOT NULL CHECK (code_gid GLOB 'gid://shopify/DiscountCodeNode/[1-9]*'),
  code_name TEXT NOT NULL CHECK (code_name GLOB 'XT-INV[0-9]*'),
  doc_key INTEGER NOT NULL CHECK (typeof(doc_key) = 'integer' AND doc_key > 0),
  doc_no TEXT NOT NULL CHECK (length(doc_no) BETWEEN 1 AND 30),
  added_by TEXT NOT NULL CHECK (length(added_by) BETWEEN 2 AND 40), added_run_id TEXT NOT NULL, added_at TEXT NOT NULL,
  removed_by TEXT, removed_run_id TEXT, removed_at TEXT,
  CHECK ((removed_at IS NULL) = (removed_run_id IS NULL) AND (removed_at IS NULL) = (removed_by IS NULL)),
  CHECK (removed_by IS NULL OR length(removed_by) BETWEEN 2 AND 40));
CREATE UNIQUE INDEX added_uses_one_active ON added_uses(doc_key) WHERE removed_at IS NULL;
CREATE TRIGGER added_uses_new_is_active BEFORE INSERT ON added_uses
  WHEN NEW.removed_at IS NOT NULL OR NEW.removed_by IS NOT NULL OR NEW.removed_run_id IS NOT NULL
  BEGIN SELECT RAISE(ABORT, 'added_use_must_start_active'); END;
CREATE TRIGGER added_uses_no_delete BEFORE DELETE ON added_uses BEGIN SELECT RAISE(ABORT, 'added_use_immutable'); END;
CREATE TRIGGER added_uses_binding_immutable BEFORE UPDATE OF use_id, code_gid, code_name, doc_key, doc_no, added_by, added_run_id, added_at
  ON added_uses BEGIN SELECT RAISE(ABORT, 'added_use_immutable'); END;
CREATE TRIGGER added_uses_removed_stay BEFORE UPDATE ON added_uses
  WHEN OLD.removed_at IS NOT NULL BEGIN SELECT RAISE(ABORT, 'added_use_removed'); END;
"""
ADDED_USES_TABLE = "added_uses"
# #355 row 21 (INT-AUT355-007): per code, the days runs saw the traveller's
# record as MEMBER or as another type. Added in place with no version change,
# for the same readers as ``added_uses``; older code ignores it and goes on
# with ``travellers.member_since``, which is still written. It only grows: the
# newest row's last day may move later, nothing else changes.
LEDGER_SCHEMA_SPANS = """
CREATE TABLE type_spans(
  span_id INTEGER PRIMARY KEY,
  code_gid TEXT NOT NULL CHECK (code_gid GLOB 'gid://shopify/DiscountCodeNode/[1-9]*'),
  member_no TEXT NOT NULL CHECK (length(member_no) > 0),
  kind TEXT NOT NULL CHECK (kind IN ('member', 'other')),
  first_day TEXT NOT NULL CHECK (first_day GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  last_day TEXT NOT NULL CHECK (last_day GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  CHECK (first_day <= last_day));
CREATE INDEX type_spans_code ON type_spans(code_gid, span_id);
CREATE TRIGGER type_spans_no_delete BEFORE DELETE ON type_spans BEGIN SELECT RAISE(ABORT, 'type_span_immutable'); END;
CREATE TRIGGER type_spans_binding_immutable BEFORE UPDATE OF span_id, code_gid, member_no, kind, first_day ON type_spans
  BEGIN SELECT RAISE(ABORT, 'type_span_immutable'); END;
CREATE TRIGGER type_spans_only_the_newest_grows BEFORE UPDATE OF last_day ON type_spans
  WHEN NEW.last_day <= OLD.last_day OR EXISTS (SELECT 1 FROM type_spans WHERE code_gid = OLD.code_gid AND span_id > OLD.span_id)
  BEGIN SELECT RAISE(ABORT, 'type_span_immutable'); END;
"""
TYPE_SPANS_TABLE = "type_spans"
MOVE_OPEN_STATES = ("INTENT", "UNCERTAIN")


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
            s2_tables = {"periods", "type_moves", "move_releases", "tag_writes"}
            if not (version == 0 and not tables) and (version not in LEDGER_VERSIONS or "code_writes" not in tables
                                                      or (version == 1 and tables & (s2_tables | {ADDED_USES_TABLE, TYPE_SPANS_TABLE}))
                                                      or (version == 2 and not s2_tables <= tables)):
                raise dl.DirectLocalError("xt_ledger_not_recognised")
            for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON", "trusted_schema=OFF", "recursive_triggers=ON"):
                self.conn.execute(f"PRAGMA {pragma}")
            if version < SCHEMA_VERSION:
                # A new ledger, or a slice S1 ledger: the S2 tables, #508's
                # added uses and the type history are added in the same
                # transaction as the version (all or nothing).
                with self.tx() as conn:
                    for statement in dl._split_sql(LEDGER_SCHEMA) if version == 0 else []:
                        conn.execute(statement)
                    for schema in (LEDGER_SCHEMA_S2, LEDGER_SCHEMA_ADDED, LEDGER_SCHEMA_SPANS):
                        for statement in dl._split_sql(schema):
                            conn.execute(statement)
                    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            else:
                # A version 2 ledger made before the added uses (#508) or the
                # type history gets the table in place, each in one
                # transaction, with no version change.
                for table, schema in ((ADDED_USES_TABLE, LEDGER_SCHEMA_ADDED), (TYPE_SPANS_TABLE, LEDGER_SCHEMA_SPANS)):
                    if table not in tables:
                        with self.tx() as conn:
                            for statement in dl._split_sql(schema):
                                conn.execute(statement)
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

    def capped_before(self, run_id: str) -> tuple[int, int]:
        """INT-AUT355-004: the ``moves_capped`` counts of the two latest
        finished ``apply`` runs before ``run_id`` that did not fail and
        reached the moves, latest first (0 when there are fewer than two).
        A run that reached the moves records the count, 0 included; a run
        that held them (stale till, member core not ready, an open or held
        move, a surge) records none and is skipped, so it neither resets nor
        advances the streak. Read from the runs table the tool already keeps:
        no new file."""

        found: list[int] = []
        rows = self.conn.execute("SELECT summary FROM runs WHERE command = 'apply' AND summary IS NOT NULL AND run_id <> ? "
                                 "ORDER BY rowid DESC", (run_id,))
        for (text,) in rows:
            try:
                summary = json.loads(text)
            except ValueError:
                continue
            if not isinstance(summary, dict) or summary.get("status") != "ok":
                continue
            counts = summary.get("counts")
            if not isinstance(counts, dict) or "moves_capped" not in counts:
                continue  # held its moves (or failed before them): not a run before
            found.append(_count(counts["moves_capped"]))
            if len(found) == 2:
                break
        latest, earlier = (found + [0, 0])[:2]
        return latest, earlier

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

    def type_spans(self, code_gid: str) -> tuple[TypeSpan, ...]:
        return tuple(TypeSpan(row["kind"], row["member_no"], date.fromisoformat(row["first_day"]), date.fromisoformat(row["last_day"]))
                     for row in self.conn.execute("SELECT * FROM type_spans WHERE code_gid = ? ORDER BY span_id", (code_gid,)))

    @staticmethod
    def _with_older_record(spans: tuple[TypeSpan, ...], row: sqlite3.Row | None, member_no: str, xt_type: str | None,
                           today: date) -> tuple[TypeSpan, ...]:
        """The history plus what only code from before ``type_spans`` recorded
        in ``travellers`` (an update, or a rollback and back). That code kept
        no day the record was last seen, so its last known kind holds up to
        ``today``: the first run counts each code as that code did."""

        if row is None or any(span.kind == KIND_MEMBER for span in spans):
            return spans
        member_no = row["member_no"] or member_no
        first_seen = dl.parse_ts(row["first_seen_at"]).astimezone(SGT).date()
        if row["member_since"] is None:
            if not spans and type_kind(row["first_type"], xt_type) == KIND_OTHER:
                spans = see_type(see_type(spans, member_no, KIND_OTHER, first_seen), member_no, KIND_OTHER, today)
            return spans
        since = date.fromisoformat(row["member_since"])
        if row["first_type"] != MEMBER:
            for day in (since,) if spans else (first_seen, since):
                spans = see_type(spans, member_no, KIND_OTHER, day)
        return see_type(see_type(spans, member_no, KIND_MEMBER, since), member_no, KIND_MEMBER, today)

    def _save_spans(self, conn: sqlite3.Connection, code_gid: str, before: tuple[TypeSpan, ...], after: tuple[TypeSpan, ...]) -> None:
        """Writes what ``see_type`` changed: the newest row's last day, new rows."""

        if before and after[len(before) - 1] != before[-1]:
            conn.execute("UPDATE type_spans SET last_day = ? WHERE span_id = (SELECT MAX(span_id) FROM type_spans WHERE code_gid = ?)",
                         (after[len(before) - 1].last_day.isoformat(), code_gid))
        conn.executemany("INSERT INTO type_spans(code_gid, member_no, kind, first_day, last_day) VALUES (?, ?, ?, ?, ?)",
                         [(code_gid, span.member_no, span.kind, span.first_day.isoformat(), span.last_day.isoformat())
                          for span in after[len(before):]])

    def traveller(self, code_gid: str, member_no: str, member_type: str, today: date, created_day: date | None, *,
                  xt_type: str | None, record: bool = True) -> tuple[MemberDays, bool]:
        """Records what this run saw of the code's traveller. Returns the
        code's member days and whether this run saw a membership end.
        ``member_since`` (the first day seen as ``MEMBER``, set once) is only
        for older code after a rollback. ``record`` false (#508 ``add-use``
        checks): the same answer, nothing written."""

        with self.tx() if record else nullcontext(self.conn) as conn:
            row = conn.execute("SELECT * FROM travellers WHERE code_gid = ?", (code_gid,)).fetchone()
            stored = self.type_spans(code_gid)
            known = self._with_older_record(stored, row, member_no, xt_type, today)
            spans = see_type(known, member_no, type_kind(member_type, xt_type), today)
            if record:
                self._save_spans(conn, code_gid, stored, spans)
                self._save_traveller(conn, row, code_gid, member_no, member_type, today, created_day)
        ended = bool(known) and known[-1].kind == KIND_MEMBER and spans[-1].kind == KIND_OTHER
        return member_days(spans), ended

    def _save_traveller(self, conn: sqlite3.Connection, row: sqlite3.Row | None, code_gid: str, member_no: str, member_type: str,
                        today: date, created_day: date | None) -> None:
        if row is None:
            since = (created_day or today) if member_type == MEMBER else None
            conn.execute("INSERT INTO travellers(code_gid, member_no, first_type, first_seen_at, member_since) VALUES (?, ?, ?, ?, ?)",
                         (code_gid, member_no, member_type, dl.ts(self.now()), since.isoformat() if since else None))
        elif row["member_since"] is None and member_type == MEMBER:
            conn.execute("UPDATE travellers SET member_since = ?, member_no = ? WHERE code_gid = ?", (today.isoformat(), member_no, code_gid))
        elif row["member_since"] is None and row["member_no"] != member_no:
            conn.execute("UPDATE travellers SET member_no = ? WHERE code_gid = ?", (member_no, code_gid))

    # -- slice S2: periods, type moves, tag writes ---------------------------
    def open_periods(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM periods WHERE closed_at IS NULL ORDER BY rowid").fetchall()

    def period(self, period_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM periods WHERE period_id = ?", (period_id,)).fetchone()

    def last_period(self, member_no: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM periods WHERE member_no = ? ORDER BY rowid DESC LIMIT 1", (member_no,)).fetchone()

    def customer_has_period(self, customer_gid: str) -> bool:
        return self.conn.execute("SELECT 1 FROM periods WHERE customer_gid = ? LIMIT 1", (customer_gid,)).fetchone() is not None

    def open_period(self, *, member_no: str, xt_type: str, origin: str, original_type: str, customer_gid: str, code_gid: str,
                    move_id: str | None) -> str:
        period_id = f"xp-{uuid.uuid4().hex}"
        with self.tx() as conn:
            conn.execute("INSERT INTO periods(period_id, member_no, xt_type, origin, original_type, customer_gid, code_gid, opened_move_id, opened_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (period_id, member_no, xt_type, origin, original_type, customer_gid, code_gid, move_id, dl.ts(self.now())))
        return period_id

    def close_period(self, period_id: str, reason: str, move_id: str | None = None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE periods SET closed_at = ?, close_reason = ?, closed_move_id = ? WHERE period_id = ? AND closed_at IS NULL",
                         (dl.ts(self.now()), reason, move_id, period_id))

    def add_move(self, *, run_id: str, payload: Mapping[str, Any], reason: str, customer_gid: str, code_gid: str | None, day_local: str,
                 deadline: datetime) -> str:
        move_id = f"xm-{uuid.uuid4().hex}"
        now = dl.ts(self.now())
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO type_moves(move_id, run_id, kind, reason, member_no, alt_member_no, from_type, to_type, xt_type, "
                "expected_last_modified_local, period_id, customer_gid, code_gid, register_date, salt, day_local, deadline_at, state, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'INTENT', ?, ?)",
                (move_id, run_id, payload["kind"], reason, payload["member_no"], payload["alt_member_no"], payload["from_type"], payload["to_type"],
                 payload["xt_member_type"], payload["expected_last_modified_local"], payload["period_id"], customer_gid, code_gid,
                 payload["register_date"], payload["salt"], day_local, dl.ts(deadline), now, now),
            )
        return move_id

    def set_move_child(self, move_id: str, pid: int, created: str | None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE type_moves SET child_pid = ?, child_created = ?, updated_at = ? WHERE move_id = ? AND state = 'INTENT'",
                         (pid, created, dl.ts(self.now()), move_id))

    def set_move_outcome(self, move_id: str, state: str, code: str | None, post: str | None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE type_moves SET state = ?, code = ?, post_last_modified_local = ?, updated_at = ? WHERE move_id = ?",
                         (state, code, post, dl.ts(self.now()), move_id))

    def move(self, move_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM type_moves WHERE move_id = ?", (move_id,)).fetchone()

    def open_moves(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM type_moves WHERE state IN ('INTENT', 'UNCERTAIN') ORDER BY rowid").fetchall()

    def unreleased_held(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM type_moves m WHERE m.state = 'HELD' AND NOT EXISTS "
                                 "(SELECT 1 FROM move_releases r WHERE r.move_id = m.move_id) ORDER BY rowid").fetchall()

    def moves_on_day(self, day_local: str) -> int:
        """Moves of a Singapore day that may have landed (the day cap)."""

        return self.conn.execute("SELECT COUNT(*) FROM type_moves WHERE day_local = ? AND state IN ('INTENT', 'DONE', 'UNCERTAIN', 'HELD')",
                                 (day_local,)).fetchone()[0]

    def add_tag_write(self, *, run_id: str, customer_gid: str, op: str, tag: str, period_id: str) -> str:
        write_id = f"xg-{uuid.uuid4().hex}"
        now = dl.ts(self.now())
        with self.tx() as conn:
            conn.execute("INSERT INTO tag_writes(write_id, run_id, customer_gid, op, tag, period_id, state, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, 'INTENT', ?, ?)", (write_id, run_id, customer_gid, op, tag, period_id, now, now))
        return write_id

    def set_tag_outcome(self, write_id: str, state: str, code: str | None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE tag_writes SET state = ?, code = ?, updated_at = ? WHERE write_id = ?", (state, code, dl.ts(self.now()), write_id))

    def open_tag_writes(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM tag_writes WHERE state IN ('INTENT', 'UNCERTAIN') ORDER BY rowid").fetchall()

    # -- #508: uses added by hand ---------------------------------------------
    def active_added_uses(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM added_uses WHERE removed_at IS NULL ORDER BY rowid").fetchall()

    def find_added_use(self, code_name: str, doc_no: str) -> sqlite3.Row | None:
        """The active use of this code for this receipt number (compared as
        AutoCount compares it: case and outer spaces ignored)."""

        key = doc_no.strip().casefold()
        for row in self.conn.execute("SELECT * FROM added_uses WHERE code_name = ? AND removed_at IS NULL ORDER BY rowid", (code_name,)):
            if row["doc_no"].strip().casefold() == key:
                return row
        return None

    def add_use(self, *, run_id: str, code: XtCode, doc_key: int, doc_no: str, by: str) -> str:
        use_id = f"xa-{uuid.uuid4().hex}"
        with self.tx() as conn:
            conn.execute("INSERT INTO added_uses(use_id, code_gid, code_name, doc_key, doc_no, added_by, added_run_id, added_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (use_id, code.gid, code.name, doc_key, doc_no, by, run_id, dl.ts(self.now())))
        return use_id

    def remove_use(self, use_id: str, *, run_id: str, by: str) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE added_uses SET removed_by = ?, removed_run_id = ?, removed_at = ? WHERE use_id = ? AND removed_at IS NULL",
                         (by, run_id, dl.ts(self.now()), use_id))

    def status(self, config: XtConfig) -> dict[str, Any]:
        self.check_binding(config)
        conn = self.conn
        writes = {f"{row[0]}:{row[1]}": row[2] for row in conn.execute("SELECT op, state, COUNT(*) FROM code_writes GROUP BY op, state")}
        moves = {f"{row[0]}:{row[1]}": row[2] for row in conn.execute("SELECT kind, state, COUNT(*) FROM type_moves GROUP BY kind, state")}
        tag_writes = {f"{row[0]}:{row[1]}": row[2] for row in conn.execute("SELECT op, state, COUNT(*) FROM tag_writes GROUP BY op, state")}
        return {"status": "ok", "command": "status", "code_writes": writes, "open_writes": len(self.open_writes()),
                "type_moves": moves, "open_moves": len(self.open_moves()), "held_moves": len(self.unreleased_held()),
                "open_periods": len(self.open_periods()), "tag_writes": tag_writes,
                "added_uses": {"active": len(self.active_added_uses()),
                               "removed": conn.execute("SELECT COUNT(*) FROM added_uses WHERE removed_at IS NOT NULL").fetchone()[0]},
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
               "link_conflict", "write_rejected", "write_uncertain", "write_unresolved", "writes_capped", "stop_file_present", "over_three_uses",
               # slice S2: the traveller type and the customer tag
               "move_held", "move_uncertain", "move_unresolved", "move_refused", "xt_type_missing", "xt_type_changed_open_records",
               "xt_type_not_ours", "xt_type_without_code", "xt_changed_at_till", "xt_move_surge", "moves_capped", "writer_busy",
               "tag_not_ours", "tag_write_failed", "tag_scope_missing", "create_unstorable",
               # member tools slice S3
               "member_core_not_ready",
               # #268 PR 516 L1: the shared type-move ledger refused the AutoCount writes
               "type_move_ledger_refused")
EMAIL_COUNT_KEYS = ("codes_read", "codes_open", "in_store_uses", "would_lower", "would_raise", "would_close", "lowered", "raised", "closed")
ALERT_KEEP_DAYS = 8
ALERT_MAX = 31  # the alert workflow's MAX_ALERTS; every code fits, so none is dropped
COUNT_MAX = 1_000_000


def _count(value: Any) -> int:
    return value if type(value) is int and 0 <= value <= COUNT_MAX else 0


def build_alert_payload(run_id: Any, failure_code: str | None, alerts: Iterable[str], counts: Mapping[str, Any]) -> dict[str, Any]:
    """The sanitized event: closed keys, closed codes and whole numbers only."""

    codes = sorted({a for a in alerts if a in ALERT_CODES})[:ALERT_MAX]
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
RELEASE_FINDINGS = ("as_intended", "not_as_intended")
_LAST3_RE = re.compile(r"\A[0-9A-Za-z]{3}\Z")
_MOVE_REF_RE = re.compile(r"\Am-[0-9a-f]{%d}\Z" % dl.MEMBER_REF_HEX)


def type_move_lock(config: XtConfig) -> ContextManager[None]:
    """Every AutoCount write holds the type move's own ledger lock, as the
    member core and the removals tool do, so these three tools and the type
    move never write together (the member sign-up sync does not take it).
    Busy raises ``type_move_running``; a root with no usable ledger for the
    book refuses first (#268 S1). No root (test book): no lock."""

    return tm.writer_lock(config.type_move_state_root, config.autocount_book)


def check_type_move_ledger(config: XtConfig) -> None:
    """#268 S1: ``check-config`` refuses a config with the AutoCount switch
    on whose type-move root holds no usable ledger for the book."""

    if config.ac2_write_enabled and config.type_move_state_root is not None:
        tm.TypeMoveLedgerProbe(config.type_move_state_root, config.autocount_book).require()


def _lock_refused(summary: RunSummary, exc: dl.DirectLocalError) -> None:
    """The shared lock refused inside a run: busy (the lock, or the ledger
    held by another connection) is ``writer_busy``; any other ledger problem
    (#268 S1: missing, not set up, the other book, unreadable or on a network
    drive) is ``type_move_ledger_refused`` (PR 516 L1: its own email row, not
    the AutoCount helper's ``move_refused``). Each stops the moves, a ledger
    problem with its exact code in ``stopped``, so the run still finishes.
    Anything else is raised."""

    if exc.code in ("type_move_running", tm.LEDGER_BUSY):
        summary.alert("writer_busy")
        if exc.code == tm.LEDGER_BUSY:
            summary.stopped = summary.stopped or exc.code
    elif exc.code in tm.LEDGER_PROBLEMS:
        summary.alert("type_move_ledger_refused")
        summary.stopped = summary.stopped or exc.code
    else:
        raise exc


class _StopMoves(Exception):
    """An unclear AutoCount write or refusal: no more moves this run."""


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
    """One bounded run. ``shopify`` provides ``verify_session``, ``codes``,
    ``write`` and (slice S2) ``customer`` and ``set_tag``; ``book`` is called
    with ``(numbers, start, end)`` and returns the SQL snapshot
    (``read_book``); ``inputs`` returns ``(sync_links, active_claims,
    voided_pairs)``; ``ac2`` (slice S2, only when AutoCount writes are on)
    provides ``member`` and ``save`` (``xb_xt_till_moves.XtBridgeClient``)."""

    def __init__(self, config: XtConfig, ledger: XtLedger, *, shopify: Any, book: Callable[[list[str], date, date], dict[str, Any]],
                 inputs: Callable[[], tuple[list, list, list]] | None = None, ac2: Any = None,
                 writer_probe: Callable[[int, str | None], str] = dl.probe_writer, move_lock: Callable[[], Any] | None = None,
                 core_traveller: Callable[[], tuple[str | None, str | None, str | None]] | None = None):
        self.config = config
        self.ledger = ledger
        self.shopify = shopify
        self.book = book
        self.ac2 = ac2
        self.writer_probe = writer_probe
        self.move_lock = move_lock or (lambda: type_move_lock(config))
        self._inputs = inputs or (lambda: tags.read_inputs(config))
        self._core_traveller = core_traveller or (lambda: tags.read_member_core_traveller_type(config))
        # #508: false while add-use checks a receipt (reads only: no traveller
        # row and no review row is written).
        self._record = True

    def member_core_ready(self, now: datetime) -> bool:
        """#355 slice S3: see the module function ``member_core_ready``."""

        return member_core_ready(self.config, now, self._core_traveller)

    def _alert_once(self, summary: RunSummary, code: str, subject: str, code_name: str, member_no: str | None = None) -> None:
        summary.count(code)
        if self._record and self.ledger.review_once(f"{code}:{subject}", code):
            summary.alert(code)
            summary.ref(code, code_name, member_no)

    def run(self, *, apply: bool) -> dict[str, Any]:
        command = "apply" if apply else "observe"
        if apply and not self.config.any_write_enabled:
            raise dl.DirectLocalError("xt_writes_disabled")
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
                scope = self.shopify.verify_session(store_gid=self.config.shopify.store_gid)
                summary.counts["scope_set:" + scope] = 1
                codes, complete = self.shopify.codes(self.config.shopify_max_code_pages)
            except dl.DirectLocalError:
                raise ReadFailure("shopify_read_failed") from None
            if not complete:
                raise ReadFailure("shopify_read_failed")  # a missing page could hide a code: read again next run
            self._settle(codes, summary)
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
            # Slice S2: every record with an open period is read too (its code
            # may have ended or left the lookback).
            numbers = sorted(set(numbers) | {row["member_no"] for row in self.ledger.open_periods()})
            added = self.ledger.active_added_uses()
            snapshot = self._read_book(numbers, min((c.created_day for c in usable), default=today), today,
                                       sorted({row["doc_key"] for row in added}))
            people = self._people(usable, travellers, links, snapshot["members"], today, summary)
            receipts = group_receipts(_with_added_rows(snapshot), snapshot["remarks"])
            missing = sum(1 for receipt in receipts if receipt["day"] is None)
            if missing:
                summary.count("receipt_time_missing", missing)  # read, shown, never counted as a use
            counted: dict[Any, str] = {}
            fixed = self._added_to_count(usable, people, receipts, added)
            uses = count_uses(usable, people, receipts, self.config.member_rates, self.config.xt_member_type, counted, fixed)
            self._count_added(usable, people, receipts, added, fixed, counted, summary)
            writes_ok = self._guards(snapshot, now, summary)
            plans = self._plans(usable, uses, summary)
            self._write(plans, summary, run_id=run_id, apply=apply and writes_ok and self.config.shopify_write_enabled)
            XtTripStep(self, summary, run_id=run_id, now=now, today=today).run(
                codes=codes, usable=usable, people=people, matches=travellers, uses=uses, members=snapshot["members"],
                scope=scope, apply=apply, writes_ok=writes_ok and summary.stopped is None,
                member_core_ready=self.config.ac2_write_enabled and self.member_core_ready(now))
        except ReadFailure as exc:
            failure = exc.code
            summary.stopped = exc.code
        result = {"status": "ok" if failure is None else "failed", "command": command, "run_id": run_id, "failure_code": failure,
                  "counts": dict(sorted(summary.counts.items())), "alerts": list(summary.alerts), "refs": list(summary.refs),
                  "stopped": summary.stopped, "writes_allowed": writes_ok}
        self.ledger.finish_run(run_id, result)
        return result

    def _read_book(self, numbers: list[str], start: date, today: date, doc_keys: list[int], doc_no: str | None = None) -> dict[str, Any]:
        """The SQL snapshot from the code window's first day to today. The
        #508 reads (added receipts by key, a receipt by number) are asked for
        only when there is one, so a ledger with no added use reads exactly
        as before #508."""

        extra: dict[str, Any] = {}
        if doc_keys:
            extra["doc_keys"] = doc_keys
        if doc_no is not None:
            extra["doc_no"] = doc_no
        try:
            return self.book(numbers, start, today + timedelta(days=1), **extra)
        except ReadFailure:
            raise
        except Exception:  # noqa: BLE001 - any SQL problem stops the run before a write
            raise ReadFailure("sql_read_failed") from None

    def _added_to_count(self, codes: list[XtCode], people: Mapping[str, Traveller], receipts: list[dict[str, Any]],
                        added: Iterable[sqlite3.Row]) -> dict[Any, str]:
        """#508: DocKey -> code GID of each active use added by hand that
        counts this run: its code was read, no remark counts the receipt,
        and the receipt still passes ``added_use_problem`` (so it has no
        member number on it and no member receipt can count it).
        ``count_uses`` counts these before any member receipt picks a code
        (PR 511 G2 L3)."""

        by_gid = {code.gid: code for code in codes}
        by_name = {code.name: code for code in codes}
        by_key = {receipt["doc_key"]: receipt for receipt in receipts}
        fixed: dict[Any, str] = {}
        for row in added:
            code, receipt = by_gid.get(row["code_gid"]), by_key.get(row["doc_key"])
            if code is None or (receipt is not None and remark_named(receipt, by_name) is not None):
                continue
            if added_use_problem(code, people.get(code.gid), receipt, self.config.member_rates, self.config.xt_member_type) is None:
                fixed[row["doc_key"]] = code.gid
        return fixed

    def _count_added(self, codes: list[XtCode], people: Mapping[str, Traveller], receipts: list[dict[str, Any]],
                     added: Iterable[sqlite3.Row], fixed: Mapping[Any, str], counted: Mapping[Any, str], summary: RunSummary) -> None:
        """#508: each active use added by hand counts once for its code, like
        a matched receipt, when ``_added_to_count`` took it (``count_uses``
        counted it). Else it is left out, counted and named in a ref (no
        alert email: the alert workflow takes no new alert code yet): its
        code was not read, a remark or a member number already counts the
        receipt, or the receipt now fails ``added_use_problem``. Recounted
        every run, so a void drops it and the limit goes back up."""

        by_gid = {code.gid: code for code in codes}
        by_key = {receipt["doc_key"]: receipt for receipt in receipts}
        for row in added:
            code = by_gid.get(row["code_gid"])
            if code is None:
                problem = "code_not_read"
            elif row["doc_key"] in fixed:
                summary.count("added_uses")
                continue
            elif row["doc_key"] in counted:
                problem = "receipt_already_counted"
            else:
                problem = added_use_problem(code, people.get(code.gid), by_key.get(row["doc_key"]), self.config.member_rates,
                                            self.config.xt_member_type)
            summary.count("added_use_not_counted:" + problem)
            summary.ref("added_use_not_counted", row["code_name"], reason=problem, receipt_masked=mask(row["doc_no"]))

    def add_use(self, *, code_name: Any, receipt: Any, by: Any, apply: bool) -> dict[str, Any]:
        """#508 ``add-use``: adds one till receipt the till could not link to
        a traveller as an in-store use of the named code, after the owner's
        OK for that case. Reads only (Shopify codes, links and AutoCount, the
        run's own reads plus the receipt by number), then checks: the code is
        an open XT code in the lookback; the receipt number names exactly one
        receipt, or exactly one that could be in the code's days;
        ``added_use_problem`` finds nothing; no remark, member number or
        other added use already counts it; the code has a use left, counted
        as the next run will count it, and no other code goes over its uses
        because of it. Any failed check is refused with its reason. Writes only its
        own ledger row (and a run row), never Shopify or AutoCount: the next
        ``apply`` run changes the code. A dry run unless ``apply``."""

        name, doc_no, tag = _use_arguments(code_name, receipt, by)
        self.ledger.check_binding(self.config)
        if self.ledger.find_added_use(name, doc_no) is not None:
            raise dl.DirectLocalError("already_added")
        summary = RunSummary("add-use")
        today = self.ledger.now().astimezone(SGT).date()
        self._record = False
        try:
            code, usable, links = self._use_code(name, today)
            matches, numbers = self._match(usable, links, summary)
            numbers = sorted(set(numbers) | {row["member_no"] for row in self.ledger.open_periods()})
            added = self.ledger.active_added_uses()
            try:
                snapshot = self._read_book(numbers, min(c.created_day for c in usable), today, sorted({row["doc_key"] for row in added}),
                                           doc_no)
            except ReadFailure as exc:
                raise dl.DirectLocalError(exc.code) from None
            named_rows = snapshot.get("named") or []
            named = {row.get("DocKey") for row in named_rows}
            receipts_named = len(named)
            if not named:
                raise dl.DirectLocalError("receipt_not_found")
            if len(named) > 1:
                # PR 511 G2 L4: a receipt number can name more than one
                # receipt (another outlet's till, or a till counter that
                # started again). Only one rung in the code's days can be a
                # use, so a number with exactly one such receipt names it; a
                # receipt with no ring time could be in them. Else refused.
                could = {r["doc_key"] for r in group_receipts(named_rows, []) if r["day"] is None or in_code_days(code, r["day"])}
                if len(could) != 1:
                    raise dl.DirectLocalError("receipt_ambiguous")
                named = could
            doc_key = named.pop()
            if type(doc_key) is not int or doc_key <= 0:
                raise dl.DirectLocalError("receipt_not_found")
            if any(row["doc_key"] == doc_key for row in added):
                # Active for another code, even one this run does not read (deleted, or out of the lookback).
                raise dl.DirectLocalError("receipt_already_counted")
            people = self._people(usable, matches, links, snapshot["members"], today, summary)
            chosen = [r for r in named_rows if r.get("DocKey") == doc_key]
            receipts = group_receipts(_with_added_rows(snapshot, chosen), snapshot["remarks"])
            counted: dict[Any, str] = {}
            fixed = self._added_to_count(usable, people, receipts, added)
            uses = count_uses(usable, people, receipts, self.config.member_rates, self.config.xt_member_type, counted, fixed)
            if doc_key in counted:  # first: a receipt the traveller's own member number counts says so
                raise dl.DirectLocalError("receipt_already_counted")
            row = next(r for r in receipts if r["doc_key"] == doc_key)
            problem = added_use_problem(code, people.get(code.gid), row, self.config.member_rates, self.config.xt_member_type)
            if problem is not None:
                raise dl.DirectLocalError(problem)
            in_store = uses.get(code.gid, 0)
            # Counted as the next run will count it: the added use first, so
            # a member receipt of the same traveller on this code moves to
            # their other code if that one has a use left (PR 511 G2 L3).
            # Every code is checked, not only this one: a member receipt
            # pushed off this code with no open code left lands on the
            # traveller's code that ends first (PR 521 G2 M1).
            after_all = count_uses(usable, people, receipts, self.config.member_rates, self.config.xt_member_type, None,
                                   {**fixed, doc_key: code.gid})
            after = after_all[code.gid]
            if code.online + after > USES_PER_CODE or any(
                    other.online + after_all[other.gid] > USES_PER_CODE and after_all[other.gid] > uses[other.gid] for other in usable):
                raise dl.DirectLocalError("code_uses_full")
        finally:
            self._record = True
        result = {"status": "ok", "command": "add-use" if apply else "add-use-dry-run", "xt_code": code.name, "receipt_masked": mask(doc_no),
                  "checks": list(ADD_USE_CHECKS), "receipts_named": receipts_named, "online": code.online,
                  "usage_limit": code.usage_limit, "in_store_uses": in_store, "in_store_uses_after": after}
        if apply:
            run_id = self.ledger.start_run("add-use")
            self.ledger.add_use(run_id=run_id, code=code, doc_key=doc_key, doc_no=doc_no, by=tag)
            result["run_id"] = run_id
            self.ledger.finish_run(run_id, result)
        return result

    def _use_code(self, name: str, today: date) -> tuple[XtCode, list[XtCode], tags.LinkSet]:
        """``add-use``: the links and every XT code, read as a run reads them,
        and the named code, which must be an open XT code in the lookback."""

        try:
            links = tags.build_links(*self._inputs())
        except dl.DirectLocalError:
            raise dl.DirectLocalError("links_unreadable") from None
        try:
            self.shopify.verify_session(store_gid=self.config.shopify.store_gid)
            codes, complete = self.shopify.codes(self.config.shopify_max_code_pages)
        except dl.DirectLocalError:
            raise dl.DirectLocalError("shopify_read_failed") from None
        if not complete:
            raise dl.DirectLocalError("shopify_read_failed")
        named = [code for code in codes.values() if code.name == name]
        if not named:
            raise dl.DirectLocalError("code_not_found")
        if len(named) > 1:
            raise dl.DirectLocalError("code_ambiguous")
        code = named[0]
        horizon = today - timedelta(days=self.config.code_lookback_days)
        if code.problem is not None:
            raise dl.DirectLocalError("code_not_xt_shape")
        if code.status != "ACTIVE":
            raise dl.DirectLocalError("code_not_active")
        if code.created_day is None or code.created_day < horizon:
            raise dl.DirectLocalError("code_out_of_scope")
        usable = [c for c in sorted(codes.values(), key=lambda c: c.name)
                  if c.problem is None and c.created_day is not None and c.created_day >= horizon]
        return code, usable, links

    def remove_use(self, *, code_name: Any, receipt: Any, by: Any, apply: bool) -> dict[str, Any]:
        """#508 ``remove-use``: takes back one use added by hand (owner's OK).
        No read: the next run counts without it, so the limit goes back up
        (never above 3) and a code this tool closed stays closed
        (``closed_then_voided``). A dry run unless ``apply``."""

        name, doc_no, tag = _use_arguments(code_name, receipt, by)
        self.ledger.check_binding(self.config)
        row = self.ledger.find_added_use(name, doc_no)
        if row is None:
            raise dl.DirectLocalError("not_found")
        result = {"status": "ok", "command": "remove-use" if apply else "remove-use-dry-run", "xt_code": row["code_name"],
                  "receipt_masked": mask(row["doc_no"])}
        if apply:
            run_id = self.ledger.start_run("remove-use")
            self.ledger.remove_use(row["use_id"], run_id=run_id, by=tag)
            result["run_id"] = run_id
            self.ledger.finish_run(run_id, result)
        return result

    def _settle(self, codes: Mapping[str, XtCode], summary: RunSummary) -> None:
        """Every INTENT or UNCERTAIN write is settled by this run's read,
        before planning. A write whose code was not listed stays open and is
        alerted; its code is not planned (it was not read this run)."""

        for row in self.ledger.open_writes():
            code = codes.get(row["code_gid"])
            if code is None:
                self._alert_once(summary, "write_unresolved", row["write_id"], row["code_name"])
                continue
            landed = code.status == "EXPIRED" if row["op"] == "close" else code.usage_limit == row["value_after"]
            self.ledger.set_outcome(row["write_id"], DONE if landed else NOT_WRITTEN, "resolved_by_read")
            summary.count("write_settled_done" if landed else "write_settled_not_written")

    def _match(self, codes: list[XtCode], links: tags.LinkSet, summary: RunSummary) -> tuple[dict[str, tuple[str, Any]], list[str]]:
        """Each code's customer -> how to find the AutoCount record: a clean
        link (``link``), else the Shopify phone's MemberNo in both forms
        (``phone``), else, only with ``code_phone_enabled``, the phone stored
        on the customer's codes (``code_phone``). Like the Shopify phone, a
        code phone belongs to the customer: one distinct code phone on their
        codes matches all of them. Safe side, a missed count over a wrong one:
        two or more different code phones on one customer's codes match
        nothing (``code_phone_conflict``); a code phone that another customer
        also holds (on any of its codes however it matched, as its Shopify
        phone or as its link) matches nobody (``phone_shared``): one number
        is never two travellers. Returns the match per code GID and every
        number to read."""

        def forms_of(digits: str) -> tuple[str, ...]:
            return tuple(f for f in (digits, sync.sg_local(digits)) if f)

        code_phone_on = self.config.code_phone_enabled
        matches: dict[str, tuple[str, Any]] = {}
        numbers: set[str] = set()
        claimed: dict[str, set[str]] = {}  # MemberNo key -> customers holding it (link, Shopify phone or code phone)
        phones_of: dict[str, set[str]] = {}  # customer -> the distinct code phones on their codes
        waiting: list[XtCode] = []  # no link and no Shopify phone: the code phone decides

        def claim(forms: Iterable[str], customer: str) -> None:
            for form in forms:
                claimed.setdefault(sync.member_no_key(form), set()).add(customer)

        for code in codes:
            gid = code.customer_gid or ""
            digits, _state = sync.phone_member_no(code.phone)
            if code_phone_on:
                if code.code_phone_invalid:
                    summary.count("code_phone_invalid")
                if digits is not None and code.code_phone is not None and code.code_phone != digits:
                    summary.count("phone_sources_differ")  # the Shopify phone wins
                if digits is not None:
                    claim(forms_of(digits), gid)
                if gid in links.basis:
                    claim((links.basis[gid][0],), gid)
                if code.code_phone is not None:
                    # Claimed whatever matched this customer (G2 r1 F1): a second customer with
                    # the same code phone must see it as taken.
                    claim(forms_of(code.code_phone), gid)
                    phones_of.setdefault(gid, set()).add(code.code_phone)
            if gid in links.conflicts:
                matches[code.gid] = ("link_conflict", None)
            elif gid in links.basis:
                member_no = links.basis[gid][0]
                matches[code.gid] = ("link", member_no)
                numbers.add(member_no)
            elif digits is not None:
                forms = forms_of(digits)
                matches[code.gid] = ("phone", forms)
                numbers.update(forms)
            elif code_phone_on:
                waiting.append(code)
            else:
                matches[code.gid] = ("no_phone", None)
        for code in waiting:
            gid = code.customer_gid or ""
            phones = phones_of.get(gid, set())
            if not phones:
                matches[code.gid] = ("no_phone", None)
                continue
            if len(phones) > 1:
                matches[code.gid] = ("code_phone_conflict", None)  # G2 r1 F3, Controller ruling
                continue
            forms = forms_of(next(iter(phones)))
            holders = set().union(*(claimed[sync.member_no_key(f)] for f in forms))
            if holders - {gid}:
                matches[code.gid] = ("phone_shared", None)
                continue
            matches[code.gid] = ("code_phone", forms)
            numbers.update(forms)
        if code_phone_on:  # what the switch adds, by source
            for kind, _value in matches.values():
                source = {"link": "link", "phone": "customer_phone", "code_phone": "code_phone"}.get(kind)
                if source:
                    summary.count("match_source:" + source)
        return matches, sorted(numbers)

    def _people(self, codes: list[XtCode], matches: Mapping[str, tuple[str, Any]], links: tags.LinkSet, members: list[Mapping[str, Any]],
                today: date, summary: RunSummary) -> dict[str, Traveller]:
        """Each code's traveller. A phone never finds the member that a person
        took this customer apart from (``links.apart``, #268 row 162): that is
        ``pair_taken_apart``, not ``no_till_record``, so no record is made."""

        book = {}
        for row in members:
            if row.get("MemberNo") is not None:
                book[sync.member_no_key(str(row["MemberNo"]))] = (str(row["MemberNo"]), str(row.get("MemberType") or "").strip())
        people: dict[str, Traveller] = {}
        for code in codes:
            kind, value = matches[code.gid]
            found: list[tuple[str, str]] = []
            apart = False
            if kind == "link":
                found = [book[k] for k in (sync.member_no_key(value),) if k in book]
            elif kind in PHONE_MATCHES:
                keys = [sync.member_no_key(f) for f in value]
                theirs = [key for key in keys if (code.customer_gid, key) not in links.apart]
                apart = theirs != keys
                found = [book[key] for key in theirs if key in book]
            if kind == "link_conflict":
                self._alert_once(summary, "link_conflict", code.gid, code.name)
                status = "link_conflict"
            elif kind == "no_phone":
                status = "no_phone"
            elif kind in ("phone_shared", "code_phone_conflict"):
                # Count and ref only: the alert workflow takes no new alert code yet (G0 no-phone S2).
                status = kind
                summary.ref(kind, code.name)
            elif len(found) > 1:
                self._alert_once(summary, "memberno_conflict", code.gid, code.name)
                status = "memberno_conflict"
            elif not found and apart:
                # Count and ref only, as above: staff took the pair apart, so they know.
                status = "pair_taken_apart"
                summary.ref(status, code.name)
            elif not found:
                status = "no_till_record"
            else:
                status = "matched"
            if status != "matched":
                people[code.gid] = Traveller(None, None, MemberDays(), status)
                summary.count(f"till_status:{status}")
                continue
            member_no, member_type = found[0]
            days, ended = self.ledger.traveller(code.gid, member_no, member_type, today, code.created_day,
                                                xt_type=self.config.xt_member_type, record=self._record)
            if ended:  # shown in the run, no alert: nothing to do, the code's sales count again (INT-AUT355-007)
                summary.count("membership_ended")
                summary.ref("membership_ended", code.name, member_no)
            if member_type == MEMBER:
                status = "member"
            elif member_type == self.config.xt_member_type:
                status = "xt_type"
            elif member_type not in NON_MEMBER_TYPES:
                status = "type_other"
            summary.count(f"till_status:{status}")
            people[code.gid] = Traveller(member_no, member_type, days, status)
        return people

    def _guards(self, snapshot: Mapping[str, Any], now: datetime, summary: RunSummary) -> bool:
        """Run-level: no Shopify write when a till sync is stale or the
        AutoCount clock is off (design 3.5; counts could be low). A sync is
        stale when its lag, in the outlet's shop hours if set, is over the
        outlet's ``outlet_stale_minutes``, else ``sync_stale_minutes``."""

        ok = True
        default = self.config.sync_stale_minutes
        limits = {o: timedelta(minutes=self.config.outlet_stale_minutes.get(o, default)) for o in self.config.outlets}
        latest: dict[str, datetime] = {}
        for row in snapshot["sync"]:
            value = row.get("LastSyncTime")
            if not isinstance(value, datetime):
                continue
            value = value if value.tzinfo else value.replace(tzinfo=SGT)
            code = str(row.get("Location") or "").strip()
            if code not in latest or value > latest[code]:
                latest[code] = value
        # No sync time (no row, or not a time) is unknown, so stale: writes
        # held and alerted, never taken as fine.
        stale = [o for o in self.config.outlets
                 if o not in latest or sync_lag(latest[o], now, self.config.outlet_hours.get(o), limits[o]) > limits[o]]
        if stale:
            summary.counts["stale_outlets"] = len(stale)
            summary.alert("pos_sync_stale")
            ok = False
        server = snapshot["clock"]
        if not isinstance(server, datetime) or abs((server if server.tzinfo else server.replace(tzinfo=SGT)) - now) > CLOCK_TOLERANCE:
            summary.alert("clock_mismatch")
            ok = False
        return ok

    def _plans(self, codes: list[XtCode], uses: Mapping[str, int], summary: RunSummary) -> list[Plan]:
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

    def undo_shopify(self, *, limit: int) -> dict[str, Any]:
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


    # -- slice S2: resolve, release-held and undo (AutoCount) -----------------
    def _require_ac2(self) -> None:
        if self.ac2 is None:
            raise dl.DirectLocalError("xt_ac2_bridge_unconfigured")

    def _writers_settled(self, rows: Iterable[sqlite3.Row]) -> None:
        now = self.ledger.now()
        for row in rows:
            if now < dl.parse_ts(row["deadline_at"]) + timedelta(seconds=dl.WRITER_GRACE_SECONDS):
                raise dl.DirectLocalHold("writer_may_be_live")
            if row["child_pid"] is not None and self.writer_probe(row["child_pid"], row["child_created"]) != "exited":
                raise dl.DirectLocalHold("writer_may_be_live")

    def resolve(self) -> dict[str, Any]:
        """Settles every INTENT or UNCERTAIN move by one AutoCount read after
        its deadline (never by saving again). Absence of the claim file is
        the only proof that SaveMember was never reached."""

        self.ledger.check_binding(self.config)
        self._require_ac2()
        rows = self.ledger.open_moves()
        self._writers_settled(rows)
        result: dict[str, Any] = {"status": "ok", "command": "resolve", "resolved": {}, "alerts": []}
        for row in rows:
            if row["state"] == "INTENT":
                self.ledger.set_move_outcome(row["move_id"], "UNCERTAIN", "parent_interrupted", None)
            claim = self.ledger.root / "claims" / ("fence-" + row["move_id"][3:] + ".claim")
            if not claim.exists():
                state, code, post = "NOT_WRITTEN", "resolved_no_claim", None
            else:
                state, code, post = self._resolve_one(row, claim)
            self.ledger.set_move_outcome(row["move_id"], state, code, post)
            if state == "DONE":
                self._landed(row)
            key = f"{row['kind']}:{state}:{code}"
            result["resolved"][key] = result["resolved"].get(key, 0) + 1
            if state == "HELD" and "move_held" not in result["alerts"]:
                result["alerts"].append("move_held")
        return result

    def _resolve_one(self, row: sqlite3.Row, claim: Path) -> tuple[str, str, str | None]:
        try:
            before = json.loads(claim.read_text(encoding="ascii")).get("before_digest")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            before = None
        now = self.ac2.member(row["member_no"], row["salt"])
        post = now.last_modified_local if isinstance(now.last_modified_local, str) and mv.STORED_RE.fullmatch(now.last_modified_local) else None
        if row["kind"] == "create":
            if not now.found:
                return "NOT_WRITTEN", "resolved_not_written", None
            if now.member_type == row["to_type"]:
                return ("DONE", "resolved_saved", post) if post else ("HELD", "resolved_last_modified_missing", None)
            return "HELD", "resolved_unclear", None
        if not now.found:
            return "HELD", "resolved_member_missing", None
        same_fields = isinstance(before, str) and now.fields_digest == before
        if now.member_type == row["to_type"] and same_fields:
            return ("DONE", "resolved_saved", post) if post else ("HELD", "resolved_last_modified_missing", None)
        if now.member_type == row["from_type"] and same_fields and (row["kind"] == "off" or now.last_modified_local == row["expected_last_modified_local"]):
            return "NOT_WRITTEN", "resolved_not_written", None
        return "HELD", "resolved_unclear", None

    def _landed(self, row: sqlite3.Row) -> None:
        """A move that landed (DONE, or a HELD one the owner found as
        intended): on and create open a period, off closes its period."""

        if row["kind"] == "off":
            self.ledger.close_period(row["period_id"], "undone" if row["reason"] == "undo" else "moved_off", row["move_id"])
            return
        if self.ledger.conn.execute("SELECT 1 FROM periods WHERE opened_move_id = ?", (row["move_id"],)).fetchone() is not None:
            return
        self.ledger.open_period(member_no=row["member_no"], xt_type=row["xt_type"], origin="moved" if row["kind"] == "on" else "created",
                                original_type=row["from_type"] if row["kind"] == "on" else "GUEST", customer_gid=row["customer_gid"],
                                code_gid=row["code_gid"], move_id=row["move_id"])

    def release_held(self, *, move_ref: Any, member_last3: Any, finding: Any, apply: bool) -> dict[str, Any]:
        """Clears the latch of one HELD move after the owner checked the
        record in AutoCount. One read proves the finding; nothing is written
        to AutoCount; the release is a new row. A dry run unless ``apply``."""

        if finding not in RELEASE_FINDINGS or not isinstance(move_ref, str) or not _MOVE_REF_RE.fullmatch(move_ref) \
                or not isinstance(member_last3, str) or not _LAST3_RE.fullmatch(member_last3):
            raise dl.DirectLocalError("xt_arguments_invalid")
        self.ledger.check_binding(self.config)
        self._require_ac2()
        if self.ledger.open_moves():
            raise dl.DirectLocalError("xt_open_moves_resolve_first")
        held = [row for row in self.ledger.unreleased_held()
                if self.ledger.ref("m", row["move_id"]) == move_ref and row["member_no"].endswith(member_last3)]
        if len(held) != 1:
            raise dl.DirectLocalError("release_no_held_move")
        row = held[0]
        self._writers_settled([row])
        read = self.ac2.member(row["member_no"], secrets.token_hex(16))
        intended = read.found and read.member_type == row["to_type"]
        if intended != (finding == "as_intended"):
            raise dl.DirectLocalError("release_finding_not_proven")
        proof = read.fields_digest if read.found else "sha256:" + hashlib.sha256(b"xt_member_not_found").hexdigest()
        if not isinstance(proof, str) or not mv.DIGEST_RE.fullmatch(proof):
            raise dl.BridgeError("bridge_output_invalid")
        result = {"status": "ok", "command": "release-held" if apply else "release-held-dry-run", "finding": finding, "kind": row["kind"],
                  "held_moves_left": len(self.ledger.unreleased_held()) - 1, "member_no_masked": mask(row["member_no"])}
        if not apply:
            return result
        run_id = self.ledger.start_run("release-held")
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO move_releases(move_id, finding, member_read_digest, run_id, created_at) VALUES (?, ?, ?, ?, ?)",
                         (row["move_id"], finding, proof, run_id, dl.ts(self.ledger.now())))
        if finding == "as_intended":
            self._landed(row)
        self.ledger.finish_run(run_id, result)
        return result

    def undo(self, *, limit: int, apply: bool) -> dict[str, Any]:
        """``undo``: moves the latest open periods' records back to the type
        they had (``GUEST`` or ``Default``), latest first, at most ``limit``.
        Records staff set to the traveller type (adopted) are left as they
        are: the tool did not change them.
        A record no longer of the traveller type is left (staff win). An
        undone member is never moved on again by a later run. A dry run
        unless ``apply``. Shopify tags follow in the next run."""

        if not self.config.ac2_write_enabled:
            raise dl.DirectLocalError("xt_ac2_write_disabled")
        self.ledger.check_binding(self.config)
        self._require_ac2()
        if self.ledger.open_moves():
            raise dl.DirectLocalError("xt_open_moves_resolve_first")
        if self.ledger.unreleased_held():
            raise dl.DirectLocalError("xt_held_moves_release_first")
        command = "undo" if apply else "undo-dry-run"
        run_id = self.ledger.start_run(command)
        summary = RunSummary(command)
        now = self.ledger.now()
        step = XtTripStep(self, summary, run_id=run_id, now=now, today=now.astimezone(SGT).date())
        periods = list(reversed(self.ledger.open_periods()))[:limit]
        try:
            with self.move_lock():
                for period in periods:
                    if period["origin"] == "adopted":  # staff made it; the tool never changed this record
                        summary.count("undo_skipped_adopted")
                        continue
                    if period["xt_type"] != self.config.xt_member_type:
                        summary.count("undo_type_changed")
                        continue
                    read = step.read_member(period["member_no"])
                    if read is None or not read.found or read.member_type != period["xt_type"]:
                        summary.count("undo_skipped_changed")
                        continue
                    if not apply:
                        summary.count("would_undo")
                        continue
                    step.move_off(period, reason="undo", to_type=period["original_type"])
        except _StopMoves:
            pass
        except dl.DirectLocalError as exc:
            _lock_refused(summary, exc)
        result = {"status": "ok", "command": command, "run_id": run_id, "counts": dict(sorted(summary.counts.items())),
                  "alerts": list(summary.alerts), "refs": list(summary.refs), "stopped": summary.stopped}
        self.ledger.finish_run(run_id, result)
        return result


class XtTripStep:
    """Slice S2, one run's part after the code writes: the traveller type on
    till records (on, off, create, adopt) and the customer tag. Owns the
    order of effects: plan from this run's reads, then (only with the
    switches, fresh till data and no open or held move) AutoCount writes
    under the shared lock, then tag writes. Every write is an INTENT row
    first; an unclear AutoCount write stops all further moves."""

    def __init__(self, engine: XtEngine, summary: RunSummary, *, run_id: str, now: datetime, today: date):
        self.engine = engine
        self.config = engine.config
        self.ledger = engine.ledger
        self.summary = summary
        self.run_id = run_id
        self.now = now
        self.today = today
        self.xt_type = engine.config.xt_member_type
        self.saved: set[str] = set()  # one SaveMember per member per run

    # -- AutoCount helpers ----------------------------------------------------
    def read_member(self, member_no: str) -> mv.MemberRead | None:
        """One bridge read with the clock check; a refusal stops the moves."""

        try:
            read = self.engine.ac2.member(member_no, secrets.token_hex(16))
        except dl.DirectLocalError as exc:
            self.summary.alert("xt_type_missing" if exc.code.endswith("member_type_unknown") else "move_refused")
            self.summary.stopped = self.summary.stopped or f"move_read:{exc.code}"
            raise _StopMoves() from None
        server = datetime.strptime(read.server_now_local, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=SGT)
        if abs(server - self.now) > CLOCK_TOLERANCE:
            self.summary.alert("clock_mismatch")
            self.summary.stopped = self.summary.stopped or "clock_mismatch"
            raise _StopMoves()
        return read

    def _save(self, payload: dict[str, Any], *, reason: str, customer_gid: str, code_gid: str | None) -> tuple[str, mv.SaveOutcome]:
        mv.check_move_payload(payload, self.xt_type)  # before the INTENT row
        if (self.ledger.root / STOP_FILE).exists():
            self.summary.stopped = "stop_file_present"
            self.summary.alert("stop_file_present")
            raise _StopMoves()
        deadline = (self.ledger.now() + timedelta(seconds=self.config.write_deadline_seconds)).replace(microsecond=0)
        move_id = self.ledger.add_move(run_id=self.run_id, payload=payload, reason=reason, customer_gid=customer_gid, code_gid=code_gid,
                                       day_local=self.today.isoformat(), deadline=deadline)
        self.saved.add(sync.member_no_key(payload["member_no"]))
        row = self.ledger.move(move_id)
        try:
            outcome = self.engine.ac2.save(payload, move_id=move_id, xt_type=self.xt_type, deadline=dl.parse_ts(row["deadline_at"]),
                                           on_started=lambda pid, created: self.ledger.set_move_child(move_id, pid, created))
        except Exception:  # noqa: BLE001 - never a blind retry: the child may have saved
            outcome = mv.SaveOutcome("UNCERTAIN", "save_call_failed")
        self.ledger.set_move_outcome(move_id, outcome.state, outcome.code,
                                     outcome.post_last_modified_local if outcome.state in ("DONE", "HELD") else None)
        ref = self.ledger.ref("m", move_id)
        word = {"on": "type_on", "off": "type_off", "create": "created"}[payload["kind"]]
        if outcome.state == "DONE":
            self.engine._landed(self.ledger.move(move_id))
            self.summary.count(word)
            self.summary.ref(word, "", payload["member_no"], move_ref=ref)
        elif outcome.state in ("SKIPPED", "NOT_WRITTEN"):
            self.summary.count(f"move_{outcome.state.lower()}:{outcome.code}")
            if outcome.code == "member_type_unknown":
                self.summary.alert("xt_type_missing")
                self.summary.stopped = "xt_type_missing"
                raise _StopMoves()
        else:
            alert = "move_held" if outcome.state == "HELD" else "move_uncertain"
            self.summary.alert(alert)
            self.summary.ref(alert, "", payload["member_no"], move_ref=ref, move_code=outcome.code)
            self.summary.stopped = f"{outcome.state.lower()}:{outcome.code}"
            raise _StopMoves()
        return move_id, outcome

    def _payload(self, kind: str, member_no: str, **values: Any) -> dict[str, Any]:
        payload = {key: None for key in mv.PAYLOAD_KEYS}
        payload.update(kind=kind, member_no=member_no, xt_member_type=self.xt_type, salt=secrets.token_hex(16), **values)
        return payload

    def move_off(self, period: sqlite3.Row, *, reason: str, to_type: str) -> None:
        self._save(self._payload("off", period["member_no"], from_type=period["xt_type"], to_type=to_type, period_id=period["period_id"]),
                   reason=reason, customer_gid=period["customer_gid"], code_gid=None)

    def _move_on(self, member_no: str, code: XtCode) -> None:
        read = self.read_member(member_no)
        if not read.found or read.member_type not in NON_MEMBER_TYPES or read.last_modified_local is None:
            self.summary.count("move_skipped:type_changed_since_read")
            return
        self._save(self._payload("on", member_no, from_type=read.member_type, to_type=self.xt_type,
                                 expected_last_modified_local=read.last_modified_local),
                   reason="trip", customer_gid=code.customer_gid, code_gid=code.gid)

    def _create(self, code: XtCode, digits: str) -> None:
        try:
            customer = self.engine.shopify.customer(code.customer_gid)
        except dl.DirectLocalError:
            self.summary.count("create_customer_unread")
            return
        if customer is None:
            self.summary.count("create_customer_missing")
            return
        fields = mv.create_fields(first_name=customer.first_name, last_name=customer.last_name, email=customer.email, digits=digits,
                                  xt_type=self.xt_type, today=lambda: self.today.isoformat())
        if fields is None:
            self.engine._alert_once(self.summary, "create_unstorable", code.gid, code.name)
            return
        alt = sync.sg_local(digits)
        self._save(self._payload("create", digits, alt_member_no=alt if alt and alt != digits else None, to_type=self.xt_type, **fields),
                   reason="trip", customer_gid=code.customer_gid, code_gid=code.gid)

    # -- the step -------------------------------------------------------------
    @staticmethod
    def _phone_keys(code: XtCode, match: tuple[str, Any] | None = None) -> set[str]:
        """The code customer's Shopify phone in both MemberNo forms, plus the
        code phone's when that is how the code was matched."""

        keys: set[str] = set()
        digits, _state = sync.phone_member_no(code.phone)
        if digits is not None:
            keys = {sync.member_no_key(f) for f in (digits, sync.sg_local(digits)) if f}
        if match is not None and match[0] == "code_phone":
            keys |= {sync.member_no_key(f) for f in match[1]}
        return keys

    def run(self, *, codes: Mapping[str, XtCode], usable: list[XtCode], people: Mapping[str, Traveller], matches: Mapping[str, tuple[str, Any]],
            uses: Mapping[str, int], members: list[Mapping[str, Any]], scope: str, apply: bool, writes_ok: bool,
            member_core_ready: bool = False) -> None:
        cfg, summary, xt_type = self.config, self.summary, self.xt_type

        def live(code: XtCode) -> bool:
            return (code.problem is None and code.status == "ACTIVE" and code.online + uses.get(code.gid, 0) < USES_PER_CODE
                    and (code.ends_day is None or code.ends_day >= self.today))

        book: dict[str, tuple[str, str]] = {}
        for row in members:
            if row.get("MemberNo") is not None:
                book[sync.member_no_key(str(row["MemberNo"]))] = (str(row["MemberNo"]), str(row.get("MemberType") or "").strip())
        by_member: dict[str, list[XtCode]] = {}
        for code in usable:
            person = people.get(code.gid)
            if person is not None and person.member_no is not None:
                by_member.setdefault(sync.member_no_key(person.member_no), []).append(code)
        periods = self.ledger.open_periods()
        open_keys = {sync.member_no_key(p["member_no"]) for p in periods}
        type_changed = any(p["xt_type"] != xt_type for p in periods)
        if type_changed:
            summary.alert("xt_type_changed_open_records")
        if self.ledger.open_moves():
            summary.alert("move_unresolved")
        if self.ledger.unreleased_held():
            summary.alert("move_held")
        if cfg.ac2_write_enabled and not member_core_ready:
            summary.alert("member_core_not_ready")  # slice S3: no AutoCount move until the member core knows the type
        ac2_ok = (apply and cfg.ac2_write_enabled and writes_ok and not type_changed and self.engine.ac2 is not None
                  and member_core_ready and not self.ledger.open_moves() and not self.ledger.unreleased_held())

        # 1. Open periods: end, keep, or note what staff or the person did.
        offs: list[sqlite3.Row] = []
        for period in periods:
            key = sync.member_no_key(period["member_no"])
            record = book.get(key)
            if record is None:
                self.engine._alert_once(summary, "xt_changed_at_till", period["period_id"], "", period["member_no"])
                continue
            member_type = record[1]
            if member_type == MEMBER:
                self.ledger.close_period(period["period_id"], "became_member")
                summary.count("period_became_member")
                continue
            if member_type == period["xt_type"]:
                if not any(live(c) for c in by_member.get(key, [])):
                    offs.append(period)
                    summary.count("would_type_off")
                continue
            self.ledger.close_period(period["period_id"], "staff_changed")
            self.engine._alert_once(summary, "xt_changed_at_till", period["period_id"], "", period["member_no"])

        # 2. Live codes with no open period: on, adopt, or create.
        ons: list[tuple[str, XtCode]] = []
        creates: list[tuple[XtCode, str]] = []
        adopts: list[tuple[str, XtCode]] = []
        for key, member_codes in sorted(by_member.items()):
            if key in open_keys or key not in book:
                continue
            member_no, member_type = book[key]
            live_codes = sorted((c for c in member_codes if live(c)), key=lambda c: (c.ends_day or date.max, c.name))
            if not live_codes:
                if member_type == xt_type:
                    self.engine._alert_once(summary, "xt_type_without_code", "m:" + key, member_codes[0].name, member_no)
                continue
            code = live_codes[0]
            if member_type in NON_MEMBER_TYPES:
                last = self.ledger.last_period(member_no)
                if last is not None and last["close_reason"] in ("staff_changed", "undone"):
                    summary.count(f"not_moved_after_{last['close_reason']}")  # staff win; an undo is never redone
                    continue
                ons.append((member_no, code))
                summary.count("would_type_on")
            elif member_type == xt_type:
                if key in self._phone_keys(code, matches.get(code.gid)):
                    adopts.append((member_no, code))
                    summary.count("would_adopt")
                else:
                    self.engine._alert_once(summary, "xt_type_not_ours", "m:" + key, code.name, member_no)
        seen_customers: set[str] = set()
        for code in usable:
            person = people.get(code.gid)
            kind, value = matches.get(code.gid, (None, None))
            if (person is None or person.status != "no_till_record" or kind not in PHONE_MATCHES or not live(code)
                    or code.customer_gid in seen_customers):
                continue
            seen_customers.add(code.customer_gid)
            creates.append((code, value[0]))
            summary.count("would_create")

        # 3. Caps (r2 section 5): surge means observe only; per kind; per day.
        if not cfg.create_enabled:
            creates = []
        if len(offs) + len(ons) + len(creates) > cfg.surge_stop_count:
            summary.alert("xt_move_surge")  # far more than an hour's trips: something is wrong upstream
            ac2_ok = False
        capped = 0
        for items, cap in ((offs, cfg.max_off_per_run), (ons, cfg.max_on_per_run), (creates, cfg.max_creates_per_run)):
            capped += max(0, len(items) - cap)
            del items[cap:]
        room = max(0, cfg.max_moves_per_day - self.ledger.moves_on_day(self.today.isoformat()))
        if len(offs) + len(ons) + len(creates) > room:
            capped += len(offs) + len(ons) + len(creates) - room
            offs = offs[:room]
            ons = ons[:max(0, room - len(offs))]
            creates = creates[:max(0, room - len(offs) - len(ons))]
        if ac2_ok:
            # INT-AUT355-004: counted in every run that reached the moves (0
            # included, so the next runs can tell it from a held run); alerted
            # (emailed) only when the backlog grew two runs in a row.
            before = self.ledger.capped_before(self.run_id)
            if capped > before[0] > before[1]:
                summary.alert("moves_capped")
            summary.counts["moves_capped"] = capped

        # 4. AutoCount writes, under the shared lock: ends first, then starts.
        if ac2_ok and (offs or ons or creates or adopts):
            try:
                with self.engine.move_lock():
                    for member_no, code in adopts:  # a ledger fact only: no AutoCount write
                        self.ledger.open_period(member_no=member_no, xt_type=xt_type, origin="adopted", original_type="GUEST",
                                                customer_gid=code.customer_gid, code_gid=code.gid, move_id=None)
                        summary.count("adopted")
                    for period in offs:
                        if sync.member_no_key(period["member_no"]) not in self.saved:
                            self.move_off(period, reason="trip_end", to_type="GUEST")  # owner rule: a trip ends at GUEST
                    for member_no, code in ons:
                        if sync.member_no_key(member_no) not in self.saved:
                            self._move_on(member_no, code)
                    for code, digits in creates:
                        if sync.member_no_key(digits) not in self.saved:
                            self._create(code, digits)
            except _StopMoves:
                pass
            except dl.DirectLocalError as exc:
                _lock_refused(summary, exc)

        # 5. The customer tag, after the moves (not after an unclear one).
        self._tags(codes, live, scope=scope, apply=apply and writes_ok and summary.stopped is None)

    def _tags(self, codes: Mapping[str, XtCode], live: Callable[[XtCode], bool], *, scope: str, apply: bool) -> None:
        cfg, summary, tag = self.config, self.summary, self.config.shopify_customer_tag
        listed: dict[str, tuple[str, ...]] = {}
        live_customers: set[str] = set()
        for code in codes.values():
            if code.customer_gid is None or code.customer_tags is None:
                continue
            listed[code.customer_gid] = code.customer_tags
            if live(code):
                live_customers.add(code.customer_gid)
        # Settle earlier unclear tag writes by this run's read, first. A
        # customer this run did not list stays open (and is not planned below).
        for row in self.ledger.open_tag_writes():
            present = listed.get(row["customer_gid"])
            if present is None:
                self.engine._alert_once(summary, "tag_write_failed", row["write_id"], "")
                continue
            landed = (tag in present) == (row["op"] == "add")
            self.ledger.set_tag_outcome(row["write_id"], DONE if landed else NOT_WRITTEN, "resolved_by_read")
        want = {p["customer_gid"]: p["period_id"] for p in self.ledger.open_periods() if p["customer_gid"] in live_customers}
        plans: list[tuple[str, str, str]] = []
        for gid, present in sorted(listed.items()):
            has = tag in present
            if gid in want and not has:
                plans.append(("add", gid, want[gid]))
            elif gid not in want and has:
                period = self.ledger.conn.execute("SELECT period_id FROM periods WHERE customer_gid = ? ORDER BY rowid DESC LIMIT 1", (gid,)).fetchone()
                if period is None:
                    self.engine._alert_once(summary, "tag_not_ours", "t:" + gid, "")
                    continue
                plans.append(("remove", gid, period["period_id"]))
        for op, _gid, _period in plans:
            summary.count(f"would_tag_{op}")
        if not apply or not cfg.tag_write_enabled or not plans:
            return
        if scope != "customer_write":
            summary.alert("tag_scope_missing")
            return
        if len(plans) > cfg.max_tag_writes_per_run:
            summary.alert("writes_capped")
            plans = plans[:cfg.max_tag_writes_per_run]
        for op, gid, period_id in plans:
            if (self.ledger.root / STOP_FILE).exists():
                summary.stopped = summary.stopped or "stop_file_present"
                summary.alert("stop_file_present")
                return
            mv.check_tag_write(op, gid, tag, tag)  # before the INTENT row
            write_id = self.ledger.add_tag_write(run_id=self.run_id, customer_gid=gid, op=op, tag=tag, period_id=period_id)
            try:
                state, code = self.engine.shopify.set_tag(op, gid, tag)
            except (http.client.HTTPException, OSError):
                state, code = UNCERTAIN, "shopify_transport_unmapped"
            self.ledger.set_tag_outcome(write_id, state, code)
            if state == DONE:
                summary.count("tag_added" if op == "add" else "tag_removed")
            elif state == NOT_WRITTEN:
                summary.count("tag_not_written")
                if code in BUDGET_CODES:
                    return
            else:
                summary.alert("tag_write_failed")
                if state == UNCERTAIN:
                    return


# --------------------------------------------------------------------------
# Digest (read only): the daily health and summary view
# --------------------------------------------------------------------------

_DIGEST_CODE_RE = re.compile(r"^[a-z0-9_:]{1,64}$")


def ledger_digest(root: Path, *, hours: int, now: datetime, config: XtConfig) -> dict[str, Any]:
    """Runs, failures and alert codes over the last ``hours``, open writes,
    capped runs (``capped``) and the latest run's counts. Codes and whole
    numbers only."""

    path = Path(root) / LEDGER_FILE
    if not path.is_file():
        raise dl.DirectLocalError("xt_ledger_missing")
    try:
        conn = tags.open_read_only(path)
    except sqlite3.Error:
        raise dl.DirectLocalError("xt_ledger_unreadable") from None
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in LEDGER_VERSIONS:
            raise dl.DirectLocalError("xt_ledger_not_recognised")
        meta = conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()
        if meta is None:
            raise dl.DirectLocalError("xt_ledger_not_initialised")
        XtLedger._check(meta, config)
        since = dl.ts(now - timedelta(hours=hours))
        completed = unfinished = failed = 0
        alerts: dict[str, int] = {}
        latest: dict[str, Any] = {}
        capped = {"runs": 0, "quiet": 0, "latest": 0}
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
            # PR 517 G2 L4: capped runs, including the ones the quiet rule
            # (INT-AUT355-004) kept from alerting. Only a run that reached the
            # moves records ``moves_capped`` (0 included); held, observe and
            # failed runs record none and are left out, as in capped_before.
            run_counts = stored.get("counts")
            if stored.get("status") == "ok" and isinstance(run_counts, dict) and "moves_capped" in run_counts:
                capped["latest"] = _count(run_counts["moves_capped"])
                if capped["latest"]:
                    capped["runs"] += 1
                    capped["quiet"] += "moves_capped" not in (stored.get("alerts") or [])
        counts = latest.get("counts") if isinstance(latest.get("counts"), dict) else {}
        open_writes = conn.execute("SELECT COUNT(*) FROM code_writes WHERE state IN ('INTENT', 'UNCERTAIN')").fetchone()[0]
        creates = 0
        if version >= 2:
            # Sign-up sync slice S4: AutoCount records this tool created in the
            # window (the member daily summary shows them apart from staff's):
            # DONE creates, and HELD ones the owner released as intended (G2
            # L2: the release opens the period; the move row stays HELD).
            creates = conn.execute("SELECT COUNT(*) FROM type_moves m WHERE m.kind = 'create' AND m.updated_at >= ? AND (m.state = 'DONE' "
                                   "OR (m.state = 'HELD' AND EXISTS (SELECT 1 FROM periods p WHERE p.opened_move_id = m.move_id)))",
                                   (since,)).fetchone()[0]
            open_writes += conn.execute("SELECT COUNT(*) FROM type_moves WHERE state IN ('INTENT', 'UNCERTAIN')").fetchone()[0]
            open_writes += conn.execute("SELECT COUNT(*) FROM tag_writes WHERE state IN ('INTENT', 'UNCERTAIN')").fetchone()[0]
        return {"status": "ok", "command": "digest", "hours": hours, "runs": {"completed": completed, "unfinished": unfinished, "failed": failed},
                "alerts": dict(sorted(alerts.items())), "open_writes": open_writes, "creates": creates, "capped": capped,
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


def build_real_engine(config: XtConfig, ledger: XtLedger, *, environ: Mapping[str, str], apply: bool, ac2_needed: bool = False) -> XtEngine:
    transport = direct.UrllibTransport()
    shopify = XtShopifyClient(
        mutations_enabled=apply and config.shopify_write_enabled, tag_mutations_enabled=apply and config.tag_write_enabled,
        customer_tag=config.shopify_customer_tag, code_phone_enabled=config.code_phone_enabled, shop_domain=config.shopify.shop_domain,
        api_version=config.shopify.api_version, token_provider=token_provider(config.shopify, environ, transport, dl.utc_now),
        transport=transport, timeout=config.http_timeout_seconds,
    )
    source = SqlSource(config)
    ac2 = None
    if ac2_needed or (apply and config.ac2_write_enabled):
        # The AutoCount child signs in only for slice S2 writes and their
        # resolve, release and undo; observe never does.
        env = None
        if config.ac2_credential_target is not None:
            env = sync.load_ac2_credential(config.ac2_credential_target, refused_user_ids=config.ac2_refused_user_ids).child_environment(environ)
        elif config.autocount_book == sync.LIVE_BOOK:
            raise dl.DirectLocalError("ac2_credential_target_unconfigured")
        claims = ledger.root / "claims"
        claims.mkdir(exist_ok=True)
        ac2 = mv.XtBridgeClient(dl.default_bridge_command(mv.BRIDGE_SCRIPT), autocount_book=config.autocount_book, claims=claims,
                                env=env, deadline_seconds=config.write_deadline_seconds)
    return XtEngine(config, ledger, shopify=shopify, ac2=ac2,
                    book=lambda numbers, start, end, **extra: read_book(source, config, numbers=numbers, start=start, end=end,
                                                                         environ=environ, **extra))


COMMANDS = ("check-config", "init", "status", "observe", "apply", "undo-shopify", "digest", "resolve", "release-held", "undo",
            "add-use", "remove-use")
AC2_COMMANDS = ("resolve", "release-held", "undo")
USE_COMMANDS = ("add-use", "remove-use")  # #508


def main(argv: list[str] | None = None, *, engine_factory: Callable[[XtConfig, XtLedger, bool], XtEngine] | None = None,
         clock: Callable[[], datetime] = dl.utc_now, environ: Mapping[str, str] | None = None, transport: Any = None) -> int:
    parser = argparse.ArgumentParser(description="#355: count XT trip codes' in-store uses and strike them off the Shopify code")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--config", required=True)
    parser.add_argument("--hours", type=int, default=24, help="digest only: the last N hours of runs (1-720)")
    parser.add_argument("--max", type=int, default=0, help="undo-shopify, undo: at most N codes or records (1-20)")
    parser.add_argument("--apply", action="store_true", help="release-held, undo, add-use, remove-use: write (default: dry run)")
    parser.add_argument("--move-ref", help="release-held only: the m- ref of one HELD move")
    parser.add_argument("--member-last3", help="release-held only: the last 3 characters of the MemberNo")
    parser.add_argument("--finding", help="release-held only: as_intended or not_as_intended (what the owner saw in AutoCount)")
    parser.add_argument("--code", help="add-use, remove-use: the XT code name (XT-INV...)")
    parser.add_argument("--receipt", help="add-use, remove-use: the till receipt number (DocNo)")
    parser.add_argument("--by", help="add-use, remove-use: the job tag of who ran it (lower case, digits, hyphens; never a name)")
    args = parser.parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        config = load_config(args.config)
        if args.command == "check-config":
            check_type_move_ledger(config)
            _emit(config.summary())
            return 0
        # The write switches are refused before any sign-in, read or ledger write.
        if args.command == "apply" and not config.any_write_enabled:
            raise dl.DirectLocalError("xt_writes_disabled")
        if args.command == "undo-shopify" and not config.shopify_write_enabled:
            raise dl.DirectLocalError("xt_shopify_write_disabled")
        if args.command == "undo" and not config.ac2_write_enabled:
            raise dl.DirectLocalError("xt_ac2_write_disabled")
        if args.command in ("undo-shopify", "undo") and not 1 <= args.max <= 20:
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
            _emit({"status": "busy", "code": exc.code})  # another command of this tool holds the ledger
            return 3 if args.command in USE_COMMANDS else 0  # #508: nothing was added or removed: run it again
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
            # Slice S3 (G2 L1): whether the member core is ready for AutoCount
            # moves, shown whatever the switch (the member core step before
            # the switch checks it here); read only, never a reason to refuse.
            _emit({**ledger.status(config), "member_core_ready": member_core_ready(config, clock())})
            return 0
        apply = args.command in ("apply", "undo-shopify")
        factory = engine_factory or (lambda cfg, led, write: build_real_engine(cfg, led, environ=environ, apply=write,
                                                                              ac2_needed=args.command in AC2_COMMANDS))
        engine = factory(config, ledger, apply)
        if args.command in USE_COMMANDS:
            # #508: a refusal (a failed check, with its reason) exits 2 below.
            use = engine.add_use if args.command == "add-use" else engine.remove_use
            _emit(use(code_name=args.code, receipt=args.receipt, by=args.by, apply=args.apply))
            return 0
        if args.command == "undo-shopify":
            result = engine.undo_shopify(limit=args.max)
            _emit(result)
            return 3 if result["stopped"] else 0
        if args.command in AC2_COMMANDS:
            try:
                if args.command == "resolve":
                    result = engine.resolve()
                elif args.command == "release-held":
                    result = engine.release_held(move_ref=args.move_ref, member_last3=args.member_last3, finding=args.finding, apply=args.apply)
                else:
                    result = engine.undo(limit=args.max, apply=args.apply)
            except dl.DirectLocalHold as exc:
                _emit({"status": "hold", "code": exc.code})
                return 3
            _emit(result)
            return 3 if result.get("alerts") or result.get("stopped") else 0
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
        # INT-AUT355-004: a capped run still exits 3 when its alert is held back.
        return 3 if result["alerts"] or result["stopped"] or result["counts"].get("moves_capped") else 0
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
