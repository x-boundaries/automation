"""Purchase orders, goods received and purchase invoices, line by line, for the bill check (#197 row 24).

A step of the hourly AR/AP export (scripts/autocount_arap_aging.py), off by default
(purchase_documents.enabled). It writes ac2_purchase_documents_latest.json.gz next to the AR/AP files, in
the private Finance folder. It holds purchase prices.

* Read-only, on its own connection after every AR/AP file and email of the run and after their status is
  saved. The reads run on a thread with a time limit, so a server that never answers cannot hold the run: the
  thread only reads, and an answer that comes too late is dropped. The same identity check as the export, and
  SELECT texts the export checks like its own.
* Everything is read twice and must be the same both times. Empty or odd data is never published: the last good
  file stays, purchase_documents_status says so and purchase_documents_problem names the reason.
* Documents are linked line by line through dbo.DocTransfer, by key, never by a document number: a bill can
  cover several receipts and orders, or part of one. A line lists each line it was made from.
* Documents of the last DAYS_BACK days, and older ones that a recent document was made from. Cancelled ones are
  left out. A receipt line's billed units count every bill, also one that is too old to be in the file.
* AutoCount keeps free units (FOCQty) apart from the normal quantity, so every quantity has a free one beside it.
  Goods sent back to a supplier are not in the file. While there are any, the file is not published.
* The status carries closed codes and counts only. No supplier name, contact or customer data is read.
"""

import re
import threading
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import autocount_stock_balance_hourly as stock

FILE_NAME = "ac2_purchase_documents_latest.json.gz"
FILE_SCHEMA = "xb.ac2.purchase_documents"
SCHEMA_VERSION = 1

DISABLED = "disabled"
RUNNING = "running"
UPDATED = "updated"
READ_FAILED = "read_failed"
TIMED_OUT = "timed_out"
NOT_USABLE = "not_usable"
WRITE_FAILED = "write_failed"
DELIVERY_FAILED = "delivery_failed"
ERROR = "error"
SKIPPED_LOCKED = "skipped_locked"
SKIPPED_CONFIG = "skipped_config_invalid"

# Why data was not usable.
EMPTY = "empty"
ODD_VALUE = "odd_value"
REPEATED_KEY = "repeated_key"
LINE_WITHOUT_DOCUMENT = "line_without_document"
GOODS_RETURNED = "goods_returned"

DEFAULT_PURCHASE_DOCUMENTS = {"enabled": False}

DAYS_BACK = 400
ATTEMPTS = 2
# For connecting and all reads together. The task may run 15 minutes and starts every hour.
TIME_LIMIT_SECONDS = 120
THREAD_NAME = "purchase-documents-read"

_LIVE = "COALESCE(h.Cancelled, 'F') <> 'T'"


def _recent(table):
    # GETDATE() has a time of day and DocDate has none, so one more day keeps the first day whole.
    return "SELECT h.DocKey FROM dbo.%s AS h WHERE %s AND h.DocDate > GETDATE() - %d" % (table, _LIVE, DAYS_BACK + 1)


def _made_into(kind, to_kind, to_keys):
    return ("SELECT t.FromDocKey FROM dbo.DocTransfer AS t WHERE t.FromDocType = '%s' AND t.ToDocType = '%s' "
            "AND t.ToDocKey IN (%s)" % (kind, to_kind, to_keys))


_PI_KEYS = _recent("PI")
_GR_KEYS = " UNION ".join([_recent("GR"), _made_into("GR", "PI", _PI_KEYS)])
_PO_KEYS = " UNION ".join([_recent("PO"), _made_into("PO", "GR", _GR_KEYS), _made_into("PO", "PI", _PI_KEYS)])


def _headers(table, keys, extra):
    return ("SELECT h.DocKey, h.DocNo, h.DocDate, h.CreditorCode, h.CurrencyCode, h.CurrencyRate, h.InclusiveTax, "
            "h.Ref, %s FROM dbo.%s AS h WHERE %s AND h.DocKey IN (%s) ORDER BY h.DocKey" % (extra, table, _LIVE, keys))


def _lines(table, keys, extra=""):
    # SubTotal is the amount as keyed, which is what the supplier's paper shows.
    return ("SELECT l.DocKey, l.DtlKey, l.ItemCode, l.UOM, l.Qty, l.FOCQty, l.UnitPrice, l.DiscountAmt, l.SubTotal, "
            "l.SubTotalExTax, l.TaxCode, l.Tax%s FROM dbo.%sDTL AS l JOIN dbo.%s AS h ON h.DocKey = l.DocKey "
            "WHERE %s AND h.DocKey IN (%s) ORDER BY l.DocKey, l.DtlKey" % (extra, table, table, _LIVE, keys))


def _links(to_table, which):
    # Joined to the live document and line: AutoCount keeps the link rows of a cancelled document.
    return ("SELECT t.FromDocType, t.FromDocKey, t.FromDocDtlKey, t.ToDocType, t.ToDocKey, t.ToDocDtlKey, "
            "t.Qty AS Units, t.FOCQty AS FreeUnits FROM dbo.DocTransfer AS t JOIN dbo.%s AS h ON h.DocKey = t.ToDocKey "
            "JOIN dbo.%sDTL AS l ON l.DocKey = t.ToDocKey AND l.DtlKey = t.ToDocDtlKey "
            "WHERE t.ToDocType = '%s' AND %s AND %s" % (to_table, to_table, to_table, _LIVE, which))


def _returns():
    """The documents that take goods of the file back out: purchase returns (PR) that are not cancelled, and whatever
    else a receipt or bill was made into (a goods return). Of that other kind a cancelled one counts too."""
    made_from_file = ("((t.FromDocType = 'GR' AND t.FromDocKey IN (%s)) OR (t.FromDocType = 'PI' AND t.FromDocKey IN (%s)))"
                      % (_GR_KEYS, _PI_KEYS))
    return ("%s UNION SELECT h.DocKey FROM dbo.PR AS h JOIN dbo.DocTransfer AS t ON t.ToDocType = 'PR' AND t.ToDocKey = h.DocKey "
            "WHERE %s AND %s UNION SELECT t.ToDocKey FROM dbo.DocTransfer AS t WHERE t.ToDocType NOT IN ('GR', 'PI', 'PR') AND %s "
            "ORDER BY DocKey" % (_recent("PR"), _LIVE, made_from_file, made_from_file))


QUERIES = {
    "purchase_orders": _headers("PO", _PO_KEYS, "h.Description"),
    "purchase_order_lines": _lines("PO", _PO_KEYS, ", l.TransferedQty, l.FOCTransferedQty"),
    "purchase_receipts": _headers("GR", _GR_KEYS, "h.SupplierDONo"),
    "purchase_receipt_lines": _lines("GR", _GR_KEYS),
    "purchase_invoices": _headers("PI", _PI_KEYS, "h.SupplierDONo, h.SupplierInvoiceNo"),
    "purchase_invoice_lines": _lines("PI", _PI_KEYS),
    "purchase_links": (
        _links("GR", "t.ToDocKey IN (%s)" % _GR_KEYS) + " UNION ALL "
        + _links("PI", "(t.ToDocKey IN (%s) OR (t.FromDocType = 'GR' AND t.FromDocKey IN (%s)))" % (_PI_KEYS, _GR_KEYS))
        + " ORDER BY ToDocType, ToDocKey, ToDocDtlKey, FromDocType, FromDocKey, FromDocDtlKey, Units, FreeUnits"
    ),
    "purchase_returns": _returns(),
}


class NotUsable(Exception):
    """Data the bill check must not work with: nothing is published. problem is a closed code."""

    def __init__(self, problem):
        super().__init__(problem)
        self.problem = problem


class _Stopped(Exception):
    """The time limit passed: the thread reads no further."""


def validate(settings):
    if not isinstance(settings["purchase_documents"]["enabled"], bool):
        raise stock.ConfigError("purchase_documents.enabled must be true or false")


def _text(value):
    """As shown: line breaks and other control characters out, ends trimmed. Unknown is empty."""
    return "" if value is None else re.sub(r"[\x00-\x1f\x7f]+", " ", str(value)).strip()


def _decimal(value):
    if isinstance(value, int) and not isinstance(value, bool):
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite():
        raise NotUsable(ODD_VALUE)
    return value


def _number(value):
    """A number as plain text without spare zeros (1000.00 -> "1000"). Unknown is empty, never 0."""
    if value is None:
        return ""
    value = _decimal(value)
    return format(value.normalize(), "f") if value else "0"


def _day(value):
    if not isinstance(value, datetime):
        raise NotUsable(ODD_VALUE)
    return value.date().isoformat()


def _header(row, supplier_reference):
    number, inclusive = _text(row["DocNo"]), row["InclusiveTax"]
    if not number or inclusive not in ("T", "F"):
        raise NotUsable(ODD_VALUE)
    return {
        "key": str(row["DocKey"]), "number": number, "day": _day(row["DocDate"]),
        "supplier_code": _text(row["CreditorCode"]), "currency": _text(row["CurrencyCode"]),
        "rate": _number(row["CurrencyRate"]), "tax_inclusive": inclusive == "T",
        "supplier_reference": _text(row[supplier_reference]) if supplier_reference else "",
        "reference": _text(row["Ref"]), "lines": [],
    }


def _line(row):
    return {
        "key": str(row["DtlKey"]), "item": _text(row["ItemCode"]), "quantity": _number(row["Qty"]),
        "free_quantity": _number(row["FOCQty"]), "unit": _text(row["UOM"]),
        "unit_price": _number(row["UnitPrice"]), "discount": _number(row["DiscountAmt"]),
        "amount": _number(row["SubTotal"]), "amount_before_tax": _number(row["SubTotalExTax"]),
        "tax_code": _text(row["TaxCode"]), "tax_amount": _number(row["Tax"]),
    }


def _documents(headers, lines, supplier_reference, header_extra=None, line_extra=None):
    """One kind of document. Returns (documents by key, lines by (document key, line key))."""
    documents, by_key = {}, {}
    for row in headers:
        document = _header(row, supplier_reference)
        if header_extra:
            document.update(header_extra(row))
        if document["key"] in documents:
            raise NotUsable(REPEATED_KEY)
        documents[document["key"]] = document
    for row in lines:
        line, document = _line(row), documents.get(str(row["DocKey"]))
        if document is None:
            raise NotUsable(LINE_WITHOUT_DOCUMENT)
        if line_extra:
            line.update(line_extra(row))
        if (document["key"], line["key"]) in by_key:
            raise NotUsable(REPEATED_KEY)
        by_key[document["key"], line["key"]] = line
        document["lines"].append(line)
    if not by_key:
        raise NotUsable(EMPTY)
    return documents, by_key


def build(rows, as_at_local):
    """The file's payload from the eight reads. Pure. Raises NotUsable."""
    if rows["purchase_returns"]:
        raise NotUsable(GOODS_RETURNED)
    orders, order_lines = _documents(
        rows["purchase_orders"], rows["purchase_order_lines"], None,
        lambda row: {"description": _text(row["Description"])},
        lambda row: {"received": _number(row["TransferedQty"]), "received_free": _number(row["FOCTransferedQty"])})
    receipts, receipt_lines = _documents(
        rows["purchase_receipts"], rows["purchase_receipt_lines"], "SupplierDONo",
        line_extra=lambda row: {"sources": []})
    invoices, invoice_lines = _documents(
        rows["purchase_invoices"], rows["purchase_invoice_lines"], "SupplierInvoiceNo",
        lambda row: {"supplier_delivery": _text(row["SupplierDONo"])}, lambda row: {"sources": []})

    lines_of = {"PO": order_lines, "GR": receipt_lines, "PI": invoice_lines}
    billed, billed_free, without_document = {}, {}, 0
    for row in rows["purchase_links"]:
        kind, source = _text(row["FromDocType"]), (str(row["FromDocKey"]), str(row["FromDocDtlKey"]))
        units, free = _decimal(row["Units"]), row["FreeUnits"]
        if (kind, row["ToDocType"]) == ("GR", "PI"):
            billed[source] = billed.get(source, Decimal(0)) + units
            # One link without its free units makes the sum unknown.
            so_far = billed_free.get(source, Decimal(0))
            billed_free[source] = None if so_far is None or free is None else so_far + _decimal(free)
        target = lines_of[row["ToDocType"]].get((str(row["ToDocKey"]), str(row["ToDocDtlKey"])))
        if target is None:
            continue  # A bill older than the file. Its units are counted above.
        target["sources"].append({"kind": kind, "key": source[0], "line": source[1], "quantity": _number(units),
                                  "free_quantity": _number(free)})
        if kind in lines_of and source not in lines_of[kind]:
            without_document += 1
    for key, line in receipt_lines.items():
        line["billed"] = _number(billed.get(key, Decimal(0)))
        line["billed_free"] = _number(billed_free.get(key, Decimal(0)))

    as_at = datetime.fromisoformat(as_at_local)
    return {
        "schema": FILE_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "as_at_local": as_at_local,
        "from_day": (as_at.date() - timedelta(days=DAYS_BACK)).isoformat(),
        "orders": list(orders.values()),
        "receipts": list(receipts.values()),
        "invoices": list(invoices.values()),
        "counts": {
            "orders": len(orders), "order_lines": len(order_lines),
            "receipts": len(receipts), "receipt_lines": len(receipt_lines),
            "invoices": len(invoices), "invoice_lines": len(invoice_lines),
            "links_without_document": without_document,
        },
    }


def outcome(status, problem=None, counts=None):
    """This step's keys in last_run_status.json."""
    return {"purchase_documents_status": status, "purchase_documents_problem": problem,
            "purchase_documents_counts": counts}


class PurchaseDocumentsExport:
    """Reads, checks and publishes the file of one run. Never raises, and never waits past its time limit."""

    def __init__(self, settings, source, archive_root, delivery_root, environ=None, sleep=time.sleep):
        self.settings = settings
        self.source = source
        self.archive_root = Path(archive_root)
        self.delivery_root = Path(delivery_root) if delivery_root else None
        self.environ = environ
        self.sleep = sleep
        self._stop = threading.Event()

    def will_read(self, locked):
        """locked: this run holds the export's lock."""
        return self.settings["purchase_documents"]["enabled"] and locked

    def run(self, locked, run_id):
        """Returns this step's status keys (outcome)."""
        if not self.settings["purchase_documents"]["enabled"]:
            return outcome(DISABLED)
        if not locked:
            return outcome(SKIPPED_LOCKED)
        try:
            return self._export(run_id[:8])
        except Exception:  # noqa: BLE001 - a bug here must never change the export's result.
            return outcome(ERROR)

    def _export(self, tag):
        found = []
        # A daemon: a read that never returns does not keep the program open either.
        worker = threading.Thread(target=lambda: found.append(self._prepare()), name=THREAD_NAME, daemon=True)
        worker.start()
        worker.join(TIME_LIMIT_SECONDS)
        if worker.is_alive():
            self._stop.set()
            return outcome(TIMED_OUT)
        failed, payload = found[0] if found else (outcome(ERROR), None)
        if failed:
            return failed
        data = stock.gzip_json_bytes(payload)
        for root, status in ((self.archive_root, WRITE_FAILED), (self.delivery_root, DELIVERY_FAILED)):
            try:
                if root:
                    stock.publish_verified_set([(root / FILE_NAME, data)], tag)
            except OSError:  # VerifyError included.
                return outcome(status)
        return outcome(UPDATED, counts=payload["counts"])

    def _prepare(self):
        """On the thread: read and build only, no file. Returns (status keys or None, payload or None)."""
        try:
            rows, sql_now = self._read()
            return None, build(rows, stock._as_local(sql_now, stock.load_zone(self.settings["timezone"])))
        except (stock.SourceReadError, stock.SourceLockTimeout, stock.CredentialUnavailableError, stock.RunFailure):
            return outcome(READ_FAILED), None
        except NotUsable as exc:
            return outcome(NOT_USABLE, exc.problem), None
        except Exception:  # noqa: BLE001 - details stay out of the status and the console.
            return outcome(ERROR), None

    def _read(self):
        """All eight reads, twice on one connection until the two passes agree."""
        for attempt in range(1, ATTEMPTS + 1):
            if attempt > 1:
                self.sleep(self.settings["read"]["retry_backoff_seconds"])
            try:
                with self.source.open_session() as session:
                    stock.check_identity(session.read_identity(), self.settings, self.environ)
                    sql_now = session.read_sql_time()
                    first, second = [{key: self._rows(session, key) for key in QUERIES} for _ in range(2)]
            except stock.SourceLockTimeout:
                continue
            if first == second:
                return first, sql_now
        raise stock.SourceReadError("The purchase documents were locked or kept changing")

    def _rows(self, session, key):
        if self._stop.is_set():
            raise _Stopped()
        return session.read_rows(key)
