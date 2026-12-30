"""The product sheet's rows for the item poster (#546 slice N1): the file they arrive in, and the rules that say
whether a row may become a stock item.

Nothing here opens a database or AutoCount: the caller passes in what AutoCount holds (BookFacts). The form of the
file, with an example, is in docs/autocount2-automation/item_poster_runbook.md; the sheet reader is built from it.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping

for _folder in ("autocount-ap-poster", "autocount-item-probe"):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / _folder))

import xb_ap_poster as ap  # noqa: E402
import xb_item_probe as ip  # noqa: E402

ROWS_SCHEMA = "xb.item_rows.v1"
SCOPE_NEW, SCOPE_ALL = SCOPES = ("new", "all")  # rows whose code AutoCount's item list lacks (a run); every row (compare)
MAX_ROWS = {SCOPE_NEW: 5000, SCOPE_ALL: 100_000}
# The sheet's headings, spelled exactly like this: the 18 AutoCount columns, in the sheet's order.
HEADINGS = tuple(name for name, spec in ip.FIELDS.items() if spec.sheet)
KNOWN_IN_BOOK = (*ip.MASTERS, "UOM")  # AutoCount must already know the code
FLAGS = ("StockControl", "UDF_UOM_AutoSync")
# What settings.may_be_empty may name. The rest is needed for any item.
# Not the group, the type and the unit: AutoCount fills in an empty one by itself, with a value nobody chose.
CAN_BE_OPTIONAL = ("Desc2", "ItemBrand", "ItemCategory", "ItemClass", "LeadTime", "UDF_StockColour", "UDF_StockSize", "UDF_StockGender")

NUMBER_RE = re.compile(r"\A[0-9]{1,9}(?:\.[0-9]{1,8})?\Z")  # AutoCount keeps 8 decimals
ROUNDED_CODE_RE = re.compile(r"\A[0-9](?:\.[0-9]+)?[eE]\+?[0-9]+\Z")
SHEET_ERROR_RE = re.compile(r"\A(?:#(?:REF!|N/A|VALUE!|NAME\?|DIV/0!|NUM!|NULL!|ERROR!)|Loading\.\.\.)")
MAX_TEXT = 1000
NEW = "new"  # the only kind of line this version knows: a new item. Another kind refuses the file
KINDS = (NEW,)

# One plain sentence for each reason a row is not created. {field} is the sheet's heading.
REASONS = {
    "seen_once": "New or just changed: waits until two readings of the sheet show the same row.",
    "empty": "{field} is empty.",
    "sheet_error": "{field} shows an error in the sheet.",
    "code_has_blanks": "The item code has a blank before or after it.",
    "code_is_a_rounded_number": "The sheet turned the item code into a rounded number. Type it again as text.",
    "code_characters": "The item code is longer than 30 characters or has a character AutoCount codes do not use.",
    "example_code": "This is a made-up test code. It never goes into the real book.",
    "hidden_character": "{field} has a hidden character or a line break in it.",
    "duplicate_in_sheet": "The same item code is on more than one row of the sheet.",
    "like_an_older_row": "The code is nearly the same as that of a row from before the start. Correct it, or have that row taken off the list of older rows.",
    "barcode_clash": "Another item in AutoCount has this code as its barcode, or has nearly the same code.",
    "not_a_number": "{field} is not a plain number.",
    "zero": "{field} is 0.",
    "rate_not_1": "Rate is not 1.",
    "not_t_or_f": "{field} is neither T nor F.",
    "unknown": "AutoCount does not know this {field}. Add it in AutoCount or correct the sheet.",
    "too_long": "{field} is longer than AutoCount allows. It is never cut.",
    # after a try to create it
    "save_not_confirmed": "AutoCount gave no answer to the save. The next run looks whether the item is there.",
    "save_failed": "The item could not be saved this time. The next run tries again, three times in all.",
    "refused_by_autocount": "AutoCount refused this item. Correct the row; a changed row is tried again.",
    "saved_but_not_found": "AutoCount saved an item, but no item has this code. A person must look for it: it may be there under another code, or in another book.",
    "also_under_another_code": "AutoCount has this item, and one more item appeared under another code at the same time. A person must compare that one with the sheet.",
    "not_taken": "AutoCount did not take {field}, so nothing was saved.",
    "could_not_save": "The item could not be saved in three tries.",
    "made_before_and_gone": "This tool made the item before and somebody deleted it in AutoCount. It is not made again.",
    "already_there": "AutoCount already has this item, the same as the sheet.",
    "differs": "AutoCount holds another {field} than the sheet. This version changes nothing in it.",
    "older_row": "The row is from before the start, so no item is made of it.",
    "reads_back_different": "The item was created, but AutoCount holds another {field} than the sheet.",
}


def message(reason: str) -> str:
    """The plain sentence for a reason such as `zero:Price`."""
    name, _, heading = reason.partition(":")
    return REASONS[name].format(field=heading)


def match_key(value: Any) -> str:
    """A code in the one form that look-alikes share: capitals, blanks and, when it is all digits, zeros in front make no difference."""
    text = "".join(str(value if value is not None else "").split()).casefold()
    return (text.lstrip("0") or "0") if text.isascii() and text.isdigit() else text


# --------------------------------------------------------------------------
# The file
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SheetRow:
    row: int  # the sheet's row number, to find it again
    values: Mapping[str, str]  # by heading; every heading is there
    kind: str = NEW

    @property
    def code(self) -> str:
        return self.values["ItemCode"]

    @property
    def digest(self) -> str:
        """Changes when any value of the row changes; moving the row in the sheet does not change it."""
        return ap.sha256_hex(ap.canonical_bytes({"kind": self.kind, "values": dict(self.values)}))


@dataclass(frozen=True)
class Reading:
    read_at: datetime
    rows: tuple[SheetRow, ...]


def read_rows(path: Path, scope: str) -> Reading:
    """The rows file, checked whole: one wrong thing in it refuses the file, never a part of it."""

    try:
        raw = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        raise ap.PosterError("rows_file_missing") from None
    except (OSError, ValueError):
        raise ap.PosterError("rows_file_unreadable") from None
    if not isinstance(raw, dict) or set(raw) != {"schema", "payload", "payload_sha256"} or raw["schema"] != ROWS_SCHEMA:
        raise ap.PosterError("rows_file_schema")
    payload = raw["payload"]
    try:
        same = ap.sha256_hex(ap.canonical_bytes(payload)) == raw["payload_sha256"]
    except ValueError:  # half of a surrogate pair: no valid text
        same = False
    if not same:
        raise ap.PosterError("rows_file_checksum")
    if not isinstance(payload, dict) or set(payload) != {"read_at", "scope", "headings", "rows"} or payload["scope"] not in SCOPES:
        raise ap.PosterError("rows_file_schema")
    if payload["scope"] != scope:
        raise ap.PosterError("rows_file_scope")
    headings = payload["headings"]
    if not isinstance(headings, list) or not all(isinstance(h, str) for h in headings) or sorted(headings) != sorted(HEADINGS):
        raise ap.PosterError("rows_file_headings")
    if not isinstance(payload["rows"], list) or len(payload["rows"]) > MAX_ROWS[scope]:
        raise ap.PosterError("rows_file_too_many_rows")
    found = tuple(_row(r, headings) for r in payload["rows"])
    if len({r.row for r in found}) != len(found):
        raise ap.PosterError("rows_file_row")
    return Reading(_read_at(payload["read_at"]), found)


def _read_at(value: Any) -> datetime:
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise ap.PosterError("rows_file_read_at") from None
    if at.tzinfo is None:
        raise ap.PosterError("rows_file_read_at")
    return at


def _row(raw: Any, headings: list[str]) -> SheetRow:
    ok = (isinstance(raw, dict) and set(raw) == {"row", "kind", "values"} and type(raw["row"]) is int and raw["row"] > 0
          and isinstance(raw["values"], list) and len(raw["values"]) == len(headings) and all(isinstance(v, str) and len(v) <= MAX_TEXT for v in raw["values"]))
    if not ok:
        raise ap.PosterError("rows_file_row")
    if raw["kind"] not in KINDS:
        raise ap.PosterError("rows_file_kind")
    # Blanks around a value mean nothing, except around a code: that is another code to everyone who looks it up.
    values = {h: v if h == "ItemCode" else v.strip(" ") for h, v in zip(headings, raw["values"])}
    if not values["ItemCode"].strip():
        raise ap.PosterError("rows_file_row_without_code")
    return SheetRow(raw["row"], values, raw["kind"])


def file_bytes(rows: Iterable[tuple[int, Mapping[str, str]]], read_at: datetime, scope: str) -> bytes:
    """A rows file as the sheet reader writes it."""

    payload = {"read_at": read_at.isoformat(timespec="seconds"), "scope": scope, "headings": list(HEADINGS),
               "rows": [{"row": n, "kind": NEW, "values": [values[h] for h in HEADINGS]} for n, values in rows]}
    return json.dumps({"schema": ROWS_SCHEMA, "payload": payload, "payload_sha256": ap.sha256_hex(ap.canonical_bytes(payload))},
                      ensure_ascii=False, indent=1).encode("utf-8")


# --------------------------------------------------------------------------
# The rules
# --------------------------------------------------------------------------


@dataclass
class BookFacts:
    """What AutoCount holds. A code is compared the way its database does: capitals and a blank at the end make no difference."""

    items: Mapping[str, str]  # database key -> the item's code
    barcodes: Iterable[str]
    known: Mapping[str, Mapping[str, str]]  # KNOWN_IN_BOOK name -> database key -> AutoCount's own spelling
    lengths: Mapping[str, int]  # heading -> most characters; no entry: no limit
    _near: set[str] = field(init=False)

    def __post_init__(self) -> None:
        self._near = {match_key(code) for code in (*self.items.values(), *self.barcodes)}

    def has_item(self, code: str) -> bool:
        return ip._key(code) in self.items

    def clashes(self, code: str) -> bool:
        """The code of no item, and still taken by one: as its barcode, or but for zeros in front or blanks."""
        return not self.has_item(code) and match_key(code) in self._near


@dataclass(frozen=True)
class RowRules:
    book: BookFacts
    may_be_empty: frozenset[str] = frozenset()
    send_new_class: bool = False  # True: a style number AutoCount does not know is sent all the same
    live: bool = False

    def problems(self, row: SheetRow) -> tuple[list[str], list[str]]:
        """(what is not filled in yet, what is wrong). Both empty: the row may become an item, once it has settled."""

        missing, wrong = [], self._code(row.code)
        for name, value in row.values.items():
            if name != "ItemCode" and not value:
                missing += [] if name in self.may_be_empty else ["empty:" + name]
            elif SHEET_ERROR_RE.match(value):
                missing.append("sheet_error:" + name)
            elif name != "ItemCode":
                wrong += self._value(name, value)
        return missing, wrong

    def _code(self, code: str) -> list[str]:
        if SHEET_ERROR_RE.match(code):
            return []
        if code != code.strip():
            return ["code_has_blanks"]
        if ROUNDED_CODE_RE.match(code):
            return ["code_is_a_rounded_number"]
        if not ap.ITEM_CODE_RE.match(code):
            return ["code_characters"]
        if self.live and ip.ITEM_CODE_RE.match(code):
            return ["example_code"]
        return ["barcode_clash"] if self.book.clashes(code) else []

    def _value(self, name: str, value: str) -> list[str]:
        if not value.isprintable():
            return ["hidden_character:" + name]
        if name in ip.NUMBER_FIELDS:
            if not NUMBER_RE.match(value):
                return ["not_a_number:" + name]
            if name == "Rate":
                return [] if Decimal(value) == 1 else ["rate_not_1"]
            return [] if Decimal(value) else ["zero:" + name]
        if name in FLAGS:
            return [] if value in ("T", "F") else ["not_t_or_f:" + name]
        if name in KNOWN_IN_BOOK and ip._key(value) not in self.book.known[name] and not (name == "ItemClass" and self.send_new_class):
            return ["unknown:" + name]
        # The database counts a character outside the basic plane (an emoji) as two.
        limit = self.book.lengths.get(name)
        return ["too_long:" + name] if limit is not None and len(value.encode("utf-16-le")) // 2 > limit else []

    def first_good(self, name: str) -> str | None:
        """The first code of that AutoCount list which a row may carry as it stands. None: the list has none."""
        return next((c for c in sorted(self.book.known[name].values()) if c == c.strip() and not SHEET_ERROR_RE.match(c) and not self._value(name, c)), None)

    def to_write(self, row: SheetRow) -> dict[str, str]:
        """What AutoCount is given: the sheet's values, with AutoCount's own spelling of the codes it knows."""
        return {name: self.book.known[name].get(ip._key(value), value) if name in KNOWN_IN_BOOK and value else value for name, value in row.values.items()}


def twice_in_sheet(rows: Iterable[SheetRow]) -> set[str]:
    """The match_key of every code that is on more than one row."""
    return {key for key, n in Counter(match_key(r.code) for r in rows).items() if n > 1}


# --------------------------------------------------------------------------
# Made-up rows for the test book
# --------------------------------------------------------------------------


def example_rows(known: Mapping[str, str], first: int, good: int = 21) -> list[tuple[int, dict[str, str]]]:
    """Rows for the proof on the test book: `good` rows that become items, then one row for each rule that holds. `known`: one code
    of each list, from the book itself. The codes are the item probe's, so its `cleanup --write` removes the items again."""

    def make(n: int, **over: str) -> tuple[int, dict[str, str]]:
        code = f"XBPROBE-{first + n:014d}"
        return n + 2, {"ItemCode": code, "Description": f"XB EXAMPLE ITEM {n}", "Desc2": "Made by the item poster's test, safe to delete", **known,
                       "LeadTime": "EXAMPLE", "StockControl": "T", "Rate": "1", "Price": f"{100 + n}.9", "Cost": f"{40 + n}.25", "UDF_StockColour": "ExampleColour",
                       "UDF_StockSize": "L", "UDF_StockGender": "M", "UDF_UOM_AutoSync": "T", **over}

    rows = [make(n) for n in range(good)]
    bad = ({"Price": "0"}, {"Cost": ""}, {"ItemGroup": "NO-SUCH-GROUP"}, {"ItemClass": "NEW-CLASS"}, {"Description": "X" * 101}, {"Rate": "2"})
    rows += [make(good + i, **over) for i, over in enumerate(bad)]
    twice = make(good + len(bad))
    return rows + [twice, (twice[0] + 1, twice[1])]
