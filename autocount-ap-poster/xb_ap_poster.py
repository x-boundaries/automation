"""AutoCount AP poster (#117 lane G1-AP2).

Turns approved supplier invoices into AutoCount Purchase Invoices: a
consignment invoice (Brimag, Hermes) is transferred from the supplier's open
Purchase Consignment lines (PC -> PI), a stock bill from the lines of its goods
receipts (GR -> PI). Runs on the AutoCount VM as a scheduled job.

Inputs and outputs are files in a Drive-synced queue folder (the contract is
in README.md next to this file):
  approved/<row_id>.json  an approved invoice (written by n8n, never edited here)
  undo/<row_id>.json      a request to cancel the row's posted PI
  results/<row_id>.json   the outcome for the approval Sheet (written here)
With `run --status-dir <folder>`, each run also leaves a codes-only
last_run_status.json there for the daily health check.

Safety, in order:
  - dry run is the default: no AutoCount session is opened at all, only
    read-only SELECTs run, and each row gets a DRY_RUN result saying what a
    real run would do;
  - a STOP file in the state folder stops every run (kill switch);
  - the book must be AED_TESTINGAPI, or the live book only with live_ok;
  - per-supplier switch (default off) and from_date (enforced only when the
    supplier is switched on); a stock supplier has a mode: off, dry_run or post;
  - structural guards: MATCH only, totals add up, every line comes from an
    open PC line of the mapped creditor with enough remaining quantity at the
    same unit cost, supplier invoice number not used, marker not used;
  - a stock bill has its own guards (StockSource, STOCK_RETRY): the receipt
    lines it names still read the same and are not billed, their own amounts,
    currency, rate and GST give the bill's totals, and no invoice of the
    supplier has the number in any spelling or looks like the same bill;
  - every write goes through the PowerShell bridge (one operation per
    process, logged in as the poster's own AutoCount user, never sa or an
    ADMINS member) and is read back by SELECT; SQL is the source of truth;
  - every step is appended to audit.jsonl, which is also the ledger that
    makes runs idempotent and recovers from a crash mid-write.

Never prints, logs or stores passwords or supplier invoice numbers in full.
Audit lines hold row ids, AutoCount document numbers and codes; the line that
announces a post also holds its plan (lines, prices, totals), so that a post
interrupted by a crash can be proven. audit.jsonl stays in the private state
folder.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, ClassVar, Iterable, Iterator, Mapping

SETTINGS_SCHEMA = "xb.ap_poster.settings.v1"
APPROVED_SCHEMA = "xb.ap_posting.approved.v1"  # a consignment invoice
STOCK_APPROVED_SCHEMA = "xb.ap_posting.approved.v3"  # a stock bill (v2 is an expense bill, which this poster does not post)
UNDO_SCHEMA = "xb.ap_posting.undo.v1"
RESULT_SCHEMA = "xb.ap_posting.result.v1"
AUDIT_SCHEMA = "xb.ap_poster.audit.v1"

# A HELD result says whether the poster tries the same approval again by itself (the one source of truth the
# approval workflow reads): "auto" for a guard hold (checked again on every run, posted once the cause is fixed),
# "new_tick" when this approval is never tried again (AutoCount or the bridge refused it, or its file changed
# after the tick): only a new Approve tick, with a new approved_at, tries again. Stock bills have a third answer,
# "by_hand": never tried again for this approval either, and staff are expected to key the invoice themselves.
RETRY_AUTO = "auto"
RETRY_NEW_TICK = "new_tick"
RETRY_BY_HAND = "by_hand"

# A refused AutoCount login (no free licence seat, a wrong password, an inactive user: the member adapter turns
# each into the one code below, at the bridge step Bridge.Login) is the STOP class LOGIN_REFUSED: the run makes
# no further AutoCount call, keeps every approval and undo (retry "auto"), and AutoCount is tried again only by
# a run that starts in the night window, at most once a night (G0 plan 15 Dec 2026, 4.1-4.2).
LOGIN_REFUSED = "ac2_login_refused"
LOGIN_STEP = "Bridge.Login"
LOGIN_FAILED_CODE = "autocount_session_initialization_failed"
# The bridge steps up to and including the login; an answer from any later step passed the login.
PRE_LOGIN_STEPS = frozenset({"Bridge.Pins", "Bridge.Resolver", LOGIN_STEP})
SGT = timezone(timedelta(hours=8))
NIGHT_WINDOW_HOUR = 0  # runs that start 00:00-00:59 SGT (the task runs at 00:05, 00:20, 00:35, 00:50)
RUN_BUDGET = "run_budget"

TEST_BOOK = "AED_TESTINGAPI"
LIVE_BOOK = "AED_XBOUNDARIES"
ALLOWED_BOOKS = (TEST_BOOK, LIVE_BOOK)
DEFAULT_FROM_DATE = "2027-01-01"
PC_DOC_TYPE = "PG"  # Purchase Consignment in this AutoCount build (VM r3 report)
GR_DOC_TYPE = "GR"  # Goods Receipt

# Stock bills (kind stock_pi)
LOCAL_CURRENCY = "SGD"
GST_TAX_CODE = "TX"  # the code every line carries when the supplier charges GST
TAX_NONE, TAX_ADDED, TAX_INCLUDED = TAX_TREATMENTS = ("none", "added", "included")
STOCK_MODES = ("off", "dry_run", "post")
CHARGE_KINDS = ("freight", "other", "discount")
SAME_BILL_DAYS = 60  # a live invoice of the supplier with the same total, dated within this many days, may be the same bill
NO_CENTS = ("JPY", "KRW", "VND")  # the same list and limits as the stock bill check
CENT = Decimal("0.01")


def bill_limit(currency: str) -> Decimal:
    """How far a bill and AutoCount may differ and still be a rounding: 5 cents, or 5 in a currency without cents."""
    return Decimal(5) if currency in NO_CENTS else Decimal("0.05")


ROW_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{7,63}\Z")
SUPPLIER_KEY_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,31}\Z")
PRINTABLE_RE = re.compile(r"\A[\x20-\x7e]*\Z")
INVOICE_NO_RE = re.compile(r"\A[\x21-\x7e](?:[\x20-\x7e]{0,28}[\x21-\x7e])?\Z")  # 30 characters: AutoCount's PI.SupplierInvoiceNo
FILE_INVOICE_NO_RE = re.compile(r"\A[\x21-\x7e](?:[\x20-\x7e]{0,38}[\x21-\x7e])?\Z")  # what the approval workflow takes: over 30 is read, then held
ITEM_CODE_RE = re.compile(r"\A[\x21-\x7e](?:[\x20-\x7e]{0,28}[\x21-\x7e])?\Z")
CODE_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9 ._/-]{0,29}\Z")
QTY_RE = re.compile(r"\A[0-9]{1,9}(?:\.[0-9]{1,4})?\Z")
MONEY_RE = re.compile(r"\A[0-9]{1,9}(?:\.[0-9]{1,2})?\Z")
SIGNED_MONEY_RE = re.compile(r"\A-?[0-9]{1,9}(?:\.[0-9]{1,2})?\Z")
RECEIPT_PRICE_RE = re.compile(r"\A[0-9]{1,9}(?:\.[0-9]{1,8})?\Z")  # AutoCount keeps 8 decimals
CURRENCY_RE = re.compile(r"\A[A-Z]{3}\Z")
CHECK_ID_RE = re.compile(r"\Ac-[0-9a-f]{16}\Z")
SHA_RE = re.compile(r"\A[0-9a-f]{64}\Z")
DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
CRED_TARGET_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,127}\Z")
AC2_USER_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
DOC_NO_RE = re.compile(r"\A[\x21-\x7e]{1,30}\Z")
BRIDGE_CODE_RE = re.compile(r"\A[a-z0-9_]{1,64}\Z")
# What the bridge may say about a failed call, each kept only when it matches:
# type and call names, an assembly name or bare file name, an HRESULT.
_TYPE_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_.+`]{0,119}\Z")
_STEP_NAME_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9_.]{0,79}\Z")
BRIDGE_DETAIL_RES = {
    "step": _STEP_NAME_RE,
    # The bridge script line that threw an error that is not one of its codes: file name and line number.
    "at": re.compile(r"\A[A-Za-z0-9_.-]{1,64}:[0-9]{1,6}\Z"),
    "exception_type": _TYPE_NAME_RE,
    "call": _STEP_NAME_RE,
    "load_exception_type": _TYPE_NAME_RE,
    "assembly": re.compile(r"\A[A-Za-z0-9_][A-Za-z0-9_.,= -]{0,159}\Z"),
    "hresult": re.compile(r"\A0x[0-9A-F]{8}\Z"),
    "inner_exception_type": _TYPE_NAME_RE,
    # transfer_result_mismatch: the field and plan line (from 1) that differ, or the row counts. Never values.
    "check_field": re.compile(r"\A(?:row_count|FromDocType|FromDocNo|FromDocDtlKey|ItemCode|Qty|UnitPrice|UOM|TaxCode"
                              r"|CurrencyCode|CurrencyRate|InclusiveTax|Tax|FinalTotal)\Z"),
    "check_problem": re.compile(r"\A(?:empty|unreadable|differs)\Z"),
    "check_line": re.compile(r"\A[1-9][0-9]{0,2}\Z"),
    "rows_found": re.compile(r"\A[0-9]{1,4}\Z"),
    "rows_expected": re.compile(r"\A[1-9][0-9]{0,2}\Z"),
    # an AutoCount refusal: which fixed hint names its message matched (the message itself never leaves the bridge)
    "refusal_hints": re.compile(r"\A(?:none|(?:supplier_invoice_no|duplicate|cancelled|period_closed|access_right|credit_limit|quantity|stock|date)"
                                r"(?:,(?:supplier_invoice_no|duplicate|cancelled|period_closed|access_right|credit_limit|quantity|stock|date)){0,8})\Z"),
}

MONEY_TOLERANCE = Decimal("0.01")
TOTAL_TOLERANCE = Decimal("0.05")
MAX_LINES = 400  # must equal XbApMaxLines in ac2_ap_poster_bridge.ps1
MAX_CHARGES = 20  # must equal XbApMaxCharges there
BRIDGE_ASSEMBLIES = ("AutoCount.dll", "AutoCount.Invoicing.dll", "AutoCount.Purchase.dll")

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_ATTENTION = 2
EXIT_STOPPED = 3
EXIT_LOCKED = 4

# The codes-only status file a `run --status-dir <folder>` leaves for the daily health check (G0 plan 15 Dec 2026,
# 4.4). Closed keys and codes and counts only: never a row id, supplier, invoice number, amount or path. The
# shared example is tests/fixtures/ap_poster_status.fake.fixture.
STATUS_SCHEMA = "xb.ap_poster.status.v1"
UNEXPECTED_ERROR = "unexpected_error"  # the ledger code for a run that ended on an unexpected error
# What a value that nobody foresaw raises (an empty quantity, a date outside the calendar). It holds that one bill, or
# marks that one read-back; an error of the database or the bridge (PosterError and all others) still ends the run.
UNFORESEEN_VALUE = (ArithmeticError, AttributeError, LookupError, TypeError, ValueError)
NOT_JUDGED = "bill_cannot_be_judged"
STATUS_NAME = "last_run_status.json"
STATUS_KEYS = ("schema", "finished_at", "book_live", "dry_run", "exit", "result", "attention", "login_hold", "rows")
# result by exit code; "failed" when the run itself failed (run_failed, an unreadable audit, a crash)
STATUS_RESULTS = {"ok": (EXIT_OK,), "attention": (EXIT_ATTENTION,), "stopped": (EXIT_STOPPED,), "locked": (EXIT_LOCKED,),
                  "failed": (EXIT_USAGE, EXIT_ATTENTION)}
# The attention codes the run names on its own (each counted by how often the run raised it); any other code,
# such as a bridge error code or an unreadable queue file's code, is counted under "unknown" (default-deny).
STATUS_ATTENTION_CODES = (
    LOGIN_REFUSED, "run_failed", "readback_mismatch", "undo_readback_mismatch", "posted_after_bridge_error", "more_than_one_pi_with_marker",
    "post_recovered_after_crash", "cancel_recovered_after_crash", "bridge_no_answer", "bridge_timeout", "bridge_output_unreadable",
    "post_unconfirmed", "autocount_build_not_qualified", "undo_failed", "undo_pi_not_ours", "undo_waiting_dry_run",
)
STATUS_UNKNOWN = "unknown"
STATUS_ROW_KEYS = ("held_auto", "held_new_tick", "waiting_login", "posted_24h", "dry_run")
STATUS_LINES = ("written", "status_dir_invalid", "write_failed", "internal_error")  # the one stderr line a status write leaves
STATUS_FINISHED_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00\Z")
STATUS_COUNT_MAX = 10 ** 6


class PosterError(Exception):
    """A closed failure code; the message is the code and nothing else."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

_SETTINGS_KEYS = {"schema", "book", "live_ok", "dry_run", "from_date", "max_posts_per_run", "run_budget_seconds", "queue_root", "state_root", "ac2",
                  "sql", "suppliers", "stock_suppliers", "max_stock_posts_per_run"}
_AC2_KEYS = {"assembly_root", "server", "credential_target", "assembly_pins", "bridge_timeout_seconds", "expected_rights"}
CMD_ID_RE = re.compile(r"\A[A-Za-z0-9_.\-]{1,100}\Z")
USER_ID_RE = re.compile(r"\A[A-Za-z0-9_.\-]{1,50}\Z")
_SQL_KEYS = {"server", "odbc_driver", "encrypt", "trust_server_certificate", "query_timeout_seconds", "identity"}
# Who the SQL reads connect as (the same block as the extracts' readers): the task's Windows login, or a SQL login
# whose password is a Windows Credential Manager entry. sa is never allowed; sysadmin or db_owner only when
# allow_privileged_identity is true.
_SQL_IDENTITY_KEYS = {"auth_mode", "sql_login", "credential_target", "allow_privileged_identity"}
SQL_AUTH_MODES = ("windows_integrated", "sql_login")
SQL_LOGIN_RE = re.compile(r"\A[A-Za-z0-9_.-]{1,128}\Z")
_SUPPLIER_KEYS = {"enabled", "creditor_code", "tax_code", "description"}
_STOCK_SUPPLIER_KEYS = {"mode", "creditor_code", "from_date", "tax_treatment", "freight_item", "other_charge_item", "description"}


@dataclass(frozen=True)
class SupplierSettings:
    key: str
    enabled: bool
    creditor_code: str
    tax_code: str | None
    description: str

    @property
    def dry_run(self) -> bool:
        return not self.enabled


@dataclass(frozen=True)
class StockSupplier:
    """A supplier whose stock bills the poster may handle. `mode` off: every bill is held; dry_run: the bill is
    judged and the answer says what would happen; post: it is posted."""

    key: str
    mode: str
    creditor_code: str
    from_date: date
    tax_treatment: str
    charge_items: Mapping[str, str | None]  # which non-stock item carries a charge of this kind; None: such a bill is held
    description: str

    @property
    def enabled(self) -> bool:
        return self.mode == "post"

    @property
    def dry_run(self) -> bool:
        return self.mode == "dry_run"


@dataclass(frozen=True)
class Settings:
    book: str
    live_ok: bool
    dry_run: bool
    from_date: date
    max_posts_per_run: int
    run_budget_seconds: int
    queue_root: Path
    state_root: Path
    ac2: Mapping[str, Any]
    sql: Mapping[str, Any]
    suppliers: Mapping[str, SupplierSettings]
    stock_suppliers: Mapping[str, StockSupplier] = field(default_factory=dict)
    max_stock_posts_per_run: int = 1

    @property
    def writes_possible(self) -> bool:
        return not self.dry_run and any(s.enabled for s in (*self.suppliers.values(), *self.stock_suppliers.values()))

    def summary(self) -> dict[str, Any]:
        return {
            "book": self.book, "live_ok": self.live_ok, "dry_run": self.dry_run, "from_date": self.from_date.isoformat(),
            "max_posts_per_run": self.max_posts_per_run, "run_budget_seconds": self.run_budget_seconds,
            "sql_identity": {"auth_mode": self.sql["identity"]["auth_mode"], "sql_login": mask(self.sql["identity"]["sql_login"]),
                             "allow_privileged_identity": self.sql["identity"]["allow_privileged_identity"]},
            "suppliers": {k: {"enabled": s.enabled, "creditor_code": mask(s.creditor_code), "tax_code": s.tax_code} for k, s in sorted(self.suppliers.items())},
            "max_stock_posts_per_run": self.max_stock_posts_per_run,
            "stock_suppliers": {k: {"mode": s.mode, "creditor_code": mask(s.creditor_code), "from_date": s.from_date.isoformat(),
                                    "tax_treatment": s.tax_treatment, "charge_items": dict(s.charge_items)}
                                for k, s in sorted(self.stock_suppliers.items())},
            "assembly_pins": sorted(self.ac2.get("assembly_pins") or {}),
        }


def _bool(value: Any, code: str) -> bool:
    if not isinstance(value, bool):
        raise PosterError(code)
    return value


def _int(value: Any, code: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PosterError(code)
    return value


def _text(value: Any, code: str, max_len: int = 260) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_len or not PRINTABLE_RE.match(value):
        raise PosterError(code)
    return value


def _iso_date(value: Any, code: str) -> date:
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise PosterError(code)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise PosterError(code) from None


def parse_ac2(ac2: Any, assemblies: Iterable[str]) -> dict[str, Any]:
    """The settings' ac2 block; pins may name only the bridge's own assemblies. Shared with the item probe."""

    if not isinstance(ac2, dict) or set(ac2) - _AC2_KEYS:
        raise PosterError("settings_ac2_keys_invalid")
    ac2 = dict(ac2)
    _text(ac2.get("assembly_root"), "settings_ac2_assembly_root_invalid")
    _text(ac2.get("server"), "settings_ac2_server_invalid", 128)
    target = ac2.get("credential_target")
    if not isinstance(target, str) or not CRED_TARGET_RE.match(target):
        raise PosterError("settings_ac2_credential_target_invalid")
    pins = ac2.get("assembly_pins", {})
    if not isinstance(pins, dict) or set(pins) - set(assemblies) or not all(isinstance(v, str) and SHA_RE.match(v) for v in pins.values()):
        raise PosterError("settings_ac2_assembly_pins_invalid")
    ac2["assembly_pins"] = dict(pins)
    ac2["bridge_timeout_seconds"] = _int(ac2.get("bridge_timeout_seconds", 300), "settings_ac2_bridge_timeout_invalid", 30, 1800)
    # The AutoCount rights (CmdIDs) the posting user must hold exactly; read by check-rights.
    rights = ac2.get("expected_rights", [])
    if (not isinstance(rights, list) or not all(isinstance(r, str) and CMD_ID_RE.match(r) for r in rights)
            or len({r.upper() for r in rights}) != len(rights)):
        raise PosterError("settings_ac2_expected_rights_invalid")
    ac2["expected_rights"] = list(rights)
    return ac2


def parse_sql(sql: Any) -> dict[str, Any]:
    """The settings' sql block. Shared with the item probe."""

    if not isinstance(sql, dict) or set(sql) - _SQL_KEYS:
        raise PosterError("settings_sql_keys_invalid")
    sql = {"encrypt": False, "trust_server_certificate": True, "query_timeout_seconds": 60, **sql}
    _text(sql.get("server"), "settings_sql_server_invalid", 128)
    _text(sql.get("odbc_driver"), "settings_sql_odbc_driver_invalid", 128)
    _bool(sql["encrypt"], "settings_sql_encrypt_invalid")
    _bool(sql["trust_server_certificate"], "settings_sql_trust_server_certificate_invalid")
    _int(sql["query_timeout_seconds"], "settings_sql_query_timeout_invalid", 1, 600)
    sql["identity"] = _sql_identity(sql.get("identity", {}))
    return sql


def parse_settings(value: Any) -> Settings:
    """Default-deny reader: unknown keys, wrong types and unsafe combinations
    are refused with a fixed code."""

    if not isinstance(value, dict) or set(value) - _SETTINGS_KEYS:
        raise PosterError("settings_keys_invalid")
    if value.get("schema") != SETTINGS_SCHEMA:
        raise PosterError("settings_schema_invalid")
    book = value.get("book")
    if book not in ALLOWED_BOOKS:
        raise PosterError("settings_book_not_allowed")
    live_ok = _bool(value.get("live_ok", False), "settings_live_ok_invalid")
    if book == LIVE_BOOK and not live_ok:
        raise PosterError("settings_live_book_needs_live_ok")
    if book != LIVE_BOOK and live_ok:
        raise PosterError("settings_live_ok_only_for_live_book")
    dry_run = _bool(value.get("dry_run", True), "settings_dry_run_invalid")
    from_date = _iso_date(value.get("from_date", DEFAULT_FROM_DATE), "settings_from_date_invalid")
    max_posts = _int(value.get("max_posts_per_run", 10), "settings_max_posts_per_run_invalid", 1, 50)
    # No new AutoCount call after this many seconds of a run, so a run started at :05 ends before member sync's :15.
    run_budget = _int(value.get("run_budget_seconds", 240), "settings_run_budget_seconds_invalid", 60, 840)
    queue_root = Path(_text(value.get("queue_root"), "settings_queue_root_invalid"))
    state_root = Path(_text(value.get("state_root"), "settings_state_root_invalid"))

    ac2 = parse_ac2(value.get("ac2"), BRIDGE_ASSEMBLIES)
    sql = parse_sql(value.get("sql"))

    raw_suppliers = value.get("suppliers")
    if not isinstance(raw_suppliers, dict) or not raw_suppliers:
        raise PosterError("settings_suppliers_invalid")
    suppliers: dict[str, SupplierSettings] = {}
    creditors: set[str] = set()
    for key, raw in raw_suppliers.items():
        if not isinstance(key, str) or not SUPPLIER_KEY_RE.match(key) or not isinstance(raw, dict) or set(raw) - _SUPPLIER_KEYS:
            raise PosterError("settings_supplier_invalid")
        enabled = _bool(raw.get("enabled", False), "settings_supplier_enabled_invalid")
        creditor = raw.get("creditor_code")
        if not isinstance(creditor, str) or not CODE_RE.match(creditor):
            raise PosterError("settings_supplier_creditor_code_invalid")
        if creditor.casefold() in creditors:
            raise PosterError("settings_supplier_creditor_code_duplicate")
        creditors.add(creditor.casefold())
        tax_code = raw.get("tax_code")
        if tax_code is not None and (not isinstance(tax_code, str) or not CODE_RE.match(tax_code)):
            raise PosterError("settings_supplier_tax_code_invalid")
        description = _text(raw.get("description", "Consignment invoice"), "settings_supplier_description_invalid", 80)
        suppliers[key] = SupplierSettings(key, enabled, creditor, tax_code, description)

    settings = Settings(book, live_ok, dry_run, from_date, max_posts, run_budget, queue_root, state_root, ac2, sql, suppliers,
                        parse_stock_suppliers(value.get("stock_suppliers", {})),
                        _int(value.get("max_stock_posts_per_run", 1), "settings_max_stock_posts_per_run_invalid", 1, 50))
    if settings.writes_possible and set(ac2["assembly_pins"]) != set(BRIDGE_ASSEMBLIES):
        raise PosterError("settings_ac2_assembly_pins_required")
    return settings


def parse_stock_suppliers(raw_suppliers: Any) -> dict[str, StockSupplier]:
    if not isinstance(raw_suppliers, dict):
        raise PosterError("settings_stock_suppliers_invalid")
    suppliers: dict[str, StockSupplier] = {}
    for key, raw in raw_suppliers.items():
        if not isinstance(key, str) or not SUPPLIER_KEY_RE.match(key) or not isinstance(raw, dict) or set(raw) - _STOCK_SUPPLIER_KEYS:
            raise PosterError("settings_stock_supplier_invalid")
        mode = raw.get("mode", "off")
        if mode not in STOCK_MODES:
            raise PosterError("settings_stock_supplier_mode_invalid")
        creditor = raw.get("creditor_code")
        if not isinstance(creditor, str) or not CODE_RE.match(creditor):
            raise PosterError("settings_stock_supplier_creditor_code_invalid")
        if any(_norm(creditor) == _norm(s.creditor_code) for s in suppliers.values()):
            raise PosterError("settings_stock_supplier_creditor_code_duplicate")
        treatment = raw.get("tax_treatment")
        if treatment not in TAX_TREATMENTS:
            raise PosterError("settings_stock_supplier_tax_treatment_invalid")
        items = {"freight": raw.get("freight_item"), "other": raw.get("other_charge_item")}
        if any(item is not None and (not isinstance(item, str) or not ITEM_CODE_RE.match(item)) for item in items.values()):
            raise PosterError("settings_stock_supplier_charge_item_invalid")
        suppliers[key] = StockSupplier(key, mode, creditor, _iso_date(raw.get("from_date"), "settings_stock_supplier_from_date_invalid"), treatment, items,
                                       _text(raw.get("description", "Supplier invoice"), "settings_stock_supplier_description_invalid", 80))
    return suppliers


def _sql_identity(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - _SQL_IDENTITY_KEYS:
        raise PosterError("settings_sql_identity_keys_invalid")
    mode = raw.get("auth_mode", "windows_integrated")
    if mode not in SQL_AUTH_MODES:
        raise PosterError("settings_sql_auth_mode_invalid")
    allow = _bool(raw.get("allow_privileged_identity", False), "settings_sql_allow_privileged_identity_invalid")
    login, target = raw.get("sql_login"), raw.get("credential_target")
    if mode == "sql_login":
        if not isinstance(login, str) or not SQL_LOGIN_RE.match(login):
            raise PosterError("settings_sql_login_invalid")
        if login.casefold() == "sa":
            raise PosterError("settings_sql_login_sa_refused")
        if not isinstance(target, str) or not CRED_TARGET_RE.match(target):
            raise PosterError("settings_sql_credential_target_invalid")
    elif login is not None or target is not None:
        raise PosterError("settings_sql_identity_invalid")  # only used with auth_mode sql_login
    return {"auth_mode": mode, "sql_login": login, "credential_target": target, "allow_privileged_identity": allow}


def load_settings(path: str | Path) -> Settings:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise PosterError("settings_unreadable") from None
    return parse_settings(raw)


def mask(value: str | None) -> str:
    """Only the last three characters are ever shown."""

    if not value:
        return ""
    return "*" * max(len(value) - 3, 3) + value[-3:]


# --------------------------------------------------------------------------
# Queue files (the contract with the approval workflow)
# --------------------------------------------------------------------------


def canonical_bytes(value: Any) -> bytes:
    """Keys sorted at every level, no whitespace, UTF-8, non-ASCII kept."""

    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dec(value: Any, pattern: re.Pattern[str], code: str) -> Decimal:
    if not isinstance(value, str) or not pattern.match(value):
        raise PosterError(code)
    try:
        return Decimal(value)
    except InvalidOperation:
        raise PosterError(code) from None


@dataclass(frozen=True)
class InvoiceLine:
    item_code: str
    qty: Decimal
    unit_cost: Decimal


@dataclass(frozen=True)
class Approval:
    row_id: str
    approved_at: str
    payload_sha256: str
    supplier: str
    invoice_no: str
    invoice_date: date
    check_result: str
    currency: str
    lines: tuple[InvoiceLine, ...]
    subtotal: Decimal
    tax: Decimal
    total: Decimal
    kind: ClassVar[str] = "consignment"
    withdrawn: ClassVar[bool] = False

    @property
    def key(self) -> str:
        return f"{self.row_id}@{self.approved_at}"


@dataclass(frozen=True)
class StockLine:
    """A receipt line that the bill bills, as AutoCount had it when the bill was checked. The three receipt fields are
    all None for a line of the bill that the check found on no receipt."""

    receipt_no: str | None
    receipt_key: int | None
    line_key: int | None
    item_code: str
    uom: str
    qty: Decimal
    unit_price: Decimal


@dataclass(frozen=True)
class Charge:
    kind: str
    amount: Decimal


@dataclass(frozen=True)
class StockApproval:
    row_id: str
    approved_at: str
    payload_sha256: str
    check_id: str
    supplier: str
    creditor_code: str
    invoice_no: str
    invoice_date: date
    currency: str
    tax_treatment: str
    item_match: str
    lines: tuple[StockLine, ...]
    charges: tuple[Charge, ...]
    goods_total: Decimal
    charges_total: Decimal
    tax_total: Decimal
    total: Decimal
    withdrawn: bool
    kind: ClassVar[str] = "stock_pi"

    @property
    def key(self) -> str:
        return f"{self.row_id}@{self.approved_at}"


_APPROVED_KEYS = {"schema", "row_id", "approved_at", "payload", "payload_sha256"}
_PAYLOAD_KEYS = {"supplier", "creditor_name", "invoice_no", "invoice_date", "due_date", "currency", "check_result", "lines", "subtotal", "tax", "total",
                 "pdf_sha256", "drive_link"}
_LINE_KEYS = {"item_code", "description", "qty", "unit_cost"}
_UNDO_KEYS = {"schema", "row_id", "requested_at"}


def _timestamp(value: Any, code: str) -> str:
    if not isinstance(value, str) or len(value) > 40:
        raise PosterError(code)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise PosterError(code) from None
    if parsed.tzinfo is None:
        raise PosterError(code)
    return value


def _approved_envelope(raw: Mapping[str, Any], file_row_id: str) -> tuple[str, dict[str, Any]]:
    """What every approved file has: (approved_at, payload), with the row id and the payload's hash proven."""

    if raw["row_id"] != file_row_id:
        raise PosterError("approval_row_id_mismatch")
    approved_at = _timestamp(raw["approved_at"], "approval_approved_at_invalid")
    payload = raw["payload"]
    if not isinstance(raw["payload_sha256"], str) or not SHA_RE.match(raw["payload_sha256"]):
        raise PosterError("approval_payload_sha256_invalid")
    if not isinstance(payload, dict) or sha256_hex(canonical_bytes(payload)) != raw["payload_sha256"]:
        raise PosterError("approval_payload_sha256_mismatch")
    return approved_at, payload


def parse_approved(raw: Any, file_row_id: str) -> Approval | StockApproval:
    """Validates an approved file. Every failure is one fixed code."""

    if isinstance(raw, dict) and raw.get("schema") == STOCK_APPROVED_SCHEMA:
        return parse_stock_approved(raw, file_row_id)
    if not isinstance(raw, dict) or set(raw) != _APPROVED_KEYS or raw["schema"] != APPROVED_SCHEMA:
        raise PosterError("approval_shape_invalid")
    approved_at, payload = _approved_envelope(raw, file_row_id)
    if set(payload) - _PAYLOAD_KEYS or not {"supplier", "invoice_no", "invoice_date", "currency", "check_result", "lines", "subtotal", "tax", "total"} <= set(payload):
        raise PosterError("approval_payload_keys_invalid")
    supplier = payload["supplier"]
    if not isinstance(supplier, str) or not SUPPLIER_KEY_RE.match(supplier):
        raise PosterError("approval_supplier_invalid")
    invoice_no = payload["invoice_no"]
    if not isinstance(invoice_no, str) or not FILE_INVOICE_NO_RE.match(invoice_no):
        raise PosterError("approval_invoice_no_invalid")
    invoice_date = _iso_date(payload["invoice_date"], "approval_invoice_date_invalid")
    if payload.get("due_date") is not None:
        _iso_date(payload["due_date"], "approval_due_date_invalid")
    if payload["currency"] not in ("SGD",):
        raise PosterError("approval_currency_not_sgd")
    if not isinstance(payload["check_result"], str):
        raise PosterError("approval_check_result_invalid")
    for optional in ("creditor_name", "drive_link"):
        if optional in payload and payload[optional] is not None and (not isinstance(payload[optional], str) or len(payload[optional]) > 300):
            raise PosterError(f"approval_{optional}_invalid")
    if "pdf_sha256" in payload and (not isinstance(payload["pdf_sha256"], str) or not SHA_RE.match(payload["pdf_sha256"])):
        raise PosterError("approval_pdf_sha256_invalid")
    raw_lines = payload["lines"]
    if not isinstance(raw_lines, list) or not 1 <= len(raw_lines) <= MAX_LINES:
        raise PosterError("approval_lines_invalid")
    lines = []
    for raw_line in raw_lines:
        if not isinstance(raw_line, dict) or set(raw_line) - _LINE_KEYS or not {"item_code", "qty", "unit_cost"} <= set(raw_line):
            raise PosterError("approval_line_invalid")
        code = raw_line["item_code"]
        if not isinstance(code, str) or not ITEM_CODE_RE.match(code):
            raise PosterError("approval_line_item_code_invalid")
        if "description" in raw_line and (not isinstance(raw_line["description"], str) or len(raw_line["description"]) > 200):
            raise PosterError("approval_line_description_invalid")
        qty = _dec(raw_line["qty"], QTY_RE, "approval_line_qty_invalid")
        if qty <= 0:
            raise PosterError("approval_line_qty_invalid")
        unit_cost = _dec(raw_line["unit_cost"], QTY_RE, "approval_line_unit_cost_invalid")
        lines.append(InvoiceLine(code, qty, unit_cost))
    subtotal = _dec(payload["subtotal"], MONEY_RE, "approval_subtotal_invalid")
    tax = _dec(payload["tax"], MONEY_RE, "approval_tax_invalid")
    total = _dec(payload["total"], MONEY_RE, "approval_total_invalid")
    return Approval(file_row_id, approved_at, raw["payload_sha256"], supplier, invoice_no, invoice_date, payload["check_result"], payload["currency"],
                    tuple(lines), subtotal, tax, total)


_STOCK_APPROVED_KEYS = _APPROVED_KEYS | {"kind", "check_id"}
_STOCK_PAYLOAD_KEYS = {"supplier", "creditor_code", "invoice_no", "invoice_date", "currency", "tax_treatment", "item_match", "lines", "charges", "goods_total",
                       "charges_total", "tax_total", "total"}
_STOCK_LINE_KEYS = {"receipt_no", "receipt_key", "line_key", "item_code", "uom", "qty", "unit_price"}
_STOCK_FILE_LINES = 2000  # what a file may hold; more than MAX_LINES is held with its own reason, for staff to key


def _pattern(value: Any, pattern: re.Pattern[str], code: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise PosterError(code)
    return value


def _choice(value: Any, choices: Iterable[str], code: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise PosterError(code)
    return value


def _stock_line(raw: Any) -> StockLine:
    if not isinstance(raw, dict) or set(raw) != _STOCK_LINE_KEYS:
        raise PosterError("approval_line_invalid")
    source = (raw["receipt_no"], raw["receipt_key"], raw["line_key"])
    if source != (None, None, None):
        _pattern(source[0], DOC_NO_RE, "approval_line_invalid")
        for key in source[1:]:
            _int(key, "approval_line_invalid", 1, 2 ** 63 - 1)
    _pattern(raw["item_code"], ITEM_CODE_RE, "approval_line_item_code_invalid")
    _pattern(raw["uom"], CODE_RE, "approval_line_uom_invalid")
    qty = _dec(raw["qty"], RECEIPT_PRICE_RE, "approval_line_qty_invalid")
    if qty <= 0:
        raise PosterError("approval_line_qty_invalid")
    return StockLine(*source, raw["item_code"], raw["uom"], qty, _dec(raw["unit_price"], RECEIPT_PRICE_RE, "approval_line_unit_price_invalid"))


def parse_stock_approved(raw: Mapping[str, Any], file_row_id: str) -> StockApproval:
    """Validates the shape of a stock bill's approved file. What the bill says is judged by StockSource.evaluate."""

    if set(raw) != _STOCK_APPROVED_KEYS or raw["kind"] != StockApproval.kind:
        raise PosterError("approval_shape_invalid")
    check_id = _pattern(raw["check_id"], CHECK_ID_RE, "approval_check_id_invalid")
    approved_at, payload = _approved_envelope(raw, file_row_id)
    if set(payload) - {"withdrawn"} != _STOCK_PAYLOAD_KEYS:
        raise PosterError("approval_payload_keys_invalid")
    withdrawn = _bool(payload.get("withdrawn", False), "approval_withdrawn_invalid")
    number = payload["invoice_no"]
    if not isinstance(number, str) or not 1 <= len(number) <= 100 or number != number.strip() or not PRINTABLE_RE.match(number):
        raise PosterError("approval_invoice_no_invalid")
    if not isinstance(payload["lines"], list) or not 1 <= len(payload["lines"]) <= _STOCK_FILE_LINES:
        raise PosterError("approval_lines_invalid")
    lines = tuple(_stock_line(line) for line in payload["lines"])
    keys = [line.line_key for line in lines if line.line_key is not None]
    if len(set(keys)) != len(keys):
        raise PosterError("approval_line_twice")
    if not isinstance(payload["charges"], list) or len(payload["charges"]) > MAX_CHARGES \
            or not all(isinstance(c, dict) and set(c) == {"kind", "amount"} and c["kind"] in CHARGE_KINDS for c in payload["charges"]):
        raise PosterError("approval_charges_invalid")
    charges = tuple(Charge(c["kind"], _dec(c["amount"], MONEY_RE, "approval_charges_invalid")) for c in payload["charges"])
    amounts = [_dec(payload[name], SIGNED_MONEY_RE, "approval_amounts_invalid") for name in ("goods_total", "charges_total", "tax_total", "total")]
    return StockApproval(file_row_id, approved_at, raw["payload_sha256"], check_id, _pattern(payload["supplier"], SUPPLIER_KEY_RE, "approval_supplier_invalid"),
                         _pattern(payload["creditor_code"], CODE_RE, "approval_creditor_code_invalid"), number,
                         _iso_date(payload["invoice_date"], "approval_invoice_date_invalid"),
                         _pattern(payload["currency"], CURRENCY_RE, "approval_currency_invalid"),
                         _choice(payload["tax_treatment"], TAX_TREATMENTS, "approval_tax_treatment_invalid"),
                         _choice(payload["item_match"], ("exact", "style"), "approval_item_match_invalid"), lines, charges, *amounts, withdrawn)


@dataclass(frozen=True)
class UndoRequest:
    row_id: str
    requested_at: str

    @property
    def key(self) -> str:
        return f"{self.row_id}@{self.requested_at}"


def parse_undo(raw: Any, file_row_id: str) -> UndoRequest:
    if not isinstance(raw, dict) or set(raw) != _UNDO_KEYS or raw["schema"] != UNDO_SCHEMA:
        raise PosterError("undo_shape_invalid")
    if raw["row_id"] != file_row_id:
        raise PosterError("undo_row_id_mismatch")
    return UndoRequest(file_row_id, _timestamp(raw["requested_at"], "undo_requested_at_invalid"))


SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"  # holds the exporters' Drive-safe writer
WRITE_TAG = "write"  # the writer's temp beside a file is ".<name>.write.tmp"


def drive_writer() -> Any:
    """The exporters' Drive-safe writer (scripts/autocount_stock_balance_hourly.py: publish_verified), loaded only
    when a file is written to a Drive folder."""
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.append(str(SCRIPTS_DIR))
    import autocount_stock_balance_hourly as stock

    return stock


def publish_in_place(target: Path, data: bytes) -> None:
    """Writes one file into a Drive for desktop folder (the queue's results/, the status folder) in place, never by
    a rename: Drive keeps every file a rename replaces as a parentless numbered copy in the My Drive root (#117,
    #416). A temp beside it must re-read to the bytes' hash, then the same bytes go into the existing file (the same
    file and Drive file ID), which must re-read to the hash; then the temp is removed. Any failure removes the temp
    (OSError); a failure before the target write leaves the old file as it was."""
    writer = drive_writer()
    target.with_name(".%s.%s.tmp" % (target.name, WRITE_TAG)).unlink(missing_ok=True)  # a run stopped mid-write left it
    writer.publish_verified(target, data, WRITE_TAG)


class RefusedApproval(PosterError):
    """An approved file that is not taken. `approved_at` is the tick it names, so that the answer can name it too: the
    approval workflow shows a reason only on the tick it answers. None when the file names none for its own row."""

    def __init__(self, code: str, raw: Any, file_row_id: str):
        super().__init__(code)
        self.approved_at: str | None = None
        if isinstance(raw, dict) and raw.get("row_id") == file_row_id:
            with contextlib.suppress(PosterError):
                self.approved_at = _timestamp(raw.get("approved_at"), code)


class QueueFolder:
    """Reads approved/ and undo/, writes results/. Never edits or deletes an
    approved or undo file."""

    def __init__(self, root: Path):
        self.root = root

    def _list(self, sub: str) -> Iterator[tuple[str, Path]]:
        folder = self.root / sub
        if not folder.is_dir():
            raise PosterError(f"queue_{sub}_folder_missing")
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.suffix == ".json" and ROW_ID_RE.match(path.stem):
                yield path.stem, path

    def _read(self, path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def approvals(self) -> Iterator[tuple[str, Approval | StockApproval | RefusedApproval]]:
        for row_id, path in self._list("approved"):
            raw = self._read(path)
            try:
                yield row_id, parse_approved(raw, row_id)
            except PosterError as exc:
                yield row_id, RefusedApproval(exc.code, raw, row_id)

    def undos(self) -> Iterator[tuple[str, UndoRequest | PosterError]]:
        for row_id, path in self._list("undo"):
            try:
                yield row_id, parse_undo(self._read(path), row_id)
            except PosterError as exc:
                yield row_id, exc

    def read_result(self, row_id: str) -> Any:
        path = self.root / "results" / f"{row_id}.json"
        return self._read(path) if path.is_file() else None

    def write_result(self, row_id: str, result: Mapping[str, Any]) -> None:
        folder = self.root / "results"
        if not folder.is_dir():
            raise PosterError("queue_results_folder_missing")
        try:
            publish_in_place(folder / f"{row_id}.json", (json.dumps(result, sort_keys=True, indent=2) + "\n").encode("utf-8"))
        except OSError:
            raise PosterError("result_write_failed") from None


# --------------------------------------------------------------------------
# Ledger: the append-only JSONL audit, folded into per-row state
# --------------------------------------------------------------------------


@dataclass
class RowState:
    row_id: str
    status: str = "NEW"  # NEW, DRY_RUN, HELD, POSTING, POSTED, CANCELLING, CANCELLED
    approval_key: str | None = None
    payload_sha256: str | None = None
    reasons: list[str] = field(default_factory=list)
    would: str | None = None
    doc_no: str | None = None
    doc_key: int | None = None
    marker: str | None = None
    intent_at: str | None = None
    intent_deadline: str | None = None
    fence: str | None = None
    plan: Any = None  # the post intent's PostedPlan record, for the read-back of a post that a crash interrupted
    cancel_before: Any = None  # the cancel intent's counters of the source lines, for the read-back of the cancel
    posted_keys: set[str] = field(default_factory=set)
    refused_keys: set[str] = field(default_factory=set)
    unreadable: bool = False  # the approved file names no tick since an earlier run, so nothing on record was touched
    # Its code, once a second run in a row could not read it either: this file waits, whatever the status says, also while the
    # file is missing from the folder. Only a file that names its tick again ends it.
    cannot_read: str | None = None
    detail: dict[str, Any] | None = None  # why the last post or cancel was not made
    retry: str = RETRY_AUTO  # of a HELD row; anything but RETRY_AUTO: never tried again for this approval
    approved_at: str | None = None  # the approval the latest post or hold answer answers
    requested_at: str | None = None  # the undo the latest undo answer answers (None after a new approval answer)
    before_cancel: tuple[list[str], dict[str, Any] | None, str, str | None] | None = None  # the answer a refused cancel login puts back


@dataclass
class LoginHold:
    """Set by a refused AutoCount login, cleared by the next login that works or by a run with nothing for
    AutoCount to do. While it is set, only a run that starts in the night window calls AutoCount, once a night."""

    since: str  # SGT date of the refusal that set it
    night_failures: int = 0  # refusals in the night window since it was set
    night_try: str | None = None  # SGT date of the last night that tried
    waiting_undos: set[str] = field(default_factory=set)  # undos already logged as waiting for it


def _key_time(key: Any, row_id: str) -> str | None:
    """`approved_at` or `requested_at` back from a "<row_id>@<time>" key."""
    if isinstance(key, str) and key.startswith(row_id + "@"):
        return key[len(row_id) + 1:]
    return None


class Ledger:
    """Owns audit.jsonl. Each line is one event; the fold of all events is the
    poster's state. Lines are written whole with fsync; a damaged last line
    stops the poster (fail loudly, never guess)."""

    def __init__(self, path: Path, clock: Callable[[], datetime]):
        self.path = path
        self.clock = clock
        self.rows: dict[str, RowState] = {}
        self.undo_done: set[str] = set()
        self.login_hold: LoginHold | None = None
        self.posted_at: list[str] = []  # when each `posted` line was written (the status file's posted_24h)
        self.run_attention: list[tuple[str, list[Any]]] = []  # (when, codes) of each run_end with codes (the status file's attention)
        self._failed_runs: set[Any] = set()  # run ids with a run_failed line
        self.run_id = "run-" + secrets.token_hex(6)
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        data = self.path.read_bytes()
        if data and not data.endswith(b"\n"):
            raise PosterError("audit_tail_invalid")
        for raw in data.splitlines():
            if not raw.strip():
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                raise PosterError("audit_line_invalid") from None
            if not isinstance(event, dict) or event.get("schema") != AUDIT_SCHEMA:
                raise PosterError("audit_line_invalid")
            self._apply(event)

    def row(self, row_id: str) -> RowState:
        return self.rows.setdefault(row_id, RowState(row_id))

    def _apply(self, e: Mapping[str, Any]) -> None:
        kind = e.get("event")
        row_id = e.get("row_id")
        if kind == "undo_processed":
            self.undo_done.add(e["undo_key"])
        elif kind == "run_failed":
            self._failed_runs.add(e.get("run_id"))
        elif kind == "run_end":
            codes = list(e.get("attention") or []) + (["run_failed"] if e.get("run_id") in self._failed_runs else [])
            if codes:
                self.run_attention.append((e["at"], codes))
        self._apply_login(kind, e)
        if not isinstance(row_id, str):
            return
        r = self.row(row_id)
        if kind == "cancel_intent":
            # The row's answer before this cancel (a cancel starts only from POSTED), put back if its login is refused.
            r.before_cancel = (list(r.reasons), r.detail, r.retry, r.requested_at)
        if kind in ("evaluated", "post_intent", "posted", "post_released", "cancel_intent", "cancelled", "post_not_made", "cancel_not_made",
                    "post_login_refused"):
            r.detail = e.get("detail")
            r.retry = RETRY_NEW_TICK if kind == "post_not_made" or e.get("new_tick") else e.get("retry", RETRY_AUTO)
        if kind in ("evaluated", "post_intent", "posted", "post_not_made", "approval_used_up", "post_login_refused"):
            # A post or hold answer: it answers this approval, not an earlier undo.
            r.approved_at, r.requested_at = _key_time(e.get("approval_key"), row_id), None
        elif kind in ("cancel_intent", "undo_processed"):
            r.requested_at = _key_time(e.get("undo_key"), row_id)
        if kind == "evaluated":
            r.status, r.approval_key, r.payload_sha256 = e["status"], e["approval_key"], e["payload_sha256"]
            r.reasons, r.would = list(e.get("reasons", [])), e.get("would")
            if r.retry != RETRY_AUTO:
                r.refused_keys.add(e["approval_key"])  # a hold that this approval cannot get past
        elif kind == "post_intent":
            r.status, r.approval_key, r.payload_sha256 = "POSTING", e["approval_key"], e["payload_sha256"]
            r.marker, r.fence, r.intent_at, r.intent_deadline = e["marker"], e["fence"], e["at"], e["deadline"]
            r.plan = e.get("plan")
            r.reasons, r.would = [], None
        elif kind == "posted":
            self.posted_at.append(e["at"])
            r.status, r.doc_no, r.doc_key, r.marker = "POSTED", e["doc_no"], e["doc_key"], e["marker"]
            r.reasons = list(e.get("reasons", []))
            r.posted_keys.add(e["approval_key"])
        elif kind == "post_not_made":
            r.status, r.reasons = "HELD", list(e.get("reasons", []))
            if e.get("approval_key"):
                r.refused_keys.add(e["approval_key"])
        elif kind == "approval_used_up":
            r.refused_keys.add(e["approval_key"])
        elif kind in ("approval_unreadable", "approval_readable"):
            r.unreadable = kind == "approval_unreadable"
            r.cannot_read = e["reason"] if e.get("again") else None
        elif kind == "post_released":
            r.status, r.reasons = "NEW", []
        elif kind == "cancel_intent":
            r.status, r.fence, r.intent_at, r.intent_deadline = "CANCELLING", e["fence"], e["at"], e["deadline"]
            r.cancel_before = e.get("transfered_before")
        elif kind == "cancelled":
            r.status, r.reasons = "CANCELLED", list(e.get("reasons", []))
        elif kind == "cancel_not_made":
            r.status, r.reasons = "POSTED", list(e.get("reasons", []))
        elif kind == "post_login_refused":
            # Held and tried again by itself (retry "auto"): the approval is not used up (no refused_keys entry).
            r.status, r.reasons = "HELD", [LOGIN_REFUSED]
        elif kind == "cancel_login_refused":
            # The PI stands and the undo stays pending (no undo_processed). The row's answer goes back to what it was
            # before the cancel (the post, or an earlier undo answer), so the result file is not rewritten and the
            # approval Sheet keeps waiting for this undo instead of showing it refused.
            if r.before_cancel is None:
                raise PosterError("audit_line_invalid")  # always follows its cancel_intent
            r.status = "POSTED"
            reasons, r.detail, r.retry, r.requested_at = r.before_cancel
            r.reasons = list(reasons)
            if self.login_hold is not None:
                self.login_hold.waiting_undos.add(e["undo_key"])

    def _apply_login(self, kind: Any, e: Mapping[str, Any]) -> None:
        if kind == "login_refused":
            hold = self.login_hold or LoginHold(since=e["date"])
            if e.get("night"):
                hold.night_failures += 1
                hold.night_try = e["date"]  # a refusal in the window is that night's try
            self.login_hold = hold
        elif kind == "night_try" and self.login_hold is not None:
            self.login_hold.night_try = e["date"]
        elif kind in ("login_ok", "login_hold_cleared"):
            self.login_hold = None
        elif kind == "undo_waiting" and e.get("reason") == LOGIN_REFUSED and self.login_hold is not None:
            self.login_hold.waiting_undos.add(e["undo_key"])

    def append(self, event: str, **fields: Any) -> None:
        record = {"schema": AUDIT_SCHEMA, "at": self.clock().isoformat(), "run_id": self.run_id, "event": event, **fields}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        self._apply(record)


@contextlib.contextmanager
def run_lock(state_root: Path) -> Iterator[None]:
    """One run at a time. The OS releases the lock if the process dies."""

    state_root.mkdir(parents=True, exist_ok=True)
    handle = open(state_root / "poster.lock", "a+b")
    try:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise PosterError("poster_already_running") from None
        yield
    finally:
        handle.close()


# --------------------------------------------------------------------------
# AutoCount reads (read-only SQL; pinned SELECT texts only)
# --------------------------------------------------------------------------

SQL = {
    "db_name": "SELECT DB_NAME() AS db",
    # Who this connection is, read before any other query on it. Neither function needs a permission;
    # each returns NULL when SQL Server cannot tell, which counts as privileged.
    "identity": ("SELECT SUSER_SNAME() AS login_name, DB_NAME() AS db, IS_SRVROLEMEMBER('sysadmin') AS is_sysadmin, "
                 "IS_MEMBER('db_owner') AS is_db_owner"),
    "columns": ("SELECT TABLE_NAME AS t, COLUMN_NAME AS c FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME IN ('PI', 'PIDTL', 'PurchaseConsignment', 'PurchaseConsignmentDTL', 'GR', 'GRDTL', 'DocTransfer', 'APInvoice', 'StockDTL', 'Creditor', 'Item', "
                "'UsersGroup', 'AccessRight')"),
    "creditor": "SELECT AccNo, IsActive FROM Creditor WHERE AccNo = ?",
    # AutoCount 2.2: UsersGroup(UserID, UserGroupID) holds memberships; AccessRight(CmdID, UserID)
    # holds granted rights, where UserID is a user ID or a group ID.
    "user_admin": "SELECT COUNT(*) AS n FROM UsersGroup WHERE UPPER(UserID) = UPPER(?) AND UPPER(UserGroupID) = 'ADMINS'",
    "user_groups": "SELECT UserGroupID AS group_id FROM UsersGroup WHERE UPPER(UserID) = UPPER(?) ORDER BY UserGroupID",
    "user_rights": ("SELECT DISTINCT a.CmdID AS cmd_id FROM AccessRight a WHERE UPPER(a.UserID) = UPPER(?) "
                    "OR UPPER(a.UserID) IN (SELECT UPPER(g.UserGroupID) FROM UsersGroup g WHERE UPPER(g.UserID) = UPPER(?)) ORDER BY a.CmdID"),
    "pc_lines": ("SELECT h.DocKey AS pc_doc_key, h.DocNo AS pc_doc_no, d.DtlKey AS pc_dtl_key, d.ItemCode AS item_code, d.UOM AS uom, d.Qty AS qty, "
                 "d.UnitPrice AS unit_price, d.TaxCode AS tax_code, ISNULL(d.TransferedQty, 0) AS transfered_qty, "
                 "(SELECT ISNULL(SUM(t.Qty), 0) FROM DocTransfer t JOIN PI x ON x.DocKey = t.ToDocKey "
                 "WHERE t.ToDocType = 'PI' AND t.FromDocType = 'PG' AND t.FromDocDtlKey = d.DtlKey AND x.Cancelled = 'F') AS pi_qty "
                 "FROM PurchaseConsignment h JOIN PurchaseConsignmentDTL d ON d.DocKey = h.DocKey "
                 "WHERE h.CreditorCode = ? AND h.Cancelled = 'F' ORDER BY h.DocDate, h.DocKey, d.DtlKey"),
    # live (_n) and cancelled (_c) holders of a supplier invoice number: AutoCount refuses both at Save (VM proof r10).
    "duplicates": ("SELECT p.n AS pi_n, p.c AS pi_c, a.n AS ap_n, a.c AS ap_c FROM "
                   "(SELECT ISNULL(SUM(CASE WHEN Cancelled = 'F' THEN 1 ELSE 0 END), 0) AS n, ISNULL(SUM(CASE WHEN Cancelled = 'F' THEN 0 ELSE 1 END), 0) AS c "
                   "FROM PI WHERE CreditorCode = ? AND UPPER(SupplierInvoiceNo) = UPPER(?)) p CROSS JOIN "
                   "(SELECT ISNULL(SUM(CASE WHEN Cancelled = 'F' THEN 1 ELSE 0 END), 0) AS n, ISNULL(SUM(CASE WHEN Cancelled = 'F' THEN 0 ELSE 1 END), 0) AS c "
                   "FROM APInvoice WHERE CreditorCode = ? AND UPPER(SupplierInvoiceNo) = UPPER(?)) a"),
    "marker": "SELECT DocKey AS doc_key, DocNo AS doc_no, Cancelled AS cancelled FROM PI WHERE RefNo2 = ? ORDER BY DocKey",
    "pi_head": ("SELECT DocKey AS doc_key, DocNo AS doc_no, DocDate AS doc_date, CreditorCode AS creditor_code, "
                "SupplierInvoiceNo AS supplier_invoice_no, RefNo2 AS ref_no2, Cancelled AS cancelled FROM PI WHERE DocKey = ?"),
    "pi_lines": ("SELECT DtlKey AS dtl_key, ItemCode AS item_code, Qty AS qty, UnitPrice AS unit_price, "
                 "TaxCode AS tax_code, FromDocType AS from_doc_type FROM PIDTL WHERE DocKey = ? ORDER BY DtlKey"),
    # AutoCount 2.2 keeps the PI line to PC line link here, not in PIDTL.FromDocDtlKey (NULL even after Save, VM proof r9).
    # The rows stay when the PI is cancelled, so live sums join PI.Cancelled = 'F'.
    "pi_links": ("SELECT ToDocDtlKey AS pi_dtl_key, FromDocType AS from_doc_type, FromDocKey AS from_doc_key, FromDocDtlKey AS from_dtl_key, "
                 "Qty AS qty FROM DocTransfer WHERE ToDocType = 'PI' AND ToDocKey = ? ORDER BY ToDocDtlKey"),
    # Stock bills: a receipt with its lines, every number the supplier has in AutoCount, the live invoices that may be the same bill, an item.
    "receipt_lines": ("SELECT h.DocKey AS doc_key, h.DocNo AS doc_no, h.CreditorCode AS creditor_code, h.Cancelled AS cancelled, h.CurrencyCode AS currency_code, "
                      "h.CurrencyRate AS currency_rate, h.InclusiveTax AS inclusive_tax, d.DtlKey AS dtl_key, d.ItemCode AS item_code, d.UOM AS uom, d.Qty AS qty, "
                      "COALESCE(d.FOCQty, 0) AS foc_qty, d.UnitPrice AS unit_price, COALESCE(d.DiscountAmt, 0) AS discount_amt, d.TaxCode AS tax_code, "
                      "COALESCE(d.Tax, 0) AS tax, COALESCE(d.TransferedQty, 0) AS transfered_qty, "
                      "(SELECT COALESCE(SUM(t.Qty), 0) FROM DocTransfer t JOIN PI x ON x.DocKey = t.ToDocKey "
                      "WHERE t.ToDocType = 'PI' AND t.FromDocType = 'GR' AND t.FromDocDtlKey = d.DtlKey AND x.Cancelled = 'F') AS pi_qty "
                      "FROM GR h JOIN GRDTL d ON d.DocKey = h.DocKey WHERE h.DocKey = ? ORDER BY d.DtlKey"),
    "supplier_numbers": ("SELECT SupplierInvoiceNo AS number, Cancelled AS cancelled FROM PI WHERE CreditorCode = ? "
                         "UNION ALL SELECT SupplierInvoiceNo, Cancelled FROM APInvoice WHERE CreditorCode = ?"),
    "live_totals": "SELECT FinalTotal AS total FROM PI WHERE CreditorCode = ? AND CurrencyCode = ? AND Cancelled = 'F' AND DocDate BETWEEN ? AND ?",
    # What AutoCount worked out for a stock bill's invoice, whether it moved stock, and the A/P invoice it made with it.
    "pi_figures": ("SELECT h.CurrencyCode AS currency_code, h.CurrencyRate AS currency_rate, h.InclusiveTax AS inclusive_tax, h.Tax AS tax, h.FinalTotal AS total, "
                   "(SELECT COUNT(*) FROM StockDTL s WHERE s.DocType = 'PI' AND s.DocKey = h.DocKey) AS stock_rows FROM PI h WHERE h.DocKey = ?"),
    "pi_ap_invoices": ("SELECT CurrencyCode AS currency_code, CurrencyRate AS currency_rate, NetTotal AS total, Cancelled AS cancelled FROM APInvoice "
                       "WHERE SourceType = 'PI' AND SourceKey = ?"),
    "item": "SELECT IsActive AS active, StockControl AS stock_control, BaseUOM AS uom FROM Item WHERE ItemCode = ?",
    "counts": "SELECT (SELECT COUNT(*) FROM PI) AS pi_rows, (SELECT ISNULL(MAX(DocKey), 0) FROM PI) AS pi_max_key, (SELECT COUNT(*) FROM APInvoice) AS ap_rows",
}

# Columns the pinned texts rely on; check-schema proves them on the VM.
REQUIRED_COLUMNS = {
    "PI": ("DocKey", "DocNo", "DocDate", "CreditorCode", "SupplierInvoiceNo", "RefNo2", "Cancelled", "CurrencyCode", "FinalTotal",
           "CurrencyRate", "InclusiveTax", "Tax"),
    "PIDTL": ("DocKey", "DtlKey", "ItemCode", "Qty", "UnitPrice", "TaxCode", "FromDocType"),
    "PurchaseConsignment": ("DocKey", "DocNo", "DocDate", "CreditorCode", "Cancelled"),
    "PurchaseConsignmentDTL": ("DocKey", "DtlKey", "ItemCode", "UOM", "Qty", "UnitPrice", "TaxCode", "TransferedQty"),
    "GR": ("DocKey", "DocNo", "CreditorCode", "Cancelled", "CurrencyCode", "CurrencyRate", "InclusiveTax"),
    "GRDTL": ("DocKey", "DtlKey", "ItemCode", "UOM", "Qty", "FOCQty", "UnitPrice", "DiscountAmt", "TaxCode", "Tax", "TransferedQty"),
    "Item": ("ItemCode", "IsActive", "StockControl", "BaseUOM"),
    "DocTransfer": ("FromDocType", "FromDocKey", "FromDocDtlKey", "ToDocType", "ToDocKey", "ToDocDtlKey", "Qty"),
    "APInvoice": ("CreditorCode", "SupplierInvoiceNo", "Cancelled", "SourceType", "SourceKey", "CurrencyCode", "CurrencyRate", "NetTotal"),
    "StockDTL": ("DocType", "DocKey"),
    "Creditor": ("AccNo", "IsActive"),
    "UsersGroup": ("UserID", "UserGroupID"),
    "AccessRight": ("CmdID", "UserID"),
}

DENIED_SQL_RE = re.compile(
    r"(?i);|--|/\*|\b(?:INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|CREATE|EXEC|EXECUTE|TRUNCATE|GRANT|REVOKE|DENY|INTO|DBCC|BACKUP|RESTORE|USE|SET|DECLARE|WAITFOR|OPENROWSET|OPENQUERY)\b")


def assert_read_only(sql: str) -> None:
    if not sql.startswith("SELECT ") or DENIED_SQL_RE.search(sql):
        raise PosterError("sql_text_refused")


def check_sql_identity(row: Mapping[str, Any], settings: Settings) -> None:
    """Fail-closed check of the connection's identity, the same rules as the extracts' readers: sa is never
    used; the database must be the settings' book; a sql_login connection must be that login; sysadmin or
    db_owner (or unknown, NULL) only when allow_privileged_identity is true. Codes only, never names."""

    identity = settings.sql["identity"]
    login = str(row.get("login_name") or "").strip()
    if login.casefold() == "sa":
        raise PosterError("sql_identity_sa_refused")  # not configurable
    if str(row.get("db") or "") != settings.book:
        raise PosterError("sql_book_identity_mismatch")
    if identity["auth_mode"] == "sql_login" and login.casefold() != identity["sql_login"].casefold():
        raise PosterError("sql_identity_login_mismatch")
    privileged = row.get("is_sysadmin") != 0 or row.get("is_db_owner") != 0
    if privileged and not identity["allow_privileged_identity"]:
        raise PosterError("sql_identity_privileged")


def _odbc_value(value: str) -> str:
    return "{" + value.replace("}", "}}") + "}"


class SqlReader:
    """Read-only AutoCount reads (ApplicationIntent=ReadOnly) as the login sql.identity names: the task's
    Windows login, or a SQL login whose password is read from Windows Credential Manager. Each connection's
    identity is checked before any other query on it (check_sql_identity). The item probe reads through a
    subclass with its own pinned texts."""

    app = "xb_ap_poster"
    texts: Mapping[str, str] = SQL
    required_columns: Mapping[str, tuple[str, ...]] = REQUIRED_COLUMNS

    def __init__(self, settings: Settings, connect: Callable[[str], Any] | None = None,
                 cred_read: Callable[[str], tuple[str, str] | None] | None = None):
        self.settings = settings
        self._connect = connect
        self._cred_read = cred_read
        self._conn: Any = None

    def _sql_password(self) -> str:
        try:
            value = (self._cred_read or _win_cred_read)(self.settings.sql["identity"]["credential_target"])
        except Exception:  # noqa: BLE001 - OS text never surfaces
            raise PosterError("sql_credential_unreadable") from None
        if value is None:
            raise PosterError("sql_credential_missing")
        password = value[1]
        if not isinstance(password, str) or not password or len(password) > 256:
            raise PosterError("sql_credential_secret_invalid")
        return password

    def _connection(self) -> Any:
        if self._conn is None:
            s = self.settings.sql
            parts = [
                "DRIVER={%s}" % s["odbc_driver"], "SERVER=%s" % s["server"], "DATABASE=%s" % self.settings.book, "APP=%s" % self.app,
                "ApplicationIntent=ReadOnly", "Encrypt=%s" % ("yes" if s["encrypt"] else "no"),
                "TrustServerCertificate=%s" % ("yes" if s["trust_server_certificate"] else "no"),
            ]
            if s["identity"]["auth_mode"] == "windows_integrated":
                parts.append("Trusted_Connection=yes")
            else:
                parts += ["UID=" + _odbc_value(s["identity"]["sql_login"]), "PWD=" + _odbc_value(self._sql_password())]
            conn_str = ";".join(parts) + ";"
            try:
                if self._connect is not None:
                    conn = self._connect(conn_str)
                else:
                    import pyodbc  # type: ignore

                    conn = pyodbc.connect(conn_str, autocommit=True, timeout=15)
                    conn.timeout = int(s["query_timeout_seconds"])
            except Exception:  # noqa: BLE001 - driver text may hold connection details
                raise PosterError("sql_connect_failed") from None
            finally:
                del conn_str, parts
            try:
                rows = self._rows("identity", conn=conn)
                if not rows:
                    raise PosterError("sql_identity_unreadable")
                check_sql_identity(rows[0], self.settings)
            except BaseException as exc:
                with contextlib.suppress(Exception):
                    conn.close()  # a refused or unchecked connection is never kept
                if isinstance(exc, PosterError) or not isinstance(exc, Exception):
                    raise
                raise PosterError("sql_identity_unreadable") from None
            self._conn = conn  # kept only once its identity check passed
        return self._conn

    def _rows(self, name: str, *params: Any, conn: Any = None) -> list[dict[str, Any]]:
        sql = self.texts[name]
        assert_read_only(sql)
        conn = self._connection() if conn is None else conn
        try:
            cursor = conn.cursor()
            cursor.execute(sql, *params)
            columns = [c[0] for c in cursor.description or []]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except PosterError:
            raise
        except Exception:  # noqa: BLE001 - vendor text never surfaces
            raise PosterError("sql_read_failed") from None

    def close(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(Exception):
                self._conn.close()
            self._conn = None

    def db_name(self) -> str:
        return str(self._rows("db_name")[0]["db"])

    def missing_columns(self) -> list[str]:
        self._connection()
        have = {(r["t"], r["c"]) for r in self._rows("columns")}
        return [f"{t}.{c}" for t, cols in self.required_columns.items() for c in cols if (t, c) not in have]

    def creditor_active(self, creditor_code: str) -> bool | None:
        rows = self._rows("creditor", creditor_code)
        if not rows:
            return None
        return str(rows[0]["IsActive"]).upper() in ("T", "TRUE", "1", "Y")

    def user_is_admin(self, user_id: str) -> bool:
        return int(self._rows("user_admin", user_id)[0]["n"]) > 0

    def user_groups(self, user_id: str) -> list[str]:
        return [str(r["group_id"]).strip() for r in self._rows("user_groups", user_id)]

    def user_rights(self, user_id: str) -> list[str]:
        """CmdIDs granted to the user directly or through any of its groups."""
        return [str(r["cmd_id"]).strip() for r in self._rows("user_rights", user_id, user_id)]

    def pc_lines(self, creditor_code: str) -> list[dict[str, Any]]:
        return self._rows("pc_lines", creditor_code)

    def duplicates(self, creditor_code: str, invoice_no: str) -> tuple[int, int]:
        """(live, cancelled): PIs and AP invoices of the creditor holding this supplier invoice number."""
        row = self._rows("duplicates", creditor_code, invoice_no, creditor_code, invoice_no)[0]
        return int(row["pi_n"]) + int(row["ap_n"]), int(row["pi_c"]) + int(row["ap_c"])

    def receipt_lines(self, doc_key: int) -> list[dict[str, Any]]:
        return self._rows("receipt_lines", doc_key)

    def supplier_numbers(self, creditor_code: str) -> list[tuple[str, bool]]:
        """(number, live) of every PI and AP invoice of the creditor."""
        return [(str(r["number"] or ""), str(r["cancelled"]).upper() != "T") for r in self._rows("supplier_numbers", creditor_code, creditor_code)]

    def live_totals(self, creditor_code: str, currency: str, first: date, last: date) -> list[Decimal]:
        return [_d(r["total"] or 0) for r in self._rows("live_totals", creditor_code, currency, first, last)]

    def pi_figures(self, doc_key: int) -> dict[str, Any]:
        return self._rows("pi_figures", doc_key)[0]

    def pi_ap_invoices(self, doc_key: int) -> list[dict[str, Any]]:
        return self._rows("pi_ap_invoices", doc_key)

    def item(self, item_code: str) -> dict[str, Any] | None:
        rows = self._rows("item", item_code)
        return rows[0] if rows else None

    def marker_docs(self, marker: str) -> list[dict[str, Any]]:
        return self._rows("marker", marker)

    def pi(self, doc_key: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        head = self._rows("pi_head", doc_key)
        return (head[0] if head else None), self._rows("pi_lines", doc_key)

    def pi_links(self, doc_key: int) -> list[dict[str, Any]]:
        """The PI's DocTransfer rows: which PC line each PI line came from."""
        return self._rows("pi_links", doc_key)

    def counts(self) -> dict[str, int]:
        return {k: int(v) for k, v in self._rows("counts")[0].items()}


# --------------------------------------------------------------------------
# The PowerShell bridge (the only path that writes to AutoCount)
# --------------------------------------------------------------------------

AC2_PASSWORD_ENV = "XB_AP_POSTER_AC2_PASSWORD"
_CHILD_ENV_DROP = ("AC2_PROBE_USER_ID", "AC2_PROBE_PASSWORD", "AC2_PROBE_SERVER_NAME", "AC2_PROBE_DATABASE_NAME", "XB_AC2_USER_ID", "XB_AC2_PASSWORD_ENV_VAR",
                   "XB_AC2_SERVER_NAME", "XB_AC2_DATABASE_NAME", "XB_AC2_SESSION_FACTORY", "XB_AC2_ASSEMBLY_PATH", AC2_PASSWORD_ENV)


@dataclass(frozen=True)
class Ac2Credential:
    user_id: str
    password: str = field(repr=False)

    def __repr__(self) -> str:
        return f"Ac2Credential(user_id={mask(self.user_id)!r})"


def _win_cred_read(target: str) -> tuple[str, str] | None:
    """(user, secret) of a generic Windows Credential Manager entry of the
    current Windows user, read in memory only; None when absent."""

    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL)))
    advapi32.CredFree.argtypes = (ctypes.c_void_p,)
    pointer = ctypes.POINTER(CREDENTIAL)()
    if not advapi32.CredReadW(target, 1, 0, ctypes.byref(pointer)):  # CRED_TYPE_GENERIC
        return None
    try:
        credential = pointer.contents
        blob = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        return credential.UserName or "", blob.decode("utf-16-le")
    finally:
        advapi32.CredFree(pointer)


def load_credential(target: str, cred_read: Callable[[str], tuple[str, str] | None] | None = None) -> Ac2Credential:
    try:
        value = (cred_read or _win_cred_read)(target)
    except Exception:  # noqa: BLE001 - OS text never surfaces
        raise PosterError("ac2_credential_unreadable") from None
    if value is None:
        raise PosterError("ac2_credential_missing")
    user_id, password = value
    if not isinstance(user_id, str) or not AC2_USER_RE.match(user_id):
        raise PosterError("ac2_credential_user_invalid")
    if user_id.casefold() == "sa":
        raise PosterError("ac2_credential_sa_refused")
    if not isinstance(password, str) or not password or len(password) > 256:
        raise PosterError("ac2_credential_secret_invalid")
    return Ac2Credential(user_id, password)


def is_login_refusal(answer: Mapping[str, Any] | None) -> bool:
    """The bridge's answer when AutoCount refused the login: the member adapter's one login-failure code at
    the step Bridge.Login. A crash or timeout there (no answer) and every other code are not."""
    return isinstance(answer, Mapping) and answer.get("error") == LOGIN_FAILED_CODE and answer.get("step") == LOGIN_STEP


def passed_login(answer: Mapping[str, Any] | None, unknown: Mapping[str, str] | None) -> bool:
    """True when the bridge got past Bridge.Login: an answer that is not an error, or an error (or a crash)
    at a later step."""
    if isinstance(answer, Mapping):
        step = answer.get("step") if "error" in answer else None
        return "error" not in answer or (isinstance(step, str) and step not in PRE_LOGIN_STEPS)
    last = (unknown or {}).get("last_step")
    return isinstance(last, str) and last not in PRE_LOGIN_STEPS


def bridge_detail(answer: Mapping[str, Any] | None) -> dict[str, str]:
    """The bridge's diagnostic fields that match their patterns; others are dropped."""
    return {key: value for key, rule in BRIDGE_DETAIL_RES.items()
            if isinstance(value := (answer or {}).get(key), str) and rule.match(value)}


def failure_detail(answer: Mapping[str, Any] | None) -> dict[str, Any]:
    """The audit's `detail` for a post or cancel that was not made: where it
    stopped and what the bridge could name (call, assembly, HRESULT, types)."""
    if not answer or "error" not in answer:
        return {}
    return {"detail": {"stage": answer.get("stage"), **bridge_detail(answer)}}


class BridgeOutcomeUnknown(Exception):
    """The bridge did not return a readable answer; SQL decides what happened.
    `detail` says what is known: how it ended, the exit code, the last step."""

    def __init__(self, code: str, detail: dict[str, str] | None = None):
        super().__init__(code)
        self.detail = detail


BRIDGE_STEP_RE = re.compile(r"\AXBSTEP ([A-Za-z][A-Za-z0-9_.]{0,79})\Z")


def bridge_steps(stderr: Any) -> list[str]:
    """The fixed step names the bridge wrote on stderr, in order. Nothing else
    is read from stderr."""

    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else ""
    return [m.group(1) for ln in text.splitlines() if (m := BRIDGE_STEP_RE.match(ln.strip()))]


def no_answer_detail(stage: str, returncode: Any, stderr: Any) -> dict[str, str]:
    """For a bridge that left no answer (VM proof r5: a stack overflow killed
    it, exit 0xC00000FD): its exit code as hex and the last step it named on
    stderr."""

    detail = {"stage": stage}
    if isinstance(returncode, int) and not isinstance(returncode, bool):
        detail["exit_code"] = "0x{:08X}".format(returncode & 0xFFFFFFFF)
    steps = bridge_steps(stderr)
    if steps:
        detail["last_step"] = steps[-1]
    return detail


def error_answer(answer: Mapping[str, Any], stderr: Any) -> dict[str, Any]:
    """A bridge error answer as the poster keeps it: a fixed code (anything
    else is bridge_failed), the stage, and the detail fields that match their
    patterns. The step comes from the answer, else from the last step on
    stderr (VM proof r6 held only {"stage": "before_save"})."""

    code = answer["error"] if isinstance(answer["error"], str) and BRIDGE_CODE_RE.match(answer["error"]) else "bridge_failed"
    out = {"error": code, "stage": answer.get("stage") if answer.get("stage") in ("before_save", "save") else "save", **bridge_detail(answer)}
    steps = bridge_steps(stderr)
    if "step" not in out and steps:
        out["step"] = steps[-1]
    return out


CHECK_COLUMNS = ("ItemCode", "Qty", "UnitPrice", "FromDocType", "FromDocNo", "FromDocDtlKey")
_COLUMN_NAME_RE = re.compile(r"\A[A-Za-z0-9_]{1,64}\Z")
_NUMBER_TEXT_RE = re.compile(r"\A-?[0-9]{1,15}(?:\.[0-9]{1,12})?\Z")
PREVIEW_ROW_RES = {
    "item_last3": re.compile(r"\A[\x21-\x7e]{0,3}\Z"),
    "qty": _NUMBER_TEXT_RE,
    "unit_price": _NUMBER_TEXT_RE,
    "from_doc_type": re.compile(r"\A[A-Za-z]{1,8}\Z"),
    "from_doc_dtl_key": re.compile(r"\A-?[0-9]{1,19}\Z"),
}
PREVIEW_FIGURE_RES = {"CurrencyCode": re.compile(r"\A[A-Z]{3}\Z"), "CurrencyRate": _NUMBER_TEXT_RE, "InclusiveTax": re.compile(r"\A[TF]\Z"), "Tax": _NUMBER_TEXT_RE,
                      "FinalTotal": _NUMBER_TEXT_RE}


def _small_int(value: Any, high: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= high else None


def preview_report(answer: Mapping[str, Any]) -> dict[str, Any]:
    """What a transfer preview may show, each field kept only when it matches
    its pattern: the check's answer (names and counts), detail column names
    that may hold the source line, and per row the item code's last 3
    characters, numbers, the source type code, which plan line its source
    key names, and the numbers held in its source columns. A stock bill also
    shows the currency, rate, GST tick, tax and total that AutoCount made."""

    columns = [c for c in (answer.get("source_columns") or []) if isinstance(c, str) and _COLUMN_NAME_RE.match(c)][:40]
    rows = []
    for raw in (answer.get("rows") or [])[:MAX_LINES]:
        if not isinstance(raw, dict):
            continue
        row: dict[str, Any] = {"row": _small_int(raw.get("row"), 1000), "plan_line": _small_int(raw.get("plan_line"), MAX_LINES)}
        for key, rule in PREVIEW_ROW_RES.items():
            value = raw.get(key)
            row[key] = value if isinstance(value, str) and rule.match(value) else None
        row["empty"] = [c for c in (raw.get("empty") or []) if c in CHECK_COLUMNS]
        row["filled"] = [c for c in (raw.get("filled") or []) if c in columns]
        numbers = raw.get("numbers")
        row["numbers"] = {c: v for c, v in numbers.items() if c in columns and isinstance(v, str) and _NUMBER_TEXT_RE.match(v)} \
            if isinstance(numbers, dict) else {}
        rows.append(row)
    problem = answer.get("problem")
    header_ok = answer.get("header_ok") is True
    figures = answer.get("figures")
    shown = {name: figures.get(name) if isinstance(figures.get(name), str) and rule.match(figures[name]) else None
             for name, rule in PREVIEW_FIGURE_RES.items()} if isinstance(figures, dict) else None
    return {"ok": answer.get("ok") is True and header_ok and problem is None, "header_ok": header_ok,
            "problem": bridge_detail(problem) if isinstance(problem, dict) else None,
            "rows_expected": _small_int(answer.get("rows_expected"), MAX_LINES + MAX_CHARGES), "rows_found": _small_int(answer.get("rows_found"), 9999),
            "source_columns": columns, "rows": rows, **({"figures": shown} if shown else {})}


class Bridge:
    """Runs scripts/../ac2_ap_poster_bridge.ps1, one operation per process.
    Protected values go on stdin or into the child's own environment only."""

    def __init__(self, settings: Settings, credential: Ac2Credential | None, *, runner: Callable[..., Any] = subprocess.run,
                 script: Path | None = None, environ: Mapping[str, str] | None = None):
        self.settings = settings
        self.credential = credential
        self.runner = runner
        self.script = script or Path(__file__).resolve().parent / "ac2_ap_poster_bridge.ps1"
        self.environ = dict(os.environ if environ is None else environ)

    def _child_env(self) -> dict[str, str]:
        if self.credential is None:
            raise PosterError("ac2_credential_missing")
        env = {k: v for k, v in self.environ.items() if k not in _CHILD_ENV_DROP}
        env.update({
            "XB_AC2_SERVER_NAME": self.settings.ac2["server"], "XB_AC2_DATABASE_NAME": self.settings.book,
            "XB_AC2_USER_ID": self.credential.user_id, "XB_AC2_PASSWORD_ENV_VAR": AC2_PASSWORD_ENV, AC2_PASSWORD_ENV: self.credential.password,
        })
        return env

    def _call(self, operation: str, fence: str, deadline: datetime, payload: Mapping[str, Any], claims: Path) -> dict[str, Any]:
        claims.mkdir(parents=True, exist_ok=True)
        canonical = canonical_bytes(payload).decode("utf-8")
        salt = secrets.token_hex(16)
        request = {"fence_id": fence, "payload_canonical": canonical, "digest_salt": salt,
                   "payload_digest": "sha256:" + sha256_hex((salt + ":" + canonical).encode("utf-8")),
                   "assembly_pins": self.settings.ac2["assembly_pins"]}
        args = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.script),
                "-Operation", operation, "-EnableProductionAdapter", "-TargetBook", self.settings.book, "-FenceId", fence,
                "-ClaimDirectory", str(claims), "-WriteDeadlineUtc", deadline.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "-AcRoot", self.settings.ac2["assembly_root"]]
        if self.settings.live_ok:
            args.append("-LiveOk")
        try:
            proc = self.runner(args, input=(json.dumps(request) + "\n").encode("utf-8"), capture_output=True,
                               timeout=self.settings.ac2["bridge_timeout_seconds"], check=False, env=self._child_env())
        except subprocess.TimeoutExpired as exc:
            raise BridgeOutcomeUnknown("bridge_timeout", no_answer_detail("bridge_timeout", None, exc.stderr)) from None
        lines = [ln for ln in (proc.stdout or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
        try:
            answer = json.loads(lines[-1]) if lines else None
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            returncode = getattr(proc, "returncode", None)
            stage = "bridge_crashed" if isinstance(returncode, int) and returncode != 0 else "bridge_output_unreadable"
            raise BridgeOutcomeUnknown("bridge_output_unreadable", no_answer_detail(stage, returncode, getattr(proc, "stderr", None)))
        if "error" in answer:
            return error_answer(answer, getattr(proc, "stderr", None))
        return answer

    def session_smoke(self) -> dict[str, Any]:
        """Read only: logs in as the poster's AutoCount user and runs the
        session a post uses up to PurchaseInvoiceCommand.Create, then finds
        the transfer and save calls. No AddNew, no Save, no claim. Reports the
        steps reached, so a failing step shows without a write approval."""

        answer, steps, failed = self._no_save("smoke", {"assembly_pins": self.settings.ac2["assembly_pins"]})
        if failed is not None:
            return failed
        found = {key: answer.get(key) is True for key in ("command", "transfer", "save")}
        return {"ok": answer.get("ok") is True and all(found.values()), **found, "steps": steps}

    def transfer_preview(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Test book only: a post's own steps (AddNew, header, PartialTransfer
        per line) and its pre-save check, with no claim and no Save; AutoCount
        drops the unsaved document. Reports what the check found and each
        transferred row, masked (VM proof r7 held at the check and could not
        say which field)."""

        if self.settings.book != TEST_BOOK or self.settings.live_ok:
            raise PosterError("preview_test_book_only")
        answer, steps, failed = self._no_save("preview", {"assembly_pins": self.settings.ac2["assembly_pins"], "payload": dict(payload)})
        if failed is not None:
            return failed
        return {**preview_report(answer), "steps": steps}

    def _no_save(self, operation: str, request: Mapping[str, Any]) -> tuple[dict[str, Any], list[str], dict[str, Any] | None]:
        """Runs a bridge operation that never saves (no fence, claim or
        deadline). Returns (answer, steps, None), or ({}, steps, a failure
        report naming the steps reached)."""

        args = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.script),
                "-Operation", operation, "-TargetBook", self.settings.book, "-AcRoot", self.settings.ac2["assembly_root"]]
        if self.settings.live_ok:
            args.append("-LiveOk")
        try:
            proc = self.runner(args, input=(json.dumps(request) + "\n").encode("utf-8"), capture_output=True,
                               timeout=self.settings.ac2["bridge_timeout_seconds"], check=False, env=self._child_env())
        except subprocess.TimeoutExpired as exc:
            steps = bridge_steps(exc.stderr)
            return {}, steps, {"ok": False, "error": "bridge_no_answer", "detail": no_answer_detail("bridge_timeout", None, exc.stderr), "steps": steps}
        stderr = getattr(proc, "stderr", None)
        lines = [ln for ln in (proc.stdout or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
        try:
            answer = json.loads(lines[-1]) if lines else None
        except ValueError:
            answer = None
        steps = bridge_steps(stderr)
        if not isinstance(answer, dict):
            returncode = getattr(proc, "returncode", None)
            stage = "bridge_crashed" if isinstance(returncode, int) and returncode != 0 else "bridge_output_unreadable"
            return {}, steps, {"ok": False, "error": "bridge_no_answer", "detail": no_answer_detail(stage, returncode, stderr), "steps": steps}
        if "error" in answer:
            failed = error_answer(answer, stderr)
            return {}, steps, {"ok": False, "error": failed.pop("error"), "detail": failed, "steps": steps}
        return answer, steps, None

    def probe(self) -> dict[str, Any]:
        """Read only: no login, no credential, no database."""

        args = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.script),
                "-Operation", "probe", "-AcRoot", self.settings.ac2["assembly_root"]]
        proc = self.runner(args, capture_output=True, timeout=180, check=False, env={k: v for k, v in self.environ.items() if k not in _CHILD_ENV_DROP})
        lines = [ln for ln in (proc.stdout or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
        try:
            return json.loads(lines[-1])
        except (IndexError, ValueError):
            return {"error": "probe_output_unreadable"}

    def post(self, fence: str, deadline: datetime, payload: Mapping[str, Any], claims: Path) -> dict[str, Any]:
        return self._call("post", fence, deadline, payload, claims)

    def cancel(self, fence: str, deadline: datetime, payload: Mapping[str, Any], claims: Path) -> dict[str, Any]:
        return self._call("cancel", fence, deadline, payload, claims)


# --------------------------------------------------------------------------
# Decisions (pure)
# --------------------------------------------------------------------------


def marker_for(row_id: str) -> str:
    """RefNo2 value of every PI this poster makes: AUTO- plus 12 hex."""

    return "AUTO-" + sha256_hex(row_id.encode("utf-8"))[:12].upper()


def _norm(code: Any) -> str:
    return str(code or "").strip().upper()


def _d(value: Any) -> Decimal:
    return Decimal(str(value))


# The bridge accepts at most this many decimals (ac2_ap_poster_bridge.ps1,
# Assert-XbApPostRequest). AutoCount's SQL columns carry 8, e.g. 10.00000000.
QTY_PLACES = 4
PRICE_PLACES = 6


def plain(value: Decimal) -> str:
    """Decimal as plain text without trailing zeros: 10.00000000 -> "10"."""
    return format(value.normalize(), "f")


def fits_places(value: Decimal, places: int) -> bool:
    """True when the value needs at most `places` decimals. Nothing is rounded:
    a value that does not fit holds the row instead."""
    return value.is_finite() and value.normalize().as_tuple().exponent >= -places


@dataclass(frozen=True)
class Allocation:
    """One PI line to be: how much to take of which line of the source document."""

    pc_doc_key: int
    pc_doc_no: str
    pc_dtl_key: int
    item_code: str
    uom: str
    qty: Decimal
    unit_price: Decimal

    def record(self) -> dict[str, Any]:
        """As the bridge takes it and the ledger keeps it."""
        return {"pc_doc_key": self.pc_doc_key, "pc_doc_no": self.pc_doc_no, "pc_dtl_key": self.pc_dtl_key, "item_code": self.item_code, "uom": self.uom,
                "qty": plain(self.qty), "unit_price": plain(self.unit_price)}


def number_key(number: Any) -> str:
    """A supplier invoice number in the one form that spellings of it share: INV#70001, Inv-70001 and 70001 are the
    same. The stock bill check's rule (sbKey in n8n-workflows/shared/xb_stock_bills.js); both sides are tested with
    tests/fixtures/stock_bill_number_spellings.fake.fixture."""
    name = "".join(ch for ch in unicodedata.normalize("NFKC", str(number or "")).upper() if unicodedata.category(ch)[0] in "LN")
    return re.sub(r"\A(?:INVOICE|INV)(?:NO|NUMBER)?(?=[0-9])", "", name)


def invoice_no_mark(invoice_no: Any) -> str:
    """What the ledger keeps of a supplier invoice number: enough to compare it, never the number itself."""
    return sha256_hex(_norm(invoice_no).encode("utf-8"))


@dataclass(frozen=True)
class ChargeLine:
    """A line that comes from no receipt: a charge of the bill, on a non-stock item."""

    item_code: str
    uom: str
    amount: Decimal

    def record(self) -> dict[str, Any]:
        return {"item_code": self.item_code, "uom": self.uom, "amount": plain(self.amount)}


@dataclass(frozen=True)
class BillFigures:
    """What a stock bill's invoice must show besides its lines: checked by the bridge before Save and read back after."""

    currency: str
    rate: Decimal
    inclusive: bool
    tax_code: str  # "" when the supplier charges no GST
    tax_total: Decimal
    total: Decimal
    limit: Decimal  # how far AutoCount's tax and total may be from the bill's
    charges: tuple[ChargeLine, ...]

    def record(self) -> dict[str, Any]:
        """As the bridge takes it and the ledger keeps it."""
        return {"currency": self.currency, "rate": plain(self.rate), "inclusive": self.inclusive, "tax_code": self.tax_code,
                "tax_total": plain(self.tax_total), "total": plain(self.total), "limit": plain(self.limit), "charges": [c.record() for c in self.charges]}

    @classmethod
    def read(cls, raw: Mapping[str, Any]) -> BillFigures:
        amounts = {name: Decimal(raw[name]) for name in ("rate", "tax_total", "total", "limit")}
        return cls(**{**raw, **amounts, "charges": tuple(ChargeLine(**{**c, "amount": Decimal(c["amount"])}) for c in raw["charges"])})


def counters_record(counters: Mapping[int, Decimal]) -> dict[str, str]:
    """AutoCount's counter on each source line, as the ledger keeps it."""
    return {str(key): plain(qty) for key, qty in counters.items()}


def counters_read(raw: Any) -> dict[int, Decimal]:
    """The counters of a ledger line; an UNFORESEEN_VALUE error when there are none or one cannot be read."""
    return {int(key): Decimal(qty) for key, qty in raw.items()}


@dataclass(frozen=True)
class PostedPlan:
    """What one post must have left in AutoCount. Stored with the post intent, so a post that a crash interrupted is
    read back like any other."""

    kind: str
    creditor_code: str
    invoice_no_mark: str
    doc_date: date
    lines: tuple[Allocation, ...]
    transfered_before: Mapping[int, Decimal]  # AutoCount's counter on each source line, just before the post
    figures: BillFigures | None = None  # stock bills only

    def record(self) -> dict[str, Any]:
        return {**({"figures": self.figures.record()} if self.figures else {}), "kind": self.kind, "creditor_code": self.creditor_code,
                "invoice_no_mark": self.invoice_no_mark, "doc_date": self.doc_date.isoformat(), "lines": [line.record() for line in self.lines],
                "transfered_before": counters_record(self.transfered_before)}

    @classmethod
    def read(cls, raw: Any) -> PostedPlan | None:
        """None for anything that is not exactly a stored plan: the caller then says that nothing was read back."""
        try:
            lines = tuple(Allocation(**{**line, "qty": Decimal(line["qty"]), "unit_price": Decimal(line["unit_price"])}) for line in raw["lines"])
            plan = cls(raw["kind"], raw["creditor_code"], raw["invoice_no_mark"], date.fromisoformat(raw["doc_date"]), lines,
                       counters_read(raw["transfered_before"]),
                       BillFigures.read(raw["figures"]) if "figures" in raw else None)
        except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
            return None
        return plan if plan.kind in SOURCES and plan.record() == raw else None


def allocate(approval: Approval, pc_rows: list[dict[str, Any]], tax_code: str | None) -> tuple[list[Allocation], list[str]]:
    """Maps invoice lines onto open PC lines (oldest first). Remaining PC
    quantity is the smaller of AutoCount's own counter and the sum of live
    PI transfers, so a cancel that does not give quantity back is safe."""

    remaining: dict[int, Decimal] = {}
    for row in pc_rows:
        used = max(_d(row["transfered_qty"] or 0), _d(row["pi_qty"] or 0))
        remaining[int(row["pc_dtl_key"])] = _d(row["qty"]) - used
    allocations: list[Allocation] = []
    reasons: list[str] = []
    for line in approval.lines:
        candidates = [r for r in pc_rows if _norm(r["item_code"]) == _norm(line.item_code)]
        if not candidates:
            reasons.append("line_item_not_on_pc")
            continue
        priced = [r for r in candidates if abs(_d(r["unit_price"]) - line.unit_cost) <= MONEY_TOLERANCE]
        if not priced:
            reasons.append("line_unit_cost_not_pc_price")
            continue
        if tax_code is not None and any(_norm(r["tax_code"]) != _norm(tax_code) for r in priced):
            reasons.append("pc_tax_code_mismatch")
            continue
        if any(not str(r["uom"] or "").strip() for r in priced):
            # AutoCount's transfer call needs the PC line's unit of measure.
            reasons.append("pc_uom_missing")
            continue
        if any(not fits_places(_d(r["unit_price"]), PRICE_PLACES) for r in priced):
            reasons.append("pc_price_too_precise")
            continue
        need = line.qty
        for r in priced:
            key = int(r["pc_dtl_key"])
            take = min(need, remaining[key])
            if take <= 0:
                continue
            if not fits_places(take, QTY_PLACES):
                reasons.append("pc_qty_too_precise")
            allocations.append(Allocation(int(r["pc_doc_key"]), str(r["pc_doc_no"]), key, str(r["item_code"]), str(r["uom"]).strip(), take, _d(r["unit_price"])))
            remaining[key] -= take
            need -= take
            if need == 0:
                break
        if need > 0:
            reasons.append("pc_qty_not_enough")
    return allocations, sorted(set(reasons))


def money_reasons(approval: Approval, tax_code: str | None) -> list[str]:
    reasons = []
    lines_sum = sum((line.qty * line.unit_cost for line in approval.lines), Decimal(0))
    if abs(lines_sum - approval.subtotal) > TOTAL_TOLERANCE:
        reasons.append("lines_do_not_add_to_subtotal")
    if abs(approval.subtotal + approval.tax - approval.total) > MONEY_TOLERANCE:
        reasons.append("subtotal_plus_tax_not_total")
    if tax_code is not None and _norm(tax_code) == "NR" and approval.tax != 0:
        reasons.append("tax_on_non_gst_supplier")
    return reasons


def result_record(row: RowState, settings: Settings, at: str) -> dict[str, Any] | None:
    if row.status not in ("DRY_RUN", "HELD", "POSTED", "CANCELLED"):
        return None
    record = {"schema": RESULT_SCHEMA, "row_id": row.row_id, "status": row.status, "book": settings.book, "dry_run": settings.dry_run,
              "ac2_doc_no": row.doc_no if row.status in ("POSTED", "CANCELLED") else None,
              "reason": ",".join(row.reasons) if row.reasons else None, "payload_sha256": row.payload_sha256, "at": at}
    if row.status == "DRY_RUN":
        record["would"] = row.would
    if row.status == "HELD":
        record["retry"] = row.retry
    if row.detail:
        record["detail"] = row.detail
    # The key this result answers, so the approval workflow can tell a fresh
    # answer from an old one: approved_at for a post or hold answer (null only
    # when the approved file names no tick), requested_at for an undo answer.
    record["approved_at"] = row.approved_at
    if row.requested_at:
        record["requested_at"] = row.requested_at
    # The approved file could not be read when the poster last saw it. The answer above stays the answer of its own tick, so a
    # reader compares `at` (written anew by every run that tried) with the tick it waits for. A posted row takes no other tick.
    if row.cannot_read and row.status != "POSTED":
        record["approved_file_unreadable"] = row.cannot_read
    return record


# --------------------------------------------------------------------------
# Sources: one adapter per kind of document a PI is made from
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceLine:
    """A line of the source document as AutoCount has it now."""

    transfered_qty: Decimal
    tax_code: str


@dataclass(frozen=True)
class Decision:
    """What the guards say about one approval: the supplier's settings, the plan of a post, and why it is held (no
    reasons: it would post)."""

    supplier: SupplierSettings | StockSupplier | None
    plan: PostedPlan | None
    reasons: list[str]


class ConsignmentSource:
    """PIs made from a supplier's Purchase Consignment lines."""

    kind = "consignment"
    doc_type = PC_DOC_TYPE
    # what the read-back calls a PI line that does not come from the source, and a source counter that moved wrongly
    not_from_source, counter = "line_not_from_pc", "pc_transfered_qty"

    def source_lines(self, reader: Any, creditor_code: str, doc_keys: Iterable[int]) -> dict[int, SourceLine]:
        """By line key; every open PC line of the creditor, whichever documents are asked for."""
        return source_lines_of(reader.pc_lines(creditor_code), "pc_dtl_key")

    def undo_mismatches(self, reader: Any, doc_key: int) -> list[str]:
        """What else, besides the source counters, a cancel must have put right."""
        return []

    def max_posts(self, settings: Settings) -> int:
        return settings.max_posts_per_run

    def retry(self, reasons: Iterable[str]) -> str:
        """A guard hold is checked again on every run."""
        return RETRY_NEW_TICK if NOT_JUDGED in reasons else RETRY_AUTO

    def supplier(self, settings: Settings, approval: Approval) -> SupplierSettings | None:
        return settings.suppliers.get(approval.supplier)

    def evaluate(self, reader: Any, settings: Settings, approval: Approval, today: date) -> Decision:
        supplier = self.supplier(settings, approval)
        if supplier is None:
            return Decision(None, None, ["supplier_not_configured"])
        reasons: list[str] = []
        if approval.check_result != "MATCH":
            reasons.append("check_result_not_match")
        if not INVOICE_NO_RE.match(approval.invoice_no):
            reasons.append("invoice_no_too_long")
        reasons += money_reasons(approval, supplier.tax_code)
        reasons += date_reasons(approval.invoice_date, settings.from_date, today)
        reasons += creditor_reasons(reader, supplier.creditor_code)
        live, cancelled = reader.duplicates(supplier.creditor_code, approval.invoice_no)
        if live > 0:
            reasons.append("supplier_invoice_no_used")
        elif cancelled > 0:
            # AutoCount refuses at Save a supplier invoice number that a cancelled PI or AP invoice still holds
            # (VM proof r10, C7), so a repost after an undo needs the number re-keyed: hold before any AutoCount call.
            reasons.append("supplier_invoice_no_used_by_cancelled")
        reasons += marker_reasons(reader, approval.row_id)
        pc_rows = reader.pc_lines(supplier.creditor_code)
        allocations, alloc_reasons = allocate(approval, pc_rows, supplier.tax_code)
        reasons += alloc_reasons
        return Decision(supplier, planned(self.kind, supplier.creditor_code, approval, allocations, source_lines_of(pc_rows, "pc_dtl_key")),
                        sorted(set(reasons)))


# Every reason a stock bill is held for, and what happens next (plan #197 row 52, 5.3). A reason that is not here
# cannot be given: StockSource.retry fails on it.
STOCK_RETRY: Mapping[str, str] = {
    **dict.fromkeys(("supplier_not_configured", "stock_supplier_off", "creditor_not_found", "creditor_inactive", "before_from_date", "invoice_date_in_future",
                     "charge_item_not_set", "charge_item_not_usable"), RETRY_AUTO),
    **dict.fromkeys(("approval_withdrawn", "creditor_not_the_suppliers", "tax_treatment_not_the_suppliers", "billed_more_than_received", "receipt_cancelled",
                     "receipt_line_gone", "receipt_changed", "receipt_has_gst", "receipt_tax_code_wrong", "receipt_inclusive_wrong", NOT_JUDGED), RETRY_NEW_TICK),
    **dict.fromkeys(("bill_differs_from_receipt", "bill_line_not_on_receipt", "part_of_receipt_not_exact", "totals_do_not_fit", "gst_does_not_fit",
                     "whole_bill_discount", "credit_note", "receipt_free_quantity", "receipt_line_discount", "receipt_too_precise", "receipt_other_supplier",
                     "receipt_already_billed", "supplier_invoice_no_used", "supplier_invoice_no_used_by_cancelled", "looks_like_another_invoice",
                     "marker_already_used", "currency_differs", "currency_rate_invalid", "currency_rates_differ", "invoice_no_too_long", "invoice_no_unusable",
                     "too_many_lines"), RETRY_BY_HAND),
}


class StockSource:
    """PIs made from the goods receipts of a supplier's stock bill (approved v3). The approved file names the receipt
    lines; nothing is chosen here. A bill posts only when those lines still read the same in AutoCount and the
    receipts' own amounts, currency and tax give the bill's totals."""

    kind = StockApproval.kind
    doc_type = GR_DOC_TYPE
    not_from_source, counter = "line_not_from_receipt", "receipt_transfered_qty"

    def source_lines(self, reader: Any, creditor_code: str, doc_keys: Iterable[int]) -> dict[int, SourceLine]:
        """By line key; every line of the receipts asked for."""
        return source_lines_of((r for key in sorted(set(doc_keys)) for r in reader.receipt_lines(key)), "dtl_key")

    def undo_mismatches(self, reader: Any, doc_key: int) -> list[str]:
        """The A/P invoice that AutoCount made with the invoice must be cancelled with it."""
        return ["ap_invoice"] if any(not _yes(a["cancelled"]) for a in reader.pi_ap_invoices(doc_key)) else []

    def max_posts(self, settings: Settings) -> int:
        return settings.max_stock_posts_per_run

    def retry(self, reasons: Iterable[str]) -> str:
        """The strictest answer of all reasons: by hand before a new tick before auto."""
        answers = {STOCK_RETRY[reason] for reason in reasons}
        return next(answer for answer in (RETRY_BY_HAND, RETRY_NEW_TICK, RETRY_AUTO) if answer in answers)

    def supplier(self, settings: Settings, approval: StockApproval) -> StockSupplier | None:
        return settings.stock_suppliers.get(approval.supplier)

    def evaluate(self, reader: Any, settings: Settings, approval: StockApproval, today: date) -> Decision:
        supplier = self.supplier(settings, approval)
        if supplier is None:
            return Decision(None, None, ["supplier_not_configured"])
        if supplier.mode == "off":
            return Decision(supplier, None, ["stock_supplier_off"])
        if _norm(approval.creditor_code) != _norm(supplier.creditor_code):
            return Decision(supplier, None, ["creditor_not_the_suppliers"])
        reasons = date_reasons(approval.invoice_date, supplier.from_date, today)
        reasons += creditor_reasons(reader, supplier.creditor_code)
        reasons += self._number_reasons(reader, approval)
        reasons += marker_reasons(reader, approval.row_id)
        if not date_reasons(approval.invoice_date, supplier.from_date, today) and self._looks_like_another(reader, supplier.creditor_code, approval):
            reasons.append("looks_like_another_invoice")
        bill = self._bill_reasons(approval, supplier)
        charges, charge_reasons = self._charge_lines(reader, approval, supplier)
        reasons += bill + charge_reasons
        plan = None
        if not bill:
            plan, receipt_reasons = self._from_receipts(reader, supplier.creditor_code, approval, charges)
            reasons += receipt_reasons
        return Decision(supplier, plan, sorted(set(reasons)))

    @staticmethod
    def _looks_like_another(reader: Any, creditor_code: str, approval: StockApproval) -> bool:
        """A live PI of the supplier with the same currency and total, dated around the bill. Not asked for a date that
        holds the bill anyway: around the ends of the calendar there are no such days."""
        first, last = (approval.invoice_date + timedelta(days=days) for days in (-SAME_BILL_DAYS, SAME_BILL_DAYS))
        return any(abs(total - approval.total) <= bill_limit(approval.currency)
                   for total in reader.live_totals(creditor_code, approval.currency, first, last))

    @staticmethod
    def _number_reasons(reader: Any, approval: StockApproval) -> list[str]:
        reasons = ["invoice_no_too_long"] if not INVOICE_NO_RE.match(approval.invoice_no) else []
        key = number_key(approval.invoice_no)
        if not key:
            return reasons + ["invoice_no_unusable"]
        same = [live for number, live in reader.supplier_numbers(approval.creditor_code) if number_key(number) == key]
        if same:
            # a cancelled invoice keeps its number in AutoCount, which then refuses the number again
            reasons.append("supplier_invoice_no_used" if any(same) else "supplier_invoice_no_used_by_cancelled")
        return reasons

    @staticmethod
    def _bill_reasons(approval: StockApproval, supplier: StockSupplier) -> list[str]:
        """What the file alone shows; with any of these the receipts are not looked at."""
        reasons = []
        if approval.tax_treatment != supplier.tax_treatment:
            reasons.append("tax_treatment_not_the_suppliers")
        if approval.total <= 0 or approval.goods_total <= 0:
            reasons.append("credit_note")
        if any(charge.kind == "discount" for charge in approval.charges):
            reasons.append("whole_bill_discount")
        if len(approval.lines) > MAX_LINES:
            reasons.append("too_many_lines")
        if any(line.line_key is None for line in approval.lines):
            reasons.append("bill_line_not_on_receipt")
        return reasons

    @staticmethod
    def _charge_lines(reader: Any, approval: StockApproval, supplier: StockSupplier) -> tuple[list[ChargeLine], list[str]]:
        lines, reasons = [], []
        for charge in approval.charges:
            if charge.amount == 0 or charge.kind == "discount":
                continue
            code = supplier.charge_items[charge.kind]
            if code is None:
                reasons.append("charge_item_not_set")
                continue
            item = reader.item(code)
            if item is None or not _yes(item["active"]) or _yes(item["stock_control"]) or not _norm(item["uom"]):
                reasons.append("charge_item_not_usable")  # a stock item here would move stock
                continue
            lines.append(ChargeLine(code, str(item["uom"]).strip(), charge.amount))
        return lines, reasons

    def _from_receipts(self, reader: Any, creditor_code: str, approval: StockApproval,
                       charges: list[ChargeLine]) -> tuple[PostedPlan | None, list[str]]:
        """The plan that the receipts give, and every way they do not fit the bill. Each receipt is read once: the
        counters in the plan are the ones that were judged."""
        rows = {key: reader.receipt_lines(key) for key in sorted({line.receipt_key for line in approval.lines})}
        by_line = {(key, int(row["dtl_key"])): row for key, receipt in rows.items() for row in receipt}
        found = [(line, by_line.get((line.receipt_key, line.line_key))) for line in approval.lines]
        if any(row is None for _line, row in found):
            return None, ["receipt_line_gone"]
        reasons = [reason for line, row in found for reason in self._line_reasons(approval, line, row)]
        heads = [receipt[0] for receipt in rows.values()]
        reasons += self._rate_reasons(approval.currency, [head["currency_rate"] for head in heads])
        reasons += self._gst_reasons(approval.tax_treatment, heads, [row for _line, row in found])
        billed = {line.line_key: line.qty for line in approval.lines}
        if approval.item_match != "exact" and any(billed.get(int(row["dtl_key"]), Decimal(0)) != _d(row["qty"]) for receipt in rows.values() for row in receipt):
            reasons.append("part_of_receipt_not_exact")
        if reasons:
            return None, reasons
        allocations = [Allocation(line.receipt_key, str(row["doc_no"]), line.line_key, str(row["item_code"]), str(row["uom"]).strip(), line.qty, _d(row["unit_price"]))
                       for line, row in found]
        limit = bill_limit(approval.currency)
        goods = sum((_cents(a.qty * a.unit_price) for a in allocations), Decimal(0))
        # the GST that AutoCount worked out for these receipt lines; freight and other charges carry the same rate
        tax = sum((_d(row["tax"]) * line.qty / _d(row["qty"]) for line, row in found), Decimal(0))
        extra = sum((c.amount for c in charges), Decimal(0))
        tax = _cents(tax + (extra * tax / goods if goods else 0))
        total = goods + extra + (tax if approval.tax_treatment == TAX_ADDED else 0)
        if abs(goods - approval.goods_total) > limit:
            reasons.append("bill_differs_from_receipt")
        elif abs(tax - approval.tax_total) > (0 if approval.tax_treatment == TAX_NONE else limit):  # as the bridge and the read-back
            reasons.append("gst_does_not_fit")
        elif sum((c.amount for c in approval.charges), Decimal(0)) != approval.charges_total or abs(self._bill_total(approval) - approval.total) > limit:
            reasons.append("totals_do_not_fit")
        elif len(charges) == sum(1 for c in approval.charges if c.amount) and abs(total - approval.total) > limit:
            reasons.append("totals_do_not_fit")
        figures = BillFigures(approval.currency, _d(heads[0]["currency_rate"]), approval.tax_treatment == TAX_INCLUDED,
                              "" if approval.tax_treatment == TAX_NONE else GST_TAX_CODE, approval.tax_total, approval.total, limit, tuple(charges))
        before = source_lines_of((row for receipt in rows.values() for row in receipt), "dtl_key")
        return planned(self.kind, creditor_code, approval, allocations, before, figures), reasons

    @staticmethod
    def _bill_total(approval: StockApproval) -> Decimal:
        """The bill's own figures added up; with GST included it is already in the goods and charges."""
        return approval.goods_total + approval.charges_total + (approval.tax_total if approval.tax_treatment == TAX_ADDED else 0)

    @staticmethod
    def _line_reasons(approval: StockApproval, line: StockLine, row: Mapping[str, Any]) -> list[str]:
        """One billed receipt line as AutoCount has it now, against the file and the rules."""
        if _yes(row["cancelled"]):
            return ["receipt_cancelled"]
        if _norm(row["creditor_code"]) != _norm(approval.creditor_code):
            return ["receipt_other_supplier"]
        reasons = []
        now = (_norm(row["doc_no"]), _norm(row["item_code"]), _norm(row["uom"]), _d(row["unit_price"]))
        if now != (_norm(line.receipt_no), _norm(line.item_code), _norm(line.uom), line.unit_price):
            reasons.append("receipt_changed")
        elif not fits_places(line.unit_price, PRICE_PLACES) or not fits_places(line.qty, QTY_PLACES):
            reasons.append("receipt_too_precise")  # the bridge takes 6 decimals in a price and 4 in a quantity
        if _norm(row["currency_code"]) != approval.currency:
            reasons.append("currency_differs")
        if _d(row["foc_qty"]) != 0:
            reasons.append("receipt_free_quantity")
        if _d(row["discount_amt"]) != 0:
            reasons.append("receipt_line_discount")
        if line.qty > _d(row["qty"]):
            reasons.append("billed_more_than_received")
        elif line.qty > _d(row["qty"]) - max(_d(row["transfered_qty"]), _d(row["pi_qty"])):
            reasons.append("receipt_already_billed")  # by AutoCount's own counter, or by the live invoices that link to the line
        return reasons

    @staticmethod
    def _rate_reasons(currency: str, rates: list[Any]) -> list[str]:
        """The invoice takes the receipts' own rate, so they must have one, the same one, and one that can be true."""
        if any(rate is None or _d(rate) <= 0 or (_d(rate) == 1) != (currency == LOCAL_CURRENCY) for rate in rates):
            return ["currency_rate_invalid"]
        return ["currency_rates_differ"] if len({_d(rate) for rate in rates}) > 1 else []

    @staticmethod
    def _gst_reasons(treatment: str, heads: list[Mapping[str, Any]], rows: list[Mapping[str, Any]]) -> list[str]:
        """A receipt with the wrong GST gave the goods the wrong cost: a person corrects the receipt first."""
        if treatment == TAX_NONE:
            return ["receipt_has_gst"] if any(_norm(row["tax_code"]) or _d(row["tax"]) != 0 for row in rows) else []
        if any(_norm(row["tax_code"]) != GST_TAX_CODE for row in rows):
            return ["receipt_tax_code_wrong"]
        return ["receipt_inclusive_wrong"] if any(_yes(head["inclusive_tax"]) != (treatment == TAX_INCLUDED) for head in heads) else []


SOURCES: Mapping[str, Any] = {source.kind: source for source in (ConsignmentSource(), StockSource())}


def _yes(value: Any) -> bool:
    """AutoCount's yes/no columns hold T or F."""
    return _norm(value) in ("T", "TRUE", "1", "Y")


def figure_mismatches(reader: Any, doc_key: int, lines: list[dict[str, Any]], figures: BillFigures,
                      now: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """A stock bill's invoice against its planned figures: (the lines that are no charge, what is wrong)."""

    found = []
    if _norm(now["currency_code"]) != figures.currency:
        found.append("currency")
    if _d(now["currency_rate"] or 0) != figures.rate:
        found.append("currency_rate")
    if _yes(now["inclusive_tax"]) != figures.inclusive:
        found.append("inclusive")
    tax, total = _d(now["tax"] or 0), _d(now["total"] or 0)
    if abs(tax - figures.tax_total) > (figures.limit if figures.tax_code else 0):
        found.append("tax")
    if abs(total - figures.total) > figures.limit:
        found.append("total")
    if int(now["stock_rows"]) != 0:
        found.append("stock_movement")  # the receipt already did that
    accounts = [(_norm(a["currency_code"]), _d(a["currency_rate"] or 0), _d(a["total"] or 0)) for a in reader.pi_ap_invoices(doc_key) if not _yes(a["cancelled"])]
    if accounts != [(_norm(now["currency_code"]), _d(now["currency_rate"] or 0), total)]:
        found.append("ap_invoice")
    # A charge line comes from no document. Any other line that does not is left in, and then fails the source check.
    charges = {_norm(c.item_code) for c in figures.charges}
    extra = [line for line in lines if not _norm(line["from_doc_type"]) and _norm(line["item_code"]) in charges]
    if (sorted((_norm(c.item_code), Decimal(1), c.amount, figures.tax_code) for c in figures.charges)
            != sorted((_norm(line["item_code"]), _d(line["qty"]), _d(line["unit_price"]), _norm(line["tax_code"])) for line in extra)):
        found.append("charges")
    return [line for line in lines if line not in extra], found


def _cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


# The guards that every kind shares


def date_reasons(invoice_date: date, from_date: date, today: date) -> list[str]:
    return (["before_from_date"] if invoice_date < from_date else []) + (["invoice_date_in_future"] if invoice_date > today else [])


def creditor_reasons(reader: Any, creditor_code: str) -> list[str]:
    active = reader.creditor_active(creditor_code)
    return ["creditor_not_found"] if active is None else [] if active else ["creditor_inactive"]


def marker_reasons(reader: Any, row_id: str) -> list[str]:
    return ["marker_already_used"] if any(str(d["cancelled"]).upper() != "T" for d in reader.marker_docs(marker_for(row_id))) else []


def source_lines_of(rows: Iterable[Mapping[str, Any]], key: str) -> dict[int, SourceLine]:
    return {int(row[key]): SourceLine(_d(row["transfered_qty"] or 0), _norm(row["tax_code"])) for row in rows}


def planned(kind: str, creditor_code: str, approval: Approval | StockApproval, allocations: list[Allocation], judged: Mapping[int, SourceLine],
            figures: BillFigures | None = None) -> PostedPlan:
    """The plan, with AutoCount's own counter on each source line: the read-back proves it grew by the planned quantity.
    `judged` must come from the very rows the guards saw. A second read could already hold an invoice that a person saved
    in between, and then the same goods would be billed twice without an alert."""
    return PostedPlan(kind, creditor_code, invoice_no_mark(approval.invoice_no), approval.invoice_date, tuple(allocations),
                      {a.pc_dtl_key: judged[a.pc_dtl_key].transfered_qty for a in allocations}, figures)


# --------------------------------------------------------------------------
# The poster
# --------------------------------------------------------------------------


@dataclass
class RunSummary:
    counts: dict[str, int] = field(default_factory=dict)
    attention: list[str] = field(default_factory=list)
    failed: str | None = None  # the code of a run that failed (run_failed)

    def bump(self, key: str) -> None:
        self.counts[key] = self.counts.get(key, 0) + 1


class Poster:
    """Owns one run: reads the queue, decides each row, writes through the
    bridge, reads back by SQL and records every step in the ledger."""

    def __init__(self, settings: Settings, ledger: Ledger, queue: QueueFolder, reader: Any, bridge_factory: Callable[[], Any],
                 clock: Callable[[], datetime]):
        self.settings = settings
        self.ledger = ledger
        self.queue = queue
        self.reader = reader
        self.bridge_factory = bridge_factory
        self.clock = clock
        self._bridge: Any = None
        self.summary = RunSummary()
        self._start_clock()

    def _start_clock(self) -> None:
        self._started = self.clock()
        local = self._started.astimezone(SGT)
        self._today = local.date().isoformat()
        self._in_night_window = local.hour == NIGHT_WINDOW_HOUR
        self._refused_now = False  # AutoCount refused a login in this run
        self._night_try_logged = False
        self._ac2_work = False  # something in this run needed AutoCount
        self._posts: dict[str, int] = {}  # posts tried in this run, by kind
        self._unread: set[str] = set()  # rows whose approved file is there and could not be read again in this run

    # -- helpers ---------------------------------------------------------
    def bridge(self) -> Any:
        if self._bridge is None:
            self._bridge = self.bridge_factory()
        return self._bridge

    def _ac2_gate(self) -> str | None:
        """Asked right before each AutoCount call (post or cancel): None when the call may go ahead, else why
        not: LOGIN_REFUSED (a login was refused in this run, or a hold waits for the night window and this
        night's try is used up) or RUN_BUDGET (run_budget_seconds of this run have passed)."""

        self._ac2_work = True
        hold = self.ledger.login_hold
        if self._refused_now:
            return LOGIN_REFUSED
        if hold is not None and not self._night_try_logged and (not self._in_night_window or hold.night_try == self._today):
            return LOGIN_REFUSED
        if (self.clock() - self._started).total_seconds() >= self.settings.run_budget_seconds:
            return RUN_BUDGET
        if hold is not None and not self._night_try_logged:
            self.ledger.append("night_try", date=self._today)
            self._night_try_logged = True
        return None

    def _note_login(self, answer: Mapping[str, Any] | None, unknown: Mapping[str, str] | None) -> None:
        """A bridge answer that got past the login clears the hold."""
        if self.ledger.login_hold is not None and passed_login(answer, unknown):
            self.ledger.append("login_ok")

    def _login_refused(self, op: str) -> None:
        """STOP class: no further AutoCount call in this run; the hold is set (counted as a failed night when
        the run started in the window)."""
        self._refused_now = True
        self.ledger.append("login_refused", date=self._today, night=self._in_night_window, op=op)
        self._attention(LOGIN_REFUSED)

    def _deadline(self) -> datetime:
        return self.clock() + timedelta(seconds=self.settings.ac2["bridge_timeout_seconds"] + 60)

    def _attention(self, code: str) -> None:
        self.summary.attention.append(code)

    def _claims(self) -> Path:
        return self.settings.state_root / "claims"

    # -- run -------------------------------------------------------------
    def run(self) -> int:
        self._start_clock()
        self.ledger.append("run_start", book=self.settings.book, dry_run=self.settings.dry_run, live_ok=self.settings.live_ok)
        if (self.settings.state_root / "STOP").exists():
            self.ledger.append("run_stopped", reason="kill_switch")
            return EXIT_STOPPED
        try:
            self._reconcile_open_intents()
            approvals = list(self.queue.approvals())
            undos = list(self.queue.undos())
            self._refuse_early_undos({row_id for row_id, item in approvals if isinstance(item, StockApproval)}, undos)
            for row_id, item in approvals:
                self._note_readable(row_id, item)
                if isinstance(item, RefusedApproval):
                    self._hold_invalid(row_id, item)
                    continue
                self._handle_approval(item)
            self._hold_unread()
            for row_id, item in undos:
                if isinstance(item, PosterError):
                    self.ledger.append("undo_invalid", row_id=row_id, reason=item.code)
                    self._attention(item.code)
                    continue
                self._handle_undo(item)
            if self.ledger.login_hold is not None and not self.settings.dry_run and not self._ac2_work:
                # Nothing needs AutoCount: no login is owed, so nothing waits for the night.
                self.ledger.append("login_hold_cleared", reason="no_work")
            self._write_results()
        except PosterError as exc:
            self.ledger.append("run_failed", reason=exc.code)
            self.summary.failed = exc.code
            self._attention(exc.code)
        except Exception:
            # An unexpected error is raised as before, but first ends the run in the ledger, so the status files
            # of the next 24 hours still count it under run_failed (the error's text is never written).
            self.summary.failed = UNEXPECTED_ERROR
            self._attention(UNEXPECTED_ERROR)
            with contextlib.suppress(Exception):
                self.ledger.append("run_failed", reason=UNEXPECTED_ERROR)
                self.ledger.append("run_end", counts=self.summary.counts, attention=sorted(set(self.summary.attention)))
            raise
        self.ledger.append("run_end", counts=self.summary.counts, attention=sorted(set(self.summary.attention)))
        return EXIT_ATTENTION if self.summary.attention else EXIT_OK

    # -- approvals -------------------------------------------------------
    def _hold_unread(self) -> None:
        """A bill whose file cannot be read always has an answer, so that its row can say so: also one whose post was released
        (the server stopped in the middle of it), and one that a stop left without its answer. Its approval and the content
        first seen for it stay on record."""
        for row in self.ledger.rows.values():
            if row.cannot_read and row.status == "NEW":
                self.ledger.append("evaluated", row_id=row.row_id, status="HELD", approval_key=row.approval_key, payload_sha256=row.payload_sha256,
                                   reasons=[row.cannot_read])

    def _note_readable(self, row_id: str, item: Approval | StockApproval | RefusedApproval) -> None:
        row = self.ledger.rows.get(row_id)
        if row is not None and row.unreadable and not (isinstance(item, RefusedApproval) and item.approved_at is None):
            self.ledger.append("approval_readable", row_id=row_id)

    def _hold_invalid(self, row_id: str, refused: RefusedApproval) -> None:
        """A refused file answers the tick it names. It never takes away what is on record for a tick: a file cut short
        for a moment (Drive still writes it) names none, and a final answer stays the answer of its tick. A row without
        any answer yet is held, for no tick, once its file could not be read twice in a row. From then on the row's answer
        and the `status` command also say that the file cannot be read, so the alert leads to the bill."""
        code = refused.code
        row = self.ledger.row(row_id)
        key = f"{row_id}@{refused.approved_at}" if refused.approved_at else None
        if key is None:
            # One such run passes by itself; an alert comes when the next run cannot read the file either.
            if not row.unreadable:
                self.ledger.append("approval_unreadable", row_id=row_id, reason=code)
                return
            self._attention(code)
            self._unread.add(row_id)
            if row.cannot_read != code:
                self.ledger.append("approval_unreadable", row_id=row_id, reason=code, again=True)
            if row.approval_key is not None:
                return
        if row.status in ("POSTING", "POSTED", "CANCELLING"):
            self.ledger.append("approval_ignored", row_id=row_id, reason=code)
            self._attention(code)
            return
        if key in row.posted_keys or key in row.refused_keys:
            return  # as in _handle_approval: only a new tick makes a new approval
        if row.status != "HELD" or row.reasons != [code] or row.approved_at != refused.approved_at:
            # The first content seen for this tick stays on record, so other content is still refused (approval_changed_after_tick).
            first = row.payload_sha256 if key is not None and key == row.approval_key else None
            self.ledger.append("evaluated", row_id=row_id, status="HELD", approval_key=key, payload_sha256=first, reasons=[code])
        self.summary.bump("held")

    def evaluate(self, approval: Approval | StockApproval) -> Decision:
        """All guards of the approval's kind, read-only. A value that they cannot read holds this bill, never the run."""

        source = SOURCES[approval.kind]
        try:
            return source.evaluate(self.reader, self.settings, approval, self.clock().date())
        except UNFORESEEN_VALUE:
            return Decision(source.supplier(self.settings, approval), None, [NOT_JUDGED])

    def _source_moved(self, plan: PostedPlan) -> bool:
        """A last look before the post: someone billed (or gave back) one of the plan's source lines since it was judged."""
        now = SOURCES[plan.kind].source_lines(self.reader, plan.creditor_code, {a.pc_doc_key for a in plan.lines})
        return any(key not in now or now[key].transfered_qty != qty for key, qty in plan.transfered_before.items())

    def _handle_approval(self, approval: Approval | StockApproval) -> None:
        source = SOURCES[approval.kind]
        row = self.ledger.row(approval.row_id)
        if row.status in ("POSTING", "CANCELLING"):
            return  # reconciled at start or waiting for the bridge deadline
        if row.status == "POSTED":
            if approval.key != row.approval_key and approval.key not in row.posted_keys and approval.key not in row.refused_keys:
                # A tick seen while the PI stands is used up: it must never post
                # later, after an Undo (only a tick made after that may).
                self.ledger.append("approval_used_up", row_id=approval.row_id, approval_key=approval.key, reason="row_already_posted")
            return
        if approval.key in row.posted_keys or approval.key in row.refused_keys:
            return  # posted (maybe undone since) or refused once: only a new tick makes a new approval
        if approval.withdrawn:
            # The tick is gone, whatever the settings say: this approval never posts, also when the mark goes away.
            self._evaluated(approval, "HELD", ["approval_withdrawn"], None, source.retry(["approval_withdrawn"]))
            self.summary.bump("held")
            return
        if row.approval_key == approval.key and row.payload_sha256 != approval.payload_sha256 and row.payload_sha256 is not None:
            # The first payload_sha256 seen for this tick stays on record, so the changed file is held on every run,
            # never posted under the old tick: only a new tick (a new approved_at) tries again.
            if (row.status, row.reasons) != ("HELD", ["approval_changed_after_tick"]):
                self.ledger.append("evaluated", row_id=approval.row_id, status="HELD", approval_key=approval.key, payload_sha256=row.payload_sha256,
                                   reasons=["approval_changed_after_tick"], would=None, new_tick=True,
                                   invoice_no_last3=mask(approval.invoice_no)[-3:])
            self.summary.bump("held")
            return
        decision = self.evaluate(approval)
        if NOT_JUDGED in decision.reasons:
            self._attention(NOT_JUDGED)
        # An unknown supplier is held, not previewed, once posting is on.
        if self.settings.dry_run or (decision.supplier is not None and decision.supplier.dry_run):
            self._evaluated(approval, "DRY_RUN", decision.reasons, "hold" if decision.reasons else "post")
            self.summary.bump("dry_run")
            return
        if decision.reasons:
            self._evaluated(approval, "HELD", decision.reasons, None, source.retry(decision.reasons))
            self.summary.bump("held")
            return
        if self._source_moved(decision.plan):
            self.ledger.append("post_deferred", row_id=approval.row_id, reason="source_line_moved")  # the next run judges it afresh
            return
        why_not = self._ac2_gate()
        if why_not == LOGIN_REFUSED:
            # Waits for the night retry with no login; the approval is kept (retry "auto").
            self._evaluated(approval, "HELD", [LOGIN_REFUSED], None)
            self.summary.bump("waiting_login")
            self._attention(LOGIN_REFUSED)
            return
        if sum(self._posts.values()) >= self.settings.max_posts_per_run or self._posts.get(source.kind, 0) >= source.max_posts(self.settings):
            self.ledger.append("post_deferred", row_id=approval.row_id, reason="max_posts_per_run")
            return
        if why_not == RUN_BUDGET:
            self.ledger.append("post_deferred", row_id=approval.row_id, reason=RUN_BUDGET)
            return
        self._posts[source.kind] = self._posts.get(source.kind, 0) + 1
        self._post(approval, decision)

    def _evaluated(self, approval: Approval | StockApproval, status: str, reasons: list[str], would: str | None, retry: str = RETRY_AUTO) -> None:
        row = self.ledger.row(approval.row_id)
        if (row.status, row.approval_key, row.payload_sha256, row.reasons, row.would) == (status, approval.key, approval.payload_sha256, reasons, would):
            return  # unchanged since the last run: no new audit line
        self.ledger.append("evaluated", row_id=approval.row_id, status=status, approval_key=approval.key, payload_sha256=approval.payload_sha256,
                           reasons=reasons, would=would, invoice_no_last3=mask(approval.invoice_no)[-3:], **({} if retry == RETRY_AUTO else {"retry": retry}))

    def post_payload(self, approval: Approval | StockApproval, supplier: SupplierSettings | StockSupplier, allocations: Iterable[Allocation],
                     figures: BillFigures | None = None) -> dict[str, Any]:
        return {
            "book": self.settings.book, "creditor_code": supplier.creditor_code, "doc_date": approval.invoice_date.isoformat(),
            "supplier_invoice_no": approval.invoice_no, "ref_no2": marker_for(approval.row_id), "description": supplier.description,
            "from_doc_type": SOURCES[approval.kind].doc_type,
            "lines": [a.record() for a in allocations],
            **({"figures": figures.record()} if figures else {}),
        }

    def _post(self, approval: Approval | StockApproval, decision: Decision, *, proof: bool = False) -> None:
        plan = decision.plan
        bridge = self.bridge()  # credential and ADMINS checks happen before any intent is logged
        fence = "fence-" + secrets.token_hex(16)
        deadline = self._deadline()
        marker = marker_for(approval.row_id)
        payload = self.post_payload(approval, decision.supplier, plan.lines, plan.figures)
        self.ledger.append("post_intent", row_id=approval.row_id, approval_key=approval.key, payload_sha256=approval.payload_sha256, marker=marker,
                           fence=fence, deadline=deadline.isoformat(), lines=len(plan.lines), proof=proof, plan=plan.record())
        answer: dict[str, Any] | None
        unknown: dict[str, str] | None = None
        try:
            answer = bridge.post(fence, deadline, payload, self._claims())
        except BridgeOutcomeUnknown as exc:
            answer, unknown = None, exc.detail
            self._attention(str(exc))
        self._note_login(answer, unknown)
        self._settle_post(approval.row_id, approval.key, marker, answer, plan, unknown)

    def _settle_post(self, row_id: str, approval_key: str, marker: str, answer: dict[str, Any] | None, plan: PostedPlan | None,
                     unknown: dict[str, str] | None = None) -> None:
        """SQL decides: a live PI with our marker means posted, none means not."""

        detail = failure_detail(answer) or ({"detail": unknown} if unknown else {})

        live = [d for d in self.reader.marker_docs(marker) if str(d["cancelled"]).upper() != "T"]
        if len(live) > 1:
            self.ledger.append("posted", row_id=row_id, approval_key=approval_key, marker=marker, doc_no=str(live[-1]["doc_no"]),
                               doc_key=int(live[-1]["doc_key"]), reasons=["more_than_one_pi_with_marker"])
            self._attention("more_than_one_pi_with_marker")
            return
        if live:
            doc = live[0]
            reasons = []
            if answer is None or "error" in answer:
                reasons.append("posted_after_bridge_error")
                self._attention("posted_after_bridge_error")
            reasons += self._read_back(int(doc["doc_key"]), plan, marker)
            self.ledger.append("posted", row_id=row_id, approval_key=approval_key, marker=marker, doc_no=str(doc["doc_no"]), doc_key=int(doc["doc_key"]),
                               reasons=reasons, **detail)
            self.summary.bump("posted")
            return
        if is_login_refusal(answer):
            # Nothing reaches AddNew before the login, and SQL found no PI: safe to try the same approval again.
            self._login_refused("post")
            self.ledger.append("post_login_refused", row_id=row_id, approval_key=approval_key, reasons=[LOGIN_REFUSED],
                               detail={"stage": "login", "step": LOGIN_STEP, "code": LOGIN_FAILED_CODE})
            self.summary.bump("waiting_login")
            return
        if answer is not None and "error" not in answer:
            code = "post_unconfirmed"
        else:
            code = answer["error"] if answer else "bridge_no_answer"
        # Not retried for this approval: its result says retry "new_tick", and only a new tick (new approval) tries again.
        self.ledger.append("post_not_made", row_id=row_id, approval_key=approval_key, reasons=[code], **detail)
        if not code.startswith("ac2_refused_"):
            self._attention(code)
        self.summary.bump("held")

    def _read_back(self, doc_key: int, plan: PostedPlan | None, marker: str) -> list[str]:
        """What the row says about the read-back: every mismatch (with the alert), else a rounding within the limit."""
        if plan is None:
            found = ["readback_plan_missing"]
        else:
            try:
                figures = self.reader.pi_figures(doc_key) if plan.figures else None
                found = ["readback_mismatch_" + m for m in self._readback_mismatches(doc_key, plan, marker, figures)]
                if not found:
                    return ["rounding_difference"] if plan.figures and _d(figures["total"]) != plan.figures.total else []
            except UNFORESEEN_VALUE:
                found = ["readback_mismatch_unreadable"]  # the PI stands: a person looks at it, and the run goes on
        self._attention("readback_mismatch")
        return found

    def _readback_mismatches(self, doc_key: int, plan: PostedPlan, marker: str, figures: Mapping[str, Any] | None) -> list[str]:
        """By SQL after Save, every check, each failing one named once (a
        bounded list from a fixed set): the head; each PI line tied by exactly
        one DocTransfer row to its planned source line (document and line, item,
        qty, price) with that line's tax code; each source line's TransferedQty
        grown by exactly the planned quantity. AutoCount 2.2 never fills
        PIDTL.FromDocDtlKey on a transfer from a PC (VM proofs r8 and r9):
        the link lives in DocTransfer, so that is what proves it."""

        head, lines = self.reader.pi(doc_key)
        if head is None:
            return ["head_missing"]
        source_kind = SOURCES[plan.kind]
        found: list[str] = []
        if _norm(head["creditor_code"]) != _norm(plan.creditor_code):
            found.append("creditor")
        if invoice_no_mark(head["supplier_invoice_no"]) != plan.invoice_no_mark:
            found.append("supplier_invoice_no")
        if str(head["ref_no2"]) != marker:
            found.append("marker")
        doc_date = head["doc_date"]
        if (doc_date.date() if isinstance(doc_date, datetime) else doc_date) != plan.doc_date:
            found.append("doc_date")
        if plan.figures:
            lines, wrong = figure_mismatches(self.reader, doc_key, lines, plan.figures, figures)
            found += wrong
        if any(_norm(line["from_doc_type"]) != source_kind.doc_type for line in lines):
            found.append(source_kind.not_from_source)
        # The link: one DocTransfer row per PI line, from a source line, for the line's own qty, and none for a line not on this PI.
        links: dict[int, list[dict[str, Any]]] = {}
        for t in self.reader.pi_links(doc_key):
            links.setdefault(int(t["pi_dtl_key"] or 0), []).append(t)
        source: dict[int, tuple[int, int]] = {}
        for line in lines:
            mine = links.get(int(line["dtl_key"]), [])
            if len(mine) == 1 and _norm(mine[0]["from_doc_type"]) == source_kind.doc_type and _d(mine[0]["qty"]) == _d(line["qty"]):
                source[int(line["dtl_key"])] = (int(mine[0]["from_doc_key"] or 0), int(mine[0]["from_dtl_key"] or 0))
        if len(source) != len(lines) or set(links) - {int(line["dtl_key"]) for line in lines}:
            found.append("line_link")
        # Each PI line against its planned source line. A line with no clean link counts as (0, 0), so it never matches a plan line.
        want = sorted((a.pc_doc_key, a.pc_dtl_key, _norm(a.item_code), a.qty.normalize(), a.unit_price) for a in plan.lines)
        got = sorted((*source.get(int(line["dtl_key"]), (0, 0)), _norm(line["item_code"]), _d(line["qty"]).normalize(), _d(line["unit_price"]))
                     for line in lines)
        if [w[:4] for w in want] != [g[:4] for g in got]:
            found.append("lines")
        elif any(abs(g[4] - w[4]) > MONEY_TOLERANCE for g, w in zip(got, want)):
            found.append("unit_price")  # prices pair up only once the lines do
        now = source_kind.source_lines(self.reader, plan.creditor_code, {a.pc_doc_key for a in plan.lines})
        # each PI line carries its source line's tax code (NR for Brimag at go-live)
        if any(source.get(int(line["dtl_key"]), (0, 0))[1] not in now
               or _norm(line["tax_code"]) != now[source[int(line["dtl_key"])][1]].tax_code for line in lines):
            found.append("tax_code")
        planned: dict[int, Decimal] = {}
        for a in plan.lines:
            planned[a.pc_dtl_key] = planned.get(a.pc_dtl_key, Decimal(0)) + a.qty
        if any(key not in now or key not in plan.transfered_before or now[key].transfered_qty - plan.transfered_before[key] != qty
               for key, qty in planned.items()):
            found.append(source_kind.counter)
        return found

    # -- crash recovery --------------------------------------------------
    def _reconcile_open_intents(self) -> None:
        now = self.clock()
        for row in list(self.ledger.rows.values()):
            if row.status not in ("POSTING", "CANCELLING"):
                continue
            if row.intent_deadline and datetime.fromisoformat(row.intent_deadline) > now:
                self.ledger.append("intent_waiting", row_id=row.row_id, status=row.status)
                continue
            if row.status == "POSTING":
                live = [d for d in self.reader.marker_docs(row.marker or "") if str(d["cancelled"]).upper() != "T"]
                if live:
                    self._settle_post(row.row_id, row.approval_key or "", row.marker or "", None, PostedPlan.read(row.plan))
                    self._attention("post_recovered_after_crash")
                else:
                    self.ledger.append("post_released", row_id=row.row_id, reason="no_pi_with_marker_after_deadline")
            else:
                self._settle_cancel(row.row_id, None, None)
                self._attention("cancel_recovered_after_crash")

    # -- undo ------------------------------------------------------------
    def _refuse_early_undos(self, stock_rows: set[str], undos: list[tuple[str, UndoRequest | PosterError]]) -> None:
        """An undo of a stock bill that is not posted yet is refused before the approvals are read: else this run would
        post the bill and cancel it at once, and AutoCount never takes that supplier invoice number again."""
        for row_id, item in undos:
            if row_id in stock_rows and isinstance(item, UndoRequest) and self.ledger.row(row_id).status not in ("POSTING", "POSTED", "CANCELLING"):
                self._handle_undo(item)

    def _handle_undo(self, undo: UndoRequest) -> None:
        if undo.key in self.ledger.undo_done:
            return
        row = self.ledger.rows.get(undo.row_id)
        if row is None or row.status != "POSTED":
            state = row.status if row else "NEW"
            if state in ("POSTING", "CANCELLING"):
                return  # try again after the open intent settles
            self.ledger.append("undo_processed", row_id=undo.row_id, undo_key=undo.key, outcome="ignored_row_not_posted", row_status=state)
            return
        if self.settings.dry_run:
            self.ledger.append("undo_waiting", row_id=undo.row_id, reason="dry_run")
            self._attention("undo_waiting_dry_run")
            return
        head, _lines = self.reader.pi(int(row.doc_key or 0))
        if head is None or str(head["ref_no2"]) != row.marker or str(head["doc_no"]) != row.doc_no:
            # Only a PI this poster made, still carrying its marker, is ever cancelled.
            self.ledger.append("cancel_not_made", row_id=undo.row_id, reasons=["undo_pi_not_ours"])
            self.ledger.append("undo_processed", row_id=undo.row_id, undo_key=undo.key, outcome="POSTED")
            self._attention("undo_pi_not_ours")
            return
        why_not = self._ac2_gate()
        if why_not is not None:
            # The undo file stays pending (no undo_processed) and is tried by a later run.
            hold = self.ledger.login_hold
            if why_not != LOGIN_REFUSED or hold is None or undo.key not in hold.waiting_undos:
                self.ledger.append("undo_waiting", row_id=undo.row_id, undo_key=undo.key, reason=why_not)
            if why_not == LOGIN_REFUSED:
                self._attention(LOGIN_REFUSED)
            return
        bridge = self.bridge()
        fence = "fence-" + secrets.token_hex(16)
        deadline = self._deadline()
        # AutoCount's counter on each source line, just before the undo: the read-back proves the cancel gave the PI's quantities back,
        # also in a later run when this one stops halfway.
        before = self._transfered(row, str(head["creditor_code"]))
        self.ledger.append("cancel_intent", row_id=undo.row_id, undo_key=undo.key, doc_no=row.doc_no, fence=fence, deadline=deadline.isoformat(),
                           transfered_before=counters_record(before))
        payload = {"book": self.settings.book, "doc_key": row.doc_key, "doc_no": row.doc_no, "ref_no2": row.marker}
        answer: dict[str, Any] | None
        unknown: dict[str, str] | None = None
        try:
            answer = bridge.cancel(fence, deadline, payload, self._claims())
        except BridgeOutcomeUnknown as exc:
            answer, unknown = None, exc.detail
            self._attention(str(exc))
        self._note_login(answer, unknown)
        self._settle_cancel(undo.row_id, undo.key, answer, unknown)

    def _settle_cancel(self, row_id: str, undo_key: str | None, answer: dict[str, Any] | None, unknown: dict[str, str] | None = None) -> None:
        row = self.ledger.row(row_id)
        head, _lines = self.reader.pi(int(row.doc_key or 0))
        if head is not None and str(head["cancelled"]).upper() == "T":
            reasons = ["undo_readback_" + name for name in self._undo_mismatches(row, str(head["creditor_code"]))]
            if reasons:
                self._attention("undo_readback_mismatch")
            self.ledger.append("cancelled", row_id=row_id, doc_no=row.doc_no, reasons=reasons)
            self.summary.bump("cancelled")
        elif undo_key is not None and is_login_refusal(answer):
            # SQL shows the PI is not cancelled and the login was refused: the undo is not used up.
            self._login_refused("cancel")
            self.ledger.append("cancel_login_refused", row_id=row_id, undo_key=undo_key, reasons=["undo_" + LOGIN_REFUSED],
                               detail={"stage": "login", "step": LOGIN_STEP, "code": LOGIN_FAILED_CODE})
            self.summary.bump("waiting_login")
            return
        else:
            code = (answer or {}).get("error") or ("cancel_unconfirmed" if answer is not None else "bridge_no_answer")
            self.ledger.append("cancel_not_made", row_id=row_id, reasons=["undo_" + code], **(failure_detail(answer) or ({"detail": unknown} if unknown else {})))
            self._attention("undo_failed")
        if undo_key is not None:
            self.ledger.append("undo_processed", row_id=row_id, undo_key=undo_key, outcome=self.ledger.row(row_id).status)

    @staticmethod
    def _source(row: RowState) -> Any:
        """The kind of document the row's PI was made from; a PI posted before plans were stored is a consignment one."""
        plan = PostedPlan.read(row.plan)
        return SOURCES[plan.kind if plan else ConsignmentSource.kind]

    def _taken(self, row: RowState) -> list[dict[str, Any]]:
        """The DocTransfer rows from the source lines to the row's PI. AutoCount keeps them after a cancel (VM proof r9),
        so they still say what the PI took."""
        doc_type = self._source(row).doc_type
        return [t for t in self.reader.pi_links(int(row.doc_key or 0)) if _norm(t["from_doc_type"]) == doc_type]

    def _transfered(self, row: RowState, creditor_code: str) -> dict[int, Decimal]:
        """AutoCount's counter on each line that the row's PI took from."""
        links = self._taken(row)
        now = self._source(row).source_lines(self.reader, creditor_code, {int(t["from_doc_key"] or 0) for t in links})
        return {key: now[key].transfered_qty for key in sorted({int(t["from_dtl_key"] or 0) for t in links}) if key in now}

    def _undo_mismatches(self, row: RowState, creditor_code: str) -> list[str]:
        """After a confirmed cancel, with or without a crash in between: what it did not put right."""
        source = self._source(row)
        wrong: list[str] = []
        try:
            wrong += source.undo_mismatches(self.reader, int(row.doc_key or 0))
            if self._undo_qty_not_returned(row, creditor_code, counters_read(row.cancel_before)):
                wrong.append(source.counter)
        except UNFORESEEN_VALUE:
            wrong.append("unreadable")  # the PI is cancelled: a person looks at the source lines, and the run goes on
        return wrong

    def _undo_qty_not_returned(self, row: RowState, creditor_code: str, before: Mapping[int, Decimal]) -> bool:
        """Each source line's TransferedQty must have fallen by exactly the qty that the PI took from it."""

        taken: dict[int, Decimal] = {}
        for t in self._taken(row):
            key = int(t["from_dtl_key"] or 0)
            taken[key] = taken.get(key, Decimal(0)) + _d(t["qty"])
        after = self._transfered(row, creditor_code)
        return not taken or any(key not in after or key not in before or before[key] - after[key] != qty for key, qty in taken.items())

    # -- results ---------------------------------------------------------
    def _write_results(self) -> None:
        # A file that cannot be read is said again, with a new `at`, on every run that tried: a reader then knows that it is
        # about the tick made meanwhile too. These come last, so a folder that takes no writes holds back no other answer.
        # A run in which the file is missing did not try, so it leaves that answer as it is.
        for row in sorted(self.ledger.rows.values(), key=lambda r: r.cannot_read is not None):
            record = result_record(row, self.settings, self.clock().isoformat())
            if record is None:
                continue
            current = self.queue.read_result(row.row_id)
            stable = {k: v for k, v in record.items() if k != "at"}
            tried = "approved_file_unreadable" in record and row.row_id in self._unread
            if not tried and isinstance(current, dict) and {k: v for k, v in current.items() if k != "at"} == stable:
                continue
            self.queue.write_result(row.row_id, record)
            self.ledger.append("result_written", row_id=row.row_id, status=row.status)

    # -- test-book proof -------------------------------------------------
    def proof_native_duplicate(self, row_id: str) -> dict[str, Any]:
        """Test book only: posts an approval whose ONLY failing guard is the
        duplicate supplier invoice number (held by a live document, or only
        by cancelled ones), to prove AutoCount refuses it too. Any other
        failing guard, or any other book, refuses the proof."""

        if self.settings.book != TEST_BOOK or self.settings.live_ok or self.settings.dry_run:
            raise PosterError("proof_needs_test_book_posting_on")
        found = {rid: item for rid, item in self.queue.approvals()}
        approval = found.get(row_id)
        if not isinstance(approval, (Approval, StockApproval)):
            raise PosterError("proof_approval_missing")
        if self.ledger.row(row_id).status not in ("NEW", "HELD", "DRY_RUN"):
            raise PosterError("proof_row_not_open")
        decision = self.evaluate(approval)
        if (decision.reasons not in (["supplier_invoice_no_used"], ["supplier_invoice_no_used_by_cancelled"]) or decision.plan is None
                or not decision.supplier.enabled):
            raise PosterError("proof_guards_not_only_duplicate")
        before = self.reader.counts()
        self._post(approval, decision, proof=True)
        after = self.reader.counts()
        self._write_results()
        return {"row_status": self.ledger.row(row_id).status, "reasons": self.ledger.row(row_id).reasons, "pi_rows_before": before["pi_rows"],
                "pi_rows_after": after["pi_rows"]}

    def transfer_preview(self, row_id: str) -> dict[str, Any]:
        """Test book only, the same with dry_run on or off: for one approved
        row whose guards all pass, the bridge runs a post's steps and its
        pre-save check with no claim and no Save. Writes nothing to the
        ledger, the queue or the book."""

        if self.settings.book != TEST_BOOK or self.settings.live_ok:
            raise PosterError("preview_test_book_only")
        approval = dict(self.queue.approvals()).get(row_id)
        if not isinstance(approval, (Approval, StockApproval)):
            raise PosterError("preview_approval_missing")
        decision = self.evaluate(approval)
        if approval.withdrawn or decision.reasons or decision.plan is None:
            return {"ok": False, "error": "row_would_hold", "reasons": decision.reasons or ["approval_withdrawn"]}
        return self.bridge().transfer_preview(self.post_payload(approval, decision.supplier, decision.plan.lines, decision.plan.figures))


# --------------------------------------------------------------------------
# The status file for the daily health check
# --------------------------------------------------------------------------


def status_result(exit_code: int, failed: bool) -> str:
    if failed:
        return "failed"
    return {EXIT_OK: "ok", EXIT_ATTENTION: "attention", EXIT_STOPPED: "stopped", EXIT_LOCKED: "locked"}.get(exit_code, "failed")


def status_attention(codes: Iterable[Any]) -> dict[str, int]:
    """Every closed code, in order, with how many times it is in `codes`; any other code counts under "unknown"."""
    counts = {code: 0 for code in (*STATUS_ATTENTION_CODES, STATUS_UNKNOWN)}
    for code in codes:
        key = code if code in STATUS_ATTENTION_CODES else STATUS_UNKNOWN
        counts[key] = min(counts[key] + 1, STATUS_COUNT_MAX)
    return counts


def attention_24h(ledger: Ledger, now: datetime) -> list[Any]:
    """The attention codes of every run that ended in the 24 hours up to `now` (this run included), each run's
    codes once (run_end keeps them without repeats, plus run_failed for a run that failed). The task runs every
    15 minutes, so a problem of the day must outlive the runs after it until the 07:30 health check."""
    since = now - timedelta(hours=24)
    return [code for at, codes in ledger.run_attention if since < datetime.fromisoformat(at) <= now for code in dict.fromkeys(codes)]


def status_rows(ledger: Ledger, now: datetime) -> dict[str, int]:
    """Row counts from the ledger: held and tried again by itself (a guard hold), held until a person acts (a new
    tick, or a stock bill that staff key by hand), held until the night login retry, PIs posted in the last 24 hours,
    and dry-run answers."""
    rows = list(ledger.rows.values())
    waiting = [r for r in rows if r.status == "HELD" and r.retry == RETRY_AUTO and r.reasons == [LOGIN_REFUSED]]
    since = now - timedelta(hours=24)
    return {
        "held_auto": sum(1 for r in rows if r.status == "HELD" and r.retry == RETRY_AUTO) - len(waiting),
        "held_new_tick": sum(1 for r in rows if r.status == "HELD" and r.retry != RETRY_AUTO),
        "waiting_login": len(waiting),
        "posted_24h": sum(1 for at in ledger.posted_at if datetime.fromisoformat(at) > since),
        "dry_run": sum(1 for r in rows if r.status == "DRY_RUN"),
    }


def build_status(*, finished: datetime, settings: Settings, exit_code: int, failed: bool, attention: Iterable[str],
                 ledger: Ledger | None) -> dict[str, Any]:
    """The status of one run. `attention`, `rows` and `login_hold` come from the ledger: `attention` counts, per
    code, the runs of the last 24 hours that raised it. When the run could not read the ledger (locked out, or
    failed before reading it) `rows` and `login_hold` are null and `attention` holds this run's codes only."""
    result = status_result(exit_code, failed)
    if ledger is not None:
        codes = attention_24h(ledger, finished)
    else:
        codes = list(dict.fromkeys(attention))
    if result == "failed" and "run_failed" not in codes:
        codes.append("run_failed")  # a failed run the ledger could not record (or that never read it)
    hold = ledger.login_hold if ledger is not None else None
    status = {
        "schema": STATUS_SCHEMA,
        "finished_at": finished.astimezone(SGT).replace(microsecond=0).isoformat(),
        "book_live": settings.book == LIVE_BOOK,
        "dry_run": settings.dry_run,
        "exit": exit_code,
        "result": result,
        "attention": status_attention(codes),
        "login_hold": None if hold is None else {"since": hold.since, "night_failures": hold.night_failures},
        "rows": None if ledger is None else status_rows(ledger, finished),
    }
    check_status(status)
    return status


def _status_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= STATUS_COUNT_MAX


def check_status(status: Any) -> None:
    """The closed status-file contract (the daily health check reads the same shape)."""

    def need(ok: bool, what: str) -> None:
        if not ok:
            raise PosterError("status_%s_invalid" % what)

    need(isinstance(status, dict) and list(status) == list(STATUS_KEYS), "keys")
    need(status["schema"] == STATUS_SCHEMA, "schema")
    need(isinstance(status["finished_at"], str) and STATUS_FINISHED_RE.match(status["finished_at"]) is not None, "finished_at")
    need(isinstance(status["book_live"], bool) and isinstance(status["dry_run"], bool), "settings")
    need(status["result"] in STATUS_RESULTS, "result")
    need(type(status["exit"]) is int and status["exit"] in STATUS_RESULTS[status["result"]], "exit")
    attention = status["attention"]
    need(isinstance(attention, dict) and list(attention) == [*STATUS_ATTENTION_CODES, STATUS_UNKNOWN]
         and all(_status_count(n) for n in attention.values()), "attention")
    need(status["result"] != "failed" or attention["run_failed"] > 0, "attention")
    rows, hold = status["rows"], status["login_hold"]
    need(rows is not None or status["result"] in ("locked", "failed"), "rows")
    need(rows is None or (isinstance(rows, dict) and list(rows) == list(STATUS_ROW_KEYS) and all(_status_count(n) for n in rows.values())), "rows")
    need(hold is None or (rows is not None and isinstance(hold, dict) and list(hold) == ["since", "night_failures"]
                          and isinstance(hold["since"], str) and DATE_RE.match(hold["since"]) is not None
                          and _status_count(hold["night_failures"])), "login_hold")


class StatusFolder:
    """Owns the status folder: checked before every write (an existing full path outside the private state
    folder and the queue folder), written in place only, never by a rename (publish_in_place)."""

    def __init__(self, folder: str | Path, settings: Settings):
        self.folder = Path(folder)
        self.settings = settings

    def check(self) -> Path:
        if not (self.folder.is_absolute() and self.folder.is_dir()):
            raise PosterError("status_dir_invalid")
        resolved = self.folder.resolve()
        for private in (self.settings.state_root, self.settings.queue_root):
            root = private.resolve()
            if resolved == root or root in resolved.parents:
                raise PosterError("status_dir_invalid")
        return resolved

    def write(self, status: Mapping[str, Any]) -> None:
        check_status(status)
        folder = self.check()
        try:
            publish_in_place(folder / STATUS_NAME, (json.dumps(status, indent=2) + "\n").encode("utf-8"))
        except OSError:
            raise PosterError("write_failed") from None


class RunStatus:
    """Leaves the status of one `run` in the status folder, whatever the run's outcome. It never changes the
    run or its exit code: a refused folder or a failed write only changes the one line it writes to stderr."""

    def __init__(self, folder: str | Path, settings: Settings, clock: Callable[[], datetime], stderr: Any = None):
        self.folder = StatusFolder(folder, settings)
        self.settings = settings
        self.clock = clock
        self.stderr = stderr

    def write(self, exit_code: int, *, failed: bool, attention: Iterable[str], ledger: Ledger | None) -> None:
        try:
            self.folder.write(build_status(finished=self.clock(), settings=self.settings, exit_code=exit_code, failed=failed,
                                           attention=attention, ledger=ledger))
            line = "written"
        except PosterError as exc:
            line = exc.code if exc.code in STATUS_LINES else "internal_error"
        except Exception:  # noqa: BLE001 - a status bug must never change the run's result
            line = "internal_error"
        (self.stderr or sys.stderr).write(json.dumps({"ap_poster_status": line}, sort_keys=True) + "\n")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

COMMANDS = ("check-config", "probe", "check-schema", "check-rights", "session-smoke", "transfer-preview", "run", "status", "counts",
            "proof-native-duplicate")


def check_rights(reader: Any, user_id: str, expected: list[str]) -> dict[str, Any]:
    """Read only: the posting user's granted AutoCount rights (its own and its
    groups') must be exactly the expected list, and it must not be in ADMINS."""

    groups = reader.user_groups(user_id)
    granted = sorted(set(reader.user_rights(user_id)), key=str.upper)
    want = {r.upper(): r for r in expected}
    have = {r.upper(): r for r in granted}
    admin = reader.user_is_admin(user_id)
    missing = sorted((want[k] for k in want.keys() - have.keys()), key=str.upper)
    extra = sorted((have[k] for k in have.keys() - want.keys()), key=str.upper)
    return {"ok": bool(groups) and not admin and not missing and not extra, "user": user_id, "groups": groups, "in_admins": admin,
            "granted": granted, "missing": missing, "extra": extra}


def _emit(value: Mapping[str, Any]) -> None:
    print(json.dumps(value, sort_keys=True, default=str))


def main(argv: list[str] | None = None, *, reader_factory: Callable[[Settings], Any] | None = None,
         bridge_factory: Callable[[Settings], Any] | None = None, clock: Callable[[], datetime] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="xb_ap_poster", description="AutoCount AP poster (consignment and stock bills to PI). Dry run unless the settings say otherwise.")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--settings", required=True)
    parser.add_argument("--row-id")
    parser.add_argument("--user")
    parser.add_argument("--status-dir", help="run only: the Drive-synced folder that gets last_run_status.json after the run")
    args = parser.parse_args(argv)
    now = clock or (lambda: datetime.now(timezone(timedelta(hours=8))))
    if args.status_dir is not None and args.command != "run":
        _emit({"ok": False, "error": "status_dir_run_only"})
        return EXIT_USAGE
    try:
        settings = load_settings(args.settings)
    except PosterError as exc:
        _emit({"ok": False, "error": exc.code})
        return EXIT_USAGE
    # The run's status is left in the status folder however the run ends (bad settings aside: the health check
    # then finds the status file growing old).
    status = RunStatus(args.status_dir, settings, now) if args.status_dir is not None else None
    ledger: Ledger | None = None
    if args.command == "check-config":
        # A queue_root the server cannot see (for example a Drive folder moved, or not shared with the server's
        # Drive account) would otherwise fail only at the first run.
        if not settings.queue_root.is_dir():
            _emit({"ok": False, "error": "queue_root_missing", "settings": settings.summary()})
            return EXIT_USAGE
        for sub in ("approved", "undo", "results"):
            if not (settings.queue_root / sub).is_dir():
                _emit({"ok": False, "error": f"queue_{sub}_folder_missing", "settings": settings.summary()})
                return EXIT_USAGE
        _emit({"ok": True, "settings": settings.summary()})
        return EXIT_OK
    if args.command == "probe":
        report = (bridge_factory(settings) if bridge_factory else Bridge(settings, None)).probe()
        _emit(report)
        return EXIT_OK if report.get("supported") is True else EXIT_ATTENTION
    reader = (reader_factory or SqlReader)(settings)

    def make_bridge() -> Any:
        if bridge_factory is not None:
            return bridge_factory(settings)
        credential = load_credential(settings.ac2["credential_target"])
        if reader.user_is_admin(credential.user_id):
            raise PosterError("ac2_user_is_admins_member")
        return Bridge(settings, credential)

    try:
        if args.command == "session-smoke":
            # Read only, and the same with dry_run on or off.
            report = make_bridge().session_smoke()
            _emit(report)
            return EXIT_OK if report.get("ok") is True else EXIT_ATTENTION
        if args.command == "check-schema":
            missing = reader.missing_columns()
            _emit({"ok": not missing, "book": reader.db_name(), "missing_columns": missing})
            return EXIT_OK if not missing else EXIT_ATTENTION
        if args.command == "counts":
            _emit({"ok": True, "book": settings.book, "counts": reader.counts()})
            return EXIT_OK
        if args.command == "check-rights":
            if not args.user or not USER_ID_RE.match(args.user) or args.user.lower() == "sa":
                _emit({"ok": False, "error": "user_invalid"})
                return EXIT_USAGE
            if not settings.ac2["expected_rights"]:
                _emit({"ok": False, "error": "expected_rights_not_set"})
                return EXIT_USAGE
            report = check_rights(reader, args.user, settings.ac2["expected_rights"])
            _emit(report)
            return EXIT_OK if report["ok"] else EXIT_ATTENTION
        with run_lock(settings.state_root):
            ledger = Ledger(settings.state_root / "audit.jsonl", now)
            if args.command == "status":
                hold = ledger.login_hold
                _emit({"ok": True, "rows": {r.row_id: {"status": r.status, "doc_no": r.doc_no, "reasons": r.reasons,
                                                       **({"approved_file_unreadable": r.cannot_read} if r.cannot_read else {})} for r in ledger.rows.values()},
                       "login_hold": None if hold is None else {"since": hold.since, "night_failures": hold.night_failures, "night_try": hold.night_try}})
                return EXIT_OK
            poster = Poster(settings, ledger, QueueFolder(settings.queue_root), reader, make_bridge, now)
            if args.command == "transfer-preview":
                if not args.row_id or not ROW_ID_RE.match(args.row_id):
                    _emit({"ok": False, "error": "row_id_invalid"})
                    return EXIT_USAGE
                report = poster.transfer_preview(args.row_id)
                _emit(report)
                return EXIT_OK if report.get("ok") is True else EXIT_ATTENTION
            if args.command == "proof-native-duplicate":
                if not args.row_id or not ROW_ID_RE.match(args.row_id):
                    _emit({"ok": False, "error": "row_id_invalid"})
                    return EXIT_USAGE
                _emit({"ok": True, "proof": poster.proof_native_duplicate(args.row_id)})
                return EXIT_OK
            code = poster.run()
            _emit({"ok": code == EXIT_OK, "exit": code, "counts": poster.summary.counts, "attention": sorted(set(poster.summary.attention))})
            if status is not None:
                status.write(code, failed=poster.summary.failed is not None, attention=poster.summary.attention, ledger=ledger)
            return code
    except PosterError as exc:
        _emit({"ok": False, "error": exc.code})
        code = EXIT_LOCKED if exc.code == "poster_already_running" else EXIT_ATTENTION
        if status is not None:
            locked = code == EXIT_LOCKED  # another run holds the lock: it leaves its own status when it ends
            status.write(code, failed=not locked, attention=[] if locked else [exc.code], ledger=None)
        return code
    except Exception:
        # An unexpected error still leaves a failed status (Python then exits 1 with the error, as before). A run
        # that read the ledger has recorded the failure there, so the status counts it with the day's other runs.
        if status is not None:
            status.write(EXIT_USAGE, failed=True, attention=[], ledger=ledger)
        raise
    finally:
        reader.close()


if __name__ == "__main__":
    sys.exit(main())
