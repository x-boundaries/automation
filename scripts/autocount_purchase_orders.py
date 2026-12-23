"""Purchase orders still to arrive, for the hourly AC2 stock export (#292 row 20, delivery tracker).

Used by scripts/autocount_stock_balance_hourly.py after the hourly files are published, only while
purchase_orders.enabled is on (default off). Units only. Pure: fixed query texts and a builder; the
connection, the identity check and the file writes stay in the exporter.

File: purchase_orders_open.json.gz, latest only, replaced every hour. The delivery tracker page reads it
(docs/delivery_tracker.md). Its manifest, purchase_orders_manifest.json, is written last.

How orders and receipts are counted (VM data check, 23 Dec 2026):

* an order is known by PO.DocKey. Its number can be edited after goods arrived, and can hold a line break,
  so the number is only shown (cleaned here), never compared;
* received units are PODTL.TransferedQty, AutoCount's own count. It covers goods receipts and purchase
  invoices made straight from an order;
* a receipt belongs to an order when dbo.DocTransfer links the two lines by key. GRDTL.FromDocNo is not
  used: it keeps an order's old number, so a renumbered order's receipt would look unlinked and its units
  would come off a second order as well;
* a receipt line with no such link is listed as unlinked. The page gives its units to the oldest open
  order of the same item and vendor;
* AutoCount has no usable "closed short" or status column, so none is read.

Privacy: the order key and number and the vendor name leave SQL Server. No price, cost, amount, tax, creditor
code, receipt number or invoice number does.
"""

import re
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import autocount_stock_analysis as analysis  # noqa: E402 - shared helpers, vendor names and item attributes.

FILE_NAME = "purchase_orders_open.json.gz"
FILE_SCHEMA = "xb.ac2.purchase_orders_open"
MANIFEST_NAME = "purchase_orders_manifest.json"
MANIFEST_SCHEMA = "xb.ac2.purchase_orders_manifest"
SCHEMA_VERSION = 1

FAILURE_READ = "po_read_failed"
FAILURE_BUILD = "po_build_failed"
FAILURE_PUBLISH = "po_publish_failed"

# recent_days: how long an order received in full stays in the file with its items.
DEFAULT_PURCHASE_ORDERS = {"enabled": False, "recent_days": 30}

ORDER_FIELDS = ("key", "no", "vendor", "day", "state")
ITEM_FIELDS = ("item", "description", "brand", "size", "size_order", "colour")
LINE_FIELDS = ("order", "item", "ordered", "received", "lines")
RECEIPT_FIELDS = ("order", "item", "kind", "day", "units")
UNLINKED_FIELDS = ("item", "vendor", "day", "units")

# Order states. open: units still to come. received: all received, the last within recent_days. closed: all
# received longer ago, or no lines (no item rows in the file). cancelled: PO.Cancelled is T (no item rows).
OPEN, RECEIVED, CLOSED, CANCELLED = "open", "received", "closed", "cancelled"

_LIVE = analysis._NOT_CANCELLED
_VENDORS = analysis._VENDOR_NAMES_SQL

# Every order, so the page can tell "received long ago" from "cancelled" and "removed". An order without
# lines gives one row with no item.
ORDER_ITEMS_QUERY = (
    "SELECT s.PoKey, s.PoNo, s.PoDay, s.VendorName, s.Cancelled, s.ItemCode,\n"
    "    SUM(s.Qty) AS Ordered,\n"
    "    SUM(s.Transferred) AS Received,\n"
    "    COUNT_BIG(*) AS PoLines\n"
    "FROM (\n"
    "    SELECT h.DocKey AS PoKey, h.DocNo AS PoNo, CAST(h.DocDate AS date) AS PoDay, vn.VendorName,\n"
    "        CASE WHEN " + _LIVE + " THEN 0 ELSE 1 END AS Cancelled,\n"
    "        l.ItemCode, COALESCE(l.Qty, 0) AS Qty, COALESCE(l.TransferedQty, 0) AS Transferred\n"
    "    FROM dbo.PO AS h\n"
    "    LEFT JOIN dbo.PODTL AS l ON l.DocKey = h.DocKey\n"
    + _VENDORS +
    ") AS s\n"
    "GROUP BY s.PoKey, s.PoNo, s.PoDay, s.VendorName, s.Cancelled, s.ItemCode"
)


def _linked_receipts(kind):
    return (
        "    SELECT l.DocKey AS PoKey, l.ItemCode, N'" + kind + "' AS DocKind, CAST(h.DocDate AS date) AS DocDay,\n"
        "        COALESCE(t.Qty, 0) AS Qty\n"
        "    FROM dbo.DocTransfer AS t\n"
        "    JOIN dbo.PODTL AS l ON l.DocKey = t.FromDocKey AND l.DtlKey = t.FromDocDtlKey\n"
        "    JOIN dbo." + kind + " AS h ON h.DocKey = t.ToDocKey\n"
        "    WHERE t.FromDocType = N'PO' AND t.ToDocType = N'" + kind + "'\n"
        "        AND l.ItemCode IS NOT NULL AND " + _LIVE + "\n"
    )


# Only for the dates and kinds shown on the page; the units received come from TransferedQty.
RECEIPTS_QUERY = (
    "SELECT s.PoKey, s.ItemCode, s.DocKind, s.DocDay, SUM(s.Qty) AS Units\n"
    "FROM (\n"
    + _linked_receipts("GR") + "    UNION ALL\n" + _linked_receipts("PI") +
    ") AS s\n"
    "GROUP BY s.PoKey, s.ItemCode, s.DocKind, s.DocDay"
)

UNLINKED_QUERY = (
    "SELECT s.ItemCode, s.VendorName, s.GrDay, SUM(s.Qty) AS Units, COUNT_BIG(*) AS GrLines\n"
    "FROM (\n"
    "    SELECT g.ItemCode, vn.VendorName, CAST(h.DocDate AS date) AS GrDay, COALESCE(g.Qty, 0) AS Qty\n"
    "    FROM dbo.GRDTL AS g\n"
    "    JOIN dbo.GR AS h ON h.DocKey = g.DocKey\n"
    + _VENDORS +
    "    WHERE g.ItemCode IS NOT NULL AND " + _LIVE + "\n"
    "        AND NOT EXISTS (\n"
    "            SELECT 1 FROM dbo.DocTransfer AS t\n"
    "            WHERE t.FromDocType = N'PO' AND t.ToDocType = N'GR'\n"
    "                AND t.ToDocKey = g.DocKey AND t.ToDocDtlKey = g.DtlKey)\n"
    ") AS s\n"
    "GROUP BY s.ItemCode, s.VendorName, s.GrDay"
)


def queries():
    """{name: sql} for the hourly read. Fixed text, no parameters."""
    return {"order_items": ORDER_ITEMS_QUERY, "receipts": RECEIPTS_QUERY, "unlinked": UNLINKED_QUERY}


def order_number(value):
    """The order number as shown: control characters (line breaks) taken out, ends trimmed."""
    return re.sub(r"[\x00-\x1f\x7f]+", "", analysis.clean(value)).strip() or "(no number)"


def build(rows, items, is_non_stock, excluded, attributes_of, today, recent_days, stale_after_minutes, header):
    """The file's payload from the three reads.

    items: item code -> item master row. is_non_stock(code), excluded (upper-case codes) and
    attributes_of(master row) are the same rules the nightly purchasing file uses.
    """
    left_out = set()

    def kept(code):
        return code.upper() not in excluded and not is_non_stock(code)

    receipts, last_day = {}, {}
    for r in rows["receipts"]:
        key, code, day = str(r["PoKey"]), analysis.clean(r["ItemCode"]), analysis.as_day(r["DocDay"])
        last_day[key] = max(day, last_day.get(key, day))
        if kept(code):
            at = (key, code, analysis.clean(r["DocKind"]), day)
            receipts[at] = receipts.get(at, Decimal(0)) + analysis.to_dec(r["Units"])

    heads, lines = {}, {}
    for r in rows["order_items"]:
        key = str(r["PoKey"])
        heads[key] = {
            "no": order_number(r["PoNo"]),
            "vendor": analysis.clean(r["VendorName"]) or analysis.NO_VENDOR_NAME,
            "day": analysis.as_day(r["PoDay"]),
            "cancelled": bool(r["Cancelled"]),
        }
        code = analysis.clean(r["ItemCode"])
        if not code or heads[key]["cancelled"]:
            continue
        if not kept(code):
            left_out.add((key, code))
            continue
        line = lines.setdefault(key, {}).setdefault(code, [Decimal(0), Decimal(0), 0])
        line[0] += analysis.to_dec(r["Ordered"])
        line[1] += analysis.to_dec(r["Received"])
        line[2] += int(r["PoLines"])

    cutoff = today - timedelta(days=recent_days)

    def state_of(key):
        if heads[key]["cancelled"]:
            return CANCELLED
        if any(ordered > received for ordered, received, _ in lines.get(key, {}).values()):
            return OPEN
        return RECEIVED if key in lines and key in last_day and last_day[key] >= cutoff else CLOSED

    states = {key: state_of(key) for key in heads}
    open_days = [heads[key]["day"] for key in heads if states[key] == OPEN]
    oldest_open = min(open_days) if open_days else None

    unlinked, unlinked_lines = {}, 0
    for r in rows["unlinked"]:
        code, day = analysis.clean(r["ItemCode"]), analysis.as_day(r["GrDay"])
        if oldest_open is None or day < oldest_open or not kept(code):
            continue
        at = (day, code, analysis.clean(r["VendorName"]) or analysis.NO_VENDOR_NAME)
        unlinked[at] = unlinked.get(at, Decimal(0)) + analysis.to_dec(r["Units"])
        unlinked_lines += int(r["GrLines"])

    vendors = sorted({h["vendor"] for h in heads.values()} | {vendor for _, _, vendor in unlinked})
    vendor_at = {name: i for i, name in enumerate(vendors)}
    order_rows = sorted(heads, key=lambda key: (heads[key]["day"], heads[key]["no"], key))
    line_rows = [
        (key, code, analysis.num(v[0]), analysis.num(v[1]), v[2])
        for key in order_rows if states[key] in (OPEN, RECEIVED) for code, v in sorted(lines.get(key, {}).items())
    ]
    shown = {(row[0], row[1]) for row in line_rows}
    receipt_rows = [(key, code, kind, day.isoformat(), analysis.num(units))
                    for (key, code, kind, day), units in sorted(receipts.items()) if (key, code) in shown]

    linked_units = {}
    for (key, code, _kind, _day), units in receipts.items():
        linked_units[key, code] = linked_units.get((key, code), Decimal(0)) + units
    gaps = sum(1 for key, code in shown if linked_units.get((key, code), Decimal(0)) != lines[key][code][1])

    def item_row(code):
        master = items.get(code) or {}
        attr = attributes_of(master)
        return (code, analysis.clean(master.get("ItemDescription")), analysis.purchasing_brand_of(master),
                attr["size"], attr["size_order"], attr["colour"])

    codes = sorted({code for _, code in shown} | {code for _, code, _ in unlinked})
    return dict(
        header,
        schema=FILE_SCHEMA,
        schema_version=SCHEMA_VERSION,
        stale_after_minutes=stale_after_minutes,
        recent_days=recent_days,
        quantity_rule=analysis.QUANTITY_RULE,
        vendors=vendors,
        orders_fields=ORDER_FIELDS,
        orders=[(key, heads[key]["no"], vendor_at[heads[key]["vendor"]], heads[key]["day"].isoformat(), states[key])
                for key in order_rows],
        items_fields=ITEM_FIELDS,
        items=[item_row(code) for code in codes],
        lines_fields=LINE_FIELDS,
        lines=line_rows,
        receipts_fields=RECEIPT_FIELDS,
        receipts=receipt_rows,
        unlinked_fields=UNLINKED_FIELDS,
        unlinked=[(code, vendor_at[vendor], day.isoformat(), analysis.num(units))
                  for (day, code, vendor), units in sorted(unlinked.items())],
        counts={
            "orders": len(heads),
            "open_orders": len(open_days),
            "order_items": len(line_rows),
            "ordered_units": analysis.num(sum((analysis.to_dec(r[2]) for r in line_rows), Decimal(0))),
            "received_units": analysis.num(sum((analysis.to_dec(r[3]) for r in line_rows), Decimal(0))),
            "open_units": analysis.num(sum((max(analysis.to_dec(r[2]) - analysis.to_dec(r[3]), Decimal(0))
                                            for r in line_rows), Decimal(0))),
            "unlinked_lines": unlinked_lines,
            "unlinked_units": analysis.num(sum(unlinked.values(), Decimal(0))),
            # Order items whose linked receipts do not add up to AutoCount's received count (dates may be missing).
            "receipt_gaps": gaps,
            "left_out_rows": len(left_out),
        },
    )


def manifest(header, written_at, status, failure_class, entry=None):
    """purchase_orders_manifest.json. A failed run lists no file: the older file in the folder is not this hour's."""
    return dict(header, schema=MANIFEST_SCHEMA, schema_version=SCHEMA_VERSION, written_at=written_at, status=status,
                failure_class=failure_class, files=[entry] if entry else [])
