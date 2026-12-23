"""The AutoCount list files of AP approvals: accounts and purchase tax codes (#197 row 26).

A step of the hourly AR/AP export (scripts/autocount_arap_aging.py), off by default (ap_lists.enabled).
It writes ac2_accounts_latest.csv and ac2_tax_codes_latest.csv next to the supplier list, in the form
the n8n workflow AP Approvals - Refresh Lists reads (docs/ap_approvals.md).

* Read-only, on its own connection after every AR/AP file and email of the run: a problem here can
  never stop or delay them. The same identity check, and SELECT texts the export checks like its own.
* Each list is read twice and must be the same both times. dbo.ChangeCount is not used: nobody has
  proved that its Account row moves when GLMast changes.
* Both files are published together, archive first, then Drive, or not at all. An empty, doubled or
  odd list is never published: the last good files stay and ap_lists_status names the reason, which
  the daily health check reports.
* The status carries closed codes and row counts only, never a code or a name.
"""

import copy
import csv
import io
import re
import time
from decimal import Decimal
from pathlib import Path

import autocount_stock_balance_hourly as stock
from csv_safety import safe_csv_row

ACCOUNTS_NAME = "ac2_accounts_latest.csv"
TAX_CODES_NAME = "ac2_tax_codes_latest.csv"
ACCOUNT_COLUMNS = ("as_at_local", "code", "name", "type", "active")
TAX_CODE_COLUMNS = ("as_at_local", "code", "rate", "description")

DISABLED = "disabled"
UPDATED = "updated"
READ_FAILED = "read_failed"
NOT_USABLE = "not_usable"
WRITE_FAILED = "write_failed"
DELIVERY_FAILED = "delivery_failed"
ERROR = "error"
SKIPPED_LOCKED = "skipped_locked"
SKIPPED_CONFIG = "skipped_config_invalid"

DEFAULT_AP_LISTS = {"enabled": False}

# What Refresh Lists accepts (n8n-workflows/shared/xb_ap_approvals.js: AP_CODE_RE, AP_MAX_ROWS).
CODE_RE = re.compile(r"[\x21-\x7E](?:[\x20-\x7E]{0,22}[\x21-\x7E])?")
MAX_ROWS = 2000

ATTEMPTS = 2
# The tables are small. These limits keep a busy server from holding the run and its lock for long.
MAX_QUERY_SECONDS = 15
MAX_LOCK_WAIT_MS = 5000

# Customer and supplier accounts are the ones the debtor and creditor masters name; a header is an
# account that another account sits under. AutoCount has no active mark for an account.
QUERIES = {
    "ap_list_accounts": (
        "SELECT g.AccNo, g.Description, g.AccType, t.Description AS TypeName, "
        "CASE WHEN EXISTS (SELECT 1 FROM dbo.Debtor AS d WHERE d.AccNo = g.AccNo) THEN 1 ELSE 0 END AS IsCustomer, "
        "CASE WHEN EXISTS (SELECT 1 FROM dbo.Creditor AS s WHERE s.AccNo = g.AccNo) THEN 1 ELSE 0 END AS IsSupplier, "
        "CASE WHEN EXISTS (SELECT 1 FROM dbo.GLMast AS c WHERE c.ParentAccNo = g.AccNo) THEN 1 ELSE 0 END AS IsHeader "
        "FROM dbo.GLMast AS g LEFT JOIN dbo.AccType AS t ON t.AccType = g.AccType ORDER BY g.AccNo"
    ),
    "ap_list_tax_codes": (
        "SELECT x.TaxCode, x.TaxRate, x.Description, x.IsActive, x.SupplyPurchase FROM dbo.TaxCode AS x "
        "ORDER BY x.TaxCode"
    ),
}


class ListNotUsable(Exception):
    """A list that Refresh Lists would refuse, or that would mislead: nothing is published."""


def validate(settings):
    if not isinstance(settings["ap_lists"]["enabled"], bool):
        raise stock.ConfigError("ap_lists.enabled must be true or false")


def bounded(settings):
    """The settings with the lists' own, shorter SQL limits."""
    out = copy.deepcopy(settings)
    read = out["read"]
    read["query_timeout_seconds"] = min(read["query_timeout_seconds"], MAX_QUERY_SECONDS)
    read["lock_timeout_ms"] = min(read["lock_timeout_ms"], MAX_LOCK_WAIT_MS)
    return out


def _text(value):
    return "" if value is None else str(value).strip()


def _one_of(value, yes, no):
    """True for `yes`, False for `no`. Any other mark is never guessed."""
    if value not in (yes, no):
        raise ListNotUsable("a mark column held another value")
    return value == yes


def _rate(value):
    """A percentage without spare zeros: 9.000000 -> 9, 8.500000 -> 8.5."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ListNotUsable("a rate was not a number")
    return format(value.normalize(), "f")


def _checked(rows):
    codes = [row["code"] for row in rows]
    if not 1 <= len(codes) <= MAX_ROWS or len(set(codes)) != len(codes):
        raise ListNotUsable("the list is empty, too long or has a code twice")
    if not all(CODE_RE.fullmatch(code) for code in codes):
        raise ListNotUsable("a code is empty or odd")
    return sorted(rows, key=lambda row: row["code"])


def account_rows(raw):
    """The accounts a bill can be booked to: no customer, supplier or header account. Pure."""
    return _checked([
        {"code": _text(row["AccNo"]), "name": _text(row["Description"]),
         "type": _text(row["TypeName"]) or _text(row["AccType"]), "active": "true"}
        for row in raw
        if not any([_one_of(row[mark], 1, 0) for mark in ("IsCustomer", "IsSupplier", "IsHeader")])
    ])


def tax_code_rows(raw):
    """The active purchase tax codes. Pure."""
    return _checked([
        {"code": _text(row["TaxCode"]), "rate": _rate(row["TaxRate"]), "description": _text(row["Description"])}
        for row in raw
        if all([_one_of(row["SupplyPurchase"], "P", "S"), _one_of(row["IsActive"], "T", "F")])
    ])


def render(columns, rows, as_at_local):
    """The CSV form of the AR/AP files: UTF-8 with a byte-order mark, formula cells made safe."""
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(safe_csv_row(dict(row, as_at_local=as_at_local), list(columns)))
    return buffer.getvalue().encode("utf-8-sig")


class ApListsExport:
    """Reads, checks and publishes the two list files of one run. Never raises."""

    def __init__(self, settings, source, archive_root, delivery_root, environ=None, sleep=time.sleep):
        self.settings = settings
        self.source = source
        self.archive_root = Path(archive_root)
        self.delivery_root = Path(delivery_root) if delivery_root else None
        self.environ = environ
        self.sleep = sleep

    def run(self, locked, run_id):
        """Returns {ap_lists_status, ap_lists_rows}. locked: this run holds the export's lock."""
        rows = None
        if not self.settings["ap_lists"]["enabled"]:
            status = DISABLED
        elif not locked:
            status = SKIPPED_LOCKED
        else:
            status, rows = self._export(run_id[:8])
        return {"ap_lists_status": status, "ap_lists_rows": rows}

    def _export(self, tag):
        try:
            try:
                raw, sql_now = self._read()
            except (stock.SourceReadError, stock.SourceLockTimeout, stock.CredentialUnavailableError, stock.RunFailure):
                return READ_FAILED, None
            as_at_local = stock._as_local(sql_now, stock.load_zone(self.settings["timezone"]))
            accounts = account_rows(raw["ap_list_accounts"])
            tax_codes = tax_code_rows(raw["ap_list_tax_codes"])
            files = [(ACCOUNTS_NAME, render(ACCOUNT_COLUMNS, accounts, as_at_local)),
                     (TAX_CODES_NAME, render(TAX_CODE_COLUMNS, tax_codes, as_at_local))]
            if not self._publish(self.archive_root, files, tag):
                return WRITE_FAILED, None
            if self.delivery_root and not self._publish(self.delivery_root, files, tag):
                return DELIVERY_FAILED, None
            return UPDATED, {"accounts": len(accounts), "tax_codes": len(tax_codes)}
        except ListNotUsable:
            return NOT_USABLE, None
        except Exception:  # noqa: BLE001 - a list bug must never change the export's result.
            return ERROR, None

    def _read(self):
        """Both lists, read twice on one connection until the two reads agree."""
        for attempt in range(1, ATTEMPTS + 1):
            if attempt > 1:
                self.sleep(self.settings["read"]["retry_backoff_seconds"])
            try:
                with self.source.open_session() as session:
                    stock.check_identity(session.read_identity(), self.settings, self.environ)
                    sql_now = session.read_sql_time()
                    first, second = [{key: session.read_rows(key) for key in QUERIES} for _ in range(2)]
            except stock.SourceLockTimeout:
                continue
            if first == second:
                return first, sql_now
        raise stock.SourceReadError("The lists were locked or kept changing")

    @staticmethod
    def _publish(root, files, tag):
        try:
            stock.publish_verified_set([(root / name, data) for name, data in files], tag)
        except OSError:  # VerifyError included.
            return False
        return True
