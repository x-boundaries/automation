"""Nightly read-only AutoCount (AC2) sales extract for the sales margin builder (#246 slice S2).

Each night, on the AutoCount VM, this job:

1. reads the sales lines of every **open month** whole from AutoCount, read-only: invoices and
   credit notes of every customer and, when switched on, till (POS) receipts. One row per
   document and item code (the AMD report's own row shape, proven against the finance team's
   October 2026 export on 1 Dec 2026);
2. writes one line file per month into a staging folder, next to the archived files of the
   months that are already Final;
3. runs the sales margin builder (scripts/sales_margin_build.py) on all months, as a child
   process; any exit other than 0 is a failed run;
4. only when every step passed: replaces the archived month files and the feed, then copies the
   finance outputs (feed and workbooks: cost and margin) and the sales outputs (no cost) into two
   folders that Google Drive for desktop syncs. A file whose bytes did not change is not
   rewritten, and nothing in a delivery folder is ever deleted.

**Open months.** The current month, the previous month, every month whose status in the last
published feed is not Final for every platform, and any month from extract.first_month that has
no archived file yet. A Final month keeps its archived file and is not read again.

**Checks (#246 L8-B).** Each night the job also counts, read-only, (a) the invoices and credit
notes of every kept month that AutoCount changed after that month was last read ("changed since
Final": shown on Data checks and in the warnings, never re-read automatically; a re-read still
needs the owner's OK and the archived file set aside by hand), and (b) the delivery-order units
not yet invoiced. Counts only, in the manifest; no figure in the feed or the workbooks changes.
It also reads the cost AutoCount has now for each document of a kept month and says how many differ from
the archived file ("cost moved since Final", #520 row 43): AutoCount works costs out again without
saving the document, so (a) cannot see it. The kept month stays as it was here too.
Goods from overseas suppliers (#520 row 66): AutoCount takes some of their receipts into stock below the
supplier's price. The job reads the stock movements once a night, works out what each of these receipts lacks
and adds it to the sales it reaches, in the line files' column cost_added (scripts/overseas_cost.py). The
column cost stays AutoCount's own. Nothing is written to AutoCount.
It reads when each till receipt was rung (AutoCount dates a receipt by the day the counter was opened), so the
builder can put it on that day in every day and week figure; the line files and the months keep AutoCount's date.
It also notes when the newest Shopee, Lazada and Shopify invoice was created (a time per channel,
nothing else), so the daily health check can say when SiteGiant stops posting one (#520 row 11a).

Safety contract (docs/autocount2-automation/sales_extract_runbook.md):

* Read-only. Fixed SELECT texts (no comments, no ";"), pinned by SHA-256 in the manifest. Parameter
  markers only for the month window, the saved-after time of the changed-since-Final check and the
  customer account of the newest-invoice check. READ COMMITTED, SET LOCK_TIMEOUT, a query timeout, one
  connection per attempt. Each month is read twice on the same connection and both reads must
  give the same rows and sums, or the attempt is retried.
* The identity is checked on every connection before any business query, with the stock
  exporter's check_identity: "sa" is always refused, sysadmin / db_owner only with
  allow_privileged_identity, and DB_NAME() must equal source.expected_database.
* Fail closed: two documents with one number, cash sales or debit notes in a window (not yet
  supported), a builder failure or a failed archive write publish nothing.
* Console output, the manifest and last_run_status.json carry counts, sums per month, hashes and
  status texts and warnings (item codes only): never a customer name or code or a document number.
  overseas_cost_check.json names documents and stays in the archive folder.
* Error alerts are off by default. When on, a failed run or a failed Drive delivery POSTs at most
  one sanitized xb.ac2.sales_alert.v1 event (closed codes only) to an n8n webhook that emails it
  through the shared XB Ops Alert Email sub-workflow (system AC2-SALES). A still-open problem
  repeats at most once per alert.repeat_hours. The alert never changes the run's result.

pyodbc is imported only inside SqlServerSource so the tests run without it.
"""

import argparse
import copy
import csv
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import zlib
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

# Reuse, unchanged: settings helpers, identity check, SQL error classes, verified publish, lock and
# alert helpers of the stock exporter (the AR/AP export does the same).
import autocount_stock_balance_hourly as stock  # noqa: E402
import overseas_cost  # noqa: E402
import sales_margin_build as builder  # noqa: E402
import sales_margin_model as model  # noqa: E402
from autocount_stock_extract import sanitize_error  # noqa: E402

ConfigError = stock.ConfigError
TimezoneUnavailableError = stock.TimezoneUnavailableError
RunFailure = stock.RunFailure
SourceLockTimeout = stock.SourceLockTimeout
SourceReadError = stock.SourceReadError
CredentialUnavailableError = stock.CredentialUnavailableError
VerifyError = stock.VerifyError

JOB = "ac2_sales_margin"
# The task stops a run after 60 minutes (install_autocount_sales_extract_task.ps1); the builder's
# own limit stays at most half of that, leaving time for the reads and the copies.
BUILD_TIMEOUT_MAX_SECONDS = 1800
SCHEMA_VERSION = "1"
BUILDER_SCRIPT = SCRIPT_DIR / "sales_margin_build.py"

LINES_DIR = "lines"
LINE_FILE_PREFIX = "ac2_sales_lines_"
FEED_NAME = builder.FEED_NAME
LATEST_MANIFEST_NAME = "latest_manifest.json"
LAST_RUN_STATUS_NAME = "last_run_status.json"
LOCK_NAME = ".ac2_sales.lock"
STAGING_DIR = "staging"
LAST_FAILED_DIR = "last_failed_run"
CHANGED_SINCE_FINAL_NAME = "changed_since_final.json"
ITEM_BRANDS_NAME = "item_brands.json"
COST_NOT_FOLLOWED_NAME = "cost_not_followed.json"
TILL_TIMES_NAME = "till_times.json"
DELIVERED_NAME = "delivered_not_invoiced.json"
# Names the documents behind the overseas cost warnings. It stays in the archive folder on this computer: the
# status and the manifest go to Drive and carry no document number.
OVERSEAS_CHECK_NAME = "overseas_cost_check.json"
# Where a kept month's "last read" time came from: recorded by an earlier run, or (first run after
# this change only) the newest document change inside its archived file, which can only be earlier.
READ_AT_RECORDED = "recorded"
READ_AT_FROM_FILE = "latest_change_in_file"
READ_AT_UNKNOWN = "unknown"
# The line dataset the builder reads, plus the item category and brand for the top-sellers view
# (the builder accepts both as optional columns).
# cost_added is what goes on top of AutoCount's own cost (cost) for goods from overseas suppliers (overseas_cost.py).
EXTRACT_COLUMNS = model.LINE_COLUMNS + ("item_category", "item_brand", "cost_added")
COST_ADDED_PLACES = Decimal("0.00000001")  # as fine as AutoCount's own cost
# Estimates among the sales of overseas goods: say so when their share passes twice the first night's, and this.
ESTIMATE_SHARE_FLOOR = 0.02
NO_ITEM_CODE = "NO-ITEM-CODE"
NO_ITEM_DESCRIPTION = "Line without an item code"

EXIT_OK = stock.EXIT_OK
EXIT_FAILED = stock.EXIT_FAILED

FAILURE_CONFIG = stock.FAILURE_CONFIG
FAILURE_TIMEZONE = stock.FAILURE_TIMEZONE
FAILURE_ALREADY_RUNNING = stock.FAILURE_ALREADY_RUNNING
FAILURE_STALE_LOCK = stock.FAILURE_STALE_LOCK
FAILURE_IDENTITY = stock.FAILURE_IDENTITY
FAILURE_CREDENTIAL = stock.FAILURE_CREDENTIAL
FAILURE_LOCK_TIMEOUT = stock.FAILURE_LOCK_TIMEOUT
FAILURE_UNSTABLE = stock.FAILURE_UNSTABLE
FAILURE_SOURCE = stock.FAILURE_SOURCE
FAILURE_LATEST = stock.FAILURE_LATEST
FAILURE_INTERNAL = stock.FAILURE_INTERNAL
FAILURE_DUPLICATE_DOCUMENT = "duplicate_document"
FAILURE_UNSUPPORTED_DOCUMENTS = "unsupported_documents"
FAILURE_PREVIOUS_FEED = "previous_feed_unreadable"
FAILURE_BUILD = "build_failed"

# The sales channels SiteGiant posts into AutoCount, as named in the manifest's
# data_checks.channel_last_invoice (the daily health check's job sitegiant_orders reads them by name).
ARRIVAL_CHANNELS = ("shopee", "lazada", "shopify")

DELIVERY_NOT_CONFIGURED = stock.DELIVERY_NOT_CONFIGURED
DELIVERY_HANDED = stock.DELIVERY_HANDED
DELIVERY_FOLDER_MISSING = "folder_missing"
DELIVERY_VERIFY_FAILED = stock.DELIVERY_VERIFY_FAILED
DELIVERY_COPY_FAILED = stock.DELIVERY_COPY_FAILED
DELIVERY_SKIPPED = stock.DELIVERY_SKIPPED
DELIVERY_STATUSES = (
    DELIVERY_NOT_CONFIGURED, DELIVERY_HANDED, DELIVERY_FOLDER_MISSING, DELIVERY_VERIFY_FAILED,
    DELIVERY_COPY_FAILED, DELIVERY_SKIPPED,
)
DELIVERY_FAILURES = (DELIVERY_FOLDER_MISSING, DELIVERY_VERIFY_FAILED, DELIVERY_COPY_FAILED)
DELIVERY_TARGETS = ("finance", "sales")

# Error alerts: the n8n webhook "AC2 Sales Extract - Error Alert" and the shared "XB Ops Alert
# Email" sub-workflow (system AC2-SALES). No heartbeat, no success message.
ALERT_STATE_NAME = "alert_state.json"
ALERT_STATE_SCHEMA = "xb.ac2.sales_alert_state.v1"
ALERT_SCHEMA = "xb.ac2.sales_alert.v1"
ALERT_EVENT = "ac2_sales_alert"
ALERT_USER_AGENT = "xb-ac2-sales-alert/1"
# The only keys a payload may carry, in this order. No customer, document, item, amount or path.
ALERT_PAYLOAD_KEYS = (
    "schema",
    "event",
    "run_id",
    "run_day_local",
    "alert_kind",
    "status",
    "failure_class",
    "build_failure_class",
    "conditions",
    "delivery_status",
)
ALERT_CONDITIONS = ("run_failed", "delivery_failed")
ALERT_KINDS = stock.ALERT_KINDS
# Every failure class run_once and its settings path can record (runbook "Failure classes").
ALERT_FAILURE_CLASSES = (
    FAILURE_CONFIG,
    FAILURE_TIMEZONE,
    FAILURE_ALREADY_RUNNING,
    FAILURE_STALE_LOCK,
    FAILURE_IDENTITY,
    FAILURE_CREDENTIAL,
    FAILURE_LOCK_TIMEOUT,
    FAILURE_UNSTABLE,
    FAILURE_SOURCE,
    FAILURE_DUPLICATE_DOCUMENT,
    FAILURE_UNSUPPORTED_DOCUMENTS,
    FAILURE_PREVIOUS_FEED,
    FAILURE_BUILD,
    FAILURE_LATEST,
    FAILURE_INTERNAL,
)
# The builder's own failure classes (docs/autocount2-automation/sales_margin_runbook.md "Hard
# errors"), carried in build_failure_class so the email names what to fix.
BUILD_FAILURE_CLASSES = (
    "settings", "arguments", "line_columns", "line_value", "credit_note_sign", "no_lines", "unknown_fee_item",
    "fee_with_cost", "document_header_mismatch", "missing_order_id", "view_unmatched", "double_count",
    "allocation_mismatch", "workbook_mismatch", "pending_columns", "previous_feed", "crashed", "timeout",
)
ALERT_DISABLED = stock.ALERT_DISABLED
ALERT_NONE = stock.ALERT_NONE
ALERT_SUPPRESSED = stock.ALERT_SUPPRESSED
ALERT_SENT = stock.ALERT_SENT
ALERT_SEND_FAILED = stock.ALERT_SEND_FAILED
ALERT_SECRET_UNAVAILABLE = stock.ALERT_SECRET_UNAVAILABLE
ALERT_ERROR = stock.ALERT_ERROR
ALERT_SKIPPED_CONFIG = stock.ALERT_SKIPPED_CONFIG

AUTH_MODES = stock.AUTH_MODES
LOGON_TYPES = stock.LOGON_TYPES
SUPPORTED_LOGON_PAIRS = stock.SUPPORTED_LOGON_PAIRS
SCHEDULE_FREQUENCIES = ("daily",)
MONTH_RE = re.compile(r"\A(\d{4})-(0[1-9]|1[0-2])\Z")
RUN_TIME_RE = re.compile(r"\A([01]\d|2[0-3]):([0-5]\d)\Z")
LINE_FILE_RE = re.compile(r"\A" + re.escape(LINE_FILE_PREFIX) + r"(\d{4}-\d{2})\.csv\.gz\Z")

# ---------------------------------------------------------------------------------------------
# SQL. Fixed texts: the only parameters are the month window's start and end (datetime) and, in the
# check queries, a kept month's last read time and one customer account, all bound with "?" markers. Columns proven by the read-only VM checks of 1 Dec 2026 (D0 and D1) and the S2
# dry run (the till line amount PosDtl.SubTotalExTax matched every receipt's ex-GST total).
# Money is decimal(19,2), cost decimal(25,8).
# ---------------------------------------------------------------------------------------------

IDENTITY_QUERY = stock.IDENTITY_QUERY
SQL_TIME_QUERY = stock.SQL_TIME_QUERY
SESSION_SETUP = ("SET TRANSACTION ISOLATION LEVEL READ COMMITTED", "SET LOCK_TIMEOUT %d")

# Invoices and credit notes of every customer, one row per document, item code and stock location
# (the AMD row shape; the location splits a row only when one item sits on two locations).
# Credit notes are stored positive in AutoCount and turned negative here (Sgn). Credit-note cost
# is Qty * UnitCost (CNDTL has no line total cost). The item description is the item master's,
# not the line text.
INVOICE_LINES_QUERY = (
    "SELECT h.DocType, h.DocKey, h.DocNo, h.DocDate, h.LastModified, h.UDF_OrderId AS OrderId, "
    "h.UDF_MpOrderId AS MpOrderId, h.DebtorCode, d.CompanyName, l.ItemCode, i.Description AS ItemDescription, "
    "i.ItemGroup, i.ItemCategory, i.ItemBrand, l.Location, "
    "SUM(l.Qty * h.Sgn) AS Qty, SUM(l.LocalSubTotalExTax * h.Sgn) AS SubTotal, "
    "SUM(l.LineCost * h.Sgn) AS Cost, COUNT_BIG(*) AS SourceLines "
    "FROM (SELECT N'IV' AS DocType, x.DocKey, x.DocNo, x.DocDate, x.LastModified, x.DebtorCode, x.UDF_OrderId, "
    "x.UDF_MpOrderId, 1 AS Sgn FROM dbo.IV AS x WHERE x.Cancelled = N'F' AND x.DocDate >= ? AND x.DocDate < ? "
    "UNION ALL SELECT N'CN' AS DocType, x.DocKey, x.DocNo, x.DocDate, x.LastModified, x.DebtorCode, x.UDF_OrderId, "
    "x.UDF_MpOrderId, -1 AS Sgn FROM dbo.CN AS x WHERE x.Cancelled = N'F' AND x.DocDate >= ? AND x.DocDate < ?) AS h "
    "INNER JOIN (SELECT N'IV' AS DocType, t.DocKey, t.ItemCode, t.Location, t.Qty, t.LocalSubTotalExTax, "
    "t.LocalTotalCost AS LineCost FROM dbo.IVDTL AS t "
    "UNION ALL SELECT N'CN' AS DocType, t.DocKey, t.ItemCode, t.Location, t.Qty, t.LocalSubTotalExTax, "
    "CAST(t.Qty * t.UnitCost AS decimal(25, 8)) AS LineCost FROM dbo.CNDTL AS t) AS l "
    "ON l.DocType = h.DocType AND l.DocKey = h.DocKey "
    "LEFT JOIN dbo.Debtor AS d ON d.AccNo = h.DebtorCode "
    "LEFT JOIN dbo.Item AS i ON i.ItemCode = l.ItemCode "
    "GROUP BY h.DocType, h.DocKey, h.DocNo, h.DocDate, h.LastModified, h.UDF_OrderId, h.UDF_MpOrderId, h.DebtorCode, "
    "d.CompanyName, l.ItemCode, i.Description, i.ItemGroup, i.ItemCategory, i.ItemBrand, l.Location"
)
# Till (POS) receipts, one row per receipt and item code. Outlet and stock location come from the
# till terminal (Pos has neither). Cost of sale comes from the stock ledger rows the till posts
# (DocType OS, same DocKey: D1 proof), as -SUM(Qty * Cost): a sale takes stock out (negative Qty),
# so its cost is positive and a return's negative. Receipts carry no customer account.
POS_LINES_QUERY = (
    "SELECT N'POS' AS DocType, p.DocKey, p.DocNo, p.DocDate, t.Outlet, t.StockLocation AS Location, d.ItemCode, "
    "i.Description AS ItemDescription, i.ItemGroup, i.ItemCategory, i.ItemBrand, "
    "SUM(d.Qty) AS Qty, SUM(d.SubTotalExTax) AS SubTotal, MAX(c.Cost) AS Cost, COUNT_BIG(*) AS SourceLines "
    "FROM dbo.Pos AS p INNER JOIN dbo.PosTerminal AS t ON t.TerminalID = p.TerminalID "
    "INNER JOIN dbo.PosDtl AS d ON d.DocKey = p.DocKey "
    "LEFT JOIN dbo.Item AS i ON i.ItemCode = d.ItemCode "
    "LEFT JOIN (SELECT s.DocKey, s.ItemCode, -SUM(s.Qty * s.Cost) AS Cost FROM dbo.StockDTL AS s "
    "WHERE s.DocType = N'OS' AND s.DocKey IN (SELECT q.DocKey FROM dbo.Pos AS q WHERE q.DocDate >= ? AND q.DocDate < ?) "
    "GROUP BY s.DocKey, s.ItemCode) AS c ON c.DocKey = p.DocKey AND c.ItemCode = d.ItemCode "
    "WHERE p.Cancelled = N'F' AND p.DocDate >= ? AND p.DocDate < ? "
    "GROUP BY p.DocKey, p.DocNo, p.DocDate, t.Outlet, t.StockLocation, d.ItemCode, i.Description, i.ItemGroup, "
    "i.ItemCategory, i.ItemBrand"
)
# Cash sales and debit notes are not extracted (none exist; D1, Aug-Nov 2026). If one appears in a
# window the run stops (unsupported_documents) instead of leaving sales out silently.
OTHER_DOCUMENTS_QUERY = (
    "SELECT N'CS' AS DocType, COUNT_BIG(*) AS Documents FROM dbo.CS AS x "
    "WHERE x.Cancelled = N'F' AND x.DocDate >= ? AND x.DocDate < ? "
    "UNION ALL SELECT N'DN' AS DocType, COUNT_BIG(*) AS Documents FROM dbo.DN AS x "
    "WHERE x.Cancelled = N'F' AND x.DocDate >= ? AND x.DocDate < ?"
)
# Query name -> (text, how many times the [start, end) pair is bound).
WINDOW_QUERIES = {
    "invoice_lines": (INVOICE_LINES_QUERY, 2),
    "pos_lines": (POS_LINES_QUERY, 2),
    "other_documents": (OTHER_DOCUMENTS_QUERY, 2),
}
# "Changed since Final": invoices and credit notes of one kept month whose LastModified is after
# the month was last read. Cancelled documents count too (a cancellation is a change). Markers:
# the month's [start, end) and the last-read time, twice. Columns proven by the read-only VM check
# of 8 Dec 2026 (C10: 67 October invoices modified on or after 15 Nov).
CHANGED_SINCE_READ_QUERY = (
    "SELECT N'IV' AS DocType, COUNT_BIG(*) AS Documents, MAX(x.LastModified) AS LastChange FROM dbo.IV AS x "
    "WHERE x.DocDate >= ? AND x.DocDate < ? AND x.LastModified > ? "
    "UNION ALL SELECT N'CN' AS DocType, COUNT_BIG(*) AS Documents, MAX(x.LastModified) AS LastChange FROM dbo.CN AS x "
    "WHERE x.DocDate >= ? AND x.DocDate < ? AND x.LastModified > ?"
)
# Delivery-order units not yet invoiced (DODTL.TransferedQty counts what was copied to an invoice;
# VM check C1, 8 Dec 2026), per DO month, stock location and customer account. No marker. The account only picks the
# channel and customer group in the feed; the manifest adds it up away.
DELIVERED_NOT_INVOICED_QUERY = (
    "SELECT YEAR(h.DocDate) AS DocYear, MONTH(h.DocDate) AS DocMonth, l.Location, h.DebtorCode, "
    "COUNT_BIG(DISTINCT h.DocKey) AS Documents, COUNT_BIG(*) AS LineCount, "
    "SUM(l.Qty - ISNULL(l.TransferedQty, 0)) AS Units "
    "FROM dbo.DO AS h INNER JOIN dbo.DODTL AS l ON l.DocKey = h.DocKey "
    "WHERE h.Cancelled = N'F' AND l.Qty - ISNULL(l.TransferedQty, 0) > 0 "
    "GROUP BY YEAR(h.DocDate), MONTH(h.DocDate), l.Location, h.DebtorCode"
)
# When each till receipt was rung (#292 row 137). Pos.DocDate is the day the counter was opened, so receipts of a counter
# left open for days all carry its first day. CreatedTime proven by the read-only VM check of 15 Dec 2026 (Singapore
# time, filled on every receipt). Markers: the first month's start and the current month's end, by DocDate.
TILL_TIMES_QUERY = (
    "SELECT p.DocNo, p.CreatedTime FROM dbo.Pos AS p WHERE p.Cancelled = N'F' AND p.DocDate >= ? AND p.DocDate < ?"
)
# When the newest invoice of one customer account was created (#520 row 11a: SiteGiant posts the Shopee,
# Lazada and Shopify orders). The created time, not LastModified: most of these invoices are changed again
# days later. CreatedTimeStamp proven by the read-only VM check of 22 Dec 2026 (filled on every invoice).
NEWEST_INVOICE_CREATED_QUERY = (
    "SELECT MAX(x.CreatedTimeStamp) AS LastCreated FROM dbo.IV AS x WHERE x.Cancelled = N'F' AND x.DebtorCode = ?"
)
# "Cost moved since Final" (#520 row 43): the cost AutoCount has now, per document of one kept month. The
# same tables, columns, signs and filters as the two line queries above, so an untouched month gives the
# archived file's own costs. Till cost counts only the items on the receipt, as the line query does.
COST_NOW_QUERY = (
    "SELECT N'IV' AS DocType, x.DocNo, SUM(t.LocalTotalCost) AS Cost FROM dbo.IV AS x "
    "INNER JOIN dbo.IVDTL AS t ON t.DocKey = x.DocKey "
    "WHERE x.Cancelled = N'F' AND x.DocDate >= ? AND x.DocDate < ? GROUP BY x.DocNo "
    "UNION ALL SELECT N'CN' AS DocType, x.DocNo, -SUM(CAST(t.Qty * t.UnitCost AS decimal(25, 8))) AS Cost FROM dbo.CN AS x "
    "INNER JOIN dbo.CNDTL AS t ON t.DocKey = x.DocKey "
    "WHERE x.Cancelled = N'F' AND x.DocDate >= ? AND x.DocDate < ? GROUP BY x.DocNo"
)
POS_COST_NOW_QUERY = (
    "SELECT N'POS' AS DocType, p.DocNo, -SUM(s.Qty * s.Cost) AS Cost FROM dbo.Pos AS p "
    "INNER JOIN dbo.PosTerminal AS t ON t.TerminalID = p.TerminalID "
    "INNER JOIN dbo.StockDTL AS s ON s.DocKey = p.DocKey AND s.DocType = N'OS' "
    "WHERE p.Cancelled = N'F' AND p.DocDate >= ? AND p.DocDate < ? "
    "AND EXISTS (SELECT 1 FROM dbo.PosDtl AS d WHERE d.DocKey = p.DocKey AND d.ItemCode = s.ItemCode) GROUP BY p.DocNo"
)
# The brand each item has in AutoCount now (#292). A kept month's file keeps the brand of the night it was
# read, so a brand filled later would never reach it. The same two columns the invoice query reads. No marker.
ITEM_BRANDS_QUERY = "SELECT i.ItemCode, i.ItemBrand FROM dbo.Item AS i WHERE i.ItemBrand <> N''"
# Goods from overseas suppliers at the supplier's full price (#520 row 66, overseas_cost.py). Every stock movement
# since the first one, with the document number and order of a sale; columns proven by the read-only VM checks of
# 24 Dec 2026. No marker.
STOCK_MOVEMENTS_QUERY = (
    "SELECT s.StockDTLKey, s.DocType, s.DocKey, s.DtlKey, s.DocDate, s.ItemCode, s.Location, s.Qty, s.Cost, s.TotalCost, "
    "COALESCE(iv.DocNo, cn.DocNo, p.DocNo) AS DocNo, COALESCE(iv.UDF_MpOrderId, cn.UDF_MpOrderId) AS OrderRef "
    "FROM dbo.StockDTL AS s "
    "LEFT JOIN dbo.IV AS iv ON s.DocType = N'IV' AND iv.DocKey = s.DocKey "
    "LEFT JOIN dbo.CN AS cn ON s.DocType = N'CN' AND cn.DocKey = s.DocKey "
    "LEFT JOIN dbo.Pos AS p ON s.DocType = N'OS' AND p.DocKey = s.DocKey"
)
# Lines of goods receipts and supplier invoices in another currency than SGD: the line amount as keyed, in S$.
OVERSEAS_RECEIPTS_QUERY = (
    "SELECT N'GR' AS DocType, x.DocNo, t.DtlKey, t.LocalSubTotal AS Amount FROM dbo.GR AS x "
    "INNER JOIN dbo.GRDTL AS t ON t.DocKey = x.DocKey WHERE x.Cancelled = N'F' AND x.CurrencyCode <> N'SGD' "
    "UNION ALL SELECT N'PI' AS DocType, x.DocNo, t.DtlKey, t.LocalSubTotal AS Amount FROM dbo.PI AS x "
    "INNER JOIN dbo.PIDTL AS t ON t.DocKey = x.DocKey WHERE x.Cancelled = N'F' AND x.CurrencyCode <> N'SGD'"
)
# The item list's cost of one stock unit: AutoCount takes it when an item has no stock.
ITEM_COSTS_QUERY = "SELECT u.ItemCode, u.Cost FROM dbo.ItemUOM AS u WHERE u.Rate = 1 AND u.Cost <> 0"
# Which delivery order line each invoice line was made from, and the invoice's day. DocTransfer keeps its rows after an
# undo, so only invoices that stand count. IVDTL.FromDocDtlKey is empty: never use it.
ORDER_LINKS_QUERY = (
    "SELECT x.DocKey, x.DocNo, x.DocDate, l.ItemCode, l.Location, t.FromDocDtlKey AS OrderLine, t.Qty AS Units "
    "FROM dbo.DocTransfer AS t INNER JOIN dbo.IVDTL AS l ON l.DtlKey = t.ToDocDtlKey "
    "INNER JOIN dbo.IV AS x ON x.DocKey = l.DocKey "
    "WHERE t.ToDocType = N'IV' AND t.FromDocType = N'DO' AND x.Cancelled = N'F'"
)
OVERSEAS_QUERIES = ("stock_movements", "overseas_receipts", "item_costs", "order_links")
# Query name -> (text, marker count).
CHECK_QUERIES = {
    "changed_since_read": (CHANGED_SINCE_READ_QUERY, 6),
    "delivered_not_invoiced": (DELIVERED_NOT_INVOICED_QUERY, 0),
    "newest_invoice_created": (NEWEST_INVOICE_CREATED_QUERY, 1),
    "cost_now": (COST_NOW_QUERY, 4),
    "pos_cost_now": (POS_COST_NOW_QUERY, 2),
    "till_times": (TILL_TIMES_QUERY, 2),
    "item_brands": (ITEM_BRANDS_QUERY, 0),
    "stock_movements": (STOCK_MOVEMENTS_QUERY, 0),
    "overseas_receipts": (OVERSEAS_RECEIPTS_QUERY, 0),
    "item_costs": (ITEM_COSTS_QUERY, 0),
    "order_links": (ORDER_LINKS_QUERY, 0),
}

# Contract: one SELECT each. No write or DDL keyword, no INTO, EXEC, separator or comment. Same
# pattern as the AR/AP export; the tests apply it to every query text.
FORBIDDEN_SQL_RE = re.compile(
    r"\b(WRITETEXT|UPDATETEXT|ENABLE\s+TRIGGER|DISABLE\s+TRIGGER|NEXT\s+VALUE\s+FOR|RECEIVE|SEND|"
    r"END\s+CONVERSATION|BEGIN\s+DIALOG|RECONFIGURE|CHECKPOINT|SETUSER|BEGIN\s+TRAN(SACTION)?|COMMIT|ROLLBACK|"
    r"SAVE\s+TRAN(SACTION)?|XLOCK|TABLOCKX?|UPDLOCK|HOLDLOCK|PAGLOCK|ROWLOCK|NOLOCK|READPAST|READUNCOMMITTED)\b|"
    r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|DENY|EXEC|EXECUTE|INTO|BACKUP|"
    r"RESTORE|DBCC|SHUTDOWN|KILL|OPENROWSET|OPENQUERY|OPENDATASOURCE|WAITFOR|DECLARE|SET|USE)\b|;|--|/\*",
    re.IGNORECASE,
)


def all_query_texts():
    """name -> text of every query sent to the server (setup statements excluded)."""
    texts = {"identity": IDENTITY_QUERY, "sql_time": SQL_TIME_QUERY}
    texts.update({name: text for name, (text, _) in WINDOW_QUERIES.items()})
    texts.update({name: text for name, (text, _) in CHECK_QUERIES.items()})
    return texts


def queries_sha256():
    return {name: stock.query_sha256(text) for name, text in sorted(all_query_texts().items())}


def assert_read_only(text):
    """Raise ConfigError when a query text breaks the read-only contract (checked before use)."""
    if not text.lstrip().upper().startswith("SELECT") or FORBIDDEN_SQL_RE.search(text):
        raise ConfigError("query text is not a single read-only SELECT")


for _name, _text in all_query_texts().items():
    assert_read_only(_text)


# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------

DEFAULT_SETTINGS = {
    "timezone": "Asia/Singapore",
    "schedule": {"frequency": "daily", "run_time": "02:40", "logon_type": "S4U"},
    "source": {
        "server": None,
        "odbc_driver": "ODBC Driver 17 for SQL Server",
        "expected_database": None,
        "allowed_databases": None,
        "encrypt": False,
        "trust_server_certificate": False,
    },
    "identity": {
        "auth_mode": "windows_integrated",
        "sql_login": None,
        "credential_target": None,
        "allow_privileged_identity": False,
    },
    "read": {
        "lock_timeout_ms": 5000,
        "query_timeout_seconds": 120,
        "max_attempts": 3,
        "retry_backoff_seconds": 5,
    },
    # archive_root: local VM folder (month line files with cost, the last feed, status, lock).
    # finance_delivery_root: Drive for desktop folder for the finance team (cost and margin).
    # sales_delivery_root: Drive for desktop folder for the sales team (no cost).
    "output": {"archive_root": None, "finance_delivery_root": None, "sales_delivery_root": None},
    # first_month: the first month ever extracted (YYYY-MM). include_pos: till receipts too.
    "extract": {"first_month": None, "include_pos": False},
    # settings_path: the sales margin builder's settings file (sales_margin.example.json shape).
    "build": {"settings_path": None, "timeout_seconds": 900},
    # Same keys and checks as the stock export's alert block. repeat_hours below 24 so a daily
    # job's still-open problem is repeated by the next night's run.
    "alert": dict(copy.deepcopy(stock.DEFAULT_SETTINGS["alert"]), repeat_hours=20),
}
CLOSED_SECTIONS = ("schedule", "source", "identity", "read", "output", "extract", "build", "alert")

_require_str = stock._require_str
_require_enum = stock._require_enum
_require_bool = stock._require_bool
_require_int = stock._require_int
_require_number = stock._require_number
_safe_key = stock._safe_key


def validate_settings(raw):
    """Return the complete settings (defaults applied) or raise ConfigError naming the setting."""
    if not isinstance(raw, dict):
        raise ConfigError("settings must be a JSON object")
    unknown = sorted(set(raw) - set(DEFAULT_SETTINGS))
    if unknown:
        raise ConfigError("unknown setting(s): " + ", ".join(_safe_key(k) for k in unknown))
    settings = copy.deepcopy(DEFAULT_SETTINGS)
    for key, value in raw.items():
        if key in CLOSED_SECTIONS:
            if not isinstance(value, dict):
                raise ConfigError("%s must be an object" % key)
            extra = sorted(set(value) - set(DEFAULT_SETTINGS[key]))
            if extra:
                raise ConfigError("unknown setting(s): " + ", ".join("%s.%s" % (key, _safe_key(k)) for k in extra))
            settings[key].update(value)
        else:
            settings[key] = value

    try:
        stock.load_zone(_require_str(settings, "timezone"))
    except RuntimeError as exc:
        if not stock.timezone_database_available():
            raise TimezoneUnavailableError("time zone data is not installed (install tzdata)") from exc
        raise ConfigError("timezone is not available") from exc

    schedule = settings["schedule"]
    _require_enum(schedule["frequency"], SCHEDULE_FREQUENCIES, "schedule.frequency")
    if not isinstance(schedule["run_time"], str) or not RUN_TIME_RE.match(schedule["run_time"]):
        raise ConfigError("schedule.run_time must be HH:MM (24-hour)")
    _require_enum(schedule["logon_type"], LOGON_TYPES, "schedule.logon_type")

    source = settings["source"]
    _require_str(source, "server", "source.")
    expected_db = source["expected_database"]
    if not isinstance(expected_db, str) or not expected_db.strip():
        raise ConfigError("source.expected_database is required")
    if source["allowed_databases"] is None:
        source["allowed_databases"] = [expected_db]
    allowed = source["allowed_databases"]
    if not isinstance(allowed, list) or not allowed or not all(isinstance(d, str) and d for d in allowed):
        raise ConfigError("source.allowed_databases must be a non-empty list of names")
    if expected_db not in allowed:
        raise ConfigError("source.expected_database must be listed in source.allowed_databases")
    _require_str(source, "odbc_driver", "source.")
    _require_bool(source["encrypt"], "source.encrypt")
    _require_bool(source["trust_server_certificate"], "source.trust_server_certificate")

    identity = settings["identity"]
    _require_enum(identity["auth_mode"], AUTH_MODES, "identity.auth_mode")
    _require_bool(identity["allow_privileged_identity"], "identity.allow_privileged_identity")
    if identity["auth_mode"] == "sql_login":
        _require_str(identity, "sql_login", "identity.")
        _require_str(identity, "credential_target", "identity.")
        if identity["sql_login"].strip().lower() == "sa":
            raise ConfigError("identity.sql_login: the sa login is never allowed")
    else:
        for key in ("sql_login", "credential_target"):
            if identity[key] not in (None, ""):
                raise ConfigError("identity.%s is only used with auth_mode sql_login" % key)
    required_logon = SUPPORTED_LOGON_PAIRS[identity["auth_mode"]]
    if schedule["logon_type"] != required_logon:
        raise ConfigError(
            "identity.auth_mode %s is only supported with schedule.logon_type %s"
            % (identity["auth_mode"], required_logon)
        )

    read = settings["read"]
    _require_int(read["lock_timeout_ms"], "read.lock_timeout_ms", 1, 600000)
    _require_int(read["query_timeout_seconds"], "read.query_timeout_seconds", 1, 3600)
    _require_int(read["max_attempts"], "read.max_attempts", 1, 10)
    _require_number(read["retry_backoff_seconds"], "read.retry_backoff_seconds", 0, 300)

    output = settings["output"]
    _require_str(output, "archive_root", "output.")
    roots = [("output.archive_root", output["archive_root"])]
    for key in ("finance_delivery_root", "sales_delivery_root"):
        if output[key] is not None:
            _require_str(output, key, "output.")
            roots.append(("output." + key, output[key]))
    for i, (name_a, a) in enumerate(roots):
        for name_b, b in roots[i + 1:]:
            if stock._same_path(a, b) or stock._nested_path(a, b):
                raise ConfigError("%s and %s must be separate folders, not inside each other" % (name_a, name_b))

    extract = settings["extract"]
    first = extract["first_month"]
    if not isinstance(first, str) or not MONTH_RE.match(first):
        raise ConfigError("extract.first_month must be a month as YYYY-MM")
    _require_bool(extract["include_pos"], "extract.include_pos")

    build = settings["build"]
    _require_str(build, "settings_path", "build.")
    # Well under the task's 60-minute limit (installer), so a slow build fails as build_failed with
    # a status and an alert instead of Task Scheduler killing the run silently.
    _require_int(build["timeout_seconds"], "build.timeout_seconds", 30, BUILD_TIMEOUT_MAX_SECONDS)
    load_builder_settings(build["settings_path"])

    stock._validate_alert_settings(settings["alert"], schedule["logon_type"])
    return settings


def load_builder_settings(path):
    """The builder's settings, checked with the builder's own rules. Raises ConfigError."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("build.settings_path is not a readable JSON file") from exc
    try:
        settings = model.load_settings(raw)
    except model.BuildError as exc:
        raise ConfigError("build.settings_path is not valid builder settings (%s)" % exc.failure_class) from exc
    # The extract writes lines without an item code (for example a trade discount) under
    # NO_ITEM_CODE; without it in discount_item_codes they would count as item sales.
    if NO_ITEM_CODE not in settings.discount_item_codes:
        raise ConfigError("build.settings_path: discount_item_codes must list %s" % NO_ITEM_CODE)
    return settings


def settings_sha256(settings):
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------------------------
# Months
# ---------------------------------------------------------------------------------------------


def month_of(day):
    return "%04d-%02d" % (day.year, day.month)


def month_start(month):
    year, mon = int(month[:4]), int(month[5:7])
    return datetime(year, mon, 1)


def next_month(month):
    year, mon = int(month[:4]), int(month[5:7])
    return "%04d-%02d" % (year + mon // 12, mon % 12 + 1)


def previous_month(month):
    year, mon = int(month[:4]), int(month[5:7])
    return "%04d-%02d" % (year - (mon == 1), 12 if mon == 1 else mon - 1)


def month_window(month):
    """[start, end) of a month as naive local datetimes (AutoCount stores local wall-clock time)."""
    return month_start(month), month_start(next_month(month))


def months_between(first, last):
    out, month = [], first
    while month <= last:
        out.append(month)
        month = next_month(month)
    return out


def final_months(feed):
    """Months that the published feed shows Final for every platform. Pure."""
    final = set()
    for entry in (feed or {}).get("months", []) if isinstance(feed, dict) else []:
        status = entry.get("status") if isinstance(entry, dict) else None
        if isinstance(status, dict) and status and all(
            isinstance(s, dict) and s.get("state") == "final" for s in status.values()
        ):
            final.add(entry.get("month"))
    return final


def feed_months(feed):
    return {e.get("month") for e in (feed or {}).get("months", []) if isinstance(e, dict)} if isinstance(feed, dict) else set()


def plan_months(current, first_month, archived, feed):
    """(months to read now, archived months kept as they are). Pure.

    Read: every month from first_month to the current month that has no archived file, the
    current and previous month, and every month the feed holds that is not Final for every
    platform. Kept: archived months not read. A month with an archived file but no feed entry (no
    marketplace document) older than the previous month has no Final rule and is kept.
    """
    if first_month > current:
        return [], []
    every = months_between(first_month, current)
    final, in_feed = final_months(feed), feed_months(feed)
    read = []
    for month in every:
        if month not in archived:
            read.append(month)
        elif month >= previous_month(current):
            read.append(month)
        elif month in in_feed and month not in final:
            read.append(month)
    kept = [m for m in every if m in archived and m not in read]
    return read, kept


# ---------------------------------------------------------------------------------------------
# Source (real SQL Server). Not exercised by the offline tests beyond its query texts.
# ---------------------------------------------------------------------------------------------


def build_connection_string(settings, password=None):
    """ODBC connection string. Never logged, printed or written to any file.

    The stock exporter's builder with this job's APP name and ApplicationIntent=ReadOnly.
    """
    source = settings["source"]
    parts = [
        "DRIVER={%s}" % source["odbc_driver"],
        "SERVER=%s" % source["server"],
        "DATABASE=%s" % source["expected_database"],
        "APP=xb_ac2_sales_extract",
        "ApplicationIntent=ReadOnly",
        "Encrypt=%s" % ("yes" if source["encrypt"] else "no"),
        "TrustServerCertificate=%s" % ("yes" if source["trust_server_certificate"] else "no"),
    ]
    if settings["identity"]["auth_mode"] == "windows_integrated":
        parts.append("Trusted_Connection=yes")
    else:
        if password is None:
            raise CredentialUnavailableError("No password for the SQL login")
        parts.append("UID=%s" % stock._odbc_value(settings["identity"]["sql_login"]))
        parts.append("PWD=%s" % stock._odbc_value(password))
    return ";".join(parts) + ";"


class SqlServerSource:
    """Opens one pyodbc connection per attempt."""

    def __init__(self, settings, credential_reader=stock.read_credential_password):
        self.settings = settings
        self.credential_reader = credential_reader

    def open_session(self):
        password = None
        if self.settings["identity"]["auth_mode"] == "sql_login":
            password = self.credential_reader(self.settings["identity"]["credential_target"])
        try:
            import pyodbc  # type: ignore
        except ImportError as exc:
            raise SourceReadError("pyodbc is not installed") from exc
        try:
            connection = pyodbc.connect(build_connection_string(self.settings, password), autocommit=True, timeout=15)
        except pyodbc.Error as exc:
            raise SourceReadError("Could not connect to the configured SQL Server") from exc
        finally:
            password = None
        return SqlServerSession(connection, self.settings, pyodbc.Error)


class SqlServerSession:
    def __init__(self, connection, settings, error_type):
        self.connection = connection
        self.error_type = error_type
        read = settings["read"]
        connection.timeout = int(read["query_timeout_seconds"])
        self._run(SESSION_SETUP[0])
        self._run(SESSION_SETUP[1] % int(read["lock_timeout_ms"]))

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def close(self):
        try:
            self.connection.close()
        except Exception:  # noqa: BLE001 - closing a broken connection must not mask the result.
            pass

    def read_identity(self):
        row = self._fetch(IDENTITY_QUERY)[0]
        return {"login": row[0], "user": row[1], "database": row[2], "is_sysadmin": row[3], "is_db_owner": row[4]}

    def read_sql_time(self):
        local, offset_minutes = self._fetch(SQL_TIME_QUERY)[0][:2]
        if not isinstance(local, datetime) or not isinstance(offset_minutes, int):
            raise SourceReadError("SQL read time was not a timestamp")
        return local.replace(tzinfo=timezone(timedelta(minutes=offset_minutes)))

    def read_window(self, key, start, end):
        """Rows (dicts) of one window query for [start, end)."""
        text, pairs = WINDOW_QUERIES[key]
        cursor = self._run(text, (start, end) * pairs)
        try:
            columns = [c[0] for c in cursor.description or []]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except self.error_type as exc:
            raise stock._classify_sql_error(exc) from exc

    def read_check(self, key, params):
        """Rows (dicts) of one check query, with exactly its markers bound."""
        text, markers = CHECK_QUERIES[key]
        if len(params) != markers:
            raise SourceReadError("Check query parameters do not match its markers")
        cursor = self._run(text, tuple(params))
        try:
            columns = [c[0] for c in cursor.description or []]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except self.error_type as exc:
            raise stock._classify_sql_error(exc) from exc

    def _run(self, sql, params=()):
        try:
            cursor = self.connection.cursor()
            cursor.execute(sql, *params) if params else cursor.execute(sql)
            return cursor
        except self.error_type as exc:
            raise stock._classify_sql_error(exc) from exc

    def _fetch(self, sql):
        cursor = self._run(sql)
        try:
            return cursor.fetchall()
        except self.error_type as exc:
            raise stock._classify_sql_error(exc) from exc


# ---------------------------------------------------------------------------------------------
# Rows -> line dataset (pure)
# ---------------------------------------------------------------------------------------------


def _text(value):
    return "" if value is None else str(value).strip()


def _number(value):
    """A SQL number as Decimal (NULL -> 0). Anything else fails the run as a source error."""
    if value is None:
        return Decimal(0)
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise RunFailure(FAILURE_SOURCE, "A number column returned a non-number")
    return Decimal(value)


def _plain(value):
    """Decimal as fixed-point text without an exponent or trailing zeros past the cents."""
    text = format(value, "f")
    if "." in text:
        whole, frac = text.split(".")
        frac = frac.rstrip("0")
        frac = frac + "0" * (2 - len(frac)) if len(frac) < 2 else frac
        text = whole + "." + frac
    return "0.00" if text in ("-0.00", "-0") else text


def _day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise RunFailure(FAILURE_SOURCE, "A date column returned a non-date")


def _local_time(value):
    if value is None:
        return ""
    if not isinstance(value, datetime):
        raise RunFailure(FAILURE_SOURCE, "A time column returned a non-time")
    return value.replace(tzinfo=None, microsecond=0).isoformat()


def to_line_rows(month, invoice_rows, pos_rows):
    """Turn the SQL rows of one month into line dataset rows. Pure.

    Checks: every row's document date is in the month, and no document number belongs to two
    AutoCount documents (doc_type + doc_no is the builder's document key). Lines without an item
    code keep their amounts under NO_ITEM_CODE (counted in the manifest).
    """
    start, end = month_window(month)
    keys = {}
    lines = []
    for doc_type_default, rows in (("IV", invoice_rows), ("POS", pos_rows)):
        for row in rows:
            doc_type = _text(row.get("DocType")) or doc_type_default
            doc_no = _text(row.get("DocNo"))
            doc_day = _day(row.get("DocDate"))
            if not start.date() <= doc_day < end.date():
                raise RunFailure(FAILURE_SOURCE, "A row fell outside its month window")
            owner = keys.setdefault((doc_type, doc_no), row.get("DocKey"))
            if owner != row.get("DocKey"):
                raise RunFailure(FAILURE_DUPLICATE_DOCUMENT,
                                 "Two %s documents share one number in %s" % (doc_type, month))
            item_code = _text(row.get("ItemCode"))
            description = _text(row.get("ItemDescription"))
            if not item_code:
                item_code, description = NO_ITEM_CODE, NO_ITEM_DESCRIPTION
            lines.append({
                "doc_type": doc_type,
                "doc_no": doc_no,
                "doc_date": doc_day.isoformat(),
                "order_id": _text(row.get("OrderId")),
                "mp_order_id": _text(row.get("MpOrderId")),
                "debtor_code": _text(row.get("DebtorCode")),
                "company_name": _text(row.get("CompanyName")),
                "item_code": item_code,
                "item_description": description,
                "item_group": _text(row.get("ItemGroup")),
                "qty": _number(row.get("Qty")),
                "subtotal": _number(row.get("SubTotal")),
                "cost": _number(row.get("Cost")),
                "location": _text(row.get("Location")),
                "outlet": _text(row.get("Outlet")),
                "last_modified": _local_time(row.get("LastModified")),
                "item_category": _text(row.get("ItemCategory")),
                "item_brand": _text(row.get("ItemBrand")),
                "cost_added": Decimal(0),
                "_source_lines": int(_number(row.get("SourceLines"))),
                "_sale_key": overseas_cost.sale_key(doc_type, row.get("DocKey"), row.get("ItemCode"), row.get("Location")),
            })
    lines.sort(key=lambda r: (r["doc_date"], r["doc_type"], r["doc_no"], r["item_code"], r["location"]))
    return lines


def render_lines(lines):
    """The month's line file: CSV (UTF-8, header row) gzipped with a fixed header time, so equal
    content gives equal bytes. Machine data for the builder: cells are written as read (no
    spreadsheet formula quoting, which would change descriptions); it is never delivered to Drive."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(EXTRACT_COLUMNS)
    for line in lines:
        writer.writerow([_plain(line[c]) if isinstance(line[c], Decimal) else line[c] for c in EXTRACT_COLUMNS])
    return gzip.compress(buffer.getvalue().encode("utf-8"), compresslevel=9, mtime=0)


def month_summary(lines):
    """Counts and sums of one month's lines, per document type and in all (for the manifest)."""
    def blank():
        return {"documents": 0, "rows": 0, "source_lines": 0, "qty": Decimal(0), "subtotal": Decimal(0),
                "cost": Decimal(0)}
    by_type, docs = {}, {}
    total = blank()
    no_code = 0
    for line in lines:
        part = by_type.setdefault(line["doc_type"], blank())
        docs.setdefault(line["doc_type"], set()).add(line["doc_no"])
        for target in (part, total):
            target["rows"] += 1
            target["source_lines"] += line["_source_lines"]
            for key in ("qty", "subtotal", "cost"):
                target[key] += line[key]
        no_code += line["item_code"] == NO_ITEM_CODE
    for doc_type, part in by_type.items():
        part["documents"] = len(docs[doc_type])
    total["documents"] = sum(p["documents"] for p in by_type.values())

    def out(part):
        return {k: (_plain(v) if isinstance(v, Decimal) else v) for k, v in part.items()}
    return {"total": out(total), "by_doc_type": {k: out(v) for k, v in sorted(by_type.items())},
            "no_item_code_rows": no_code}


def latest_change_in_file(body):
    """The newest invoice or credit-note last_modified in an archived month file (gzipped CSV), as
    a naive local datetime, or None. Every document in the file was read with a LastModified at or
    before the read, so this is never later than the read itself."""
    rows = csv.DictReader(io.StringIO(gzip.decompress(body).decode("utf-8"), newline=""))
    latest = None
    for row in rows:
        text = (row.get("last_modified") or "").strip()
        if row.get("doc_type") in ("IV", "CN") and text:
            value = datetime.fromisoformat(text)
            latest = value if latest is None or value > latest else latest
    return latest


def month_read_at(month, previous_manifest, archived_body):
    """(last read time or None, basis) of a kept month. Pure.

    The time an earlier run recorded (read_at_local, or that run's as_of_local when it read the
    month); else the newest change inside the archived file, rounded up to the next whole second;
    else unknown (no check).

    The archived file keeps whole seconds but AutoCount's LastModified keeps milliseconds, so the
    month's own newest document (10:00:00.160) is later than its stored time (10:00:00) and would
    count as changed every night. Rounding up misses only a change saved in that same second.
    """
    manifest = previous_manifest if isinstance(previous_manifest, dict) else {}
    entry = (manifest.get("months") or {}).get(month) if isinstance(manifest.get("months"), dict) else None
    entry = entry if isinstance(entry, dict) else {}
    for value in (entry.get("read_at_local"), manifest.get("as_of_local") if entry.get("source") == "read" else None):
        if isinstance(value, str) and value:
            try:
                return datetime.fromisoformat(value).replace(tzinfo=None), READ_AT_RECORDED
            except ValueError:
                pass
    latest = latest_change_in_file(archived_body) if archived_body is not None else None
    if latest is not None:
        return latest.replace(microsecond=0) + timedelta(seconds=1), READ_AT_FROM_FILE
    return None, READ_AT_UNKNOWN


def changed_summary(rows, since, basis):
    """The changed-since-read entry of one kept month from its check rows (None = not checked)."""
    if rows is None:
        return {"checked": False, "since": None, "basis": basis, "documents": None, "by_doc_type": {},
                "last_change": None}
    by_type, last = {}, None
    for row in rows:
        count = int(_number(row.get("Documents")))
        by_type[_text(row.get("DocType"))] = count
        change = row.get("LastChange")
        if count and isinstance(change, datetime):
            change = change.replace(tzinfo=None, microsecond=0)
            last = change if last is None or change > last else last
    return {"checked": True, "since": since.replace(microsecond=0).isoformat(), "basis": basis,
            "documents": sum(by_type.values()), "by_doc_type": dict(sorted(by_type.items())),
            "last_change": last.isoformat() if last else None}


class OverseasCosts:
    """The overseas cost rules (overseas_cost.py) on one night's rows: gives each line its cost_added, says what a
    kept month's documents need now, and collects what a person should look at."""

    def __init__(self, rows, first_month):
        self.result = overseas_cost.follow(
            [overseas_cost.Movement(
                key=int(_number(r.get("StockDTLKey"))), doc_type=_text(r.get("DocType")), doc_key=r.get("DocKey"),
                dtl_key=r.get("DtlKey"), day=r.get("DocDate"), item=_text(r.get("ItemCode")), location=_text(r.get("Location")),
                qty=_number(r.get("Qty")), cost=_number(r.get("Cost")), value=_number(r.get("TotalCost")),
                order_ref=_text(r.get("OrderRef")) or None, doc_no=_text(r.get("DocNo")) or None)
             for r in rows["stock_movements"]],
            [overseas_cost.Receipt(_text(r.get("DocType")), r.get("DtlKey"), _number(r.get("Amount")), _text(r.get("DocNo")))
             for r in rows["overseas_receipts"]],
            {_text(r.get("ItemCode")): _number(r.get("Cost")) for r in rows["item_costs"]},
            [overseas_cost.OrderLink(r.get("DocKey"), _text(r.get("ItemCode")), _text(r.get("Location")), r.get("OrderLine"),
                                     _number(r.get("Units")), r.get("DocDate"), _text(r.get("DocNo"))) for r in rows["order_links"]])
        self.documents = {}  # (doc type, doc no) -> its sales
        for key, sale in self.result.sales.items():
            self.documents.setdefault((key[0], sale.doc_no), []).append(sale)
        # An impossible cost before the first month the reports show changes nothing in them.
        start = month_window(first_month)[0].date()
        self.findings = [f for f in self.result.findings
                         if f.kind != overseas_cost.IMPOSSIBLE_COST or _day(f.day) >= start]
        self.unmoved = []  # lines with a cost that the stock ledger does not know
        self.months = {}

    def price(self, month, lines):
        """Fill cost_added of a month's lines."""
        sales = []
        for line in lines:
            sale = self.result.sales.get(line["_sale_key"])
            if sale:
                sales.append(sale)
                line["cost_added"] = sale.on_top_of(line["cost"], line["qty"]).quantize(COST_ADDED_PLACES)
            elif line["cost"]:
                self.unmoved.append(line)
        self._count(month, sales, sum(1 for line in lines if line["cost_added"]))

    def kept(self, month, cost_rows):
        """Count a kept month's documents, given its cost_now rows. Returns {(doc type, doc no): its sales}."""
        documents = {key: self.documents.get(key, []) for key in
                     ((_text(r.get("DocType")), _text(r.get("DocNo"))) for r in cost_rows)}
        self._count(month, [sale for sales in documents.values() for sale in sales], None)
        return documents

    def _count(self, month, sales, lines_added):
        self.months[month] = {
            "lines_added": lines_added, "estimates": sum(s.estimates for s in sales),
            "no_history": sum(s.no_history for s in sales),
            "not_followed": sum((s.not_followed for s in sales), Decimal(0)),
            "could_be_off": sum((s.could_be_off for s in sales), Decimal(0))}

    def jumped(self, first_share):
        return self.result.estimate_share > max(2 * first_share, ESTIMATE_SHARE_FLOOR)

    def for_builder(self, first_share):
        """What the builder needs for the note beside the margins."""
        return {"estimates_jumped": self.jumped(first_share),
                "months": {m: {k: str(c[k].quantize(COST_ADDED_PLACES)) for k in ("not_followed", "could_be_off")}
                           for m, c in sorted(self.months.items())}}

    def summary(self, first_share):
        """Counts only, for the status and the manifest."""
        kinds = Counter(f.kind for f in self.findings)
        return {"receipts_left_out": kinds[overseas_cost.LEFT_OUT], "impossible_costs": kinds[overseas_cost.IMPOSSIBLE_COST],
                "values_without_quantity": kinds[overseas_cost.VALUE_ONLY],
                "unknown_movements": kinds[overseas_cost.UNKNOWN_KIND], "sales_without_movement": len(self.unmoved),
                "estimate_share": round(self.result.estimate_share, 6), "first_estimate_share": first_share,
                "months": {m: {k: c[k] for k in ("lines_added", "estimates", "no_history")}
                           for m, c in sorted(self.months.items())}}

    def warnings(self, first_share):
        """Plain words, with item codes. The documents are named in OVERSEAS_CHECK_NAME."""
        def items(codes):
            codes = sorted(set(codes))
            return ", ".join(codes[:10]) + (" and %d more" % (len(codes) - 10) if len(codes) > 10 else "")
        texts = (
            (overseas_cost.LEFT_OUT, "%d overseas receipt line(s) do not look right, so their goods stay at AutoCount's cost"),
            (overseas_cost.IMPOSSIBLE_COST, "%d stock movement(s) have an impossible cost in AutoCount; the reports use the average"),
            (overseas_cost.VALUE_ONLY, "%d stock adjustment(s) change a value without a quantity"),
            (overseas_cost.UNKNOWN_KIND, "%d stock movement(s) are of a kind this job does not know"),
        )
        out = []
        for kind, text in texts:
            found = [f for f in self.findings if f.kind == kind]
            if found:
                out.append("%s (items %s)" % (text % len(found), items(f.item for f in found)))
        if self.unmoved:
            out.append("%d sale line(s) have a cost but no stock movement and no delivery order, so nothing is added to them "
                       "(items %s)" % (len(self.unmoved), items(line["item_code"] for line in self.unmoved)))
        if self.jumped(first_share):
            out.append("%.1f%% of the sales of overseas goods are estimates, against %.1f%% on the first night. AutoCount's costs "
                       "may be partly corrected: ask for its cost recalculation"
                       % (100 * self.result.estimate_share, 100 * first_share))
        return ["overseas_cost: %s. Documents: %s in the archive folder" % (text, OVERSEAS_CHECK_NAME) for text in out]

    def check_file(self, as_of):
        """Names the documents and shows that the amounts add up. Private: it stays in the archive folder."""
        return {"as_of_local": as_of,
                "findings": [{"kind": f.kind, "doc_type": f.doc_type, "doc_key": f.doc_key, "doc_no": f.doc_no, "item_code": f.item,
                              "date": _day(f.day).isoformat()} for f in self.findings],
                "sales_without_movement": [{k: line[k] for k in ("doc_type", "doc_no", "doc_date", "item_code", "location")}
                                           for line in self.unmoved],
                "totals": {k: _plain(v.quantize(Decimal("0.01"))) for k, v in self.result.totals.items()},
                "sales_movements": dict(self.result.counts)}


def first_estimate_share(previous_manifest, tonight):
    """The share of estimates on the first night, carried from manifest to manifest."""
    try:
        share = previous_manifest["data_checks"]["overseas_cost"]["first_estimate_share"]
    except (KeyError, TypeError):
        share = None
    return share if isinstance(share, (int, float)) and not isinstance(share, bool) else round(tonight, 6)


def cost_moved(archived_body, rows, documents=None):
    """How far the cost of one kept month has moved since it was read: its archived file against the cost
    AutoCount has now for each document (rows of the cost_now queries). Pure.

    Both sides include what is added for goods from overseas suppliers (documents: {(doc type, doc no): its
    overseas_cost.Sale list}), so a cost that AutoCount has since corrected does not read as moved. A document with
    such goods may differ by the rounding of the average: a cent for each of those lines, two at least. Every other
    document is compared to the cent. One that is only on one side (added, cancelled or moved to another
    month) counts too. Till receipts count only when the archived file has them: a month read before
    they were switched on is not short of them."""
    cents = Decimal("0.01")
    then, now = {}, {}
    then_lines, now_lines = Counter(), Counter()  # lines with an added part
    for row in csv.DictReader(io.StringIO(gzip.decompress(archived_body).decode("utf-8"), newline="")):
        key = (row["doc_type"], row["doc_no"])
        added = Decimal(row.get("cost_added") or 0)
        then[key] = then.get(key, Decimal(0)) + Decimal(row["cost"]) + added
        then_lines[key] += added != 0
    kinds = {"IV", "CN"} | {doc_type for doc_type, _ in then}
    for row in rows:
        key = (_text(row.get("DocType")), _text(row.get("DocNo")))
        if key[0] in kinds:
            now[key] = now.get(key, Decimal(0)) + _number(row.get("Cost"))
    for key in now:
        for added in (sale.on_top_of(sale.book) for sale in (documents or {}).get(key, ())):
            now[key] += added
            now_lines[key] += added.quantize(COST_ADDED_PLACES) != 0

    def differs(key):
        before, after = then.get(key, Decimal(0)), now.get(key, Decimal(0))
        added_lines = max(then_lines[key], now_lines[key])
        if added_lines and key in then and key in now:
            return abs(before - after) > cents * max(added_lines, 2)
        return before.quantize(cents) != after.quantize(cents)

    moved = [key for key in then.keys() | now.keys() if differs(key)]
    before, after = (sum(part.values(), Decimal(0)).quantize(cents) for part in (then, now))
    return {"documents": len(moved), "then": float(before), "now": float(after), "change": float(after - before)}


def delivered_summary(rows):
    """Delivery-order units not yet invoiced, per DO month and location, sorted. Counts only, never a customer."""
    sums = {}
    for row in rows:
        entry = sums.setdefault((_do_month(row), _text(row.get("Location"))), [0, 0, Decimal(0)])
        for n, column in enumerate(("Documents", "LineCount", "Units")):  # an order has one customer: no document twice
            entry[n] += _number(row.get(column))
    return [{"month": month, "location": location, "documents": int(documents), "lines": int(lines), "units": _plain(units)}
            for (month, location), (documents, lines, units) in sorted(sums.items())]


def delivered_for_builder(rows):
    """The same units with the customer account, for the builder's --delivered. Never in the manifest."""
    return [{"month": _do_month(row), "location": _text(row.get("Location")), "debtor_code": _text(row.get("DebtorCode")),
             "units": _plain(_number(row.get("Units")))} for row in rows]


def _do_month(row):
    return "%04d-%02d" % (int(_number(row.get("DocYear"))), int(_number(row.get("DocMonth"))))


def till_times(rows):
    """{receipt number: when it was rung} for the builder's --till-times. A receipt without a time, or a number that two
    receipts share, is left out: it stays on AutoCount's day and is counted."""
    times, twice = {}, set()
    for row in rows:
        number, rung = _text(row.get("DocNo")), _local_time(row.get("CreatedTime"))
        if number in times:
            twice.add(number)
        if number and rung:
            times[number] = rung
    return {number: rung for number, rung in times.items() if number not in twice}


def channel_accounts(builder_settings):
    """Channel -> its customer accounts: the builder's `platforms` of that name, else the channel view of
    that name (Shopify). A channel the settings do not name has none, so its time is null."""
    out = {}
    for channel in ARRIVAL_CHANNELS:
        codes = [code for code, name in builder_settings.platforms.items() if name.lower() == channel]
        if not codes:
            codes = [code for view in builder_settings.views if view.name == channel for code in view.debtor_codes]
        out[channel] = tuple(codes)
    return out


def arrival_summary(rows_by_channel):
    """Channel -> when its newest invoice was created (local time, whole seconds), or None. Times only."""
    return {channel: max((_local_time(row.get("LastCreated")) for row in rows), default="") or None
            for channel, rows in rows_by_channel.items()}


def item_brands(rows):
    """{item code: brand} of the item list now, for the builder's --item-brands."""
    return {_text(row.get("ItemCode")): _text(row.get("ItemBrand")) for row in rows if _text(row.get("ItemCode"))}


def control_sums(rows):
    """Row count plus the sum of every numeric column (the double-read stability check)."""
    columns = {}
    for row in rows:
        for column, value in row.items():
            if isinstance(value, (int, Decimal)) and not isinstance(value, bool):
                columns[column] = columns.get(column, Decimal(0)) + Decimal(value)
    return len(rows), sorted((c, str(v)) for c, v in columns.items())


# ---------------------------------------------------------------------------------------------
# Delivery helpers
# ---------------------------------------------------------------------------------------------


def tree_files(root):
    """(relative posix path, bytes) of every file under root, sorted."""
    root = Path(root)
    return sorted((p.relative_to(root).as_posix(), p.read_bytes()) for p in root.rglob("*") if p.is_file())


def changed_entries(root, files):
    """The files whose bytes differ from what is already at root (new files included)."""
    out = []
    for rel, data in files:
        target = Path(root, *rel.split("/"))
        try:
            if target.is_file() and stock.file_sha256(target) == hashlib.sha256(data).hexdigest():
                continue
        except OSError:
            pass
        out.append((target, data))
    return out


def deliver(root, files, tag):
    """Copy changed files into a Drive for desktop folder. Returns (delivery status, written, kept).

    The folder must already exist (the owner creates and shares it): the job never creates it, so
    a wrong or unmounted path cannot quietly become a local folder. Nothing is deleted there.
    """
    if root is None:
        return DELIVERY_NOT_CONFIGURED, 0, 0
    root = Path(root)
    if not root.is_dir():
        return DELIVERY_FOLDER_MISSING, 0, 0
    entries = changed_entries(root, files)
    try:
        stock.publish_verified_set(entries, tag)
    except VerifyError:
        return DELIVERY_VERIFY_FAILED, 0, 0
    except OSError:
        return DELIVERY_COPY_FAILED, 0, 0
    return DELIVERY_HANDED, len(entries), len(files) - len(entries)


def combined_delivery(statuses):
    """One delivery status for the alert: the first failure, else handed, else not configured."""
    values = [statuses[t] for t in DELIVERY_TARGETS]
    for value in values:
        if value in DELIVERY_FAILURES or value == DELIVERY_SKIPPED:
            return value
    return DELIVERY_HANDED if DELIVERY_HANDED in values else DELIVERY_NOT_CONFIGURED


# ---------------------------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------------------------


def run_builder(python, settings_path, line_paths, out_dir, as_of, data_from, previous_feed, timeout,
                changed_since_final=None, item_brands=None, cost_not_followed=None, till_times=None, delivered=None):
    """Run the builder as a child process. Returns (exit code, parsed JSON summary or None).
    -I: isolated mode, so no module is picked up from the working folder or PYTHONPATH."""
    argv = [python, "-I", str(BUILDER_SCRIPT), "--settings", str(settings_path), "--out-dir", str(out_dir),
            "--as-of", as_of, "--data-from", data_from, "--previous-feed", str(previous_feed)]
    if changed_since_final is not None:
        argv += ["--changed-since-final", str(changed_since_final)]
    if item_brands is not None:
        argv += ["--item-brands", str(item_brands)]
    if cost_not_followed is not None:
        argv += ["--cost-not-followed", str(cost_not_followed)]
    if till_times is not None:
        argv += ["--till-times", str(till_times)]
    if delivered is not None:
        argv += ["--delivered", str(delivered)]
    for path in line_paths:
        argv += ["--lines", str(path)]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return None, {"failure_class": "timeout"}
    try:
        summary = json.loads(done.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        summary = None
    return done.returncode, summary


class SalesExtractRun:
    """One nightly run. Owns the lock, the staging folder and every write, in this order:

    read (identity first) -> stage month files -> build -> archive set (month files, feed,
    manifest, all verified before any move) -> finance and sales Drive folders (changed files
    only) -> status file -> alert. A failure at any step before the archive set publishes nothing.
    """

    def __init__(self, settings, source=None, environ=None, clock=None, sleep=time.sleep,
                 alert_transport=None, credential_reader=None, builder_runner=run_builder,
                 python=sys.executable):
        self.settings = settings
        self.source = source
        self.environ = environ
        self.clock = clock
        self.sleep = sleep
        self.alert_transport = alert_transport
        self.credential_reader = credential_reader
        self.builder_runner = builder_runner
        self.python = python
        self.tz = stock.load_zone(settings["timezone"])
        self.run_id = uuid.uuid4().hex
        self.tag = self.run_id[:8]
        output = settings["output"]
        self.archive_root = Path(output["archive_root"])
        self.roots = {
            "finance": Path(output["finance_delivery_root"]) if output["finance_delivery_root"] else None,
            "sales": Path(output["sales_delivery_root"]) if output["sales_delivery_root"] else None,
        }
        self.warnings = []

    # -- paths ----------------------------------------------------------------------------
    def line_path(self, folder, month):
        return Path(folder) / ("%s%s.csv.gz" % (LINE_FILE_PREFIX, month))

    def archived_months(self):
        folder = self.archive_root / LINES_DIR
        if not folder.is_dir():
            return set()
        return {m.group(1) for m in (LINE_FILE_RE.match(p.name) for p in folder.iterdir())
                if m and self._has_added_cost(folder / m.group(0))}

    @staticmethod
    def _has_added_cost(path):
        """A month read before cost_added existed does not count as archived, so it is read again. A damaged file does
        count: an open month is read again anyway, and a kept one must stop the night, not be replaced quietly."""
        try:
            with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
                header = next(csv.reader(file), None)
        except (OSError, EOFError, zlib.error, UnicodeDecodeError, csv.Error):
            return True
        return header is None or "cost_added" in header

    def previous_feed(self):
        path = self.archive_root / FEED_NAME
        if not path.exists():
            return None
        try:
            feed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RunFailure(FAILURE_PREVIOUS_FEED, "The archived feed could not be read") from exc
        if not isinstance(feed, dict) or feed.get("schema") != builder.FEED_SCHEMA:
            raise RunFailure(FAILURE_PREVIOUS_FEED, "The archived feed is not a sales margin feed")
        return feed

    def previous_manifest(self):
        """The last published manifest, or None (first run, or unreadable: then each kept month's
        last-read time falls back to its archived file, and the manifest says so)."""
        try:
            manifest = json.loads((self.archive_root / LATEST_MANIFEST_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return manifest if isinstance(manifest, dict) else None

    # -- read -----------------------------------------------------------------------------
    def read_months(self, months_for, checks_for=None, accounts=None):
        """Open a session per attempt, check the identity, read the SQL time, plan the months
        (months_for(current month) -> months) and read each month twice. Then, on the same
        connection, the checks: checks_for() -> {kept month: last read time or None}, and accounts, channel ->
        customer accounts whose newest invoice is dated. Returns a snapshot."""
        read = self.settings["read"]
        include_pos = self.settings["extract"]["include_pos"]
        identity = {"checked": False}
        last_failure = None
        for attempt in range(1, read["max_attempts"] + 1):
            if attempt > 1:
                self.sleep(read["retry_backoff_seconds"])
            try:
                session = self.source.open_session()
            except CredentialUnavailableError as exc:
                raise RunFailure(FAILURE_CREDENTIAL, "The SQL login password could not be read") from exc
            except SourceReadError as exc:
                raise RunFailure(FAILURE_SOURCE, sanitize_error(str(exc))) from exc
            try:
                with session:
                    identity = stock.check_identity(session.read_identity(), self.settings, self.environ)
                    sql_now = session.read_sql_time()
                    local_now = datetime.fromisoformat(stock._as_local(sql_now, self.tz)).replace(tzinfo=None)
                    months = months_for(month_of(local_now))
                    data, stable = {}, True
                    for month in months:
                        start, end = month_window(month)
                        first = self._read_month(session, start, end, include_pos)
                        second = self._read_month(session, start, end, include_pos)
                        if {k: control_sums(v) for k, v in first.items()} != {k: control_sums(v) for k, v in second.items()}:
                            stable = False
                            break
                        data[month] = first
                    till_window = None
                    if include_pos:
                        till_window = (month_window(self.settings["extract"]["first_month"])[0],
                                       month_window(month_of(local_now))[1])
                    checks = self._read_checks(session, checks_for, accounts, till_window) if stable else None
            except SourceLockTimeout:
                last_failure = (FAILURE_LOCK_TIMEOUT, "Lock timeout on every attempt")
                continue
            except SourceReadError as exc:
                raise RunFailure(FAILURE_SOURCE, sanitize_error(str(exc))) from exc
            if stable:
                return {"sql_now": sql_now, "local_now": local_now, "months": months, "data": data,
                        "attempts": attempt, "identity": identity, "checks": checks}
            last_failure = (FAILURE_UNSTABLE, "Sales data kept changing during every attempt")
        failure = RunFailure(last_failure[0], last_failure[1])
        failure.identity = identity
        raise failure

    @staticmethod
    def _read_checks(session, checks_for, accounts=None, till_window=None):
        """Read once: per kept month its changed documents and the cost its documents have now, DO units not
        invoiced, when each till receipt in till_window was rung (None = tills are off), when each channel's newest
        invoice was created, the stock movements behind the cost of overseas goods and every item's brand now. The month's costs are
        only compared here."""
        changed, costs = {}, {}
        for month, since in sorted((checks_for() if checks_for else {}).items()):
            start, end = month_window(month)
            if since is not None:
                changed[month] = session.read_check("changed_since_read", (start, end, since) * 2)
            costs[month] = session.read_check("cost_now", (start, end) * 2)
            if till_window:
                costs[month] = costs[month] + session.read_check("pos_cost_now", (start, end))
        arrivals = {channel: [row for code in codes for row in session.read_check("newest_invoice_created", (code,))]
                    for channel, codes in (accounts or {}).items()}
        return {"changed": changed, "costs": costs, "delivered": session.read_check("delivered_not_invoiced", ()),
                "till_times": session.read_check("till_times", till_window) if till_window else None,
                "arrivals": arrivals, "overseas": {name: session.read_check(name, ()) for name in OVERSEAS_QUERIES},
                "item_brands": SalesExtractRun._read_item_brands(session)}

    @staticmethod
    def _read_item_brands(session):
        """The item list only names brands, so when this one query fails the night goes on without it (None).
        Read last, and not again: a lock timeout here must not read every month again."""
        try:
            return session.read_check("item_brands", ())
        except (SourceLockTimeout, SourceReadError):
            return None

    @staticmethod
    def _read_month(session, start, end, include_pos):
        return {
            "invoice_lines": session.read_window("invoice_lines", start, end),
            "pos_lines": session.read_window("pos_lines", start, end) if include_pos else [],
            "other_documents": session.read_window("other_documents", start, end),
        }

    # -- run ------------------------------------------------------------------------------
    def run(self):
        """One run. Returns the status dict (also written as last_run_status.json)."""
        started = stock._now(self.tz, self.clock)
        status = {
            "job": JOB,
            "run_id": self.run_id,
            "status": "failed",
            "failure_class": None,
            "build_failure_class": None,
            "build_warnings": None,
            "message": None,
            "started_at": started.isoformat(),
            "finished_at": None,
            "as_of_local": None,
            "months_read": None,
            "months_kept": None,
            "month_status": None,
            "delivery": {t: (DELIVERY_SKIPPED if self.roots[t] else DELIVERY_NOT_CONFIGURED) for t in DELIVERY_TARGETS},
            "delivery_status": None,
            "files_written": {t: 0 for t in DELIVERY_TARGETS},
            "warning_count": 0,
            # Kept (Final) months that AutoCount changed after their last read: {month: documents}.
            "changed_since_final": None,
            # Kept months whose cost is no longer what was read: {month: documents}.
            "cost_moved_since_final": None,
            # Goods from overseas suppliers at the supplier's full price: counts only.
            "overseas_cost": None,
        }
        lock_path = None
        staging = None
        archive_set = None
        outputs = None
        manifest = None
        try:
            self.archive_root.mkdir(parents=True, exist_ok=True)
            lock_path = self._acquire_lock(started)
            builder_settings = self.settings["build"]["settings_path"]
            accounts = channel_accounts(load_builder_settings(builder_settings))
            feed = self.previous_feed()
            archived = self.archived_months()
            first_month = self.settings["extract"]["first_month"]
            previous_manifest = self.previous_manifest()
            plan, read_at = {}, {}

            def months_for(current):
                plan["read"], plan["kept"] = plan_months(current, first_month, archived, feed)
                return plan["read"]

            def checks_for():
                for month in plan["kept"]:
                    if month not in read_at:
                        body = self.line_path(self.archive_root / LINES_DIR, month).read_bytes()
                        read_at[month] = month_read_at(month, previous_manifest, body)
                return {m: read_at[m][0] for m in plan["kept"]}

            self.source = self.source or SqlServerSource(self.settings, **(
                {"credential_reader": self.credential_reader} if self.credential_reader else {}))
            snapshot = self.read_months(months_for, checks_for, accounts)
            if snapshot["identity"].get("privileged"):
                self.warnings.append("Privileged read identity (sysadmin or db_owner) allowed by allow_privileged_identity")
            as_of = snapshot["local_now"].replace(microsecond=0).isoformat()
            status.update(as_of_local=as_of, months_read=plan["read"], months_kept=plan["kept"])
            if not plan["read"] and not plan["kept"]:
                raise RunFailure(FAILURE_CONFIG, "extract.first_month is after the current month")

            staging = self.archive_root / STAGING_DIR / self.run_id
            (staging / LINES_DIR).mkdir(parents=True)
            month_files, summaries = {}, {}
            overseas = OverseasCosts(snapshot["checks"]["overseas"], first_month)
            for month in plan["read"]:
                data = snapshot["data"][month]
                for row in data["other_documents"]:
                    if int(_number(row.get("Documents"))) > 0:
                        raise RunFailure(FAILURE_UNSUPPORTED_DOCUMENTS,
                                         "%s has %s documents, which this job does not extract yet" % (month, _text(row.get("DocType"))))
                lines = to_line_rows(month, data["invoice_lines"], data["pos_lines"])
                overseas.price(month, lines)
                body = render_lines(lines)
                path = self.line_path(staging / LINES_DIR, month)
                path.write_bytes(body)
                month_files[month] = (path, body)
                summaries[month] = dict(month_summary(lines), source="read", read_at_local=as_of,
                                        sha256=hashlib.sha256(body).hexdigest())
            changed = {}
            for month in plan["kept"]:
                path = self.line_path(self.archive_root / LINES_DIR, month)
                body = path.read_bytes()
                since, basis = read_at[month]
                changed[month] = changed_summary(snapshot["checks"]["changed"].get(month), since, basis)
                changed[month]["cost"] = cost_moved(body, snapshot["checks"]["costs"][month],
                                                    overseas.kept(month, snapshot["checks"]["costs"][month]))
                summaries[month] = {"source": "kept", "sha256": hashlib.sha256(body).hexdigest(),
                                    # Carried forward only when an earlier run recorded it.
                                    "read_at_local": since.isoformat() if basis == READ_AT_RECORDED else None,
                                    "changed_since_read": changed[month]}
                if changed[month]["documents"]:
                    # Counts only. The month stays as read; the owner decides on a re-read.
                    self.warnings.append(
                        "%s: %d document(s) changed in AutoCount after this kept month was last read; "
                        "it is not read again without an owner OK" % (month, changed[month]["documents"]))
                if changed[month]["cost"]["documents"]:
                    self.warnings.append(
                        "%s: AutoCount now has another cost for %d document(s) of this kept month; its figures stay as "
                        "they were read, and it is not read again without an owner OK" % (month, changed[month]["cost"]["documents"]))
            status["changed_since_final"] = {m: c["documents"] for m, c in sorted(changed.items()) if c["documents"]}
            status["cost_moved_since_final"] = {
                m: c["cost"]["documents"] for m, c in sorted(changed.items()) if c["cost"]["documents"]}
            changed_path = staging / CHANGED_SINCE_FINAL_NAME
            changed_path.write_bytes(stock.json_bytes(changed))
            first_share = first_estimate_share(previous_manifest, overseas.result.estimate_share)
            status["overseas_cost"] = overseas.summary(first_share)
            self.warnings.extend(overseas.warnings(first_share))
            not_followed_path = staging / COST_NOT_FOLLOWED_NAME
            not_followed_path.write_bytes(stock.json_bytes(overseas.for_builder(first_share)))
            brand_rows = snapshot["checks"]["item_brands"]
            brands, brands_path = item_brands(brand_rows or []), None
            if brands:
                brands_path = staging / ITEM_BRANDS_NAME
                brands_path.write_bytes(stock.json_bytes(brands))
            else:
                self.warnings.append(
                    "item_brands: the item list %s, so brands come from the sales lines this time. An item whose brand "
                    "was filled in later can read \"Brand missing in AutoCount\". No total is affected"
                    % ("could not be read" if brand_rows is None else "came back empty"))
            till_rows, till_path = snapshot["checks"]["till_times"], None
            if till_rows is not None:
                till_path = staging / TILL_TIMES_NAME
                till_path.write_bytes(stock.json_bytes(till_times(till_rows)))
            delivered_path = staging / DELIVERED_NAME
            delivered_path.write_bytes(stock.json_bytes(delivered_for_builder(snapshot["checks"]["delivered"])))
            line_paths = [month_files[m][0] if m in month_files else self.line_path(self.archive_root / LINES_DIR, m)
                          for m in sorted(plan["read"] + plan["kept"])]

            out_dir = staging / "out"
            code, summary = self.builder_runner(
                self.python, builder_settings, line_paths, out_dir, as_of, first_month + "-01",
                self.archive_root / FEED_NAME, self.settings["build"]["timeout_seconds"], changed_path,
                brands_path, not_followed_path, till_path, delivered_path,
            )
            if code != 0 or not isinstance(summary, dict) or summary.get("status") != "success":
                cls = summary.get("failure_class") if isinstance(summary, dict) else None
                status["build_failure_class"] = cls if cls in BUILD_FAILURE_CLASSES else "crashed"
                raise RunFailure(FAILURE_BUILD, "The sales margin builder stopped (%s)" % status["build_failure_class"])
            status["month_status"] = summary.get("status_by_month")
            # The builder's warnings (for example a fee-group item nobody listed, shared as a
            # discount) name item codes only; they go into the status and the manifest.
            build_warnings = [w[:300] for w in (summary.get("warnings") or []) if isinstance(w, str)]
            status["build_warnings"] = build_warnings
            self.warnings.extend("builder: " + w for w in build_warnings)
            outputs = {"finance": tree_files(out_dir / "finance"), "sales": tree_files(out_dir / "sales")}
            feed_bytes = dict(outputs["finance"]).get(FEED_NAME)
            if feed_bytes is None:
                raise RunFailure(FAILURE_BUILD, "The builder wrote no feed")

            manifest = {
                "job": JOB,
                "schema_version": SCHEMA_VERSION,
                "run_id": self.run_id,
                "status": "success",
                "started_at": started.isoformat(),
                "as_of_local": as_of,
                "as_of_sql": snapshot["sql_now"].isoformat(),
                "timezone": self.settings["timezone"],
                "source": {
                    "database": self.settings["source"]["expected_database"],
                    "queries_sha256": queries_sha256(),
                    "settings_sha256": settings_sha256(self.settings),
                    "builder_settings_sha256": stock.file_sha256(builder_settings),
                    "git_commit": stock.git_commit(),
                    "include_pos": self.settings["extract"]["include_pos"],
                },
                "identity": snapshot["identity"],
                "attempts": snapshot["attempts"],
                "months": {m: summaries[m] for m in sorted(summaries)},
                "month_status": status["month_status"],
                # Data checks (#246 L8-B, #520 row 11a): counts and times only, never a customer, document or
                # amount.
                "changed_since_final": status["changed_since_final"],
                "cost_moved_since_final": status["cost_moved_since_final"],
                "data_checks": {
                    "delivered_not_invoiced": delivered_summary(snapshot["checks"]["delivered"]),
                    "customer_group_unmatched": summary.get("customer_group_unmatched"),
                    "placeholder_item_lines": summary.get("placeholder_item_lines"),
                    "channel_last_invoice": arrival_summary(snapshot["checks"]["arrivals"]),
                    "overseas_cost": status["overseas_cost"],
                },
                "outputs": {t: {rel: hashlib.sha256(data).hexdigest() for rel, data in outputs[t]} for t in DELIVERY_TARGETS},
                "warnings": list(self.warnings),
            }
            archive_set = [(self.line_path(self.archive_root / LINES_DIR, m), month_files[m][1]) for m in sorted(month_files)]
            archive_set.append((self.archive_root / FEED_NAME, feed_bytes))
            archive_set.append((self.archive_root / OVERSEAS_CHECK_NAME, stock.json_bytes(overseas.check_file(as_of))))
            archive_set.append((self.archive_root / LATEST_MANIFEST_NAME, stock.json_bytes(manifest)))
            status["status"] = "success"
        except RunFailure as exc:
            status["failure_class"] = exc.failure_class
            status["message"] = "%s (run %s)" % (sanitize_error(str(exc)), self.tag)
        except ConfigError as exc:
            status["failure_class"] = exc.failure_class
            status["message"] = "Settings invalid: %s (run %s)" % (exc, self.tag)
        except Exception:  # noqa: BLE001 - every outcome writes a status; details stay out of it.
            status["failure_class"] = FAILURE_INTERNAL
            status["message"] = "Unexpected error (run %s)" % self.tag

        if status["status"] == "success":
            try:
                stock.publish_verified_set(archive_set, self.tag)
            except OSError:
                status.update(status="failed", failure_class=FAILURE_LATEST,
                              message="Could not replace the archived month files and feed (run %s)" % self.tag)
        if status["status"] == "success":
            finance_files = outputs["finance"] + [(LATEST_MANIFEST_NAME, stock.json_bytes(manifest))]
            for target, files in (("finance", finance_files), ("sales", outputs["sales"])):
                result, written, _ = deliver(self.roots[target], files, self.tag)
                status["delivery"][target] = result
                status["files_written"][target] = written
        status["delivery_status"] = combined_delivery(status["delivery"])
        status["warning_count"] = len(self.warnings)
        status["finished_at"] = stock._now(self.tz, self.clock).isoformat()
        status["alert_status"], status["alert_http_status"] = send_run_alert(
            self.settings, self.archive_root, status, started, self.run_id, self.environ, self.alert_transport,
            self.credential_reader,
        )
        for root in (self.archive_root, self.roots["finance"]):
            if root is None or (root != self.archive_root and not root.is_dir()):
                continue
            try:
                root.mkdir(parents=True, exist_ok=True)
                stock.publish_verified(root / LAST_RUN_STATUS_NAME, stock.json_bytes(status), self.tag)
            except OSError:
                pass
        self._tidy_staging(staging, status["status"] == "success")
        if lock_path is not None:
            stock.release_lock(lock_path, self.run_id)
        result = dict(status)
        result["_manifest"] = manifest if status["status"] == "success" else None
        result["_warnings"] = list(self.warnings)
        return result

    def _tidy_staging(self, staging, succeeded):
        """Remove this run's staging folder; a failed run's is kept as the one last_failed_run."""
        if staging is None or not staging.exists():
            return
        try:
            if succeeded:
                shutil.rmtree(staging)
                return
            keep = self.archive_root / STAGING_DIR / LAST_FAILED_DIR
            if keep.exists():
                shutil.rmtree(keep)
            staging.rename(keep)
        except OSError:
            self.warnings.append("Could not tidy the staging folder")

    def _acquire_lock(self, now):
        """The stock exporter's lock rule with this job's lock file."""
        path = self.archive_root / LOCK_NAME
        payload = stock.json_bytes({"run_id": self.run_id, "pid": os.getpid(), "started_at": now.isoformat()})
        try:
            stock.write_exclusive(path, payload)
            return path
        except FileExistsError:
            pass
        held = stock._read_lock(path)
        if held is None:
            raise RunFailure(FAILURE_STALE_LOCK, "The lock file is unreadable; check no run is active, then remove it")
        age = now - held["started_at"]
        if age <= timedelta(minutes=stock.LOCK_STALE_AFTER_MINUTES):
            raise RunFailure(FAILURE_ALREADY_RUNNING, "Another run holds the lock")
        boot = stock._boot_time()
        before_boot = boot is not None and held["started_at"] < boot - timedelta(seconds=stock.LOCK_BOOT_TOLERANCE_SECONDS)
        if not before_boot and stock._pid_running(held["pid"], held["started_at"]):
            raise RunFailure(FAILURE_ALREADY_RUNNING, "Another run holds the lock")
        try:
            if path.read_bytes() != held["raw"]:
                raise RunFailure(FAILURE_ALREADY_RUNNING, "Another run holds the lock")
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise RunFailure(FAILURE_STALE_LOCK, "A lock left by a killed run could not be removed") from exc
        try:
            stock.write_exclusive(path, payload)
        except FileExistsError as exc:
            raise RunFailure(FAILURE_ALREADY_RUNNING, "Another run holds the lock") from exc
        self.warnings.append("Cleared a lock left by run %s" % held["run_id"][:8])
        return path


def run_once(settings, **kwargs):
    return SalesExtractRun(settings, **kwargs).run()


# ---------------------------------------------------------------------------------------------
# Error alerts. Errors only; never changes a run's outcome.
# ---------------------------------------------------------------------------------------------


def alert_conditions(status):
    """Condition keys a status raises. A failed run raises only run_failed keyed by its classes."""
    if status.get("status") != "success":
        failure_class = status.get("failure_class")
        key = "run_failed:%s" % (failure_class if failure_class in ALERT_FAILURE_CLASSES else "unknown")
        if failure_class == FAILURE_BUILD:
            build_class = status.get("build_failure_class")
            key += ":%s" % (build_class if build_class in BUILD_FAILURE_CLASSES else "crashed")
        return [key]
    return ["delivery_failed"] if status.get("delivery_status") in DELIVERY_FAILURES else []


def load_alert_state(archive_root):
    try:
        raw = json.loads(Path(archive_root, ALERT_STATE_NAME).read_text(encoding="utf-8"))
        if raw.get("schema") != ALERT_STATE_SCHEMA or not isinstance(raw.get("alerted"), dict):
            return {}
        return {str(k): v for k, v in raw["alerted"].items() if isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        return {}


def save_alert_state(archive_root, alerted, tag):
    stock.replace_atomic(
        Path(archive_root) / ALERT_STATE_NAME,
        stock.json_bytes({"schema": ALERT_STATE_SCHEMA, "alerted": dict(sorted(alerted.items()))}),
        tag,
    )


def _keep_alert_state(archive_root, kept, alerted, tag):
    if kept != alerted:
        try:
            save_alert_state(archive_root, kept, tag)
        except OSError:
            pass


def build_alert_payload(status, active, kind, started):
    """The sanitized event: closed keys and closed values only, whatever the status dict holds."""
    run_id = status.get("run_id")
    succeeded = status.get("status") == "success"
    failure_class = status.get("failure_class")
    build_class = status.get("build_failure_class")
    failed_build = not succeeded and failure_class == FAILURE_BUILD
    return {
        "schema": ALERT_SCHEMA,
        "event": ALERT_EVENT,
        "run_id": run_id if isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id) else "unknown",
        "run_day_local": started.date().isoformat(),
        "alert_kind": kind if kind in ALERT_KINDS else "new",
        "status": "success" if succeeded else "failed",
        "failure_class": None if succeeded else (failure_class if failure_class in ALERT_FAILURE_CLASSES else "unknown"),
        "build_failure_class": (build_class if build_class in BUILD_FAILURE_CLASSES else "crashed") if failed_build else None,
        "conditions": [c for c in ALERT_CONDITIONS if c in {key.split(":", 1)[0] for key in active}],
        "delivery_status": stock._alert_enum(status.get("delivery_status"), DELIVERY_STATUSES),
    }


def send_run_alert(settings, archive_root, status, started, run_id, environ=None, transport=None,
                   credential_reader=None):
    """At most one bounded POST. Returns (alert_status, http_status). Never raises and never returns
    the URL, headers, secret or body. Same steps as the AR/AP export's send_run_alert."""
    alert = settings["alert"]
    if not alert["webhook_enabled"]:
        return ALERT_DISABLED, None
    http_status = None
    tag = run_id[:8]
    try:
        active = alert_conditions(status)
        alerted = load_alert_state(archive_root)
        kind, kept = stock.plan_alert(alerted, active, started, alert["repeat_hours"])
        secret = stock.read_alert_secret(alert, environ, credential_reader)
        if secret is None:
            _keep_alert_state(archive_root, kept, alerted, tag)
            return ALERT_SECRET_UNAVAILABLE, None
        if kind is None:
            _keep_alert_state(archive_root, kept, alerted, tag)
            return (ALERT_NONE if not active else ALERT_SUPPRESSED), None
        payload = build_alert_payload(status, active, kind, started)
        if tuple(payload) != ALERT_PAYLOAD_KEYS:
            return ALERT_ERROR, None
        body = json.dumps(payload, ensure_ascii=True).encode("ascii")
        headers = {"Content-Type": "application/json", "User-Agent": ALERT_USER_AGENT, alert["auth_header_name"]: secret}
        try:
            code = (transport or stock.post_alert)(alert["webhook_url"], headers, body, alert["timeout_seconds"])
        except (OSError, ValueError, http.client.HTTPException):
            code = None
        http_status = stock._http_status(code)
        if http_status is None or not 200 <= http_status < 300:
            _keep_alert_state(archive_root, kept, alerted, tag)
            return ALERT_SEND_FAILED, http_status
        sent_state = dict(kept)
        sent_state.update((key, started.isoformat()) for key in active)
        try:
            save_alert_state(archive_root, sent_state, tag)
        except OSError:
            pass
        return ALERT_SENT, http_status
    except Exception:  # noqa: BLE001 - an alert bug must never change the run's result.
        return ALERT_ERROR, http_status


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------


def config_failure_status(raw, message, failure_class, clock=None):
    """Best-effort failed last_run_status.json for invalid settings, when an archive root is readable."""
    output = raw.get("output") if isinstance(raw, dict) else None
    root = output.get("archive_root") if isinstance(output, dict) else None
    if not isinstance(root, str) or not root.strip():
        return None
    tz = timezone.utc
    try:
        tz = stock.load_zone(DEFAULT_SETTINGS["timezone"])
    except RuntimeError:
        pass
    run_id = uuid.uuid4().hex
    now = stock._now(tz, clock)
    status = {
        "job": JOB, "run_id": run_id, "status": "failed", "failure_class": failure_class,
        "build_failure_class": None, "message": "%s (run %s)" % (message, run_id[:8]),
        "started_at": now.isoformat(), "finished_at": now.isoformat(), "as_of_local": None,
        "delivery_status": DELIVERY_SKIPPED,
        # The alert settings cannot be trusted when the settings are invalid: no alert is attempted.
        "alert_status": ALERT_SKIPPED_CONFIG, "alert_http_status": None,
    }
    try:
        Path(root).mkdir(parents=True, exist_ok=True)
        stock.publish_verified(Path(root) / LAST_RUN_STATUS_NAME, stock.json_bytes(status), run_id[:8])
    except (OSError, ValueError):
        pass
    return status


def main(argv=None, source=None, environ=None, clock=None, alert_transport=None, credential_reader=None,
         builder_runner=run_builder):
    parser = argparse.ArgumentParser(description="Nightly read-only AC2 sales extract for the sales margin builder (#246).")
    parser.add_argument("--config", required=True, help="Local settings JSON (never committed).")
    parser.add_argument("--dry-run-config", action="store_true", help="Validate the settings only; reads no data.")
    args = parser.parse_args(argv)

    raw = None
    try:
        raw = stock.load_settings_file(args.config)
        settings = validate_settings(raw)
    except Exception as exc:  # noqa: BLE001 - a settings failure leaves a status, never a traceback.
        if isinstance(exc, ConfigError):
            failure_class, message = exc.failure_class, "Settings invalid: %s" % exc
        else:
            failure_class, message = FAILURE_INTERNAL, "Settings could not be validated (unexpected error)"
        if not args.dry_run_config and raw is not None:
            config_failure_status(raw, message, failure_class, clock)
        _print({"status": "failed", "failure_class": failure_class, "message": message})
        return EXIT_FAILED

    if args.dry_run_config:
        _print({
            "status": "valid",
            "settings_sha256": settings_sha256(settings),
            "auth_mode": settings["identity"]["auth_mode"],
            "scheduled_logon_type": settings["schedule"]["logon_type"],
            "run_time": settings["schedule"]["run_time"],
            "include_pos": settings["extract"]["include_pos"],
            "finance_delivery": settings["output"]["finance_delivery_root"] is not None,
            "sales_delivery": settings["output"]["sales_delivery_root"] is not None,
            "alert_enabled": settings["alert"]["webhook_enabled"],
            "queries_sha256": queries_sha256(),
        })
        return EXIT_OK

    result = run_once(settings, source=source, environ=environ, clock=clock, alert_transport=alert_transport,
                      credential_reader=credential_reader, builder_runner=builder_runner)
    _print({key: value for key, value in result.items() if not key.startswith("_")})
    return main_exit_code(result)


def main_exit_code(result):
    """0 only for a successful run whose Drive copies all went through (or are not configured).
    alert_status is deliberately not read: an alert outcome never changes the exit code."""
    if result["status"] != "success":
        return EXIT_FAILED
    if result["delivery_status"] not in (DELIVERY_HANDED, DELIVERY_NOT_CONFIGURED):
        return EXIT_FAILED
    return EXIT_OK


def _print(payload):
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


if __name__ == "__main__":
    sys.exit(main())
