"""Monthly consignment and stock issue units for the AC2 stock export (#197 row 13, #292 row 22, S1).

Used by scripts/autocount_stock_balance_hourly.py inside the nightly analysis build, only while
analysis.consignment.enabled is on (default off). Units only.

Files:

* consignment_<YYYY-MM>.json.gz   one per closed month, built once and never rewritten: units sold and
                                  units issued per vendor and item (kept apart), units of earlier
                                  months keyed late, and the "to fix" list of units with no clear vendor
* stock_issues_<YYYY-MM>.json.gz  one per closed month, built with it: issued units of every item per
                                  location and reason group
* consignment_mtd.json.gz         the running month, replaced nightly, not for invoicing
* consignment_reported/<YYYY-MM>.json  the private record of what each closed month reported (server
                                  only, never in Drive). It is what makes a month closed.
* consignment_status.json         the private record of which items were consignment, and since when, as
                                  the builds saw it (server only, never in Drive)

How units are counted (VM data check, 22 Dec 2026): sold = units out on the sales DocTypes minus
units back, the same rule as the sales file; issued = units out on stock issues (SI, header ISS) that
are not cancelled. Transfers and adjustments never count (adjustments out are shown apart). A Purchase
Consignment writes no stock row; it is only used to know an item's vendor.

Each unit is reported to a vendor once. A closed month's file never changes. Every build counts every
month since first_month again, and when an earlier month now has more or fewer units than were reported,
the difference goes into the new month as late units. Units without a clear vendor stay on the to-fix
list, month after month, until purchasing fixes AutoCount.

Units count only from the days an item was consignment. AutoCount keeps no history of that, and a
Purchase Consignment is often keyed after the first sale, so its date cannot tell: each build notes
which items it saw as consignment. Units an item sold before it was first seen as consignment were our
own stock: they go to no vendor and are listed once under own_stock. A change a daytime run is the first to
see counts from the next day, because that day's earlier sales came before it.

Privacy: no price, cost, amount, document number, creditor code, debtor or customer leaves SQL Server.
The issue description is free text that holds staff names, so it is only compared inside SQL Server
(LIKE ?) and only the reason group comes back. Vendor names are shown, as in the purchasing file.
"""

import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import autocount_stock_analysis as analysis  # noqa: E402 - shared settings, helpers and DocType ids.

MONTH_NAME = "consignment_%s.json.gz"
ISSUES_NAME = "stock_issues_%s.json.gz"
MTD_NAME = "consignment_mtd.json.gz"
RECORD_DIR = "consignment_reported"
STATUS_NAME = "consignment_status.json"
MONTH_SCHEMA = "xb.ac2.consignment_month"
ISSUES_SCHEMA = "xb.ac2.stock_issues_month"
RECORD_SCHEMA = "xb.ac2.consignment_reported"
STATUS_SCHEMA = "xb.ac2.consignment_status"
SCHEMA_VERSION = 1
RECORD_FILE_RE = re.compile(r"\A(\d{4}-\d{2})\.json\Z")

PUBLISHED = "published"
FAILED = "failed"
FAILURE_READ = "consignment_read_failed"
FAILURE_BUILD = "consignment_build_failed"
FAILURE_RECORD = "consignment_record_failed"
FAILURE_STATUS = "consignment_status_failed"
FAILURE_PUBLISH = "consignment_publish_failed"

# Why units are on the to-fix list.
NO_VENDOR = "no_vendor"
TWO_VENDORS = "two_vendors"
OTHER_GROUP = "other_group"
NOT_CONSIGNMENT = "not_consignment"
REASON_NO_TEXT, REASON_OTHER = -1, -2

# A build that starts from this hour on may see a change made that same day, after sales of that day.
DAYTIME_FROM_HOUR = 6

UNIT_FIELDS = ("sold", "returned", "issued", "late_sold", "late_issued", "adjusted_out", "qty")
ITEM_FIELDS = ("code", "description", "desc2", "brand", "model", "group")
ZERO = Decimal(0)


class RecordError(ValueError):
    """A private record is missing, damaged or out of order. Never repaired by a new count."""

    failure_class = FAILURE_RECORD


class StatusError(RecordError):
    """The item status file is not the one the closed months were built with. Only a restore helps."""

    failure_class = FAILURE_STATUS


# ---------------------------------------------------------------------------------------------
# Months ("YYYY-MM" text, which sorts in date order)
# ---------------------------------------------------------------------------------------------


def month_of(day):
    return day.strftime("%Y-%m")


def add_months(month, count):
    index = int(month[:4]) * 12 + int(month[5:]) - 1 + count
    return "%04d-%02d" % (index // 12, index % 12 + 1)


def first_day(month):
    return date(int(month[:4]), int(month[5:]), 1)


# ---------------------------------------------------------------------------------------------
# SQL: SELECT only, fixed text, every value a parameter
# ---------------------------------------------------------------------------------------------

# One row per item and creditor. The creditor code is grouped on but never selected. The label is the
# largest name the creditor carries, as in the purchasing file, so one renamed creditor stays one
# vendor; two creditors with the same name are one vendor.
VENDORS_QUERY = (
    "SELECT s.ItemCode, s.VendorName\n"
    "FROM (\n"
    "    SELECT l.ItemCode, h.CreditorCode, vn.VendorName\n"
    "    FROM dbo.PurchaseConsignmentDTL AS l\n"
    "    JOIN dbo.PurchaseConsignment AS h ON h.DocKey = l.DocKey\n"
    "    LEFT JOIN (\n"
    "        SELECT n.CreditorCode, MAX(n.CreditorName) AS VendorName\n"
    "        FROM dbo.PurchaseConsignment AS n\n"
    "        GROUP BY n.CreditorCode\n"
    "    ) AS vn ON vn.CreditorCode = h.CreditorCode\n"
    "    WHERE l.ItemCode IS NOT NULL AND COALESCE(h.Cancelled, N'F') <> N'T'\n"
    ") AS s\n"
    "GROUP BY s.ItemCode, s.CreditorCode, s.VendorName"
)

_ISSUE_HEADER = "    LEFT JOIN dbo.ISS AS h ON d.DocType = N'%s' AND h.DocKey = d.DocKey\n" % analysis.ISSUE_DOC_TYPE
_LIVE_IN_WINDOW = "COALESCE(h.Cancelled, N'F') <> N'T' AND d.DocDate >= ? AND d.DocDate < ?\n"


def unit_doc_types(cfg):
    d = cfg["doc_types"]
    return list(d["sales"]) + list(d["returns"]) + [analysis.ISSUE_DOC_TYPE, analysis.ADJUST_DOC_TYPE]


def units_query(cfg):
    """Ledger units per item, day and DocType."""
    markers = ", ".join("?" for _ in unit_doc_types(cfg))
    return (
        "SELECT s.ItemCode, s.DocDay, s.DocType,\n"
        "    SUM(s.Qty) AS Qty,\n"
        "    SUM(CASE WHEN s.Qty > 0 THEN s.Qty ELSE 0 END) AS QtyIn,\n"
        "    SUM(CASE WHEN s.Qty < 0 THEN 0 - s.Qty ELSE 0 END) AS QtyOut\n"
        "FROM (\n"
        "    SELECT d.ItemCode, CAST(d.DocDate AS date) AS DocDay, d.DocType, d.Qty\n"
        "    FROM dbo.StockDTL AS d\n"
        + _ISSUE_HEADER +
        "    WHERE d.DocType IN (" + markers + ") AND " + _LIVE_IN_WINDOW +
        ") AS s\n"
        "GROUP BY s.ItemCode, s.DocDay, s.DocType"
    )


def _issue_source(cfg):
    """Stock issue ledger rows with the reason group decided inside SQL Server."""
    whens = []
    for index, reason in enumerate(cfg["consignment"]["issue_reasons"]):
        for _marker in reason["markers"]:
            whens.append("WHEN UPPER(h.Description) LIKE ? ESCAPE N'%s' THEN %d" % (analysis.LIKE_ESCAPE, index))
    return (
        "FROM (\n"
        "    SELECT d.ItemCode, d.Location, CAST(d.DocDate AS date) AS DocDay, d.DocKey, d.Qty,\n"
        "        CASE WHEN h.Description IS NULL OR LTRIM(RTRIM(h.Description)) = N'' THEN %d\n"
        "            %s ELSE %d END AS Reason\n"
        "    FROM dbo.StockDTL AS d\n"
        "%s"
        "    WHERE d.DocType = N'%s' AND %s"
        ") AS s\n"
        % (REASON_NO_TEXT, " ".join(whens), REASON_OTHER, _ISSUE_HEADER, analysis.ISSUE_DOC_TYPE, _LIVE_IN_WINDOW)
    )


def issue_lines_query(cfg):
    return (
        "SELECT s.ItemCode, s.Location, s.DocDay, s.Reason,\n"
        "    0 - SUM(s.Qty) AS Units,\n"
        "    COUNT(DISTINCT s.DocKey) AS Docs\n"
        + _issue_source(cfg) +
        "GROUP BY s.ItemCode, s.Location, s.DocDay, s.Reason"
    )


def issue_docs_query(cfg):
    """Documents per reason. A document has one day and one reason, so these add up to the month."""
    return (
        "SELECT s.DocDay, s.Reason, COUNT(DISTINCT s.DocKey) AS Docs\n"
        + _issue_source(cfg) +
        "GROUP BY s.DocDay, s.Reason"
    )


def query_texts(cfg):
    """{name: sql} of the four reads in reading order. Their hashes go into the run manifest."""
    return {"vendors": VENDORS_QUERY, "units": units_query(cfg), "issue_lines": issue_lines_query(cfg),
            "issue_docs": issue_docs_query(cfg)}


def queries(cfg, units_start, issues_start, last_day):
    """[(name, sql, params)] of the night's reads: rows dated from each start to last_day, both included."""
    end = last_day + timedelta(days=1)
    issues_window = [issues_start, end]
    markers = ["%" + analysis.like_literal(m) + "%" for r in cfg["consignment"]["issue_reasons"] for m in r["markers"]]
    params = {"vendors": [], "units": unit_doc_types(cfg) + [units_start, end],
              "issue_lines": markers + issues_window, "issue_docs": markers + issues_window}
    return [(name, sql, params[name]) for name, sql in query_texts(cfg).items()]


# ---------------------------------------------------------------------------------------------
# Pure counting
# ---------------------------------------------------------------------------------------------


class Scope:
    """Which items are consignment, and whose. Built from the item master and the PC lines."""

    def __init__(self, cfg, items, vendor_rows):
        self._items = items
        self._codes = {code.upper(): code for code in items}
        self._groups = set(cfg["consignment"]["groups"])
        self._excluded = analysis.excluded_codes(cfg)
        self._names = {}
        for r in vendor_rows:
            self._names.setdefault(self.code(r["ItemCode"]), set()).add(analysis.clean(r["VendorName"]))
        self.vendors = sorted({n for names in self._names.values() for n in names if n})

    def code(self, raw):
        """The item master's spelling of a code (SQL Server matches codes without regard to case)."""
        text = analysis.clean(raw)
        return self._codes.get(text.upper(), text)

    def is_excluded(self, code):
        return code.upper() in self._excluded

    def item(self, code):
        return self._items.get(code, {})

    def in_group(self, code):
        return analysis.group_of(self.item(code)) in self._groups

    def is_consignment(self, code):
        return self.in_group(code) or code in self._names

    def codes(self):
        """Every item AutoCount knows now: the item master and the Purchase Consignment lines."""
        return set(self._items) | set(self._names)

    def pc_vendors(self, code):
        return sorted(n for n in self._names.get(code, ()) if n)

    def problem(self, code):
        """Why the item's units cannot go to a vendor, or None when they can."""
        names = self._names.get(code, set())
        if not self.is_consignment(code):
            return NOT_CONSIGNMENT
        if len(names) > 1:
            return TWO_VENDORS
        if not self.pc_vendors(code):
            return NO_VENDOR
        return None if self.in_group(code) else OTHER_GROUP

    def vendor(self, code):
        return None if self.problem(code) else self.pc_vendors(code)[0]

    def details(self, code):
        item = self.item(code)
        return [code, analysis.clean(item.get("ItemDescription")), analysis.clean(item.get("Desc2")),
                analysis.clean(item.get("ItemBrand")), analysis.clean(item.get("ItemClass")), analysis.group_of(item)]


class ItemStatus:
    """Which days each item was consignment, as the builds saw it.

    A change counts from the day of the first build that sees it, or from the day after when that build runs
    in the daytime: units dated earlier are not certain, so they never go to a vendor. An item seen for the
    first time is taken as always having been what it is.
    """

    def __init__(self, start=None, now=None, changes=None):
        self.start = start            # day of the first build that looked, as text
        self._now = now or {}         # {item: True while consignment}
        self._changes = changes or {}  # {item: [[day, True or False], ...]}, oldest first, each one a switch

    @classmethod
    def first(cls, told):
        """Nothing noted yet. Items a vendor was told about were consignment then."""
        return cls(now=dict.fromkeys(told, True))

    def observe(self, scope, seen_at):
        """Note what every item is at this local time."""
        today = seen_at.date()
        self.start = self.start or today.isoformat()
        day = (today + timedelta(days=1) if seen_at.hour >= DAYTIME_FROM_HOUR else today).isoformat()
        for code in scope.codes() | {c for c, on in self._now.items() if on}:
            on = scope.is_consignment(code)
            if self._now.get(code, on) != on:
                changes = self._changes.setdefault(code, [])
                if changes and changes[-1][0] == day:
                    changes.pop()  # Switched back before it counted for a day.
                else:
                    changes.append([day, on])
                if not changes:
                    del self._changes[code]
            self._now[code] = on

    def was_consignment(self, code, day):
        on = self._now.get(code, False)
        for since, value in reversed(self._changes.get(code, ())):
            if day.isoformat() >= since:
                return value
            on = not value
        return on

    def body(self):
        return {"schema": STATUS_SCHEMA, "schema_version": SCHEMA_VERSION, "item_status_from": self.start,
                "consignment": sorted(c for c, on in self._now.items() if on),
                "own": sorted(c for c, on in self._now.items() if not on), "changes": self._changes}

    @classmethod
    def from_body(cls, raw):
        """Raises ValueError, KeyError, TypeError or AttributeError on a damaged file."""
        if raw["schema"] != STATUS_SCHEMA:
            raise ValueError("not the item status file")
        now = dict.fromkeys(raw["own"], False)
        now.update(dict.fromkeys(raw["consignment"], True))
        changes = {code: [[date.fromisoformat(day).isoformat(), bool(on)] for day, on in v]
                   for code, v in raw["changes"].items()}
        return cls(date.fromisoformat(raw["item_status_from"]).isoformat(), now, changes)


def count_units(rows, cfg, scope, last_day, status):
    """(units, own), each {month: {item: {sold, returned, issued, adjusted_out}}} from the units read.

    units: dated on days the item was consignment. own: dated on days it was our own stock, for items that
    are consignment now.
    """
    counted, own = {}, {}
    for r in rows:
        code, day = scope.code(r["ItemCode"]), analysis.as_day(r["DocDay"])
        if scope.is_excluded(code) or day > last_day:
            continue
        if status.was_consignment(code, day):
            out = counted
        elif scope.is_consignment(code):
            out = own
        else:
            continue
        units = out.setdefault(month_of(day), {}).setdefault(
            code, {"sold": ZERO, "returned": ZERO, "issued": ZERO, "adjusted_out": ZERO})
        doc_type = analysis.clean(r["DocType"])
        if doc_type == analysis.ISSUE_DOC_TYPE:
            units["issued"] -= analysis.to_dec(r["Qty"])
        elif doc_type == analysis.ADJUST_DOC_TYPE:
            units["adjusted_out"] += analysis.to_dec(r["QtyOut"])
        else:
            units["sold"] -= analysis.to_dec(r["Qty"])
            units["returned"] += analysis.to_dec(r["QtyIn"])
    return counted, own


def empty_record():
    """counted, reported and own_stock: {month: {item: (sold, issued)}}; vendors: {item: vendor last reported to}.

    counted is what the ledger said at the close, of every item on its consignment days. For an item that left
    with no vendor told it is what the files have listed so far, so only units found later are listed again.
    reported keeps an item at 0 when all the units a vendor was told have cancelled out: it was still told.
    left_items_counted: False in a record of the code before that (see with_left_items).
    """
    return {"counted": {}, "reported": {}, "own_stock": {}, "vendors": {}, "left_items_counted": True}


def with_left_items(prior, units, status):
    """`prior` with every item in counted, for a record of the code that kept only consignment and told items.

    That record does not say what was listed for an item that had left before the close, so its units of today
    are taken as listed: nothing comes up twice. Remove this, and left_items_counted, once the newest closed
    month was closed by this code or later (normally from February 2027).
    """
    if prior["left_items_counted"]:
        return prior
    closed_on = date.fromisoformat(prior["built_from_close_day"]) + timedelta(days=1)
    counted = {m: dict(v) for m, v in prior["counted"].items()}
    for m, items in units.items():
        for code, u in items.items():
            if m <= prior["month"] and not status.was_consignment(code, closed_on):
                counted.setdefault(m, {}).setdefault(code, (u["sold"], u["issued"]))
    return dict(prior, counted=counted, left_items_counted=True)


def months_to_count(cfg, month):
    """first_month to `month`. Every one is counted again each time: a change to a month of any age
    must reach the vendor or the to-fix list, never be missed."""
    months = [cfg["consignment"]["first_month"]]
    while months[-1] < month:
        months.append(add_months(months[-1], 1))
    return months


def build_month(cfg, month, units, own, scope, prior, header, closed):
    """(payload, record) of one month. Pure; `prior` is the record of the month before.

    counted holds what the ledger says each month sold and issued today. reported holds what vendors
    were already told. The difference in an earlier month is late now: to the vendor, or to the to-fix
    list while the item has no clear vendor, so it stays listed until it is fixed and is never reported
    twice. An item that is no longer consignment has its units of this month listed, up to the day it
    changed. Its earlier months count in full only if a vendor was told about it. With no vendor told, only
    units that no file has listed yet come up, once: the rest leaves the list, and nothing is taken back.
    own_stock holds the own-stock units already listed, so each shows once.
    """
    told_items = {code for v in prior["reported"].values() for code in v}
    months = months_to_count(cfg, month)
    counted = {m: {code: (u["sold"], u["issued"]) for code, u in units.get(m, {}).items()} for m in months}
    reported = {m: dict(v) for m, v in prior["reported"].items()}
    known = {m: dict(v) for m, v in reported.items()}  # What the difference is taken from.
    for m in months[:-1]:
        for code in set(counted[m]) | set(prior["counted"].get(m, ())):
            if scope.is_consignment(code) or code in told_items:
                continue
            was = prior["counted"].get(m, {}).get(code, (ZERO, ZERO))
            known.setdefault(m, {})[code] = was
            if sum(counted[m].get(code, (ZERO, ZERO))) <= sum(was):
                counted[m][code] = was

    def differences(now, before):
        """[(item, month, sold, issued)] where two {month: {item: (sold, issued)}} differ."""
        found = []
        for m in sorted(set(now) | set(before)):
            for code in sorted(set(now.get(m, ())) | set(before.get(m, ()))):
                new, old = now.get(m, {}).get(code, (ZERO, ZERO)), before.get(m, {}).get(code, (ZERO, ZERO))
                if new != old:
                    found.append((code, m, new[0] - old[0], new[1] - old[1]))
        return found

    # Units of an item that is not consignment now stay as they were listed.
    listed = {m: dict(v) for m, v in prior["own_stock"].items()}
    for m in months:
        kept = {code: v for code, v in listed.get(m, {}).items() if not scope.is_consignment(code)}
        listed[m] = dict(kept, **{code: (u["sold"], u["issued"]) for code, u in own.get(m, {}).items()})
    own_rows = differences(listed, prior["own_stock"])

    acc = {}

    def entry(code):
        return acc.setdefault(code, dict.fromkeys(UNIT_FIELDS, ZERO))

    for code, u in units.get(month, {}).items():
        entry(code).update(u)
    late = [d for d in differences(counted, known) if d[1] != month]
    for code, _m, sold, issued in late:
        entry(code)["late_sold"] += sold
        entry(code)["late_issued"] += issued
    last_vendor = dict(prior["vendors"])
    for m in set(counted) | set(reported):
        for code in set(counted.get(m, ())) | set(reported.get(m, ())):
            if scope.vendor(code) is not None:
                told = counted.get(m, {}).get(code, (ZERO, ZERO))
                if any(told) or code in reported.get(m, ()):  # Net nothing from the start: never told.
                    reported.setdefault(m, {})[code] = told
                if any(told):  # Also when the months cancel out and the item has no row of its own.
                    last_vendor.setdefault(code, scope.vendor(code))

    rows, to_fix, changed = [], [], []
    for code, u in sorted(acc.items()):
        u["qty"] = u["sold"] + u["issued"] + u["late_sold"] + u["late_issued"]
        vendor = scope.vendor(code)
        if vendor is None:
            # Items whose only movement is a stock adjustment are not listed: nothing is owed for them.
            if any(u[k] for k in UNIT_FIELDS if k != "adjusted_out"):
                to_fix.append((code, u))
        elif any(u.values()):
            rows.append((vendor, code, u))
            told_before = last_vendor.get(code)
            if told_before not in (None, vendor):
                already = sum((sum(v[code]) for v in prior["reported"].values() if code in v), ZERO)
                changed.append([code, told_before, vendor, analysis.num(already)])
            last_vendor[code] = vendor
    rows.sort(key=lambda r: r[:2])

    # A late item with no row of its own moved between two closed months: nothing more is owed, but it shows.
    codes = sorted({r[1] for r in rows} | {f[0] for f in to_fix} | {c[0] for c in late + own_rows})
    item_pos = {c: n for n, c in enumerate(codes)}
    vendor_pos = {v: n for n, v in enumerate(scope.vendors)}

    def unit_values(u):
        return [analysis.num(u[k]) for k in UNIT_FIELDS]

    def vendor_index(code):
        return None if scope.vendor(code) is None else vendor_pos[scope.vendor(code)]

    def reported_vendor(code):
        """By name: a vendor with no Purchase Consignment left is not in vendors."""
        return prior["vendors"].get(code) if code in told_items else None

    counts = {"rows": len(rows), "vendors_with_units": len({r[0] for r in rows}), "to_fix_items": len(to_fix),
              "to_fix_units": analysis.num(sum((u["qty"] for _c, u in to_fix), ZERO)),
              "own_stock_units": analysis.num(sum((s + i for _c, _m, s, i in own_rows), ZERO))}
    counts.update({k: analysis.num(sum((r[2][k] for r in rows), ZERO)) for k in UNIT_FIELDS})
    payload = dict(header)
    payload.update({
        "schema": MONTH_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "month": month,
        "month_closed": closed,
        "first_month": cfg["consignment"]["first_month"],
        "rules": {
            "use": "closed month, never rewritten" if closed else "month to date, not for invoicing",
            "sold": "units out on sales documents, returns already taken off; can be negative",
            "returned": "units back, for information; already taken off sold",
            "issued": "units out on stock issues that are not cancelled",
            "late": "units of an earlier month found after that month was reported",
            "adjusted_out": "units out on stock adjustments, for information; not in qty",
            "qty": "sold + issued + late_sold + late_issued",
            "vendor": "the one creditor on the item's Purchase Consignments; vendors lists every such creditor",
            "to_fix": "units with no clear vendor, in no vendor's rows; earlier months stay listed until fixed",
            "reported_vendor": "on to_fix: the vendor the item's units were last reported to, or null when none was",
            "own_stock": "units dated before the item was first seen as consignment; told to no vendor, listed once",
            "item_status_from": "the first day a build noted which items are consignment; a change before it is not known",
        },
        "vendors": scope.vendors,
        "item_fields": list(ITEM_FIELDS),
        "items": [scope.details(c) for c in codes],
        "fields": ["vendor", "item"] + list(UNIT_FIELDS),
        "rows": [[vendor_pos[v], item_pos[c]] + unit_values(u) for v, c, u in rows],
        "to_fix_fields": ["item", "reason", "pc_vendors", "reported_vendor"] + list(UNIT_FIELDS),
        "to_fix": [[item_pos[c], scope.problem(c), [vendor_pos[v] for v in scope.pc_vendors(c)], reported_vendor(c)]
                   + unit_values(u) for c, u in to_fix],
        "late_fields": ["item", "vendor", "month", "sold", "issued"],
        "late": [[item_pos[c], vendor_index(c), m, analysis.num(s), analysis.num(i)] for c, m, s, i in late],
        "own_stock_fields": ["item", "vendor", "month", "sold", "issued"],
        "own_stock": [[item_pos[c], vendor_index(c), m, analysis.num(s), analysis.num(i)] for c, m, s, i in own_rows],
        "vendor_changed_fields": ["item", "reported_vendor", "vendor", "units"],
        "vendor_changed": [[item_pos[c]] + rest for c, *rest in changed],
        "counts": counts,
    })
    return payload, {"counted": counted, "reported": reported, "own_stock": listed, "vendors": last_vendor,
                     "left_items_counted": True}


def build_issues(cfg, month, line_rows, doc_rows, scope, header):
    """The stock issue payload of one month: every item, not only consignment. Pure."""
    labels = [r["label"] for r in cfg["consignment"]["issue_reasons"]] + [analysis.ISSUE_OTHER, analysis.ISSUE_NO_TEXT]

    def reason(value):
        return len(labels) + int(value) if int(value) < 0 else int(value)

    # REASON_OTHER (-2) and REASON_NO_TEXT (-1) index the two built-in labels from the end.
    lines = {}
    excluded = 0
    for r in line_rows:
        if month_of(analysis.as_day(r["DocDay"])) != month:
            continue
        code = scope.code(r["ItemCode"])
        excluded += scope.is_excluded(code)
        line = lines.setdefault((code, analysis.clean(r["Location"]), reason(r["Reason"])), [0, ZERO])
        line[0] += int(r["Docs"])
        line[1] += analysis.to_dec(r["Units"])
    docs = {}
    for r in doc_rows:
        if month_of(analysis.as_day(r["DocDay"])) == month:
            docs[reason(r["Reason"])] = docs.get(reason(r["Reason"]), 0) + int(r["Docs"])
    codes = sorted({k[0] for k in lines})
    locations = sorted({k[1] for k in lines})
    item_pos = {c: n for n, c in enumerate(codes)}
    loc_pos = {c: n for n, c in enumerate(locations)}
    payload = dict(header)
    payload.update({
        "schema": ISSUES_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "month": month,
        "month_closed": True,
        "rules": {
            "units": "units out on stock issues that are not cancelled",
            "reason": "a group found from words in the issue's description; the text itself is never written",
            "docs": "documents with that item, location and reason; add up reason_docs for the month's documents",
            "late": "an issue keyed, changed or cancelled after its month was closed is not in any stock issue file",
        },
        "item_fields": list(ITEM_FIELDS) + ["vendor", "consignment"],
        "items": [scope.details(c) + [scope.vendor(c), scope.is_consignment(c)] for c in codes],
        "locations": locations,
        "reasons": labels,
        "fields": ["item", "location", "reason", "docs", "units"],
        "rows": [[item_pos[c], loc_pos[loc], r, n, analysis.num(u)] for (c, loc, r), (n, u) in sorted(lines.items())],
        "reason_docs_fields": ["reason", "docs"],
        "reason_docs": [[r, n] for r, n in sorted(docs.items())],
        "counts": {"rows": len(lines), "items": len(codes), "documents": sum(docs.values()),
                   "units": analysis.num(sum((u for _n, u in lines.values()), ZERO)),
                   "placeholder_item_rows": excluded},
    })
    return payload


# ---------------------------------------------------------------------------------------------
# Closed months and the item status on disk
# ---------------------------------------------------------------------------------------------


class ClosedMonthStore:
    """Owns the closed months' files and the private record that says a month is closed.

    Order of a close: both files in the archive, then the record, then Drive. Without the record the
    month is not closed and the next run builds it again; with it the files are fixed, and a missing
    or damaged copy is only ever replaced by the same bytes from the other folder.

    It also keeps the item status, in the archive only.
    """

    def __init__(self, archive_root, delivery_root, first_month, publish, replace, tag):
        self._archive = Path(archive_root)
        self._roots = [self._archive] + ([Path(delivery_root)] if delivery_root else [])
        self._first_month = first_month
        self._publish = publish
        self._replace = replace
        self._tag = tag

    def _record_path(self, month):
        return self._archive / RECORD_DIR / (month + ".json")

    def closed_months(self):
        """The closed months, oldest first. Raises RecordError when one is missing in between."""
        folder = self._archive / RECORD_DIR
        names = [p.name for p in folder.iterdir()] if folder.is_dir() else []
        months = sorted(m.group(1) for m in map(RECORD_FILE_RE.match, names) if m)
        if months != [add_months(self._first_month, n) for n in range(len(months))]:
            raise RecordError("the closed months do not follow on from first_month")
        return months

    def _load(self, month):
        try:
            raw = json.loads(self._record_path(month).read_text(encoding="utf-8"))
            if raw["schema"] != RECORD_SCHEMA or raw["month"] != month or not raw["files"]:
                raise ValueError("not this month's record")
            for f in raw["files"]:
                if f["name"] not in (MONTH_NAME % month, ISSUES_NAME % month):
                    raise ValueError("unknown file name")
                f["sha256"], f["bytes"], f["counts"]  # noqa: B018 - a missing key is a damaged record.
            raw.setdefault("own_stock", {})  # A record written before the item status existed has none.
            for part in ("counted", "reported", "own_stock"):
                raw[part] = {m: {code: (Decimal(s), Decimal(i)) for code, (s, i) in v.items()}
                             for m, v in raw[part].items()}
            raw["vendors"] = dict(raw["vendors"])
            raw.setdefault("left_items_counted", False)
            return raw
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
            raise RecordError("a closed month's record cannot be read") from exc

    def record(self, months):
        """The record to build the next month on: the last closed month's, else an empty one."""
        return self._load(months[-1]) if months else empty_record()

    def status(self, prior):
        """The item status to go on from. `prior` is the last closed month's record, or an empty one.

        Raises StatusError when the file is not the one that month was built with: a run that stopped after
        a loss can have started a new file, which no longer knows what was own stock before.
        """
        path = self._archive / STATUS_NAME
        noted_from = prior.get("item_status_from")
        if not path.exists():
            if noted_from:
                raise StatusError("consignment_status.json is missing: restore it from the backup")
            return ItemStatus.first({code for v in prior["reported"].values() for code in v})
        try:
            status = ItemStatus.from_body(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise StatusError("consignment_status.json cannot be read: restore it from the backup") from exc
        if noted_from and status.start != noted_from:
            raise StatusError("consignment_status.json was started again after a loss: restore it from the backup")
        return status

    def keep_status(self, status):
        """Write the item status when it changed. Raises OSError when it cannot."""
        path = self._archive / STATUS_NAME
        data = (json.dumps(status.body(), sort_keys=True) + "\n").encode("utf-8")
        if not path.exists() or path.read_bytes() != data:
            self._replace(path, data, self._tag)

    def files(self, months):
        """The manifest entries of every closed month's files, oldest month first."""
        return [f for month in months for f in self._load(month)["files"]]

    def close(self, month, entries, files, record, header):
        """Keep one month's files in the archive, then its record. Nothing goes to Drive here."""
        for root in self._roots[1:]:
            if any((root / name).exists() for name, _data in entries):
                # Drive only ever gets a month after its record, so the record was lost.
                raise RecordError("a published month has no record")

        def text(part, zeros=False):
            # An item with no units in a month is left out, but not from reported: there 0 means it was told.
            return {m: {code: [str(s), str(i)] for code, (s, i) in sorted(v.items()) if zeros or s or i}
                    for m, v in sorted(part.items())}

        body = dict(header, schema=RECORD_SCHEMA, schema_version=SCHEMA_VERSION, month=month, files=files,
                    counted=text(record["counted"]), reported=text(record["reported"], zeros=True),
                    own_stock=text(record["own_stock"]), vendors=record["vendors"],
                    left_items_counted=record["left_items_counted"])
        self._publish([(self._archive / name, data) for name, data in entries], self._tag)
        path = self._record_path(month)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._replace(path, (json.dumps(body, sort_keys=True, indent=1) + "\n").encode("utf-8"), self._tag)

    def deliver(self, files):
        """Every folder holds every closed file with its recorded hash. Raises OSError when it cannot."""
        for f in files:
            bad, good = [], None
            for root in self._roots:
                path = root / f["name"]
                data = path.read_bytes() if path.exists() else b""
                if hashlib.sha256(data).hexdigest() == f["sha256"]:
                    good = data
                else:
                    bad.append(path)
            if bad and good is None:
                raise OSError("no good copy of a closed month's file is left")
            if bad:
                self._publish([(path, good) for path in bad], self._tag)


# ---------------------------------------------------------------------------------------------
# One night
# ---------------------------------------------------------------------------------------------


class NightResult:
    """What one night gives the analysis set: files to publish with it, manifest entries, status block."""

    def __init__(self, block, entries, files):
        self.block = block
        self.entries = entries
        self.files = files


class ConsignmentRun:
    """One night's consignment build: plan, read on the exporter's session, build, close, deliver.

    Nothing here raises into the exporter: a failure is a class in the result, the buying files go
    on, and the next hourly run tries again.
    """

    def __init__(self, cfg, store, last_day, encode):
        self._cfg = cfg
        self._store = store
        self._last_day = last_day
        self._encode = encode
        self._reads = {}
        self.failure_class = None
        first = cfg["consignment"]["first_month"]
        self._running = month_of(last_day + timedelta(days=1))
        self._closed = []
        try:
            self._closed = store.closed_months()
            self._prior = store.record(self._closed)
            self._status = store.status(self._prior)
        except RecordError as exc:
            self._fail(exc.failure_class)
        except OSError:
            self._fail(FAILURE_RECORD)
        self._due = []
        month = add_months(self._closed[-1], 1) if self._closed else first
        while month < self._running:
            self._due.append(month)
            month = add_months(month, 1)
        self._active = self._running >= first

    def _fail(self, failure_class):
        self.failure_class = self.failure_class or failure_class

    def read(self, session):
        """The four SELECTs: units since first_month, stock issues since the first month to build."""
        if self.failure_class or not self._active:
            return
        month = (self._due + [self._running])[0]
        units_start = first_day(self._cfg["consignment"]["first_month"])
        try:
            for name, sql, params in queries(self._cfg, units_start, first_day(month), self._last_day):
                self._reads[name] = session.read_consignment(sql, params)
        except Exception:  # noqa: BLE001 - lock, SQL or column failure: consignment only.
            self._fail(FAILURE_READ)

    def _payload_file(self, name, payload, schema):
        data = self._encode(payload)
        return (name, data), {"name": name, "schema": schema, "schema_version": SCHEMA_VERSION,
                              "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "counts": payload["counts"]}

    def _build(self, items, header):
        """Close every due month, then build the running month's file."""
        cfg, reads = self._cfg, self._reads
        scope = Scope(cfg, items, reads["vendors"])
        # Kept before anything is counted: a later build must still know the day a change was first seen.
        self._status.observe(scope, datetime.fromisoformat(header["as_of_local"]))
        self._store.keep_status(self._status)
        since = {"item_status_from": self._status.start}
        units, own = count_units(reads["units"], cfg, scope, self._last_day, self._status)
        self._prior = with_left_items(self._prior, units, self._status)
        for month in self._due:
            head = dict(header, through_day=(first_day(add_months(month, 1)) - timedelta(days=1)).isoformat())
            payload, record = build_month(cfg, month, units, own, scope, self._prior, dict(head, **since), True)
            issues = build_issues(cfg, month, reads["issue_lines"], reads["issue_docs"], scope, head)
            made = [self._payload_file(MONTH_NAME % month, payload, MONTH_SCHEMA),
                    self._payload_file(ISSUES_NAME % month, issues, ISSUES_SCHEMA)]
            self._store.close(month, [m[0] for m in made], [m[1] for m in made], record, dict(header, **since))
            self._closed.append(month)
            self._prior = record
        head = dict(header, through_day=self._last_day.isoformat(), **since)
        payload, _record = build_month(cfg, self._running, units, own, scope, self._prior, head, False)
        return self._payload_file(MTD_NAME, payload, MONTH_SCHEMA)

    def finish(self, items, header, built_at):
        """Build and close what is due, put every closed month in place, and report. Never raises."""
        running = None
        if self.failure_class is None and self._active:
            try:
                running = self._build(items, dict(header, built_at=built_at))
            except RecordError:
                self._fail(FAILURE_RECORD)
            except OSError:
                self._fail(FAILURE_PUBLISH)
            except Exception:  # noqa: BLE001 - a builder bug must not stop the buying files.
                self._fail(FAILURE_BUILD)
        files = []
        if self.failure_class not in (FAILURE_RECORD, FAILURE_STATUS):
            try:
                closed_files = self._store.files(self._closed)
                self._store.deliver(closed_files)
                files = closed_files
            except RecordError:
                self._fail(FAILURE_RECORD)
            except OSError:
                self._fail(FAILURE_PUBLISH)
        block = {"status": FAILED if self.failure_class else PUBLISHED, "failure_class": self.failure_class,
                 "first_month": self._cfg["consignment"]["first_month"],
                 "closed_months": self._closed if files else [], "month_to_date": None}
        if running is None or self.failure_class:
            return NightResult(block, [], files)
        block["month_to_date"] = self._running
        return NightResult(block, [running[0]], files + [running[1]])
