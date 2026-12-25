"""Read what SiteGiant knows about each Shopee and Lazada order: net sale, refund, fees and returned items.

`SalesSource` is the only thing the rules in marketplace_sales.py know about. `SiteGiantFiles` is the one
source today: the exports a person downloads. Another source, such as an API, only has to return the same
`SalesData`; no rule changes. This module reads local files and nothing else (standard library, no network).

Files it reads, as downloaded (a workbook, or the zip SiteGiant puts it in):

- Shopee Payment Reconciliation V2, General Report: one row per order.
- Lazada Payment Reconciliation V2, Detail Report: one row per order, one column per Lazada fee name.
- Marketplace Order Return Management: one row per returned item. It is needed because the Shopee report
  does not show a refund that was taken back after the payout.

A person can add one small file (`read_coins`): the Shopee coins of the few orders that need them. No export of
SiteGiant has them; Shopee's own income file does (marketplace_shopee_files.py).

A return has one of four answers: the sale is given back, the sale stands, it is undecided, or it is closed,
which proves nothing on Shopee by itself. The last two are passed on as such, so that nobody guesses.

Net sale is product price less seller discounts and refunds, plus what the platform pays towards a discount.
Fees, affiliate commission and shipping are not in it. All amounts here are cents with GST included.

A column, return status or channel this module does not know stops the read, and so does an amount with an
unexpected sign or in a column that never held money: a person must find out what it is first.
"""

import csv
import re
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from fractions import Fraction
from functools import partial
from pathlib import Path

import marketplace_statements as ms

SHOPEE, LAZADA = "Shopee", "Lazada"


@dataclass(frozen=True)
class SiteGiantOrder:
    """One marketplace order. Cents, GST included. Fees are what was charged, so a charge is a plus amount."""

    platform: str
    number: str  # the platform's own order number, which AutoCount also holds
    day: date  # order date: it decides the month
    status: str
    net_sale: int  # after the refund in this report
    refund: int = 0  # what that refund took off the sale; Shopee can show it before the seller voucher
    rebate: int = 0  # part of the net sale the platform pays (Shopee rebate, LazCoins rebate)
    fees: int = 0
    affiliate: int = 0
    shipping: int = 0
    other: int = 0  # claims, corrections and adjustments
    commission: int = 0  # part of the fees, and so are the next two; what is left of them has no name of its own
    payment: int = 0
    programme: int = 0
    return_shipping: int = 0  # part of the shipping
    unknown_charge: int = 0  # the part of `other` that nobody has explained yet: it may be a refund
    refund_in_other: bool = False  # Shopee only: its own files say that a refund is in `other`
    items_back: int = 0  # Lazada only: the price of the refunded items before discounts, so it tells which items
    voucher: int = None  # the seller voucher the report still counts; None when the report does not say
    unpaid_shipping: int = 0  # asked from the buyer and never paid out, because no sale is left
    list_price: int = 0  # Lazada only: what was sold, before any discount
    discounts: int = 0  # Lazada only: what all discounts took off the sale before any refund, less Lazada's own part
    share_left: Fraction = Fraction(0)  # Lazada only: what it paid towards the refunded items and has not taken back yet
    rebate_left: Fraction = Fraction(0)  # the part of share_left that is LazCoins rebate, which AutoCount does not book
    given_back: tuple = ()  # units by item of each return that was given back, one Counter for each
    back_lines: tuple = ()  # (item, units, day) of every line of those returns
    return_day: date = None  # the first day of any return on the list, whatever its status
    undecided: Counter = field(default_factory=Counter)  # units of returns that can still go either way
    returns: int = 0  # how many returns those two are
    refused: bool = False  # the list also has a return that was closed, cancelled or rejected
    closed: int = 0  # Shopee only: how many of those were closed. Shopee may have taken money back for them all the same
    closed_units: tuple = field(default=(), compare=False)  # units by item of each closed return, one Counter for each
    listed: bool = False  # the list has any return of this order, whatever its status
    buyer_refund: int = 0  # Shopee only: what the buyer got back for the returns that were given back
    platform_voucher: int = 0  # Shopee only: Shopee's own voucher. The buyer paid that much less, and we did not
    coins: int = None  # Shopee only: the same for Shopee coins; None when they are not known
    typed_coins: int = None  # what a person typed for them. Shopee's own file wins over it
    after_payout: tuple = ()  # Shopee only, from its own files: (what, cents) of every line after the payout. SiteGiant lacks them
    maybe_twice: int = 0  # Shopee only: cents of the deductions in there that another file has on another day. Not in after_payout again
    last_entry: date = None  # Lazada only: the day of its newest entry for this order
    exported: date = field(default=None, compare=False)  # the day of the report it is from, which shows nothing later. None: not known
    # Lazada takes a return back in steps, so its report can hold a part of the sale for a while after the return.
    returned_whole: bool = False  # the whole order came back, even when some of the sale is still there
    return_started: bool = False  # small amounts are taken back, the item price is not

    @property
    def returned(self):
        """Units given back by item, all returns together."""
        return sum(self.given_back, Counter())

    @property
    def refund_shown(self):
        """The report has the refund of an item. Small amounts taken back before it are not that yet."""
        return bool(self.refund) and not self.return_started

    @property
    def refund_not_listed(self):
        """The report has a refund, and the return list has no return that could be it."""
        return self.refund_shown and not self.returned and not self.undecided

    @property
    def payout(self):
        return self.net_sale - self.fees - self.affiliate - self.shipping - self.other


@dataclass(frozen=True)
class SalesData:
    orders: dict  # (platform, order number) -> SiteGiantOrder
    newest_returns: dict = field(default_factory=dict)  # platform -> the day of its newest return on the list, whatever its status
    repeated: frozenset = frozenset()  # keys of orders that are twice in one payment file; they count once
    accepted: dict = field(default_factory=dict)  # the same key -> how many of its returns were given back, for every order on the list
    newest_entry: date = None  # the day of the newest entry of any Lazada order: how far Lazada's report goes
    closed: frozenset = frozenset()  # keys of orders with a closed return on the list and none that is undecided


class SalesSource(ABC):
    """Where the orders come from."""

    @abstractmethod
    def read(self):
        """Return SalesData, or raise StatementError when anything is unknown or incomplete."""


# ---------------------------------------------------------------------------------------------
# What each column is

_INFO = "not money we use"
_NEVER = "never held money yet"  # an amount here changes the payout in a way nobody has seen
_FEE, _AFFILIATE, _SHIPPING_IN, _SHIPPING_OUT, _RETURN_SHIPPING = "fee", "affiliate", "shipping in", "shipping out", "return shipping"
_REFUND, _REBATE, _VOUCHER, _ADJUSTMENT, _PAYOUT = "refund", "rebate", "voucher", "adjustment", "payout"
_PLATFORM_VOUCHER = "platform voucher"
_MINUS = (_REFUND, _SHIPPING_OUT)  # these are shown as minus amounts
_ANY_SIGN = (_ADJUSTMENT, _PAYOUT)

_SHOPEE_ORDER, _LAZADA_ORDER, _DAY, _SHOPEE_STATUS, _LAZADA_STATUS = (
    "Shopee Order No", "Lazada Order No", "Order Date", "SiteGiant Order Status", "Sitegiant Order Status")
_BUYER_SHIPPING = "Customer Paid Shipping (SGD)"
_ENTRY_DAYS = "Transaction Date"  # every day on which Lazada booked something for the order: "12 Nov 2026, 13 Dec 2026"
HANDLING_FEE = -447  # Shopee's fee for checking a returned parcel: the only adjustment anyone has explained
SHOPEE_FEES = {"commission": "Commission Fee (SGD)", "payment": "Transaction Fee (SGD)", "programme": "Service Fee (SGD)"}
SHOPEE_COLUMNS = {
    "Order ID": _INFO, _SHOPEE_ORDER: _INFO, _DAY: _INFO, _SHOPEE_STATUS: _INFO, "Shopee Order Status": _INFO,
    "Courier Company": _INFO, "Tracking No": _INFO, "Total Order Weight (KG)": _INFO, "Total Order Amount (SGD)": _INFO,
    _BUYER_SHIPPING: _SHIPPING_IN,
    "Shopee Shipping Rebate (SGD)": _SHIPPING_IN,
    "Shopee Shipping Charge (SGD)": _SHIPPING_OUT,
    "Shipping Fee SST (SGD)": _NEVER,
    "Different Amount Shipping Fee (SGD)": _INFO,
    "Service Fee (SGD)": _FEE,
    "Seller Coin Cash Back (SGD)": _NEVER,
    "Transaction Fee (SGD)": _FEE,
    "Commission Fee (SGD)": _FEE,
    "Platform Infrastructure Fee (SGD)": _NEVER,
    "Seller Return Refund (SGD)": _REFUND,
    "Reverse Shipping Fee (SGD)": _RETURN_SHIPPING,
    "Reverse Shipping Fee SST (SGD)": _NEVER,
    "Shopee Voucher (SGD)": _PLATFORM_VOUCHER, "Voucher From Seller (SGD)": _VOUCHER, "Seller Voucher Code": _INFO,
    "Vouchers & Rebates (SGD)": _REBATE,
    "Shipping Seller Proctection Fee (SGD)": _NEVER,  # spelled like this in the export
    "AMS Commission Fee (SGD)": _AFFILIATE,
    "Ads Escrow Top Up Fee (SGD)": _NEVER,
    "Product Goods & Services Tax (SGD)": _NEVER, "Value Added Tax (SGD)": _NEVER, "Import Duty (SGD)": _NEVER,
    "Order Adjustment Amount (SGD)": _ADJUSTMENT,
    "Shopee Payout Amount (SGD)": _PAYOUT,
}

LAZADA_TEXT_COLUMNS = (
    "Order ID", _LAZADA_ORDER, _DAY, _LAZADA_STATUS, "Lazada Order Status", "Courier Company", "Tracking No",
    "Total Order Weight (KG)", _ENTRY_DAYS,
)
# Every other Lazada column is a fee name of Lazada's own statement, so ms.LAZADA_FEES says what it is.
# These are the ones finance counts as net sale.
LAZADA_SALE = (
    ms.ITEM_SOLD, "Promotional Charges Vouchers", "Promotional Charges Flexi-Combo", "LazCoins Discount", "Price Cut Discount",
    "Seller Virtual Credit - Co-fund Voucher", "Seller Virtual Credit - Co-fund Price Cut",
)
LAZADA_SALE_BACK = (
    ms.ITEM_RETURNED, "Reversal Promotional Charges Vouchers", "Reversal Promotional Charges Flexi-Combo",
    "Reversal of LazCoins Discount", "Reversal Price Cut Discount", "Reverse - Seller Virtual Credit - Co-fund Voucher",
    "Reverse - Seller Virtual Credit - Co-fund Price Cut",
)
# The fees with a name of their own: what was charged and what came back. The others, such as the LazCoins promotion, have none.
LAZADA_NAMED_FEES = {
    "commission": ("Commission", "Reversal Commission"),
    "payment": ("Payment Fee", "Payment Fee Credit"),
    "programme": ("SPA program Fee", "Reversal of SPA Program Fee"),
}
# What Lazada pays towards a sale, and what takes it back. It takes this back later than the item price.
LAZADA_SHARE = {
    "Seller Virtual Credit - Co-fund Voucher": "Reverse - Seller Virtual Credit - Co-fund Voucher",
    "Seller Virtual Credit - Co-fund Price Cut": "Reverse - Seller Virtual Credit - Co-fund Price Cut",
    "Seller Virtual Credit-LazCoins Discount Rebate": ms.REBATE_REVERSAL,
}

_CHANNEL, _RETURN_ORDER, _RETURN_STATUS, _RETURN_ITEM, _RETURN_UNITS, _RETURN_DAY, _RETURN_REFUND = (
    "Channel", "COID", "Return Order Status", "iSKU", "Returned Quantity", "Create Time", "Total Refund Amount")
RETURN_COLUMNS = (
    "No.", "Return SN", "Order ID", _RETURN_ORDER, _CHANNEL, "Return Tracking No", _RETURN_REFUND, _DAY, _RETURN_DAY,
    "Due Time", "Received", "Draft", "Restored", "Date Restored", "Parcel Received Date", "Remark", "Return Reason",
    "Return Reason Description", _RETURN_STATUS, "Product Name", _RETURN_ITEM, "SKU", "Parent SKU", "Variant SKU",
    _RETURN_UNITS, "Restored Quantity",
)
COINS_COLUMNS = (_SHOPEE_ORDER, "Platform Coins (SGD)")  # of the file a person fills in; SiteGiant's order page has them

GIVEN_BACK, STANDS, UNDECIDED = "given back", "the sale stands", "undecided"
CLOSED = "closed"  # no proof that the sale stands: Shopee took money back for one, and only its own files show that
# Each platform has its own words. A word is only known for the platform where its orders were looked at.
RETURN_STATUSES = {
    (SHOPEE, "ACCEPTED"): GIVEN_BACK,
    (SHOPEE, "PROCESSING"): UNDECIDED,
    (SHOPEE, "CANCELLED"): STANDS,
    (SHOPEE, "CLOSED"): CLOSED,
    (LAZADA, "REFUND_SUCCESS"): GIVEN_BACK,
    (LAZADA, "REFUND_PENDING"): GIVEN_BACK,
    (LAZADA, "REQUEST_INITIATE"): UNDECIDED,  # the buyer has only just asked
    (LAZADA, "BUYER_RETURN_ITEM"): UNDECIDED,  # the buyer is sending it back; the refund comes later
    (LAZADA, "SELLER_AGREE_RETURN"): UNDECIDED,
    (LAZADA, "REQUEST_CANCEL"): STANDS,
    (LAZADA, "REFUND_REJECT"): STANDS,  # this return only: the buyer can ask again
}


# ---------------------------------------------------------------------------------------------
# The exports


class SiteGiantFiles(SalesSource):
    """The two payment reports and the return list, as a person exports them from SiteGiant."""

    def __init__(self, payment_paths, return_paths, coins=None):
        """`coins`: {Shopee order number: the coins the buyer used, in cents}, for the orders where they are known."""
        self._payment_paths, self._return_paths, self._coins = payment_paths, return_paths, coins or {}

    def read(self):
        returns, newest = self._read_returns()
        orders, repeated = {}, set()
        for path in self._payment_paths:
            in_file = set()
            for name, workbook, rows in ms.export_tables(path):
                exported = ms.export_day(workbook, name)
                for order in self._read_payments(name, rows, returns):
                    key = (order.platform, order.number)
                    twice = key in in_file
                    if twice:
                        repeated.add(key)
                    in_file.add(key)
                    if orders.setdefault(key, order) != order:
                        if twice:
                            raise ms.StatementError(f"{name}: order ..{order.number[-4:]} is there twice with different amounts; find out which is right")
                        raise ms.StatementError(f"{name}: an order is in two files with different amounts; keep only the newest export")
                    orders[key] = replace(order, exported=max(exported, orders[key].exported or exported), closed_units=_closed_units(returns, key))
        accepted = {key: len({number for number, *_ in lines}) for key, lines in returns[GIVEN_BACK].items()}
        entries = [order.last_entry for order in orders.values() if order.last_entry]
        return SalesData(orders, newest, frozenset(repeated), accepted, max(entries, default=None),
                         frozenset(returns[CLOSED].keys() - returns[UNDECIDED].keys()))

    def _read_payments(self, name, rows, returns):
        header = None
        for n, cells in enumerate(rows, 1):
            if header is None:
                header = _header(cells, name)
                if _SHOPEE_ORDER in header:
                    _check_columns(header, SHOPEE_COLUMNS, (), name)
                    build = partial(_shopee_order, coins=self._coins)
                elif _LAZADA_ORDER in header:
                    _check_columns(header, (*LAZADA_TEXT_COLUMNS, ms.ITEM_SOLD), ms.LAZADA_FEES, name)
                    build = _lazada_order
                else:
                    raise ms.StatementError(f"{name}: not a SiteGiant payment report")
            elif any(text.strip() for text in cells.values()):
                yield build(_Row(cells, header, f"{name} row {n}"), returns)
        if header is None:
            raise ms.StatementError(f"{name}: the file is empty")

    def _read_returns(self):
        """Returned units per answer and order, and the day of each platform's newest return. A return in two files counts once."""
        refunds = {}  # (platform, order, return number) -> what the buyer got back for all of it, repeated on each of its rows
        lines = {}  # (platform, order, return number, item, how often seen in this file) -> (answer, units, day, refund)
        for path in self._return_paths:
            for name, _, rows in ms.export_tables(path):
                header, seen = None, Counter()
                for n, cells in enumerate(rows, 1):
                    if header is None:
                        header = _header(cells, name)
                        _check_columns(header, RETURN_COLUMNS, (), name)
                    elif any(text.strip() for text in cells.values()):
                        row = _Row(cells, header, f"{name} row {n}")
                        key = (row.channel(), row.number(_RETURN_ORDER), row.needed("Return SN"), row.needed(_RETURN_ITEM))
                        seen[key] += 1
                        answer = row.answer()
                        refund = row.refund() if (key[0], answer) == (SHOPEE, GIVEN_BACK) else 0
                        line = (answer, row.units(), row.day(_RETURN_DAY), refund)
                        if lines.setdefault((*key, seen[key]), line) != line:
                            raise ms.StatementError(f"{row.where}: a return is in two files with a different status or refund; keep only the newest list")
                        if (key[0], answer) == (SHOPEE, GIVEN_BACK) and refunds.setdefault(key[:3], refund) != refund:
                            raise ms.StatementError(f"{row.where}: a return has two different refunds; find out which is right")
                if header is None:
                    raise ms.StatementError(f"{name}: the file is empty")
        returns = {GIVEN_BACK: {}, STANDS: {}, UNDECIDED: {}, CLOSED: {}}  # one rejected return says nothing about the next one
        newest = {}
        for (platform, number, return_number, item, _), (answer, units, day, refund) in lines.items():
            returns[answer].setdefault((platform, number), []).append((return_number, item, units, refund, day))
            newest[platform] = max(day, newest.get(platform, day))
        return returns, newest


def read_coins(path):
    """{Shopee order number: cents} from the small file a person fills in. An order that is not in it is not known, never 0."""
    name, coins = Path(path).name, {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
    except (OSError, UnicodeDecodeError, csv.Error):
        raise ms.StatementError(f"{name}: not a readable CSV file") from None
    if not rows or [cell.strip() for cell in rows[0]] != list(COINS_COLUMNS):
        raise ms.StatementError(f"{name}: the first line must be {','.join(COINS_COLUMNS)}")
    for n, row in enumerate(rows[1:], 2):
        cells, where = [cell.strip() for cell in row], f"{name} row {n}"
        if not any(cells):
            continue
        if len(cells) != len(COINS_COLUMNS):
            raise ms.StatementError(f"{where}: not an order number and an amount")
        number, cents = cells[0], ms.to_cents(cells[1], where)
        if not number:
            raise ms.StatementError(f"{where}: no order number")
        if cents < 0:
            raise ms.StatementError(f"{where}: write the coins without a minus")
        if coins.setdefault(number, cents) != cents:
            raise ms.StatementError(f"{where}: order ..{number[-4:]} is there twice with different coins")
    return coins


class _Row:
    """One row of an export, read by column name."""

    def __init__(self, cells, header, where):
        self._cells, self._header, self.where = cells, header, where

    def has(self, column):
        return column in self._header

    def text(self, column):
        return self._cells.get(self._header[column], "").strip()

    def needed(self, column):
        text = self.text(column)
        if not text:
            raise ms.StatementError(f"{self.where}: {column} is empty")
        return text

    def number(self, column):
        """An order number; SiteGiant writes Lazada's with a # in front."""
        return self.needed(column).lstrip("#")

    def day(self, column):
        return ms.to_day(self.needed(column), f"{self.where}, {column}")

    def cents(self, column):
        return ms.to_cents(self.text(column), f"{self.where}, {column}")

    def refund(self):
        """What the buyer got back, written as SGD 1,075.00."""
        text = self.text(_RETURN_REFUND)
        if not re.fullmatch(r"SGD (\d+|\d{1,3}(,\d{3})+)\.\d\d", text):
            raise ms.StatementError(f"{self.where}: {_RETURN_REFUND} {text!r} is not an amount in SGD")
        return ms.to_cents(text[4:].replace(",", ""), f"{self.where}, {_RETURN_REFUND}")

    def newest_day(self, column):
        """The newest of several days in one cell, or None when it is empty."""
        days = [text.strip() for text in self.text(column).split(",") if text.strip()]
        return max((ms.to_day(day, f"{self.where}, {column}") for day in days), default=None)

    def channel(self):
        text = self.text(_CHANNEL)
        for platform in (SHOPEE, LAZADA):
            if text.startswith(platform):
                return platform
        raise ms.StatementError(f"{self.where}: unknown channel {text!r}")

    def answer(self):
        platform, status = self.channel(), self.text(_RETURN_STATUS)
        if (platform, status) not in RETURN_STATUSES:
            raise ms.StatementError(f"{self.where}: unknown return status {status!r} on {platform}; find out if the sale is given back")
        return RETURN_STATUSES[(platform, status)]

    def units(self):
        text = self.text(_RETURN_UNITS)
        if not text.isdecimal() or not int(text):
            raise ms.StatementError(f"{self.where}: {_RETURN_UNITS} {text!r} is not a number of units")
        return int(text)


def _header(cells, name):
    header = {}
    for i, text in cells.items():
        if header.setdefault(text.strip(), i) != i:
            raise ms.StatementError(f"{name}: the column {text.strip()!r} is there twice")
    return header


def _check_columns(header, needed, allowed, name):
    missing = [c for c in needed if c not in header]
    unknown = [c for c in header if c not in needed and c not in allowed]
    if unknown:
        raise ms.StatementError(f"{name}: unknown columns {unknown}; find out what they hold before the next run")
    if missing:
        raise ms.StatementError(f"{name}: missing columns {missing}")


def _units(returns, key):
    """The returned units of one order, by return where the money went back, and in how many returns."""
    given_back, undecided, numbers, refunds = {}, Counter(), set(), {}
    for number, item, n, refund, _ in returns[GIVEN_BACK].get(key, ()):
        given_back.setdefault(number, Counter())[item] += n
        refunds[number] = refund
    for number, item, n, *_ in returns[UNDECIDED].get(key, ()):
        undecided[item] += n
        numbers.add(number)
    listed = [line for lines in returns.values() for line in lines.get(key, ())]
    return {"given_back": tuple(given_back.values()), "back_lines": tuple((item, n, day) for _, item, n, _, day in returns[GIVEN_BACK].get(key, ())),
            "return_day": min((day for *_, day in listed), default=None), "undecided": undecided, "returns": len(numbers | set(given_back)),
            "refused": key in returns[STANDS] or key in returns[CLOSED], "closed": len({number for number, *_ in returns[CLOSED].get(key, ())}),
            "listed": bool(listed), "buyer_refund": sum(refunds.values())}


def _closed_units(returns, key):
    closed = {}
    for number, item, n, *_ in returns[CLOSED].get(key, ()):
        closed.setdefault(number, Counter())[item] += n
    return tuple(closed.values())


def _shopee_order(row, returns, coins):
    """Shopee's report has no net sale column. The payout has everything in it, so take the rest out again."""
    sums = Counter()
    for column, kind in SHOPEE_COLUMNS.items():
        if kind == _INFO:
            continue
        cents = row.cents(column)
        if cents and (kind == _NEVER or kind not in _ANY_SIGN and (cents < 0) != (kind in _MINUS)):
            raise ms.StatementError(f"{row.where}: {column} holds {cents / 100:.2f}, which was never seen there; find out what it means first")
        sums[kind] += cents
    fees, affiliate, other = sums[_FEE], sums[_AFFILIATE], -sums[_ADJUSTMENT]
    shipping = sums[_RETURN_SHIPPING] - sums[_SHIPPING_IN] - sums[_SHIPPING_OUT]
    net, unpaid = sums[_PAYOUT] + fees + affiliate + shipping + other, row.cents(_BUYER_SHIPPING)
    if net == -unpaid:  # no sale is left, and the buyer's shipping is shown although it was never in the payout
        net, shipping = 0, shipping + unpaid
    else:
        unpaid = 0
    number = row.number(_SHOPEE_ORDER)
    return SiteGiantOrder(
        SHOPEE, number, row.day(_DAY), row.needed(_SHOPEE_STATUS), net, -sums[_REFUND], sums[_REBATE], fees, affiliate, shipping, other,
        unknown_charge=0 if sums[_ADJUSTMENT] == HANDLING_FEE else other, voucher=sums[_VOUCHER], unpaid_shipping=unpaid,
        **{name: row.cents(column) for name, column in SHOPEE_FEES.items()}, return_shipping=sums[_RETURN_SHIPPING],
        platform_voucher=sums[_PLATFORM_VOUCHER], coins=coins.get(number), typed_coins=coins.get(number), **_units(returns, (SHOPEE, number)))


def _lazada_order(row, returns):
    """Lazada's report has one signed column per fee name, the same names as on its statement."""
    amounts = {fee: row.cents(fee) for fee in ms.LAZADA_FEES if row.has(fee)}
    total = lambda pick: sum(cents for fee, cents in amounts.items() if pick(fee))  # noqa: E731
    back = total(lambda fee: fee in LAZADA_SALE_BACK)
    rebate = total(lambda fee: ms.LAZADA_FEES[fee] == ms.REBATE)
    net = total(lambda fee: fee in LAZADA_SALE) + back + rebate
    affiliate = -total(lambda fee: ms.LAZADA_FEES[fee] == ms.AFFILIATE)
    shipping = -total(lambda fee: "Shipping" in fee or ms.LAZADA_FEES[fee] == ms.RETURN_SHIPPING)
    other = -total(lambda fee: ms.LAZADA_FEES[fee] in (ms.CORRECTION, ms.OTHER, ms.BOOST))
    number, status = row.number(_LAZADA_ORDER), row.needed(_LAZADA_STATUS)
    sold, sold_back = amounts.get(ms.ITEM_SOLD, 0), amounts.get(ms.ITEM_RETURNED, 0)
    part = Fraction(-sold_back, sold) if sold else Fraction(0)  # of the goods that was refunded
    left = {taken: max(Fraction(0), part * amounts.get(paid, 0) + amounts.get(taken, 0)) for paid, taken in LAZADA_SHARE.items()}
    return SiteGiantOrder(
        LAZADA, number, row.day(_DAY), status, net, -back, rebate,
        net - affiliate - shipping - other - sum(amounts.values()), affiliate, shipping, other,
        **{name: -total(lambda fee, both=both: fee in both) for name, both in LAZADA_NAMED_FEES.items()},
        return_shipping=-total(lambda fee: ms.LAZADA_FEES[fee] == ms.RETURN_SHIPPING), list_price=sold,
        items_back=-sold_back, discounts=sold - total(lambda fee: fee in LAZADA_SALE), share_left=sum(left.values()), rebate_left=left[ms.REBATE_REVERSAL], **_units(returns, (LAZADA, number)),
        last_entry=row.newest_day(_ENTRY_DAYS), returned_whole=status.casefold() == "returned" or bool(sold) and sold == -sold_back,
        return_started=not sold_back and any(cents for fee, cents in amounts.items() if fee.startswith(("Reversal", "Reverse -"))))
