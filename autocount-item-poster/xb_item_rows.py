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
from dataclasses import astuple, dataclass, field, replace
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations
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
# With all of these a line says which item it is; only the gender may be empty. Without one of them, or with DEFAULT as its size or
# colour (the stock export reads that as none, too), its whole description must be the same as well.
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
CENT = Decimal("0.01")
NEW = "new"  # the only kind of line this version knows: a new item. Another kind refuses the file
KINDS = (NEW,)
KNOWN = "known"  # a line that is only there to compare with: AutoCount had its code when the sheet was read
MANY_ROWS_GONE = 10  # more codes than this gone in one reading, and no other line for their items: rows were deleted or not read
ON_SHEET = ""  # what is remembered of a code that stands on the sheet, in place of the time it went

# One plain sentence for each reason a row is not created. {field} is the sheet's heading.
REASONS = {
    "seen_once": "New or just changed: waits until two readings of the sheet show the same row.",
    "empty": "{field} is empty.",
    "sheet_error": "{field} shows an error in the sheet.",
    "code_has_blanks": "The item code has a blank inside it.",
    "code_is_a_rounded_number": "The sheet turned the item code into a rounded number. Type it again as text.",
    "wrong_check_digit": "The last digit does not fit, so a digit is wrong.",
    "code_characters": "The item code is longer than 30 characters or has a character AutoCount codes do not use.",
    "example_code": "This is a made-up test code. It never goes into the real book.",
    "hidden_character": "{field} has a hidden character or a line break in it.",
    "duplicate_in_sheet": "The same item code is on more than one row of the sheet.",
    "like_an_older_row": "The code is nearly the same as that of a row from before the start. Correct it, or have that row taken off the list of older rows.",
    "same_item": "This item is there already, under the code {field}.",  # the run says where, and its stock
    "not_certain": "This item may be there already, under the code {field}.",  # the same, where no other line of the item stands
    "near_class": "The style number is new, and nearly the same as {field}.",  # the run says which one, and where the other is
    "class_without_digit": "The style number {field} has no digit in it, and AutoCount does not know it.",
    "barcode_clash": "Another item in AutoCount has this code as its barcode, or has nearly the same code.",
    "not_a_number": "{field} is not a plain number.",
    "zero": "{field} is 0.",
    "rate_not_1": "Rate is not 1.",
    "not_t_or_f": "{field} is neither T nor F.",
    "unknown": "AutoCount does not know this {field}. Add it in AutoCount or correct the sheet.",
    "too_long": "{field} is longer than AutoCount allows. It is never cut.",
    # no reason to hold: the item is made, and its line says so
    "code_changed": "The sheet had this item as {field} before.",
    "new_class": "The style number {field} is new. AutoCount gets it together with this item.",
    # about a style number that this tool added
    "class_made": "AutoCount has the new style number {field} now.",
    "class_is_near": "It is nearly the same as {field}.",
    "class_without_item": "Its item is not in AutoCount yet.",
    # after a try to create it
    "save_not_confirmed": "AutoCount gave no answer to the save. The next run looks whether the item is there.",
    "save_failed": "The item could not be saved this time. The next run tries again, three times in all.",
    "refused_by_autocount": "AutoCount refused this item. Correct the row; a changed row is tried again.",
    "new_class_refused": "AutoCount refused the new style number {field}. Correct it, or add it in AutoCount by hand.",
    "new_class_right": "The tool's AutoCount user may not add a new style number: it lacks the right {field}.",
    "class_saved_but_not_found": "AutoCount saved the new style number {field}, but its list does not have it. A person must look: it may be in another book.",
    "saved_but_not_found": "AutoCount saved an item, but no item has this code. A person must look for it: it may be there under another code, or in another book.",
    "also_under_another_code": "AutoCount has this item, and one more item appeared under another code at the same time. A person must compare that one with the sheet.",
    "not_taken": "AutoCount did not take {field}, so nothing was saved.",
    "could_not_save": "The item could not be saved in three tries.",
    "made_before_and_gone": "This tool made the item before and somebody deleted it in AutoCount. It is not made again.",
    "already_there": "AutoCount already has this item, the same as the sheet.",
    "differs": "AutoCount holds another {field} than the sheet. This version changes nothing in it.",
    "older_row": "The row is from before the start, so no item is made of it.",
    "reads_back_different": "The item was created, but AutoCount holds another {field} than the sheet.",
    "setting_different": "The item was created, but AutoCount did not keep its setting {field} as the import sets it.",
}


def message(reason: str) -> str:
    """The plain sentence for a reason such as `zero:Price`."""
    name, _, heading = reason.partition(":")
    return REASONS[name].format(field=heading)


def match_key(value: Any) -> str:
    """A code in the one form that look-alikes share: capitals, blanks and, when it is all digits, zeros in front make no difference."""
    text = "".join(str(value if value is not None else "").split()).casefold()
    return (text.lstrip("0") or "0") if text.isascii() and text.isdigit() else text


def to_cents(cost: Any) -> Decimal:
    """A cost as the bulk import writes it: two decimals, half a cent up. On exact decimals, never on floating point (row 134)."""
    return Decimal(str(cost)).quantize(CENT, ROUND_HALF_UP)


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
    values = {h: v.strip(" ") for h, v in zip(headings, texts)}  # blanks around a value mean nothing, around a code neither (row 135)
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


def mark_of(values: Mapping[str, Any]) -> str:
    """What a line, or an item of AutoCount, says that it is: a short fingerprint. The same one is the same item. Capitals and extra
    blanks make no difference; price, group and the like do not count. Empty: it says too little, or shows an error."""
    text = {h: " ".join(unicodedata.normalize("NFKC", str(values[h] if values[h] is not None else "")).split()).casefold() for h in ("Description", *ITEM_IS)}
    if any(SHEET_ERROR_RE.match(str(values[h] or "").strip()) for h in text):
        return ""
    parts = ["" if text[h] in NO_VALUE.get(h, ()) else text[h] for h in ITEM_IS]  # DEFAULT and an empty field both say none
    if any(text[h] in none for h, none in NO_VALUE.items()):
        if not text["Description"]:
            return ""
        parts.append(text["Description"])
    return ap.sha256_hex(json.dumps(parts).encode("ascii"))[:20]


@dataclass(frozen=True)
class Style:
    """A style number, and what an item or a line of the sheet says about it."""

    code: str
    brand: str = ""
    name: str = ""
    gender: str = ""
    colour: str = ""
    size: str = ""
    row: int = 0  # the line of the sheet; 0: an item, or AutoCount's list of style numbers
    loading: bool = False  # one of the others shows an error or still loads, and counts as empty here

    @staticmethod
    def of(values: Mapping[str, Any], row: int = 0) -> Style:
        code, *about = (str(values[h] if values[h] is not None else "").strip() for h in ("ItemClass", "ItemBrand", "Desc2", "UDF_StockGender", "UDF_StockColour", "UDF_StockSize"))
        shown = ["" if SHEET_ERROR_RE.match(text) else text for text in about]
        return Style(code, *shown, row, loading=shown != about)


@dataclass
class BookFacts:
    """What AutoCount holds. A code is compared the way its database does: capitals and a blank at the end make no difference."""

    items: Mapping[str, str]  # database key -> the item's code
    barcodes: Iterable[str]
    known: Mapping[str, Mapping[str, str]]  # KNOWN_IN_BOOK name -> database key -> AutoCount's own spelling
    lengths: Mapping[str, int]  # heading -> most characters; no entry: no limit
    marks: Mapping[str, str] = field(default_factory=dict)  # database key -> what the item is
    inactive: frozenset[str] = frozenset()  # database keys
    styles: frozenset[Style] = frozenset()  # every style number that an item has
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
    send_new_class: bool = False  # True: a style number AutoCount does not know may be added together with the item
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
        if ROUNDED_CODE_RE.match(code):
            return ["code_is_a_rounded_number"]
        if not ap.ITEM_CODE_RE.match(code):
            return ["code_characters"]
        if self.live and ip.ITEM_CODE_RE.match(code):
            return ["example_code"]
        return [*(["code_has_blanks"] if " " in code else []), *(["wrong_check_digit"] if barcodes.wrong_check_digit(code) else []), *(["barcode_clash"] if self.book.clashes(code) else [])]

    def _value(self, name: str, value: str) -> list[str]:
        if not value.isprintable():
            return ["hidden_character:" + name]
        if name in ip.NUMBER_FIELDS:
            if not NUMBER_RE.match(value):
                return ["not_a_number:" + name]
            if name == "Rate":
                return [] if Decimal(value) == 1 else ["rate_not_1"]
            return [] if (to_cents(value) if name == "Cost" else Decimal(value)) else ["zero:" + name]
        if name in FLAGS:
            return [] if value in ("T", "F") else ["not_t_or_f:" + name]
        if name in KNOWN_IN_BOOK and ip._key(value) not in self.book.known[name] and not (name == "ItemClass" and self.send_new_class):
            return ["unknown:" + name]
        # The database counts a character outside the basic plane (an emoji) as two.
        limit = self.book.lengths.get(name)
        return ["too_long:" + name] if limit is not None and len(value.encode("utf-16-le")) // 2 > limit else []

    def new_class(self, row: SheetRow) -> str:
        """The row's style number, when AutoCount does not know it and the settings let the tool add it. Empty: nothing to add."""
        style = row.values["ItemClass"]
        return style if self.send_new_class and style and not SHEET_ERROR_RE.match(style) and ip._key(style) not in self.book.known["ItemClass"] else ""

    def first_good(self, name: str) -> str | None:
        """The first code of that AutoCount list which a row may carry as it stands. None: the list has none."""
        return next((c for c in sorted(self.book.known[name].values()) if c == c.strip() and not SHEET_ERROR_RE.match(c) and not self._value(name, c)), None)

    def to_write(self, row: SheetRow) -> dict[str, str]:
        """What AutoCount is given: the sheet's values, with AutoCount's own spelling of the codes it knows, and the cost in cents."""
        given = {name: self.book.known[name].get(ip._key(value), value) if name in KNOWN_IN_BOOK and value else value for name, value in row.values.items()}
        cost = given["Cost"]
        if NUMBER_RE.match(cost) and to_cents(cost) != Decimal(cost):
            given["Cost"] = f"{to_cents(cost).normalize():f}"
        return given


def twice_in_sheet(rows: Iterable[SheetRow]) -> set[str]:
    """The match_key of every code that is on more than one row."""
    return {key for key, n in Counter(match_key(r.code) for r in rows).items() if n > 1}


# --------------------------------------------------------------------------
# A new style number that may be a typing mistake (row 123)
# --------------------------------------------------------------------------

LOOK_ALIKE = str.maketrans("oil", "011")


def _plain(text: str) -> str:
    """Letters and digits only, in small letters."""
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def look(style: str) -> str:
    """The one form of style numbers that look the same: capitals, blanks and signs make no difference, nor do O and 0, or I, L and 1."""
    return _plain(style).translate(LOOK_ALIKE)


def one_slip(a: str, b: str) -> bool:
    """One typing mistake apart: a character is another one, is missing or too many, or two neighbours changed places."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        off = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        return len(off) == 1 or len(off) == 2 and off[1] == off[0] + 1 and a[off[0]] == b[off[1]] and a[off[1]] == b[off[0]]
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


NUMBERED_APART = 3  # so many products in AutoCount show that a brand numbers its styles this way


def set_apart(mine: Iterable[Style], others: Iterable[Style]) -> tuple[str, bool]:
    """What sets the lines of one style number apart from those of another one with the same name: their size, their colour, both, or
    nothing, as soon as they share one size of one colour. And whether the other number has several sizes or colours already, so that
    these lines look like one more of them."""

    here, there = ({(_variant(s.colour), _variant(s.size)) for s in styles} for styles in (mine, others))
    colours, sizes = ({pair[n] for pair in there} for n in (0, 1))
    if here & there:
        return "nothing", False
    if any(colour in colours for colour, _size in here):
        return "size", len(sizes) > 1
    return ("colour", len(colours) > 1) if any(size in sizes for _colour, size in here) else ("both", False)


def _variant(text: str) -> str:
    """A size or colour to compare; DEFAULT and an empty one both say none."""
    plain = _plain(text)
    return "" if plain == "default" else plain


def _may_equal(a: str, b: str) -> bool:
    return not a or not b or _plain(a) == _plain(b)


def _one_product(mine: Iterable[Style], others: Iterable[Style]) -> tuple[list[Style], list[Style]]:
    """Of two style numbers with one name, the lines whose brand and gender may be the same."""
    pairs = [(a, b) for a in mine for b in others if _may_equal(a.gender, b.gender) and _may_equal(a.brand, b.brand)]
    return list(dict.fromkeys(a for a, _b in pairs)), list(dict.fromkeys(b for _a, b in pairs))


class NearStyles:
    """Whether a new style number is nearly the same as another one of its brand, by what AutoCount and the sheet hold already; nobody
    keeps a list. Two numbers that look the same (`look`) always are, whatever the name.

    Vendors number their styles one after the other, so one typing mistake apart (`one_slip`) is mostly another style, also with the same
    name and gender: many brands give each colour or each size a number of its own. It is a likely mistake (row 137) when the name is the
    same, the gender is no other one, and
    - the other number has several sizes, or several colours, and the new lines are one more of them; or
    - AutoCount's own items do not show that the brand numbers its styles that way: fewer than NUMBERED_APART of its products (style
      names) have numbers that are as near and set apart by the same (`set_apart`). One product counts once, however many numbers it has
      (row 138). Two digits that changed places are counted by themselves, as numbers that go up by one rarely give such a pair. The
      sheet's new lines do not count: a number dragged down the sheet looks the same.
    A near number that is no likely mistake goes in, and is told (`beside`): for such a brand only a person can see whether it is right.
    All lines of one new number get one answer, as the first one that goes in would bring the number into AutoCount.

    An item without a brand or a name could be anything, so that counts as the same. So does a cell of the sheet that still loads, but
    then the answer is not final (`loading`): mostly the cell is there at the next reading."""

    def __init__(self, book: BookFacts, lines: Iterable[SheetRow]):
        self._look: dict[str, list[Style]] = {}
        self._name: dict[str, dict[str, list[Style]]] = {}  # by the style name, as letters and digits, then by the look of the number
        self._lines: dict[str, list[Style]] = {}  # the sheet's lines by their style number
        self._items: dict[str, dict[str, dict[str, list[Style]]]] = {}  # AutoCount's by brand, name and look
        self._habits: dict[str, Counter[tuple[str, bool]]] = {}
        self._slips: dict[tuple[str, str], list[tuple[Style, bool]]] = {}
        in_use = {ip._key(s.code) for s in book.styles}
        unused = (Style(code) for key, code in book.known["ItemClass"].items() if key not in in_use)
        said = ((line, Style.of(line.values, line.row)) for line in lines)
        # AutoCount's own item says what a loading line is, unless the sheet gives it another style number (row 130).
        on_sheet = {astuple(replace(s, row=0)): s for line, s in said  # each once
                    if not (s.loading and book.has_item(line.code) and ip._key(s.code) in in_use)}.values()
        for style in (*sorted(book.styles, key=astuple), *on_sheet):
            if style.code and not SHEET_ERROR_RE.match(style.code):
                seen_as, name = look(style.code), _plain(style.name)
                self._look.setdefault(seen_as, []).append(style)
                self._name.setdefault(name, {}).setdefault(seen_as, []).append(style)
                if style.row:
                    self._lines.setdefault(ip._key(style.code), []).append(style)
                elif name and not style.loading:
                    self._items.setdefault(_plain(style.brand), {}).setdefault(name, {}).setdefault(seen_as, []).append(style)
        for style in unused:  # nothing says what they are, so only the look of the number counts
            self._look.setdefault(look(style.code), []).append(style)

    def of(self, row: SheetRow) -> Style | None:
        """The other one: a certain answer first, then one that looks the same, then AutoCount's. None: there is none."""
        new = Style.of(row.values, row.row)
        found = [(s.loading, n, s.row > 0, s.code, s.row, s) for n, styles in enumerate((self._look.get(look(new.code), ()), [s for s, likely in self._one_slip_away(new) if likely])) for s in styles
                 if ip._key(s.code) != ip._key(new.code) and _may_equal(s.brand, new.brand)]
        return min(found, key=lambda one: one[:5])[5] if found else None

    def beside(self, row: SheetRow) -> str:
        """For a line that goes in, as `of` knows nothing against it: the style number of the same product that is nearly the same all the
        same. Empty: there is none."""
        return min((s.code for s, _likely in self._one_slip_away(Style.of(row.values, row.row))), default="")

    def _one_slip_away(self, new: Style) -> list[tuple[Style, bool]]:
        """The same product under a number that is nearly the same, by all lines of this number and brand; and whether this one is a
        likely mistake."""
        key = ip._key(new.code), _plain(new.brand)
        if key not in self._slips:
            by_name: dict[str, list[Style]] = {}
            for line in self._lines.get(key[0], ()):
                if _may_equal(line.brand, new.brand):
                    by_name.setdefault(_plain(line.name), []).append(line)
            self._slips[key] = [s for name, lines in by_name.items() for s in self._mistyped(name, lines)]
        return self._slips[key]

    def _mistyped(self, name: str, lines: list[Style]) -> Iterable[tuple[Style, bool]]:
        number = look(lines[0].code)
        near: dict[str, list[Style]] = {}
        for looks in [self._name.get(n, {}) for n in (name, "")] if name else self._name.values():
            for other, styles in looks.items():
                if one_slip(number, other):
                    near.setdefault(other, []).extend(styles)
        for other, styles in near.items():
            mine, others = _one_product(lines, styles)
            certain = [[s for s in group if not s.loading] for group in (mine, others)]
            likely = all(certain) and self._likely(*certain, sorted(number) == sorted(other))
            if likely or certain == [mine, others]:
                yield from ((s, likely) for s in others if not s.loading)
            else:
                yield from ((replace(s, loading=True), True) for s in others)

    def _likely(self, mine: list[Style], others: list[Style], swapped: bool) -> bool:
        by, one_more = set_apart(mine, others)
        return one_more or self._numbered_apart(_plain(mine[0].brand))[by, swapped] < NUMBERED_APART

    def _numbered_apart(self, brand: str) -> Counter[tuple[str, bool]]:
        """How many of the brand's products in AutoCount have numbers that are one slip apart, by what sets those apart."""
        if brand not in self._habits:
            self._habits[brand] = Counter()
            for looks in self._items.get(brand, {}).values():
                found: set[tuple[str, bool]] = set()
                for a, b in combinations(looks, 2):
                    if one_slip(a, b):
                        mine, others = _one_product(looks[a], looks[b])
                        ways = {set_apart(mine, others), set_apart(others, mine)} if mine else ()
                        found |= {(by, sorted(a) == sorted(b)) for by, one_more in ways if not one_more}
                self._habits[brand].update(found)
        return self._habits[brand]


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


@dataclass(frozen=True)
class OldCodes:
    """The codes under which the sheet had the item of a line before, when that line is the only one of the item now."""

    codes: tuple[str, ...]
    went: datetime


def remember_sheet(sheet: Mapping[str, list[str]], lines: Iterable[SheetRow], read_at: datetime) -> dict[str, list[str]]:
    """What is known of the sheet after one more reading of it: database key -> [the code, the mark of its line, when it went].
    ON_SHEET in place of the time: it stands there. Row numbers play no part, so a sorted sheet changes nothing."""

    now: dict[str, SheetRow] = {}
    for line in lines:
        now.setdefault(ip._key(line.code), line)
    after = {key: [code, mark, went or read_at.isoformat()] for key, (code, mark, went) in sheet.items() if key not in now}
    for key, line in now.items():
        after[key] = [line.code, mark_of(line.values) or (sheet[key][1] if key in sheet else ""), ON_SHEET]  # a formula that still loads says nothing new
    return after


class SameItems:
    """Which other codes the item of a line has, and under which one the sheet had it before. One line for an item is the rule
    (INT-AUT546-20). So with a second line on the sheet nothing is guessed: the lines are named. Without one, the item has a new code."""

    def __init__(self, book: BookFacts, lines: Iterable[SheetRow], sheet: Mapping[str, list[str]]):
        self.book, self.sheet = book, sheet
        self.lines: dict[str, SheetRow] = {}
        for line in lines:
            self.lines.setdefault(ip._key(line.code), line)
        self.standing: dict[str, list[str]] = {}  # mark -> the codes on the sheet, by what their lines said last
        self.gone: dict[str, list[str]] = {}  # mark -> the items whose code is off the sheet
        for key, (_code, mark, went) in sheet.items():
            if mark and (went == ON_SHEET or key in book.items):
                (self.standing if went == ON_SHEET else self.gone).setdefault(mark, []).append(key)
        self.in_book: dict[str, list[str]] = {}
        for key, mark in book.marks.items():
            self.in_book.setdefault(mark, []).append(key)
        lost = Counter(went for _code, mark, went in sheet.values() if went != ON_SHEET and mark not in self.standing)
        self.many_lost = {went for went, count in lost.items() if count > MANY_ROWS_GONE}

    def _went_last(self, line: SheetRow) -> tuple[list[str], str]:
        """The codes of the item that went last, all in one reading, and when. None as long as another line of the item stands: one that
        says so itself, or one whose code AutoCount has as this item, whatever its words say."""
        key = ip._key(line.code)
        mark = self.sheet[key][1]
        gone = self.gone.get(mark, [])
        if not gone or self.standing[mark] != [key] or any(k in self.lines for k in self.in_book.get(mark, ()) if k != key):
            return [], ""
        last = max(self.sheet[k][2] for k in gone)
        return [k for k in gone if self.sheet[k][2] == last], last

    def old_codes(self, line: SheetRow) -> OldCodes | None:
        """None: there are none, or that is not certain."""
        keys, went = self._went_last(line)
        if not keys or went in self.many_lost:
            return None
        return OldCodes(tuple(self.book.items[k] for k in keys), datetime.fromisoformat(went))

    def others(self, line: SheetRow) -> list[Other]:
        """The same item under other codes: lines of the sheet first. Look-alikes of the line's own code have a rule of their own."""
        key = ip._key(line.code)
        mark, (before, _went) = self.sheet[key][1], self._went_last(line)
        same = dict.fromkeys([*self.standing.get(mark, ()), *before, *(self.in_book.get(mark, ()) if mark else ())])
        found = [Other(self.book.items.get(k) or self.lines[k].code, k in self.book.items, self.lines[k].row if k in self.lines else 0, k in before)
                 for k in same if k != key]
        return sorted((o for o in found if match_key(o.code) != match_key(line.code)), key=lambda o: (not o.row, not o.maybe_before))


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


def example_rows(known: Mapping[str, str], first: int, may_be_empty: Iterable[str] = (), good: int = 21) -> list[tuple[int, dict[str, str]]]:
    """Rows for the proof on the test book: `good` rows that become items, then the rows that the rules hold. `known`: one code
    of each list, from the book itself. The codes are the item probe's, so its `cleanup --write` removes the items again. The second
    row has a third decimal in its cost and a blank after its code; the third one has nothing in `may_be_empty`."""

    def make(n: int, **over: str) -> tuple[int, dict[str, str]]:
        code = f"XBPROBE-{first + n:014d}"
        return n + 2, {"ItemCode": code, "Description": f"XB EXAMPLE ITEM {n}", "Desc2": f"Item poster test {n}, safe to delete", **known,
                       "LeadTime": "EXAMPLE", "StockControl": "T", "Rate": "1", "Price": f"{100 + n}.9", "Cost": f"{40 + n}.25", "UDF_StockColour": "ExampleColour",
                       "UDF_StockSize": "L", "UDF_StockGender": "M", "UDF_UOM_AutoSync": "T", **over}

    rows = [make(n) for n in range(good)]
    rows[1][1].update(ItemCode=rows[1][1]["ItemCode"] + " ", Cost="41.245")
    rows[2][1].update(dict.fromkeys(may_be_empty, ""))
    # NEW-CLASS below is held whatever new_item_class says: it has no digit
    bad = ({"Price": "0"}, {"Cost": ""}, {"ItemGroup": "NO-SUCH-GROUP"}, {"ItemClass": "NEW-CLASS"}, {"Description": "X" * 101}, {"Rate": "2"})
    rows += [make(good + i, **over) for i, over in enumerate(bad)]
    twice = make(good + len(bad))
    rows += [twice, (twice[0] + 1, twice[1])]
    same = [make(n, Desc2="Item poster test, one item on two lines") for n in (len(rows), len(rows) + 1)]
    rows += [*same, make(len(rows) + 2, ItemCode=WRONG_DIGIT_EXAMPLE)]
    # Two items of one new style number, which `send` adds once.
    style = {"ItemClass": f"XBPROBE-{first % 10**12:012d}", "Desc2": f"Item poster test, new style of {first}"}
    return rows + [make(len(rows) + i, UDF_StockSize=size, **style) for i, size in enumerate(("M", "L"))]
