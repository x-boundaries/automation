"""The product sheet's rows for the item poster (#546 slice N1): the file they arrive in, and the rules that say
whether a row may become a stock item.

Nothing here opens a database or AutoCount: the caller passes in what AutoCount holds (BookFacts). The form of the
file, with an example, is in docs/autocount2-automation/item_poster_runbook.md; the sheet reader is built from it.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping

for _folder in ("scripts", "autocount-ap-poster", "autocount-item-probe"):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / _folder))

import barcodes  # noqa: E402
import xb_ap_poster as ap  # noqa: E402
import xb_item_probe as ip  # noqa: E402

ROWS_SCHEMA = "xb.item_rows.v1"
SCOPE_NEW, SCOPE_ALL = SCOPES = ("new", "all")  # rows whose code AutoCount's item list lacks (a run); every row (compare)
MAX_ROWS = {SCOPE_NEW: 5000, SCOPE_ALL: 100_000}
# The sheet's headings, spelled exactly like this: the 18 AutoCount columns, in the sheet's order.
HEADINGS = tuple(name for name, spec in ip.FIELDS.items() if spec.sheet)
# What says which item a line is: brand, style number, style name, size, colour and gender.
ITEM_IS = ("ItemBrand", "ItemClass", "Desc2", "UDF_StockSize", "UDF_StockColour", "UDF_StockGender")
# A complete line has all of these; only the gender may be empty. The stock export, too, reads DEFAULT as no size or colour (blank_values).
NO_VALUE = {"ItemBrand": ("",), "ItemClass": ("",), "Desc2": ("",), "UDF_StockSize": ("", "default"), "UDF_StockColour": ("", "default")}
KNOWN_HEADINGS = ("ItemCode", "Description", *ITEM_IS)  # what the file holds of a line whose code AutoCount has: no price, no cost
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
KNOWN = "known"  # a line that is only there to compare with: AutoCount had its code when the sheet was read
MANY_ROWS_GONE = 10  # more lines than this gone in one reading, without a new code for them: rows were deleted or not read
ON_SHEET, GONE, GONE_WITH_MANY = "", "gone", "gone_with_many"  # what is remembered of a code of the sheet

# One plain sentence for each reason a row is not created. {field} is the sheet's heading.
REASONS = {
    "seen_once": "New or just changed: waits until two readings of the sheet show the same row.",
    "empty": "{field} is empty.",
    "sheet_error": "{field} shows an error in the sheet.",
    "code_has_blanks": "The item code has a blank before or after it.",
    "code_is_a_rounded_number": "The sheet turned the item code into a rounded number. Type it again as text.",
    "wrong_check_digit": "The last digit does not fit the barcode: a digit is wrong.",
    "code_characters": "The item code is longer than 30 characters or has a character AutoCount codes do not use.",
    "example_code": "This is a made-up test code. It never goes into the real book.",
    "hidden_character": "{field} has a hidden character or a line break in it.",
    "duplicate_in_sheet": "The same item code is on more than one row of the sheet.",
    "like_an_older_row": "The code is nearly the same as that of a row from before the start. Correct it, or have that row taken off the list of older rows.",
    "same_item": "This item is there already, under the code {field}.",  # the run says where, and its stock
    "barcode_clash": "Another item in AutoCount has this code as its barcode, or has nearly the same code.",
    "not_a_number": "{field} is not a plain number.",
    "zero": "{field} is 0.",
    "rate_not_1": "Rate is not 1.",
    "not_t_or_f": "{field} is neither T nor F.",
    "unknown": "AutoCount does not know this {field}. Add it in AutoCount or correct the sheet.",
    "too_long": "{field} is longer than AutoCount allows. It is never cut.",
    # no reason to hold: the item is made, and its line says so
    "code_changed": "This line had the code {field} before.",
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
    known: tuple[SheetRow, ...] = ()  # the sheet's other lines, with KNOWN_HEADINGS only

    @property
    def sheet(self) -> tuple[SheetRow, ...]:
        """Every line of the sheet that has a code."""
        return (*self.rows, *self.known)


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
    if not isinstance(payload, dict) or set(payload) != {"read_at", "scope", "headings", "rows", "known_headings", "known"} or payload["scope"] not in SCOPES:
        raise ap.PosterError("rows_file_schema")
    if payload["scope"] != scope:
        raise ap.PosterError("rows_file_scope")
    for name, wanted in (("headings", HEADINGS), ("known_headings", KNOWN_HEADINGS)):
        headings = payload[name]
        if not isinstance(headings, list) or not all(isinstance(h, str) for h in headings) or sorted(headings) != sorted(wanted):
            raise ap.PosterError("rows_file_headings")
    for name, most in (("rows", MAX_ROWS[scope]), ("known", MAX_ROWS[SCOPE_ALL])):
        if not isinstance(payload[name], list) or len(payload[name]) > most:
            raise ap.PosterError("rows_file_too_many_rows")
    reading = Reading(_read_at(payload["read_at"]), tuple(_row(r, payload["headings"]) for r in payload["rows"]),
                      tuple(_known_row(r, payload["known_headings"]) for r in payload["known"]))
    if len({r.row for r in reading.sheet}) != len(reading.sheet):
        raise ap.PosterError("rows_file_row")
    return reading


def _read_at(value: Any) -> datetime:
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise ap.PosterError("rows_file_read_at") from None
    if at.tzinfo is None:
        raise ap.PosterError("rows_file_read_at")
    return at


def _row(raw: Any, headings: list[str]) -> SheetRow:
    if not isinstance(raw, dict) or set(raw) != {"row", "kind", "values"}:
        raise ap.PosterError("rows_file_row")
    line = _line_of(raw["row"], raw["values"], headings, raw["kind"])
    if line.kind not in KINDS:
        raise ap.PosterError("rows_file_kind")
    return line


def _known_row(raw: Any, headings: list[str]) -> SheetRow:
    """[row, one text for each heading]"""
    if not isinstance(raw, list) or not raw:
        raise ap.PosterError("rows_file_row")
    return _line_of(raw[0], raw[1:], headings, KNOWN)


def _line_of(row: Any, texts: Any, headings: list[str], kind: Any) -> SheetRow:
    ok = type(row) is int and row > 0 and isinstance(texts, list) and len(texts) == len(headings) and all(isinstance(v, str) and len(v) <= MAX_TEXT for v in texts)
    if not ok:
        raise ap.PosterError("rows_file_row")
    # Blanks around a value mean nothing, except around a code: that is another code to everyone who looks it up.
    values = {h: v if h == "ItemCode" else v.strip(" ") for h, v in zip(headings, texts)}
    if not values["ItemCode"].strip():
        raise ap.PosterError("rows_file_row_without_code")
    return SheetRow(row, values, kind)


def file_bytes(rows: Iterable[tuple[int, Mapping[str, str]]], read_at: datetime, scope: str) -> bytes:
    """A rows file as the sheet reader writes it."""

    payload = {"read_at": read_at.isoformat(timespec="seconds"), "scope": scope, "headings": list(HEADINGS),
               "rows": [{"row": n, "kind": NEW, "values": [values[h] for h in HEADINGS]} for n, values in rows], "known_headings": list(KNOWN_HEADINGS), "known": []}
    return json.dumps({"schema": ROWS_SCHEMA, "payload": payload, "payload_sha256": ap.sha256_hex(ap.canonical_bytes(payload))},
                      ensure_ascii=False, indent=1).encode("utf-8")


# --------------------------------------------------------------------------
# The rules
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Look:
    """What a line, or an item of AutoCount, says that it is: a short fingerprint. Two with the same one are the same item when
    `complete`; without a size or colour they only read the same. An empty mark: it says too little, or shows an error."""

    mark: str = ""
    complete: bool = False


def look_of(values: Mapping[str, Any]) -> Look:
    """Capitals and extra blanks make no difference; price, group and the like do not count."""
    text = {h: " ".join(unicodedata.normalize("NFKC", str(values[h] if values[h] is not None else "")).split()).casefold() for h in ("Description", *ITEM_IS)}
    if any(SHEET_ERROR_RE.match(str(values[h] or "").strip()) for h in text):
        return Look()
    complete = all(text[h] not in none for h, none in NO_VALUE.items())
    if not complete and not text["Description"]:
        return Look()
    parts = [text[h] for h in ITEM_IS] + ([] if complete else [text["Description"]])
    return Look(ap.sha256_hex(json.dumps(parts).encode("ascii"))[:20], complete)


@dataclass
class BookFacts:
    """What AutoCount holds. A code is compared the way its database does: capitals and a blank at the end make no difference."""

    items: Mapping[str, str]  # database key -> the item's code
    barcodes: Iterable[str]
    known: Mapping[str, Mapping[str, str]]  # KNOWN_IN_BOOK name -> database key -> AutoCount's own spelling
    lengths: Mapping[str, int]  # heading -> most characters; no entry: no limit
    looks: Mapping[str, Look] = field(default_factory=dict)  # database key -> what the item is
    inactive: frozenset[str] = frozenset()  # database keys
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
        return [*(["wrong_check_digit"] if barcodes.wrong_check_digit(code) else []), *(["barcode_clash"] if self.book.clashes(code) else [])]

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
# The same item under another code (owner decisions INT-AUT546-18 and -20, INT-AUT117-073)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Other:
    """Another code of the same item."""

    code: str
    in_book: bool
    row: int = 0  # its line on the sheet; 0: it has none
    maybe_before: bool = False  # the line may have had this code before, and that is not certain


def remember_sheet(sheet: Mapping[str, list[str]], before: Mapping[str, list[str]], lines: Iterable[SheetRow]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """What is known of the sheet after one more reading of it.
    `sheet`: database key -> [the code, the mark of its line, ON_SHEET or how it went]. `before`: a code that came -> the codes that
    were gone by then and whose line said the same. Row numbers play no part, so a sorted sheet changes nothing, and a code that
    stood on the sheet together with another one never becomes its new code."""

    now: dict[str, tuple[str, str]] = {}
    for line in lines:
        now.setdefault(ip._key(line.code), (line.code, look_of(line.values).mark))
    came = [key for key in now if key not in sheet]
    marks = {now[key][1] for key in came}
    went = {key for key, (_code, _mark, state) in sheet.items() if state == ON_SHEET and key not in now}
    how = GONE_WITH_MANY if sum(sheet[key][1] not in marks for key in went) > MANY_ROWS_GONE else GONE
    after = {key: [code, mark, how if key in went else state] for key, (code, mark, state) in sheet.items()}
    for key, (code, mark) in now.items():
        after[key] = [code, mark or (sheet[key][1] if key in sheet else ""), ON_SHEET]  # a formula that still loads says nothing new
    gone: dict[str, list[str]] = {}
    for key, (_code, mark, state) in after.items():
        if state != ON_SHEET and mark:
            gone.setdefault(mark, []).append(key)
    return after, {**before, **{key: gone[now[key][1]] for key in came if now[key][1] in gone}}


class SameItems:
    """Which other codes the item of a line has, and which code the line had before."""

    def __init__(self, book: BookFacts, lines: Iterable[SheetRow], sheet: Mapping[str, list[str]], before: Mapping[str, list[str]]):
        self.book, self.sheet, self.before = book, sheet, before
        self.lines: dict[str, SheetRow] = {}
        for line in lines:
            self.lines.setdefault(ip._key(line.code), line)
        self.looks = {key: look_of(line.values) for key, line in self.lines.items()}
        self.with_mark: dict[str, dict[str, None]] = {}  # the sheet's lines first
        for key, look in (*self.looks.items(), *book.looks.items()):
            self.with_mark.setdefault(look.mark, {})[key] = None
        self.replaced = {old for key, olds in before.items() if key in book.items for old in olds}  # by a code that is an item by now

    def _gone(self, key: str) -> list[str]:
        """The items that the line may have been before."""
        mark = self.looks[key].mark
        return [old for old in self.before.get(key, ()) if mark and self.sheet[old][1] == mark and old in self.book.items and old not in self.lines and old not in self.replaced]

    def old_code(self, line: SheetRow) -> str | None:
        """The item that this very line was before somebody changed its code. None: it was none, or that is not certain."""
        key = ip._key(line.code)
        gone = self._gone(key)
        if len(gone) != 1 or self.sheet[gone[0]][2] != GONE or any(gone[0] in self._gone(other) for other in self.before if other != key and other in self.lines):
            return None
        return self.book.items[gone[0]]

    def others(self, line: SheetRow) -> list[Other]:
        """The same item under other codes: lines of the sheet first. Look-alikes of the line's own code have a rule of their own."""
        key = ip._key(line.code)
        look, gone = self.looks[key], self._gone(key)
        same = [*(self.with_mark[look.mark] if look.complete else ()), *gone]
        found = {k: Other(self.book.items.get(k) or self.lines[k].code, k in self.book.items, self.lines[k].row if k in self.lines else 0, k in gone)
                 for k in same if k != key}
        return sorted((o for o in found.values() if match_key(o.code) != match_key(line.code)), key=lambda o: (not o.row, not o.maybe_before))


# --------------------------------------------------------------------------
# Made-up rows for the test book
# --------------------------------------------------------------------------


WRONG_DIGIT_EXAMPLE = "2000000000000"  # a made-up barcode whose last digit does not fit. It is always held, so there is nothing to clean up


def is_example_code(code: str) -> bool:
    return ip.ITEM_CODE_RE.match(code) is not None or code == WRONG_DIGIT_EXAMPLE


def changed_example(made: list[tuple[int, dict[str, str]]]) -> list[tuple[int, dict[str, str]]]:
    """The same rows after somebody wrote another code over that of the first one, whose item is made already."""
    (number, values), *rest = made
    code = values["ItemCode"]
    return [(number, {**values, "ItemCode": f"{code[:-14]}{int(code[-14:]) + 99:014d}"}), *rest]


def example_rows(known: Mapping[str, str], first: int, good: int = 21) -> list[tuple[int, dict[str, str]]]:
    """Rows for the proof on the test book: `good` rows that become items, then the rows that the rules hold. `known`: one code
    of each list, from the book itself. The codes are the item probe's, so its `cleanup --write` removes the items again."""

    def make(n: int, **over: str) -> tuple[int, dict[str, str]]:
        code = f"XBPROBE-{first + n:014d}"
        return n + 2, {"ItemCode": code, "Description": f"XB EXAMPLE ITEM {n}", "Desc2": f"Item poster test {n}, safe to delete", **known,
                       "LeadTime": "EXAMPLE", "StockControl": "T", "Rate": "1", "Price": f"{100 + n}.9", "Cost": f"{40 + n}.25", "UDF_StockColour": "ExampleColour",
                       "UDF_StockSize": "L", "UDF_StockGender": "M", "UDF_UOM_AutoSync": "T", **over}

    rows = [make(n) for n in range(good)]
    bad = ({"Price": "0"}, {"Cost": ""}, {"ItemGroup": "NO-SUCH-GROUP"}, {"ItemClass": "NEW-CLASS"}, {"Description": "X" * 101}, {"Rate": "2"})
    rows += [make(good + i, **over) for i, over in enumerate(bad)]
    twice = make(good + len(bad))
    rows += [twice, (twice[0] + 1, twice[1])]
    same = [make(n, Desc2="Item poster test, one item on two lines") for n in (len(rows), len(rows) + 1)]
    return rows + same + [make(len(rows) + 2, ItemCode=WRONG_DIGIT_EXAMPLE)]
