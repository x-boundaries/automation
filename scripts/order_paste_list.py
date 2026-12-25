"""A supplier's confirmed order, checked and ready to paste into AutoCount's own purchase order screen (#546 row 11).

Runs on the server PC as the scheduled task \\XB\\XB-OrderPasteList, every 10 minutes. Staff drop the confirmed order
(.xlsx or .csv) into the supplier's folder. Each run looks for files without a result and, for each one,

  1. finds the order lines by the exact headings that the settings name for this supplier (its layouts). A file that
     fits no layout is refused: nothing is guessed. What the job does not read or use is named in the summary,
  2. finds each line's item in the hourly AutoCount item list by barcode or exact item code, never by its name,
  3. compares each price with the last one in AutoCount's purchase documents,
  4. writes "<file> - checked.xlsx" into the folder Checked beside the file: a summary, what to check first, and the
     lines under AutoCount's own column names, ready for its Paste Item Detail Only.

A person pastes and saves the order. This job never opens AutoCount and never changes the dropped file.

A checked file is left alone until the file or the paste columns change, or its result is deleted. While the item list or the price file is
too old, the result says "not checked yet" and the file is tried again every run.

Commands:
  check-settings --config FILE   validate the settings file only
  run --config FILE              the scheduled run

Exit codes: 0 done; 1 a file waits for fresh AutoCount files or could not be read or written; 2 settings invalid;
3 internal error (no detail printed). The printed line holds counts and codes, and for wrong paste columns what to correct.

Standard library only. Reads the item list as scripts/restock_list.py does. Docs: docs/order_paste_list.md
"""

import argparse
import csv
import hashlib
import io
import json
import re
import struct
import sys
import zipfile
import zlib
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import marketplace_statements as ms  # noqa: E402  (the Excel reader)
import restock_list as rl  # noqa: E402  (the item list reader)
from sales_margin_xlsx import Style, Workbook  # noqa: E402

sw = rl.sw

SETTINGS_SCHEMA = "xb.order_paste_list.settings.v1"
# The hourly AR/AP export's file (scripts/autocount_purchase_documents.py).
PRICES_FILE, PRICES_SCHEMA = "ac2_purchase_documents_latest.json.gz", "xb.ac2.purchase_documents"

RESULT_FOLDER, RESULT_ENDING = "Checked", " - checked.xlsx"
SUMMARY, CHECK_FIRST, READY = "Summary", "Check first", "Ready to paste"
FINGERPRINT = "Fingerprint of the file and the paste columns"
MAX_FILE_BYTES = 32 * 1024 * 1024
HEADING_ROWS = 40  # how far down the headings may start
MAX_TEXT = 200

SETTINGS_KEYS = {"schema", "orders_folder", "stock_folder", "prices_folder", "max_age_minutes", "price_rise_percent",
                 "price_fall_percent", "paste_tested_on", "paste_columns", "suppliers"}
SUPPLIER_KEYS = {"folder", "currency", "overseas", "tax_code", "layouts"}
LAYOUT_KEYS = {"name", "columns", "totals", "not_lines", "not_order_sheets", "rows_without_quantity"}
COLUMN_FIELDS = {"barcode", "item_code", "quantity", "price", "currency", "order_no", "description"}
# AutoCount's own names for the columns that this job fills. Its paste goes by these names, not by the order of the columns.
# "Unit Price" with a space is ignored without a warning, and AutoCount fills in a price of its own (paste test, 25 Dec 2026).
PASTE_HEADINGS = {"item_code": "ItemCode", "description": "Description", "unit": "UOM", "quantity": "Qty", "price": "UnitPrice",
                  "tax_code": "TaxCode"}
PASTE_FIELDS = tuple(PASTE_HEADINGS)
# Every column of the purchase order lines, as AutoCount's Copy As Spreadsheet names them.
AUTOCOUNT_COLUMNS = (
    "ItemCode", "PackageCode", "PackageDetailItemCode", "Description", "Desc2", "UOM", "UserUOM", "BatchNo", "ProjNo", "DeptNo",
    "Qty", "FOCQty", "UnitPrice", "Discount", "SubTotal", "TaxCode", "TaxRate", "SalesExemptionNo", "DeliveryDate",
    "EstimatedDeliveryDate", "Transferable", "AddToSubTotal", "PrintOut", "Location", "Numbering", "FurtherDescription", "UDF_ISku",
    "UDF_PostISku", "UDF_Id")
PRICE_DECIMALS = 2  # AutoCount rounds a pasted price to this many
PASTE_NEEDS = ("item_code", "quantity", "price")
FOLDER_RE = re.compile(r"^[^\x00-\x1f<>:\"/\\|?*]{1,80}$")
NOT_TEXT_RE = re.compile("[\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]+")
# What a damaged or odd workbook can raise while it is read from memory.
UNREADABLE = (zipfile.BadZipFile, zlib.error, struct.error, ET.ParseError, EOFError, OSError, RuntimeError, LookupError, ValueError,
              TypeError, AttributeError)
A_DATE, NO_RESULT = "a date", "a formula without a result"  # the text of a cell that holds no usable value
DATE_FORMATS = {str(n) for n in (*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59))}  # Excel's own ones
LARGEST_NUMBER = 10 ** 9
NUMBER_RE = re.compile(r"^-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?(?:[eE][+-]?\d{1,2})?$", re.ASCII)


# --------------------------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------------------------- #

def _words(value, longest=80):
    """A filled-in text of the settings."""
    return isinstance(value, str) and value == value.strip() and 0 < len(value) <= longest and sw.PLACEHOLDER not in value


def _layout(raw):
    code = "settings_layouts_invalid"
    sw._require(isinstance(raw, dict) and {"name", "columns"} <= set(raw) <= LAYOUT_KEYS and _words(raw["name"]), code)
    columns, totals = raw["columns"], raw.get("totals", {})
    sw._require(isinstance(columns, dict) and {"quantity", "price"} <= set(columns) <= COLUMN_FIELDS
                and bool({"barcode", "item_code"} & set(columns)) and all(_words(h) for h in columns.values()), code)
    sw._require(len({_same(h) for h in columns.values()}) == len(columns), code)
    sw._require(isinstance(totals, dict) and set(totals) <= {"units", "amount"}
                and all(isinstance(t, dict) and set(t) == {"label", "column"} and all(_words(v) for v in t.values())
                        for t in totals.values()), code)
    empty, not_lines, not_sheets = raw.get("rows_without_quantity", "check"), raw.get("not_lines", []), raw.get("not_order_sheets", [])
    sw._require(empty in ("check", "not_ordered") and all(isinstance(v, list) and all(map(_words, v)) for v in (not_lines, not_sheets)), code)
    return Layout(raw["name"], columns, totals, tuple(map(_same, not_lines)), frozenset(map(_same, not_sheets)), empty == "not_ordered")


def _supplier(raw):
    sw._require(isinstance(raw, dict) and set(raw) == SUPPLIER_KEYS and _words(raw["folder"])
                and FOLDER_RE.match(raw["folder"]) is not None and raw["folder"].casefold() != RESULT_FOLDER.casefold()
                and isinstance(raw["currency"], str) and re.fullmatch("[A-Z]{3}", raw["currency"]) is not None
                and isinstance(raw["overseas"], bool), "settings_suppliers_invalid")
    # An overseas order carries no GST code; a local one must name its own.
    sw._require(raw["tax_code"] == "" if raw["overseas"] else _words(raw["tax_code"], 20), "settings_tax_code_invalid")
    sw._require(isinstance(raw["layouts"], list) and bool(raw["layouts"]), "settings_layouts_invalid")
    return Supplier(raw["folder"], raw["currency"], raw["overseas"], raw["tax_code"], tuple(map(_layout, raw["layouts"])))


class PasteHeadingsWrong(sw.SettingsError):
    """Paste columns that AutoCount would refuse, or worse, ignore. `why` says what to correct, without a value of the settings."""

    def __init__(self, why):
        super().__init__("settings_paste_headings_invalid")
        self.why = why


def _check_paste_headings(columns):
    if columns[0].get("field") != "item_code":
        raise PasteHeadingsWrong("The first paste column must be ItemCode. AutoCount refuses the paste otherwise.")
    free = set(AUTOCOUNT_COLUMNS) - set(PASTE_HEADINGS.values())  # what a fixed text may use, each once
    for place, column in enumerate(columns, 1):
        if "field" in column:
            if column["heading"] != PASTE_HEADINGS[column["field"]]:
                raise PasteHeadingsWrong("Paste column %d must have the heading %s, spelled exactly like that. With another one "
                                         "AutoCount refuses the paste, or ignores the column without a warning." % (place, PASTE_HEADINGS[column["field"]]))
        elif column["heading"] not in free:
            raise PasteHeadingsWrong("Paste column %d has a fixed text: its heading must be another column name of AutoCount, and "
                                     "stand once. The runbook lists them." % place)
        else:
            free.remove(column["heading"])


def parse_settings(raw):
    """Check every value; raise SettingsError with a closed code on the first problem."""
    sw._require(isinstance(raw, dict), "settings_not_object")
    sw._require(set(raw) - {"_comment"} == SETTINGS_KEYS, "settings_keys")
    sw._require(raw["schema"] == SETTINGS_SCHEMA, "settings_schema")
    s = {key: sw._folder(raw[key], "settings_%s_invalid" % key) for key in ("orders_folder", "stock_folder")}
    s["prices_folder"] = None if raw["prices_folder"] is None else sw._folder(raw["prices_folder"], "settings_prices_folder_invalid")
    sw._require(sw._int_in(raw["max_age_minutes"], 10, 1440), "settings_max_age_minutes_invalid")
    for key in ("price_rise_percent", "price_fall_percent"):
        sw._require(sw._int_in(raw[key], 0, 100), "settings_%s_invalid" % key)
    tested = raw["paste_tested_on"]
    try:
        sw._require(tested is None or date.fromisoformat(tested).isoformat() == tested, "settings_paste_tested_on_invalid")
    except (TypeError, ValueError):
        raise sw.SettingsError("settings_paste_tested_on_invalid") from None
    columns = raw["paste_columns"]
    sw._require(isinstance(columns, list) and all(
        isinstance(c, dict) and set(c) in ({"heading", "field"}, {"heading", "text"}) and isinstance(c["heading"], str)
        and (c.get("field") in PASTE_FIELDS if "field" in c else isinstance(c["text"], str)) for c in columns),
        "settings_paste_columns_invalid")
    fields = [c["field"] for c in columns if "field" in c]
    sw._require(len(set(fields)) == len(fields) and set(PASTE_NEEDS) <= set(fields), "settings_paste_columns_invalid")
    _check_paste_headings(columns)
    sw._require(isinstance(raw["suppliers"], list) and bool(raw["suppliers"]), "settings_suppliers_invalid")
    suppliers = {s.folder.casefold(): s for s in map(_supplier, raw["suppliers"])}
    sw._require(len(suppliers) == len(raw["suppliers"]), "settings_suppliers_invalid")
    s.update(max_age_minutes=raw["max_age_minutes"], price_rise_percent=raw["price_rise_percent"],
             price_fall_percent=raw["price_fall_percent"], paste_tested_on=tested, paste_columns=columns, suppliers=suppliers)
    return s


@dataclass(frozen=True)
class Layout:
    name: str
    columns: dict  # field -> heading
    totals: dict  # "units" or "amount" -> the label of the row and the heading of the column it stands in
    not_lines: tuple  # how the cell begins that marks a row as no order line
    not_order_sheets: frozenset  # the names of sheets that are never the order
    empty_is_not_ordered: bool


@dataclass(frozen=True)
class Supplier:
    folder: str
    currency: str
    overseas: bool
    tax_code: str
    layouts: tuple


# --------------------------------------------------------------------------------------------- #
# The dropped file: sheets, headings, lines
# --------------------------------------------------------------------------------------------- #

class Refused(Exception):
    """This file cannot be checked as it is. The text is for the person who dropped it."""


class NotYet(Exception):
    """AutoCount's files are too old or unreadable now: the same file is tried again next run."""


@dataclass
class Line:
    row: int
    order_no: str
    code: str  # the barcode or item code as the file has it
    description: str
    quantity: object  # Decimal, or None when it cannot be used
    price: object
    problems: list = field(default_factory=list)
    is_new: bool = False
    item: dict = None  # AutoCount's item, once found
    price_change: str = ""  # a rise or fall above the set level
    is_rise: bool = False

    @property
    def ready(self):
        return not self.problems

    @property
    def is_rounded(self):
        """Whether AutoCount changes this price when it is pasted."""
        return self.price is not None and self.price != round(self.price, PRICE_DECIMALS)

    @property
    def price_notes(self):
        """What to look at in a price that is used as it is."""
        rounded = "The price %s has more than %d decimals: AutoCount rounds it to %d" % (self.price, PRICE_DECIMALS, PRICE_DECIMALS)
        return ([self.price_change] if self.price_change else []) + ([rounded] if self.is_rounded else [])


@dataclass(frozen=True)
class Row:
    """One row of a sheet that has something in it."""

    number: int  # as Excel shows it
    cells: dict  # column -> text
    hidden: bool = False
    unclear: frozenset = frozenset()  # columns with a number that can mean two things: 1.250
    width: int = 0  # the cells of a CSV row

    def plain_number(self, column):
        return None if column in self.unclear else number(self.cells.get(column))


@dataclass(frozen=True)
class Table:
    """One sheet of the file."""

    rows: list
    hidden: bool = False
    is_comma_file: bool = False  # a CSV file in which a comma parts the cells


@dataclass
class Order:
    """The lines of one file, what the supplier's own totals say, and all that is not a line."""

    layout: Layout
    sheet: str
    lines: list = field(default_factory=list)
    totals: dict = field(default_factory=lambda: {"units": None, "amount": None})
    not_ordered: int = 0
    hidden_lines: list = field(default_factory=list)  # this and the next five: row numbers
    not_read: list = field(default_factory=list)
    above: list = field(default_factory=list)
    words: list = field(default_factory=list)
    sums: list = field(default_factory=list)
    known: list = field(default_factory=list)
    unread_sheets: list = field(default_factory=list)  # [(name, how many rows)]
    known_sheets: list = field(default_factory=list)  # the same, for those that the layout names as never the order
    unused_columns: list = field(default_factory=list)

    @property
    def is_read_whole(self):
        return not (self.unread_sheets or self.not_read)


def _same(text):
    """A heading or label to compare: blanks and capitals make no difference."""
    return " ".join(str(text).split()).casefold()


def _empty(text):
    return text is None or not text.strip()


def number(text):
    """The number a cell holds, or None. Excel stores 10.9 as 10.900000000000001 at times: six decimals are kept."""
    text = (text or "").strip()
    if not NUMBER_RE.match(text):
        return None
    value = Decimal(text.replace(",", ""))
    return tidy(round(value, 6)) if abs(value) < LARGEST_NUMBER else None


def tidy(value):
    """A Decimal without spare zeros and without an exponent."""
    value = value.normalize()
    return value.quantize(Decimal(1)) if value == value.to_integral_value() else value


def _check_digit_ok(digits):
    """The check digit of an EAN or UPC barcode."""
    return sum(int(d) * (3 if n % 2 else 1) for n, d in enumerate(reversed(digits))) % 10 == 0


def code_text(raw):
    """(the code as text, True when Excel shortened it). Excel stores a barcode typed as a number as 2.000000000015E12,
    which still has every digit; 2E+12 in a text or CSV cell has lost them."""
    text = raw.strip()
    if re.fullmatch(r"\d+\.0+", text, re.ASCII):
        return text.split(".")[0], False
    if re.fullmatch(r"\d(?:\.\d+)?[eE]\+?\d{1,2}", text, re.ASCII):
        value = Decimal(text)
        digits = format(value, "f").split(".")[0]
        return (digits, False) if value == int(digits) and _check_digit_ok(digits) else (text, True)
    return (text if text.isdigit() else raw), False


class _OrderWorkbook(ms._Workbook):
    """The shared Excel reader, plus what decides whether a cell can be trusted: hidden sheets and rows, dates, TRUE,
    and formulas that were saved without their result."""

    def __init__(self, archive):
        super().__init__(archive)
        book = ET.fromstring(archive.read("xl/workbook.xml"))
        self.hidden = {s.get("name") for s in book.iter(ms._M + "sheet") if s.get("state", "visible") != "visible"}
        self._date_styles = self._read_date_styles(archive) if "xl/styles.xml" in archive.namelist() else set()

    @staticmethod
    def _read_date_styles(archive):
        """The style numbers that show a number as a date or a time."""
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        dates = set(DATE_FORMATS)
        for own in styles.iter(ms._M + "numFmt"):
            code = re.sub(r'"[^"]*"|\\.|_.|\*.', "", own.get("formatCode") or "")  # without quoted and escaped text
            is_date = re.search(r"\[(h+|m+|s+)\]", code, re.I) or re.search("[dmyhs]", re.sub(r"\[[^\]]*\]", "", code), re.I)
            (dates.add if is_date else dates.discard)(own.get("numFmtId"))
        looks = styles.find(ms._M + "cellXfs")
        return {str(n) for n, look in enumerate(looks if looks is not None else ()) if look.get("numFmtId") in dates}

    def table(self, sheet):
        rows, number_ = [], 0
        for element, cells in self._elements(sheet):
            number_ = int(element.get("r") or number_ + 1)
            texts = {column: text for column, cell in cells if (text := self._text(cell)) is not None and text.strip()}
            typed = {column for column, cell in cells if cell.get("t") in ("s", "str", "inlineStr")}
            # A number that was typed as text: 1.250 is a thousand to one supplier and a price to another.
            unclear = frozenset(c for c in typed & set(texts) if re.fullmatch(r"\s*-?\d{1,3}(\.\d{3})+\s*", texts[c], re.ASCII))
            if texts:
                rows.append(Row(number_, texts, element.get("hidden") in ("1", "true"), unclear))
        return Table(rows, sheet in self.hidden)

    def _text(self, cell):
        kind, value = cell.get("t") or "n", cell.find(ms._M + "v")
        # Some programs save a formula with an empty result; only one marked as text ("str") is Excel's own empty text.
        if (value is None or not value.text and kind != "str") and cell.find(ms._M + "f") is not None:
            return NO_RESULT
        if kind == "d" or kind == "n" and value is not None and value.text and (cell.get("s") or "0") in self._date_styles:
            return A_DATE
        text = super()._text(cell)
        return {"1": "TRUE", "0": "FALSE"}.get(text, text) if kind == "b" else text


def _read_csv(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", "replace")
    mark = max(",;\t", key=text[:4096].count)
    # Where the comma does not part the cells it may be the decimal mark, so 1.250 and 1,250 can both mean two things.
    two_ways = re.compile(r"\s*-?\d{1,3}([.,]\d{3})+\s*", re.ASCII) if mark != "," else None
    rows = []
    for number_, row in enumerate(csv.reader(io.StringIO(text), delimiter=mark), 1):
        cells = {column: cell for column, cell in enumerate(row) if cell.strip()}
        unclear = frozenset(c for c, cell in cells.items() if two_ways and two_ways.fullmatch(cell))
        if cells:
            rows.append(Row(number_, cells, unclear=unclear, width=len(row)))
    return {"CSV": Table(rows, is_comma_file=mark == ",")}


def read_sheets(name, data):
    """{sheet name: Table} of an .xlsx or .csv file."""
    kind = Path(name).suffix.lower()
    if kind == ".csv":
        try:
            return _read_csv(data)
        except csv.Error:
            raise Refused("The file cannot be opened. Open it in Excel, save it as a new .xlsx file and drop that one.") from None
    if kind not in (".xlsx", ".xlsm"):
        raise Refused("This is not an Excel (.xlsx) or CSV file. Open it, choose Save As or Download, take Excel (.xlsx), and "
                      "drop that file. A PDF or a scan has to be typed into Excel first.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            book = _OrderWorkbook(archive)
            return {sheet: book.table(sheet) for sheet in book.sheets}
    except UNREADABLE:
        raise Refused("The file cannot be opened: it is damaged or has a password. Open it in Excel, save it as a new .xlsx "
                      "file without a password and drop that one.") from None


def _find_table(sheets, supplier):
    """(sheet name, layout, heading row's position): the one sheet and layout whose headings are all there, once."""
    found, twice = [], []
    for sheet, table in sheets.items():
        for layout in supplier.layouts:
            wanted = {_same(h) for h in layout.columns.values()}
            heads = [at for at, row in enumerate(table.rows) if wanted <= set(map(_same, row.cells.values()))]
            if not heads or heads[0] >= HEADING_ROWS:
                continue
            if len(heads) > 1:
                raise Refused("The headings stand more than once on sheet %s, in rows %s. Put each table in a file of its own."
                              % (sheet, " and ".join(str(table.rows[at].number) for at in heads)))
            near = [row.number for at, row in enumerate(table.rows)
                    if at != heads[0] and len(wanted & set(map(_same, row.cells.values()))) * 2 > len(wanted)]
            if near:
                raise Refused("Row %d of sheet %s looks like a second heading row, spelled another way than row %d. Put each table in "
                              "a file of its own, with the headings of row %d."
                              % (near[0], sheet, table.rows[heads[0]].number, table.rows[heads[0]].number))
            headings = [_same(t) for t in table.rows[heads[0]].cells.values()]
            twice += [h for h in layout.columns.values() if headings.count(_same(h)) > 1]
            found.append((sheet, layout, heads[0]))
    if not found:
        raise Refused("No sheet has the headings that are set up for %s. Needed in one row, spelled like this: %s. Put the "
                      "headings back, or ask for this new layout to be set up." % (supplier.folder, ", or ".join(
                          " + ".join(layout.columns.values()) for layout in supplier.layouts)))
    if len(found) > 1:
        raise Refused("More than one table looks like the order: %s. Keep only the right one in the file."
                      % ", ".join("sheet %s (%s)" % (sheet, layout.name) for sheet, layout, _ in found))
    if twice:
        raise Refused("This heading stands twice in the heading row: %s. Rename the one that is not meant." % ", ".join(twice))
    if sheets[found[0][0]].hidden:
        raise Refused("The order stands on the hidden sheet %s. Unhide it if it is the right one, or put the headings back on the "
                      "sheet that is." % found[0][0])
    return found[0]


class _OrderReader:
    """Puts every row of the order's sheet in one place: a line, a total, or one of the lists of rows that are no line."""

    def __init__(self, sheets, supplier):
        sheet, self._layout, at = _find_table(sheets, supplier)
        self._supplier, self._rows, self._at, self._head = supplier, sheets[sheet].rows, at, sheets[sheet].rows[at]
        self._is_comma_file = sheets[sheet].is_comma_file
        self._column = {f: self._column_of(heading) for f, heading in self._layout.columns.items()}
        self._labels = {_same(total["label"]) for total in self._layout.totals.values()}
        self.order = Order(self._layout, sheet)
        for name, table in sheets.items():
            if name != sheet and table.rows:
                known = _same(name) in self._layout.not_order_sheets
                (self.order.known_sheets if known else self.order.unread_sheets).append((name, len(table.rows)))
        self.order.unused_columns = [t for c, t in sorted(self._head.cells.items()) if c not in self._column.values()]

    def _column_of(self, heading):
        return next((c for c, t in self._head.cells.items() if _same(t) == _same(heading)), None)

    def read(self):
        order = self.order
        labelled = {key: self._own_total(key, total) for key, total in self._layout.totals.items()}
        for row in self._rows[:self._at]:
            if not self._has_label(row):
                # A number where the quantity stands and one where the price does: the line of a table with other headings.
                is_line = all(row.plain_number(self._column[f]) is not None for f in ("quantity", "price"))
                (order.not_read if is_line else order.above).append(row.number)
        unlabelled = None
        for row in self._rows[self._at + 1:]:
            where = self._place(row)
            if where == "line":
                order.lines.append(self._line(row))
                order.hidden_lines += [row.number] if row.hidden else []
                unlabelled = None  # a sum with lines below it is not the supplier's total
            elif where == "not ordered":
                order.not_ordered += 1
            elif where is not None:
                getattr(order, where).append(row.number)
                if where == "sums":
                    unlabelled = row.plain_number(self._column["quantity"])
        if not order.lines:
            raise Refused("There are no lines under the headings.")
        if self._is_comma_file:
            self._hold_moved_cells()
        if unlabelled is not None and not labelled.get("units"):
            order.totals["units"] = unlabelled
        return order

    def _hold_moved_cells(self):
        """1,250 without quotes is two cells. When its row leaves out the last cells it is no longer than the heading row, and only
        a number behind the used columns shows it. Such a number is trusted when it is quantity x price, or when every line has one
        there and at least one of them cannot come from a comma."""
        last, by_number = max(self._column.values()), {row.number: row for row in self._rows}
        lines = [(line, by_number[line.row].cells) for line in self.order.lines]
        for column in sorted({c for _, cells in lines for c in cells if c > last}):
            found = [(line, cells) for line, cells in lines if number(cells.get(column)) is not None]
            if len(found) == len(lines) > 1 and not all(self._may_be_split(cells, column) for _, cells in found):
                continue
            for line, cells in found:
                if None in (line.quantity, line.price) or line.quantity * line.price != number(cells[column]):
                    line.problems.append("The number %s stands behind the columns that are used: a comma inside a number may have moved "
                                         "the cells" % cells[column].strip()[:MAX_TEXT])

    def _may_be_split(self, cells, column):
        """Whether two cells side by side, from the quantity and price up to this column, read as one number: 1 and 250, or 12 and 50."""
        first = min(self._column["quantity"], self._column["price"])
        return any(re.fullmatch(r"\s*(\d{1,3},\d{3}(\.\d+)?|\d+,\d\d)\s*", "%s,%s" % (cells.get(c), cells.get(c + 1)), re.ASCII)
                   for c in range(first, column))

    def _has_label(self, row):
        return any(_same(t) in self._labels for t in row.cells.values())

    def _own_total(self, key, total):
        """Sets the supplier's own total. A label on two rows: unknown. Returns whether there is any row with the label."""
        rows = [row for n, row in enumerate(self._rows) if n != self._at and _same(total["label"]) in map(_same, row.cells.values())]
        if len(rows) == 1:
            self.order.totals[key] = rows[0].plain_number(self._column_of(total["column"]))
        return bool(rows)

    def _place(self, row):
        """What the row is: "line", "not ordered", None for a labelled total, or the name of the list it belongs in."""
        filled = {f for f, c in self._column.items() if c in row.cells}
        codes = [_same(row.cells[self._column[f]]) for f in filled & {"barcode", "item_code"}]
        if all(code in self._labels for code in codes) and self._has_label(row):
            return None
        if all(code.startswith(self._layout.not_lines) for code in codes) \
                and any(_same(t).startswith(self._layout.not_lines) for t in row.cells.values()):
            return "known"
        if not codes and not filled & {"quantity", "price"}:
            return "not_read" if any(NUMBER_RE.match(t.strip()) or t in (NO_RESULT, A_DATE) for t in row.cells.values()) else "words"
        if self._layout.empty_is_not_ordered and "quantity" not in filled:
            return "not ordered"
        if filled == {"quantity"} and len(self.order.lines) > 1 \
                and row.plain_number(self._column["quantity"]) == sum(line.quantity or 0 for line in self.order.lines):
            return "sums"
        return "line"

    def _line(self, row):
        cell = {f: row.cells.get(c) for f, c in self._column.items()}

        def shown(f):
            text = NOT_TEXT_RE.sub(" ", cell.get(f) or "").strip()[:MAX_TEXT] or "empty"
            return text + " (thousands or decimals?)" if self._column.get(f) in row.unclear else text

        code = cell["barcode"] if not _empty(cell.get("barcode")) else cell.get("item_code") or ""
        order_no = "" if _empty(cell.get("order_no")) else NOT_TEXT_RE.sub(" ", code_text(cell["order_no"])[0]).strip()
        line = Line(row.number, order_no, code, "" if _empty(cell.get("description")) else shown("description"),
                    row.plain_number(self._column["quantity"]), row.plain_number(self._column["price"]))
        if row.width > self._head.width:
            line.problems.append("The row has more cells than the heading row: a comma inside a number moves the cells after it")
        if line.quantity is None or line.quantity <= 0 or line.quantity != line.quantity.to_integral_value():
            line.problems.append("The quantity is not a whole number above zero: %s" % shown("quantity"))
            line.quantity = None
        if line.price is None or line.price <= 0:
            line.problems.append("The price is not a number above zero: %s" % shown("price"))
            line.price = None
        if "currency" in cell and shown("currency").upper() != self._supplier.currency:
            line.problems.append("The currency is %s, not %s" % (shown("currency"), self._supplier.currency))
        if order_no in (A_DATE, NO_RESULT):
            line.problems.append("The order number is %s" % order_no)
            line.order_no = ""
        elif "order_no" in cell and not order_no:
            line.problems.append("No order number")
        return line


def read_order(name, data, supplier):
    """The Order in the file, or Refused."""
    return _OrderReader(read_sheets(name, data), supplier).read()


# --------------------------------------------------------------------------------------------- #
# AutoCount's files: the item list and the last prices
# --------------------------------------------------------------------------------------------- #

class ItemList:
    """AutoCount's items of the hour, found by barcode or exact item code."""

    def __init__(self, stock):
        self.as_of = stock.as_of
        self._by_code = {code: item for code, item in stock.items.items() if not item.get("excluded")}
        self._by_barcode, self._alike = defaultdict(set), defaultdict(list)
        for code, item in self._by_code.items():
            if item.get("barcode"):
                self._by_barcode[item["barcode"]].add(code)
            self._alike[self._loose(code)].append(code)

    @staticmethod
    def _loose(code):
        return re.sub(r"\s", "", code).casefold().lstrip("0")

    def match(self, line):
        """Sets line.item, or says why not."""
        if _empty(line.code):
            line.problems.append("No barcode or item code")
            return
        if line.code in (A_DATE, NO_RESULT):
            line.problems.append("The code is %s: type it again as text" % line.code)
            return
        text, shortened = code_text(line.code)
        codes = set()
        for wanted in {line.code, text}:
            codes |= self._by_barcode.get(wanted, set()) | ({wanted} & set(self._by_code))
        line.code = text
        alike = self._alike.get(self._loose(text), [])
        if len(codes) == 1:
            line.item = self._by_code[codes.pop()]
            if not line.item["active"]:
                line.problems.append("The item is switched off in AutoCount")
        elif codes:
            line.problems.append("Two items in AutoCount fit: %s" % ", ".join(sorted(codes)))
        elif shortened:
            line.problems.append("The barcode was shortened by Excel: type all its digits as text")
        elif alike:
            line.problems.append("Not the same as AutoCount's code %s: correct the file if that is the item" % ", ".join(alike[:3]))
        else:
            line.is_new = True
            line.problems.append("New item: not in AutoCount, or switched off there")


class LastPrices:
    """The newest price per item in one currency, from orders, receipts and invoices, after discount."""

    def __init__(self, payload, as_of):
        self.as_of, self._payload = as_of, payload

    def of(self, supplier):
        """{(item code, unit): (day, price)}. On one day the lowest price counts, so that a rise is never missed."""
        # Overseas documents had GST taken out by mistake, so there the amount as keyed is the price.
        amount = "amount" if supplier.overseas else "amount_before_tax"
        newest = {}
        for document in (d for kind in ("orders", "receipts", "invoices") for d in self._payload[kind]):
            if document["currency"] != supplier.currency:
                continue
            for line in document["lines"]:
                quantity, total = number(line["quantity"]), number(line[amount])
                if not quantity or not total or quantity < 0 or total < 0:
                    continue
                day, price = document["day"], tidy(round(total / quantity, 4))
                key = line["item"], _same(line["unit"] or "")
                known = newest.get(key)
                if known is None or day > known[0] or day == known[0] and price < known[1]:
                    newest[key] = (day, price)
        return newest


def read_items(settings, now):
    try:
        return ItemList(rl.read_stock({**settings, "places": ()}, now))
    except sw.Hold:
        raise NotYet("AutoCount's item list is missing, damaged or more than %s old." % _age(settings)) from None


def read_prices(settings, now):
    """LastPrices, or None when the settings name no price file."""
    if settings["prices_folder"] is None:
        return None
    try:
        payload = sw._json(sw.gunzip(sw._read_bytes(Path(settings["prices_folder"]) / PRICES_FILE)))
        as_of = datetime.fromisoformat(payload["as_at_local"]).astimezone(sw.SGT).replace(tzinfo=None)
        fresh = -timedelta(minutes=rl.CLOCK_MINUTES) <= now - as_of <= timedelta(minutes=settings["max_age_minutes"])
        if (payload["schema"], payload["schema_version"]) == (PRICES_SCHEMA, 1) and fresh:
            return LastPrices(payload, as_of)
    except (sw.Hold, KeyError, TypeError, ValueError):
        pass
    raise NotYet("AutoCount's purchase price file is missing, damaged or more than %s old." % _age(settings))


def _age(settings):
    minutes = settings["max_age_minutes"]
    return "%d hours" % (minutes // 60) if minutes % 60 == 0 else "%d minutes" % minutes


# --------------------------------------------------------------------------------------------- #
# The checks
# --------------------------------------------------------------------------------------------- #

def check_order(order, supplier, items, prices, rise_percent, fall_percent):
    """Matches and checks every line. Returns how many found items have no earlier price (None: not compared)."""
    rows_of = defaultdict(list)
    for line in order.lines:
        items.match(line)
        if line.item:
            rows_of[line.order_no, line.item["code"]].append(line)
    for lines in rows_of.values():
        if len(lines) > 1:
            rows = ", ".join(str(line.row) for line in lines)
            for line in lines:
                line.problems.append("The same item is on rows %s: keep one line, or type these by hand" % rows)
    if prices is None:
        return None
    last, unknown = prices.of(supplier), 0
    for line in order.lines:
        if line.item is None or line.price is None:
            continue
        key = line.item["code"], _same(line.item["uom"] or "")
        if key not in last:
            unknown += 1
            continue
        day, before = last[key]
        line.is_rise = line.price * 100 > before * (100 + rise_percent)
        if line.is_rise or line.price * 100 < before * (100 - fall_percent):
            line.price_change = "Price %s %s%%: %s on %s, now %s" % (
                "up" if line.is_rise else "down", tidy(round(abs(line.price / before - 1) * 100, 1)), before, day, line.price)
    return unknown


# --------------------------------------------------------------------------------------------- #
# The result file
# --------------------------------------------------------------------------------------------- #

TEXT = Style(number_format="@")
NUMBER = Style()
HEAD = Style(bold=True, fill="D9E2EC", number_format="@")
BIG = Style(bold=True, size=14, number_format="@")
ALARM = Style(bold=True, size=14, color="B00020", number_format="@")
NOT_READ = Style(bold=True, color="B00020", number_format="@")
BOLD = Style(bold=True, number_format="@")
MOVED, MOVED_TEXT = Style(fill="FFE699"), Style(fill="FFE699", number_format="@")


def _rows_said(numbers):
    """[3, 4, 5, 9] as "rows 3 to 5, 9", and [3] as "row 3", so that it never reads like a count."""
    runs = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ("row " if len(numbers) == 1 else "rows ") + ", ".join(str(a) if a == b else "%d to %d" % (a, b) for a, b in runs)


class _SheetWriter:
    """Appends rows to a sheet. Text is always a text cell, so nothing in it can run as a formula."""

    def __init__(self, book, name, widths):
        self._sheet, self._row = book.add_sheet(name), 0
        for column, width in enumerate(widths, 1):
            self._sheet.width(column, width)

    def add(self, *values, text=TEXT, figure=NUMBER):
        self._row += 1
        for column, value in enumerate(values, 1):
            if isinstance(value, str):
                value = NOT_TEXT_RE.sub(" ", value)
            if value not in (None, ""):
                self._sheet.set(self._row, column, value, text if isinstance(value, str) else figure)


def _figures(lines):
    """[lines, units, amount]. A line without a usable quantity or price counts as a line only."""
    units = sum((line.quantity for line in lines if line.quantity is not None), Decimal(0))
    amount = sum((line.quantity * line.price for line in lines if line.quantity is not None and line.price is not None), Decimal(0))
    return [len(lines), units, tidy(round(amount, 2))]


def _sheet_names(order_numbers):
    """{order number: the name of its sheet}. One order needs no number in the name."""
    if len(order_numbers) == 1:
        return {order_numbers[0]: READY}
    names = {}
    for n, order_no in enumerate(order_numbers, 1):
        name = "%s %s" % (READY, re.sub(r"[\[\]:*?/\\']", "-", order_no))
        while len(name) > 31 or name.casefold() in {known.casefold() for known in names.values()}:
            name, n = "%s (%d)" % (READY, n), n + 1
        names[order_no] = name
    return names


def message_book(title, name, text):
    """The result of a file that was not checked."""
    book = Workbook()
    table = _SheetWriter(book, SUMMARY, [120])
    table.add(title, text=ALARM)
    table.add("File: " + name)
    table.add(text)
    return book


class ResultBook:
    """The checked order as a workbook: Summary, Check first and one Ready to paste sheet per order number."""

    def __init__(self, name, supplier, order, unknown_prices, items, prices, settings, now, fingerprint):
        self.name, self.supplier, self.order, self.unknown_prices = name, supplier, order, unknown_prices
        self.items, self.prices, self.settings, self.now, self.fingerprint = items, prices, settings, now, fingerprint
        numbers = list(dict.fromkeys(line.order_no for line in order.lines if line.order_no)) or [""]
        self.sheet_of = _sheet_names(numbers)

    def build(self):
        book = Workbook()
        self._summary(book)
        self._check_first(book)
        for order_no, sheet in self.sheet_of.items():
            self._ready(book, sheet, [line for line in self.order.lines if line.ready and line.order_no == order_no])
        return book

    def _summary(self, book):
        table = _SheetWriter(book, SUMMARY, [46, 18, 12, 16, 34])
        lines, own = self.order.lines, self.order.totals
        held = [line for line in lines if not line.ready]
        everything = _figures(lines)
        gaps = {key: tidy(value - own[key]) for key, value in zip(("units", "amount"), everything[1:]) if own[key] is not None}
        if held:
            table.add("THE PASTE LIST IS NOT COMPLETE: %d of %d lines %s not in it. See '%s'." % (
                len(held), len(lines), "is" if len(held) == 1 else "are", CHECK_FIRST), text=ALARM)
        elif self.order.is_read_whole:
            table.add("All %d lines are in the paste list." % len(lines), text=BIG)
        if not self.order.is_read_whole:
            table.add("PARTS OF THE FILE WERE NOT READ, see 'What was read' below: look there for order lines. %d of the %d lines that "
                      "were read are in the paste list." % (len(lines) - len(held), len(lines)), text=ALARM)
        if any(gaps.values()):
            table.add("THE TOTAL DIFFERS FROM THE SUPPLIER'S OWN. Find out why before you save the order.", text=ALARM)
        if self.prices is None:
            table.add("PRICES WERE NOT COMPARED with earlier orders: check them yourself.", text=ALARM)
        if self.settings["paste_tested_on"] is None:
            table.add("The paste has not been tried in AutoCount yet: compare every column before you save.", text=ALARM)
        table.add()
        table.add("Supplier", self.supplier.folder)
        table.add("File", self.name)
        table.add("Layout", self.order.layout.name)
        table.add("Checked", self.now.strftime("%Y-%m-%d %H:%M"))
        table.add("AutoCount's item list of", self.items.as_of.strftime("%Y-%m-%d %H:%M"))
        if self.prices is not None:
            table.add("AutoCount's prices of", self.prices.as_of.strftime("%Y-%m-%d %H:%M"))
        table.add()
        table.add("", "Lines", "Units", "Total " + self.supplier.currency, text=HEAD)
        table.add("In the file", *everything)
        table.add("Ready to paste", *_figures([line for line in lines if line.ready]))
        table.add("Not in the paste list", *_figures(held))
        if gaps:
            table.add("Supplier's own total", None, own["units"], own["amount"])
            table.add("Difference", None, gaps.get("units"), gaps.get("amount"))
        if not gaps:
            table.add("In this file no total of the supplier was found: compare the total yourself.", text=BOLD)
        elif "amount" not in gaps:
            table.add("No total amount of the supplier was found: compare the amount yourself.", text=BOLD)
        table.add()
        table.add("New items", sum(line.is_new for line in lines))
        if self.prices is not None:
            changed = [line.is_rise for line in lines if line.price_change]
            table.add("Price rises above %d%%" % self.settings["price_rise_percent"], sum(changed))
            table.add("Price falls above %d%%" % self.settings["price_fall_percent"], len(changed) - sum(changed))
            table.add("No earlier price in %s" % self.supplier.currency, self.unknown_prices)
        rounded = sum(line.is_rounded for line in lines)
        table.add("Prices with more than %d decimals" % PRICE_DECIMALS, rounded)
        if rounded:
            table.add("AutoCount rounds these prices to %d decimals, so its total can differ from the one here. They are marked in '%s'."
                      % (PRICE_DECIMALS, CHECK_FIRST), text=BOLD)
        self._what_was_read(table)
        table.add()
        units = sorted({line.item["uom"] or "no unit" for line in lines if line.item})
        if units:
            table.add("Quantities and prices are taken per unit of AutoCount (%s). Does the supplier count in boxes or sets? Then "
                      "correct both." % ", ".join(units))
        if "currency" not in self.order.layout.columns:
            table.add("The file does not name a currency: its prices are taken as %s." % self.supplier.currency)
        table.add("Copy the sheet '%s' with its heading row, and paste it once: a second paste adds the lines again." % READY)
        if self.supplier.overseas or all(c.get("field") != "tax_code" for c in self.settings["paste_columns"]):
            table.add("The tax cells are empty. AutoCount then fills in the supplier's default tax code, or its own: an empty cell does "
                      "not mean \"no tax\".", text=BOLD)
        if self.supplier.overseas:
            table.add("Overseas order: in AutoCount the tax must be 0 before you save.", text=BOLD)
        if len(self.sheet_of) > 1:
            table.add()
            table.add("Order number", "Ready", "Units", "Total " + self.supplier.currency, "Sheet", text=HEAD)
            for order_no, sheet in self.sheet_of.items():
                mine = [line for line in lines if line.order_no == order_no]
                ready, units, amount = _figures([line for line in mine if line.ready])
                table.add(order_no, "%d of %d lines" % (ready, len(mine)), units, amount, sheet)
        elif "" not in self.sheet_of:
            table.add("Order number", next(iter(self.sheet_of)))
        table.add()
        table.add("To check this file again, delete this result. A new one comes within about 10 minutes.")
        table.add(FINGERPRINT, self.fingerprint)

    def _what_was_read(self, table):
        """Everything in the file that is no line, with its place."""
        order = self.order
        table.add()
        table.add("What was read", text=HEAD)
        table.add("Sheet that was read", order.sheet)
        for name, rows in order.unread_sheets:
            table.add("SHEET NOT READ", name, "%d rows" % rows, text=NOT_READ)
        if order.not_read:
            table.add("ROWS NOT READ", _rows_said(order.not_read), text=NOT_READ)
        for name, rows in order.known_sheets:
            table.add("Sheet that the settings name as never the order", name, "%d rows" % rows)
        for title, rows in (("Hidden rows that are lines too", order.hidden_lines), ("Rows above the headings", order.above),
                            ("Row that is only the sum of the lines above it", order.sums), ("Rows of words only", order.words),
                            ("Rows that the settings name as no order line", order.known)):
            if rows:
                table.add(title, _rows_said(rows))
        if order.not_ordered:
            table.add("Rows without a quantity, taken as not ordered", order.not_ordered)
        if order.unused_columns:
            table.add("Columns that were not used", ", ".join(order.unused_columns))

    def _check_first(self, book):
        table = _SheetWriter(book, CHECK_FIRST, [10, 18, 18, 60, 14, 40, 10, 14, 40])
        table.add("Row in the file", "Order number", "Code in the file", "Reason", "In the paste list", "Name in the file",
                  "Quantity", "Price", "Item in AutoCount", text=HEAD)
        shown = [line for line in self.order.lines if line.problems or line.price_notes]
        for line in sorted(shown, key=lambda line: 0 if line.is_new else 1 if line.price_notes else 2):
            reason = "; ".join(line.price_notes + line.problems)
            item = "%s %s" % (line.item["code"], line.item["description"] or "") if line.item else ""
            table.add(line.row, line.order_no, line.code, reason, "Yes" if line.ready else "No", line.description,
                      line.quantity, line.price, item, text=MOVED_TEXT if line.price_notes else TEXT,
                      figure=MOVED if line.price_notes else NUMBER)

    def _ready(self, book, sheet, lines):
        columns = self.settings["paste_columns"]
        table = _SheetWriter(book, sheet, [16 if c.get("field") != "description" else 50 for c in columns])
        table.add(*(c["heading"] for c in columns), text=HEAD)
        for line in lines:
            values = {"item_code": line.item["code"], "description": line.item["description"] or "", "unit": line.item["uom"] or "",
                      "quantity": line.quantity, "price": line.price, "tax_code": self.supplier.tax_code}
            table.add(*(values[c["field"]] if "field" in c else c["text"] for c in columns),
                      text=MOVED_TEXT if line.price_notes else TEXT, figure=MOVED if line.price_notes else NUMBER)


# --------------------------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------------------------- #

class PasteListRun:
    """One pass over the order folder. Owns the result files; reads AutoCount's files only when a file needs them."""

    def __init__(self, settings, now):
        self.settings, self.now = settings, now
        self.root = Path(settings["orders_folder"])
        self.counts = dict.fromkeys(("files", "checked", "kept", "refused", "waiting", "failed"), 0)
        self._autocount = None
        self._columns = json.dumps(settings["paste_columns"], sort_keys=True).encode()

    def run(self):
        """(exit code, what to print)."""
        if not self.root.is_dir():
            return sw.EXIT_POST_FAILED, {"ok": False, "code": "orders_folder_missing"}
        for source in self._sources():
            self.counts["files"] += 1
            self.counts[self._one(source)] += 1
        ok = not (self.counts["waiting"] or self.counts["failed"])
        return (sw.EXIT_OK if ok else sw.EXIT_POST_FAILED), {"ok": ok, **self.counts}

    def _sources(self):
        folders = [self.root] + sorted(p for p in self.root.iterdir() if p.is_dir() and p.name.casefold() != RESULT_FOLDER.casefold())
        for folder in folders:
            try:
                paths = sorted(folder.iterdir())
            except OSError:  # one folder that Drive cannot show now does not hold the others
                self.counts["failed"] += 1
                continue
            for path in paths:
                if path.is_file() and not path.name.startswith(("~$", ".")) and path.name.casefold() != "desktop.ini":
                    yield path

    def _one(self, source):
        """What became of this file. Whatever goes wrong with it stays with it: the next file still gets its turn."""
        target = source.parent / RESULT_FOLDER / (source.name + RESULT_ENDING)
        try:
            return self._result_of(source, target)
        except OSError:  # Drive is still fetching it, or someone holds it. A result that is there stays.
            title, text = "NOT CHECKED YET", "The file or its result cannot be opened now. Close it in Excel: it is tried again by itself."
            write = not target.exists()
        except Exception:  # noqa: BLE001 - a fault of this job, told to staff and counted; see the note above
            title, text = "NOT CHECKED", "This file cannot be checked because of a fault in the check itself. Tell the automation team."
            write = True
        if write:
            try:
                self._write(target, message_book(title, source.name, text))
            except OSError:
                pass  # counted as failed either way
        return "failed"

    def _result_of(self, source, target):
        data = b"" if source.stat().st_size > MAX_FILE_BYTES or source.suffix.lower().startswith(".g") else source.read_bytes()
        # With the paste columns in it, so that no result with older headings stays for someone to paste.
        fingerprint = hashlib.sha256(hashlib.sha256(data).digest() + self._columns).hexdigest()
        if self._is_done(target, fingerprint):
            return "kept"
        try:
            book, outcome = self._check(source, data, fingerprint), "checked"
        except Refused as reason:
            book, outcome = message_book("NOT CHECKED", source.name, str(reason)), "refused"
        except NotYet as reason:
            book, outcome = message_book("NOT CHECKED YET", source.name, "%s This file is checked by itself as soon as a new one "
                                         "arrives. If this is still here tomorrow, tell the automation team." % reason), "waiting"
        self._write(target, book)
        return outcome

    def _check(self, source, data, fingerprint):
        if source.parent == self.root:
            raise Refused("Put the file into its supplier's folder, not beside the folders.")
        supplier = self.settings["suppliers"].get(source.parent.name.casefold())
        if supplier is None:
            raise Refused("No layout is set up for the folder '%s'. Set up are: %s." % (
                source.parent.name, ", ".join(s.folder for s in self.settings["suppliers"].values())))
        if source.stat().st_size > MAX_FILE_BYTES:
            raise Refused("The Excel file is over 32 MB. Delete its pictures, save it and drop it again.")
        order = read_order(source.name, data, supplier)
        if self._autocount is None:
            self._autocount = read_items(self.settings, self.now), read_prices(self.settings, self.now)
        items, prices = self._autocount
        unknown = check_order(order, supplier, items, prices, self.settings["price_rise_percent"],
                              self.settings["price_fall_percent"])
        return ResultBook(source.name, supplier, order, unknown, items, prices, self.settings, self.now, fingerprint).build()

    @staticmethod
    def _is_done(target, fingerprint):
        """Whether the result is of this very file and these paste columns. Its Summary says so, also when a person added notes to it."""
        try:
            data = target.read_bytes()
        except FileNotFoundError:
            return False
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                return any(row.get(0) == FINGERPRINT and row.get(1) == fingerprint for row in ms._Workbook(archive).rows(SUMMARY))
        except UNREADABLE:
            return False

    @staticmethod
    def _write(target, book):
        """Written over in place, as Google Drive keeps a stray copy of a file that a rename replaces."""
        stream = io.BytesIO()
        book.save(stream)
        data = stream.getvalue()
        target.parent.mkdir(exist_ok=True)
        if target.exists() and target.read_bytes() == data:
            return
        target.write_bytes(data)
        if target.read_bytes() != data:
            raise OSError("the result does not read back as written")


def main(argv=None, *, now=None):
    parser = argparse.ArgumentParser(description="Checks a supplier's confirmed order and makes the list to paste (#546).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check-settings", "run"):
        sub.add_parser(name).add_argument("--config", required=True)
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
        if args.command == "check-settings":
            code, said = sw.EXIT_OK, {"ok": True}
        else:
            code, said = PasteListRun(settings, now or sw.local_now()).run()
    except sw.SettingsError as exc:
        code, said = sw.EXIT_SETTINGS, {"ok": False, "code": exc.code}
        if isinstance(exc, PasteHeadingsWrong):
            said["why"] = exc.why
    except Exception:  # noqa: BLE001 - one closed code, no traceback or path in the task log
        code, said = sw.EXIT_INTERNAL, {"ok": False, "code": "internal_error"}
    sw._print(said)
    return code


def load_settings(path):
    try:
        raw = sw._json(sw._read_bytes(Path(path)))
    except sw.Hold:
        raise sw.SettingsError("settings_unreadable") from None
    return parse_settings(raw)


if __name__ == "__main__":
    sys.exit(main())
