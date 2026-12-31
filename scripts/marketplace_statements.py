"""Read the Shopee and Lazada statement exports into one shape: orders with named amounts in cents.

One reader for every job that needs the platforms' statements, so a fee name is classified once.
It only reads the files it is given (standard library only, no network; Shopee's PDF needs the program pdftotext).

Files it reads:

- Shopee "Income released" workbook. Sheet `Income`: one `Order` row per order and refund; the
  `Sku` rows repeat the same money per product and are skipped. Sheet `Adjustment`: what Shopee
  takes back or charges after the payout. It is not on `Income`, so both are read.
- Shopee "My balance" transaction report: every line of the shop's Shopee wallet, with the balance after it.
- Shopee's income statement of a month, a PDF: the days it covers and the total that was paid out.
- Lazada income report, as downloaded (`;` or `,` CSV, or the Income Overview workbook), or the
  workbook finance joins them into. All have one row per fee.
- Lazada "My Balance": what was paid into the balance and withdrawn from it. Nobody has saved one yet, so its headings
  and kinds are assumed, and any other stops the read.

Each statement also says which days its files cover (`Statement.missing_days`), so that a file that was
left out can stop a run. Files may overlap: the same row in two files counts once. A fee name, amount column, adjustment or
Shopee sheet this module does not know stops the read, because an unknown charge must be classified by a person, not guessed.
`Statement.changed` names a sheet or a heading that is new or gone and touches no amount: the read goes on.

Run on its own, it compares a raw Lazada export with finance's joined file, line by line:

    python scripts/marketplace_statements.py --raw-lazada income.csv [...] --joined-lazada joined.xlsx

Exit codes: 0 equal, 1 different, 2 stopped. It writes no file and shows no order number.
"""

import argparse
import csv
import io
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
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
COMPENSATION = "compensation paid to us"
OTHER = "other charge"

ITEM_SOLD = "Item Price Credit"
ITEM_RETURNED = "Reversal Item Price"
CUSTOMER_SHIPPING = "Shipping Fee (Paid By Customer)"
REBATE_REVERSAL = "Reversal of Seller Virtual Credit-LazCoins Discount Rebate"
SHOPEE_PRICE = "Product Price"
SHOPEE_PRODUCT = "Product Name"
SHOPEE_REFUND = "Refund Amount"
SHOPEE_VOUCHERS = ("Voucher Sponsored by Seller", "Cofund Voucher Sponsored by Seller", "Rebate Provided by Shopee")  # beside the price of a product
SHOPEE_LATER_REFUND = "Refund after the payout"
SHOPEE_PART_REFUND = "Refund for a part quantity after the payout"
SHOPEE_LATER_REFUNDS = (SHOPEE_LATER_REFUND, SHOPEE_PART_REFUND)
SHOPEE_REFUND_PAID_BACK = "Refund paid to us"
SHOPEE_LATER_AFFILIATE = "BD Marketing"  # Shopee's balance report calls it an affiliate commission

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
SHOPEE_FEES = {"commission": "Commission fee (Incl. GST)", "payment": "Transaction Fee (Incl. Gst)", "programme": "Service Fee (incl. GST)"}
SHOPEE_TOTAL = "Total Released Amount (S$)"
SHOPEE_AFTER_AMOUNTS = "Username (Buyer)"
SHOPEE_BUYER_PAID = "Amount Paid By Buyer"
# The headings of the Income sheet with no amount that this module counts.
SHOPEE_OTHER_COLUMNS = (
    "Sequence No.", "View By", "Order ID", "refund id", "Product ID", "Product Name", "Order Creation Date", "Payout Completed Date",
    "Release Channel", "Order Type", SHOPEE_TOTAL, SHOPEE_AFTER_AMOUNTS, SHOPEE_BUYER_PAID, "Transaction Fee Rate (%)", "Buyer Payment Method",
    "Buyer Payment Method Details_1(if applicable)", "Payment Details / Installment Plan", "Shipping Fee Promotion by Seller", "Shipping Provider",
    "Courier Name", "Voucher Code From Seller", "Lost Compensation", "Cash refund to buyer amount", "Pro-rated coin offset for return refund Items",
    "Pro-rated Shopee voucher offset for returned items", "Pro-rated Bank Payment Channel Promotion for return refund Items",
    "Pro-rated Shopee Payment Channel Promotion  for return refund Items",
)
SHOPEE_PROGRAMMES = "Service Fee Details"  # splits the service fee of each order by the name of the programme
PROGRAMME_COLUMNS = ("Sequence No.", "Order ID")  # every other heading there is the name of a programme
# Every sheet of the workbook. The first two only repeat or split money that is on `Income`.
SHOPEE_SHEETS = ("Summary", SHOPEE_PROGRAMMES, "Income", "Adjustment")
ADJUSTMENT_COLUMNS = (
    "Sequence No.", "Adjustment Complete Date", "Adjustment Type | Description", "Adjustment Reason", "Adjustment Amount",
    "Linked Order No.",
)
ADJUSTMENT_OTHER_COLUMNS = ("Payout Completed Date",)  # of the order that the line belongs to
ADJUSTMENT_WITH_REASON = "Return Refund Adjustment/Compensation"  # one type for several things; the reason tells which
SHOPEE_ADJUSTMENTS = {
    ("Return Refund Adjustment After Order Completed", ""): (SHOPEE_LATER_REFUND, RETURN),
    (ADJUSTMENT_WITH_REASON, "(MP) Deduction (Return Refund)"): (SHOPEE_PART_REFUND, RETURN),
    (ADJUSTMENT_WITH_REASON, "(MP) Returns Quality Check Handling Fee"): ("Returns Quality Check Handling Fee", HANDLING),
    (SHOPEE_LATER_AFFILIATE, ""): (SHOPEE_LATER_AFFILIATE, AFFILIATE),
}
# Money Shopee pays us. The names are from its balance report; whether the Adjustment sheet shows them as the
# type or as the reason is not known yet, so both are accepted.
for _name in ("Compensation as Parcel was Lost", "Logistics Related Compensation"):
    SHOPEE_ADJUSTMENTS[(_name, "")] = SHOPEE_ADJUSTMENTS[(ADJUSTMENT_WITH_REASON, _name)] = (_name, COMPENSATION)
SHOPEE_ADJUSTMENTS[(ADJUSTMENT_WITH_REASON, "(MP) Refund (Return & Refund)")] = (SHOPEE_REFUND_PAID_BACK, COMPENSATION)
# Charges and payments that come after the payout, so the plugin cannot have had them on the invoice.
SHOPEE_LATER_KINDS = {name: kind for name, kind in SHOPEE_ADJUSTMENTS.values() if kind != RETURN}

BALANCE_SHEET = "Transaction Report"
BALANCE_COLUMNS = (
    "Date", "Transaction Type", "Description", "Order ID", "Money Direction", "Amount", "Status", "Balance After Transactions")
BALANCE_DONE = "Transaction Completed"
BALANCE_PAYOUT = "Order Income"
BALANCE_ADJUSTMENT = "Adjustment"
BALANCE_OTHER_TYPES = ("Withdrawals", "Seller Balance Payment")  # money that belongs to no order
UNKNOWN = "unknown"
# What a line of a balance list is, the same words for every platform.
INCOME, WITHDRAWAL, TOP_UP, OTHER_LINE = "income", "withdrawal", "top-up", "other line"
SHOPEE_BALANCE_KINDS = {BALANCE_PAYOUT: INCOME, "Withdrawals": WITHDRAWAL, "Seller Balance Payment": TOP_UP, BALANCE_ADJUSTMENT: OTHER_LINE}
# The balance report has its own words for what the Adjustment sheet shows. A description starts with one of these.
# The name must be the one that SHOPEE_ADJUSTMENTS gives: a deduction means the same whichever file it comes from.
BALANCE_ADJUSTMENTS = {
    "Wallet adjustment for order # due to Return/Refund after escrow release": (SHOPEE_LATER_REFUND, RETURN),
    "(MP) Deduction (Return Refund) for order #": (SHOPEE_PART_REFUND, RETURN),
    "(MP) Refund (Return & Refund) for order #": (SHOPEE_REFUND_PAID_BACK, COMPENSATION),
    "(MP) Returns Quality Check Handling Fee for order #": ("Returns Quality Check Handling Fee", HANDLING),
    "Deduction of Affiliate Marketing Solution commission fee for Order #": (SHOPEE_LATER_AFFILIATE, AFFILIATE),
    "Compensation as Parcel was Lost": ("Compensation as Parcel was Lost", COMPENSATION),
    "Logistics Related Compensation": ("Logistics Related Compensation", COMPENSATION),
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
LAZADA_RELEASED = "Release Date"
LAZADA_COLUMNS = (
    "Statement Number", "Transaction Date", "Fee Name", "Order Creation Date", "Order Number", "Order Line ID",
    "Seller SKU",
)
# The other headings of a report as downloaded. The accountant's joined file has fewer.
LAZADA_OTHER_COLUMNS = (
    "Statement Period", "VAT Amount", "Release Status", LAZADA_RELEASED, "Comment", "Lazada SKU", "WHT Amount", "WHT included in Amount",
    "Order Status", "Product Name", "Short Code",
)
# My Balance. ASSUMED: no export has been seen. Another heading or kind stops the read, and then the real one goes here.
LAZADA_BALANCE_COLUMNS = ("Transaction Date", "Transaction Type", "Transaction Number", "Amount")
LAZADA_BALANCE_NOT_NEEDED = ()  # headings a person has looked at, and that change nothing for the checks and the list
LAZADA_BALANCE_KINDS = {"Settlement": INCOME, "Withdrawal": WITHDRAWAL, "Top Up": TOP_UP}
LAZADA_QUIET_DAYS = 3  # a Lazada report names no period, but the shop has a line on almost every day

_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


class StatementError(Exception):
    """The file cannot be read safely: stop, never guess."""


class NotTried(StatementError):
    """This computer could not open the file, for example because it was too busy. That says nothing about the file."""


class DoesNotAddUp(StatementError):
    """The file can be read, but its own amounts contradict each other. `cents` is by how much, None when that is not known."""

    def __init__(self, text, cents=None):
        super().__init__(text)
        self.cents = cents


class ChangedFile(StatementError):
    """The platform changed the file: a sheet or a column is new or gone."""


@dataclass(frozen=True, order=True)
class FeeLine:
    """A charge by the platform's own name for it."""

    day: date
    name: str
    cents: int  # GST included, signed as on the statement
    number: str  # the order, "" when it belongs to none


@dataclass(frozen=True, order=True)
class Amount:
    day: date
    name: str
    kind: str
    cents: int  # GST included, signed as on the statement
    line_id: str = ""
    sku: str = ""


@dataclass(frozen=True, order=True)
class Product:
    """One product of a Shopee order, as its Income sheet has it below the order. The sheet gives neither our item code nor the units."""

    price: int  # cents of all its units, after a bundle discount
    refund: int  # what went back of it in the payout, a minus amount
    vouchers: int  # what the price is less than, a minus amount
    name: str = ""  # as the shop's page has it; it can have the style number, and never the size or the colour


@dataclass
class Order:
    platform: str
    number: str
    created: date
    lines: list = field(default_factory=list)
    buyer_paid: int = None  # Shopee only: cents, shipping included. None when the file does not say, or not clearly
    products: tuple = ()  # Shopee only: a Product for each row of one. They say which item came back; no amount of the order comes from them

    @property
    def last(self):
        return max(l.day for l in self.lines)

    def total(self, *kinds):
        """Sum in cents, of the given kinds or of everything."""
        return sum(l.cents for l in self.lines if not kinds or l.kind in kinds)

    def named(self, *names):
        return [l for l in self.lines if l.name in names]


def missing_days(covered, first, last, quiet_days=0):
    """The stretches of days from first to last that none of the `covered` (first day, last day) has.

    So many `quiet_days` in a row may be missing without being named.
    """
    gaps, reached, day = [], first - timedelta(days=1), timedelta(days=1)
    for start, end in (*sorted(covered), (last + day, last + day)):
        if (min(start, last + day) - reached).days - 1 > quiet_days:
            gaps.append((reached + day, min(start, last + day) - day))
        reached = max(reached, end)
    return gaps


@dataclass(frozen=True)
class DailyStatement:
    """One of Lazada's statements: a day of lines, with those that belong to no order."""

    number: str
    day: date
    released: date  # the day it was paid into the balance; None when the file does not say, or not one day
    cents: int


@dataclass
class Statement:
    platform: str
    orders: dict
    last: date
    lines_without_order: int = 0
    covered: tuple = ()  # (first day, last day) of every stretch the files cover
    quiet_days: int = 0  # so many days in a row may be missing without a statement being left out
    daily: tuple = ()  # Lazada only: a DailyStatement for each day
    shop_lines: tuple = ()  # Lazada only: a FeeLine for each charge that belongs to no order
    programmes: tuple = ()  # Shopee only: the parts of the service fee, a FeeLine each with the day of the order
    unknown: tuple = ()  # Shopee only: a FeeLine for each line of the Adjustment sheet that nobody has classified, also without an order
    changed: tuple = ()  # what is new or gone and touches no amount, in words

    def missing_days(self, first, last):
        """The stretches of days from first to last that no file covers."""
        return missing_days(self.covered, first, last, self.quiet_days)


@dataclass(frozen=True)
class BalanceLine:
    day: date
    time: str  # as written, "" when the file has none
    what: str  # INCOME, WITHDRAWAL, TOP_UP, OTHER_LINE or UNKNOWN
    text: str  # the platform's own words
    cents: int  # signed as on the list
    after: int  # the balance after this line; None when the list does not show it
    number: str  # the order, or the platform's number of the transaction


@dataclass
class IncomeStatement:
    """Shopee's own statement of a month."""

    first: date
    last: date
    total: int  # the order income paid out, in cents


@dataclass
class Balance:
    """A balance list. `lines` has only what belongs to an order of Shopee: its number -> a list of Amount."""

    period: tuple  # (From day, To day)
    lines: dict
    unknown: list  # what each line is that this module does not know, without its order number
    entries: tuple = ()  # every line as a BalanceLine, the oldest first
    problem: object = None  # the DoesNotAddUp of a list with a hole, when the reader was asked to go on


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
        for _, row in self._elements(sheet):
            yield {column: text for column, cell in row if (text := self._text(cell)) is not None}

    def _elements(self, sheet):
        """Yield (row element, [(column index, cell element)]) per row, in order. Excel leaves empty rows out."""
        target = self.sheets[sheet]
        with self._zip.open(target.lstrip("/") if target.startswith("/") else "xl/" + target) as handle:
            for _, row in ET.iterparse(handle):
                if row.tag != _M + "row":
                    continue
                yield row, [(_column_index(cell.get("r")) if cell.get("r") else position, cell)
                            for position, cell in enumerate(row.findall(_M + "c"))]
                row.clear()

    def _text(self, cell):
        if cell.get("t") == "inlineStr":
            return "".join(t.text or "" for t in cell.iter(_M + "t"))
        value = cell.find(_M + "v")
        if value is None or value.text is None:
            return None
        return self._shared[int(value.text)] if cell.get("t") == "s" else value.text


def _workbook_rows(path, pick, name=None):
    """Rows of the sheet `pick(workbook)` names. Any structural fault is one clear error."""
    name = name or Path(path).name
    try:
        with zipfile.ZipFile(path) as archive:
            book = _Workbook(archive)
            sheet = pick(book)
            if sheet is None:
                raise StatementError(f"{name}: no statement sheet found")
            yield from book.rows(sheet)
    except (zipfile.BadZipFile, zlib.error, OSError, KeyError, IndexError, ValueError, ET.ParseError):
        raise StatementError(f"{name}: not a readable workbook") from None


def _exported(path, name):
    """When a SiteGiant workbook was exported, as written inside it, so a copy or a download keeps it."""
    try:
        with zipfile.ZipFile(path) as archive:
            made = ET.fromstring(archive.read("docProps/core.xml")).findtext("{http://purl.org/dc/terms/}created")
    except (KeyError, ET.ParseError):
        made = None
    except (zipfile.BadZipFile, OSError):
        raise StatementError(f"{name}: not a readable workbook") from None
    if not made:
        raise StatementError(f"{name}: the workbook does not say when it was exported; export it from SiteGiant again")
    return made


def export_day(path, name):
    """The day a SiteGiant workbook was exported."""
    return to_day(_exported(path, name), f"{name}, day of the export")


def export_time(path, name):
    """The same to the second, on SiteGiant's clock. A list that a person saved again has the same time with another zone behind it."""
    made = _exported(path, name)
    try:
        return datetime.strptime(made.strip()[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise StatementError(f"{name}, time of the export: {made!r} is not a time") from None


def export_tables(path):
    """Yield (file name, workbook, rows) for a workbook with one sheet, or for each such workbook inside a zip file."""
    only_sheet = lambda book: next(iter(book.sheets)) if len(book.sheets) == 1 else None  # noqa: E731
    name = Path(path).name
    try:
        with zipfile.ZipFile(path) as archive:
            files = archive.namelist()
            inside = [] if "xl/workbook.xml" in files else [(f"{name}, {n}", io.BytesIO(archive.read(n))) for n in files]
    except (zipfile.BadZipFile, OSError):
        raise StatementError(f"{name}: not a readable workbook or zip file") from None
    for label, source in inside or [(name, path)]:
        yield label, source, _workbook_rows(source, only_sheet, label)


# ---------------------------------------------------------------------------------------------
# Shopee


def read_shopee(paths, unknown=None):
    """Read one or more Shopee income workbooks into a Statement.

    An adjustment that nobody has classified stops the reading. With a list as `unknown` it is described there instead,
    and its order gets a line of the kind UNKNOWN, as from the balance report.
    """
    payouts = {}  # (order, refund id, payout day) -> (created, amounts by name)
    adjustments, covered, buyer_paid = Counter(), [], {}
    parts, unclassified, changed, products = Counter(), Counter(), [], {}
    for path in paths:
        name = Path(path).name
        header, gone, rows = None, [], defaultdict(list)
        for n, cells in enumerate(_workbook_rows(path, _shopee_sheet("Income", gone)), 1):
            if n < 3:
                continue
            if header is None:
                header = _shopee_header(cells, name)
                changed += _changed_headings(name, header, (*SHOPEE_OTHER_COLUMNS, *SHOPEE_COLUMNS))
                continue
            get = lambda column: cells.get(header[column], "").strip()  # noqa: B023, E731
            where = f"{name} row {n}"
            if get("View By") == "Sku":
                price, refund, *vouchers = (to_cents(c in header and get(c) or "0", f"{where}, {c}") for c in (SHOPEE_PRICE, SHOPEE_REFUND, *SHOPEE_VOUCHERS))
                rows[_identifier(get("Order ID"))].append(Product(price, refund, sum(vouchers), get(SHOPEE_PRODUCT) if SHOPEE_PRODUCT in header else ""))
            if get("View By") != "Order":
                continue
            amounts = {c: to_cents(get(c) or "0", f"{where}, {c}") for c in SHOPEE_COLUMNS if c in header}
            if sum(amounts.values()) != to_cents(get(SHOPEE_TOTAL), f"{where}, {SHOPEE_TOTAL}"):
                raise DoesNotAddUp(f"{where}: the amount columns do not add up to the payout")
            order = _identifier(get("Order ID"))
            if not order:
                raise StatementError(f"{where}: no order number")
            key = (order, get("refund id"), to_day(get("Payout Completed Date"), where))
            record = (to_day(get("Order Creation Date"), where), amounts)
            if payouts.setdefault(key, record) != record:
                raise StatementError(f"{where}: this order has two different payouts for the same day")
            if SHOPEE_BUYER_PAID in header and get(SHOPEE_BUYER_PAID):
                buyer_paid.setdefault(order, set()).add(to_cents(get(SHOPEE_BUYER_PAID), f"{where}, {SHOPEE_BUYER_PAID}"))
        if header is None:
            raise StatementError(f"{name}: the Income sheet is empty")
        found, not_known, period, headings = _shopee_adjustments(path, unknown)
        products |= rows  # files can cover the same days, and one file has all rows of an order
        adjustments |= found
        unclassified |= not_known
        covered.append(period)
        changed += [*headings, *(f"{name}: the sheet {sheet!r} is gone" for sheet in gone)]
        if SHOPEE_PROGRAMMES not in gone:
            found, strange = _shopee_programmes(path)
            parts |= found
            changed += strange
    orders = {}
    for (number, _, paid), (created, amounts) in sorted(payouts.items()):
        order = orders.setdefault(number, Order("Shopee", number, created))
        order.lines.extend(Amount(paid, c, SHOPEE_COLUMNS[c], v) for c, v in amounts.items() if v)
        if not any(amounts.values()):
            order.lines.append(Amount(paid, SHOPEE_PRICE, SALE, 0))
    for (day, name, kind, cents, number), count in sorted(adjustments.items()):
        if not number:  # unknown, and of no order
            continue
        if number not in orders:
            orders[number] = Order("Shopee", number, _shopee_day(number))
        orders[number].lines.extend([Amount(day, name, kind, cents)] * count)
    for number, order in orders.items():
        order.products = tuple(sorted(products.get(number, ())))
    for number, amounts in buyer_paid.items():
        orders[number].buyer_paid = next(iter(amounts)) if len(amounts) == 1 else None
    statement = _statement("Shopee", orders, covered)
    statement.programmes = tuple(sorted(FeeLine(orders[number].created, programme, cents, number)
                                        for (number, programme, cents), count in parts.items() if number in orders for _ in range(count)))
    if strangers := {number for number, *_ in parts} - orders.keys():
        changed.append(f"{SHOPEE_PROGRAMMES} has {len(strangers)} order(s) that no Income sheet has")
    statement.changed, statement.unknown = tuple(changed), tuple(sorted(unclassified.elements()))
    return statement


def _shopee_programmes(path):
    """({(order number, programme, cents): how often}, what changed in words) from the sheet that splits the service fee.

    No figure comes from this sheet, so nothing in it stops the reading of the file.
    """
    name, header, found, strange, rows = Path(path).name, None, Counter(), [], 0
    try:
        for cells in _workbook_rows(path, _shopee_sheet(SHOPEE_PROGRAMMES)):
            texts = {i: text.strip() for i, text in cells.items() if text.strip()}
            if header is None:
                rows += bool(texts)
                header = texts if "Order ID" in texts.values() else None
                continue
            row = {header[i]: text for i, text in texts.items() if i in header}
            for programme in [text for text in row if text not in PROGRAMME_COLUMNS] if row.get("Order ID") else ():
                try:
                    cents = to_cents(row[programme], name)
                except StatementError:
                    strange.append(f"{name}: the column {programme!r} of {SHOPEE_PROGRAMMES} holds a word")
                    continue
                if cents:
                    found[(_identifier(row["Order ID"]), programme, cents)] += 1
    except StatementError as error:
        return Counter(), [f"{name}: the sheet {SHOPEE_PROGRAMMES} cannot be read: {error}"]
    columns = set(header.values()) if header else {"Sequence No."} if rows else set(PROGRAMME_COLUMNS)
    strange += [f"{name}: the sheet {SHOPEE_PROGRAMMES} has no column {column!r}" for column in PROGRAMME_COLUMNS if column not in columns]
    return found, list(dict.fromkeys(strange))


def _changed_headings(name, header, known, where=""):
    """What is new and what is gone, in words."""
    return [f"{name}: the column {text!r}{where} is {how}" for how, texts in (("new", [c for c in header if c not in known]), ("gone", [c for c in known if c not in header]))
            for text in texts if text]


def _shopee_sheet(wanted, gone=None):
    """Pick one sheet, and stop when the workbook lacks it or has one that could hold money nobody reads.

    With a list as `gone`, the names of the other sheets that the workbook lacks go there.
    """
    def pick(book):
        if wanted not in book.sheets:
            raise ChangedFile(f"no {wanted} sheet; this is not a complete Shopee income workbook")
        unknown = [s for s in book.sheets if s not in SHOPEE_SHEETS]
        if unknown:
            raise ChangedFile(f"unknown Shopee sheets {unknown}; find out what they hold before the next run")
        if gone is not None:
            gone.extend(sheet for sheet in SHOPEE_SHEETS if sheet not in book.sheets)
        return wanted
    return pick


def _shopee_adjustments(path, unknown):
    """Read the Adjustment sheet: ({(day, name, kind, cents, order number): how often}, {FeeLine of an unknown one: how often}, (From day, To day), what changed in words)."""
    name = Path(path).name
    header, total, found, unclassified, period = None, None, Counter(), Counter(), None
    for n, cells in enumerate(_workbook_rows(path, _shopee_sheet("Adjustment")), 1):
        if header is None:
            if cells.get(0, "").strip() == "From" and cells.get(2, "").strip() == "to":
                period = tuple(to_day(cells.get(i, ""), f"{name}, Adjustment row {n}") for i in (1, 3))
            columns = {text.strip(): i for i, text in cells.items()}
            missing = [c for c in ADJUSTMENT_COLUMNS if c not in columns]
            if missing and 2 * len(missing) < len(ADJUSTMENT_COLUMNS):  # the row of the headings, and one has another name
                raise ChangedFile(f"{name}: the sheet Adjustment has no column {', '.join(map(repr, missing))}")
            header = None if missing else columns
            continue
        number, day, kind, reason, amount, order = (cells.get(header[c], "").strip() for c in ADJUSTMENT_COLUMNS)
        where = f"{name}, Adjustment row {n}"
        if number == "Total Amount":
            total = to_cents(amount, where)
        elif any(text.strip() for text in cells.values()):
            what = SHOPEE_ADJUSTMENTS.get((kind, reason.split(" for order ")[0] if kind == ADJUSTMENT_WITH_REASON else ""))
            cents = to_cents(amount, where)
            problem, shown = "", reason.replace(order, "..") if order else reason
            if what is None or not order:
                problem = f"unknown adjustment {kind!r}, {shown!r}; classify it before the next run"
            elif _is_no_payment(what, cents):
                problem = f"{what[0]!r} is not a plus amount; it may be a refund, so find out what Shopee did"
            if problem and unknown is None:
                raise StatementError(f"{where}: {problem}")
            if problem:
                unknown.append(f"{name}: {problem}")
                what = UNKNOWN, UNKNOWN
                unclassified[FeeLine(to_day(day, where), f"{kind} {shown}".strip(), cents, _identifier(order))] += 1
            found[(to_day(day, where), *what, cents, _identifier(order))] += 1
    if header is None:
        raise ChangedFile(f"{name}: the sheet Adjustment has no row with its columns")
    if total != sum(key[3] * count for key, count in found.items()):
        raise DoesNotAddUp(f"{name}: the Adjustment sheet does not add up to its own total")
    if period is None or period[0] > period[1]:
        raise StatementError(f"{name}: the Adjustment sheet does not state its From and To dates")
    return found, unclassified, period, _changed_headings(name, header, (*ADJUSTMENT_COLUMNS, *ADJUSTMENT_OTHER_COLUMNS), " of the sheet Adjustment")


def _is_no_payment(what, cents):
    """Whether money that Shopee should pay us, by its (name, kind), was taken instead. Then nobody knows what it is."""
    return what[1] == COMPENSATION and cents <= 0


def is_balance_report(path):
    """Whether a workbook is Shopee's balance report, told by its sheet."""
    name = Path(path).name
    try:
        with zipfile.ZipFile(path) as archive:
            return BALANCE_SHEET in _Workbook(archive).sheets
    except (zipfile.BadZipFile, OSError, KeyError, ET.ParseError):
        raise StatementError(f"{name}: not a readable workbook") from None


def read_shopee_balance(path, stop_at_hole=True):
    """Read one balance report. A line of a kind that is not known is passed on as UNKNOWN.

    A file with a hole stops, or with `stop_at_hole=False` it says so in `problem`.
    """
    name = Path(path).name

    def pick(book):
        unknown = [sheet for sheet in book.sheets if sheet != BALANCE_SHEET]
        if unknown:
            raise ChangedFile(f"{name}: unknown sheets {unknown}; find out what they hold before the next run")
        return BALANCE_SHEET

    facts, rows, in_details = {}, [], False
    for n, cells in enumerate(_workbook_rows(path, pick), 1):
        row = [cells.get(i, "").strip() for i in range(max(cells, default=0) + 1)]
        while row and not row[-1]:
            row.pop()
        if in_details:
            if row:
                rows.append((f"{name} row {n}", row + [""] * (len(BALANCE_COLUMNS) - len(row))))
        elif row[:1] == [BALANCE_COLUMNS[0]]:
            if tuple(row) != BALANCE_COLUMNS:
                raise ChangedFile(f"{name}: these are not the columns of a balance report; find out what is new before the next run")
            in_details = True
        elif row and len(row) > 1:
            facts[row[0]] = row[1:]
    if not in_details or not all(text in facts for text in ("From", "To", "Total Money In", "Total Money Out")):
        raise StatementError(f"{name}: this is not a complete balance report")
    period = to_day(facts["From"][0], f"{name}, From"), to_day(facts["To"][0], f"{name}, To")
    problem = None
    try:
        _check_balance(name, rows, sum(to_cents(facts[text][3], f"{name}, {text}") for text in ("Total Money In", "Total Money Out")))
    except DoesNotAddUp as error:
        if stop_at_hole:
            raise
        problem = error
    lines, unknown, entries = {}, [], []
    for where, (day, kind, text, number, _, amount, status, after) in rows:
        number = "" if number == "-" else _identifier(number)
        plain = re.sub(rf"#?{re.escape(number)}", "#", text) if number else text
        cents = to_cents(amount, where)
        what = _balance_kind(kind, plain, number) if status == BALANCE_DONE else None
        if what is None or _is_no_payment(what, cents):
            unknown.append(f"unknown line {kind!r}, {plain.replace('#', '..')!r}" + (f" with status {status!r}" if status != BALANCE_DONE else ""))
            what = UNKNOWN, UNKNOWN
        if number:
            lines.setdefault(number, []).append(Amount(to_day(day, where), *what, cents))
        line_kind = SHOPEE_BALANCE_KINDS.get(kind, UNKNOWN) if status == BALANCE_DONE else UNKNOWN
        shown = text if kind in SHOPEE_BALANCE_KINDS and status == BALANCE_DONE else f"{kind}, {status}" if status != BALANCE_DONE else kind
        entries.append(BalanceLine(to_day(day, where), day[10:].strip() if ":" in day else "", line_kind, shown, cents, to_cents(after, where), number))
    return Balance(period, lines, unknown, tuple(reversed(entries)), problem)


def _check_balance(name, rows, total):
    """Every line has the balance after it, newest first, so a line that is not there leaves a jump."""
    amounts = [(to_cents(row[5], where), to_cents(row[7], where)) for where, row in rows]
    days = [to_day(row[0], where) for where, row in rows]
    for (cents, after), (_, before), newer, older in zip(amounts, amounts[1:], days, days[1:]):
        if before + cents != after:
            raise DoesNotAddUp(f"{name}: the balance after each line does not add up, so a line is missing or was changed "
                               f"from {older} to {newer}; download it again", abs(before + cents - after))
    if (listed := sum(cents for cents, _ in amounts)) != total:
        ends = f", so a line until {days[-1]} or from {days[0]} is missing" if days else ""
        raise DoesNotAddUp(f"{name}: the lines do not add up to the report's own totals{ends}; download it again", abs(listed - total))


def _balance_kind(kind, text, number):
    """(name, kind) of a line, or None when nobody has looked at it yet. `text` is the description with # for the order number."""
    if kind == BALANCE_PAYOUT and number:
        return BALANCE_PAYOUT, SALE
    if kind in BALANCE_OTHER_TYPES and not number or kind == BALANCE_ADJUSTMENT and not number:
        return kind, OTHER  # a marketing package, a reward: money of the shop, not of an order
    if kind == BALANCE_ADJUSTMENT:
        return next((what for start, what in BALANCE_ADJUSTMENTS.items() if text.startswith(start)), None)
    return None


def read_shopee_statement(path):
    """Read Shopee's income statement of a month, the PDF."""
    name = Path(path).name
    text = _pdf_text(path)
    days = re.search(r"Statement for (\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)", text)
    if not days:
        raise StatementError(f"{name}: this is no income statement of Shopee, or its days cannot be read")
    # The program mixes up the order of labels and amounts, but the first amount is always the total. No other one counts:
    # the PDF also shows its parts and its days, and an amount there can be the wrong total by chance.
    shown = re.search(r"(-?)S\$\s?([\d,.]+)", text)
    if not shown or shown[1] or not re.fullmatch(r"\d{1,3}(,\d{3})*\.\d\d", shown[2]):  # with a minus it is the total of the adjustments
        raise StatementError(f"{name}: the total cannot be read")
    return IncomeStatement(*(to_day(day, name) for day in days.groups()), to_cents(shown[2].replace(",", ""), name))


def _pdf_program():
    """pdftotext comes with Git for Windows. A job that Windows starts does not always find it by its name alone."""
    beside_git = Path(os.environ.get("ProgramFiles", "")) / "Git" / "mingw64" / "bin" / "pdftotext.exe"
    return shutil.which("pdftotext") or (str(beside_git) if beside_git.is_file() else None)


def _pdf_text(path):
    program, name = _pdf_program(), Path(path).name
    if not program:
        raise StatementError(f"{name}: the program pdftotext is not on this computer; it comes with Git for Windows")
    try:
        done = subprocess.run([program, "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=60, check=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return done.stdout.decode("utf-8")
    except (OSError, subprocess.TimeoutExpired):
        raise NotTried(f"{name}: the program pdftotext did not start, or was not done in time") from None
    except (subprocess.SubprocessError, UnicodeDecodeError):
        raise StatementError(f"{name}: not a readable PDF") from None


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
        raise ChangedFile(f"{name}: missing columns {missing}")
    unknown = [c for c, i in header.items()
               if header[SHOPEE_TOTAL] < i < header[SHOPEE_AFTER_AMOUNTS] and c not in SHOPEE_COLUMNS]
    if unknown:
        raise ChangedFile(f"{name}: unknown amount columns {unknown}; classify them before the next run")
    return header


# ---------------------------------------------------------------------------------------------
# Lazada


def read_lazada(paths, unknown=None):
    """Read one or more Lazada income reports into a Statement.

    A fee name that nobody has classified stops the reading. With a list as `unknown` it goes there as a
    FeeLine instead, and its order gets it with the kind UNKNOWN.
    """
    released, changed = {}, []
    seen = _lazada_lines(paths, released, changed, unknown is not None)
    if unknown is not None:
        unknown += sorted({FeeLine(day, fee, cents, number) for _, day, fee, cents, number, *_ in seen if fee not in LAZADA_FEES})
    orders, without_order, daily, shop_lines = {}, 0, Counter(), []
    for (statement, day, _, cents, *_), count in seen.items():
        daily[statement, day] += cents * count
    for (_, day, fee, cents, number, line_id, sku, created), count in sorted(seen.items(), key=str):
        if not number:
            without_order += count
            shop_lines += [FeeLine(day, fee, cents, "")] * count
            continue
        order = orders.setdefault(number, Order("Lazada", number, created))
        order.created = min(order.created, created)
        order.lines.extend([Amount(day, fee, LAZADA_FEES.get(fee, UNKNOWN), cents, line_id, sku)] * count)
    statement = _statement("Lazada", orders, {(key[1], key[1]) for key in seen}, LAZADA_QUIET_DAYS, without_order)
    statement.daily = tuple(DailyStatement(number, day, next(iter(released[number])) if len(released[number]) == 1 else None, cents)
                            for (number, day), cents in sorted(daily.items(), key=lambda item: item[0][1]))
    statement.changed, statement.shop_lines = tuple(changed), tuple(sorted(shop_lines))
    return statement


def _lazada_lines(paths, released=None, changed=None, any_fee=False):
    """Count each line of the reports; the fields of a line are LAZADA_LINE_FIELDS.

    With a dict as `released`, the days on which each statement was paid into the balance go there; None is a line without one.
    With a list as `changed`, the headings and the sheets go there that a report as downloaded does not have, or has not any more.
    """
    seen = Counter()
    for path in paths:
        name = Path(path).name
        in_file = Counter()
        header, more = None, []
        for n, cells in enumerate(_lazada_rows(path, more), 1):
            if header is None:
                header = _lazada_header(cells, name)
                if changed is not None:
                    changed += [f"{name}: the sheet {sheet!r} is new" for sheet in more]
                    changed += _changed_headings(name, [c for c in header if c != "amount"], (*LAZADA_COLUMNS, LAZADA_AMOUNT[0], *LAZADA_OTHER_COLUMNS))
                continue
            if not any(text.strip() for text in cells.values()):
                continue
            key = _lazada_key(cells, header, f"{name} row {n}", any_fee)
            in_file[key] += 1
            if released is not None:
                day = cells.get(header.get(LAZADA_RELEASED, -1), "").strip()
                released.setdefault(key[0], set()).add(to_day(day, f"{name} row {n}, {LAZADA_RELEASED}") if day else None)
        if header is None:
            raise StatementError(f"{name}: the file is empty")
        # The same charge can appear twice for real, so keep the most any one file shows.
        seen |= in_file
    return seen


def _lazada_rows(path, more=None):
    """The rows of a report, a CSV file or a workbook. With a list as `more`, the sheets go there that nobody reads."""
    if Path(path).suffix.lower() == ".csv":
        try:
            text = Path(path).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            raise StatementError(f"{Path(path).name}: not a readable CSV file") from None
        first = text.split("\n", 1)[0]
        delimiter = ";" if first.count(";") > first.count(",") else ","
        if re.search(rf"(^|{delimiter})\"?\d[.,]\d+E\+\d+\"?({delimiter}|$)", text, re.M):
            raise StatementError(f"{Path(path).name}: this file was opened and saved in Excel, which rounds order numbers; download it again")
        return (dict(enumerate(row)) for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))

    def pick(book):
        sheet = _lazada_sheet(book)
        if more is not None:
            more.extend(other for other in book.sheets if other != sheet)
        return sheet
    return _workbook_rows(path, pick)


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
        raise ChangedFile(f"{name}: missing columns {missing or list(LAZADA_AMOUNT[:1])}")
    header["amount"] = header[amount[0]]
    return header


def _lazada_key(cells, header, where, any_fee):
    get = lambda column: cells.get(header[column], "").strip()  # noqa: E731
    fee = get("Fee Name")
    if fee not in LAZADA_FEES and not (any_fee and fee):
        raise StatementError(f"{where}: unknown fee name {fee!r}; classify it before the next run")
    number = _identifier(get("Order Number"))
    return (
        get("Statement Number"), to_day(get("Transaction Date"), where), fee, to_cents(get("amount"), where), number,
        _identifier(get("Order Line ID")), _identifier(get("Seller SKU")),
        to_day(get("Order Creation Date"), where) if number else None,
    )


def read_lazada_balance(path):
    """Read Lazada's My Balance list. It names no period, so it covers the days from its first to its last line."""
    name, header, entries, headings = Path(path).name, None, [], None
    rows = _lazada_rows(path) if Path(path).suffix.lower() == ".csv" else _workbook_rows(path, lambda book: next(iter(book.sheets)) if len(book.sheets) == 1 else None)
    for n, cells in enumerate(list(rows), 1):  # list: the file is closed again also when a line stops the read
        texts = {text.strip(): i for i, text in cells.items() if text.strip()}
        if header is None:
            header = texts if all(column in texts for column in LAZADA_BALANCE_COLUMNS) else None
            if headings is None and len(texts) >= len(LAZADA_BALANCE_COLUMNS):
                headings = [text for text in texts if not re.search(r"\d", text)]  # a row of data can have the number of a bank account
            if header and (strange := _strange_headings(cells)):
                raise ChangedFile(f"{name}: nobody has seen these headings yet: {', '.join(strange)}")
            continue
        if not texts:
            continue
        if not {i for i, text in cells.items() if text.strip()} <= set(header.values()):
            raise ChangedFile(f"{name} row {n}: a column without a heading")
        day, kind, number, amount = (cells.get(header[column], "").strip() for column in LAZADA_BALANCE_COLUMNS)
        where = f"{name} row {n}"
        what, cents = LAZADA_BALANCE_KINDS.get(kind, UNKNOWN), to_cents(amount, where)
        if what == WITHDRAWAL and cents >= 0:
            raise StatementError(f"{where}: a withdrawal without a minus, which nobody has seen yet")
        entries.append(BalanceLine(to_day(day, where), day[10:].strip() if ":" in day else "", what, kind, cents, None, _identifier(number)))
    if header is None:
        raise ChangedFile(f"{name}: nobody has seen these headings yet: {', '.join(headings or ['none'])}")
    if not entries:
        raise StatementError(f"{name}: the file is empty")
    entries.sort(key=lambda line: line.day)
    return Balance((entries[0].day, entries[-1].day), {}, [], tuple(entries))


def _strange_headings(cells):
    """The headings of My Balance that are on neither list, or there twice. One could say that a line does not count."""
    known, strange = {*LAZADA_BALANCE_COLUMNS, *LAZADA_BALANCE_NOT_NEEDED}, []
    for heading in filter(None, (text.strip() for text in cells.values())):
        if heading in known:
            known.remove(heading)
        else:
            strange.append(heading if not re.search(r"\d", heading) else "one with a number in it")
    return strange


def _statement(platform, orders, covered, quiet_days=0, without_order=0):
    if not orders:
        raise StatementError(f"{platform}: the statement files hold no orders")
    for order in orders.values():
        order.lines.sort()
    return Statement(platform, orders, max(o.last for o in orders.values()), without_order, tuple(covered), quiet_days)


# ---------------------------------------------------------------------------------------------
# The raw Lazada export against finance's joined file


LAZADA_LINE_FIELDS = (
    "Statement Number", "Transaction Date", "Fee Name", "Amount", "Order Number", "Order Line ID", "Seller SKU",
    "Order Creation Date",
)
SAME_MONEY = (1, 2, 3, 4)  # day, fee, amount and order


def compare_lazada(raw_paths, joined_paths):
    """Compare both sources on the days of the raw export. Returns (is equal, text lines without order numbers)."""
    raw, joined = _lazada_lines(raw_paths), _lazada_lines(joined_paths)
    if not raw:
        raise StatementError("the raw Lazada export holds no lines")
    first, last = min(key[1] for key in raw), max(key[1] for key in raw)
    joined = Counter({key: n for key, n in joined.items() if first <= key[1] <= last})
    only_raw, only_joined = raw - joined, joined - raw
    text = [f"Lazada lines from {first} to {last}: {raw.total()} in the raw export, {joined.total()} in the joined file"]
    if not only_raw and not only_joined:
        return True, [*text, "The two sources are equal"]
    for lines, where in ((only_raw, "the raw export"), (only_joined, "the joined file")):
        cents = sum(key[3] * n for key, n in lines.items())
        text.append(f"{lines.total()} line{'' if lines.total() == 1 else 's'} only in {where}, {Decimal(cents) / 100:.2f} in total")
        text.extend(f"  {fee}: {n}" for fee, n in sorted(_count(lines, lambda key: key[2]).items()))
    # The same charge with another line number or date would count twice when both files are given to the match.
    money = lambda key: tuple(key[i] for i in SAME_MONEY)  # noqa: E731
    others = {money(key): key for key in only_joined}
    differ = Counter()
    for key, n in only_raw.items():
        if money(key) in others:
            differ[", ".join(f for f, a, b in zip(LAZADA_LINE_FIELDS, key, others[money(key)]) if a != b)] += n
    text.extend(f"{n} of them has the same day, fee, amount and order, but another {fields}" for fields, n in sorted(differ.items()))
    return False, text


def _count(lines, what):
    counts = Counter()
    for key, n in lines.items():
        counts[what(key)] += n
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare a raw Lazada export with finance's joined file (offline, read only).")
    parser.add_argument("--raw-lazada", nargs="+", required=True, help="Lazada income reports as downloaded")
    parser.add_argument("--joined-lazada", nargs="+", required=True, help="finance's joined workbook for the same days")
    args = parser.parse_args(argv)
    try:
        equal, text = compare_lazada(args.raw_lazada, args.joined_lazada)
    except StatementError as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 2
    print("\n".join(text))
    return 0 if equal else 1


if __name__ == "__main__":
    sys.exit(main())
