"""Monthly stock issue email: the closed month's AutoCount stock issues in units (#197, #292).

Runs on the server PC as the scheduled task \\XB\\XB-StockIssuesMonthly (daily 09:00, again hourly to
12:00). Each run looks at the month just closed and does nothing once that month's email has gone, so
the email goes on the 1st, or on the first later run that finds good files. It only READS two files
that the nightly AC2 stock export delivers through Google Drive for desktop:

  analysis_manifest.json           which files the last nightly build published, with their hashes
  stock_issues_<YYYY-MM>.json.gz   the closed month, written once: units per item, location and reason

It checks that the month file is there, belongs to that month, was built after the month ended, matches
the manifest's hash and adds up to its own counts. If any check fails no report is built for anyone: the
month is "held" and, from 12:00 on the 1st, ONE held event per cause is posted so n8n raises one
operations alert, and one more in the last three days before the month is given up. A month with no stock issue at all is reported as exactly that, with a WARN.

When every check passes it builds one report notice and posts it as an `xb.stock_issues_monthly.v1`
event to the loopback n8n webhook (Header Auth secret from Windows Credential Manager). Python never
sends email; n8n hands the notice to the shared accounts notice sender. Units only: no price, cost,
document number or issue text is in the files, and none is read.

Commands:
  check-settings --config FILE             validate the settings file only
  check --config FILE [--month YYYY-MM] [--write-event FILE]
                                           read and check, print the verdict; posts and records nothing
  run --config FILE [--month YYYY-MM]      the scheduled run; --month must be last month

Exit codes: 0 done (sent, already sent, or held); 1 the POST failed or the report did not pass the
renderer check (retried next run); 2 settings invalid; 3 internal error (no detail printed).

Standard library only. Shares its settings, checks and posting with scripts/sales_weekly.py.
Docs: docs/stock_issues_monthly.md
"""

import argparse
import calendar
import hashlib
import json
import sys
import uuid
from collections import defaultdict, namedtuple
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sales_weekly as sw  # noqa: E402

SETTINGS_SCHEMA = "xb.stock_issues_monthly.settings.v1"
EVENT_SCHEMA = "xb.stock_issues_monthly.v1"
STATE_SCHEMA = "xb.stock_issues_monthly.state.v1"
RECORD_SCHEMA = "xb.stock_issues_monthly.record.v1"
MANIFEST_SCHEMA = "xb.ac2.analysis_manifest"
MONTH_SCHEMA = "xb.ac2.stock_issues_month"

MANIFEST_FILE = "analysis_manifest.json"
MONTH_FILE = "stock_issues_%s.json.gz"
STATE_FILE = "stock_issues_monthly_state.json"
STATE_MONTHS_KEPT = 13

KIND = "STOCK_ISSUES_MONTHLY"
HOLD_CODES = (sw.HOLD_FILES_MISSING, sw.HOLD_STALE, sw.HOLD_UNREADABLE, sw.HOLD_TIE_OUT, sw.HOLD_REPORT_INVALID)
HELD_PARTS = ("manifest", "month_file", "state", "report")
USER_AGENT = "xb-stock-issues-monthly/1"

SETTINGS_KEYS = {"schema", "stock_folder", "record_dir", "final_attempt_hour", "send"}
ITEM_FIELDS = ("code", "description", "desc2", "brand", "model", "consignment")
ROW_FIELDS = ["item", "location", "reason", "docs", "units"]
REASON_DOCS_FIELDS = ["reason", "docs"]
COUNTS = ("rows", "items", "documents", "units")

# A section holds 25 rows: these, one row for the rest, and the Total.
TOP_ROWS = 23
# A month still held this close to the end of the next one alerts once more: after that it is never sent.
LAST_DAYS = 3
DEFINITIONS = "stock_issues_monthly.md"

Item = namedtuple("Item", ITEM_FIELDS)
Issue = namedtuple("Issue", "item location reason units")
# docs: {reason: documents}. A document can hold many items, so only these add up to the month's documents.
Month = namedtuple("Month", "month built_at issues docs")


# --------------------------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------------------------- #

def parse_settings(raw):
    """Check every value; raise sw.SettingsError with a closed code on the first problem."""
    sw._require(isinstance(raw, dict), "settings_not_object")
    sw._require(set(raw) - {"_comment"} == SETTINGS_KEYS, "settings_keys")
    sw._require(raw["schema"] == SETTINGS_SCHEMA, "settings_schema")
    s = {key: sw._folder(raw[key], "settings_%s_invalid" % key) for key in ("stock_folder", "record_dir")}
    # The record holds the full report (business figures): never inside the (public) repository clone.
    sw._require(not sw._inside_repo(s["record_dir"]), "settings_record_dir_inside_repo")
    sw._require(sw._int_in(raw["final_attempt_hour"], 9, 23), "settings_final_attempt_hour_invalid")
    s["final_attempt_hour"] = raw["final_attempt_hour"]
    s["send"] = sw.parse_send(raw["send"])
    return s


def load_settings(path):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise sw.SettingsError("settings_unreadable") from None
    return parse_settings(raw)


# --------------------------------------------------------------------------------------------- #
# Reading and checking the two files
# --------------------------------------------------------------------------------------------- #

def _load(part, read, *args):
    """A shared reader's result; its Hold names this task's part instead of "files"."""
    try:
        return read(*args)
    except sw.Hold as hold:
        raise sw.Hold(hold.code, part) from None


def _need(condition, code, part):
    if not condition:
        raise sw.Hold(code, part)


def _day(value, part):
    """The calendar day of an ISO date or time."""
    try:
        return date.fromisoformat(value[:10])
    except (TypeError, ValueError):
        raise sw.Hold(sw.HOLD_UNREADABLE, part) from None


def _moment(value, part):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise sw.Hold(sw.HOLD_UNREADABLE, part) from None


def _is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _units(value, part):
    _need(isinstance(value, (int, float)) and not isinstance(value, bool), sw.HOLD_UNREADABLE, part)
    number = Decimal(str(value))
    _need(number.is_finite(), sw.HOLD_UNREADABLE, part)
    return number


def _pick(table, index, part):
    _need(_is_count(index) and index < len(table), sw.HOLD_UNREADABLE, part)
    return table[index]


def manifest_entry(manifest, month):
    """The manifest's entry for the month file, or Hold: old when the last build was before the month closed."""
    part = "manifest"
    _need(manifest.get("schema") == MANIFEST_SCHEMA and manifest.get("schema_version") == 1
          and isinstance(manifest.get("files"), list), sw.HOLD_UNREADABLE, part)
    name = MONTH_FILE % month
    found = [f for f in manifest["files"] if isinstance(f, dict) and f.get("name") == name]
    if not found:
        month_end = sw.month_bounds(month)[1]
        _need(_day(manifest.get("built_from_close_day"), part) >= month_end, sw.HOLD_STALE, part)
        raise sw.Hold(sw.HOLD_FILES_MISSING, "month_file")
    _need(len(found) == 1 and isinstance(found[0].get("sha256"), str) and isinstance(found[0].get("counts"), dict),
          sw.HOLD_UNREADABLE, part)
    return found[0]


def checked_month(payload, month, listed_counts):
    """The month file's payload as a Month, or Hold. Every figure is added up again from the rows."""
    part = "month_file"
    _need(payload.get("schema") == MONTH_SCHEMA and payload.get("schema_version") == 1
          and payload.get("month") == month, sw.HOLD_UNREADABLE, part)
    month_end = sw.month_bounds(month)[1]
    built_at = _moment(payload.get("built_at"), part)
    _need(payload.get("month_closed") is True and _day(payload.get("through_day"), part) == month_end
          and built_at.date() > month_end, sw.HOLD_STALE, part)
    tables = [payload.get(k) for k in ("item_fields", "items", "locations", "reasons", "rows", "reason_docs")]
    _need(all(isinstance(t, list) for t in tables) and isinstance(payload.get("counts"), dict), sw.HOLD_UNREADABLE, part)
    item_fields, raw_items, locations, reasons, rows, reason_docs = tables
    _need(set(ITEM_FIELDS) <= {f for f in item_fields if isinstance(f, str)} and payload.get("fields") == ROW_FIELDS
          and payload.get("reason_docs_fields") == REASON_DOCS_FIELDS, sw.HOLD_UNREADABLE, part)
    _need(all(isinstance(t, str) for t in locations + reasons), sw.HOLD_UNREADABLE, part)
    items = []
    for raw in raw_items:
        _need(isinstance(raw, list) and len(raw) == len(item_fields), sw.HOLD_UNREADABLE, part)
        item = Item(*(raw[item_fields.index(f)] for f in ITEM_FIELDS))
        _need(isinstance(item.code, str) and isinstance(item.consignment, bool)
              and all(v is None or isinstance(v, str) for v in item[1:5]), sw.HOLD_UNREADABLE, part)
        items.append(item)
    issues = []
    for raw in rows:
        _need(isinstance(raw, list) and len(raw) == len(ROW_FIELDS), sw.HOLD_UNREADABLE, part)
        issues.append(Issue(_pick(items, raw[0], part), _pick(locations, raw[1], part), _pick(reasons, raw[2], part),
                            _units(raw[4], part)))
    docs = {}
    for raw in reason_docs:
        _need(isinstance(raw, list) and len(raw) == 2 and _is_count(raw[1]), sw.HOLD_UNREADABLE, part)
        reason = _pick(reasons, raw[0], part)
        _need(reason not in docs, sw.HOLD_UNREADABLE, part)
        docs[reason] = raw[1]

    counted = {"rows": len(issues), "items": len({i.item.code for i in issues}), "documents": sum(docs.values()),
               "units": sum((i.units for i in issues), sw.ZERO)}
    for counts in (payload["counts"], listed_counts):
        for name in COUNTS:
            _need(name in counts, sw.HOLD_UNREADABLE, part)
            _need(_units(counts[name], part) == counted[name], sw.HOLD_TIE_OUT, part)
    # Every reason with a document has a line, and the other way round.
    _need({r for r, n in docs.items() if n} == {i.reason for i in issues}, sw.HOLD_TIE_OUT, part)
    return Month(month, built_at, issues, docs)


def read_month(settings, month):
    """The closed month's checked figures, or Hold(code, part)."""
    folder = Path(settings["stock_folder"])
    manifest = _load("manifest", sw._json, _load("manifest", sw._read_bytes, folder / MANIFEST_FILE))
    entry = manifest_entry(manifest, month)
    published = _load("month_file", sw._read_bytes, folder / (MONTH_FILE % month))
    _need(hashlib.sha256(published).hexdigest() == entry["sha256"], sw.HOLD_TIE_OUT, "month_file")
    payload = _load("month_file", sw._json, _load("month_file", sw.gunzip, published))
    return checked_month(payload, month, entry["counts"])


# --------------------------------------------------------------------------------------------- #
# The report (pure)
# --------------------------------------------------------------------------------------------- #

def counted(number, noun):
    return "%s %s%s" % (sw.qty_text(number), noun, "" if number == 1 else "s")


def _shown(names, fallback):
    """The first name with anything left in plain letters: one name must never hold the whole month."""
    return next((text for text in (sw.ascii_text(n or "", sw.R_MAX_CELL) for n in names) if text), fallback)


def _brand_name(brand, blank):
    return sw.brand_label(_shown([brand], "Brand name not shown" if brand.strip() else blank))


def _add_up(issues, key):
    """{key(issue): units}, in the order first seen."""
    out = defaultdict(Decimal)
    for issue in issues:
        out[key(issue)] += issue.units
    return out


def _ranked(units):
    """Most units first; the name decides between equals."""
    return sorted(units, key=lambda k: (-units[k], k))


def _reason_cell(units):
    """"Exchange", or "Exchange 5, Gift 2" when a model left stock for more than one reason."""
    names = _ranked(units)
    text = names[0] if len(names) == 1 else ", ".join("%s %s" % (n, sw.qty_text(units[n])) for n in names)
    return sw.ascii_text(text, sw.R_MAX_CELL)


def model_key(item):
    """(brand, model code, item code). An item with no model in AutoCount stands on its own."""
    return (item.brand or "", item.model or "", "" if item.model else item.code)


def model_name(items):
    """One name for a model's items: their shared style name (Desc2), else a description, else an item code."""
    styles = {i.desc2 for i in items}
    return _shown([*(styles if len(styles) == 1 else ()), *sorted(i.description or "" for i in items),
                   *(i.code for i in items)], "Name not shown")


def _reason_section(month, total):
    units = _add_up(month.issues, lambda i: i.reason)
    rows = [{"cells": [sw.ascii_text(r, sw.R_MAX_CELL), sw.qty_text(units[r]), sw.qty_text(month.docs[r]),
                       sw._percent_of(units[r], total)]} for r in _ranked(units)]
    rows.append({"cells": ["Total", sw.qty_text(total), sw.qty_text(sum(month.docs.values())), ""], "style": "total"})
    return sw._table("By reason", [sw._col("Reason", "left"), sw._col("Units"), sw._col("Documents"), sw._col("Share")], rows)


def _brand_section(month, total):
    units = _add_up(month.issues, lambda i: i.item.brand or "")
    items = defaultdict(set)
    for issue in month.issues:
        items[issue.item.brand or ""].add(issue.item.code)
    ranked = _ranked(units)

    def row(label, brands, style=None):
        amount = sum((units[b] for b in brands), sw.ZERO)
        out = {"cells": [label, sw.qty_text(sum(len(items[b]) for b in brands)), sw.qty_text(amount),
                         sw._percent_of(amount, total)]}
        return dict(out, style=style) if style else out

    rows = [row(_brand_name(b, "No brand"), [b]) for b in ranked[:TOP_ROWS]]
    if ranked[TOP_ROWS:]:
        rows.append(row("Other brands (%d)" % len(ranked[TOP_ROWS:]), ranked[TOP_ROWS:], "muted"))
    rows.append(row("Total", ranked, "total"))
    rows[-1]["cells"][-1] = ""
    return sw._table("By brand", [sw._col("Brand", "left"), sw._col("Items"), sw._col("Units"), sw._col("Share")], rows)


def _model_section(month, total):
    groups = defaultdict(list)
    for issue in month.issues:
        groups[model_key(issue.item)].append(issue)
    units = {key: sum((i.units for i in issues), sw.ZERO) for key, issues in groups.items()}
    ranked = _ranked(units)
    rows = []
    for key in ranked[:TOP_ROWS]:
        items = sorted({i.item for i in groups[key]}, key=lambda item: item.code)
        brand, model, item_code = key
        row = {"cells": [model_name(items), _brand_name(brand, "-"),
                         _reason_cell(_add_up(groups[key], lambda i: i.reason)), sw.qty_text(units[key])]}
        code = sw.ascii_text(model or item_code, sw.R["MAX_TEXT"])
        if code and code != row["cells"][0]:
            row["sub"] = code
        rows.append(row)
    rest = ranked[TOP_ROWS:]
    if rest:
        rows.append({"cells": ["Other models (%d)" % len(rest), "", "", sw.qty_text(sum((units[k] for k in rest), sw.ZERO))],
                     "style": "muted"})
    rows.append({"cells": ["Total", "", "", sw.qty_text(total)], "style": "total"})
    return sw._table("By model", [sw._col("Model", "left"), sw._col("Brand", "left"), sw._col("Reason", "left"),
                                  sw._col("Units")], rows)


def _location_section(month, total):
    units = _add_up(month.issues, lambda i: i.location)
    ranked = _ranked(units)
    rows = [{"cells": [sw.ascii_text(name, sw.R_MAX_CELL) or "No location", sw.qty_text(units[name]),
                       sw._percent_of(units[name], total)]} for name in ranked[:TOP_ROWS]]
    rest = sum((units[n] for n in ranked[TOP_ROWS:]), sw.ZERO)
    if ranked[TOP_ROWS:]:
        rows.append({"cells": ["Other locations (%d)" % len(ranked[TOP_ROWS:]), sw.qty_text(rest), sw._percent_of(rest, total)],
                     "style": "muted"})
    rows.append({"cells": ["Total", sw.qty_text(total), ""], "style": "total"})
    return sw._table("By location", [sw._col("Location", "left"), sw._col("Units"), sw._col("Share")], rows)


def build_report(month):
    """The closed report of a checked month."""
    label = sw.month_label(month.month)
    first, last = sw.month_bounds(month.month)
    report = {"period": "%d to %s - units - AutoCount" % (first.day, sw.short_day(last) + last.strftime(" %Y"))}
    late = ("Cancelled issues are left out. An issue keyed, changed or cancelled after %s on %s %d is not in this or "
            "any later report. Definitions: %s."
            % (month.built_at.strftime("%H:%M"), sw.short_day(month.built_at), month.built_at.year, DEFINITIONS))
    if not month.issues:
        return dict(report, title="%s: no stock issues, please check" % label, status="WARN",
                    headline="AutoCount has no stock issue dated in %s." % label, kpis=[],
                    next="If goods left stock without a sale in %s, key the stock issue in AutoCount." % label,
                    sections=[sw._bullets("", ["The month's file is complete and passed every check: the count is zero, "
                                               "not missing."])],
                    notes=[late])
    total = sum((i.units for i in month.issues), sw.ZERO)
    documents = sum(month.docs.values())
    reasons = _add_up(month.issues, lambda i: i.reason)
    if total < 0:
        most = min(reasons, key=lambda r: (reasons[r], r))
        headline = "%s more came back on stock issues than left. Largest return: %s, %s." % (
            counted(-total, "unit"), most, counted(-reasons[most], "unit"))
    else:
        top = _ranked(reasons)[0]
        headline = "%s left stock on stock issues. Largest reason: %s, %s." % (
            counted(total, "unit"), top, counted(reasons[top], "unit"))
    consigned = sum((i.units for i in month.issues if i.item.consignment), sw.ZERO)
    return dict(
        report, title="%s: %s in %s" % (label, counted(total, "unit"), counted(documents, "document")), status="INFO",
        headline=sw.ascii_text(headline, sw.R["MAX_TEXT"]),
        kpis=[sw._kpi("Units", sw.qty_text(total)), sw._kpi("Documents", sw.qty_text(documents)),
              sw._kpi("Items", sw.qty_text(len({i.item.code for i in month.issues}))),
              sw._kpi("Consignment units", sw.qty_text(consigned))],
        sections=[_reason_section(month, total), _brand_section(month, total), _model_section(month, total),
                  _location_section(month, total)],
        notes=["Reasons come from words in the issue's description. Other: no word on the list. No reason: the "
               "description is blank.", late])


def build_notice(month):
    report = build_report(month)
    return {"kind": KIND, "ref": "month:%s" % month.month, "short": report["title"], "lines": sw.report_lines(report),
            "report": report}


# --------------------------------------------------------------------------------------------- #
# The run: owner of the state file, the record and the post
# --------------------------------------------------------------------------------------------- #

class StockIssuesRun:
    """One scheduled (or by-hand) run for the month just closed: read, check, build, post, and remember what was
    sent or alerted. A month is marked sent only after a 2xx answer."""

    def __init__(self, settings, now, *, reader=read_month, poster=sw.post_event,
                 cred_reader=sw.read_credential_secret, run_id=None):
        self.settings = settings
        self.now = now  # local Singapore time, no zone
        self.month = sw.month_before(now.date())
        self.reader = reader
        self.poster = poster
        self.cred_reader = cred_reader
        self.run_id = run_id or "si-%s-%s" % (now.strftime("%Y%m%dT%H%M%S"), uuid.uuid4().hex[:6])
        self.record_dir = Path(settings["record_dir"])

    # -- state ------------------------------------------------------------------------------
    def load_state(self):
        """{month: {"sent": time or None, "held_posted": [causes]}}, or Hold when the file cannot be trusted."""
        path = self.record_dir / STATE_FILE
        if not path.exists():
            return {}
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise sw.Hold(sw.HOLD_UNREADABLE, "state") from None
        months = state.get("months") if isinstance(state, dict) and state.get("schema") == STATE_SCHEMA else None
        _need(isinstance(months, dict) and all(
            isinstance(m, dict) and set(m) == {"sent", "held_posted"} and (m["sent"] is None or isinstance(m["sent"], str))
            and isinstance(m["held_posted"], list) for m in months.values()), sw.HOLD_UNREADABLE, "state")
        return months

    def save_state(self, months):
        kept = {m: months[m] for m in sorted(months)[-STATE_MONTHS_KEPT:]}
        sw._write_json_atomic(self.record_dir / STATE_FILE, {"schema": STATE_SCHEMA, "months": kept})

    # -- events -----------------------------------------------------------------------------
    def event(self, notice=None, hold=None):
        return {"schema": EVENT_SCHEMA, "event": "stock_issues_monthly", "run_id": self.run_id, "month": self.month,
                "outcome": "held" if hold else "send", "hold_code": hold.code if hold else None,
                "held_part": hold.channel if hold else None, "notices": [notice] if notice else []}

    def final_attempt(self):
        """From final_attempt_hour on the 1st, and on every later day: until then a held run just waits."""
        first = sw.month_bounds(self.month)[1] + timedelta(days=1)
        return self.now >= datetime.combine(first, time(self.settings["final_attempt_hour"], 0))

    def post(self, event):
        return sw.post_result(self.settings["send"], event, USER_AGENT, poster=self.poster, cred_reader=self.cred_reader)

    # -- the work ---------------------------------------------------------------------------
    def verdict(self):
        """(notice, hold): the checked notice, or None and the Hold."""
        try:
            notice = build_notice(self.reader(self.settings, self.month))
        except sw.Hold as hold:
            return None, hold
        if sw.notice_problem(notice, (KIND,)):
            return None, sw.Hold(sw.HOLD_REPORT_INVALID, "report")
        return notice, None

    def summary(self, outcome, hold=None, **more):
        """Codes only, never figures: this line is the task's own log."""
        return dict({"month": self.month, "outcome": outcome, "hold_code": hold.code if hold else None,
                     "held_part": hold.channel if hold else None}, **more)

    def check(self):
        """(summary, event): read and check only. No POST, no state or record write; the event is None when held."""
        try:
            self.load_state()
            notice, hold = self.verdict()
        except sw.Hold as unreadable:
            notice, hold = None, unreadable
        if hold:
            return self.summary("held", hold), None
        return self.summary("send", short=notice["short"]), self.event(notice)

    def run(self):
        """(exit code, summary)."""
        try:
            months = self.load_state()
        except sw.Hold as hold:
            # Never overwrite a state file we cannot read: it may say the month was already sent.
            result = self.post_held(hold, [])
            return self.exit_code(hold, result), self.summary("held", hold, post=result)
        slot = months.setdefault(self.month, {"sent": None, "held_posted": []})
        if slot["sent"]:
            return sw.EXIT_OK, self.summary("already_sent")
        notice, hold = self.verdict()
        if hold:
            result = self.post_held(hold, slot["held_posted"])
            if result == "posted":
                slot["held_posted"].append(self.cause(hold))
        else:
            result = self.post(self.event(notice)) if self.settings["send"]["enabled"] else "send_disabled"
            if result == "posted":
                slot["sent"] = self.now.isoformat()
        self.save_state(months)
        summary = self.summary("held" if hold else "send", hold, post=result)
        sw._write_json_atomic(self.record_dir / ("stock_issues_monthly_%s.json" % self.month), dict(
            summary, schema=RECORD_SCHEMA, run_id=self.run_id, run_at=self.now.isoformat(), notice=notice))
        return self.exit_code(hold, result), summary

    def cause(self, hold):
        """What an alert is remembered by: its code and part. In the last days each cause counts as new once."""
        days_left = calendar.monthrange(self.now.year, self.now.month)[1] - self.now.day
        return "%s/%s%s" % (hold.code, hold.channel, "/last days" if days_left < LAST_DAYS else "")

    def post_held(self, hold, already):
        """One alert per cause and month, and only once waiting for later files is over. An alert about the state
        file cannot be remembered in it, so that one goes only from the final hour: once in a day's scheduled runs."""
        if not self.settings["send"]["enabled"]:
            return "send_disabled"
        if self.cause(hold) in already:
            return "already_posted"
        if not self.final_attempt() or (hold.channel == "state" and self.now.hour < self.settings["final_attempt_hour"]):
            return "waiting"
        return self.post(self.event(hold=hold))

    @staticmethod
    def exit_code(hold, result):
        done = result in ("posted", "send_disabled", "already_posted", "waiting")
        return sw.EXIT_OK if done and not (hold and hold.code == sw.HOLD_REPORT_INVALID) else sw.EXIT_POST_FAILED


# --------------------------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------------------------- #

def main(argv=None, *, now=None, **hooks):
    parser = argparse.ArgumentParser(description="Monthly stock issue email (#197, #292).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check-settings", "check", "run"):
        p = sub.add_parser(name)
        p.add_argument("--config", required=True)
        if name != "check-settings":
            p.add_argument("--month", help="the month to report (YYYY-MM); only last month is allowed")
        if name == "check":
            p.add_argument("--write-event", help="write the built event (with the report) to this private file")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
    except sw.SettingsError as exc:
        sw._print({"ok": False, "code": exc.code})
        return sw.EXIT_SETTINGS
    if args.command == "check-settings":
        sw._print({"ok": True})
        return sw.EXIT_OK
    job = StockIssuesRun(settings, now or sw.local_now(), **hooks)
    if args.month not in (None, job.month):
        sw._print({"ok": False, "code": "month_not_last_month"})
        return sw.EXIT_SETTINGS
    try:
        if args.command == "check":
            summary, event = job.check()
            if args.write_event and event is not None:
                if sw._inside_repo(args.write_event):
                    sw._print({"ok": False, "code": "event_out_inside_repo"})
                    return sw.EXIT_SETTINGS
                sw._write_json_atomic(Path(args.write_event), event)
            code = sw.EXIT_OK
        else:
            code, summary = job.run()
    except Exception:  # noqa: BLE001 - one closed code, no traceback or path in the task log
        sw._print({"ok": False, "code": "internal_error"})
        return sw.EXIT_INTERNAL
    sw._print(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
