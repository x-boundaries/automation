"""Per-party AR/AP tracker files, the weekly summary email and the AP due reminder for the AC2 AR/AP
aging export (#321).

Runs inside the hourly export (scripts/autocount_arap_aging.py), after the latest set is
published, and only from the run's own feed: no extra AutoCount read. Both parts are off by
default (settings ``tracker.enabled``, ``summary.enabled`` and ``reminder.enabled``), so a clone with
this code and the old settings sends nothing new.

Tracker (``tracker.enabled``):
- keeps one snapshot per week (the first successful run of each Monday-to-Sunday week) of every
  open party's outstanding and overdue amounts in ``arap_tracker_state.json`` (archive root only,
  the last ``WEEKS_KEPT`` weeks);
- writes ``ar_tracker_latest.csv`` and ``ap_tracker_latest.csv`` (one row per customer or
  supplier with anything open now or in the compared week: overdue, oldest overdue days, last
  payment, change since the latest earlier week) to the archive root and then to Drive.

Weekly summary (``summary.enabled``, needs the tracker): on ``summary.send_weekday`` from
``summary.send_hour`` (and on later days of the same week until it is sent), one POST of an
``xb.ac2.arap_weekly_summary.v1`` event to its own n8n webhook, which hands it to the XB Accounts
Notice Email (kind AR_OVERDUE_WEEKLY). The email lists customers overdue at least
``summary.ar_overdue_min_amount`` (marked "(new)" when they were not overdue in the compared week)
and, per invoice, the selected suppliers' invoices due (overdue, this week, next week).

Supplier scope (``ap_scope``): only the suppliers in ``ap_scope.creditors`` (a list of codes, or
``"all"`` for every creditor in each export, including ones added later) and their invoices dated
on or after ``ap_scope.from_doc_date`` are mentioned in the emails (AutoCount records no supplier
payments, so every older supplier invoice reads unpaid). The export, the feed and the tracker
files still carry everything.

AP due reminder (``reminder.enabled``, needs ``ap_scope.creditors``): every day from
``reminder.send_hour``, one POST of an ``xb.ac2.ap_due_reminder.v2`` event to its own n8n webhook
(kind AP_DUE). Its lines (and the same invoices as a table-first ``report``) list each selected
invoice that has reached ``lead_working_days`` working days before its due date (Singapore public
holidays from ``public_holidays`` excluded), or was keyed later than that; each invoice once, ever
(``arap_reminder_state.json``, archive root only). An unreadable reminder state sends nothing.
``keyed`` lists every selected open invoice.

The emails carry customer and supplier codes, names and amounts, which is why each part stays off
until the owner switches it on (runbook "Weekly summary email" and "AP due reminder").

Nothing here ever changes the export's status, exit code or latest set: every outcome is a
closed code in last_run_status.json (``tracker_status``, ``summary_status``,
``summary_http_status``, ``reminder_status``, ``reminder_http_status``).
"""

from __future__ import annotations

import copy
import csv
import http.client
import io
import json
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import autocount_stock_balance_hourly as stock
from csv_safety import safe_csv_row

ConfigError = stock.ConfigError
VerifyError = stock.VerifyError

TRACKER_STATE_NAME = "arap_tracker_state.json"
TRACKER_STATE_SCHEMA = "xb.ac2.arap_tracker_state.v1"
AR_TRACKER_NAME = "ar_tracker_latest.csv"
AP_TRACKER_NAME = "ap_tracker_latest.csv"
TRACKER_FILES = {"ar": AR_TRACKER_NAME, "ap": AP_TRACKER_NAME}
# One quarter of weekly snapshots: enough for "change since last week" after a missed week or two.
WEEKS_KEPT = 13

# v2 adds "report", the staff report layout of the same figures (the n8n webhook accepts v1 and v2).
SUMMARY_SCHEMA = "xb.ac2.arap_weekly_summary.v2"
SUMMARY_EVENT = "ac2_arap_weekly_summary"
SUMMARY_USER_AGENT = "xb-ac2-arap-summary/1"
SUMMARY_PAYLOAD_KEYS = ("schema", "event", "run_id", "week_start", "lines", "report")

REMINDER_STATE_NAME = "arap_reminder_state.json"
REMINDER_STATE_SCHEMA = "xb.ac2.arap_reminder_state.v1"
# v2 adds "report", the same invoices as a table-first staff report (the n8n webhook accepts v1 and v2).
REMINDER_SCHEMA = "xb.ac2.ap_due_reminder.v2"
REMINDER_EVENT = "ac2_ap_due_reminder"
REMINDER_USER_AGENT = "xb-ac2-ap-reminder/1"
REMINDER_PAYLOAD_KEYS = ("schema", "event", "run_id", "day", "lines", "keyed", "report")
# Invoices per reminder email (one table row each, plus one "+K more" row within the report's 25 rows);
# the rest follow in the next day's email.
REMINDER_MAX_ITEMS = 24
# Most selected open invoices carried in "keyed" (the n8n check refuses more).
KEYED_MAX = 1000
# Reminded invoices are remembered this long (an invoice is listed once, ever, in practice).
REMINDED_KEPT_DAYS = 400

# The export's open AP items file (autocount_arap_aging.AP_ITEMS_NAME), named in the emails.
AP_ITEMS_NAME = "ap_open_items_latest.csv"

# Limits of the XB Accounts Notice Email sub-workflow (docs/accounts_notice_email.md): at most 40
# lines of printable ASCII, 300 characters each, 6000 in all. Other alert systems' names are still
# lower-cased in names (a guard kept from the ops alert route).
MAX_LINES = 40
MAX_LINE = 300
MAX_BODY = 6000
OTHER_SYSTEMS = (
    "AC2-STOCK", "ENERGYGRID", "MEMBER-SYNC", "HEALTH", "KIT-RETAG", "MEMBER-POS", "XT-CODES", "AC2-SALES",
)
NAME_MAX = 40
# Limits of the sender's closed `report` input (n8n-workflows/shared/xb_email_render.js, XB_REPORT).
# A table-first report (with a `status`) shows its notes as small print: one note here (G2 L2).
REPORT_MAX_NOTES = 1
REPORT_MAX_ROWS = 25
REPORT_MAX_TEXT = 200
REPORT_MAX_CELL = 120
REPORT_MAX_JSON = 60000

TRACKER_DISABLED = "disabled"
TRACKER_UPDATED = "updated"
TRACKER_DELIVERY_FAILED = "delivery_failed"
TRACKER_FAILED = "failed"
TRACKER_ERROR = "error"
SKIPPED_FAILED_RUN = "skipped_failed_run"
SKIPPED_CONFIG = "skipped_config_invalid"

SUMMARY_DISABLED = "disabled"
SUMMARY_NOT_DUE = "not_due"
SUMMARY_SENT = "sent"
SUMMARY_SEND_FAILED = "send_failed"
SUMMARY_SECRET_UNAVAILABLE = "secret_unavailable"
SUMMARY_NO_TRACKER = "skipped_tracker_failed"
SUMMARY_ERROR = "error"

REMINDER_DISABLED = "disabled"
REMINDER_NOT_DUE = "not_due"
REMINDER_SENT = "sent"
REMINDER_SEND_FAILED = "send_failed"
REMINDER_SECRET_UNAVAILABLE = "secret_unavailable"
REMINDER_STATE_UNREADABLE = "state_unreadable"
REMINDER_ERROR = "error"

DEFAULT_TRACKER = {"enabled": False}
DEFAULT_SUMMARY = {
    "enabled": False,
    # ISO weekday (1 = Monday) and local hour from which the week's summary is due.
    "send_weekday": 1,
    "send_hour": 9,
    # Customers whose overdue amount (local currency, S$) is at least this are listed by name.
    "ar_overdue_min_amount": 500,
    # Most parties listed per list; the rest are counted ("+K more").
    "max_parties": 8,
    # Its own n8n webhook (never the error alert's), same secret rules as the alert block.
    "webhook_url": None,
    "auth_header_name": "X-XB-Alert-Token",
    "secret_env_var": None,
    "secret_credential_target": None,
    "timeout_seconds": 10,
}

# Which suppliers the emails mention: codes (real ones only in the VM settings file), or AP_SCOPE_ALL
# for every creditor in each export, and the first invoice date. Empty: no supplier is named.
DEFAULT_AP_SCOPE = {"creditors": [], "from_doc_date": None}
AP_SCOPE_ALL = "all"
AP_SCOPE_MAX_CODES = 50
DEFAULT_REMINDER = {
    "enabled": False,
    # Local hour from which the day's reminder is due (first successful run, then retried hourly).
    "send_hour": 9,
    # An invoice is listed when it is this many working days from its due date.
    "lead_working_days": 3,
    # Singapore public holidays (YYYY-MM-DD); weekends are never working days.
    "public_holidays": [],
    # Its own n8n webhook (never the error alert's or the summary's), same secret rules.
    "webhook_url": None,
    "auth_header_name": "X-XB-Alert-Token",
    "secret_env_var": None,
    "secret_credential_target": None,
    "timeout_seconds": 10,
}
CREDITOR_RE = re.compile(r"^[\x21-\x7E](?:[\x20-\x7E]{0,38}[\x21-\x7E])?$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d\d-\d\d$")

TRACKER_COLUMNS = (
    "as_at_local", "side", "party_code", "party_name", "active", "online_shop", "terms", "currency", "credit_limit",
    "outstanding", "overdue", "unapplied", "oldest_overdue_days", "docs_open", "last_payment_date",
    "last_payment_amount", "compared_with_as_at", "outstanding_then", "overdue_then", "outstanding_change",
    "overdue_change",
)
AP_EXTRA_COLUMNS = ("due_overdue", "due_this_week", "due_next_week")
AP_BANDS = (("overdue", "due_overdue"), ("this_week", "due_this_week"), ("next_week", "due_next_week"))

CENT = Decimal("0.01")


# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------


def validate(settings):
    """Check the tracker and summary blocks of the complete export settings, in place.

    The webhook, header and secret checks are the alert block's (stock._validate_alert_settings),
    with messages naming the ``summary.`` setting.
    """
    stock._require_bool(settings["tracker"]["enabled"], "tracker.enabled")
    summary = settings["summary"]
    stock._require_bool(summary["enabled"], "summary.enabled")
    stock._require_int(summary["send_weekday"], "summary.send_weekday", 1, 7)
    stock._require_int(summary["send_hour"], "summary.send_hour", 0, 23)
    stock._require_number(summary["ar_overdue_min_amount"], "summary.ar_overdue_min_amount", 0, 10 ** 9)
    stock._require_int(summary["max_parties"], "summary.max_parties", 1, 20)
    _validate_webhook(summary, "summary", settings["schedule"]["logon_type"])
    if summary["enabled"] and not settings["tracker"]["enabled"]:
        raise ConfigError("summary.enabled needs tracker.enabled (the summary compares with last week's snapshot)")
    alert_url = settings["alert"]["webhook_url"]
    if summary["webhook_url"] is not None and alert_url is not None and summary["webhook_url"] == alert_url:
        # The error-alert workflow rejects this event (400): the summary would never arrive.
        raise ConfigError("summary.webhook_url must be the weekly summary webhook, not the error alert's")

    scope = settings["ap_scope"]
    creditors = scope["creditors"]
    if creditors != AP_SCOPE_ALL and (
            not isinstance(creditors, list) or len(creditors) > AP_SCOPE_MAX_CODES
            or not all(isinstance(c, str) and CREDITOR_RE.match(c) for c in creditors)
            or len(set(creditors)) != len(creditors)):
        raise ConfigError('ap_scope.creditors must be "%s" or a list of up to %d different AutoCount creditor codes'
                          % (AP_SCOPE_ALL, AP_SCOPE_MAX_CODES))
    if scope["from_doc_date"] is not None and not _iso_date(scope["from_doc_date"]):
        raise ConfigError("ap_scope.from_doc_date must be null or a date as YYYY-MM-DD")

    reminder = settings["reminder"]
    stock._require_bool(reminder["enabled"], "reminder.enabled")
    stock._require_int(reminder["send_hour"], "reminder.send_hour", 0, 23)
    stock._require_int(reminder["lead_working_days"], "reminder.lead_working_days", 0, 20)
    holidays = reminder["public_holidays"]
    if not isinstance(holidays, list) or len(holidays) > 200 or not all(_iso_date(d) for d in holidays):
        raise ConfigError("reminder.public_holidays must be a list of dates as YYYY-MM-DD")
    _validate_webhook(reminder, "reminder", settings["schedule"]["logon_type"])
    if reminder["enabled"] and not creditors:
        raise ConfigError("reminder.enabled needs ap_scope.creditors (the suppliers to remind about)")
    if reminder["webhook_url"] is not None and reminder["webhook_url"] in (alert_url, summary["webhook_url"]):
        # The other workflows reject this event (400): no reminder would ever arrive.
        raise ConfigError("reminder.webhook_url must be the AP due reminder webhook, not the error alert's or the "
                          "summary's")


def _validate_webhook(block, name, logon_type):
    """The alert block's webhook, header and secret checks, with messages naming the block."""
    as_alert = {
        "webhook_enabled": block["enabled"], "webhook_url": block["webhook_url"],
        "auth_header_name": block["auth_header_name"], "secret_env_var": block["secret_env_var"],
        "secret_credential_target": block["secret_credential_target"],
        "timeout_seconds": block["timeout_seconds"], "repeat_hours": 24,
    }
    try:
        stock._validate_alert_settings(as_alert, logon_type)
    except ConfigError as exc:
        message = str(exc).replace("alert.webhook_enabled", name + ".enabled").replace("alert", name)
        raise ConfigError(message) from exc


def _iso_date(value):
    if not isinstance(value, str) or not ISO_DATE_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------------------------


def dec(value):
    return Decimal("0") if value is None else Decimal(str(value)).quantize(CENT)


def week_start(day):
    return day - timedelta(days=day.isoweekday() - 1)


def as_at_day(feed):
    return datetime.fromisoformat(feed["as_at_local"]).date()


def snapshot_of(feed):
    """{side: {party code: [outstanding, overdue]}} for every party with anything open."""
    snap = {"as_at_local": feed["as_at_local"]}
    for side in ("ar", "ap"):
        snap[side] = {
            p["code"]: [float(dec(p["outstanding"])), float(dec(p["overdue"]))]
            for p in feed[side]["parties"]
            if dec(p["outstanding"]) != 0 or dec(p["overdue"]) != 0 or dec(p["unapplied"]) != 0
        }
    return snap


def update_weeks(weeks, feed):
    """The week's snapshot is the first successful run of that week; older weeks beyond
    WEEKS_KEPT are dropped. Returns (new weeks dict, this week's key)."""
    key = week_start(as_at_day(feed)).isoformat()
    weeks = {k: v for k, v in weeks.items() if isinstance(v, dict)}
    if key not in weeks:
        weeks[key] = snapshot_of(feed)
    kept = sorted(weeks)[-WEEKS_KEPT:]
    return {k: weeks[k] for k in kept}, key


def compared_week(weeks, this_week):
    """The latest snapshot from an earlier week (normally last week), or None."""
    earlier = [k for k in weeks if k < this_week]
    return weeks[max(earlier)] if earlier else None


def ap_bands(feed):
    """{supplier code: {band column: amount}} from ap.schedule."""
    bands = {}
    for band, column in AP_BANDS:
        for entry in feed["ap"]["schedule"][band]["parties"]:
            bands.setdefault(entry["code"], {})[column] = dec(entry["amount"])
    return bands


def tracker_rows(feed, side, then):
    """One row per party open now or in the compared snapshot, most overdue first."""
    parties = {p["code"]: p for p in feed[side]["parties"]}
    now_open = snapshot_of(feed)[side]
    then_side = (then or {}).get(side, {})
    bands = ap_bands(feed) if side == "ap" else {}
    rows = []
    for code in sorted(set(now_open) | set(then_side)):
        p = parties.get(code, {})
        outstanding, overdue = dec(p.get("outstanding")), dec(p.get("overdue"))
        row = {
            "as_at_local": feed["as_at_local"], "side": side, "party_code": code, "party_name": p.get("name", ""),
            "active": (p.get("flags") or {}).get("active"), "online_shop": (p.get("flags") or {}).get("online_shop"),
            "terms": p.get("terms"), "currency": p.get("currency"),
            "credit_limit": None if p.get("credit_limit") is None else dec(p["credit_limit"]),
            "outstanding": outstanding, "overdue": overdue, "unapplied": dec(p.get("unapplied")),
            "oldest_overdue_days": p.get("oldest_overdue_days"), "docs_open": p.get("docs_open", 0),
            "last_payment_date": p.get("last_payment_date"),
            "last_payment_amount": None if p.get("last_payment_amount") is None else dec(p["last_payment_amount"]),
            "compared_with_as_at": None, "outstanding_then": None, "overdue_then": None,
            "outstanding_change": None, "overdue_change": None,
        }
        if then is not None:
            old_out, old_over = (dec(v) for v in then_side.get(code, [0, 0]))
            row.update(compared_with_as_at=then["as_at_local"], outstanding_then=old_out, overdue_then=old_over,
                       outstanding_change=outstanding - old_out, overdue_change=overdue - old_over)
        if side == "ap":
            for _band, column in AP_BANDS:
                row[column] = bands.get(code, {}).get(column, Decimal("0.00"))
        rows.append(row)
    rows.sort(key=lambda r: (-r["overdue"], -r["outstanding"], r["party_code"]))
    return rows


def _cell(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def render_tracker(rows, side):
    columns = TRACKER_COLUMNS + (AP_EXTRA_COLUMNS if side == "ap" else ())
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(safe_csv_row({k: _cell(row.get(k)) for k in columns}, list(columns)))
    return buffer.getvalue().encode("utf-8-sig")


def summary_due(sent_week, now, summary):
    """Due from send_weekday at send_hour until it is sent, within the same Monday-to-Sunday week."""
    this_week = week_start(now.date()).isoformat()
    if sent_week == this_week:
        return False
    day, hour = now.isoweekday(), now.hour
    return day > summary["send_weekday"] or (day == summary["send_weekday"] and hour >= summary["send_hour"])


def plain(text, limit=NAME_MAX):
    """Printable ASCII for the email: accents dropped, other characters '?', spaces collapsed,
    cut to limit, and any other alert system's name lower-cased (the sender refuses a line
    that names another system)."""
    folded = unicodedata.normalize("NFKD", re.sub(r"\s+", " ", str(text or "")))
    out = "".join(
        ch if " " <= ch <= "~" else ("" if unicodedata.combining(ch) else "?") for ch in folded
    ).strip()
    if len(out) > limit:
        out = out[: limit - 3].rstrip() + "..."
    for name in OTHER_SYSTEMS:
        out = out.replace(name, name.lower())
    return out


def money(value):
    """S$ with cents, the sign in front ("-S$12.50"): the brand guide's money format."""
    value = dec(value)
    return "{}S${:,.2f}".format("-" if value < 0 else "", abs(value))


def signed(value):
    value = dec(value)
    return ("+" if value >= 0 else "-") + money(abs(value))


def day_text(day, weekday=True):
    """A day, day-first ("Tue 17 Nov 2026", or "17 Nov 2026"), as the brand guide writes dates."""
    text = "%d %s" % (day.day, day.strftime("%b %Y"))
    return day.strftime("%a ") + text if weekday else text


def doc_amount(doc):
    """Local amount (S$) of an open invoice, with the invoice currency amount when it is not SGD."""
    text = money(doc["outstanding"])
    if doc.get("currency") and doc["currency"] != "SGD":
        text += " (%s %s)" % (plain(doc["currency"], 3), "{:,.2f}".format(dec(doc["outstanding_doc"])))
    return text


def doc_due(doc):
    """The day an invoice is due: its due date, else its document date (as the export's AP schedule)."""
    value = doc.get("due_date") or doc.get("doc_date")
    return date.fromisoformat(value) if value else None


def all_suppliers(scope):
    """True when ap_scope.creditors is "all": every creditor in the export, whatever its code."""
    return scope["creditors"] == AP_SCOPE_ALL


def scoped_ap_docs(feed, scope):
    """The open AP invoices (no unapplied payments or credits) of the selected suppliers (or of
    every supplier with "all") dated on or after ap_scope.from_doc_date, by due date. Pure."""
    everyone = all_suppliers(scope)
    creditors = set() if everyone else set(scope["creditors"])
    start = scope["from_doc_date"]
    docs = [
        d for d in feed["ap"]["docs"]
        if (everyone or d["party"] in creditors) and not (d.get("flags") or {}).get("unapplied")
        and (start is None or (d.get("doc_date") is not None and d["doc_date"] >= start))
    ]
    return sorted(docs, key=lambda d: (doc_due(d) or date.min, d["party"], d["doc_no"]))


def fits(lines):
    return (len(lines) <= MAX_LINES and all(len(line) <= MAX_LINE for line in lines)
            and len("\n".join(lines)) <= MAX_BODY)


def summary_facts(feed, ar_rows, ap_rows, summary, scope=None):
    """The figures behind the weekly summary, shared by summary_lines and summary_report so both
    always show the same totals, counts and changes. Pure."""
    scope = scope or DEFAULT_AP_SCOPE
    then_as_at = next((r["compared_with_as_at"] for r in ar_rows + ap_rows if r["compared_with_as_at"]), None)
    threshold = dec(summary["ar_overdue_min_amount"])
    customers = [r for r in ar_rows if r["overdue"] > 0 and not r["online_shop"]]
    ar_change = None
    if then_as_at:
        ar_change = sum((r["overdue_change"] for r in ar_rows if not r["online_shop"]), Decimal("0"))
    week_day = date.fromisoformat(feed["ap"]["schedule"]["week_starts"])
    as_at = as_at_day(feed)
    # The export's AP schedule bands, per invoice: overdue (due before the run date), due this
    # week, due next week; later invoices are left out.
    bands = {"overdue": [], "this_week": [], "next_week": []}
    scoped = scoped_ap_docs(feed, scope)
    for doc in scoped:
        due = doc_due(doc)
        if due is None or due < as_at:
            bands["overdue"].append(doc)
        elif due < week_day + timedelta(days=7):
            bands["this_week"].append(doc)
        elif due < week_day + timedelta(days=14):
            bands["next_week"].append(doc)
    # One small-print note (decision 2A, G2 L2): the open check and where the detail lives.
    note = "Details: %s and %s on Drive; runbook: arap_aging_runbook.md." % (AR_TRACKER_NAME, AP_TRACKER_NAME)
    if not feed.get("reconciled_on"):
        note = "Not yet checked against the AutoCount aging menus. " + note
    return {
        "scope": scope,
        "then_as_at": then_as_at,
        "threshold": threshold,
        "customers": customers,
        "listed": [r for r in customers if r["overdue"] >= threshold],
        "ar_overdue": sum((r["overdue"] for r in customers), Decimal("0")),
        "ar_change": ar_change,
        # Every creditor (the tracker rows hold only parties with open items).
        "names": {p["code"]: p["name"] for p in feed["ap"]["parties"]},
        "week_day": week_day,
        "as_at_local": datetime.fromisoformat(feed["as_at_local"]),
        "bands": bands,
        "scoped": scoped,
        # Selected suppliers with no open invoice in the scope. Supplier payments are not keyed in
        # AutoCount, so this means none is keyed: the amount due is unknown, never "nothing due".
        # With "all" nobody is named (most creditors have no invoice): one line says so instead.
        "not_keyed": [] if all_suppliers(scope) else [
            c for c in scope["creditors"] if c not in {d["party"] for d in scoped}],
        # Shown with the supplier list (lines and report), not as a note.
        "unpaid": bool(scope["creditors"]) and not feed.get("ap_payments_recorded"),
        "note": note,
    }


def all_suppliers_note(scoped, dated, prefix=""):
    """The one line that stands in for the unkeyed-supplier list when ap_scope.creditors is "all"."""
    if scoped:
        return "%sAll suppliers are included; suppliers with no invoice%s keyed in AutoCount are not listed." % (
            prefix, dated)
    return "%sAll suppliers are included, but no invoice%s is keyed in AutoCount, so no amount due is known." % (
        prefix, dated)


def band_total(docs):
    return sum((dec(d["outstanding"]) for d in docs), Decimal("0"))


def band_labels(week_day):
    return (
        ("overdue", "Overdue"),
        ("this_week", "Due this week (%s to %s)" % (week_day, week_day + timedelta(days=6))),
        ("next_week", "Due next week (%s to %s)" % (week_day + timedelta(days=7), week_day + timedelta(days=13))),
    )


def summary_lines(feed, ar_rows, ap_rows, summary, week, scope=None):
    """The email body: fixed English lines around the listed customers and selected suppliers'
    invoices. The lists are shortened together (each ending in "+K more") until the body fits the
    sender's limits."""
    f = summary_facts(feed, ar_rows, ap_rows, summary, scope)
    scope, then_as_at, threshold = f["scope"], f["then_as_at"], f["threshold"]
    customers, listed, ar_overdue, ar_change = f["customers"], f["listed"], f["ar_overdue"], f["ar_change"]
    names, week_day, bands, scoped, not_keyed = f["names"], f["week_day"], f["bands"], f["scoped"], f["not_keyed"]

    def customer_line(r):
        # "(new)": not overdue in the compared week (no marker without a compared week).
        new = " (new)" if r["overdue_then"] is not None and r["overdue_then"] == 0 else ""
        text = "- %s %s%s: %s overdue, oldest %s days" % (
            plain(r["party_code"], 24), plain(r["party_name"]), new, money(r["overdue"]), r["oldest_overdue_days"])
        text += ", last paid %s %s" % (r["last_payment_date"], money(r["last_payment_amount"])) \
            if r["last_payment_date"] else ", no payment on record"
        if r["overdue_change"] is not None:
            text += ", change %s" % signed(r["overdue_change"])
        if r["unapplied"] != 0:
            text += "; unapplied credit %s" % money(abs(r["unapplied"]))
        return text

    def build(n):
        as_at = f["as_at_local"]
        lines = [
            "Weekly AR/AP summary, week of %s (AutoCount data as at %s SGT)."
            % (week, as_at.strftime("%Y-%m-%d %H:%M")),
            "",
            "CUSTOMERS (AR): %s overdue in total, %d customer%s%s." % (
                money(ar_overdue), len(customers), "" if len(customers) == 1 else "s",
                "; change since %s: %s" % (then_as_at[:10], signed(ar_change)) if then_as_at
                else "; no earlier week to compare yet"),
        ]
        if listed:
            lines.append("Overdue %s or more (%d), largest first; online-shop customers left out:"
                         % (money(threshold), len(listed)))
            lines += [customer_line(r) for r in listed[:n]]
            if len(listed) > n:
                lines.append("- +%d more: see %s" % (len(listed) - n, AR_TRACKER_NAME))
        else:
            lines.append("No customer is overdue %s or more (online-shop customers left out)." % money(threshold))
        lines.append("")
        dated = " dated from %s" % scope["from_doc_date"] if scope["from_doc_date"] else ""
        if not scope["creditors"]:
            lines.append("Supplier payments: none selected yet.")
        else:
            lines.append("SUPPLIERS (AP), %s, %sby %sdue date:" % (
                "all suppliers" if all_suppliers(scope) else "selected suppliers",
                "invoices dated from %s, " % scope["from_doc_date"] if scope["from_doc_date"] else "",
                "" if scope["from_doc_date"] else "invoice "))
            for band, label in () if not scoped else band_labels(week_day):
                docs = bands[band]
                lines.append("%s: %s, %d invoice%s" % (
                    label, money(band_total(docs)), len(docs), "" if len(docs) == 1 else "s"))
                lines += ["  - %s: %s, due %s" % (invoice_name(d, names), doc_amount(d), doc_due(d) or "unknown")
                          for d in docs[:n]]
                if len(docs) > n:
                    lines.append("  - +%d more: see %s" % (len(docs) - n, AP_ITEMS_NAME))
            if all_suppliers(scope):
                lines.append(all_suppliers_note(scoped, dated, "- "))
            for code in not_keyed[:n]:
                name = plain(names.get(code, ""))
                lines.append("- %s%s: no invoice%s keyed in AutoCount, so the amount due is unknown." % (
                    plain(code, 24), " " + name if name else "", dated))
            if len(not_keyed) > n:
                lines.append("- +%d more selected suppliers with no invoice%s keyed in AutoCount." % (
                    len(not_keyed) - n, dated))
        return lines + [""] + ([UNPAID] if f["unpaid"] else []) + [f["note"]]

    for n in range(summary["max_parties"], -1, -1):
        lines = build(n)
        if fits(lines):
            return lines
    raise ValueError("summary does not fit the email limits")


# The supplier-payment caveat, with the supplier list (AutoCount records no supplier payments yet). The
# longest supplier intro it ends ("All suppliers, invoices dated from <date>. ...") stays under 200 characters.
UNPAID = "No supplier payments are keyed in AutoCount yet, so every invoice reads unpaid."


def invoice_name(doc, names):
    return "%s %s, %s" % (plain(doc["party"], 24), plain(names.get(doc["party"], "")), plain(doc["doc_no"], 40))


def amount(value):
    """A table amount without the currency (the column heading says S$)."""
    return "{:,.2f}".format(dec(value))


def signed_amount(value):
    value = dec(value)
    return amount(0) if value == 0 else ("+" if value > 0 else "-") + amount(abs(value))


def change_tone(value):
    """Overdue going up reads red, going down green; no change or no compared week reads plain."""
    if value is None or value == 0:
        return "none"
    return "neg" if value > 0 else "pos"


def report_fits(report):
    """The sender's closed report size limits, checked here so the VM never sends a report the
    sender would reject (the sender still checks every field)."""
    if len(json.dumps(report, separators=(",", ":"))) > REPORT_MAX_JSON:
        return False
    if len(report["notes"]) > REPORT_MAX_NOTES or any(len(note) > REPORT_MAX_TEXT for note in report["notes"]):
        return False
    for section in report["sections"]:
        if not 1 <= len(section["rows"]) <= REPORT_MAX_ROWS:
            return False
        for row in section["rows"]:
            if any(len(cell) > REPORT_MAX_CELL for cell in row["cells"]) or len(row.get("sub", "")) > REPORT_MAX_TEXT:
                return False
        if len(section.get("intro", "")) > REPORT_MAX_TEXT:
            return False
    return all(len(report.get(key, "")) <= REPORT_MAX_TEXT for key in ("title", "period", "headline", "next"))


def summary_report(feed, ar_rows, ap_rows, summary, week, scope=None):
    """The same weekly summary as a table-first staff report (INFO) for the sender's `report` input: figure
    tiles, the customers table with share bars and changes, the suppliers' invoices by due-date band, and one
    small-print note.
    Every figure comes from summary_facts, as in summary_lines. Lists end in "+K more" rows and are
    shortened until the report fits the sender's limits. Pure."""
    f = summary_facts(feed, ar_rows, ap_rows, summary, scope)
    scope, then_as_at, threshold = f["scope"], f["then_as_at"], f["threshold"]
    customers, listed, ar_overdue, ar_change = f["customers"], f["listed"], f["ar_overdue"], f["ar_change"]
    names, week_day, bands, scoped, not_keyed = f["names"], f["week_day"], f["bands"], f["scoped"], f["not_keyed"]
    since = then_as_at[:10] if then_as_at else None

    headline = "Customers owe %s overdue%s." % (
        money(ar_overdue), ", change since %s: %s" % (since, signed(ar_change)) if since else "")
    if scoped:
        headline += " Suppliers: %s due this week, %s already overdue." % (
            money(band_total(bands["this_week"])), money(band_total(bands["overdue"])))
    first = {"label": "Customers overdue", "value": money(ar_overdue), "tone": "neg" if ar_overdue > 0 else "none"}
    if since:
        # The delta pill takes the tile's tone: overdue up red, down green, unchanged plain.
        first["tone"] = change_tone(ar_change)
        first["delta"] = ("=" + money(0) if ar_change == 0 else signed(ar_change)) + " since " + since
    else:
        first["note"] = "No earlier week to compare yet"
    kpis = [first, {
        "label": "Customers with overdue", "value": str(len(customers)), "tone": "none",
        "note": "%d owe %s or more" % (len(listed), money(threshold)),
    }]
    if scoped:
        for band, label in (("overdue", "Suppliers overdue"), ("this_week", "Due this week")):
            docs = bands[band]
            kpi = {"label": label, "value": money(band_total(docs)),
                   "tone": "neg" if band == "overdue" and docs else "none",
                   "note": "%d invoice%s" % (len(docs), "" if len(docs) == 1 else "s")}
            if band == "this_week":
                kpi["note"] += "; next week " + money(band_total(bands["next_week"]))
            kpis.append(kpi)

    def change_cell(change):
        return "-" if change is None else signed_amount(change)

    def customer_row(r):
        new = " (new)" if r["overdue_then"] is not None and r["overdue_then"] == 0 else ""
        sub = "Oldest %s days%s, %s" % (r["oldest_overdue_days"], new, (
            "last paid %s %s" % (r["last_payment_date"], amount(r["last_payment_amount"]))
            if r["last_payment_date"] else "no payment on record"))
        if r["unapplied"] != 0:
            sub += ", unapplied credit %s" % amount(abs(r["unapplied"]))
        change = r["overdue_change"]
        return {
            "cells": [plain(r["party_name"]) or plain(r["party_code"], 24), amount(r["overdue"]), change_cell(change)],
            "tones": ["none", "none", change_tone(change)],
            "tag": plain(r["party_code"], 24),
            "sub": sub,
            # Share of all overdue, whole per cent (ar_overdue > 0 whenever a customer is listed).
            "bar": int((r["overdue"] * 100 / ar_overdue).to_integral_value()),
        }

    def group_row(label, rows):
        change = None
        if since:
            change = sum((r["overdue_change"] for r in rows if r["overdue_change"] is not None), Decimal("0"))
        return {"cells": [label, amount(sum((r["overdue"] for r in rows), Decimal("0"))), change_cell(change)],
                "tones": ["none", "none", change_tone(change)], "style": "muted"}

    def build(n):
        rows = [customer_row(r) for r in listed[:n]]
        if len(listed) > n:
            rows.append(group_row("+%d more: see %s" % (len(listed) - n, AR_TRACKER_NAME), listed[n:]))
        under = [r for r in customers if r["overdue"] < threshold]
        if under:
            rows.append(group_row("%d more customer%s under %s" % (
                len(under), "" if len(under) == 1 else "s", money(threshold)), under))
        rows.append({"cells": ["All customers overdue (%d)" % len(customers), amount(ar_overdue),
                               change_cell(ar_change)],
                     "tones": ["none", "none", change_tone(ar_change)], "style": "total"})
        sections = [{
            "heading": "Customers overdue %s or more (%d)" % (money(threshold), len(listed)),
            "kind": "table",
            "intro": "Largest first; online-shop customers left out. The bar shows each customer's share of all overdue."
                     + ("" if since else " No earlier week to compare yet."),
            "columns": [{"label": "Customer", "align": "left"}, {"label": "Overdue (S$)", "align": "right"},
                        {"label": "Change", "align": "right"}],
            "rows": rows,
        }]
        dated = " dated from %s" % scope["from_doc_date"] if scope["from_doc_date"] else ""
        if not scope["creditors"]:
            sections.append({"heading": "Supplier payments", "kind": "bullets", "columns": [],
                             "rows": [{"cells": ["None selected yet."], "style": "muted"}]})
        elif all_suppliers(scope) and not scoped:
            sections.append({"heading": "Supplier payments", "kind": "bullets", "columns": [],
                             "rows": [{"cells": [all_suppliers_note(scoped, dated)], "style": "muted"}]})
        if scoped:
            ap_out = []
            for (band, label), style in zip(band_labels(week_day), ("band_red", "band_amber", "band_navy")):
                docs = bands[band]
                ap_out.append({"cells": ["%s, %d invoice%s" % (label, len(docs), "" if len(docs) == 1 else "s"),
                                         "", amount(band_total(docs))], "style": style})
                for d in docs[:n]:
                    row = {"cells": [plain(names.get(d["party"], "")) or plain(d["party"], 24),
                                     str(doc_due(d) or "unknown"), amount(d["outstanding"])],
                           "tag": plain(d["party"], 24), "sub": "Invoice " + plain(d["doc_no"], 40), "style": "item"}
                    if d.get("currency") and d["currency"] != "SGD":
                        row["sub"] += ", %s %s" % (plain(d["currency"], 3), amount(d["outstanding_doc"]))
                    ap_out.append(row)
                if len(docs) > n:
                    ap_out.append({"cells": ["+%d more: see %s" % (len(docs) - n, AP_ITEMS_NAME), "",
                                             amount(band_total(docs[n:]))], "style": "muted"})
            sections.append({
                "heading": "Suppliers to pay, by %sdue date" % ("" if scope["from_doc_date"] else "invoice "),
                "kind": "table",
                "intro": ("All suppliers%s. Suppliers with no invoice keyed in AutoCount are not listed."
                          if all_suppliers(scope) else "Selected suppliers%s.")
                         % (", invoices" + dated if dated else "") + (" " + UNPAID if f["unpaid"] else ""),
                "columns": [{"label": "Supplier", "align": "left"}, {"label": "Due", "align": "left"},
                            {"label": "Amount (S$)", "align": "right"}],
                "rows": ap_out,
            })
        if not_keyed:
            nk = [{"cells": ["%s%s: amount due unknown" % (
                plain(code, 24), " " + plain(names[code]) if names.get(code) else "")]} for code in not_keyed[:n]]
            if len(not_keyed) > n:
                nk.append({"cells": ["+%d more selected suppliers" % (len(not_keyed) - n)], "style": "muted"})
            sections.append({"heading": "Selected suppliers with no invoice%s keyed in AutoCount" % dated,
                             "kind": "bullets", "columns": [], "rows": nk})
        return {
            # The week stays in the title (G2 L1).
            "title": "Weekly AR/AP summary, week of %s" % day_text(date.fromisoformat(week), weekday=False),
            "status": "INFO",
            "period": "Week of %s (AutoCount data as at %s SGT)" % (week, f["as_at_local"].strftime("%Y-%m-%d %H:%M")),
            "headline": headline,
            "kpis": kpis,
            "sections": sections,
            "notes": [f["note"]],
        }

    for n in range(summary["max_parties"], -1, -1):
        report = build(n)
        if report_fits(report):
            return report
    raise ValueError("summary report does not fit the sender's limits")


def summary_payload(run_id, week, lines, report):
    return {
        "schema": SUMMARY_SCHEMA,
        "event": SUMMARY_EVENT,
        "run_id": run_id if re.fullmatch(r"[0-9a-f]{32}", str(run_id)) else "unknown",
        "week_start": week,
        "lines": list(lines),
        "report": report,
    }


# ---------------------------------------------------------------------------------------------
# The step (state and effects)
# ---------------------------------------------------------------------------------------------


class ArapTracker:
    """Owns the tracker state file, the tracker CSVs and the weekly summary POST of one run.

    Effect order: state and archive CSVs first, then Drive, then (when due) the summary POST and
    the state's sent mark. Never raises.
    """

    def __init__(self, settings, archive_root, delivery_root, environ=None, transport=None, credential_reader=None):
        self.tracker = settings["tracker"]
        self.summary = settings["summary"]
        self.scope = settings["ap_scope"]
        self.archive_root = Path(archive_root)
        self.delivery_root = Path(delivery_root) if delivery_root else None
        self.environ = environ
        self.transport = transport
        self.credential_reader = credential_reader

    def run(self, feed, started, run_id):
        """Returns {tracker_status, summary_status, summary_http_status}."""
        result = {
            "tracker_status": TRACKER_DISABLED,
            "summary_status": SUMMARY_DISABLED if not self.summary["enabled"] else SUMMARY_NO_TRACKER,
            "summary_http_status": None,
        }
        if not self.tracker["enabled"]:
            return result
        if feed is None:
            result["tracker_status"] = SKIPPED_FAILED_RUN
            if self.summary["enabled"]:
                result["summary_status"] = SKIPPED_FAILED_RUN
            return result
        tag = run_id[:8]
        try:
            state = self._load_state()
            weeks, this_week = update_weeks(state["weeks"], feed)
            then = compared_week(weeks, this_week)
            rows = {side: tracker_rows(feed, side, then) for side in ("ar", "ap")}
            state["weeks"] = weeks
            self._save_state(state, tag)
            files = [(TRACKER_FILES[side], render_tracker(rows[side], side)) for side in ("ar", "ap")]
            stock.publish_verified_set([(self.archive_root / name, data) for name, data in files], tag)
            result["tracker_status"] = TRACKER_UPDATED
            if self.delivery_root:
                try:
                    stock.publish_verified_set([(self.delivery_root / name, data) for name, data in files], tag)
                except (VerifyError, OSError):
                    result["tracker_status"] = TRACKER_DELIVERY_FAILED
        except OSError:
            result["tracker_status"] = TRACKER_FAILED
            return result
        except Exception:  # noqa: BLE001 - a tracker bug must never change the export's result.
            result["tracker_status"] = TRACKER_ERROR
            return result
        if self.summary["enabled"]:
            result["summary_status"], result["summary_http_status"] = self._send_summary(
                feed, rows, state, this_week, started, run_id)
        return result

    def _send_summary(self, feed, rows, state, this_week, started, run_id):
        http_status = None
        try:
            # Checked every run, like the alert secret, so a quiet hour already shows whether the
            # task can see it. Nothing is sent for that.
            secret = stock.read_alert_secret(self.summary, self.environ, self.credential_reader)
            if secret is None:
                return SUMMARY_SECRET_UNAVAILABLE, None
            if not summary_due(state.get("summary_sent_week"), started, self.summary):
                return SUMMARY_NOT_DUE, None
            lines = summary_lines(feed, rows["ar"], rows["ap"], self.summary, this_week, self.scope)
            report = summary_report(feed, rows["ar"], rows["ap"], self.summary, this_week, self.scope)
            payload = summary_payload(run_id, this_week, lines, report)
            body = json.dumps(payload, ensure_ascii=True).encode("ascii")
            headers = {
                "Content-Type": "application/json",
                "User-Agent": SUMMARY_USER_AGENT,
                self.summary["auth_header_name"]: secret,
            }
            try:
                code = (self.transport or stock.post_alert)(
                    self.summary["webhook_url"], headers, body, self.summary["timeout_seconds"])
            except (OSError, ValueError, http.client.HTTPException):
                code = None
            http_status = stock._http_status(code)
            if http_status is None or not 200 <= http_status < 300:
                return SUMMARY_SEND_FAILED, http_status  # The next hourly run tries again.
            state["summary_sent_week"] = this_week
            state["summary_sent_at"] = started.isoformat()
            try:
                self._save_state(state, run_id[:8])
            except OSError:
                pass  # It went out; without the mark the next hour may send it once more.
            return SUMMARY_SENT, http_status
        except Exception:  # noqa: BLE001 - a summary bug must never change the export's result.
            return SUMMARY_ERROR, http_status

    def _load_state(self):
        empty = {"schema": TRACKER_STATE_SCHEMA, "weeks": {}, "summary_sent_week": None, "summary_sent_at": None}
        path = self.archive_root / TRACKER_STATE_NAME
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return empty
        except (OSError, ValueError):
            # An unreadable state starts the weeks again (no comparison for one week); the
            # summary may then repeat once that week.
            return empty
        if not isinstance(raw, dict) or raw.get("schema") != TRACKER_STATE_SCHEMA or not isinstance(raw.get("weeks"), dict):
            return empty
        state = copy.deepcopy(empty)
        state["weeks"] = raw["weeks"]
        for key in ("summary_sent_week", "summary_sent_at"):
            if isinstance(raw.get(key), str):
                state[key] = raw[key]
        return state

    def _save_state(self, state, tag):
        stock.replace_atomic(self.archive_root / TRACKER_STATE_NAME, stock.json_bytes(state), tag)


# ---------------------------------------------------------------------------------------------
# AP due reminder: pure helpers
# ---------------------------------------------------------------------------------------------


def is_working_day(day, holidays):
    return day.isoweekday() <= 5 and day.isoformat() not in holidays


def reminder_day(due, lead, holidays):
    """The working day ``lead`` working days before ``due`` (``due`` itself when lead is 0)."""
    day, counted = due, 0
    while counted < lead:
        day -= timedelta(days=1)
        if is_working_day(day, holidays):
            counted += 1
    return day


def doc_key(doc):
    return "%s|%s" % (doc["party"], doc["doc_no"])


def ascii_field(value, limit):
    """Printable ASCII, cut to limit (codes and references carried for matching, not display)."""
    folded = unicodedata.normalize("NFKD", str(value or ""))
    out = "".join(ch if " " <= ch <= "~" else ("" if unicodedata.combining(ch) else "?") for ch in folded)
    return out.strip()[:limit]


def reminder_due_docs(docs, reminded, day, reminder):
    """Selected open invoices not yet reminded whose reminder day has come, by due date."""
    holidays = set(reminder["public_holidays"])
    lead = reminder["lead_working_days"]
    return [
        d for d in docs
        if doc_key(d) not in reminded and (doc_due(d) is None or day >= reminder_day(doc_due(d), lead, holidays))
    ]


def reminder_lines(feed, due_docs, reminder):
    """The email's text lines for the invoices to list, one line per invoice (empty when none: the POST
    still goes). The first REMINDER_MAX_ITEMS are listed; the rest follow in the next day's email. The
    lines are the sender's text-only fallback for reminder_report."""
    if not due_docs:
        return [], []
    names = {p["code"]: p["name"] for p in feed["ap"]["parties"]}
    day = as_at_day(feed)
    listed = due_docs[:REMINDER_MAX_ITEMS]

    def line(doc):
        due = doc_due(doc)
        if due is None:
            when = "no due date in AutoCount"
        else:
            when = "%s %s %s" % ("was due" if due < day else "due", due.strftime("%a"), due.isoformat())
        return "- %s: %s, %s" % (invoice_name(doc, names), doc_amount(doc), when)

    lines = ["Supplier invoices to pay soon (AutoCount data as at %s SGT):"
             % datetime.fromisoformat(feed["as_at_local"]).strftime("%Y-%m-%d %H:%M")]
    lines += [line(d) for d in listed]
    if len(due_docs) > len(listed):
        lines.append("- +%d more in the next email." % (len(due_docs) - len(listed)))
    lines += ["", reminder_note(reminder)]
    if not fits(lines):
        raise ValueError("reminder does not fit the email limits")
    return lines, listed


def reminder_note(reminder):
    """The reminder's one small-print line: when an invoice is listed, and the runbook."""
    lead = reminder["lead_working_days"]
    return ("Each invoice is listed once, %d working day%s before it falls due (or on the first day it is keyed "
            "after that). Runbook: arap_aging_runbook.md." % (lead, "" if lead == 1 else "s"))


def reminder_report(feed, due_docs, listed, reminder):
    """The same invoices as a table-first staff report (TO DO) for the sender's `report` input: one row
    per listed invoice (supplier, invoice, due day, amount), a "+K more" row, the total in the headline
    and one small-print note. None when nothing is listed. Pure."""
    if not listed:
        return None
    names = {p["code"]: p["name"] for p in feed["ap"]["parties"]}
    day = as_at_day(feed)
    past = [d for d in listed if doc_due(d) is not None and doc_due(d) < day]

    def row(doc):
        due = doc_due(doc)
        late = due is not None and due < day
        out = {
            "cells": [plain(names.get(doc["party"], "")) or plain(doc["party"], 24), plain(doc["doc_no"], 40),
                      "no due date in AutoCount" if due is None else day_text(due) + (", past due" if late else ""),
                      amount(doc["outstanding"])],
            "tones": ["none", "none", "warn" if late else "none", "none"],
            "tag": plain(doc["party"], 24),
        }
        if doc.get("currency") and doc["currency"] != "SGD":
            out["sub"] = "%s %s" % (plain(doc["currency"], 3), amount(doc["outstanding_doc"]))
        return out

    rows = [row(d) for d in listed]
    if len(due_docs) > len(listed):
        rows.append({"cells": ["+%d more in the next email" % (len(due_docs) - len(listed)), "", "", ""],
                     "style": "muted"})
    count = len(listed)
    report = {
        # The day stays in the title (G2 L1).
        "title": "%d supplier invoice%s to pay, %s" % (count, "" if count == 1 else "s", day_text(day)),
        "status": "TO DO",
        "period": "AutoCount data as at %s SGT" % datetime.fromisoformat(feed["as_at_local"]).strftime("%Y-%m-%d %H:%M"),
        "headline": "%s in all; %s." % (money(band_total(listed)), (
            "%d already past %s due date" % (len(past), "its" if len(past) == 1 else "their") if past
            else "none past its due date yet")),
        "kpis": [],
        "sections": [{
            "heading": "",
            "kind": "table",
            "columns": [{"label": "Supplier", "align": "left"}, {"label": "Invoice", "align": "left"},
                        {"label": "Due", "align": "left"}, {"label": "Amount (S$)", "align": "right"}],
            "rows": rows,
        }],
        "next": "Pay or schedule each invoice. If one is already paid, ignore its row.",
        "notes": [reminder_note(reminder)],
    }
    if not report_fits(report):
        raise ValueError("reminder report does not fit the sender's limits")
    return report


def keyed_entries(docs, refs):
    """Every selected open invoice as {creditor, doc_no, ref} (ref: the supplier's reference)."""
    if len(docs) > KEYED_MAX:
        raise ValueError("too many selected open invoices for one reminder event")
    return [
        {"creditor": ascii_field(d["party"], 40), "doc_no": ascii_field(d["doc_no"], 60),
         "ref": ascii_field(refs.get((d["party"], d["doc_no"])), 100)}
        for d in sorted(docs, key=lambda d: (d["party"], d["doc_no"]))
    ]


def reminder_payload(run_id, day, lines, keyed, report):
    return {
        "schema": REMINDER_SCHEMA,
        "event": REMINDER_EVENT,
        "run_id": run_id if re.fullmatch(r"[0-9a-f]{32}", str(run_id)) else "unknown",
        "day": day,
        "lines": list(lines),
        "keyed": list(keyed),
        "report": report,
    }


# ---------------------------------------------------------------------------------------------
# AP due reminder: the step (state and effects)
# ---------------------------------------------------------------------------------------------


class ApDueReminder:
    """Owns the reminder state file and the daily AP due reminder POST of one run.

    Fails closed: an unreadable state sends nothing (a lost file must never list every invoice
    again). Invoices are marked reminded only after a 2xx answer. Never raises.
    """

    def __init__(self, settings, archive_root, environ=None, transport=None, credential_reader=None):
        self.reminder = settings["reminder"]
        self.scope = settings["ap_scope"]
        self.archive_root = Path(archive_root)
        self.environ = environ
        self.transport = transport
        self.credential_reader = credential_reader

    def run(self, feed, started, run_id, refs=None):
        """Returns {reminder_status, reminder_http_status, reminder_last_sent_day}.

        ``reminder_last_sent_day`` is the day of the last reminder that went out (from the state, or
        null when there is none or it cannot be read): the daily health check runs before the send
        hour, so only this shows that yesterday's reminder never went out.
        """
        self.last_sent_day = None
        if not self.reminder["enabled"]:
            status, http_status = REMINDER_DISABLED, None
        elif feed is None:
            status, http_status = SKIPPED_FAILED_RUN, None
        else:
            status, http_status = self._send(feed, started, run_id, refs or {})
        return {"reminder_status": status, "reminder_http_status": http_status,
                "reminder_last_sent_day": self.last_sent_day}

    def _send(self, feed, started, run_id, refs):
        http_status = None
        try:
            secret = stock.read_alert_secret(self.reminder, self.environ, self.credential_reader)
            if secret is None:
                return REMINDER_SECRET_UNAVAILABLE, None
            state = self._load_state()
            if state is None:
                return REMINDER_STATE_UNREADABLE, None
            self.last_sent_day = state["last_sent_day"]
            day = as_at_day(feed)
            if state["last_sent_day"] == day.isoformat() or started.hour < self.reminder["send_hour"]:
                return REMINDER_NOT_DUE, None
            docs = scoped_ap_docs(feed, self.scope)
            due_docs = reminder_due_docs(docs, state["reminded"], day, self.reminder)
            lines, listed = reminder_lines(feed, due_docs, self.reminder)
            report = reminder_report(feed, due_docs, listed, self.reminder)
            payload = reminder_payload(run_id, day.isoformat(), lines, keyed_entries(docs, refs), report)
            body = json.dumps(payload, ensure_ascii=True).encode("ascii")
            headers = {
                "Content-Type": "application/json",
                "User-Agent": REMINDER_USER_AGENT,
                self.reminder["auth_header_name"]: secret,
            }
            try:
                code = (self.transport or stock.post_alert)(
                    self.reminder["webhook_url"], headers, body, self.reminder["timeout_seconds"])
            except (OSError, ValueError, http.client.HTTPException):
                code = None
            http_status = stock._http_status(code)
            if http_status is None or not 200 <= http_status < 300:
                return REMINDER_SEND_FAILED, http_status  # Nothing marked: the next hourly run tries again.
            for doc in listed:
                state["reminded"][doc_key(doc)] = day.isoformat()
            oldest = (day - timedelta(days=REMINDED_KEPT_DAYS)).isoformat()
            state["reminded"] = {k: v for k, v in state["reminded"].items() if v >= oldest}
            state["last_sent_day"] = self.last_sent_day = day.isoformat()
            state["last_sent_at"] = started.isoformat()
            try:
                self._save_state(state, run_id[:8])
            except OSError:
                pass  # It went out; the accounts notice holds a repeat of the same day's email.
            return REMINDER_SENT, http_status
        except Exception:  # noqa: BLE001 - a reminder bug must never change the export's result.
            return REMINDER_ERROR, http_status

    def _load_state(self):
        """The state, an empty one when there is none yet, or None when it cannot be trusted."""
        empty = {"schema": REMINDER_STATE_SCHEMA, "reminded": {}, "last_sent_day": None, "last_sent_at": None}
        path = self.archive_root / REMINDER_STATE_NAME
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return empty
        except (OSError, ValueError):
            return None
        if (not isinstance(raw, dict) or raw.get("schema") != REMINDER_STATE_SCHEMA
                or not isinstance(raw.get("reminded"), dict)
                or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw["reminded"].items())):
            return None
        state = copy.deepcopy(empty)
        state["reminded"] = dict(raw["reminded"])
        for key in ("last_sent_day", "last_sent_at"):
            if isinstance(raw.get(key), str):
                state[key] = raw[key]
        return state

    def _save_state(self, state, tag):
        self.archive_root.mkdir(parents=True, exist_ok=True)
        stock.replace_atomic(self.archive_root / REMINDER_STATE_NAME, stock.json_bytes(state), tag)
