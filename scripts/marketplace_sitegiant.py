"""Read what SiteGiant knows about each Shopee and Lazada order: net sale, refund, fees and returned items.

`SalesSource` is the only thing the rules in marketplace_sales.py know about. `SiteGiantFiles` is the one
source today: the exports a person downloads. Another source, such as an API, only has to return the same
`SalesData`; no rule changes. This module reads local files and nothing else (standard library, no network).

Files it reads, as downloaded (a workbook, or the zip SiteGiant puts it in):

- Shopee Payment Reconciliation V2, General Report: one row per order.
- Lazada Payment Reconciliation V2, Detail Report: one row per order, one column per Lazada fee name.
- Marketplace Order Return Management: one row per returned item. It is needed because the Shopee report
  does not show a refund that was taken back after the payout.

A return has one of three answers: the sale is given back, the sale stands, or it is undecided. An undecided
return is passed on as such, so that nobody guesses.

Net sale is product price less seller discounts and refunds, plus what the platform pays towards a discount.
Fees, affiliate commission and shipping are not in it. All amounts here are cents with GST included.

A column, return status or channel this module does not know stops the read, and so does an amount with an
unexpected sign or in a column that never held money: a person must find out what it is first.
"""

from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction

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
    unknown_charge: int = 0  # the part of `other` that nobody has explained yet: it may be a refund
    items_back: int = 0  # Lazada only: the price of the refunded items before discounts, so it tells which items
    voucher: int = None  # the seller voucher the report still counts; None when the report does not say
    unpaid_shipping: int = 0  # asked from the buyer and never paid out, because no sale is left
    discounts: int = 0  # Lazada only: what all discounts took off the sale before any refund, less Lazada's own part
    share_left: Fraction = Fraction(0)  # Lazada only: what it paid towards the refunded items and has not taken back yet
    rebate_left: Fraction = Fraction(0)  # the part of share_left that is LazCoins rebate, which AutoCount does not book
    given_back: tuple = ()  # units by item of each return that was given back, one Counter for each
    undecided: Counter = field(default_factory=Counter)  # units of returns that can still go either way
    returns: int = 0  # how many returns those two are
    refused: bool = False  # the list also has a return that was closed, cancelled or rejected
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
_MINUS = (_REFUND, _SHIPPING_OUT)  # these are shown as minus amounts
_ANY_SIGN = (_ADJUSTMENT, _PAYOUT)

_SHOPEE_ORDER, _LAZADA_ORDER, _DAY, _SHOPEE_STATUS, _LAZADA_STATUS = (
    "Shopee Order No", "Lazada Order No", "Order Date", "SiteGiant Order Status", "Sitegiant Order Status")
_BUYER_SHIPPING = "Customer Paid Shipping (SGD)"
HANDLING_FEE = -447  # Shopee's fee for checking a returned parcel: the only adjustment anyone has explained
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
    "Shopee Voucher (SGD)": _INFO, "Voucher From Seller (SGD)": _VOUCHER, "Seller Voucher Code": _INFO,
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
    "Total Order Weight (KG)", "Transaction Date",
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
# What Lazada pays towards a sale, and what takes it back. It takes this back later than the item price.
LAZADA_SHARE = {
    "Seller Virtual Credit - Co-fund Voucher": "Reverse - Seller Virtual Credit - Co-fund Voucher",
    "Seller Virtual Credit - Co-fund Price Cut": "Reverse - Seller Virtual Credit - Co-fund Price Cut",
    "Seller Virtual Credit-LazCoins Discount Rebate": ms.REBATE_REVERSAL,
}

_CHANNEL, _RETURN_ORDER, _RETURN_STATUS, _RETURN_ITEM, _RETURN_UNITS, _RETURN_DAY = (
    "Channel", "COID", "Return Order Status", "iSKU", "Returned Quantity", "Create Time")
RETURN_COLUMNS = (
    "No.", "Return SN", "Order ID", _RETURN_ORDER, _CHANNEL, "Return Tracking No", "Total Refund Amount", _DAY, _RETURN_DAY,
    "Due Time", "Received", "Draft", "Restored", "Date Restored", "Parcel Received Date", "Remark", "Return Reason",
    "Return Reason Description", _RETURN_STATUS, "Product Name", _RETURN_ITEM, "SKU", "Parent SKU", "Variant SKU",
    _RETURN_UNITS, "Restored Quantity",
)
GIVEN_BACK, STANDS, UNDECIDED = "given back", "the sale stands", "undecided"
# Each platform has its own words. A word is only known for the platform where its orders were looked at.
RETURN_STATUSES = {
    (SHOPEE, "ACCEPTED"): GIVEN_BACK,
    (SHOPEE, "PROCESSING"): UNDECIDED,
    (SHOPEE, "CANCELLED"): STANDS,
    (SHOPEE, "CLOSED"): STANDS,
    (LAZADA, "REFUND_SUCCESS"): GIVEN_BACK,
    (LAZADA, "REFUND_PENDING"): GIVEN_BACK,
    (LAZADA, "BUYER_RETURN_ITEM"): UNDECIDED,  # the buyer is sending it back; the refund comes later
    (LAZADA, "SELLER_AGREE_RETURN"): UNDECIDED,
    (LAZADA, "REQUEST_CANCEL"): STANDS,
    (LAZADA, "REFUND_REJECT"): STANDS,  # this return only: the buyer can ask again
}


# ---------------------------------------------------------------------------------------------
# The exports


class SiteGiantFiles(SalesSource):
    """The two payment reports and the return list, as a person exports them from SiteGiant."""

    def __init__(self, payment_paths, return_paths):
        self._payment_paths, self._return_paths = payment_paths, return_paths

    def read(self):
        returns, newest = self._read_returns()
        orders, repeated = {}, set()
        for path in self._payment_paths:
            in_file = set()
            for name, rows in ms.export_tables(path):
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
        accepted = {key: len({number for number, _, _ in lines}) for key, lines in returns[GIVEN_BACK].items()}
        return SalesData(orders, newest, frozenset(repeated), accepted)

    @staticmethod
    def _read_payments(name, rows, returns):
        header = None
        for n, cells in enumerate(rows, 1):
            if header is None:
                header = _header(cells, name)
                if _SHOPEE_ORDER in header:
                    _check_columns(header, SHOPEE_COLUMNS, (), name)
                    build = _shopee_order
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
        lines = {}  # (platform, order, return number, item, how often seen in this file) -> (answer, units, day)
        for path in self._return_paths:
            for name, rows in ms.export_tables(path):
                header, seen = None, Counter()
                for n, cells in enumerate(rows, 1):
                    if header is None:
                        header = _header(cells, name)
                        _check_columns(header, RETURN_COLUMNS, (), name)
                    elif any(text.strip() for text in cells.values()):
                        row = _Row(cells, header, f"{name} row {n}")
                        key = (row.channel(), row.number(_RETURN_ORDER), row.needed("Return SN"), row.needed(_RETURN_ITEM))
                        seen[key] += 1
                        line = (row.answer(), row.units(), row.day(_RETURN_DAY))
                        if lines.setdefault((*key, seen[key]), line) != line:
                            raise ms.StatementError(f"{row.where}: a return is in two files with a different status; keep only the newest list")
                if header is None:
                    raise ms.StatementError(f"{name}: the file is empty")
        returns = {GIVEN_BACK: {}, STANDS: {}, UNDECIDED: {}}  # one rejected return says nothing about the next one
        newest = {}
        for (platform, number, return_number, item, _), (answer, units, day) in lines.items():
            returns[answer].setdefault((platform, number), []).append((return_number, item, units))
            newest[platform] = max(day, newest.get(platform, day))
        return returns, newest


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
    given_back, undecided, numbers = {}, Counter(), set()
    for number, item, n in returns[GIVEN_BACK].get(key, ()):
        given_back.setdefault(number, Counter())[item] += n
    for number, item, n in returns[UNDECIDED].get(key, ()):
        undecided[item] += n
        numbers.add(number)
    return {"given_back": tuple(given_back.values()), "undecided": undecided, "returns": len(numbers | set(given_back)),
            "refused": key in returns[STANDS]}


def _shopee_order(row, returns):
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
        **_units(returns, (SHOPEE, number)))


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
        items_back=-sold_back, discounts=sold - total(lambda fee: fee in LAZADA_SALE), share_left=sum(left.values()), rebate_left=left[ms.REBATE_REVERSAL], **_units(returns, (LAZADA, number)),
        returned_whole=status.casefold() == "returned" or bool(sold) and sold == -sold_back,
        return_started=not sold_back and any(cents for fee, cents in amounts.items() if fee.startswith(("Reversal", "Reverse -"))))
