"""Read the Shopee and Lazada statement exports into one shape: orders with named amounts in cents.

One reader for every job that needs the platforms' statements, so a fee name is classified once.
It only reads the files it is given (standard library only, no network).

Files it reads:

- Shopee "Income released" workbook. Sheet `Income`: one `Order` row per order and refund; the
  `Sku` rows repeat the same money per product and are skipped. Sheet `Adjustment`: what Shopee
  takes back or charges after the payout. It is not on `Income`, so both are read.
- Lazada income report, as downloaded (`;` or `,` CSV, or the Income Overview workbook), or the
  workbook finance joins them into. All have one row per fee.

Files may overlap: the same row in two files counts once. A fee name, amount column, adjustment or
Shopee sheet this module does not know stops the read, because an unknown charge must be classified by a person, not guessed.
"""

import csv
import io
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

# What an amount is, seen from an AutoCount invoice.
SALE = "sale"  # price, discount or fee that SiteGiant books when the order is invoiced
RETURN = "return"  # money moved back because an item came back
AFFILIATE = "affiliate fee"
REBATE = "LazCoins rebate"
BOOST = "Product 360 Boost"
RETURN_SHIPPING = "return shipping"
HANDLING = "return handling fee"
CORRECTION = "fee correction or claim"
OTHER = "other charge"

ITEM_SOLD = "Item Price Credit"
ITEM_RETURNED = "Reversal Item Price"
CUSTOMER_SHIPPING = "Shipping Fee (Paid By Customer)"
REBATE_REVERSAL = "Reversal of Seller Virtual Credit-LazCoins Discount Rebate"
SHOPEE_PRICE = "Product Price"
SHOPEE_REFUND = "Refund Amount"
SHOPEE_LATER_REFUND = "Refund after the payout"

SHOPEE_COLUMNS = {
    SHOPEE_PRICE: SALE,
    "Beverage Container Return Scheme (BCRS) Deposit": OTHER,
    SHOPEE_REFUND: RETURN,
    "Shipping Fee Paid by Buyer": SALE,
    "Shipping Fee Charged by Logistic Provider": SALE,
    "Shipping Rebate From Shopee": SALE,
    "Reverse Shipping Fee": RETURN_SHIPPING,
    "Shipping Fee Saver Program Savings": OTHER,
    "Return to Seller Fee": RETURN_SHIPPING,
    "Rebate Provided by Shopee": SALE,
    "Voucher Sponsored by Seller": SALE,
    "Cofund Voucher Sponsored by Seller": SALE,
    "Coin Cashback Sponsored by Seller": SALE,
    "Cofund Coin Cashback Sponsored by Seller": SALE,
    "Commission fee (Incl. GST)": SALE,
    "Service Fee (incl. GST)": SALE,
    "Transaction Fee (Incl. Gst)": SALE,
    "AMS Commission Fee": AFFILIATE,
    "Shipping Fee Saver Program Fee": OTHER,
    "Ads Escrow Top Up Fee": OTHER,
}
SHOPEE_TOTAL = "Total Released Amount (S$)"
SHOPEE_AFTER_AMOUNTS = "Username (Buyer)"
# Every sheet of the workbook. The first two only repeat or split money that is on `Income`.
SHOPEE_SHEETS = ("Summary", "Service Fee Details", "Income", "Adjustment")
ADJUSTMENT_COLUMNS = (
    "Sequence No.", "Adjustment Complete Date", "Adjustment Type | Description", "Adjustment Reason", "Adjustment Amount",
    "Linked Order No.",
)
ADJUSTMENT_WITH_REASON = "Return Refund Adjustment/Compensation"  # one type for several things; the reason tells which
SHOPEE_ADJUSTMENTS = {
    ("Return Refund Adjustment After Order Completed", ""): (SHOPEE_LATER_REFUND, RETURN),
    (ADJUSTMENT_WITH_REASON, "(MP) Deduction (Return Refund)"): (SHOPEE_LATER_REFUND, RETURN),
    (ADJUSTMENT_WITH_REASON, "(MP) Returns Quality Check Handling Fee"): ("Returns Quality Check Handling Fee", HANDLING),
    ("BD Marketing", ""): ("BD Marketing", OTHER),
}

LAZADA_FEES = {
    ITEM_SOLD: SALE,
    "Campaign Fee": SALE,
    "Commission": SALE,
    "LazCoins Discount": SALE,
    "LazCoins Discount Promotion Fee": SALE,
    "Lazada Funded Commission from Seller Virtual Credit": SALE,
    "Payment Fee": SALE,
    "Price Cut Discount": SALE,
    "Promotional Charges Flexi-Combo": SALE,
    "Promotional Charges Vouchers": SALE,
    "SPA program Fee": SALE,
    "Seller Virtual Credit - Co-fund Price Cut": SALE,
    "Seller Virtual Credit - Co-fund Voucher": SALE,
    CUSTOMER_SHIPPING: SALE,
    "Shipping Fee Paid by Seller": SALE,
    "Shipping Fee Voucher (by Lazada)": SALE,
    ITEM_RETURNED: RETURN,
    "Payment Fee Credit": RETURN,
    "Reversal Campaign Fee": RETURN,
    "Reversal Commission": RETURN,
    "Reversal Price Cut Discount": RETURN,
    "Reversal Promotional Charges Flexi-Combo": RETURN,
    "Reversal Promotional Charges Vouchers": RETURN,
    "Reversal of LazCoins Discount": RETURN,
    "Reversal of LazCoins Discount Promotion Fee": RETURN,
    "Reversal of SPA Program Fee": RETURN,
    "Reversal of Shipping Fee (Charged by Lazada)": RETURN,
    "Reverse - Lazada Funded Commission from Seller Virtual Credit": RETURN,
    "Reverse - Seller Virtual Credit - Co-fund Price Cut": RETURN,
    "Reverse - Seller Virtual Credit - Co-fund Voucher": RETURN,
    "Shipping Fee Refund to Customer": RETURN,
    "Shipping Fee Voucher Refund to Laz": RETURN,
    "Sponsored Affiliates": AFFILIATE,
    "SVC-Sponsored Affiliate Rebate": AFFILIATE,
    "Sponsored Affiliates Refund": AFFILIATE,
    "Reversal of SVC-Sponsored Affiliate Rebate": AFFILIATE,
    "Seller Virtual Credit-LazCoins Discount Rebate": REBATE,
    REBATE_REVERSAL: REBATE,
    "Product 360 Boost": BOOST,
    "Product 360 Boost Rebate": BOOST,
    "Customer Return Delivery Fee": RETURN_SHIPPING,
    "Commission fee - correction for undercharge": CORRECTION,
    "Commission fee refund - correction for overcharge": CORRECTION,
    "Payment fee - correction for undercharge": CORRECTION,
    "Lost Claim": CORRECTION,
    "Strategic Seller Program Participation Fee": OTHER,
}
# What AutoCount holds as one line on Lazada invoices of early August 2026.
LUMP_FEES = ("Promotional Charges Vouchers", "Promotional Charges Flexi-Combo", "LazCoins Discount")
# An affiliate fee that is given back after the invoice was made.
AFFILIATE_REFUNDS = ("Sponsored Affiliates Refund", "Reversal of SVC-Sponsored Affiliate Rebate")

LAZADA_AMOUNT = ("Amount(Include Tax)", "Amount incl GST (S$)")  # as downloaded, as joined by finance
LAZADA_COLUMNS = (
    "Statement Number", "Transaction Date", "Fee Name", "Order Creation Date", "Order Number", "Order Line ID",
    "Seller SKU",
)

_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


class StatementError(Exception):
    """The file cannot be read safely: stop, never guess."""


@dataclass(frozen=True, order=True)
class Amount:
    day: date
    name: str
    kind: str
    cents: int  # GST included, signed as on the statement
    line_id: str = ""
    sku: str = ""


@dataclass
class Order:
    platform: str
    number: str
    created: date
    lines: list = field(default_factory=list)

    @property
    def last(self):
        return max(l.day for l in self.lines)

    def total(self, *kinds):
        """Sum in cents, of the given kinds or of everything."""
        return sum(l.cents for l in self.lines if not kinds or l.kind in kinds)

    def named(self, name):
        return [l for l in self.lines if l.name == name]


@dataclass
class Statement:
    platform: str
    orders: dict
    last: date
    lines_without_order: int = 0


def ex_gst(cents, gst_percent):
    """GST-inclusive cents to ex-GST cents, rounded to the nearest cent as AutoCount does."""
    value = Decimal(cents) * 100 / (100 + Decimal(gst_percent))
    return int(value.quantize(Decimal(1), ROUND_HALF_UP))


def to_cents(value, where):
    """Money text to whole cents. A workbook may store 10.9 as 10.900000000000001; more than that stops."""
    try:
        amount = Decimal(str(value).strip()) * 100
    except InvalidOperation:
        raise StatementError(f"{where}: {value!r} is not an amount") from None
    if not amount.is_finite():
        raise StatementError(f"{where}: {value!r} is not an amount")
    cents = amount.quantize(Decimal(1), ROUND_HALF_UP)
    if abs(amount - cents) > Decimal("0.000001"):
        raise StatementError(f"{where}: {value!r} is not in whole cents")
    return int(cents)


def to_day(value, where):
    """A date written as 2026-11-30, 30 Nov 2026 or an Excel day number."""
    text = str(value).strip()
    try:
        parts = text.split()
        if len(parts) == 3 and parts[1][:3].lower() in _MONTHS:
            return date(int(parts[2]), _MONTHS[parts[1][:3].lower()], int(parts[0]))
        if "-" in text[1:]:
            return date.fromisoformat(text[:10])
        return date(1899, 12, 30) + timedelta(days=int(Decimal(text)))
    except (ValueError, InvalidOperation, OverflowError):
        raise StatementError(f"{where}: {text!r} is not a date") from None


def _identifier(value):
    """Order numbers, line numbers and SKUs as text; a workbook may hold them as a number."""
    text = str(value or "").strip()
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    if "." in text and number.is_finite() and number == number.to_integral_value():
        return format(number.quantize(Decimal(1)), "f")
    return text


# ---------------------------------------------------------------------------------------------
# Files to rows


def _column_index(ref):
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + ord(ch.upper()) - 64
    return n - 1


class _Workbook:
    """Reads cell text from an .xlsx file, one sheet at a time."""

    def __init__(self, archive):
        self._zip = archive
        targets = {r.get("Id"): r.get("Target") for r in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))}
        self.sheets = {
            s.get("name"): targets[s.get(_R + "id")] for s in ET.fromstring(archive.read("xl/workbook.xml")).iter(_M + "sheet")
        }
        self._shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            with archive.open("xl/sharedStrings.xml") as handle:
                for _, item in ET.iterparse(handle):
                    if item.tag == _M + "si":
                        self._shared.append("".join(t.text or "" for t in item.iter(_M + "t")))
                        item.clear()

    def rows(self, sheet):
        """Yield {column index: text} per row, in order."""
        target = self.sheets[sheet]
        with self._zip.open(target.lstrip("/") if target.startswith("/") else "xl/" + target) as handle:
            for _, row in ET.iterparse(handle):
                if row.tag != _M + "row":
                    continue
                cells = {}
                for position, cell in enumerate(row.findall(_M + "c")):
                    text = self._text(cell)
                    if text is not None:
                        cells[_column_index(cell.get("r")) if cell.get("r") else position] = text
                yield cells
                row.clear()

    def _text(self, cell):
        if cell.get("t") == "inlineStr":
            return "".join(t.text or "" for t in cell.iter(_M + "t"))
        value = cell.find(_M + "v")
        if value is None or value.text is None:
            return None
        return self._shared[int(value.text)] if cell.get("t") == "s" else value.text


def _workbook_rows(path, pick):
    """Rows of the sheet `pick(workbook)` names. Any structural fault is one clear error."""
    try:
        with zipfile.ZipFile(path) as archive:
            book = _Workbook(archive)
            sheet = pick(book)
            if sheet is None:
                raise StatementError(f"{Path(path).name}: no statement sheet found")
            yield from book.rows(sheet)
    except (zipfile.BadZipFile, OSError, KeyError, IndexError, ValueError, ET.ParseError):
        raise StatementError(f"{Path(path).name}: not a readable workbook") from None


# ---------------------------------------------------------------------------------------------
# Shopee


def read_shopee(paths):
    """Read one or more Shopee income workbooks into a Statement."""
    payouts = {}  # (order, refund id, payout day) -> (created, amounts by name)
    adjustments = Counter()
    for path in paths:
        name = Path(path).name
        header = None
        for n, cells in enumerate(_workbook_rows(path, _shopee_sheet("Income")), 1):
            if n < 3:
                continue
            if header is None:
                header = _shopee_header(cells, name)
                continue
            get = lambda column: cells.get(header[column], "").strip()  # noqa: B023, E731
            if get("View By") != "Order":
                continue
            where = f"{name} row {n}"
            amounts = {c: to_cents(get(c) or "0", f"{where}, {c}") for c in SHOPEE_COLUMNS if c in header}
            if sum(amounts.values()) != to_cents(get(SHOPEE_TOTAL), f"{where}, {SHOPEE_TOTAL}"):
                raise StatementError(f"{where}: the amount columns do not add up to the payout")
            order = _identifier(get("Order ID"))
            if not order:
                raise StatementError(f"{where}: no order number")
            key = (order, get("refund id"), to_day(get("Payout Completed Date"), where))
            record = (to_day(get("Order Creation Date"), where), amounts)
            if payouts.setdefault(key, record) != record:
                raise StatementError(f"{where}: this order has two different payouts for the same day")
        if header is None:
            raise StatementError(f"{name}: the Income sheet is empty")
        adjustments |= _shopee_adjustments(path)
    orders = {}
    for (number, _, paid), (created, amounts) in sorted(payouts.items()):
        order = orders.setdefault(number, Order("Shopee", number, created))
        order.lines.extend(Amount(paid, c, SHOPEE_COLUMNS[c], v) for c, v in amounts.items() if v)
        if not any(amounts.values()):
            order.lines.append(Amount(paid, SHOPEE_PRICE, SALE, 0))
    for (day, name, kind, cents, number), count in sorted(adjustments.items()):
        if number not in orders:
            orders[number] = Order("Shopee", number, _shopee_day(number))
        orders[number].lines.extend([Amount(day, name, kind, cents)] * count)
    return _statement("Shopee", orders)


def _shopee_sheet(wanted):
    """Pick one sheet, and stop when the workbook lacks it or has one that could hold money nobody reads."""
    def pick(book):
        if wanted not in book.sheets:
            raise StatementError(f"no {wanted} sheet; this is not a complete Shopee income workbook")
        unknown = [s for s in book.sheets if s not in SHOPEE_SHEETS]
        if unknown:
            raise StatementError(f"unknown Shopee sheets {unknown}; find out what they hold before the next run")
        return wanted
    return pick


def _shopee_adjustments(path):
    """Count each row of the Adjustment sheet: (day, name, kind, cents, order number) -> how often."""
    name = Path(path).name
    header, total, found = None, None, Counter()
    for n, cells in enumerate(_workbook_rows(path, _shopee_sheet("Adjustment")), 1):
        if header is None:
            columns = {text.strip(): i for i, text in cells.items()}
            header = columns if all(c in columns for c in ADJUSTMENT_COLUMNS) else None
            continue
        number, day, kind, reason, amount, order = (cells.get(header[c], "").strip() for c in ADJUSTMENT_COLUMNS)
        where = f"{name}, Adjustment row {n}"
        if number == "Total Amount":
            total = to_cents(amount, where)
        elif any(text.strip() for text in cells.values()):
            what = SHOPEE_ADJUSTMENTS.get((kind, reason.split(" for order ")[0] if kind == ADJUSTMENT_WITH_REASON else ""))
            if what is None or not order:
                shown = reason.replace(order, "..") if order else reason
                raise StatementError(f"{where}: unknown adjustment {kind!r}, {shown!r}; classify it before the next run")
            found[(to_day(day, where), *what, to_cents(amount, where), _identifier(order))] += 1
    if header is None or total != sum(key[3] * count for key, count in found.items()):
        raise StatementError(f"{name}: the Adjustment sheet does not add up to its own total")
    return found


def _shopee_day(number):
    """An order that has an adjustment but no sale in these files: its number starts with its date (YYMMDD)."""
    try:
        return date.fromisoformat(f"20{number[:2]}-{number[2:4]}-{number[4:6]}")
    except ValueError:
        raise StatementError("the Adjustment sheet has an order that is on no Income sheet and has no date in its number") from None


def _shopee_header(cells, name):
    header = {text.strip(): i for i, text in cells.items()}
    needed = ("View By", "Order ID", "refund id", "Order Creation Date", "Payout Completed Date", SHOPEE_TOTAL,
              SHOPEE_PRICE, SHOPEE_REFUND, SHOPEE_AFTER_AMOUNTS)
    missing = [c for c in needed if c not in header]
    if missing:
        raise StatementError(f"{name}: missing columns {missing}")
    unknown = [c for c, i in header.items()
               if header[SHOPEE_TOTAL] < i < header[SHOPEE_AFTER_AMOUNTS] and c not in SHOPEE_COLUMNS]
    if unknown:
        raise StatementError(f"{name}: unknown amount columns {unknown}; classify them before the next run")
    return header


# ---------------------------------------------------------------------------------------------
# Lazada


def read_lazada(paths):
    """Read one or more Lazada income reports into a Statement."""
    seen = Counter()
    for path in paths:
        name = Path(path).name
        in_file = Counter()
        header = None
        for n, cells in enumerate(_lazada_rows(path), 1):
            if header is None:
                header = _lazada_header(cells, name)
                continue
            if not any(text.strip() for text in cells.values()):
                continue
            in_file[_lazada_key(cells, header, f"{name} row {n}")] += 1
        if header is None:
            raise StatementError(f"{name}: the file is empty")
        # The same charge can appear twice for real, so keep the most any one file shows.
        seen |= in_file
    orders, without_order = {}, 0
    for (_, day, fee, cents, number, line_id, sku, created), count in sorted(seen.items(), key=str):
        if not number:
            without_order += count
            continue
        order = orders.setdefault(number, Order("Lazada", number, created))
        order.created = min(order.created, created)
        order.lines.extend([Amount(day, fee, LAZADA_FEES[fee], cents, line_id, sku)] * count)
    return _statement("Lazada", orders, without_order)


def _lazada_rows(path):
    if Path(path).suffix.lower() == ".csv":
        try:
            text = Path(path).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            raise StatementError(f"{Path(path).name}: not a readable CSV file") from None
        first = text.split("\n", 1)[0]
        delimiter = ";" if first.count(";") > first.count(",") else ","
        return (dict(enumerate(row)) for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    return _workbook_rows(path, _lazada_sheet)


def _lazada_sheet(book):
    for sheet in book.sheets:
        first = next(book.rows(sheet), {})
        if "Fee Name" in (text.strip() for text in first.values()):
            return sheet
    return None


def _lazada_header(cells, name):
    header = {text.strip(): i for i, text in cells.items()}
    amount = [c for c in LAZADA_AMOUNT if c in header]
    missing = [c for c in LAZADA_COLUMNS if c not in header]
    if missing or len(amount) != 1:
        raise StatementError(f"{name}: missing columns {missing or list(LAZADA_AMOUNT[:1])}")
    header["amount"] = header[amount[0]]
    return header


def _lazada_key(cells, header, where):
    get = lambda column: cells.get(header[column], "").strip()  # noqa: E731
    fee = get("Fee Name")
    if fee not in LAZADA_FEES:
        raise StatementError(f"{where}: unknown fee name {fee!r}; classify it before the next run")
    number = _identifier(get("Order Number"))
    return (
        get("Statement Number"), to_day(get("Transaction Date"), where), fee, to_cents(get("amount"), where), number,
        _identifier(get("Order Line ID")), _identifier(get("Seller SKU")),
        to_day(get("Order Creation Date"), where) if number else None,
    )


def _statement(platform, orders, without_order=0):
    if not orders:
        raise StatementError(f"{platform}: the statement files hold no orders")
    for order in orders.values():
        order.lines.sort()
    return Statement(platform, orders, max(o.last for o in orders.values()), without_order)
