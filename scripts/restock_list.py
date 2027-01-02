"""Hourly restock list, and the Monday restock email (#292 rows 31, 73, 93, 94, 95).

Runs on the server PC as the scheduled task \\XB\\XB-RestockList, every hour at :15. Staff type reorder levels in the
stock master sheet: one for the total and one for each place that wants its own. Each run

  1. reads the filled levels through the n8n workflow `Reorder Levels - Read` (the item code column and the level
     columns, found by their exact header text; no other column is ever asked for),
  2. reads the hourly AutoCount files that Google Drive for desktop delivers: latest_manifest.json,
     stock_item_index.json.gz, purchase_orders_manifest.json and purchase_orders_open.json.gz,
  3. works out, for every size with a level, whether it is low and whether to move stock or to order,
  4. writes restock_list.json (`xb.restock_list.v1`) into the list folder, where the restock page reads it.

On Monday the same list becomes one email (`xb.restock_weekly.v1`), posted to the loopback n8n webhook of
`Stock Issues Monthly - Send`. The job tries from 08:15 and the 12:15 run is the last one that tries by itself. If the
check still fails then, it posts one held event instead, and n8n raises one alert.

When anything is missing, old, damaged or does not add up, nothing is written: the last good list stays, with its
time on it. A sheet cell that is not a usable level loses only that one level and is named by its row.

Commands:
  check-settings --config FILE             validate the settings file only
  check --config FILE [--write-event FILE] read and check, print the verdict; writes no list, posts no email
  run --config FILE                        the scheduled run
  run --email --config FILE                by hand: send this week's email now, on any day up to Sunday

Exit codes: 0 the list is written and no email or alert is owed; 1 held, list not written, or an email or alert did
not go out; 2 settings invalid; 3 internal error (no detail printed); 4 the list is written, but the job did not run
when Monday's email was due, so it did not go out (the daily health check tells the owner).

Units only: no price or cost is in the files or asked of the sheet. Python never sends email.
Standard library only. Shares its settings, checks and posting with scripts/sales_weekly.py.
Docs: docs/restock_list.md
"""

import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import uuid
from collections import defaultdict, namedtuple
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import sleep as _sleep

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sales_weekly as sw  # noqa: E402

SETTINGS_SCHEMA = "xb.restock_list.settings.v1"
LIST_SCHEMA = "xb.restock_list.v1"
EVENT_SCHEMA = "xb.restock_weekly.v1"
STATE_SCHEMA = "xb.restock_list.state.v1"
RECORD_SCHEMA = "xb.restock_weekly.record.v1"
REQUEST_SCHEMA = "xb.reorder_levels.request.v1"
ANSWER_SCHEMA = "xb.reorder_levels.v1"

# The hourly export's files (scripts/autocount_stock_balance_hourly.py, scripts/autocount_purchase_orders.py).
STOCK_MANIFEST = "latest_manifest.json"
STOCK_FILE, STOCK_FILE_SCHEMA = "stock_item_index.json.gz", "xb.ac2.stock_item_index"
ORDERS_MANIFEST, ORDERS_MANIFEST_SCHEMA = "purchase_orders_manifest.json", "xb.ac2.purchase_orders_manifest"
ORDERS_FILE, ORDERS_FILE_SCHEMA = "purchase_orders_open.json.gz", "xb.ac2.purchase_orders_open"
# The parts of an item's whole name: the same as NAME_PARTS in dashboards/sales_margin_desk/top_sellers.js (see one_item).
NAME_PARTS = ("description", "brand", "style_code", "style_name", "gender", "size", "size_raw", "colour")

LIST_FILE = "restock_list.json"
STATE_FILE = "restock_list_state.json"
STATE_WEEKS_KEPT = 12
STALE_AFTER_MINUTES = 180  # after this the page says that the list is old
USER_AGENT = "xb-restock-list/1"

KIND = "RESTOCK_WEEKLY"
HOLD_CODES = (sw.HOLD_FILES_MISSING, sw.HOLD_STALE, sw.HOLD_UNREADABLE, sw.HOLD_TIE_OUT, sw.HOLD_REPORT_INVALID)
HELD_PARTS = ("stock", "orders", "levels", "state", "report")
FIRST_TRY, LAST_TRY = time(8, 15), time(12, 15)
EXIT_MONDAY_MISSED = 4  # beside the exit codes of sales_weekly; scripts/xb_daily_health.py reads it from the task

SETTINGS_KEYS = {"schema", "stock_folder", "list_folder", "record_dir", "max_age_minutes", "way_days",
                 "consignment_groups", "total", "places", "levels", "send"}
TOTAL = "total"  # the key of the total level, beside the place ids
ITEM_HEADER = "ItemCode"
LEVEL_HEADER_RE = re.compile(r"^Reorder Level: [\x21-\x7E][\x20-\x7E]{0,59}$")  # the reader refuses any other column
PLACE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,19}$")
MAX_LABEL = 30
READER_REASON_RE = re.compile(r"^LEVELS_[A-Z_]{1,40}$")
CLOCK_MINUTES = 5  # how far two clocks may differ

MAX_LEVEL = 99999
# Day numbers of 1 Jan 2000 to 31 Dec 2099: a date typed into a number cell arrives as one of these.
DATE_NUMBERS = range(36526, 73051)
DATE_TEXT_RE = re.compile(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}|\d.*\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|"
                          r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b.*\d", re.IGNORECASE)
COLUMN_EMPTIED = "column_emptied"
ROW_REASONS = ("no_item_code", "not_in_autocount", "consignment", "part_units", "two_levels")
# Every reason a level is not used, in the words of the email and the page.
REASON_WORDS = {
    "not_whole_number": "the level is not a whole number",
    "below_zero": "the level is below zero",
    "too_large": "the level is over 99,999",
    "looks_like_date": "the level looks like a date",
    "sheet_error": "the level is a formula error",
    "no_item_code": "there is a level but no item code",
    "not_in_autocount": "the item code is not an active item in AutoCount",
    "consignment": "a consignment item is not watched",
    "part_units": "AutoCount shows part of a unit for this item, in stock or on order",
    "two_levels": "another row has a different level for this item",
    COLUMN_EMPTIED: "the column had levels last week and has none now",
}

EMAIL_ROWS = 20      # in each table, the last one saying how many more
EMAIL_PROBLEMS = 10  # the same
MAX_ITEM, MAX_SUB = 60, 200
ORDER_NEW, ORDER_WAITING, MOVE = "Order, nothing on order yet", "Order, already on order", "Move stock"
BY_PLACE, PLEASE_FIX = "By place", "Please fix in the stock master sheet"
NO_LEVELS = "No levels typed yet"
FULL_LIST = "The full list is on the restock page."
NOTES = ("The total is the main store, the shops, online and goods on the way. Wholesale is not in it.",
         "A place without a level is not watched. A place is never asked to give stock it needs for its own level.")
# What notice_fault can find (docs/restock_list.md, "The email checks itself").
NOTICE_FAULTS = ("price_or_cost", "blank_figure", "status", "by_place", "above_level", "counts", "sender_check")
MONEY_RE = re.compile(r"\b(?:prices?|priced|costs?|margins?|profits?|discounts?|sgd)\b|\$", re.IGNORECASE)
FIGURE_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})*$")

# One place of the settings. `header`: its level column, None when the place has no level of its own.
Place = namedtuple("Place", "id label code header in_total gives on_the_way")
Levels = namedtuple("Levels", "read_at rows")                       # rows: [sheet row, code cell, level cells...]
# units: {code: {location code: quantity}}; moved: {(code, location code): last movement day or None}
Stock = namedtuple("Stock", "as_of run_id items locations units moved")
# One item under several AutoCount codes. lead: {code: the first of its codes}; codes: {first code: all of them}.
Joined = namedtuple("Joined", "stock on_order lead codes")
Problem = namedtuple("Problem", "row place code reason")
EmailRow = namedtuple("EmailRow", "label sub_start sizes stock level more new")


class Hold(sw.Hold):
    """A held run: hold code, part, and for the printed line one more closed reason."""

    def __init__(self, code, part, reason=None):
        super().__init__(code, part)
        self.reason = reason


def _need(condition, code, part, reason=None):
    if not condition:
        raise Hold(code, part, reason)


def monday_of(day):
    return day - timedelta(days=day.weekday())


def counted(number, noun):
    return "%s %s%s" % (sw.qty_text(number), noun, "" if number == 1 else "s")


# --------------------------------------------------------------------------------------------- #
# Settings (real place names, AutoCount codes and column headers live only there)
# --------------------------------------------------------------------------------------------- #

def _label_ok(value):
    return isinstance(value, str) and value.strip() != "" and len(value) <= MAX_LABEL and sw.ascii_text(value, MAX_LABEL) == value


def _header_ok(value):
    return isinstance(value, str) and LEVEL_HEADER_RE.fullmatch(value) is not None and value == value.rstrip()


def parse_places(raw, total_header):
    code = "settings_places_invalid"
    sw._require(isinstance(raw, list) and all(isinstance(p, dict) and set(p) == set(Place._fields) for p in raw), code)
    places = [Place(**p) for p in raw]
    for p in places:
        sw._require(isinstance(p.id, str) and PLACE_ID_RE.fullmatch(p.id) is not None and p.id != TOTAL and _label_ok(p.label),
                    code)
        sw._require(isinstance(p.code, str) and p.code.strip() == p.code != "" and sw.PLACEHOLDER not in p.code, code)
        sw._require(p.header is None or _header_ok(p.header), code)
        sw._require(all(isinstance(v, bool) for v in (p.in_total, p.gives, p.on_the_way)), code)
        # Goods on the way belong to no place yet: no level of their own, and nobody can be asked for them.
        sw._require(not p.on_the_way or (p.header is None and not p.gives), code)
    headers = [total_header, *(p.header for p in places if p.header)]
    for values in ([p.id for p in places], [p.label for p in places], [p.code for p in places], headers):
        sw._require(len(values) == len(set(values)), code)
    sw._require(len(headers) > 1 and sum(p.on_the_way for p in places) <= 1, code)
    return places


def parse_settings(raw):
    """Check every value; raise sw.SettingsError with a closed code on the first problem."""
    sw._require(isinstance(raw, dict), "settings_not_object")
    sw._require(set(raw) - {"_comment"} == SETTINGS_KEYS, "settings_keys")
    sw._require(raw["schema"] == SETTINGS_SCHEMA, "settings_schema")
    s = {key: sw._folder(raw[key], "settings_%s_invalid" % key) for key in ("stock_folder", "list_folder", "record_dir")}
    # Both hold business figures: never inside the (public) repository clone.
    sw._require(not sw._inside_repo(s["record_dir"]) and not sw._inside_repo(s["list_folder"]), "settings_folder_inside_repo")
    for key, low, high in (("max_age_minutes", 15, 180), ("way_days", 0, 90)):
        sw._require(sw._int_in(raw[key], low, high), "settings_%s_invalid" % key)
        s[key] = raw[key]
    groups = raw["consignment_groups"]
    sw._require(isinstance(groups, list) and all(isinstance(g, str) and g.strip() and sw.PLACEHOLDER not in g for g in groups),
                "settings_consignment_groups_invalid")
    s["consignment_groups"] = frozenset(groups)
    total = raw["total"]
    sw._require(isinstance(total, dict) and set(total) == {"label", "header"} and _label_ok(total["label"])
                and _header_ok(total["header"]), "settings_total_invalid")
    s["total"] = dict(total)
    s["places"] = parse_places(raw["places"], total["header"])
    levels = raw["levels"]
    sw._require(isinstance(levels, dict) and set(levels) == sw.SEND_KEYS - {"enabled"}, "settings_send_keys")
    # Two Google answers take longer than a local post, so the reader has its own time limit.
    sw._require(sw._int_in(levels["timeout_seconds"], 10, 120), "settings_levels_timeout_invalid")
    s["levels"] = dict(sw.parse_send(dict(levels, enabled=True, timeout_seconds=30)), timeout_seconds=levels["timeout_seconds"])
    s["send"] = sw.parse_send(raw["send"])
    return s


def load_settings(path):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise sw.SettingsError("settings_unreadable") from None
    return parse_settings(raw)


def level_columns(settings):
    """[(key, header)] in the order they are asked for: the total, then each place with its own level."""
    return [(TOTAL, settings["total"]["header"]), *((p.id, p.header) for p in settings["places"] if p.header)]


# --------------------------------------------------------------------------------------------- #
# The levels, through the n8n reader
# --------------------------------------------------------------------------------------------- #

def read_levels(settings, run_id, now, *, fetcher=sw.fetch_answer, cred_reader=sw.read_credential_secret):
    """The filled rows of the level columns, or Hold. The answer must be the one to exactly this request."""
    part, hook = "levels", settings["levels"]
    headers = [header for _, header in level_columns(settings)]
    request = {"schema": REQUEST_SCHEMA, "run_id": run_id, "item_header": ITEM_HEADER, "level_headers": headers}
    try:
        secret = cred_reader(hook["secret_credential_target"])
    except Exception:  # noqa: BLE001 - any credential failure is one closed reason
        raise Hold(sw.HOLD_FILES_MISSING, part, "secret_unavailable") from None
    sent = {"Content-Type": "application/json", "User-Agent": USER_AGENT, hook["auth_header_name"]: secret}
    try:
        status, data = fetcher(hook["webhook_url"], sent, json.dumps(request).encode("ascii"), hook["timeout_seconds"])
    except (OSError, http.client.HTTPException):  # no answer, or one that breaks off
        raise Hold(sw.HOLD_FILES_MISSING, part) from None
    try:
        answer = json.loads(data.decode("utf-8"))
    except ValueError:
        answer = None
    if status != 200:
        reason = answer.get("reason") if isinstance(answer, dict) else None
        known = isinstance(reason, str) and READER_REASON_RE.fullmatch(reason) is not None
        # 422: the sheet is not as expected. 400: this job asked wrongly. Anything else: no reader, or no Google.
        raise Hold(sw.HOLD_UNREADABLE if status in (400, 422) else sw.HOLD_FILES_MISSING, part, reason if known else None)
    _need(isinstance(answer, dict) and set(answer) == {"ok", "schema", "run_id", "read_at", "headers", "rows"}
          and answer["ok"] is True and answer["schema"] == ANSWER_SCHEMA and answer["run_id"] == run_id
          and answer["headers"] == [ITEM_HEADER, *headers] and isinstance(answer["rows"], list), sw.HOLD_UNREADABLE, part)
    try:
        read_at = datetime.fromisoformat(answer["read_at"].replace("Z", "+00:00"))
        read_at = read_at.astimezone(sw.SGT).replace(tzinfo=None, microsecond=0)
    except (AttributeError, TypeError, ValueError):
        raise Hold(sw.HOLD_UNREADABLE, part) from None
    _need(abs(read_at - now) <= timedelta(minutes=2 * CLOCK_MINUTES), sw.HOLD_UNREADABLE, part)
    before = 1
    for row in answer["rows"]:
        _need(isinstance(row, list) and len(row) == 2 + len(headers) and sw._int_in(row[0], before + 1, 10 ** 7),
              sw.HOLD_UNREADABLE, part)
        before = row[0]
    return Levels(read_at, answer["rows"])


def read_level(value):
    """(level, None) for a usable cell, (None, None) for an empty one, else (None, reason). The sheet's own rule may
    miss a pasted value or a row added later, so every cell is checked again here."""
    if value is None:
        return None, None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None, None
        if text.startswith("#"):
            return None, "sheet_error"
        if re.fullmatch(r"-?[0-9]{1,15}", text) is None:
            return None, "looks_like_date" if DATE_TEXT_RE.search(text) else "not_whole_number"
        value = int(text)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, "not_whole_number"
    if value < 0:
        return None, "below_zero"
    if value >= DATE_NUMBERS.start and value < DATE_NUMBERS.stop:
        return None, "looks_like_date"
    if value > MAX_LEVEL:
        return None, "too_large"
    if value != int(value):
        return None, "not_whole_number"
    return int(value), None


def item_code(value):
    """The code as text. A code that arrives as a number keeps its digits; lost leading zeros are never guessed."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


# --------------------------------------------------------------------------------------------- #
# The hourly AutoCount files
# --------------------------------------------------------------------------------------------- #

def _load(part, read, *args):
    """A shared reader's result; its Hold names this job's part instead of "files"."""
    try:
        return read(*args)
    except sw.Hold as hold:
        raise Hold(hold.code, part) from None


def _published(folder, name, entry, part):
    """The checked bytes of one gzipped file, as JSON."""
    _need(isinstance(entry, dict) and isinstance(entry.get("sha256"), str), sw.HOLD_UNREADABLE, part)
    data = _load(part, sw._read_bytes, folder / name)
    _need(hashlib.sha256(data).hexdigest() == entry["sha256"], sw.HOLD_TIE_OUT, part)
    return _load(part, sw._json, _load(part, sw.gunzip, data))


def _table(payload, name, part):
    """The rows of a table as dicts by its own field list. Missing or uneven rows hold the run."""
    fields, rows = payload.get("%s_fields" % name), payload.get({"item": "items"}.get(name, name))
    _need(isinstance(fields, list) and all(isinstance(f, str) for f in fields) and isinstance(rows, list)
          and all(isinstance(r, list) and len(r) == len(fields) for r in rows), sw.HOLD_UNREADABLE, part)
    return fields, rows


def _is_quantity(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read_stock(settings, now):
    """The hour's stock, or Hold: a finished export, fresh, matching its manifest, with every place known to it."""
    part, folder = "stock", Path(settings["stock_folder"])
    manifest = _load(part, sw._json, _load(part, sw._read_bytes, folder / STOCK_MANIFEST))
    entry = manifest.get("item_index")
    # The exporter keeps the file of an earlier hour when a run or this one file failed.
    _need(manifest.get("status") == "success" and isinstance(entry, dict) and entry.get("status") in ("built", "published"),
          sw.HOLD_FILES_MISSING, part)
    try:
        as_of = datetime.fromisoformat(manifest["as_of_local"]).astimezone(sw.SGT).replace(tzinfo=None)
    except (KeyError, TypeError, ValueError):
        raise Hold(sw.HOLD_UNREADABLE, part) from None
    _need(-timedelta(minutes=CLOCK_MINUTES) <= now - as_of <= timedelta(minutes=settings["max_age_minutes"]), sw.HOLD_STALE, part)
    payload = _published(folder, STOCK_FILE, entry, part)
    _need(payload.get("schema") == STOCK_FILE_SCHEMA and payload.get("schema_version") == 1, sw.HOLD_UNREADABLE, part)
    _need(payload.get("run_id") == manifest.get("run_id"), sw.HOLD_TIE_OUT, part)
    fields, rows = _table(payload, "item", part)
    wanted = {"code", "description", "group", "brand", "active", "size", "size_raw", "size_order", "length", "gender",
              "colour", "style_code", "style_name", "excluded"}
    _need(wanted <= set(fields), sw.HOLD_UNREADABLE, part)
    items = [dict(zip(fields, row)) for row in rows]
    by_code = {item["code"]: item for item in items if isinstance(item["code"], str)}
    _need(len(by_code) == len(items), sw.HOLD_UNREADABLE, part)
    stock_fields, stock_rows = _table(payload, "stock", part)
    locations = payload.get("locations")
    _need(stock_fields == ["item", "location", "qty", "last_movement"] and isinstance(locations, list), sw.HOLD_UNREADABLE, part)
    units, moved = defaultdict(dict), {}
    for item, location, qty, last in stock_rows:
        _need(sw._int_in(item, 0, len(items) - 1) and sw._int_in(location, 0, len(locations) - 1) and _is_quantity(qty),
              sw.HOLD_UNREADABLE, part)
        code, place = items[item]["code"], locations[location]
        _need(place not in units[code], sw.HOLD_UNREADABLE, part)
        units[code][place] = qty
        try:
            moved[code, place] = date.fromisoformat(last) if last is not None else None
        except (TypeError, ValueError):
            raise Hold(sw.HOLD_UNREADABLE, part) from None
    counts = payload.get("counts")
    _need(isinstance(counts, dict) and (counts.get("items"), counts.get("stock_keys")) == (len(items), len(stock_rows)),
          sw.HOLD_TIE_OUT, part)
    # A code AutoCount does not have would quietly read as an empty place.
    _need({p.code for p in settings["places"]} <= set(locations), sw.HOLD_UNREADABLE, part, "place_code_unknown")
    return Stock(as_of, manifest.get("run_id"), by_code, locations, units, moved)


def read_on_order(settings, run_id):
    """{item code: units still to come on open orders}, from the same AutoCount run as the stock."""
    part, folder = "orders", Path(settings["stock_folder"])
    manifest = _load(part, sw._json, _load(part, sw._read_bytes, folder / ORDERS_MANIFEST))
    _need(manifest.get("schema") == ORDERS_MANIFEST_SCHEMA, sw.HOLD_UNREADABLE, part)
    files = manifest.get("files")
    _need(manifest.get("status") == "published" and isinstance(files, list) and len(files) == 1
          and isinstance(files[0], dict) and files[0].get("name") == ORDERS_FILE, sw.HOLD_FILES_MISSING, part)
    payload = _published(folder, ORDERS_FILE, files[0], part)
    _need(payload.get("schema") == ORDERS_FILE_SCHEMA and payload.get("schema_version") == 1, sw.HOLD_UNREADABLE, part)
    _need(manifest.get("run_id") == payload.get("run_id") == run_id, sw.HOLD_TIE_OUT, part)
    order_fields, orders = _table(payload, "orders", part)
    line_fields, lines = _table(payload, "lines", part)
    _need({"key", "state"} <= set(order_fields) and {"order", "item", "ordered", "received"} <= set(line_fields),
          sw.HOLD_UNREADABLE, part)
    state = {order["key"]: order["state"] for order in (dict(zip(order_fields, row)) for row in orders)}
    on_order = defaultdict(int)
    for line in (dict(zip(line_fields, row)) for row in lines):
        _need(line["order"] in state and isinstance(line["item"], str) and _is_quantity(line["ordered"])
              and _is_quantity(line["received"]), sw.HOLD_UNREADABLE, part)
        if state[line["order"]] == "open":
            on_order[line["item"]] += max(0, line["ordered"] - line["received"])
    counts = payload.get("counts")
    _need(isinstance(counts, dict) and counts.get("order_items") == len(lines), sw.HOLD_TIE_OUT, part)
    return on_order


# --------------------------------------------------------------------------------------------- #
# One item under an old and a new code (pure, #292 row 310)
# --------------------------------------------------------------------------------------------- #

def item_name(item):
    """The whole name of an item to compare, or "" when a part of it is blank or only AutoCount's filler.

    The same rule as itemName in dashboards/sales_margin_desk/top_sellers.js; tests/test_restock_list.py holds both to it.
    """
    parts = [str(item[part] or "").strip() for part in NAME_PARTS]
    if any(not re.search(r"[^\s\-_.,/]", part) or part.upper() == "DEFAULT" for part in parts):
        return ""
    return "\x01".join([*parts, str(item["length"] or "").strip()])


def one_item(settings, stock, on_order):
    """The stock and the open orders with the codes of one item added up under the first of them.

    A vendor changes the code of an item now and then, and staff pick either one. Nobody keeps a list: codes whose whole
    name is the same, letter by letter, are one item. Consignment stock is not ours, so those codes never join.
    """
    by_name = defaultdict(list)
    for code, item in sorted(stock.items.items(), key=lambda pair: (pair[0].strip().upper(), pair[0])):
        name = item_name(item)
        if name and item["excluded"] is False and item["group"] not in settings["consignment_groups"]:
            by_name[name].append(code)
    joined = {codes[0]: codes for codes in by_name.values() if len(codes) > 1}
    items, units, moved, coming = dict(stock.items), dict(stock.units), dict(stock.moved), dict(on_order)
    for first, codes in joined.items():
        # Watched while AutoCount has one of its codes active: the old one is often switched off.
        items[first] = {**stock.items[first], "active": any(stock.items[c]["active"] is True for c in codes)}
        places = {place for c in codes for place in stock.units.get(c, {})}
        units[first] = {place: sum(stock.units.get(c, {}).get(place, 0) for c in codes) for place in places}
        for place in places:      # when goods last moved there: of the codes that have some there now
            days = [stock.moved.get((c, place)) for c in codes if stock.units.get(c, {}).get(place)]
            moved[first, place] = max((d for d in days if d), default=None)
        coming[first] = sum(on_order.get(c, 0) for c in codes)
    return Joined(stock._replace(items=items, units=units, moved=moved), coming,
                  {c: first for first, codes in joined.items() for c in codes}, joined)


# --------------------------------------------------------------------------------------------- #
# The rule (pure): one size at a time
# --------------------------------------------------------------------------------------------- #

def judge(places, units, levels, way_is_recent):
    """What one size needs. `units` {place id: units}, `levels` {TOTAL or place id: level}; a missing level is not watched.

    A place is low at or below its own level and needs enough to be one above it. Each low place gets one answer:
    `on_the_way`, `move` (others can spare enough) or `order`. The place that needs least goes first, so that most
    places are helped, and the same units are never promised twice in a `move`. A giver keeps one more than its own level.
    `can_move_now` of an `order` promises nothing: it is for that place by itself, so two places can show the same units.
    """
    have = {p.id: units.get(p.id, 0) for p in places}
    stock = sum(have[p.id] for p in places if p.in_total)
    total_low = TOTAL in levels and stock <= levels[TOTAL]
    answers, low = {}, []
    for n, p in enumerate(q for q in places if q.header):
        if p.id not in levels:
            answers[p.id] = {"state": "not_watched"}
            continue
        answers[p.id] = {"state": "fine"}
        if have[p.id] <= levels[p.id]:
            low.append((levels[p.id] + 1 - have[p.id], n, p.id))
    way = sum(max(0, have[p.id]) for p in places if p.on_the_way) if way_is_recent else 0
    give = {p.id: max(0, have[p.id] - (levels[p.id] + 1 if p.id in levels else 0)) for p in places if p.gives}
    for need, _, place in sorted(low):
        can = sum(give.values())
        if need <= way:
            way -= need
            answers[place]["state"] = "on_the_way"
        elif need <= way + can:
            answers[place] = {"state": "move", "can_spare": {g: n for g, n in give.items() if n}}
            left, way = need - way, 0
            for giver in give:  # in the order of the settings: the main store first
                take = min(left, give[giver])
                give[giver] -= take
                left -= take
        else:
            answers[place] = {"state": "order", "can_move_now": can}
    helpless = [p for p, a in answers.items() if a["state"] == "order"]
    return {"stock": stock, "total_low": total_low, "places": answers, "to_order": TOTAL if total_low else (helpless or None)}


# --------------------------------------------------------------------------------------------- #
# The list (pure): xb.restock_list.v1
# --------------------------------------------------------------------------------------------- #

def _whole_units(settings, code, stock, on_order):
    """False when a place of the settings, or an open order, has part of a unit: the rule counts whole ones only."""
    units = stock.units.get(code, {})
    return all(float(n).is_integer() for n in (on_order.get(code, 0), *(units.get(p.code, 0) for p in settings["places"])))


def usable_levels(settings, rows, joined):
    """({item code: {TOTAL or place id: level}}, problems): every cell checked, every one that is not used named.

    A level typed at any code of an item counts for the item, under its first code."""
    stock, on_order = joined.stock, joined.on_order
    keys = [key for key, _ in level_columns(settings)]
    levels, clashes, problems = {}, set(), []
    for row in rows:
        code = item_code(row[1])
        found = {}
        for key, cell in zip(keys, row[2:]):
            level, reason = read_level(cell)
            if reason:
                problems.append(Problem(row[0], key, code or None, reason))
            elif level is not None:
                found[key] = level
        if not found:
            continue
        first = joined.lead.get(code, code)
        item = stock.items.get(first)
        if not code:
            problems.append(Problem(row[0], None, None, "no_item_code"))
        elif item is None or item["active"] is not True or item["excluded"] is not False:
            problems.append(Problem(row[0], None, code, "not_in_autocount"))
        elif item["group"] in settings["consignment_groups"]:
            problems.append(Problem(row[0], None, code, "consignment"))
        elif not _whole_units(settings, first, stock, on_order):
            problems.append(Problem(row[0], None, code, "part_units"))
        else:
            mine = levels.setdefault(first, {})
            for key, level in found.items():
                if mine.setdefault(key, level) != level:
                    clashes.add((first, key))
                    problems.append(Problem(row[0], key, code, "two_levels"))
    for code, key in clashes:
        del levels[code][key]
    return {code: mine for code, mine in levels.items() if mine}, problems


def emptied_columns(settings, rows, filled, today):
    """The columns without one filled cell now that had levels last week. `filled`: {key: the last Monday seen filled}."""
    since = (monday_of(today) - timedelta(days=7)).isoformat()
    return [Problem(None, key, None, COLUMN_EMPTIED) for n, (key, _) in enumerate(level_columns(settings), 2)
            if filled.get(key, "") >= since and all(item_code(row[n]) == "" for row in rows)]


def _shown(*names):
    """The first name with something left in plain letters: the email can show nothing else."""
    return next((n for n in names if isinstance(n, str) and sw.ascii_text(n, MAX_ITEM)), None)


def _size_label(item):
    size = item["size"] or (item["size_raw"] if (item["size_raw"] or "").upper() != "DEFAULT" else None)
    return " ".join(str(v) for v in (size, item["length"]) if v) or None


def item_key(size):
    """What counts as one item: a style in one colour. A size without a style code in AutoCount stands on its own."""
    return (size["brand"], size["style"], size["name"], size["colour"]) if size["style"] else (size["code"],)


def is_low(size):
    return size["total"]["low"] or any(a not in ("not_watched", "fine") for a in size["answer"].values())


def _size_entry(settings, code, levels, joined, today):
    stock, on_order = joined.stock, joined.on_order
    places, item = settings["places"], stock.items[code]
    units = {p.id: int(stock.units.get(code, {}).get(p.code, 0)) for p in places}  # whole: usable_levels has checked
    way = [stock.moved.get((code, p.code)) for p in places if p.on_the_way]
    recent = bool(way) and way[0] is not None and (today - way[0]).days <= settings["way_days"]
    result = judge(places, units, levels, recent)
    answers = result["places"]
    return {
        "code": code, "codes": joined.codes.get(code, [code]), "name": _shown(item["style_name"], item["description"], code) or code, "brand": item["brand"] or "",
        "style": item["style_code"] or "", "colour": item["colour"] or "", "size": _size_label(item),
        "size_order": item["size_order"], "levels": levels, "units": units,
        "total": {"stock": result["stock"], "level": levels.get(TOTAL), "low": result["total_low"]},
        "answer": {place: a["state"] for place, a in answers.items()},
        "can_spare": {place: a["can_spare"] for place, a in answers.items() if "can_spare" in a},
        "can_move_now": {place: a["can_move_now"] for place, a in answers.items() if "can_move_now" in a},
        "to_order": result["to_order"], "on_order": int(on_order.get(code, 0)), "count_needed": any(n < 0 for n in units.values()),
    }


def _counts(sizes, places, problems):
    def both(name, chosen):
        return {name + "_sizes": len(chosen), name + "_items": len({item_key(s) for s in chosen})}

    to_order = [s for s in sizes if s["to_order"]]
    by_place = {}
    for p in places:
        if p.header:
            answers = [s["answer"][p.id] for s in sizes]
            by_place[p.id] = {"watched": sum(a != "not_watched" for a in answers),
                              "low": sum(a in ("on_the_way", "move", "order") for a in answers),
                              **{state: answers.count(state) for state in ("on_the_way", "move", "order")}}
    return {"sizes": len(sizes), "items": len({item_key(s) for s in sizes}), **both("low", [s for s in sizes if is_low(s)]),
            **both("to_order", to_order), **both("nothing_on_order", [s for s in to_order if not s["on_order"]]),
            **both("to_move", [s for s in sizes if "move" in s["answer"].values()]),
            "problems": len(problems), "places": by_place}


def _iso(moment):
    return moment.isoformat(timespec="seconds") + "+08:00"


def build_list(settings, levels, stock, on_order, now, run_id, filled):
    """The list file: every size with a usable level, and every cell that could not be used."""
    joined = one_item(settings, stock, on_order)
    watched, problems = usable_levels(settings, levels.rows, joined)
    # No usable level at all is a wiped column or the wrong tab, never "nothing to do".
    _need(watched, sw.HOLD_UNREADABLE, "levels", "no_levels")
    problems = emptied_columns(settings, levels.rows, filled, now.date()) + problems
    sizes = [_size_entry(settings, code, mine, joined, now.date()) for code, mine in watched.items()]
    sizes.sort(key=lambda s: (s["name"], s["colour"], s["size_order"] is None, s["size_order"] or 0, s["code"]))
    places = settings["places"]
    return {
        "schema": LIST_SCHEMA, "run_id": run_id, "built_at": _iso(now), "stock_as_of": _iso(stock.as_of),
        "levels_read_at": _iso(levels.read_at), "stale_after_minutes": STALE_AFTER_MINUTES,
        "total_label": settings["total"]["label"],
        "places": [{"id": p.id, "label": p.label, "in_total": p.in_total, "watchable": p.header is not None, "gives": p.gives,
                    "on_the_way": p.on_the_way} for p in places],
        "counts": _counts(sizes, places, problems), "sizes": sizes, "problems": [p._asdict() for p in problems],
    }


def _put_back(path, data):
    """The last good list again, after a write that did not end well."""
    try:
        if path.read_bytes() != data:
            path.write_bytes(data)
    except OSError:
        pass  # the caller tries again, and says so when nothing helps


def write_list(folder, payload):
    """True when the file reads back as written; otherwise the last good list is put back. It is written over in place:
    Google Drive keeps a stray copy of a file that a rename replaces. A moment's lock by Drive is waited out. A last
    list that still cannot be read at the last try is lost anyway, so the new one is then written without a copy."""
    path = Path(folder) / LIST_FILE
    data = json.dumps(payload, separators=(",", ":")).encode("ascii")
    before, written = None, False
    for wait in (1, 3, 0):
        try:
            if before is None:
                try:
                    before = path.read_bytes() if path.exists() else b""
                except OSError:
                    if wait:
                        raise
            with open(path, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            written = path.read_bytes() == data
        except OSError:
            pass
        finally:  # also when the run itself is stopped here
            if before and not written:
                _put_back(path, before)
        if written:
            return True
        _sleep(wait)
    return False


# --------------------------------------------------------------------------------------------- #
# The Monday email (pure)
# --------------------------------------------------------------------------------------------- #

def low_keys(payload):
    """What was low, for next week's "New" tags: "<code>|<total or place>", for each code of an item."""
    return sorted(["%s|%s" % (code, TOTAL) for s in payload["sizes"] if s["total"]["low"] for code in s["codes"]]
                  + ["%s|%s" % (code, place) for s in payload["sizes"] for place, answer in s["answer"].items()
                     if answer not in ("not_watched", "fine") for code in s["codes"]])


def item_label(size):
    """"Trail Jacket, Black" within 60 characters; a long name is cut, never the colour."""
    colour = sw.ascii_text(size["colour"], 20)
    name = sw.ascii_text(size["name"], MAX_ITEM - (len(colour) + 2 if colour else 0))
    return "%s, %s" % (name, colour) if colour else name


def labels_of(payload):
    return {TOTAL: payload["total_label"], **{p["id"]: p["label"] for p in payload["places"]}}


def _figures(payload, size, target):
    """(stock, level, a count below zero is in it) of one size, for the total or for one place."""
    if target == TOTAL:
        below_zero = any(size["units"][p["id"]] < 0 for p in payload["places"] if p["in_total"])
        return size["total"]["stock"], size["total"]["level"], below_zero
    return size["units"][target], size["levels"][target], size["units"][target] < 0


def _targets(size, heading):
    """What one size is listed for in one table: the total, or each place. Low in total is said once, under the total."""
    if heading == MOVE:
        return [place for place, answer in size["answer"].items() if answer == "move"]
    if not size["to_order"] or (size["on_order"] > 0) != (heading == ORDER_WAITING):
        return []
    return [TOTAL] if size["to_order"] == TOTAL else size["to_order"]


def email_rows(payload, heading, low_last_week):
    """One table's rows: an item in one colour and what it is low for. The least covered comes first."""
    labels = labels_of(payload)
    groups = defaultdict(list)
    for size in payload["sizes"]:
        for target in _targets(size, heading):
            groups[item_key(size), target].append(size)
    rows = []
    for (_, target), sizes in groups.items():
        parts, spare, stock, level = [], defaultdict(int), 0, 0
        for size in sizes:
            have, limit, below_zero = _figures(payload, size, target)
            stock, level = stock + have, level + limit
            for giver, n in size["can_spare"].get(target, {}).items():
                spare[giver] += n
            more = (["%s on order" % sw.qty_text(size["on_order"])] if heading == ORDER_WAITING else []) + (
                ["count needed"] if below_zero else [])
            label = sw.ascii_text(size["size"] or "", 24)
            parts.append("%s%s of %s%s" % (label + " " if label else "", sw.qty_text(have), sw.qty_text(limit),
                                           " (%s)" % ", ".join(more) if more else ""))
        start = labels[target]
        if heading == MOVE:
            start = "To %s, from %s" % (start, ", ".join("%s %s" % (labels[g], sw.qty_text(n)) for g, n in spare.items()))
        more = {ORDER_NEW: [], ORDER_WAITING: [sum(s["on_order"] for s in sizes)], MOVE: [sum(spare.values())]}[heading]
        new = low_last_week is not None and not any("%s|%s" % (code, target) in low_last_week for s in sizes for code in s["codes"])
        rows.append(EmailRow(item_label(sizes[0]), start, parts, stock, level, more, new))
    return sorted(rows, key=lambda r: (Decimal(r.stock) / (r.level + 1), r.label, r.sub_start))


def _sub(row):
    """"Example shop: S 0 of 9; M 5 of 17", as many sizes as fit, then how many more."""
    for shown in range(len(row.sizes), 0, -1):
        rest = len(row.sizes) - shown
        text = "%s: %s" % (row.sub_start, "; ".join(row.sizes[:shown] + (["and %s" % counted(rest, "more size")] if rest else [])))
        if len(text) <= MAX_SUB:
            return text
    return sw.ascii_text("%s: %s" % (row.sub_start, counted(len(row.sizes), "size")), MAX_SUB)


def _section(heading, rows, intro, last_column):
    columns = [sw._col("Item", "left"), sw._col("Stock"), sw._col("Level")] + ([sw._col(last_column)] if last_column else [])
    cut = len(rows) > EMAIL_ROWS
    out = []
    for row in rows[:EMAIL_ROWS - 1] if cut else rows:
        cells = [row.label] + [sw.qty_text(n) for n in (row.stock, row.level, *row.more)]
        out.append(dict({"cells": cells, "sub": _sub(row)}, **({"tag": "New"} if row.new else {})))
    if cut:
        out.append({"cells": ["And %d more on the restock page" % (len(rows) - EMAIL_ROWS + 1)] + [""] * (len(columns) - 1),
                    "style": "muted"})
    return sw._table(heading, columns, out, intro)


def _place_section(payload):
    rows = []
    for place in payload["places"]:
        if place["watchable"]:
            c = payload["counts"]["places"][place["id"]]
            sub = counted(c["watched"], "size") + " watched" if c["watched"] else NO_LEVELS
            if c["on_the_way"]:
                sub += ", %s on the way" % sw.qty_text(c["on_the_way"])
            rows.append({"cells": [place["label"], *(sw.qty_text(c[k]) for k in ("low", "move", "order"))], "sub": sub})
    return sw._table(BY_PLACE, [sw._col("Place", "left"), sw._col("Low"), sw._col("Move"), sw._col("Order")], rows,
                     "Sizes at or below the place's own level.")


def problem_line(problem, labels):
    """"Row 12, Example shop: the level is not a whole number"."""
    where = ["Row %s" % problem["row"]] if problem["row"] else []
    where += [labels[problem["place"]]] if problem["place"] else []
    return "%s: %s" % (", ".join(where), REASON_WORDS[problem["reason"]])


def _fix_section(payload):
    lines = [problem_line(p, labels_of(payload)) for p in payload["problems"]]
    if len(lines) > EMAIL_PROBLEMS:
        lines[EMAIL_PROBLEMS - 1:] = ["And %d more, all on the restock page" % (len(lines) - EMAIL_PROBLEMS + 1)]
    return {"heading": PLEASE_FIX, "kind": "bullets", "columns": [], "rows": [{"cells": [line]} for line in lines]}


def subject_text(day, to_order, to_move, low):
    """`to_order` and `to_move` count items; an item whose low sizes are all on order already is not "to order"."""
    if to_order or to_move:
        text = "%d to order, %d to move" % (to_order, to_move)
    else:
        text = "nothing new to order or move" if low else "nothing is low"
    return "%s %d: %s" % (sw.short_day(day), day.year, text)


def _email_lines(report):
    """The text-only fallback: the headline, the first table with its small print, what to fix, and the notes."""
    first, out = report["sections"][0], [report["headline"]]
    labels = [c["label"] for c in first["columns"]]
    out.append("## " + first["heading"])
    for row in first["rows"]:
        parts = [("%s %s" % (label, cell) if n else cell) for n, (label, cell) in enumerate(zip(labels, row["cells"])) if cell]
        out.append(sw.ascii_text("- " + "; ".join(parts + ([row["sub"]] if "sub" in row else [])), 180))
    for section in report["sections"][1:]:
        if section["kind"] == "bullets":
            out += ["## " + section["heading"], *("- " + row["cells"][0] for row in section["rows"])]
    return out + ["## Notes", *("- " + note for note in report["notes"])]


def build_notice(payload, day, low_last_week=None):
    """The email of the list, for the run's day. `low_last_week`: last week's low_keys, None when no email went."""
    counts = payload["counts"]
    known = None if low_last_week is None else set(low_last_week)
    tables = [(ORDER_NEW, "Stock is at or below the level, and moving stock does not solve it.", None),
              (ORDER_WAITING, None, "On order"), (MOVE, "The place is low, and another place can spare enough.", "Can spare")]
    rows = {heading: email_rows(payload, heading, known) for heading, _, _ in tables}
    cut = any(len(r) > EMAIL_ROWS for r in rows.values())
    sections = [_section(heading, rows[heading], intro, column) for heading, intro, column in tables if rows[heading]]
    sections.append(_place_section(payload))
    if payload["problems"]:
        sections.append(_fix_section(payload))
    to_order, to_move, low = counts["nothing_on_order_items"], counts["to_move_items"], counts["low_items"]
    steps = ["Order the first list."] * bool(to_order) + ["Move what the Move stock list shows."] * bool(to_move) + [FULL_LIST] * cut
    if low:
        headline = "%s of the %s on the list %s low (%s of %s)." % (
            sw.qty_text(low), counted(counts["items"], "item"), "is" if low == 1 else "are", sw.qty_text(counts["low_sizes"]),
            counted(counts["sizes"], "size"))
    else:
        headline = "None of the %s on the list is low." % counted(counts["items"], "item")
    as_of = datetime.fromisoformat(payload["stock_as_of"])
    title = subject_text(day, to_order, to_move, low)
    report = {"title": title, "status": _status(payload, cut),
              "period": "Stock at %s, %s - units - AutoCount" % (as_of.strftime("%H:%M"), sw.day_label(as_of)),
              "headline": headline, "kpis": [], "sections": sections, "notes": list(NOTES)}
    if steps:
        report["next"] = " ".join(steps)
    return {"kind": KIND, "ref": "week:%s" % monday_of(day).isoformat(), "short": title, "lines": _email_lines(report),
            "report": report}


def _status(payload, cut):
    if cut or any(p["reason"] == COLUMN_EMPTIED for p in payload["problems"]):
        return "WARN"
    return "TO DO" if payload["counts"]["nothing_on_order_items"] or payload["counts"]["to_move_items"] else "OK"


def _number(text):
    return int(text.replace(",", ""))


def notice_fault(notice, payload):
    """"" when the built email keeps every rule of the runbook, else the first broken one (NOTICE_FAULTS).

    It counts again from the sizes themselves and reads the figures back from the finished text, so a mistake in
    building the email cannot also hide it here.
    """
    report, sizes = notice["report"], payload["sizes"]
    sections = {s["heading"]: s for s in report["sections"]}
    tables = {h: sections[h]["rows"] for h in (ORDER_NEW, ORDER_WAITING, MOVE) if h in sections}
    places = sections.get(BY_PLACE, {"rows": []})["rows"]
    # Every text of ours. Item names, sizes and place names are not: a price tag may be an item.
    fixed = [notice["short"], *notice["lines"][:1], *report["notes"],
             *(report.get(k, "") for k in ("title", "period", "headline", "next")),
             *(text for s in report["sections"] for text in (s["heading"], s.get("intro", ""), *(c["label"] for c in s["columns"]))),
             *(row.get("sub", "") for row in places)]
    if any(MONEY_RE.search(text) for text in fixed):
        return "price_or_cost"
    shown = {h: [r for r in rows if r.get("style") != "muted"] for h, rows in tables.items()}
    for row in [*(r for rows in shown.values() for r in rows), *places]:
        if not all(FIGURE_RE.fullmatch(cell) for cell in row["cells"][1:]):
            return "blank_figure"
    if any(_number(r["cells"][1]) > _number(r["cells"][2]) for rows in shown.values() for r in rows):
        return "above_level"

    # What must be listed: {table: {(item, what it is low for)}}.
    due = {h: set() for h in (ORDER_NEW, ORDER_WAITING, MOVE)}
    for s in sizes:
        if s["to_order"]:
            for target in [s["to_order"]] if isinstance(s["to_order"], str) else s["to_order"]:
                due[ORDER_WAITING if s["on_order"] else ORDER_NEW].add((item_key(s), target))
        due[MOVE] |= {(item_key(s), place) for place, answer in s["answer"].items() if answer == "move"}
    cut = any(len(rows) > EMAIL_ROWS for rows in due.values())
    emptied = any(p["reason"] == COLUMN_EMPTIED for p in payload["problems"])
    wanted = "WARN" if cut or emptied else "TO DO" if due[ORDER_NEW] or due[MOVE] else "OK"
    if report.get("status") != wanted:
        return "status"

    watchable = [p for p in payload["places"] if p["watchable"]]
    if [r["cells"][0] for r in places] != [p["label"] for p in watchable]:
        return "by_place"
    for place, row in zip(watchable, places):
        answers = [s["answer"][place["id"]] for s in sizes]
        low, move, order = map(_number, row["cells"][1:])
        way = re.search(r", ([\d,]+) on the way$", row.get("sub", ""))
        if (low != move + order + (_number(way.group(1)) if way else 0)
                or (low, move, order) != (sum(a not in ("not_watched", "fine") for a in answers), answers.count("move"),
                                          answers.count("order"))):
            return "by_place"

    for heading, rows in due.items():
        listed = len(shown.get(heading, []))
        if listed != (EMAIL_ROWS - 1 if len(rows) > EMAIL_ROWS else len(rows)):
            return "counts"
    items = [len({item for item, _ in due[h]}) for h in (ORDER_NEW, MOVE)]
    said = re.search(r": (\d+) to order, (\d+) to move$", notice["short"])
    if notice["short"] != report["title"] or (list(map(int, said.groups())) if said else [0, 0]) != items:
        return "counts"
    if not said and notice["short"].endswith(": nothing is low") == any(is_low(s) for s in sizes):
        return "counts"
    return "sender_check" if sw.notice_problem(notice, (KIND,)) else ""


# --------------------------------------------------------------------------------------------- #
# What was sent: the job's own record
# --------------------------------------------------------------------------------------------- #

class Record:
    """The state file. `weeks`: per Monday when the email went, when the last try was, and the alert that is owed or
    went. `filled`: when each level column last had levels. `listed`: what last week's email called low.
    `sending_since`: the first run by itself with sending on, None while it is off."""

    WEEK_KEYS = {"sent", "last_try", "alert"}
    ALERT_KEYS = {"code", "part", "posted"}

    def __init__(self, folder):
        self.path = Path(folder) / STATE_FILE
        self.weeks, self.filled, self.listed, self.sending_since = {}, {}, None, None

    @classmethod
    def load(cls, folder):
        """The record, a new one when there is no file yet, or Hold when the file cannot be trusted."""
        record = cls(folder)
        if not record.path.exists():
            return record
        try:
            state = json.loads(record.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise Hold(sw.HOLD_UNREADABLE, "state") from None
        good = isinstance(state, dict) and state.get("schema") == STATE_SCHEMA and isinstance(state.get("filled"), dict)
        weeks, listed = (state.get("weeks"), state.get("listed")) if good else (None, None)
        _need(isinstance(weeks, dict) and all(cls._week_ok(w) for w in weeks.values())
              and (listed is None or (isinstance(listed, dict) and set(listed) == {"week", "keys"})), sw.HOLD_UNREADABLE, "state")
        record.weeks, record.filled, record.listed = weeks, state["filled"], listed
        try:
            since = state.get("sending_since")
            record.sending_since = since and datetime.fromisoformat(since)
        except (TypeError, ValueError):
            raise Hold(sw.HOLD_UNREADABLE, "state") from None
        return record

    @classmethod
    def _week_ok(cls, week):
        return isinstance(week, dict) and set(week) == cls.WEEK_KEYS and (
            week["alert"] is None or (isinstance(week["alert"], dict) and set(week["alert"]) == cls.ALERT_KEYS))

    def week(self, monday):
        return self.weeks.setdefault(monday.isoformat(), {"sent": None, "last_try": None, "alert": None})

    def note_sending(self, now, enabled):
        """Called by every run by itself, so that a Monday before the job was switched on is never a missed one."""
        self.sending_since = (self.sending_since or now) if enabled else None

    def low_last_week(self, monday):
        """None when last week had no email: then nothing can be called new."""
        last = (monday - timedelta(days=7)).isoformat()
        return self.listed["keys"] if self.listed and self.listed["week"] == last else None

    def save(self):
        weeks = {w: self.weeks[w] for w in sorted(self.weeks)[-STATE_WEEKS_KEPT:]}
        since = self.sending_since.isoformat() if self.sending_since else None
        sw._write_json_atomic(self.path, {"schema": STATE_SCHEMA, "weeks": weeks, "filled": self.filled, "listed": self.listed,
                                          "sending_since": since})


# --------------------------------------------------------------------------------------------- #
# One run
# --------------------------------------------------------------------------------------------- #

class RestockRun:
    """One run: build the list and write it, then see to the week's email. The email rules (docs/restock_list.md):

    Monday 08:15 to 11:15   a check or a send that fails is tried again the next hour
    the 12:15 run           the last try. The check fails: one alert. The send fails: no alert, the runs end with an error
    after it                nothing more is sent by itself. An alert that did not go out is tried up to 23:15
    Tuesday to Sunday       nothing is sent by itself. When no run made the last try, every run ends with its own code
    """

    # What an email phase can end with and still leave nothing owed.
    SETTLED = ("not_due", "already_sent", "posted", "send_disabled", "held_this_week", "alert_posted")

    def __init__(self, settings, now, *, fetcher=sw.fetch_answer, poster=sw.post_event, cred_reader=sw.read_credential_secret, run_id=None):
        self.settings = settings
        self.now = now  # local Singapore time, no zone
        self.monday = monday_of(now.date())
        self.fetcher = fetcher
        self.poster = poster
        self.cred_reader = cred_reader
        self.run_id = run_id or "rw-%s-%s" % (now.strftime("%Y%m%dT%H%M%S"), uuid.uuid4().hex[:6])

    def build(self, filled):
        """The list's content, or Hold."""
        levels = read_levels(self.settings, self.run_id, self.now, fetcher=self.fetcher, cred_reader=self.cred_reader)
        stock = read_stock(self.settings, self.now)
        on_order = read_on_order(self.settings, stock.run_id)
        return build_list(self.settings, levels, stock, on_order, self.now, self.run_id, filled)

    def event(self, notice=None, held=None):
        code, part = held or (None, None)
        return {"schema": EVENT_SCHEMA, "event": "restock_weekly", "run_id": self.run_id, "week": self.monday.isoformat(),
                "outcome": "held" if held else "send", "hold_code": code, "held_part": part, "notices": [notice] if notice else []}

    def post(self, event):
        return sw.post_result(self.settings["send"], event, USER_AGENT, poster=self.poster, cred_reader=self.cred_reader)

    def notice(self, payload, low_last_week):
        """The week's email after its own check, or Hold."""
        notice = build_notice(payload, self.now.date(), low_last_week)
        fault = notice_fault(notice, payload)
        _need(not fault, sw.HOLD_REPORT_INVALID, "report", fault)
        return notice

    def summary(self, outcome, hold=None, payload=None, **more):
        """The line a run prints: codes and counts only."""
        counts = payload["counts"] if payload else {}
        return dict({"outcome": outcome, "week": self.monday.isoformat(), "hold_code": hold.code if hold else None,
                     "held_part": hold.channel if hold else None, "reason": getattr(hold, "reason", None)},
                    **{k: counts[k] for k in ("sizes", "low_sizes", "problems") if k in counts}, **more)

    def check(self):
        """(summary, event): read and check only. No list, record or email; the event is None when held."""
        payload = None
        try:
            record = Record.load(self.settings["record_dir"])
            payload = self.build(record.filled)
            notice = self.notice(payload, record.low_last_week(self.monday))
        except sw.Hold as hold:
            return self.summary("held", hold, payload), None
        return self.summary("checked", None, payload, short=notice["short"]), self.event(notice)

    def run(self, by_hand=False):
        """(exit code, summary)."""
        record, payload, hold, unread = None, None, None, None
        try:
            record = Record.load(self.settings["record_dir"])
        except sw.Hold as bad:
            unread = bad
        try:
            payload = self.build(record.filled if record else {})
        except sw.Hold as bad:
            hold = bad
        written = payload is not None and write_list(self.settings["list_folder"], payload)
        if record is None:
            # Never overwrite a record we cannot read: it may say that this week's email already went.
            email, hold = self.alert_about_record(unread, by_hand), hold or unread
        else:
            if payload:
                week = self.monday.isoformat()
                record.filled.update({key: week for size in payload["sizes"] for key in size["levels"]})
            if not by_hand:
                record.note_sending(self.now, self.settings["send"]["enabled"])
            email, hold = self.see_to_email(record, payload, hold, by_hand)
            record.save()
        outcome = "held" if payload is None else "listed" if written else "list_not_written"
        code = sw.EXIT_POST_FAILED
        if outcome == "listed" and hold is None:
            code = sw.EXIT_OK if email in self.SETTLED else EXIT_MONDAY_MISSED if email == "monday_missed" else code
        return code, self.summary(outcome, hold, payload, email=email)

    # -- the week's email -------------------------------------------------------------------
    def see_to_email(self, record, payload, hold, by_hand):
        """(what happened, the hold): one step of the week's email, by the table in the class text."""
        week = record.week(self.monday)
        on_monday = self.now.date() == self.monday
        if week["sent"]:
            return "already_sent", hold
        if not by_hand:
            if week["alert"]:
                return self.owed_alert(week, on_monday), hold
            if week["last_try"]:
                return "send_failed", hold
            if not on_monday:
                since = record.sending_since
                due = since is not None and since < datetime.combine(self.monday, LAST_TRY)
                return "monday_missed" if due else "not_due", hold
            if self.now.time() < FIRST_TRY:
                return "not_due", hold
        last = not by_hand and self.now.time() >= LAST_TRY
        if hold is None:
            try:
                notice = self.notice(payload, record.low_last_week(self.monday))
            except sw.Hold as broken:
                hold = broken
        if not self.settings["send"]["enabled"]:
            return "send_disabled", hold
        if hold is None:
            result = self.post(self.event(notice))
            self.keep(notice, result)
            if result == "posted":
                week["sent"] = self.now.isoformat()
                record.listed = {"week": self.monday.isoformat(), "keys": low_keys(payload)}
                return "posted", None
            if last:
                week["last_try"] = self.now.isoformat()
            return "send_failed", None
        if by_hand:
            return "not_sent", hold  # the person who runs it reads the reason; no alert
        if not last:
            return "waiting", hold
        week["last_try"] = self.now.isoformat()
        week["alert"] = {"code": hold.code, "part": hold.channel, "posted": False}
        return self.owed_alert(week, on_monday), hold

    def owed_alert(self, week, on_monday):
        """The week's one alert. Until it goes out it is tried again every hour, up to the last run of Monday."""
        alert = week["alert"]
        if alert["posted"]:
            return "held_this_week"
        if on_monday and self.settings["send"]["enabled"]:
            alert["posted"] = self.post(self.event(held=(alert["code"], alert["part"]))) == "posted"
        return "alert_posted" if alert["posted"] else "alert_failed"

    def alert_about_record(self, hold, by_hand):
        """An alert about the record cannot be remembered in it, so only Monday's 12:15 run posts one."""
        at_last_try = self.now.date() == self.monday and self.now.hour == LAST_TRY.hour and self.now.time() >= LAST_TRY
        if by_hand or not at_last_try or not self.settings["send"]["enabled"]:
            return "record_unreadable"
        return "alert_posted" if self.post(self.event(held=(hold.code, hold.channel))) == "posted" else "alert_failed"

    def keep(self, notice, result):
        """The week's email as it was built, in the private record folder."""
        sw._write_json_atomic(Path(self.settings["record_dir"]) / ("restock_weekly_%s.json" % self.monday.isoformat()), {
            "schema": RECORD_SCHEMA, "run_id": self.run_id, "run_at": self.now.isoformat(), "post": result, "notice": notice})


# --------------------------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------------------------- #

def main(argv=None, *, now=None, **hooks):
    parser = argparse.ArgumentParser(description="Hourly restock list and the Monday restock email (#292).")
    sub = parser.add_subparsers(dest="command", required=True)
    commands = {name: sub.add_parser(name) for name in ("check-settings", "check", "run")}
    for command in commands.values():
        command.add_argument("--config", required=True)
    commands["check"].add_argument("--write-event", help="write the built event (with the report) to this private file")
    commands["run"].add_argument("--email", action="store_true", help="by hand: send this week's email now, if it has not gone")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
    except sw.SettingsError as exc:
        sw._print({"ok": False, "code": exc.code})
        return sw.EXIT_SETTINGS
    if args.command == "check-settings":
        sw._print({"ok": True})
        return sw.EXIT_OK
    if args.command == "check" and args.write_event and sw._inside_repo(args.write_event):
        sw._print({"ok": False, "code": "event_out_inside_repo"})
        return sw.EXIT_SETTINGS
    job = RestockRun(settings, now or sw.local_now(), **hooks)
    try:
        if args.command == "check":
            summary, event = job.check()
            if args.write_event and event is not None:
                sw._write_json_atomic(Path(args.write_event), event)
            code = sw.EXIT_OK if event is not None else sw.EXIT_POST_FAILED
        else:
            code, summary = job.run(by_hand=args.email)
    except Exception:  # noqa: BLE001 - one closed code, no traceback or path in the task log
        sw._print({"ok": False, "code": "internal_error"})
        return sw.EXIT_INTERNAL
    sw._print(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
