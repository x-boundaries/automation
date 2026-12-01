"""Per-party AR/AP tracker files and the weekly summary email for the AC2 AR/AP aging export (#321).

Runs inside the hourly export (scripts/autocount_arap_aging.py), after the latest set is
published, and only from the run's own feed: no extra AutoCount read. Both parts are off by
default (settings ``tracker.enabled`` and ``summary.enabled``), so a clone with this code and the
old settings behaves exactly as before.

Tracker (``tracker.enabled``):
- keeps one snapshot per week (the first successful run of each Monday-to-Sunday week) of every
  open party's outstanding and overdue amounts in ``arap_tracker_state.json`` (archive root only,
  the last ``WEEKS_KEPT`` weeks);
- writes ``ar_tracker_latest.csv`` and ``ap_tracker_latest.csv`` (one row per customer or
  supplier with anything open now or in the compared week: overdue, oldest overdue days, last
  payment, change since the latest earlier week) to the archive root and then to Drive.

Weekly summary (``summary.enabled``, needs the tracker): on ``summary.send_weekday`` from
``summary.send_hour`` (and on later days of the same week until it is sent), one POST of an
``xb.ac2.arap_weekly_summary.v1`` event to its own n8n webhook. The email lists customers overdue
at least ``summary.ar_overdue_min_amount`` and the supplier invoices due (overdue, this week,
next week). It carries customer and supplier codes, names and amounts, which is why it stays off
until the owner switches it on (runbook "Weekly summary email").

Nothing here ever changes the export's status, exit code or latest set: every outcome is a
closed code in last_run_status.json (``tracker_status``, ``summary_status``,
``summary_http_status``).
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

SUMMARY_SCHEMA = "xb.ac2.arap_weekly_summary.v1"
SUMMARY_EVENT = "ac2_arap_weekly_summary"
SUMMARY_USER_AGENT = "xb-ac2-arap-summary/1"
SUMMARY_PAYLOAD_KEYS = ("schema", "event", "run_id", "week_start", "lines")

# Limits of the shared XB Ops Alert Email sub-workflow (n8n-workflows/README.md): at most 30
# lines of printable ASCII, 300 characters each, 4000 in all; no line may name another system.
MAX_LINES = 30
MAX_LINE = 300
MAX_BODY = 4000
OTHER_SYSTEMS = ("AC2-STOCK", "ENERGYGRID", "MEMBER-SYNC", "HEALTH", "KIT-RETAG", "MEMBER-POS", "XT-CODES")
NAME_MAX = 40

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

DEFAULT_TRACKER = {"enabled": False}
DEFAULT_SUMMARY = {
    "enabled": False,
    # ISO weekday (1 = Monday) and local hour from which the week's summary is due.
    "send_weekday": 1,
    "send_hour": 9,
    # Customers whose overdue amount (SGD) is at least this are listed by name.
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
    as_alert = {
        "webhook_enabled": summary["enabled"], "webhook_url": summary["webhook_url"],
        "auth_header_name": summary["auth_header_name"], "secret_env_var": summary["secret_env_var"],
        "secret_credential_target": summary["secret_credential_target"],
        "timeout_seconds": summary["timeout_seconds"], "repeat_hours": 24,
    }
    try:
        stock._validate_alert_settings(as_alert, settings["schedule"]["logon_type"])
    except ConfigError as exc:
        message = str(exc).replace("alert.webhook_enabled", "summary.enabled").replace("alert", "summary")
        raise ConfigError(message) from exc
    if summary["enabled"] and not settings["tracker"]["enabled"]:
        raise ConfigError("summary.enabled needs tracker.enabled (the summary compares with last week's snapshot)")
    alert_url = settings["alert"]["webhook_url"]
    if summary["webhook_url"] is not None and alert_url is not None and summary["webhook_url"] == alert_url:
        # The error-alert workflow rejects this event (400): the summary would never arrive.
        raise ConfigError("summary.webhook_url must be the weekly summary webhook, not the error alert's")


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
    return "SGD {:,.2f}".format(dec(value))


def signed(value):
    value = dec(value)
    return ("+" if value >= 0 else "-") + money(abs(value))


def fits(lines):
    return (len(lines) <= MAX_LINES and all(len(line) <= MAX_LINE for line in lines)
            and len("\n".join(lines)) <= MAX_BODY)


def summary_lines(feed, ar_rows, ap_rows, summary, week):
    """The email body: fixed English lines around the listed parties. The lists are shortened
    together (each ending in "+K more") until the body fits the sender's limits."""
    then_as_at = next((r["compared_with_as_at"] for r in ar_rows + ap_rows if r["compared_with_as_at"]), None)
    threshold = dec(summary["ar_overdue_min_amount"])
    customers = [r for r in ar_rows if r["overdue"] > 0 and not r["online_shop"]]
    listed = [r for r in customers if r["overdue"] >= threshold]
    ar_overdue = sum((r["overdue"] for r in customers), Decimal("0"))
    ar_change = None
    if then_as_at:
        ar_change = sum((r["overdue_change"] for r in ar_rows if not r["online_shop"]), Decimal("0"))
    names = {r["party_code"]: r["party_name"] for r in ap_rows}
    schedule = feed["ap"]["schedule"]
    week_day = date.fromisoformat(schedule["week_starts"])

    def customer_line(r):
        text = "- %s %s: %s overdue, oldest %s days" % (
            plain(r["party_code"], 24), plain(r["party_name"]), money(r["overdue"]), r["oldest_overdue_days"])
        text += ", last paid %s %s" % (r["last_payment_date"], money(r["last_payment_amount"])) \
            if r["last_payment_date"] else ", no payment on record"
        if r["overdue_change"] is not None:
            text += ", change %s" % signed(r["overdue_change"])
        if r["unapplied"] != 0:
            text += "; unapplied credit %s" % money(abs(r["unapplied"]))
        return text

    def build(n):
        as_at = datetime.fromisoformat(feed["as_at_local"])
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
        lines += ["", "SUPPLIERS (AP), by invoice due date:"]
        for band, label in (
            ("overdue", "Overdue"),
            ("this_week", "Due this week (%s to %s)" % (week_day, week_day + timedelta(days=6))),
            ("next_week", "Due next week (%s to %s)" % (week_day + timedelta(days=7), week_day + timedelta(days=13))),
        ):
            entries = schedule[band]["parties"]
            lines.append("%s: %s, %d supplier%s" % (
                label, money(schedule[band]["total"]), len(entries), "" if len(entries) == 1 else "s"))
            lines += ["  - %s %s: %s" % (plain(e["code"], 24), plain(names.get(e["code"], "")), money(e["amount"]))
                      for e in entries[:n]]
            if len(entries) > n:
                lines.append("  - +%d more: see %s" % (len(entries) - n, AP_TRACKER_NAME))
        notes = []
        if not feed.get("ap_payments_recorded"):
            notes.append("Note: no supplier payments are keyed in AutoCount yet, so every supplier invoice reads unpaid.")
        if not feed.get("reconciled_on"):
            notes.append("Note: these figures are not yet checked against the AutoCount aging menus.")
        return lines + [""] + notes + [
            "Details: %s and %s in the AC2 ARAP Aging Drive folder." % (AR_TRACKER_NAME, AP_TRACKER_NAME),
        ]

    for n in range(summary["max_parties"], -1, -1):
        lines = build(n)
        if fits(lines):
            return lines
    raise ValueError("summary does not fit the email limits")


def summary_payload(run_id, week, lines):
    return {
        "schema": SUMMARY_SCHEMA,
        "event": SUMMARY_EVENT,
        "run_id": run_id if re.fullmatch(r"[0-9a-f]{32}", str(run_id)) else "unknown",
        "week_start": week,
        "lines": list(lines),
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
            lines = summary_lines(feed, rows["ar"], rows["ap"], self.summary, this_week)
            payload = summary_payload(run_id, this_week, lines)
            if tuple(payload) != SUMMARY_PAYLOAD_KEYS:
                return SUMMARY_ERROR, None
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
