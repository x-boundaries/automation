"""A supplier's confirmed order, checked and ready to paste into AutoCount's own purchase order screen (#546 row 11).

Runs on the server PC as the scheduled task \\XB\\XB-OrderPasteList, every 10 minutes. Staff drop the confirmed order
(.xlsx or .csv) into the supplier's folder. Each run looks for files without a result and, for each one,

  1. finds the order lines by the exact headings that the settings name for this supplier (its layouts). A file that
     fits no layout is refused: nothing is guessed,
  2. finds each line's item in the hourly AutoCount item list by barcode or exact item code, never by its name,
  3. compares each price with the last one in AutoCount's purchase documents,
  4. writes "<file> - checked.xlsx" into the folder Checked beside the file: a summary, what to check first, and the
     lines in the column order of the purchase order screen.

A person pastes and saves the order. This job never opens AutoCount and never changes the dropped file.

A checked file is left alone until the file changes or its result is deleted. While the item list or the price file is
too old, the result says "not checked yet" and the file is tried again every run.

Commands:
  check-settings --config FILE   validate the settings file only
  run --config FILE              the scheduled run

Exit codes: 0 done; 1 a file waits for fresh AutoCount files or could not be read or written; 2 settings invalid;
3 internal error (no detail printed). The printed line holds counts and codes only.

Standard library only. Reads the item list as scripts/restock_list.py does. Docs: docs/order_paste_list.md
"""

import argparse
import csv
import hashlib
import io
import re
import sys
import zipfile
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
FINGERPRINT = "File fingerprint"
MAX_FILE_BYTES = 32 * 1024 * 1024
HEADING_ROWS = 40  # how far down the headings may start
MAX_TEXT = 200

SETTINGS_KEYS = {"schema", "orders_folder", "stock_folder", "prices_folder", "max_age_minutes", "price_rise_percent",
                 "paste_tested_on", "paste_columns", "suppliers"}
SUPPLIER_KEYS = {"folder", "currency", "overseas", "tax_code", "layouts"}
LAYOUT_KEYS = {"name", "columns", "totals", "rows_without_quantity"}
COLUMN_FIELDS = {"barcode", "item_code", "quantity", "price", "currency", "order_no", "description"}
PASTE_FIELDS = ("item_code", "description", "unit", "quantity", "price", "tax_code")
PASTE_NEEDS = ("item_code", "quantity", "price")
FOLDER_RE = re.compile(r"^[^\x00-\x1f<>:\"/\\|?*]{1,80}$")
NOT_TEXT_RE = re.compile("[\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]+")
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
    empty = raw.get("rows_without_quantity", "check")
    sw._require(empty in ("check", "not_ordered"), code)
    return Layout(raw["name"], columns, totals, empty == "not_ordered")


def _supplier(raw):
    sw._require(isinstance(raw, dict) and set(raw) == SUPPLIER_KEYS and _words(raw["folder"])
                and FOLDER_RE.match(raw["folder"]) is not None and raw["folder"].casefold() != RESULT_FOLDER.casefold()
                and isinstance(raw["currency"], str) and re.fullmatch("[A-Z]{3}", raw["currency"]) is not None
                and isinstance(raw["overseas"], bool), "settings_suppliers_invalid")
    # An overseas order carries no GST code; a local one must name its own.
    sw._require(raw["tax_code"] == "" if raw["overseas"] else _words(raw["tax_code"], 20), "settings_tax_code_invalid")
    sw._require(isinstance(raw["layouts"], list) and bool(raw["layouts"]), "settings_layouts_invalid")
    return Supplier(raw["folder"], raw["currency"], raw["overseas"], raw["tax_code"], tuple(map(_layout, raw["layouts"])))


def parse_settings(raw):
    """Check every value; raise SettingsError with a closed code on the first problem."""
    sw._require(isinstance(raw, dict), "settings_not_object")
    sw._require(set(raw) - {"_comment"} == SETTINGS_KEYS, "settings_keys")
    sw._require(raw["schema"] == SETTINGS_SCHEMA, "settings_schema")
    s = {key: sw._folder(raw[key], "settings_%s_invalid" % key) for key in ("orders_folder", "stock_folder")}
    s["prices_folder"] = None if raw["prices_folder"] is None else sw._folder(raw["prices_folder"], "settings_prices_folder_invalid")
    sw._require(sw._int_in(raw["max_age_minutes"], 10, 1440), "settings_max_age_minutes_invalid")
    sw._require(sw._int_in(raw["price_rise_percent"], 0, 100), "settings_price_rise_percent_invalid")
    tested = raw["paste_tested_on"]
    try:
        sw._require(tested is None or date.fromisoformat(tested).isoformat() == tested, "settings_paste_tested_on_invalid")
    except (TypeError, ValueError):
        raise sw.SettingsError("settings_paste_tested_on_invalid") from None
    columns = raw["paste_columns"]
    sw._require(isinstance(columns, list) and all(
        isinstance(c, dict) and set(c) in ({"heading", "field"}, {"heading", "text"}) and _words(c["heading"])
        and (c.get("field") in PASTE_FIELDS if "field" in c else isinstance(c["text"], str)) for c in columns),
        "settings_paste_columns_invalid")
    fields = [c["field"] for c in columns if "field" in c]
    sw._require(len(set(fields)) == len(fields) and set(PASTE_NEEDS) <= set(fields), "settings_paste_columns_invalid")
    sw._require(isinstance(raw["suppliers"], list) and bool(raw["suppliers"]), "settings_suppliers_invalid")
    suppliers = {s.folder.casefold(): s for s in map(_supplier, raw["suppliers"])}
    sw._require(len(suppliers) == len(raw["suppliers"]), "settings_suppliers_invalid")
    s.update(max_age_minutes=raw["max_age_minutes"], price_rise_percent=raw["price_rise_percent"], paste_tested_on=tested,
             paste_columns=columns, suppliers=suppliers)
    return s


@dataclass(frozen=True)
class Layout:
    name: str
    columns: dict  # field -> heading
    totals: dict  # "units" or "amount" -> the label of the row and the heading of the column it stands in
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
    rise: str = ""

    @property
    def ready(self):
        return not self.problems


@dataclass
class Order:
    """The lines of one file and what the supplier's own totals say."""

    layout: Layout
    lines: list
    not_ordered: int
    totals: dict  # "units" and "amount": Decimal or None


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
    return tidy(round(Decimal(text.replace(",", "")), 6))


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


def read_sheets(name, data):
    """{sheet name: [(row number, {column: text})]} of an .xlsx or .csv file."""
    kind = Path(name).suffix.lower()
    if kind == ".csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
        first = text[:4096]
        mark = max(",;\t", key=first.count)
        try:
            return {"CSV": [(n, dict(enumerate(row))) for n, row in enumerate(csv.reader(io.StringIO(text), delimiter=mark), 1)]}
        except csv.Error:
            raise Refused("The file cannot be opened. Open it in Excel, save it as a new .xlsx file and drop that one.") from None
    if kind not in (".xlsx", ".xlsm"):
        raise Refused("This is not an Excel (.xlsx) or CSV file. Open it, choose Save As or Download, take Excel (.xlsx), and "
                      "drop that file. A PDF or a scan has to be typed into Excel first.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            book = ms._Workbook(archive)
            return {sheet: list(book.numbered_rows(sheet)) for sheet in book.sheets}
    except (zipfile.BadZipFile, OSError, RuntimeError, KeyError, IndexError, ValueError, ET.ParseError):
        raise Refused("The file cannot be opened: it is damaged or has a password. Open it in Excel, save it as a new .xlsx "
                      "file without a password and drop that one.") from None


def _find_table(sheets, supplier):
    """(layout, rows, heading row's position): the one sheet and layout whose headings are all there."""
    found, twice = [], []
    for sheet, rows in sheets.items():
        for layout in supplier.layouts:
            wanted = {_same(h) for h in layout.columns.values()}
            for at, (_, cells) in enumerate(rows[:HEADING_ROWS]):
                headings = [_same(t) for t in cells.values() if t]
                if wanted <= set(headings):
                    twice += [h for h in layout.columns.values() if headings.count(_same(h)) > 1]
                    found.append((sheet, layout, rows, at))
                    break
    if not found:
        raise Refused("No sheet has the headings that are set up for %s. Needed in one row, spelled like this: %s. Put the "
                      "headings back, or ask for this new layout to be set up." % (supplier.folder, ", or ".join(
                          " + ".join(layout.columns.values()) for layout in supplier.layouts)))
    if len(found) > 1:
        raise Refused("More than one table looks like the order: %s. Keep only the right one in the file."
                      % ", ".join("sheet %s (%s)" % (sheet, layout.name) for sheet, layout, _, _ in found))
    if twice:
        raise Refused("This heading stands twice in the heading row: %s. Rename the one that is not meant." % ", ".join(twice))
    return found[0][1:]


def _own_total(rows, at, total):
    """(the supplier's own total or None, the row positions of its label). Two rows with the label: unknown."""
    column = next((c for c, t in rows[at][1].items() if t and _same(t) == _same(total["column"])), None)
    places = [n for n, (_, cells) in enumerate(rows)
              if n != at and any(t and _same(t) == _same(total["label"]) for t in cells.values())]
    return (number(rows[places[0]][1].get(column)) if len(places) == 1 else None), places


def read_order(name, data, supplier):
    """Every line of the file, or Refused. A row that is no line is a total, a note without code and price, or empty."""
    layout, rows, at = _find_table(read_sheets(name, data), supplier)
    column = {f: next(c for c, t in rows[at][1].items() if t and _same(t) == _same(h)) for f, h in layout.columns.items()}
    totals, total_rows = {"units": None, "amount": None}, []
    for key, total in layout.totals.items():
        totals[key], places = _own_total(rows, at, total)
        total_rows += places
    below = min((p for p in total_rows if p > at), default=len(rows))
    lines, not_ordered = [], 0
    for n, (row, cells) in enumerate(rows[at + 1:], at + 1):
        cell = {f: cells.get(c) for f, c in column.items()}
        has_code = not (_empty(cell.get("barcode")) and _empty(cell.get("item_code")))
        if not has_code and (n in total_rows or _empty(cell["price"]) and (n > below or _empty(cell["quantity"]))):
            continue
        if layout.empty_is_not_ordered and _empty(cell["quantity"]):
            not_ordered += 1
            continue
        if len(lines) > 1 and all(_empty(t) for f, t in cell.items() if f != "quantity") \
                and number(cell["quantity"]) == sum(line.quantity or 0 for line in lines):
            totals["units"] = number(cell["quantity"])  # a total without a label: nothing but the sum of the lines above
            continue
        lines.append(_line(row, cell, supplier, "order_no" in column))
    if not lines:
        raise Refused("There are no lines under the headings.")
    return Order(layout, lines, not_ordered, totals)


def _line(row, cell, supplier, has_order_no):
    def shown(f):
        return NOT_TEXT_RE.sub(" ", cell.get(f) or "").strip()[:MAX_TEXT] or "empty"

    code = cell["barcode"] if not _empty(cell.get("barcode")) else cell.get("item_code") or ""
    order_no = "" if _empty(cell.get("order_no")) else NOT_TEXT_RE.sub(" ", code_text(cell["order_no"])[0]).strip()
    line = Line(row, order_no, code, "" if _empty(cell.get("description")) else shown("description"),
                number(cell["quantity"]), number(cell["price"]))
    if line.quantity is None or line.quantity <= 0 or line.quantity != line.quantity.to_integral_value():
        line.problems.append("The quantity is not a whole number above zero: %s" % shown("quantity"))
        line.quantity = None
    if line.price is None or line.price <= 0:
        line.problems.append("The price is not a number above zero: %s" % shown("price"))
        line.price = None
    if "currency" in cell and shown("currency").upper() != supplier.currency:
        line.problems.append("The currency is %s, not %s" % (shown("currency"), supplier.currency))
    if has_order_no and not order_no:
        line.problems.append("No order number")
    return line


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
        """{item code: (day, price)}. On one day the lowest price counts, so that a rise is never missed."""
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
                known = newest.get(line["item"])
                if known is None or day > known[0] or day == known[0] and price < known[1]:
                    newest[line["item"]] = (day, price)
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

def check_order(order, supplier, items, prices, rise_percent):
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
        if line.item["code"] not in last:
            unknown += 1
            continue
        day, before = last[line.item["code"]]
        if line.price * 100 > before * (100 + rise_percent):
            line.rise = "Price up %s%%: %s on %s, now %s" % (
                tidy(round((line.price / before - 1) * 100, 1)), before, day, line.price)
    return unknown


# --------------------------------------------------------------------------------------------- #
# The result file
# --------------------------------------------------------------------------------------------- #

TEXT = Style(number_format="@")
NUMBER = Style()
HEAD = Style(bold=True, fill="D9E2EC", number_format="@")
BIG = Style(bold=True, size=14, number_format="@")
ALARM = Style(bold=True, size=14, color="B00020", number_format="@")
BOLD = Style(bold=True, number_format="@")
RISE, RISE_TEXT = Style(fill="FFE699"), Style(fill="FFE699", number_format="@")


class _Table:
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
        if len(name) > 31 or name.casefold() in {known.casefold() for known in names.values()}:
            name = "%s (%d)" % (READY, n)
        names[order_no] = name
    return names


def message_book(title, name, text):
    """The result of a file that was not checked."""
    book = Workbook()
    table = _Table(book, SUMMARY, [120])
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
        table = _Table(book, SUMMARY, [46, 18, 12, 16, 34])
        lines, own = self.order.lines, self.order.totals
        held = [line for line in lines if not line.ready]
        rises = [line for line in lines if line.rise]
        everything = _figures(lines)
        gaps = {key: value - own[key] for key, value in zip(("units", "amount"), everything[1:]) if own[key] is not None}
        if held:
            table.add("THE PASTE LIST IS NOT COMPLETE: %d of %d lines %s not in it. See '%s'." % (
                len(held), len(lines), "is" if len(held) == 1 else "are", CHECK_FIRST), text=ALARM)
        else:
            table.add("All %d lines are in the paste list." % len(lines), text=BIG)
        if any(gaps.values()):
            table.add("THE TOTAL DIFFERS FROM THE SUPPLIER'S OWN. Find out why before you save the order.", text=ALARM)
        if self.prices is None:
            table.add("PRICES WERE NOT COMPARED with earlier orders: check them yourself.", text=ALARM)
        if self.settings["paste_tested_on"] is None:
            table.add("The column order has not been tried in AutoCount yet: compare every column before you save.", text=ALARM)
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
            table.add("Price rises above %d%%" % self.settings["price_rise_percent"], len(rises))
            table.add("No earlier price in %s" % self.supplier.currency, self.unknown_prices)
        if self.order.not_ordered:
            table.add("Rows without a quantity, taken as not ordered", self.order.not_ordered)
        table.add()
        if "currency" not in self.order.layout.columns:
            table.add("The file does not name a currency: its prices are taken as %s." % self.supplier.currency)
        if self.supplier.overseas:
            table.add("Overseas order: no GST code. In AutoCount the tax must be 0 before you save.", text=BOLD)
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

    def _check_first(self, book):
        table = _Table(book, CHECK_FIRST, [10, 18, 18, 60, 14, 40, 10, 14, 40])
        table.add("Row in the file", "Order number", "Code in the file", "Reason", "In the paste list", "Name in the file",
                  "Quantity", "Price", "Item in AutoCount", text=HEAD)
        rank = {True: 0, False: 2}
        shown = [line for line in self.order.lines if line.problems or line.rise]
        for line in sorted(shown, key=lambda line: 1 if line.rise else rank[line.is_new]):
            reason = "; ".join(([line.rise] if line.rise else []) + line.problems)
            item = "%s %s" % (line.item["code"], line.item["description"] or "") if line.item else ""
            table.add(line.row, line.order_no, line.code, reason, "Yes" if line.ready else "No", line.description,
                      line.quantity, line.price, item, text=RISE_TEXT if line.rise else TEXT, figure=RISE if line.rise else NUMBER)

    def _ready(self, book, sheet, lines):
        columns = self.settings["paste_columns"]
        table = _Table(book, sheet, [16 if c.get("field") != "description" else 50 for c in columns])
        table.add(*(c["heading"] for c in columns), text=HEAD)
        for line in lines:
            values = {"item_code": line.item["code"], "description": line.item["description"] or "", "unit": line.item["uom"] or "",
                      "quantity": line.quantity, "price": line.price, "tax_code": self.supplier.tax_code}
            table.add(*(values[c["field"]] if "field" in c else c["text"] for c in columns),
                      text=RISE_TEXT if line.rise else TEXT, figure=RISE if line.rise else NUMBER)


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

    def run(self):
        """(exit code, what to print)."""
        if not self.root.is_dir():
            return sw.EXIT_POST_FAILED, {"ok": False, "code": "orders_folder_missing"}
        for source in self._sources():
            self.counts["files"] += 1
            try:
                outcome = self._one(source)
            except OSError:  # Drive is still fetching it, or someone holds it: the next run tries again.
                outcome = "failed"
            self.counts[outcome] += 1
        ok = not (self.counts["waiting"] or self.counts["failed"])
        return (sw.EXIT_OK if ok else sw.EXIT_POST_FAILED), {"ok": ok, **self.counts}

    def _sources(self):
        folders = [self.root] + sorted(p for p in self.root.iterdir() if p.is_dir() and p.name.casefold() != RESULT_FOLDER.casefold())
        for folder in folders:
            for path in sorted(folder.iterdir()):
                if path.is_file() and not path.name.startswith(("~$", ".")) and path.name.casefold() != "desktop.ini":
                    yield path

    def _one(self, source):
        data = b"" if source.stat().st_size > MAX_FILE_BYTES or source.suffix.lower().startswith(".g") else source.read_bytes()
        fingerprint = hashlib.sha256(data).hexdigest()
        target = source.parent / RESULT_FOLDER / (source.name + RESULT_ENDING)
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
        unknown = check_order(order, supplier, items, prices, self.settings["price_rise_percent"])
        return ResultBook(source.name, supplier, order, unknown, items, prices, self.settings, self.now, fingerprint).build()

    @staticmethod
    def _is_done(target, fingerprint):
        """A finished result of this very file, or a workbook that a person made of it. Never one that says NOT CHECKED."""
        try:
            with zipfile.ZipFile(target) as archive:
                book = ms._Workbook(archive)
                rows = list(book.rows(SUMMARY)) if SUMMARY in book.sheets else []
        except (zipfile.BadZipFile, FileNotFoundError, KeyError, IndexError, ValueError, ET.ParseError):
            return False
        known = next((row.get(1) for row in rows if row.get(0) == FINGERPRINT), None)
        if known is not None:
            return known == fingerprint
        return not (rows and (rows[0].get(0) or "").startswith("NOT CHECKED"))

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
