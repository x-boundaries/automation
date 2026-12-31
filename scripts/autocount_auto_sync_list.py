"""Daily list of AutoCount items that need auto-sync (#546 rows 3, 82 and 85). Read-only.

Stock goes from AutoCount to the web shops through the plugin Unicart+ (SiteGiant), and only for items on
the plugin's auto-sync list. An item whose shop side was made before its AutoCount side stays off that list
until a person ticks it, and the shops show it as sold out. This job reads AutoCount once a day and tells:

* in_stock   linked to SiteGiant, stock in AutoCount, not on auto-sync: sold out in the shops, by mistake;
* no_stock   the same without stock: a number, and the new ones by name;
* no_item    in SiteGiant, but no AutoCount item has that code: a number, and the new ones by name;
* source     when the plugin last wrote its own list of SiteGiant products (iSKUs) into AutoCount. The plugin
             does that only when somebody uses its screens. A list older than the newest item, or older than
             rule.source_max_age_days, cannot show the newest links: the job then says that it cannot know and
             asks for a refresh. It never says "nothing missing" from an old list.

An item leaves the list when it is on auto-sync. One that drops out for another reason (its link to SiteGiant
is gone, or the item is inactive or no longer a stock item) is told once by name, never dropped in silence.

Safety contract (docs/autocount2-automation/auto_sync_list_runbook.md):

* Read-only: fixed SELECT texts, pinned by SHA-256 in the tests and shown by `check-settings`. No AutoCount
  sign-in and no write to any table, the plugin's least of all: the tick is made in Unicart+ by a person.
* Settings checks, login check (never sa), connection, lock file, file writer and email POST are the hourly
  stock export's own (autocount_stock_balance_hourly), unchanged. SQL Server shows this job under that
  export's application name.
* A failed run changes neither the list nor the memory: the last good list stays, with its date. The status
  file says that the run failed, and the daily health check reads it.
* Email (off by default): one xb.ac2.auto_sync_list_email.v1 event to an n8n webhook, only when there is something
  to tell. An item counts as told only after the email was sent.

pyodbc is imported only inside the export's SqlServerSource, so the tests run without it.
"""

import argparse
import copy
import hashlib
import http.client
import json
import re
import sys
import time
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import autocount_stock_balance_hourly as stock  # noqa: E402
from autocount_stock_extract import sanitize_error  # noqa: E402

ConfigError = stock.ConfigError
RunFailure = stock.RunFailure

JOB = "auto_sync_list"
EXIT_OK = 0
EXIT_FAILED = 1

LIST_NAME = "auto_sync_list.json"
LIST_SCHEMA = "xb.ac2.auto_sync_list.v1"
STATUS_NAME = stock.LAST_RUN_STATUS_NAME
STATUS_SCHEMA = "xb.ac2.auto_sync_list_status.v1"
STATE_NAME = "auto_sync_state.json"
STATE_SCHEMA = "xb.ac2.auto_sync_state.v1"
EVENT_SCHEMA = "xb.ac2.auto_sync_list_email.v1"
EVENT_NAME = "ac2_auto_sync_list"
USER_AGENT = "xb-ac2-auto-sync-list/1"

CODE_OK = "ok"
FAILURE_EMPTY = "source_empty"
FAILURE_STATE = "state_unreadable"
FAILURE_DELIVERY = "delivery_failed"
FAILURE_CLASSES = (
    stock.FAILURE_CONFIG, stock.FAILURE_TIMEZONE, stock.FAILURE_ALREADY_RUNNING, stock.FAILURE_STALE_LOCK,
    stock.FAILURE_IDENTITY, stock.FAILURE_CREDENTIAL, stock.FAILURE_LOCK_TIMEOUT, stock.FAILURE_UOM,
    stock.FAILURE_SOURCE, FAILURE_EMPTY, FAILURE_STATE, stock.FAILURE_WRITE, FAILURE_DELIVERY, stock.FAILURE_INTERNAL,
)

# What happened to the email. Every value but the first two means that something was not told.
EMAIL_SENT = "sent"
EMAIL_NOTHING = "nothing_to_tell"
EMAIL_DISABLED = "disabled"
EMAIL_NO_SEND = "no_send"
EMAIL_FAILED = "send_failed"
EMAIL_NO_SECRET = "secret_unavailable"
EMAIL_ERROR = "error"
EMAIL_RUN_FAILED = "run_failed"
EMAIL_CODES = (
    EMAIL_SENT, EMAIL_NOTHING, EMAIL_DISABLED, EMAIL_NO_SEND, EMAIL_FAILED, EMAIL_NO_SECRET, EMAIL_ERROR, EMAIL_RUN_FAILED,
)

IN_STOCK, NO_STOCK, NO_ITEM = PARTS = ("in_stock", "no_stock", "no_item")
TODO_TICK, TODO_IMPORT = "tick_auto_sync", "import_item"
SOURCE_FRESH, SOURCE_OLD, SOURCE_UNKNOWN = SOURCE_STATES = ("fresh", "old", "unknown")
OLDER_THAN_ITEM, OLDER_THAN_LIMIT = SOURCE_REASONS = ("older_than_newest_item", "older_than_limit")
LEFT_REASONS = ("link_gone", "item_inactive", "not_a_stock_item")

MAX_NAMED = 20  # rows per table in the email (the sender's limit is 25, and up to two rows count the rest)
MAX_TEXT = 200
TIME_RE = re.compile(r"\A([01]\d|2[0-3]):([0-5]\d)\Z")

# ---------------------------------------------------------------------------------------------
# SQL. Fixed strings without any parameter. Stock comes from the hourly export's own balance read.
# ---------------------------------------------------------------------------------------------

ITEM_QUERY = """SELECT
    i.ItemCode,
    i.Description,
    i.UDF_StockColour AS StockColour,
    i.UDF_StockSize AS StockSize,
    i.IsActive,
    i.StockControl,
    i.CreatedTimeStamp
FROM dbo.Item AS i"""
# The SiteGiant products that the plugin knows. Its column LastSyncTime is blank on every row (22 Dec 2026).
LINK_QUERY = "SELECT s.iSKU FROM dbo.TD_SG_ISku AS s"
AUTO_SYNC_QUERY = "SELECT a.ItemCode, a.IsActive FROM dbo.TD_SG_AutoSyncItem AS a"
# So SQL Server itself says when that list was last written, on the server's clock like CreatedTimeStamp. It
# forgets this when it restarts: then the job uses the time that it remembered (see judge_source).
LINK_WRITTEN_QUERY = (
    "SELECT MAX(u.last_user_update) AS LastWritten FROM sys.dm_db_index_usage_stats AS u "
    "WHERE u.database_id = DB_ID() AND u.object_id = OBJECT_ID(N'dbo.TD_SG_ISku')"
)
QUERIES = {
    "identity": stock.IDENTITY_QUERY, "sql_time": stock.SQL_TIME_QUERY, "balances": stock.BALANCE_QUERY,
    "multi_uom": stock.MULTI_UOM_QUERY, "items": ITEM_QUERY, "links": LINK_QUERY, "auto_sync": AUTO_SYNC_QUERY,
    "links_written": LINK_WRITTEN_QUERY,
}


def queries_sha256():
    return {name: stock.query_sha256(text) for name, text in sorted(QUERIES.items())}


# ---------------------------------------------------------------------------------------------
# Settings: this job's own few, the rest checked by the hourly export's validate_settings
# ---------------------------------------------------------------------------------------------

SETTING_KEYS = ("timezone", "schedule", "source", "identity", "read", "output", "rule", "alert")
OWN_KEYS = {"schedule": ("run_time", "logon_type"), "output": ("archive_root", "delivery_root"),
            "rule": ("source_max_age_days", "repeat_days")}
# The hourly export knows these two; here they would do nothing.
UNUSED_KEYS = {"source": ("sync_registration_time_column",), "alert": ("repeat_hours",)}


def validate_settings(raw):
    """The complete settings, or ConfigError naming the setting (never its value)."""
    if not isinstance(raw, dict):
        raise ConfigError("settings must be a JSON object")
    unknown = [stock._safe_key(key) for key in sorted(set(raw) - set(SETTING_KEYS))]
    for section, value in raw.items():
        if section == "timezone" or section not in SETTING_KEYS:
            continue
        if not isinstance(value, dict):
            raise ConfigError("%s must be an object" % section)
        extra = set(value) - set(OWN_KEYS[section]) if section in OWN_KEYS else set(value) & set(UNUSED_KEYS.get(section, ()))
        unknown += ["%s.%s" % (section, stock._safe_key(key)) for key in sorted(extra)]
    if unknown:
        raise ConfigError("unknown setting(s): " + ", ".join(unknown))
    schedule = {"run_time": "06:50", "logon_type": "S4U", **raw.get("schedule", {})}
    if not isinstance(schedule["run_time"], str) or not TIME_RE.match(schedule["run_time"]):
        raise ConfigError("schedule.run_time must be HH:MM")
    rule = {"source_max_age_days": 7, "repeat_days": 7, **raw.get("rule", {})}
    stock._require_int(rule["source_max_age_days"], "rule.source_max_age_days", 1, 60)
    stock._require_int(rule["repeat_days"], "rule.repeat_days", 1, 60)
    if not raw.get("output", {}).get("delivery_root"):
        raise ConfigError("output.delivery_root is required")
    shared = {key: copy.deepcopy(raw[key]) for key in ("timezone", "source", "identity", "read", "output", "alert") if key in raw}
    shared["schedule"] = {"logon_type": schedule["logon_type"]}
    return {"schedule": schedule, "rule": rule, "stock": stock.validate_settings(shared)}


def settings_sha256(settings):
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------------


def read_book(source, settings, environ=None, sleep=time.sleep):
    """Login check, then every read on that one connection. A lock timeout tries again."""
    read = settings["stock"]["read"]
    for attempt in range(1, read["max_attempts"] + 1):
        if attempt > 1:
            sleep(read["retry_backoff_seconds"])
        try:
            with source.open_session() as session:
                stock.check_identity(session.read_identity(), settings["stock"], environ)
                book = {
                    "now": session.read_sql_time().replace(tzinfo=None),
                    # The write time first: a refresh during the read must not make the older rows look new.
                    "links_written": session._fetch_dicts(LINK_WRITTEN_QUERY)[0]["LastWritten"],
                    "links": [row["iSKU"] for row in session._fetch_dicts(LINK_QUERY)],
                    "auto_sync": [row["ItemCode"] for row in session._fetch_dicts(AUTO_SYNC_QUERY)
                                  if stock._clean(row["IsActive"]) == "T"],
                    "items": session._fetch_dicts(ITEM_QUERY),
                    "balances": session.read_balances(),
                }
                guard = stock.check_uom_guard(book["balances"], session.read_multi_uom_item_count())
        except stock.SourceLockTimeout:
            continue
        except stock.CredentialUnavailableError as exc:
            raise RunFailure(stock.FAILURE_CREDENTIAL, "The SQL login password could not be read") from exc
        except stock.SourceReadError as exc:
            raise RunFailure(stock.FAILURE_SOURCE, sanitize_error(str(exc))) from exc
        if guard["result"] != "pass":
            raise RunFailure(stock.FAILURE_UOM, "Stock is kept in more than one unit, so pieces cannot be added up")
        for name in ("links", "auto_sync", "items"):
            if not book[name]:
                raise RunFailure(FAILURE_EMPTY, "The read of %s gave no rows" % name)
        return book
    raise RunFailure(stock.FAILURE_LOCK_TIMEOUT, "Lock timeout on every attempt")


# ---------------------------------------------------------------------------------------------
# The rules (pure)
# ---------------------------------------------------------------------------------------------


class Book:
    """The day's reads, joined by item code. Capitals and spaces at the ends of a code do not matter, except
    between items whose codes differ in nothing else: those must match exactly."""

    def __init__(self, book):
        codes = [stock._clean(row["ItemCode"]) for row in book["items"]]
        folds = Counter(code.casefold() for code in codes)
        self._twins = {fold for fold, count in folds.items() if count > 1}
        self.items = {self.key(code): dict(row, ItemCode=code) for code, row in zip(codes, book["items"])}
        self.links = {self.key(code): stock._clean(code) for code in book["links"] if stock._clean(code)}
        self.auto_sync = {self.key(code) for code in book["auto_sync"]}
        self.places = {}
        for row in book["balances"]:
            pieces = stock.to_decimal(row["BalQty"])
            if pieces > 0:
                place = {"location": stock._clean(row["Location"]), "name": stock._clean(row["LocationDescription"]),
                         "pieces": number(pieces)}
                self.places.setdefault(self.key(row["ItemCode"]), []).append(place)

    def key(self, code):
        code = stock._clean(code)
        return code if code.casefold() in self._twins else code.casefold()

    def is_live(self, key):
        item = self.items.get(key)
        return item is not None and stock._clean(item["IsActive"]) == "T" and stock._clean(item["StockControl"]) == "T"

    def open_entries(self):
        """{key: entry} of every link that still needs somebody."""
        found = {}
        for key, link in self.links.items():
            if key not in self.items:
                found[key] = {"code": link, "part": NO_ITEM, "todo": TODO_IMPORT}
            elif self.is_live(key) and key not in self.auto_sync:
                item = self.items[key]
                places = sorted(self.places.get(key, []), key=lambda place: (-place["pieces"], place["location"]))
                found[key] = {
                    "code": item["ItemCode"], "part": IN_STOCK if places else NO_STOCK, "todo": TODO_TICK,
                    "name": stock._clean(item["Description"]), "size": stock._clean(item["StockSize"]),
                    "colour": stock._clean(item["StockColour"]), "pieces": number(sum(p["pieces"] for p in places)),
                    "places": places,
                }
        return found

    def left_reason(self, key):
        """Why an item that was on the list and is not any more dropped out, or None when it is on auto-sync."""
        if key in self.auto_sync:
            return None
        if key not in self.links:
            return "link_gone"
        return "item_inactive" if stock._clean(self.items[key]["IsActive"]) != "T" else "not_a_stock_item"

    def newest_item(self, now):
        """When the newest live stock item was made. A time after the server's own clock is no use."""
        times = [item["CreatedTimeStamp"] for key, item in self.items.items() if self.is_live(key)]
        return max((made for made in times if isinstance(made, datetime) and made <= now), default=None)


def number(value):
    return int(value) if value == int(value) else float(value)


def minute(value):
    return None if value is None else value.strftime("%Y-%m-%dT%H:%M")


def judge_source(written, remembered, newest, now, max_age_days):
    """How far the plugin's own list can be trusted.

    SQL Server forgets the write time when it restarts. Then the remembered time counts: the list is at least that
    new, so at worst the job asks for a refresh too early, and never takes an old list for a new one.
    """
    times = [value for value in (written, remembered) if isinstance(value, datetime)]
    written = max(times, default=None)
    reasons = []
    if written is not None:
        if newest is not None and written < newest:
            reasons.append(OLDER_THAN_ITEM)
        if now - written > timedelta(days=max_age_days):
            reasons.append(OLDER_THAN_LIMIT)
    state = SOURCE_UNKNOWN if written is None else SOURCE_OLD if reasons else SOURCE_FRESH
    return {"state": state, "reasons": reasons, "written": written, "written_at": minute(written), "newest_item_at": minute(newest)}


def due(told_on, today, repeat_days):
    return told_on is None or (today - date.fromisoformat(told_on)).days >= repeat_days


def merge(entries, state, book, today):
    """Today's entries with their memory: since when each is open and when each part of it was told.

    On the very first run there is no "since last time": what stands without stock or without an item that day is a
    number, never named as new. Items with stock are always named. Returns (entries, those that dropped out)."""
    first_run = state is None
    before = {} if first_run else {book.key(old["code"]): old for old in state["open"]}
    for key, entry in entries.items():
        old = before.get(key, {"first_seen": today.isoformat(), "told": {}})
        entry.update(first_seen=old["first_seen"], told=dict(old["told"]))
        if first_run and entry["part"] != IN_STOCK:
            entry["told"][entry["part"]] = today.isoformat()
    # Not told yet from an earlier run, unless the item is back on the list or on auto-sync since then.
    left = [] if first_run else [row for row in state["left"] if book.key(row["code"]) not in {*entries, *book.auto_sync}]
    for key, old in before.items():
        reason = None if key in entries else book.left_reason(key)
        # A product that never had an AutoCount item and is gone from SiteGiant needs nobody.
        if reason and not (reason == "link_gone" and old["part"] == NO_ITEM):
            left.append({"code": old["code"], "name": old["name"], "reason": reason})
    return entries, left


def plan_email(entries, left, source, source_told, today, repeat_days):
    """What today's email has to say; None when there is nothing to tell.

    Named: items with stock that were never told, or not for repeat_days; and what is new since the last email.
    More items with stock than fit stay untold, so the next day's email names them."""
    rows = sorted(entries.values(), key=lambda e: (-(e.get("pieces") or 0), e["code"]))
    stocked = [e for e in rows if e["part"] == IN_STOCK]
    due_stock = [e for e in stocked if due(e["told"].get(IN_STOCK), today, repeat_days)]
    # An item that was told while it had stock is not new when the last piece is sold.
    new_empty = [e for e in rows if e["part"] == NO_STOCK and not (e["told"].get(NO_STOCK) or e["told"].get(IN_STOCK))]
    new_links = [e for e in rows if e["part"] == NO_ITEM and not e["told"].get(NO_ITEM)]
    ask_refresh = source["state"] != SOURCE_FRESH and due(source_told, today, repeat_days)
    if not (due_stock or new_empty or new_links or left or ask_refresh):
        return None
    return {"in_stock": due_stock[:MAX_NAMED], "in_stock_waiting": len(due_stock[MAX_NAMED:]),
            "in_stock_told": len(stocked) - len(due_stock), "no_stock": new_empty, "no_item": new_links, "left": left}


def mark_told(plan, state, today):
    """The memory after an email that was sent."""
    for part in PARTS:
        for entry in plan[part]:
            entry["told"][part] = today.isoformat()
    state["left"] = []
    if state["source_state"] != SOURCE_FRESH:
        state["source_told"] = today.isoformat()


def count_parts(entries):
    counts = Counter(entry["part"] for entry in entries.values())
    pieces = sum(entry["pieces"] for entry in entries.values() if entry["part"] == IN_STOCK)
    return {**{part: counts[part] for part in PARTS}, "pieces": number(pieces)}


# ---------------------------------------------------------------------------------------------
# Files: the memory (this server only), the list and the status (Drive)
# ---------------------------------------------------------------------------------------------


def load_state(path):
    """The memory of the last good run; None when there never was one. A damaged file stops the run: starting
    again from nothing would call every open item old news."""
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise RunFailure(FAILURE_STATE, "The memory file cannot be read") from exc
    try:
        if state["schema"] != STATE_SCHEMA:
            raise ValueError("schema")
        for value in (state["list_of"], state["source_told"]):
            if value is not None:
                date.fromisoformat(value)
        if state["source_written"] is not None:
            datetime.fromisoformat(state["source_written"])
        for entry in state["open"]:
            date.fromisoformat(entry["first_seen"])
            for part, told_on in entry["told"].items():
                date.fromisoformat(told_on)
                PARTS.index(part)
            if entry["part"] not in PARTS or not isinstance(entry["code"], str) or not isinstance(entry["name"], str):
                raise ValueError("entry")
        if not all(set(row) == {"code", "name", "reason"} for row in state["left"]):
            raise ValueError("left")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise RunFailure(FAILURE_STATE, "The memory file is damaged") from exc
    return state


def save_state(path, state, entries, run_id):
    state["open"] = [{"code": e["code"], "name": e.get("name", ""), "part": e["part"], "first_seen": e["first_seen"], "told": e["told"]}
                     for _, e in sorted(entries.items())]
    stock.replace_atomic(path, stock.json_bytes(state), run_id[:8])


def build_list(run_id, read_at, entries, left, source, book):
    """The result file (runbook, "The list file"). A later job reads this, so its keys are a contract."""
    def rows(*parts):
        chosen = [e for e in entries.values() if e["part"] in parts]
        chosen.sort(key=lambda e: (PARTS.index(e["part"]), -(e.get("pieces") or 0), e["code"]))
        return [{key: value for key, value in e.items() if key != "told"} for e in chosen]

    return {
        "schema": LIST_SCHEMA, "run_id": run_id, "read_at": read_at.isoformat(timespec="seconds"),
        "list_of": read_at.date().isoformat(),
        # False: the source is old, so an item that is not on this list may still need auto-sync.
        "complete": source["state"] == SOURCE_FRESH,
        "source": {key: source[key] for key in ("state", "reasons", "written_at", "newest_item_at")},
        "counts": {**count_parts(entries), "linked": len(book.links), "on_auto_sync": len(book.auto_sync)},
        "items": rows(IN_STOCK, NO_STOCK), "without_item": rows(NO_ITEM), "left": left,
    }


# ---------------------------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------------------------


def build_event(run_id, today, plan, source, counts):
    """The closed event for n8n: codes, names, pieces and places of items. No customer, price or path."""
    def text(value):
        return value[:MAX_TEXT]

    def label(entry):
        """Name, then the colour and size that it does not say itself as a word of its own."""
        extra = [part for part in (entry["colour"], entry["size"])
                 if part and not re.search(r"(?<!\w)%s(?!\w)" % re.escape(part), entry["name"], re.IGNORECASE)]
        return text(", ".join([entry["name"] or entry["code"]] + extra))

    return {
        "schema": EVENT_SCHEMA, "event": EVENT_NAME, "run_id": run_id, "list_of": today.isoformat(), "counts": counts,
        "source": {key: source[key] for key in ("state", "reasons", "written_at")},
        "in_stock": [{"code": text(e["code"]), "name": label(e), "pieces": e["pieces"],
                      "where": text(", ".join("%s %s" % (p["location"], p["pieces"]) for p in e["places"]))} for e in plan["in_stock"]],
        "in_stock_waiting": plan["in_stock_waiting"], "in_stock_told": plan["in_stock_told"],
        "no_stock": [{"code": text(e["code"]), "name": label(e)} for e in plan["no_stock"][:MAX_NAMED]],
        "no_stock_more": len(plan["no_stock"][MAX_NAMED:]),
        "no_item": [text(e["code"]) for e in plan["no_item"][:MAX_NAMED]], "no_item_more": len(plan["no_item"][MAX_NAMED:]),
        "left": [dict(row, code=text(row["code"]), name=text(row["name"])) for row in plan["left"][:MAX_NAMED]], "left_more": len(plan["left"][MAX_NAMED:]),
    }


def send_email(alert, make_event, send, environ=None, transport=None, credential_reader=None):
    """At most one POST. The email code; never the address, the secret or the text. Never raises."""
    try:
        secret = stock.read_alert_secret(alert, environ, credential_reader) if alert["webhook_enabled"] else None
        if alert["webhook_enabled"] and secret is None:
            return EMAIL_NO_SECRET  # also on a day without news, so a lost secret shows before it matters
        if make_event is None:
            return EMAIL_NOTHING
        if not send:
            return EMAIL_NO_SEND
        if not alert["webhook_enabled"]:
            return EMAIL_DISABLED
        body = json.dumps(make_event(), ensure_ascii=True).encode("ascii")
        headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, alert["auth_header_name"]: secret}
        try:
            answer = (transport or stock.post_alert)(alert["webhook_url"], headers, body, alert["timeout_seconds"])
        except (OSError, ValueError, http.client.HTTPException):
            return EMAIL_FAILED
        return EMAIL_SENT if (stock._http_status(answer) or 0) // 100 == 2 else EMAIL_FAILED
    except Exception:  # noqa: BLE001 - a fault in the email must not lose the list.
        return EMAIL_ERROR


# ---------------------------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------------------------


def make_list(settings, result, send, source, environ, clock, sleep, transport, credential_reader):
    """One locked run. Fills ``result`` as it goes, so a failure keeps what was already true."""
    shared = settings["stock"]
    archive, delivery = Path(shared["output"]["archive_root"]), Path(shared["output"]["delivery_root"])
    run_id, state_path = result["run_id"], archive / STATE_NAME
    state = load_state(state_path)
    result["list_of"] = state and state["list_of"]
    book_rows = read_book(source or stock.SqlServerSource(shared, credential_reader or stock.read_credential_password),
                          settings, environ, sleep)
    read_at = stock._now(stock.load_zone(shared["timezone"]), clock)
    today, book = read_at.date(), Book(book_rows)
    remembered = state and state["source_written"] and datetime.fromisoformat(state["source_written"])
    judged = judge_source(book_rows["links_written"], remembered, book.newest_item(book_rows["now"]), book_rows["now"],
                          settings["rule"]["source_max_age_days"])
    entries, left = merge(book.open_entries(), state, book, today)
    counts = count_parts(entries)
    result.update(source=judged["state"], counts=counts)

    try:
        stock.publish_verified(delivery / LIST_NAME, stock.json_bytes(build_list(run_id, read_at, entries, left, judged, book)), run_id[:8])
        result["list_of"] = today.isoformat()
    except OSError:
        result.update(code=FAILURE_DELIVERY, message="The list could not be written to the Drive folder")

    source_told = None if state is None or judged["state"] == SOURCE_FRESH else state["source_told"]
    memory = {"schema": STATE_SCHEMA, "list_of": result["list_of"], "source_state": judged["state"], "source_told": source_told,
              "source_written": judged["written"] and judged["written"].isoformat(), "left": left}
    try:
        # Before the email: when the memory cannot be written, the same email would go out every day.
        save_state(state_path, memory, entries, run_id)
    except OSError as exc:
        raise RunFailure(stock.FAILURE_WRITE, "The memory file could not be written, so no email was sent") from exc
    plan = plan_email(entries, left, judged, source_told, today, settings["rule"]["repeat_days"])
    result["email"] = send_email(shared["alert"], plan and (lambda: build_event(run_id, today, plan, judged, counts)), send,
                                 environ, transport, credential_reader)
    if result["email"] == EMAIL_SENT:
        mark_told(plan, memory, today)
        try:
            save_state(state_path, memory, entries, run_id)
        except OSError as exc:
            raise RunFailure(stock.FAILURE_WRITE, "The email went out, but the memory could not be written: it may come again") from exc


def run(settings, send=True, source=None, environ=None, clock=None, sleep=time.sleep, transport=None, credential_reader=None):
    """One run: read, judge, write the list, email what is due, write the status. Returns the result."""
    shared = settings["stock"]
    zone, run_id = stock.load_zone(shared["timezone"]), uuid.uuid4().hex
    result = {"job": JOB, "run_id": run_id, "code": CODE_OK, "message": None, "list_of": None, "email": EMAIL_RUN_FAILED,
              "source": None, "counts": None, "warnings": []}
    archive, lock = Path(shared["output"]["archive_root"]), None
    try:
        try:
            archive.mkdir(parents=True, exist_ok=True)
            lock = stock.acquire_lock(archive, run_id, stock._now(zone, clock), result["warnings"])
        except OSError as exc:
            raise RunFailure(stock.FAILURE_WRITE, "The work folder cannot be written") from exc
        make_list(settings, result, send, source, environ, clock, sleep, transport, credential_reader)
    except RunFailure as exc:
        result.update(code=exc.failure_class, message=sanitize_error(str(exc)))
    except Exception:  # noqa: BLE001 - recorded as a code, never a traceback with item data.
        result.update(code=stock.FAILURE_INTERNAL, message="Unexpected error")
    result["exit"] = EXIT_OK if result["code"] == CODE_OK else EXIT_FAILED
    try:
        # The run that holds the lock writes the status; a second one must not report over it.
        if result["code"] != stock.FAILURE_ALREADY_RUNNING:
            publish_status(settings, result, stock._now(zone, clock))
    except OSError:
        result.update(exit=EXIT_FAILED, message=result["message"] or "The status file could not be written")
        if result["code"] == CODE_OK:
            result["code"] = FAILURE_DELIVERY
    finally:
        if lock is not None:
            stock.release_lock(lock, run_id)
    return result


def publish_status(settings, result, finished):
    """Codes, days and counts only: the daily health check reads this file (AutoSyncListRules)."""
    counts = result["counts"] or {}
    status = {"schema": STATUS_SCHEMA, "finished_at": finished.isoformat(timespec="seconds"), "code": result["code"], "exit": result["exit"],
              "list_of": result["list_of"], "email": result["email"], "source": result["source"], **{part: counts.get(part) for part in PARTS}}
    path = Path(settings["stock"]["output"]["delivery_root"]) / STATUS_NAME
    stock.publish_verified(path, stock.json_bytes(status), result["run_id"][:8])


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------


def main(argv=None, **hooks):
    parser = argparse.ArgumentParser(description="Daily read-only list of AutoCount items that need auto-sync (#546).")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-settings", help="Check the settings only (reads no data).")
    check.add_argument("--config", required=True)
    once = sub.add_parser("run", help="Make today's list and email what is due.")
    once.add_argument("--config", required=True)
    once.add_argument("--no-send", action="store_true", help="Make the list, never email. Nothing counts as told.")
    args = parser.parse_args(argv)
    try:
        settings = validate_settings(stock.load_settings_file(args.config))
    except ConfigError as exc:
        _print({"code": exc.failure_class, "message": "Settings invalid: %s" % exc})
        return EXIT_FAILED
    if args.command == "check-settings":
        shared = settings["stock"]
        _print({"status": "valid", "auth_mode": shared["identity"]["auth_mode"], "scheduled_logon_type": settings["schedule"]["logon_type"],
                "run_time": settings["schedule"]["run_time"], "alert_enabled": shared["alert"]["webhook_enabled"],
                "rule": settings["rule"], "settings_sha256": settings_sha256(settings), "queries_sha256": queries_sha256()})
        return EXIT_OK
    result = run(settings, send=not args.no_send, **hooks)
    _print(result)
    return result["exit"]


def _print(payload):
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


if __name__ == "__main__":
    sys.exit(main())
