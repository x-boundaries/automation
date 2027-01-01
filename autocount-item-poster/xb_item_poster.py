"""AutoCount item poster (#546 slice N1): new stock items from checked rows of the product sheet.

Reads rows/item_rows.json in the queue folder (written by the sheet reader), creates an item for each row that passes every rule in
xb_item_rows.py, and answers in results/item_results.json. This version only creates: an item AutoCount already has is not touched, and
the fields that differ from the sheet are listed. The runbook is docs/autocount2-automation/item_poster_runbook.md.

Commands (on the AutoCount server):
  check-config   read the settings and find the folders; nothing else
  check-schema   the AutoCount columns this tool reads are there
  check-rights   --user: that AutoCount user has exactly the expected rights
  older-rows     how many rows of the sheet AutoCount lacks today; with --write, list them as older rows that are never created.
                 With --release <file> (one code a line) and --write, take codes off that list
  run            one run. A dry run unless the settings say dry_run false
  compare        --rows <file> --since <date>: for the items made since then, what this tool would have written beside what AutoCount
                 holds. Reads only; the details stay in the state folder, the screen shows counts
  resolve        --item-code: a person has looked at this item; go on
  example-rows   test book only: writes made-up rows for the proof; with --again, the same rows as a second reading; with
                 --changed, the same rows with another code on the first one

Safety, in order:
  - a dry run (the default) reads no password and opens no AutoCount session;
  - a STOP file in the state folder stops a run before its next item;
  - the book is AED_TESTINGAPI, or the live book only with live_ok; sa and administrators are refused, the user's rights must be
    exactly the expected ones, and the AutoCount files must match their pinned hashes;
  - a row must read the same in two readings of the sheet, and rows from before the start are never created;
  - a row that is an item under another code is held, unless its code was changed on the sheet (INT-AUT546-18 and -20);
  - with new_item_class `send`, a style number AutoCount lacks is added right before its item, by AutoCount's own API, and only when
    everything else on the line is good; one that is nearly the same as another of its brand is held;
  - every item is looked up by SQL right before its save and read back after it. The save goes through AutoCount's own API, one item
    per process (ac2_item_poster_bridge.ps1); SQL only ever reads;
  - a line is written to audit.jsonl before every save, so a run that stops halfway makes no second item: SQL says what happened;
  - at most max_new_items_per_run items a run, no further save after three failures in a row, and none at all while an item that
    reads back different waits for a person.

What is printed holds counts and codes only: never an item, a price or a password.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import xb_item_rows as rows  # noqa: E402
from xb_item_rows import ap, ip  # noqa: E402

SETTINGS_SCHEMA = "xb.item_poster.settings.v1"
RESULTS_SCHEMA = "xb.item_results.v1"
AUDIT_SCHEMA = "xb.item_poster.audit.v1"
STATE_SCHEMA = "xb.item_poster.state.v1"
STATUS_SCHEMA = "xb.item_poster.status.v1"
SGT = ap.SGT
ROWS_FILE, RESULTS_FILE = Path("rows", "item_rows.json"), Path("results", "item_results.json")
# For the daily health check: codes only, in a folder of its own, because the results hold cost prices.
STATUS_FILE = Path("status", "last_run_status.json")
EMAIL_SHOWS = 105  # so many characters of whole sentences the email shows of a line's message
STATUS_CODE_RE = re.compile(r"(?!.*[0-9]{4})[a-z0-9_]{1,60}")

WAITING, HELD, READY, WOULD_CREATE, CREATED, CHECK, EXISTS, DIFFERS, OLDER = (
    "WAITING", "HELD", "READY", "WOULD_CREATE", "CREATED", "CHECK", "EXISTS", "DIFFERS", "OLDER_ROW")
# What the sheet does not carry, set as AutoCount's bulk import sets it: that is how nearly all items are (row 124). Empty: no value.
ITEM_SETTINGS = {"IsCalcBonusPoint": "F", "AutoUOMConversion": ""}
RIGHT_NEW_CLASS = "STK_ITEMCLASS_NEW"
CLASS_SAVE = "ItemClassCommand.SaveItemClass"
CLASS_CALLS = ("ItemClassCommand.", "ItemClassEntity.")  # how the bridge names the calls that add a style number
MAX_TRIES = 3
FAILURES_IN_A_ROW = 3
LOGIN_TRIES = 3
KEEP_EVENTS = timedelta(days=14)
CLOCKS_APART = timedelta(minutes=5)

# What stops a run or needs a person, in one plain sentence each. Any other code is named as it is.
PROBLEMS = {
    "rows_file_missing": "The sheet reader has not written its file.",
    "rows_file_too_old": "The sheet reader's file is old: the sheet is not being read.",
    "rows_file_kind": "The sheet reader's file has a kind of line that this version does not know.",
    "rows_file_went_back": "The sheet reader's file is older than the one before.",
    "older_rows_not_listed": "The rows from before the start are not listed yet, so nothing is created.",
    "ac2_rights_differ": "The tool's AutoCount user has other rights than expected, so nothing is created.",
    "new_class_right": f"The tool's AutoCount user lacks the right {RIGHT_NEW_CLASS}, so items with a new style number wait.",
    ap.LOGIN_REFUSED: "AutoCount refused the login. The next runs try again, after three refusals once a night.",
    "three_failures_in_a_row": "Three items in a row could not be saved, so the run stopped there.",
    "check_first": "An item or its style number reads back different, was saved and is not there, or was made under another code. Nothing more is created until a person has looked at it.",
}


class Stopped(Exception):
    """The STOP file is there."""


# Exceptions from below AutoCount that say that a value is wrong. Any other one (a time-out, a broken connection) says nothing about the row.
VALUE_FAULTS = ("System.ArgumentException", "System.FormatException", "System.InvalidCastException", "System.Data.ConstraintException", "System.Data.NoNullAllowedException")

# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    book: str
    live_ok: bool
    dry_run: bool
    queue_root: Path
    state_root: Path
    max_new_items_per_run: int
    settle: timedelta  # how far apart the two readings of an unchanged row are, at least
    wait: timedelta  # how long a half-typed row waits before a person is told
    rows_max_age: timedelta
    run_budget: timedelta  # no further save after this long
    send_new_class: bool
    may_be_empty: frozenset[str]
    ac2: Mapping[str, Any]
    sql: Mapping[str, Any]


_SETTINGS_KEYS = {"schema", "book", "live_ok", "dry_run", "queue_root", "state_root", "max_new_items_per_run", "settle_minutes", "wait_hours",
                  "rows_max_age_minutes", "run_budget_seconds", "new_item_class", "may_be_empty", "ac2", "sql"}


def parse_settings(value: Any) -> Settings:
    """Default-deny, with the invoice poster's checks for the ac2 and sql blocks."""

    if not isinstance(value, dict) or set(value) - _SETTINGS_KEYS:
        raise ap.PosterError("settings_keys_invalid")
    if value.get("schema") != SETTINGS_SCHEMA:
        raise ap.PosterError("settings_schema_invalid")
    book = value.get("book")
    if book not in ap.ALLOWED_BOOKS:
        raise ap.PosterError("settings_book_not_allowed")
    live_ok = ap._bool(value.get("live_ok", False), "settings_live_ok_invalid")
    if live_ok != (book == ap.LIVE_BOOK):
        raise ap.PosterError("settings_live_ok_only_for_live_book" if live_ok else "settings_live_book_needs_live_ok")
    if value.get("new_item_class", "hold") not in ("hold", "send"):
        raise ap.PosterError("settings_new_item_class_invalid")
    optional = value.get("may_be_empty", [])
    if not isinstance(optional, list) or not all(isinstance(h, str) for h in optional) or set(optional) - set(rows.CAN_BE_OPTIONAL):
        raise ap.PosterError("settings_may_be_empty_invalid")

    def number(name: str, default: int, low: int, high: int) -> int:
        return ap._int(value.get(name, default), f"settings_{name}_invalid", low, high)

    settings = Settings(
        book, live_ok, ap._bool(value.get("dry_run", True), "settings_dry_run_invalid"),
        Path(ap._text(value.get("queue_root"), "settings_queue_root_invalid")), Path(ap._text(value.get("state_root"), "settings_state_root_invalid")),
        number("max_new_items_per_run", 20, 1, 100), timedelta(minutes=number("settle_minutes", 10, 5, 1440)), timedelta(hours=number("wait_hours", 24, 1, 720)),
        timedelta(minutes=number("rows_max_age_minutes", 60, 15, 1440)), timedelta(seconds=number("run_budget_seconds", 150, 30, 840)),
        value.get("new_item_class") == "send", frozenset(optional), ap.parse_ac2(value.get("ac2"), ip.ASSEMBLIES), ap.parse_sql(value.get("sql")))
    if not settings.dry_run:
        if set(settings.ac2["assembly_pins"]) != set(ip.ASSEMBLIES):
            raise ap.PosterError("settings_ac2_assembly_pins_required")
        if not settings.ac2["expected_rights"]:
            raise ap.PosterError("settings_ac2_expected_rights_required")
    return settings


def load_settings(path: str | Path) -> Settings:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ap.PosterError("settings_unreadable") from None
    return parse_settings(raw)


# --------------------------------------------------------------------------
# Reads (pinned SELECT texts only, on the invoice poster's checked connection)
# --------------------------------------------------------------------------


def _columns(table: str) -> tuple[str, ...]:
    """Every column of the sheet's in that table; for Item also who made it and what the sheet does not carry."""
    own = tuple(ip.FIELDS[h].column for h in rows.HEADINGS if ip.FIELDS[h].table == table)
    return (*own, *ip.DEFAULT_COLUMNS, "CreatedUserID", "CreatedTimeStamp") if table == "Item" else ("ItemCode", *own, "BarCode")


class ItemReader(ap.SqlReader):
    app = "xb_item_poster"
    required_columns = {"Item": _columns("Item"), "ItemUOM": _columns("ItemUOM"), "ItemBatchBalQty": ("ItemCode", "UOM", "BalQty"), **{t: (t,) for t in ip.MASTERS},
                        "UsersGroup": ("UserID", "UserGroupID"), "AccessRight": ("CmdID", "UserID")}
    texts = {
        **{name: ap.SQL[name] for name in ("identity", "user_admin", "user_groups", "user_rights")},
        "columns": "SELECT TABLE_NAME AS t, COLUMN_NAME AS c, CHARACTER_MAXIMUM_LENGTH AS size FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME IN (%s)"
                   % ", ".join("'%s'" % t for t in ("Item", "ItemUOM", "ItemBatchBalQty", *ip.MASTERS, "UsersGroup", "AccessRight")),
        "item": "SELECT %s FROM Item WHERE ItemCode = ?" % ", ".join(_columns("Item")),
        "units": "SELECT %s FROM ItemUOM WHERE ItemCode = ?" % ", ".join(_columns("ItemUOM")),
        "items_since": "SELECT %s FROM Item WHERE CreatedTimeStamp >= ? ORDER BY ItemCode" % ", ".join(_columns("Item")),
        "units_since": "SELECT %s FROM ItemUOM WHERE ItemCode IN (SELECT ItemCode FROM Item WHERE CreatedTimeStamp >= ?)" % ", ".join(_columns("ItemUOM")),
        # Every item, inactive ones too: a code that AutoCount has is never made, whatever its state.
        "all_items": "SELECT ItemCode AS code, IsActive, %s FROM Item" % ", ".join(ip.FIELDS[h].column for h in rows.KNOWN_HEADINGS if h != "ItemCode"),
        # All places together, in the item's smallest unit.
        "stock": "SELECT SUM(b.BalQty * COALESCE(u.Rate, 1)) AS qty FROM ItemBatchBalQty b LEFT JOIN ItemUOM u ON u.ItemCode = b.ItemCode AND u.UOM = b.UOM WHERE b.ItemCode = ?",
        "item_class": "SELECT ItemClass AS code FROM ItemClass WHERE ItemClass = ?",
        "made_by": "SELECT ItemCode AS code FROM Item WHERE CreatedUserID = ?",
        "all_barcodes": "SELECT DISTINCT BarCode AS code FROM ItemUOM WHERE BarCode <> ''",
        "known_UOM": "SELECT DISTINCT UOM AS code FROM ItemUOM WHERE UOM <> ''",
        **{"known_" + t: f"SELECT {t} AS code FROM {t} WHERE {t} <> ''" for t in ip.MASTERS},
    }

    def _codes(self, name: str, *params: str) -> dict[str, str]:
        return {ip._key(r["code"]): str(r["code"]).rstrip(" ") for r in self._rows(name, *params)}

    def made_by(self, user: str) -> dict[str, str]:
        return self._codes("made_by", user)

    def facts(self) -> rows.BookFacts:
        sizes = {(r["t"], r["c"]): r["size"] for r in self._rows("columns")}
        lengths = {h: int(size) for h in rows.HEADINGS if (size := sizes.get((ip.FIELDS[h].table, ip.FIELDS[h].column))) and int(size) > 0}
        items = {ip._key(r["code"]): r for r in self._rows("all_items")}
        return rows.BookFacts(
            {key: str(r["code"]).rstrip(" ") for key, r in items.items()}, self._codes("all_barcodes").values(), {n: self._codes("known_" + n) for n in rows.KNOWN_IN_BOOK}, lengths,
            {key: rows.mark_of({h: r[ip.FIELDS[h].column] for h in rows.KNOWN_HEADINGS if h != "ItemCode"}) for key, r in items.items()},
            frozenset(key for key, r in items.items() if ip._flag(r["IsActive"]) == "F"),
            frozenset(rows.Style.of({h: r[ip.FIELDS[h].column] for h in rows.ITEM_IS}) for r in items.values()))

    def item_class(self, style: str) -> str | None:
        """AutoCount's own spelling of a style number; None: it is not in its list."""
        return next(iter(self._codes("item_class", style).values()), None)

    def stock(self, code: str) -> str:
        """How many pieces AutoCount holds of an item, as text."""
        (found,) = self._rows("stock", code)
        return number_text(found["qty"] or 0)

    def item(self, code: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        found = self._rows("item", code)
        return (found[0] if found else None), (self._rows("units", code) if found else [])

    def items_since(self, since: datetime) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
        units: dict[str, list[dict[str, Any]]] = {}
        for unit in self._rows("units_since", since):
            units.setdefault(ip._key(unit["ItemCode"]), []).append(unit)
        return [(item, units.get(ip._key(item["ItemCode"]), [])) for item in self._rows("items_since", since)]


def number_text(value: Any) -> str:
    """A number without zeros at its end and without an exponent."""
    text = f"{Decimal(str(value)):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def matches(heading: str, found: Any, wanted: str) -> bool:
    """A cost is compared in cents: some items hold more decimals in AutoCount, and that is no difference (row 134)."""
    if heading == "Cost" and found is not None:
        try:
            return rows.to_cents(found) == rows.to_cents(wanted)
        except InvalidOperation:  # one of them is no number
            return False
    return ip._matches(heading, found, wanted)


def differences(wanted: Mapping[str, str], item: Mapping[str, Any], units: list[dict[str, Any]]) -> list[str]:
    """The headings under which AutoCount holds something else than `wanted`. An item has one unit, and that is its base unit."""

    unit = units[0] if len(units) == 1 else {}
    same = {h: matches(h, found, wanted[h]) if wanted[h] else found in (None, "") for h in rows.HEADINGS for found in (ip._cell(h, item, unit),)}
    same["UOM"] = same["UOM"] and ip._key(item["BaseUOM"]) == ip._key(wanted["UOM"])
    return [h for h in rows.HEADINGS if not same[h]]


def changed_settings(item: Mapping[str, Any]) -> list[str]:
    """Those of ITEM_SETTINGS that AutoCount holds in another way."""
    return [name for name, value in ITEM_SETTINGS.items() if ip._flag(item[name]) != value]


def held_values(item: Mapping[str, Any], units: list[dict[str, Any]]) -> dict[str, str]:
    """What AutoCount holds under each heading, as text; a number without zeros at its end."""

    def text(heading: str) -> str:
        value = ip._cell(heading, item, units[0] if len(units) == 1 else {})
        if heading in ip.NUMBER_FIELDS and value is not None:
            try:
                return number_text(value)
            except InvalidOperation:  # shown as it is: this runs right after a save and must never fail
                pass
        return ip._flag(value)

    return {h: text(h) for h in rows.HEADINGS}


def side_by_side(sheet: Mapping[str, str], autocount: Mapping[str, str] | None, headings: Iterable[str] = rows.HEADINGS) -> list[dict[str, str | None]]:
    """One entry for each field: the sheet's value and AutoCount's (None: not written yet). `before` is for the value a later version
    replaces; a new item has none."""

    return [{"field": h, "sheet": sheet[h], "autocount": autocount[h] if autocount else None, "before": None} for h in headings]


def check_user(reader: Any, user: str, expected: list[str]) -> dict[str, Any]:
    """The AP poster's check_rights, with two differences (row 122): a user without a group is fine when its rights are exactly the
    expected ones, and `reasons` names everything that is not right."""

    report = ap.check_rights(reader, user, expected)
    reasons = [*(["expected_rights_not_set"] if not expected else []), *(["in_admins"] if report["in_admins"] else []),
               *("missing:" + r for r in report["missing"]), *("not_expected:" + r for r in report["extra"])]
    return {**report, "ok": not reasons, "reasons": reasons}


# --------------------------------------------------------------------------
# The bridge (the only path that writes)
# --------------------------------------------------------------------------


class ItemBridge(ap.Bridge):
    """ac2_item_poster_bridge.ps1, one item per process, called the way the invoice poster calls its own."""

    def __init__(self, settings: Settings, credential: ap.Ac2Credential | None, **kw: Any):
        kw.setdefault("script", Path(__file__).resolve().parent / "ac2_item_poster_bridge.ps1")
        super().__init__(settings, credential, **kw)  # type: ignore[arg-type]

    def create(self, fence: str, deadline: datetime, payload: Mapping[str, Any], claims: Path) -> dict[str, Any]:
        return self._call("create", fence, deadline, payload, claims)


# --------------------------------------------------------------------------
# What the tool remembers
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class NewClass:
    """A style number that this tool added, with the line it came from."""

    at: str
    line: rows.SheetRow
    near: str  # the style number that it is nearly the same as; empty: there is none


@dataclass
class Made:
    """What the tool did for one code. `status`: open (a save was started and nobody knows its end), created, check, failed."""

    code: str
    status: str
    row: int = 0
    fields: Mapping[str, str] = field(default_factory=dict)
    digest: str = ""  # of the sheet row it was made from
    user: str = ""
    deadline: str = ""
    tries: int = 0
    reasons: list[str] = field(default_factory=list)
    kind: str = rows.NEW
    others: frozenset[str] = frozenset()  # database keys of the user's items that were there before the save and are not in the audit
    said_saved: bool = False  # AutoCount's own answer to the save
    saved_at: str = ""
    holds: Mapping[str, str] = field(default_factory=dict)  # what AutoCount held right after the save
    new_class: str = ""  # the style number that AutoCount lacked right before the save
    near_class: str = ""  # the one that this is nearly the same as
    class_made: bool = False
    old: tuple[tuple[str, str], ...] = ()  # the codes under which the sheet had the item before, each with its stock right before the save


class Audit:
    """Owns audit.jsonl: one line per event, written whole and to the disk before anything goes on. What the tool must never forget
    comes from it alone. A damaged line stops the tool: it never guesses."""

    def __init__(self, path: Path, settings: Settings, clock: Callable[[], datetime]):
        self.path, self.clock = path, clock
        self.book: str | None = None
        self.made: dict[str, Made] = {}
        self.older: dict[str, set[str]] | None = None  # match_key -> the database keys listed under it. None: nobody has listed the rows from before the start
        self.classes: dict[str, NewClass] = {}  # by database key
        self.refused_logins: list[datetime] = []  # since the last login that worked
        for raw in path.read_bytes().splitlines(keepends=True) if path.exists() else ():
            try:
                event = json.loads(raw) if raw.endswith(b"\n") else None
            except ValueError:
                event = None
            if not isinstance(event, dict) or event.get("schema") != AUDIT_SCHEMA:
                raise ap.PosterError("audit_line_invalid")
            self._apply(event)
        if self.book is None:
            self.append("opened", book=settings.book)
        elif self.book != settings.book:
            raise ap.PosterError("state_of_another_book")

    def append(self, event: str, **fields: Any) -> None:
        record = {"schema": AUDIT_SCHEMA, "at": self.clock().isoformat(), "event": event, **fields}
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, ap.canonical_bytes(record) + b"\n")
            os.fsync(fd)
        finally:
            os.close(fd)
        self._apply(record)

    def _apply(self, e: Mapping[str, Any]) -> None:
        kind = e["event"]
        key = ip._key(e.get("item_code"))
        if kind == "opened":
            self.book = e["book"]
        elif kind == "older_rows":
            self.older = self.older or {}
            for code in e["codes"]:
                self.older.setdefault(rows.match_key(code), set()).add(ip._key(code))
        elif kind == "older_rows_released":
            for code in e["codes"]:
                self.older.pop(rows.match_key(code), None)
        elif kind == "create_intent":
            before = self.made.get(key)
            tries = before.tries if before and before.digest == e["digest"] else 0
            self.made[key] = Made(e["item_code"], "open", e["row"], e["fields"], e["digest"], e["user"], e["deadline"], tries, kind=e["kind"],
                                  new_class=e.get("new_class", ""), near_class=e.get("near_class", ""), old=tuple((code, stock) for code, stock in e["old"]), others=frozenset(ip._key(c) for c in e["others"]))
        elif kind == "said_saved":
            self.made[key].said_saved = True
        elif kind == "class_made":
            made = self.made[key]
            made.class_made = True
            self.classes[ip._key(made.new_class)] = NewClass(e["at"], rows.SheetRow(made.row, made.fields, made.kind), made.near_class)
        elif kind == "class_saved_but_not_found":
            made = self.made[key]
            # With the item it is the same: AutoCount said that it is saved, and an item without its style number cannot be there.
            made.status, made.saved_at = "check", e["at"]
            made.reasons = ["class_saved_but_not_found:" + made.new_class, *(["saved_but_not_found"] if made.said_saved else [])]
        elif kind == "saved_but_not_found":
            made = self.made[key]
            made.status, made.reasons, made.saved_at = "check", ["saved_but_not_found"], e["at"]
        elif kind == "saved_under_another_code":  # and somebody else made the item with the row's own code
            made = self.made[key]
            made.status, made.reasons, made.saved_at = "check", ["also_under_another_code"], e["at"]
        elif kind == "created":
            made = self.made[key]
            made.status, made.reasons, made.saved_at, made.holds = "check" if e["reasons"] else "created", list(e["reasons"]), e["at"], e["holds"]
        elif kind == "not_created":
            made = self.made[key]
            made.status, made.reasons, made.tries = "failed", list(e["reasons"]), made.tries + (1 if e["counts"] else 0)
        elif kind == "resolved" and self.made[key].status == "check" and self.made[key].holds:  # the item is there
            self.made[key].status = "created"
        elif kind in ("resolved", "made_by_someone_else"):
            del self.made[key]
        elif kind == "login_refused":
            self.refused_logins.append(datetime.fromisoformat(e["at"]).astimezone(SGT))
        elif kind == "login_ok":
            self.refused_logins.clear()


class Memory:
    """Owns state.json: since when each row reads the same, what each line of the sheet was, and what a person was told. Losing it is
    safe: every row waits for two readings again, a code that is changed right then is held instead of made, and the events start a
    new series, which tells the items of the last 14 days again."""

    def __init__(self, path: Path):
        self.path = path
        self.value: dict[str, Any] = {"schema": STATE_SCHEMA, "series": secrets.token_hex(6), "last_no": 0, "read_at": None, "seen": {}, "sheet": {}, "held": {}, "told": {}, "events": []}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value, dict) and "sheet" in value:  # its first form had no times. To be removed after the start on the live book
                value.pop("before", None)
                value["sheet"] = {key: entry for key, entry in value["sheet"].items() if entry[2] not in ("gone", "gone_with_many")}
            if isinstance(value, dict) and value.get("schema") == STATE_SCHEMA and set(value) == set(self.value):
                self.value = value
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.value, indent=1), encoding="utf-8")
        os.replace(temp, self.path)

    def see(self, read_at: datetime, now_seen: Mapping[str, tuple[str, bool]]) -> None:
        """One reading: for each code its digest and whether something is still missing. `since`: the first reading with this digest;
        `missing_since`: the first of the readings in a row that miss something."""

        last = self.value["read_at"]
        if last and read_at < datetime.fromisoformat(last):
            raise ap.PosterError("rows_file_went_back")
        at, before = read_at.isoformat(), self.value["seen"]
        self.value["read_at"] = at
        self.value["seen"] = {
            key: {"digest": digest, "since": old["since"] if (old := before.get(key, {})).get("digest") == digest else at,
                  "missing_since": (old.get("missing_since") or at) if missing else None}
            for key, (digest, missing) in now_seen.items()}

    def see_sheet(self, reading: rows.Reading) -> None:
        """After `see`, which refuses an older reading."""
        self.value["sheet"] = rows.remember_sheet(self.value["sheet"], reading.sheet, reading.read_at)

    def tell(self, key: str, what: str | None, event: Mapping[str, Any] | None = None) -> None:
        """An event, once for as long as `what` stays the same. None: there is nothing to tell any more."""

        told = self.value["told"]
        if what is None:
            told.pop(key, None)
        elif told.get(key) != what:
            told[key] = what
            self._event(event or {})

    def _event(self, event: Mapping[str, Any]) -> None:
        self.value["last_no"] += 1
        self.value["events"].append({"no": self.value["last_no"], **event})

    def hold(self, key: str, lines: list[tuple[list[str], Mapping[str, Any]]]) -> None:
        """The held lines of one code, each with its reasons and its event. A line gives an event only for a reason that was not told yet,
        and what was told is remembered for as long as AutoCount lacks the item (owner decision INT-AUT546-9). Reasons are counted for
        the code, not for the row, so that two rows with one code may change places; one more row with it is told from the last of them."""

        told = Counter(self.value["held"].get(key, {}))
        now = Counter(reason for reasons, _event in lines for reason in reasons)
        new, tell = now - told, []
        for reasons, event in reversed(lines):
            if fresh := [r for r in reasons if new[r] > 0]:
                new.subtract(fresh)
                tell.append(event)
        self.value["held"][key] = dict(told | now)
        for event in reversed(tell):
            self._event(event)

    def forget_held(self, keys: Iterable[str]) -> None:
        """AutoCount has these items now."""
        for key in keys:
            self.value["held"].pop(key, None)

    def forget_events(self, before: datetime) -> None:
        self.value["events"] = [e for e in self.value["events"] if datetime.fromisoformat(e["at"]) >= before]


# --------------------------------------------------------------------------
# One run
# --------------------------------------------------------------------------


@dataclass
class Verdict:
    row: rows.SheetRow
    status: str
    reasons: list[str] = field(default_factory=list)
    since: str = ""
    fields: list[dict[str, str | None]] = field(default_factory=list)
    words: Mapping[str, str] = field(default_factory=dict)  # reason -> its sentence, where the run knows more than REASONS says


def old_codes_sentence(texts: list[str]) -> str:
    """All old codes in one sentence, so that the email, which shows 105 characters, hides none of two. Of more, it counts what does not fit."""
    for shown in range(len(texts), 0, -1):
        parts = texts[:shown] + ([f"{len(texts) - shown} more"] if shown < len(texts) else [])
        sentence = f"The sheet had this item as {', '.join(parts[:-1])}{' and ' if parts[1:] else ''}{parts[-1]} before."
        if len(sentence) <= EMAIL_SHOWS:
            break
    return sentence


def old_code_words(old: Iterable[tuple[str, str]]) -> tuple[list[str], dict[str, str]]:
    """The reasons of a line whose code was changed on the sheet, one for each old code, and their sentences. Several old codes share one,
    those with stock first."""
    old = sorted(old, key=lambda one: Decimal(one[1]) == 0)
    reasons = ["code_changed:" + code for code, _stock in old]
    if len(old) == 1:
        return reasons, {reasons[0]: rows.message(reasons[0]) + f" AutoCount still has {old[0][1]} in stock under it."}
    words = dict.fromkeys(reasons, "")
    if old:
        words[reasons[0]] = old_codes_sentence([f"{code} ({stock} in stock)" for code, stock in old])
    return reasons, words


class Poster:
    def __init__(self, settings: Settings, audit: Audit, memory: Memory, reader: ItemReader, bridge_factory: Callable[[Settings, ap.Ac2Credential], Any],
                 credential: Callable[[], ap.Ac2Credential], clock: Callable[[], datetime]):
        self.settings, self.audit, self.memory, self.reader, self.clock = settings, audit, memory, reader, clock
        self._bridge_factory, self._credential = bridge_factory, credential
        self._session: tuple[Any, str] | None = None
        self.started = clock()
        self.problems: list[str] = []
        self.problem_words: dict[str, str] = {}  # code -> its sentence, where the run knows more than PROBLEMS says
        self._no_class_right = False  # AutoCount refused this user a new style number in this run
        self.verdicts: dict[str, list[Verdict]] = {}  # by database key; more than one: the code is twice in the sheet
        self.read_at: datetime | None = None
        self.in_book: set[str] = set()  # database keys of the items AutoCount has, as far as this run has seen

    def check_stop(self) -> None:
        if (self.settings.state_root / "STOP").exists():
            raise Stopped()

    def problem(self, code: str) -> None:
        if code not in self.problems:
            self.problems.append(code)

    def rules(self, book: rows.BookFacts) -> rows.RowRules:
        return rows.RowRules(book, self.settings.may_be_empty, self.settings.send_new_class, self.settings.live_ok)

    def run(self) -> tuple[int, dict[str, Any]]:
        stopped = False
        try:
            self.check_stop()
            if self.reader.missing_columns():
                raise ap.PosterError("columns_missing")
            self._settle_open()
            self._judge()
            if not self.settings.dry_run:
                self._create_ready()
        except Stopped:
            stopped = True
        except ap.PosterError as exc:
            self.problem(exc.code)
        if any(m.status == "check" for m in self.audit.made.values()):
            self.problem("check_first")
        result = "stopped" if stopped else "attention" if self.problems else "ok"
        counts = dict(sorted(Counter(v.status for vs in self.verdicts.values() for v in vs).items()))
        self._publish(result, counts)
        result = "attention" if self.problems and not stopped else result
        self.audit.append("run_end", result=result, counts=counts, problems=self.problems)
        code = ap.EXIT_STOPPED if stopped else ap.EXIT_ATTENTION if self.problems else ap.EXIT_OK
        return code, {"ok": code == ap.EXIT_OK, "result": result, "dry_run": self.settings.dry_run, "counts": counts, "problems": self.problems}

    # judging ------------------------------------------------------------

    def reading(self) -> rows.Reading:
        reading = rows.read_rows(self.settings.queue_root / ROWS_FILE, rows.SCOPE_NEW)
        age = self.started - reading.read_at
        if age > self.settings.rows_max_age:
            raise ap.PosterError("rows_file_too_old")
        if age < -CLOCKS_APART:
            raise ap.PosterError("rows_file_in_the_future")
        return reading

    def _judge(self) -> None:
        reading, book = self.reading(), self.reader.facts()
        rules, twice = self.rules(book), rows.twice_in_sheet(reading.sheet)
        self._rules, self.in_book = rules, set(book.items)
        self._near = near = rows.NearStyles(book, reading.sheet) if self.settings.send_new_class else None
        self._row_words: dict[int, dict[str, str]] = {}  # by the sheet's row
        # A line that the reader took for a new one while another line with its code is in AutoCount's hourly list (row 139).
        self._listed = {ip._key(line.code): line.row for line in reading.known}
        alike = {rows.match_key(line.code): line.row for line in reading.known}
        found = {}
        by_key: dict[str, list[rows.SheetRow]] = {}
        for row in reading.rows:
            missing, wrong = rules.problems(row)
            if other := self._listed.get(ip._key(row.code)) or alike.get(rows.match_key(row.code)):  # that line has no verdict of its own, so this one names it
                self._row_words[row.row] = {"duplicate_in_sheet": f"The same item code is in row {other} of the sheet too."}
            asked, loading = self._class_problems(row, near)
            missing, wrong = ([*missing, *asked], wrong) if loading else (missing, [*wrong, *asked])  # a cell that loads is waited for
            found[row.row] = missing, [*(["duplicate_in_sheet"] if rows.match_key(row.code) in twice else []),
                                       *(["like_an_older_row"] if rows.match_key(row.code) in (self.audit.older or ()) else []), *wrong]
            by_key.setdefault(ip._key(row.code), []).append(row)
        digests = {key: ap.sha256_hex("".join(sorted(r.digest for r in same)).encode()) for key, same in by_key.items()}
        self.memory.see(reading.read_at, {key: (digests[key], any(found[r.row][0] for r in same)) for key, same in by_key.items()})
        self.memory.see_sheet(reading)
        self._same = rows.SameItems(book, reading.sheet, self.memory.value["sheet"])
        self.read_at = reading.read_at
        for key, same in by_key.items():
            self.verdicts[key] = [self._verdict(r, key, digests[key], book, *found[r.row]) for r in same]

    def _class_problems(self, row: rows.SheetRow, near: rows.NearStyles | None) -> tuple[list[str], bool]:
        """Why the row's new style number is asked about first, and whether that may change once the other line has loaded. `near` is None
        while the settings hold every new one."""
        style = self._rules.new_class(row)
        if not style or not style.isprintable() or near is None:
            return [], False
        if not any(c.isdigit() for c in style):
            return ["class_without_digit:" + style], False
        other = near.of(row)
        if other is None or other.loading and rows.Style.of(row.values).loading:  # its own cell that loads is waited for already
            return [], False
        reason = f"near_class:{other.code}:{style}"  # with its own, so that a correction that is nearly the same again is told
        place = f"in row {other.row} of the sheet" if other.row else "in AutoCount"
        self._row_words.setdefault(row.row, {})[reason] = f"Style number {style} is new, and nearly the same as {other.code} {place}."
        return [reason], other.loading

    def _verdict(self, row: rows.SheetRow, key: str, digest: str, book: rows.BookFacts, missing: list[str], wrong: list[str]) -> Verdict:
        made, seen = self.audit.made.get(key), self.memory.value["seen"][key]
        since = seen["since"]
        if made and made.status == "check":
            return self._check(row, made)
        if made and made.status == "open":
            return Verdict(row, WAITING, ["save_not_confirmed"])
        if key in self._listed and book.has_item(row.code) and self.read_at - datetime.fromisoformat(since) >= self.settings.settle:
            return Verdict(row, HELD, ["duplicate_in_sheet"], words=self._row_words[row.row])
        if book.has_item(row.code):  # gone since that list was read: the next run judges it afresh
            return self._already_there(row, book.items[key]) or Verdict(row, WAITING, ["seen_once"])
        if made and made.status == "created":
            return Verdict(row, HELD, ["made_before_and_gone"])
        if key in (self.audit.older or {}).get(rows.match_key(row.code), ()):
            return Verdict(row, OLDER, ["older_row"])
        if missing and self.read_at - datetime.fromisoformat(seen["missing_since"]) < self.settings.wait:
            return Verdict(row, WAITING, missing, words=self._row_words.get(row.row, {}))
        if not missing and self.read_at - datetime.fromisoformat(since) < self.settings.settle:
            return Verdict(row, WAITING, ["seen_once"])
        # Only now, for a line that would become an item: items that share a description already are left in peace.
        old = self._same.old_codes(row)
        others = [] if old else self._same.others(row)
        if missing or wrong or others:
            same = {self._other_reason(o, others): self._other_words(o, others) for o in others}
            words = {**self._row_words.get(row.row, {}), **same}
            if old:
                first = rows.message("wrong_check_digit") if len(old.codes) == 1 else "A digit is wrong."
                words["wrong_check_digit"] = first + " " + old_codes_sentence(list(old.codes))
            return Verdict(row, HELD, [*missing, *wrong, *same], words=words)
        if old and self.read_at - old.went < self.settings.settle:  # that row may only be on its way to another place
            return Verdict(row, WAITING, ["seen_once"])
        class_added = made and made.reasons == ["new_class_refused:" + row.values["ItemClass"]] and not self._rules.new_class(row)  # by hand
        if made and made.digest == digest and self._given_up(made) and not class_added:
            return Verdict(row, HELD, made.reasons)
        reasons, words = old_code_words(self._with_stock(old))
        if style := self._rules.new_class(row):
            reasons += ["new_class:" + style, *self._is_near(self._near.beside(row))]
        return Verdict(row, WOULD_CREATE if self.settings.dry_run else READY, reasons, since, side_by_side(self._rules.to_write(row), None), words)

    @staticmethod
    def _is_near(other: str) -> list[str]:
        return ["class_is_near:" + other] if other else []

    def _with_stock(self, old: rows.OldCodes | None) -> list[tuple[str, str]]:
        return [(code, self.reader.stock(code)) for code in old.codes] if old else []

    @staticmethod
    def _other_reason(other: rows.Other, others: list[rows.Other]) -> str:
        """Another name when it is not certain, so that a line that was held for a second line, and still is without it, is told again."""
        certain = not other.maybe_before and (other.row or any(o.row for o in others))
        return ("same_item:" if certain else "not_certain:") + other.code

    def _other_words(self, other: rows.Other, others: list[rows.Other]) -> str:
        """Where the same item is, for the email: within the 105 characters that the email shows, for a code as long as a barcode."""
        if not other.in_book:
            return f"Same item as {other.code} in row {other.row} of the sheet, which AutoCount lacks too."
        code = other.code + (" (inactive)" if ip._key(other.code) in self._rules.book.inactive else "")
        stock = self.reader.stock(other.code)
        if other.row:
            return f"Same item as {code} in row {other.row} of the sheet, {stock} in stock."
        if other.maybe_before:
            return f"This line may have had the code {code} before, {stock} in stock. That is not certain."
        known = any(o.row for o in others)  # then this line repeats that one, whatever it was before
        return f"AutoCount has this item as {code}, {stock} in stock." + ("" if known else " Not certain if its code was changed.")

    def _already_there(self, row: rows.SheetRow, code: str) -> Verdict | None:
        """AutoCount has the item: the same as the row, or which fields differ. An empty cell is no difference: it never empties a field.
        None: it has no such item (any more)."""

        item, units = self.reader.item(code)
        if item is None:
            return None
        sheet, holds = self._rules.to_write(row), held_values(item, units)
        differ = [h for h in differences(sheet, item, units) if sheet[h] and h != "ItemCode"]
        if differ:
            return Verdict(row, DIFFERS, ["differs:" + h for h in differ], fields=side_by_side(sheet, holds, differ))
        made = self.audit.made.get(ip._key(row.code))
        if made and made.status == "created":
            return self._made(row, CREATED, made, [], side_by_side(sheet, holds))
        return Verdict(row, EXISTS, ["already_there"])

    @staticmethod
    def _made(row: rows.SheetRow, status: str, made: Made, reasons: list[str], fields: list[dict[str, str | None]] | None = None) -> Verdict:
        """An item that this tool made, with the codes that the sheet had for it before."""
        old, words = old_code_words(made.old)
        if "saved_but_not_found" in reasons[1:]:  # after class_saved_but_not_found: one sentence, so that the email shows both
            words = {**words, reasons[0]: f"AutoCount saved style number {made.new_class} and its item, but has neither. Both may be in another book.", "saved_but_not_found": ""}
        return Verdict(row, status, [*reasons, *old], fields=side_by_side(made.fields, made.holds) if fields is None else fields, words=words)

    def _check(self, row: rows.SheetRow, made: Made) -> Verdict:
        return self._made(row, CHECK, made, made.reasons)

    @staticmethod
    def _given_up(made: Made) -> bool:
        """AutoCount said no to this very row, or it could not be saved three times."""
        return made.tries >= MAX_TRIES or made.reasons not in (["could_not_save"], ["new_class_right:" + RIGHT_NEW_CLASS])

    # creating -----------------------------------------------------------

    def _login_waits(self) -> bool:
        """After three refused logins in a row only a run in the night window tries again, once a night."""
        refused, now = self.audit.refused_logins, self.started.astimezone(SGT)
        tried_tonight = any(r.date() == now.date() and r.hour == ap.NIGHT_WINDOW_HOUR for r in refused)
        return len(refused) >= LOGIN_TRIES and (now.hour != ap.NIGHT_WINDOW_HOUR or tried_tonight)

    def _bridge(self) -> tuple[Any, str]:
        """The bridge and its AutoCount user, once the user passed every check."""
        if self._session is None:
            credential = self._credential()  # refuses sa
            if credential.user_id.casefold() in ip.REFUSED_USERS or self.reader.user_is_admin(credential.user_id):
                raise ap.PosterError("ac2_user_refused")
            report = check_user(self.reader, credential.user_id, self.settings.ac2["expected_rights"])
            if not report["ok"]:
                self.problem_words["ac2_rights_differ"] = " ".join([PROBLEMS["ac2_rights_differ"], *(
                    f"{label}: {', '.join(names[:5])}{f' and {len(names) - 5} more' if names[5:] else ''}."
                    for label, names in (("Missing", report["missing"]), ("Not expected", report["extra"])) if names)])
                raise ap.PosterError("ac2_rights_differ")
            self._session = self._bridge_factory(self.settings, credential), credential.user_id
        return self._session

    def _create_ready(self) -> None:
        ready = sorted((v for vs in self.verdicts.values() for v in vs if v.status == READY), key=lambda v: (v.since, v.row.row))
        if self.audit.older is None:
            raise ap.PosterError("older_rows_not_listed")
        failures, tried = 0, 0
        for verdict in ready:
            if self._no_class_right and self._rules.new_class(verdict.row) and not self.reader.item_class(verdict.row.values["ItemClass"]):
                self._now(verdict, Verdict(verdict.row, WAITING, ["new_class_right:" + RIGHT_NEW_CLASS]))  # the others go on
                continue
            if tried >= self.settings.max_new_items_per_run:
                return
            tried += 1
            self.check_stop()
            if any(m.status in ("open", "check") for m in self.audit.made.values()) or self.clock() - self.started >= self.settings.run_budget:
                return
            if self._login_waits():
                raise ap.PosterError(ap.LOGIN_REFUSED)
            failures = 0 if self._create(verdict) else failures + 1
            if failures >= FAILURES_IN_A_ROW:
                raise ap.PosterError("three_failures_in_a_row")

    def _create(self, verdict: Verdict) -> bool:
        """One item: looked up, announced, saved, read back. False: it was not saved."""

        bridge, user = self._bridge()
        row = verdict.row
        key = ip._key(row.code)
        if there := self._already_there(row, row.code):  # somebody made it since this run began
            self._now(verdict, there)
            return True
        fields, new_class = self._rules.to_write(row), ""
        if self.settings.send_new_class and fields["ItemClass"]:  # an earlier line of this run may have added it
            known = self.reader.item_class(fields["ItemClass"])
            fields["ItemClass"], new_class = (known, "") if known else (fields["ItemClass"], fields["ItemClass"])
        fence, deadline = "fence-" + secrets.token_hex(16), self.clock() + timedelta(seconds=self.settings.ac2["bridge_timeout_seconds"] + 60)
        self.audit.append("create_intent", item_code=row.code, old=self._with_stock(self._same.old_codes(row)), kind=row.kind, row=row.row, fields=fields, digest=self.memory.value["seen"][key]["digest"], user=user, new_class=new_class, near_class=self._near.beside(row) if new_class else "",
                          fence=fence, deadline=deadline.isoformat(), others=sorted(self._not_ours(user).values()))
        answer, unknown = None, None
        try:
            answer = bridge.create(fence, deadline, {"book": self.settings.book, "fields": fields, "settings": ITEM_SETTINGS, "new_class": new_class}, self.settings.state_root / "claims")
        except ap.BridgeOutcomeUnknown as exc:
            unknown = {"code": str(exc), **(exc.detail or {})}
            self.problem(str(exc))
        if answer and answer.get("saved") is True:  # kept before SQL is asked: if that fails, the next run still knows it
            self.audit.append("said_saved", item_code=row.code)
        if self.audit.refused_logins and ap.passed_login(answer, unknown):
            self.audit.append("login_ok")
        self._settle(self.audit.made[key], answer, unknown)
        made = self.audit.made.get(key)
        if made is None:  # somebody else made it at the same moment
            self._now(verdict, self._already_there(row, row.code) or Verdict(row, WAITING, ["save_failed"]))
        elif made.status == "created":
            self._now(verdict, self._made(row, CREATED, made, []))
        elif made.status == "check":
            self._now(verdict, self._check(row, made))
        elif made.status == "failed" and self._given_up(made):
            self._now(verdict, Verdict(row, HELD, made.reasons))
        else:
            self._now(verdict, Verdict(row, WAITING, ["save_not_confirmed"] if made.status == "open" else ["save_failed"] if made.reasons == ["could_not_save"] else made.reasons))
        if ap.is_login_refusal(answer):
            raise ap.PosterError(ap.LOGIN_REFUSED)
        return verdict.status not in (HELD, WAITING)

    @staticmethod
    def _now(verdict: Verdict, outcome: Verdict) -> None:
        verdict.status, verdict.reasons, verdict.fields, verdict.words = outcome.status, outcome.reasons, outcome.fields, outcome.words

    def _not_ours(self, user: str) -> dict[str, str]:
        """Items that carry the tool's AutoCount user, but no code the tool ever saved."""
        return {key: code for key, code in self.reader.made_by(user).items() if key not in self.audit.made}

    def _settle_open(self) -> None:
        """Saves that an earlier run started and never finished."""
        for made in [m for m in self.audit.made.values() if m.status == "open"]:
            self._settle(made, None, None)

    def _settle(self, made: Made, answer: Mapping[str, Any] | None, unknown: Mapping[str, str] | None) -> None:
        """SQL says whether the item is there; the bridge's answer only says why not."""

        code = made.code
        answer = answer or {}
        detail = {**({"refusal": refusal} if (refusal := ip.clean_refusal(answer.get("refusal"))) else {}), **ap.failure_detail(answer), **({"unknown": unknown} if unknown else {})}
        if made.new_class and not self._settle_class(made, answer.get("new_class"), detail):
            return
        item, units = self.reader.item(code)
        elsewhere = [c for key, c in sorted(self._not_ours(made.user).items()) if key not in made.others]
        if item is not None:
            if ip._key(item["CreatedUserID"]) == ip._key(made.user) or (made.said_saved and not elsewhere):
                self.audit.append("created", item_code=code, holds=held_values(item, units), **({"other_codes": elsewhere} if elsewhere else {}), **detail,
                                  reasons=(["also_under_another_code"] if elsewhere else []) + ["reads_back_different:" + h for h in differences(made.fields, item, units)]
                                  + ["setting_different:" + name for name in changed_settings(item)])
            elif elsewhere:
                self.audit.append("saved_under_another_code", item_code=code, other_codes=elsewhere, **detail)
            else:
                self.audit.append("made_by_someone_else", item_code=code, **detail)
            return
        if made.said_saved or elsewhere:  # one more save could make one more wrong item
            self.audit.append("saved_but_not_found", item_code=code, other_codes=elsewhere, **detail)
            return
        fault = answer.get("error")
        if refusal and refusal["code"] == "ac2_call_failed" and refusal.get("exception_type") not in VALUE_FAULTS:
            fault = refusal["code"]
        if ap.is_login_refusal(answer):
            self.audit.append("login_refused")
            self.audit.append("not_created", item_code=code, reasons=["could_not_save"], counts=False)
        elif fault:
            self.audit.append("not_created", item_code=code, reasons=["could_not_save"], counts=True, **detail)
            self.problem(fault)
        elif refusal and refusal.get("call", "").startswith(CLASS_CALLS):
            if refusal["code"] == "ac2_refused_no_access_right" or "access_right" in refusal.get("hints", "").split(","):
                self._no_class_right = True
                self.audit.append("not_created", item_code=code, reasons=["new_class_right:" + RIGHT_NEW_CLASS], counts=False, **detail)
                self.problem("new_class_right")
            elif self.reader.item_class(made.new_class):  # somebody else added it at the same moment
                self.audit.append("not_created", item_code=code, reasons=["could_not_save"], counts=True, **detail)
            else:
                self.audit.append("not_created", item_code=code, reasons=["new_class_refused:" + made.new_class], counts=True, **detail)
        elif not_taken := [h for h in (*rows.HEADINGS, *ITEM_SETTINGS) if h in (answer.get("not_taken") or ())]:
            self.audit.append("not_created", item_code=code, reasons=["not_taken:" + h for h in not_taken], counts=True, **detail)
        elif refusal:
            self.audit.append("not_created", item_code=code, reasons=["refused_by_autocount"], counts=True, **detail)
        elif self.clock() > datetime.fromisoformat(made.deadline):
            self.audit.append("not_created", item_code=code, reasons=["could_not_save"], counts=True, **detail)
        # else: no answer, and the save may still be under way until its deadline. It stays open, and nothing else is saved meanwhile.

    def _settle_class(self, made: Made, said: Any, detail: Mapping[str, Any]) -> bool:
        """SQL says whether the new style number is in AutoCount's list; that is written down before the item is looked at, so that it is
        told also when the item was refused or the run stopped in between. False: AutoCount said it is saved, and it is not there."""

        there = self.reader.item_class(made.new_class) is not None
        refusal = detail.get("refusal", {})
        said = "saved" if made.said_saved else said  # also when the run stopped right after that answer: an item goes in after its style
        # No answer, or a save that failed, and the style is there: this tool stored it. Somebody else did when AutoCount had it already
        # (a duplicate) or refused before the save.
        ours = said in ("saved", None) or refusal.get("call") == CLASS_SAVE and "duplicate" not in f"{refusal['code']},{refusal.get('hints')}"
        if there and not made.class_made and ours:
            self.audit.append("class_made", item_code=made.code)
        elif not there and said == "saved":
            self.audit.append("class_saved_but_not_found", item_code=made.code, **detail)
            return False
        return True

    # telling ------------------------------------------------------------

    def _publish(self, result: str, counts: Mapping[str, int]) -> None:
        now, memory = self.clock(), self.memory
        shown = [v for vs in self.verdicts.values() for v in vs]
        # Items this tool made that the sheet reader no longer sends (their code is in AutoCount's list by now).
        for key, made in self.audit.made.items():
            if key not in self.verdicts and made.status == "check":
                shown.append(self._check(rows.SheetRow(made.row, made.fields, made.kind), made))
        at = {"at": now.isoformat(timespec="seconds"), "dry_run": self.settings.dry_run}
        out = []
        told: set[str] = set()
        copies: Counter[str] = Counter()
        held: dict[str, list[tuple[list[str], Mapping[str, Any]]]] = {}
        for v in sorted(shown, key=lambda v: v.row.row):
            code_key = ip._key(v.row.code)
            copies[code_key] += 1
            line = self._line(v, copies[code_key])
            out.append({**line, "status": v.status})
            if v.status == HELD:  # what a dry run told is told once more when the runs are real
                held.setdefault(code_key, []).append(([("dry run: " if self.settings.dry_run else "") + r for r in v.reasons], {**at, "event": "held", **line}))
            elif v.status in (CREATED, EXISTS, DIFFERS):
                self.in_book.add(code_key)
        memory.forget_held(self.in_book - set(held))
        for key, lines in held.items():
            memory.hold(key, lines)
        # Every item that went in is told from the audit, so that a stop right after a save, or a row the reader leaves out, hides none.
        for key, made in self.audit.made.items():
            if made.saved_at and now - datetime.fromisoformat(made.saved_at) <= KEEP_EVENTS:
                key = "made:" + key
                told.add(key)
                verdict = self._made(rows.SheetRow(made.row, made.fields, made.kind), CREATED, made, made.reasons)
                memory.tell(key, made.saved_at, {**at, "event": "check" if made.status == "check" else "created", **self._line(verdict)})
        # And every style number that the tool added, by itself: its item may have been refused.
        for key, new in self.audit.classes.items():
            if now - datetime.fromisoformat(new.at) <= KEEP_EVENTS:
                key = "class:" + key
                told.add(key)
                made = self.audit.made.get(ip._key(new.line.code))
                there = made and made.saved_at or ip._key(new.line.code) in self.in_book
                reasons = ["class_made:" + new.line.values["ItemClass"], *self._is_near(new.near), *([] if there else ["class_without_item"])]
                memory.tell(key, new.at, {**at, "event": "new_class", **self._line(Verdict(new.line, "", reasons, fields=side_by_side(new.line.values, None, ("ItemClass", "ItemBrand"))))})
        for key in [k for k in memory.value["told"] if k not in told and k.startswith(("made:", "class:"))]:
            memory.tell(key, None)
        problems = [{"code": c, "message": self.problem_words.get(c) or PROBLEMS.get(c, f"The run stopped with the code {c}.")} for c in self.problems]
        memory.tell("problems", json.dumps([*sorted(self.problems), *sorted(self.problem_words.values())]) if problems else None,
                    {**at, "event": "problem", "reasons": self.problems, "message": " ".join(p["message"] for p in problems)})
        memory.forget_events(now - KEEP_EVENTS)
        memory.save()
        value = {"schema": RESULTS_SCHEMA, "written_at": now.isoformat(timespec="seconds"), "book": self.settings.book, "dry_run": self.settings.dry_run,
                 "read_at": self.read_at.isoformat() if self.read_at else None, "result": result, "problems": problems, "counts": counts, "rows": out,
                 "series": memory.value["series"], "events": memory.value["events"]}
        try:
            ap.publish_in_place(self.settings.queue_root / RESULTS_FILE, (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
        except OSError:
            self.problem("results_not_written")  # the next run writes the same events again
        try:
            ap.publish_in_place(self.settings.queue_root / STATUS_FILE, (json.dumps(self._status(result, now), indent=1) + "\n").encode("ascii"))
        except OSError:
            self.problem("status_not_written")

    def _status(self, result: str, now: datetime) -> dict[str, Any]:
        """How the run ended, for the daily health check. A run that breaks off before this leaves the old file, whose age tells."""
        code = self.problems[0] if self.problems else None
        return {"schema": STATUS_SCHEMA, "finished_at": now.astimezone(SGT).isoformat(timespec="seconds"), "book_live": self.settings.book == ap.LIVE_BOOK,
                "dry_run": self.settings.dry_run, "result": "attention" if code and result == "ok" else result,
                "code": code if code is None or STATUS_CODE_RE.fullmatch(code) else "unknown"}

    @staticmethod
    def _line(v: Verdict, copy: int = 1) -> dict[str, Any]:
        return {"row": v.row.row, "kind": v.row.kind, "item_code": v.row.code, "copy": copy, "description": v.row.values["Description"], "reasons": v.reasons,
                "message": " ".join(filter(None, (v.words.get(r, rows.message(r)) for r in v.reasons))), "fields": v.fields}

    # commands beside the run ---------------------------------------------

    def older_rows(self, write: bool, release: str | None) -> dict[str, Any]:
        if release is not None:
            try:
                codes = [line.strip() for line in Path(release).read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            except (OSError, ValueError):
                raise ap.PosterError("release_file_unreadable") from None
            if not codes or {rows.match_key(c) for c in codes} - set(self.audit.older or ()):
                raise ap.PosterError("release_file_has_other_codes")
            if write:
                self.audit.append("older_rows_released", codes=codes)
            return {"released" if write else "would_release": len(codes)}
        reading, book = self.reading(), self.reader.facts()
        listed = self.audit.older or {}
        codes = sorted({r.code for r in reading.rows if not book.has_item(r.code) and rows.match_key(r.code) not in listed})
        if write:
            self.audit.append("older_rows", codes=codes)
        return {"listed_before": len(listed), "listed_now" if write else "would_list": len(codes)}

    def resolve(self, code: str) -> dict[str, Any]:
        made = self.audit.made.get(ip._key(code))
        if made is None or made.status == "open":
            raise ap.PosterError("item_code_not_waiting")
        was = made.status
        self.audit.append("resolved", item_code=made.code)
        return {"was": was}

    def compare(self, path: Path, since: datetime) -> dict[str, Any]:
        """For every item made since then: what this tool would have written beside what AutoCount holds, and what the rules would have said."""

        reading, book = rows.read_rows(path, rows.SCOPE_ALL), self.reader.facts()
        rules, twice, same_items = self.rules(book), rows.twice_in_sheet(reading.rows), rows.SameItems(book, reading.sheet, rows.remember_sheet({}, reading.sheet, reading.read_at))
        by_key: dict[str, list[rows.SheetRow]] = {}
        for row in reading.rows:
            by_key.setdefault(ip._key(row.code), []).append(row)
        equal, not_in_sheet, details = 0, [], []
        differ, held = Counter(), Counter()
        other: dict[str, Counter[str]] = {c: Counter() for c in ip.DEFAULT_COLUMNS}
        items = self.reader.items_since(since)
        for item, units in items:
            for column, seen in other.items():
                seen[ip._flag(item[column]) or "(empty)"] += 1
            same = by_key.get(ip._key(item["ItemCode"]))
            if not same:
                not_in_sheet.append(str(item["ItemCode"]))
                continue
            row = same[0]
            missing, wrong = rules.problems(row)
            reasons = missing + (["duplicate_in_sheet"] if rows.match_key(row.code) in twice else []) + wrong + ["same_item:" + o.code for o in same_items.others(row)]
            wanted = rules.to_write(row)
            fields = differences(wanted, item, units)
            held.update({"same_item" if r.startswith("same_item:") else r for r in reasons})  # the screen shows no code
            differ.update(fields)
            equal += not fields
            if fields or reasons:
                details.append({"row": row.row, "item_code": row.code, "made_by": ip._flag(item["CreatedUserID"]), "made_at": str(item["CreatedTimeStamp"]),
                                "would_hold": reasons, "differs": side_by_side(wanted, held_values(item, units), fields)})
        counts = {"items": len(items), "in_sheet": len(items) - len(not_in_sheet), "all_fields_equal": equal, "differs_by_field": dict(differ.most_common()),
                  "rules_would_hold": dict(held.most_common())}
        path = self.settings.state_root / f"compare_{self.started.astimezone(SGT):%Y%m%d%H%M%S}.json"
        path.write_text(json.dumps({"since": since.isoformat(), "counts": counts, "columns_the_sheet_does_not_carry": {c: dict(n.most_common()) for c, n in other.items()},
                                    "not_in_sheet": not_in_sheet, "items": details}, ensure_ascii=False, indent=1), encoding="utf-8")
        return {**counts, "details_file": path.name}

    def example_rows(self, again: bool, changed: bool) -> dict[str, Any]:
        """Test book only. Writes the sheet reader's file itself, so that the proof does not wait for the sheet reader. A test book has no
        rows from before the start, so that list begins empty."""

        if self.settings.book != ap.TEST_BOOK:
            raise ap.PosterError("example_rows_test_book_only")
        target = self.settings.queue_root / ROWS_FILE
        if again or changed:
            made = [(r.row, dict(r.values)) for r in rows.read_rows(target, rows.SCOPE_NEW).rows]
            if not made or not all(rows.is_example_code(values["ItemCode"]) for _row, values in made):
                raise ap.PosterError("rows_file_is_not_the_example")
            made = rows.changed_example(made) if changed else made
        else:
            rules = self.rules(self.reader.facts())
            known = {name: rules.first_good(name) for name in rows.KNOWN_IN_BOOK}
            if None in known.values():
                raise ap.PosterError("example_rows_no_good_code")
            made = rows.example_rows(known, int(f"{self.started.astimezone(SGT):%Y%m%d%H%M%S}"), self.settings.may_be_empty)
        if self.audit.older is None:
            self.audit.append("older_rows", codes=[])
        ap.publish_in_place(target, rows.file_bytes(made, self.started, rows.SCOPE_NEW))
        return {"rows": len(made)}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

COMMANDS = ("check-config", "check-schema", "check-rights", "older-rows", "run", "compare", "resolve", "example-rows")


def main(argv: list[str] | None = None, *, reader_factory: Callable[[Settings], ItemReader] = ItemReader,
         bridge_factory: Callable[[Settings, ap.Ac2Credential], Any] = ItemBridge, cred_read: Callable[[str], tuple[str, str] | None] | None = None,
         clock: Callable[[], datetime] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="xb_item_poster", description="Creates new AutoCount stock items from checked rows of the product sheet. Dry run unless the settings say otherwise.")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--settings", required=True)
    parser.add_argument("--user", help="check-rights: the AutoCount user")
    parser.add_argument("--write", action="store_true", help="older-rows: keep the list")
    parser.add_argument("--release", help="older-rows: a text file with the codes to take off the list, one a line")
    parser.add_argument("--rows", help="compare: a rows file with every row of the sheet")
    parser.add_argument("--since", help="compare: items made on or after this date, such as 2026-08-01")
    parser.add_argument("--item-code", help="resolve: the item a person has looked at")
    parser.add_argument("--again", action="store_true", help="example-rows: the same rows as a second reading")
    parser.add_argument("--changed", action="store_true", help="example-rows: the same rows, the first one with another item code")
    args = parser.parse_args(argv)
    now = clock or (lambda: datetime.now(SGT))

    def emit(code: int, value: Mapping[str, Any]) -> int:
        print(json.dumps(value, default=str))
        return code

    try:
        settings = load_settings(args.settings)
        if args.command == "check-config":
            for folder in (settings.queue_root, *(settings.queue_root / f.parent for f in (ROWS_FILE, RESULTS_FILE, STATUS_FILE))):
                if not folder.is_dir():
                    raise ap.PosterError(f"{'queue' if folder == settings.queue_root else folder.name}_folder_missing")
            return emit(ap.EXIT_OK, {"ok": True, "book": settings.book, "dry_run": settings.dry_run, "max_new_items_per_run": settings.max_new_items_per_run,
                                     "expected_rights": settings.ac2["expected_rights"], "assembly_pins": sorted(settings.ac2["assembly_pins"])})
        since = datetime.combine(ap._iso_date(args.since, "since_invalid"), datetime.min.time()) if args.command == "compare" else None
        if args.command == "compare" and not args.rows or args.command == "resolve" and not args.item_code:
            raise ap.PosterError("option_missing")
        if args.command == "check-rights" and (not args.user or not ap.USER_ID_RE.match(args.user) or args.user.casefold() in ip.REFUSED_USERS):
            raise ap.PosterError("user_invalid")
    except ap.PosterError as exc:
        return emit(ap.EXIT_USAGE, {"ok": False, "error": exc.code})

    reader = reader_factory(settings)
    try:
        if args.command == "check-schema":
            missing = reader.missing_columns()
            return emit(ap.EXIT_ATTENTION if missing else ap.EXIT_OK, {"ok": not missing, "missing_columns": missing})
        if args.command == "check-rights":
            report = check_user(reader, args.user, settings.ac2["expected_rights"])
            return emit(ap.EXIT_OK if report["ok"] else ap.EXIT_ATTENTION, report)
        with ap.run_lock(settings.state_root):
            poster = Poster(settings, Audit(settings.state_root / "audit.jsonl", settings, now), Memory(settings.state_root / "state.json"), reader, bridge_factory,
                            lambda: ap.load_credential(settings.ac2["credential_target"], cred_read), now)
            if args.command == "run":
                return emit(*poster.run())
            answer = {"older-rows": lambda: poster.older_rows(args.write, args.release), "resolve": lambda: poster.resolve(args.item_code),
                      "compare": lambda: poster.compare(Path(args.rows), since), "example-rows": lambda: poster.example_rows(args.again, args.changed)}[args.command]()
            return emit(ap.EXIT_OK, {"ok": True, **answer})
    except ap.PosterError as exc:
        return emit(ap.EXIT_LOCKED if exc.code == "poster_already_running" else ap.EXIT_ATTENTION, {"ok": False, "error": exc.code})
    finally:
        reader.close()


if __name__ == "__main__":
    sys.exit(main())
