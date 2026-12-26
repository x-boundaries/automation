"""From finance's two SiteGiant exports to our net sales, one month and channel at a time (#520 row 96).

Finance looks at SiteGiant's monthly order export and at the marketplace return list. Their totals are not our net sales,
for known reasons. This module names every reason with its amount and its orders, for the key `finance_exports` of
marketplace_net_sales.json. See "From finance's two exports to our net sales" in docs/marketplace_returns.md.

- Every order starts at its total in the order export and ends at the net sale that counts. What no rule explains is a
  part of its own, NOT_EXPLAINED. Nothing is made to fit.
- Without the order export the payment report gives the order totals. For Shopee they are the same. Lazada's report has
  neither cancelled orders nor cancelled items, so those are not known then: None with the reason, never 0.
- The steps must add up to the month's net sales and to both files, else the month is refused (ReportError). The rest of
  the file does not depend on it.
- **Only the slim copy of the order export is read** (`read_order_exports`): SiteGiant's own has buyers' names, phones and
  addresses. A column that is not in SLIM_COLUMNS refuses the file, and no message shows what is in a cell.

All amounts are cents with GST, unless a step says otherwise. Standard library, no network.
"""

import csv
import re
from collections import Counter
from dataclasses import astuple, dataclass, replace
from datetime import date
from pathlib import Path

import marketplace_statements as ms
from marketplace_sitegiant import (
    BUYER_SHIPPING, FROM_AUTOCOUNT, HALF_SHOWN, IN_SHOPEES_FILES, LAZADA, LAZADA_CO_FUND, LAZADA_REBATE, ON_LIST, REBATES, REFUNDED, SALE, SHOPEE,
    SHOPEE_ORDER_TOTAL, SHOPEE_VOUCHER, ReportError, counts_as)

# What the slim copy may have. The tool uses the first group only; the others are allowed because they hold no person.
_NUMBER, _SHOP, _STATUS, _DAY, _TOTAL, _ITEM_STATUS, _ITEM_TOTAL, _CURRENCY = USED_COLUMNS = (
    "marketplace_order_id", "marketplace", "order_status", "order_creation_date", "total", "product_status", "product_total", "currency")
SLIM_COLUMNS = frozenset((
    *USED_COLUMNS, "order_id", "payment_status", "payment_date", "product_sku", "isku", "product_price", "product_quantity", "shipping_fee",
    "coupon_amount", "bundle_amount", "discount_amount", "voucher_amount", "shipping_voucher_amount", "tax_total", "product_include_tax",
    "other_adjustment_total", "affiliate_commission_amount"))
# The shape of a real order number, so that a buyer's phone number is none: with its country and "00" it can have 14 digits.
# Shopee's is the day of the order (YYMMDD) and 8 characters more, Lazada's has 15 digits.
ORDER_NUMBERS = {SHOPEE: r"\d{6}[0-9A-Z]{8}", LAZADA: r"[1-9]\d{14}"}
# A status goes into the file for the Hub, so only words that are known to be one.
KNOWN_STATUSES = {text.casefold(): text for text in ("Completed", "Cancelled", "Shipped", "Returned", "Pending Process", "Lost or Damaged", "Unpaid")}
OTHER_STATUS = "another status"

ORDERS, NET_SALE = "orders", "net_sale"
RETURNS, ONLY_ON_LIST, CANCELLED, LOST, BUYERS_SHIPPING, CANCELLED_ITEMS, PLATFORM_VOUCHER, REBATE, CO_FUND = (
    "returns", "only_on_list", "cancelled", "lost", "shipping", "cancelled_items", "platform_voucher", "rebate", "co_fund")
MORE_TAKEN, LESS_TAKEN, TAKEN_IN_PART, REPORT_REFUND, SHOPEE_TOOK, NEVER_LOADED, NO_AMOUNTS, NOT_IN_REPORT, NOT_IN_EXPORT, NOT_EXPLAINED = (
    "more_taken", "less_taken", "in_part", "report_refund", "shopee_took", "never_loaded", "no_amounts", "not_in_report", "not_in_export", "not_explained")
SAYS = {  # in the order of the steps
    RETURNS: "Given back on SiteGiant's return list, each return once",
    ONLY_ON_LIST: "On the return list, but the order is in neither the order total nor the payment report",
    CANCELLED: "Cancelled orders",
    LOST: "Lost or damaged parcels: no sale",
    BUYERS_SHIPPING: "Shipping that the buyer paid: not a sale of goods",
    CANCELLED_ITEMS: "Items that were cancelled inside an order",
    PLATFORM_VOUCHER: "Vouchers that Shopee paid for: the order total leaves them out, and we are paid for them",
    REBATE: "Rebates: Shopee's own, or Lazada's for LazCoins",
    CO_FUND: "The part of a discount that Lazada pays us",
    MORE_TAKEN: "More taken back from us than the return list shows. Mostly what the platform's voucher or coins had paid. The files do not prove that for every order",
    LESS_TAKEN: "Given back on the return list, but not or not all taken back from us so far",
    TAKEN_IN_PART: "Some items of a return were given back. The return list shows only the refund of the whole return, so this is what was taken back from us",
    REPORT_REFUND: "Taken back in the payment report, and not given back on the return list",
    SHOPEE_TOOK: "Taken back by Shopee, not shown in SiteGiant",
    NEVER_LOADED: "SiteGiant never got the amounts of the order: AutoCount's net sale is used",
    NO_AMOUNTS: "The payment report has no amounts for the order yet, so it counts as 0 until then",
    NOT_IN_REPORT: "In the order export, and not in the payment report",
    NOT_IN_EXPORT: "In the payment report, and not in the order export",
    NOT_EXPLAINED: "Not explained",
}
_STARTS_FROM = {True: ("order export", "Total of SiteGiant's order export"), False: ("payment report", "Total of the orders in SiteGiant's payment report")}
_ONLY_EXPORT_KNOWS = {
    CANCELLED: "Lazada's payment report leaves cancelled orders out; only the order export has them",
    CANCELLED_ITEMS: "Lazada's payment report leaves cancelled items out; only the order export has them"}
_NONE_CANCELLED = "The order export has no cancelled order of this channel, so it may have been exported without them"
_NOT_TAKEN_YET = "Of {} a return was given back in part and not taken back from us yet. The return list does not say how much that is"
# Our own rules value a refund that the payment report does not have, or not all of. These steps say so.
_OUR_VALUE = "For {} of these orders the payment report does not have all of the refund yet, and the amount is our own value until it does"
_CAN_BE_OUR_VALUE = MORE_TAKEN, LESS_TAKEN, TAKEN_IN_PART
GIVEN_BACK, IN_PART, NOT_GIVEN_BACK = RETURN_KINDS = ("given_back", "in_part", "not_given_back")  # of the return list
_ENDED = {"cancelled": CANCELLED, "lost or damaged": LOST}
ROUNDING = 3  # cents: AutoCount rounds each line without GST
ORDER_COLUMNS = ("number", "day", "status", "total", "net_sale", "parts")
OLDER_TOOL = "an older version of the tool read this month last; read it again to have them"


@dataclass(frozen=True)
class ExportedOrder:
    """One order of the order export."""

    day: str
    status: str
    total: int
    cancelled_items: int  # the price of its cancelled items before any discount, so what they took off the total is at most this


@dataclass(frozen=True)
class ListedReturn:
    """One return on the return list. The list has one row for each item, and on every one the refund that was asked for all of them."""

    day: str  # of the order, as the list has it; empty when it has none
    rows_back: int  # how many of its rows were given back
    amounts: tuple  # what each row shows, None when that is not an amount

    @property
    def kind(self):
        return IN_PART if 0 < self.rows_back < len(self.amounts) else GIVEN_BACK if self.rows_back else NOT_GIVEN_BACK

    @property
    def refund(self):
        """What the buyer got back. None when the rows do not say so clearly."""
        return self.amounts[0] if len(set(self.amounts)) == 1 else None


# ---------------------------------------------------------------------------------------------
# The slim copy of the order export


def read_order_exports(paths):
    """{(platform, order number): ExportedOrder} of one or more slim copies. Other shops are left out."""
    orders = {}
    for path in paths:
        for key, order in _read_slim(Path(path)).items():
            if orders.setdefault(key, order) != order:
                raise _two_different(Path(path).name, key[1])
    return orders


def _two_different(name, number):
    return ms.StatementError(f"{name}: order ..{number[-4:]} is there with two different days, statuses or totals; keep only the newest export")


def _read_slim(path):
    name = path.name
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle, strict=True))
    except (OSError, UnicodeDecodeError, csv.Error):
        raise ms.StatementError(f"{name}: not a CSV file. Give the slim copy of the order export, never SiteGiant's own file") from None
    header = [cell.strip() for cell in rows[0]] if rows else []
    other, missing = len(set(header) - SLIM_COLUMNS), [column for column in USED_COLUMNS if column not in header]
    if other:  # not named: without its first line the file would show a buyer here
        raise ms.StatementError(f"{name}: {other} column{' that is' if other == 1 else 's that are'} not on the list of the slim copy, so the file is not read. "
                                "It can hold customers' details: take out every other column first")
    if missing:
        raise ms.StatementError(f"{name}: a column is missing: {', '.join(missing)}")
    if len(set(header)) != len(header):
        raise ms.StatementError(f"{name}: a column is there twice")
    at = {column: header.index(column) for column in USED_COLUMNS}
    orders, cancelled = {}, Counter()
    for n, cells in enumerate(rows[1:], 2):
        if not any(cell.strip() for cell in cells):
            continue
        if len(cells) != len(header):
            raise ms.StatementError(f"{name} row {n}: {len(cells)} cells for {len(header)} columns")
        row = _SlimRow({column: cells[i].strip() for column, i in at.items()}, f"{name} row {n}")
        platform = row.platform()
        if platform is None:
            continue
        key, facts = (platform, row.number(platform)), ExportedOrder(row.day(), row.status(), row.cents(_TOTAL), 0)
        if orders.setdefault(key, facts) != facts:  # the export repeats them on each item of the order
            raise _two_different(name, key[1])
        if row.item_is_cancelled():
            cancelled[key] += row.cents(_ITEM_TOTAL)
    if not orders:
        raise ms.StatementError(f"{name}: no orders of Shopee or Lazada")
    return {key: replace(order, cancelled_items=cancelled[key]) for key, order in orders.items()}


class _SlimRow:
    """The used cells of one row. A cell that is not what its column says stops the read, and is not shown: it can be from another column."""

    def __init__(self, cells, where):
        self._cells, self._where = cells, where

    def _wrong(self, column, what):
        return ms.StatementError(f"{self._where}: {column} is not {what}")

    def platform(self):
        """The channel in the shop's name, wherever it stands there. None for another shop."""
        if not self._cells[_SHOP]:
            raise self._wrong(_SHOP, "filled in")
        named = [platform for platform in (SHOPEE, LAZADA) if platform.casefold() in self._cells[_SHOP].casefold()]
        if len(named) > 1:
            raise self._wrong(_SHOP, "a shop of one channel")
        return named[0] if named else None

    def number(self, platform):
        text = self._cells[_NUMBER].lstrip("'#")
        if not re.fullmatch(ORDER_NUMBERS[platform], text, re.ASCII) or platform == SHOPEE and text[:6] != self.day()[2:].replace("-", ""):
            raise self._wrong(_NUMBER, f"an order number of {platform}")
        return text

    def day(self):
        try:
            return str(date.fromisoformat(self._cells[_DAY][:10]))
        except ValueError:
            raise self._wrong(_DAY, "a day") from None

    def status(self):
        return KNOWN_STATUSES.get(self._cells[_STATUS].casefold(), OTHER_STATUS)

    def cents(self, column):
        if self._cells[_CURRENCY] != "SGD":
            raise self._wrong(_CURRENCY, "SGD")
        if not re.fullmatch(r"\d+(\.\d{1,2})?", self._cells[column]):
            raise self._wrong(column, "an amount of 0 or more")
        return ms.to_cents(self._cells[column], self._where)

    def item_is_cancelled(self):
        self.cents(_ITEM_TOTAL)
        return self._cells[_ITEM_STATUS].casefold() == "cancelled"


# ---------------------------------------------------------------------------------------------
# What is kept of the two files


@dataclass(frozen=True)
class FinanceFiles:
    """Finance's two files for one month and channel. Kept in reported.json, for the runs that do not get them again."""

    returns: dict  # order number -> its returns on the list, as a tuple of ListedReturn
    goods_back: dict  # order number -> what the goods given back were sold for, by AutoCount's invoice. Cents with GST
    orders: dict = None  # order number -> ExportedOrder. None when nobody gave the order export

    def gap(self, first, last, quiet_days):
        """The first stretch of days without an order in the export, as text. Empty when it has the whole month."""
        days = tuple((day, day) for day in sorted({date.fromisoformat(order.day) for order in self.orders.values()}))
        gaps = ms.Statement("", {}, last, covered=days, quiet_days=quiet_days).missing_days(first, last)
        return f"{gaps[0][0]} to {gaps[0][1]}" if gaps else ""

    def dump(self):
        return {"returns": {number: [[r.day, r.rows_back, list(r.amounts)] for r in returns] for number, returns in self.returns.items()},
                "goods_back": self.goods_back,
                "orders": None if self.orders is None else {number: list(astuple(order)) for number, order in self.orders.items()}}

    @classmethod
    def load(cls, raw):
        """Raise an error of the usual kinds when `raw` is not what dump() wrote."""
        if set(raw) != {"returns", "goods_back", "orders"} or any(type(cents) is not int for cents in raw["goods_back"].values()):
            raise ValueError

        def listed(cells):
            day, rows_back, amounts = cells
            if type(day) is not str or type(rows_back) is not int or not amounts or not 0 <= rows_back <= len(amounts) or any(cents is not None and type(cents) is not int for cents in amounts):
                raise ValueError
            return ListedReturn(day, rows_back, tuple(amounts))

        def order(cells):
            if tuple(map(type, cells)) != (str, str, int, int):
                raise ValueError
            date.fromisoformat(cells[0])
            return ExportedOrder(*cells)
        return cls({number: tuple(map(listed, returns)) for number, returns in raw["returns"].items()}, raw["goods_back"],
                   None if raw["orders"] is None else {number: order(cells) for number, cells in raw["orders"].items()})


# ---------------------------------------------------------------------------------------------
# One month


class FinanceMonth:
    """The way from finance's two files to our net sales, for one month and channel."""

    def __init__(self, platform, files, report, no_export):
        """`report`: the PaymentReport of the month. `no_export`: why the order export cannot be used, empty when it can."""
        self._platform, self._no_export = platform, no_export
        self._listed, self._goods_back = files.returns, files.goods_back
        self._exported = {} if no_export else files.orders
        self._report = {row.number: row for row in report.orders}

    def block(self, month, last_steps):
        """The month as the Hub reads it. `last_steps`: net sales with GST, GST and net sales, as the payment report of the month ends.

        Raises ReportError when it does not add up.
        """
        orders = [self._order(number) for number in sorted({*self._report, *self._exported, *self._listed}) if self._counts(number)]
        source, says = _STARTS_FROM[not self._no_export]
        counted = self._report if self._no_export else self._exported
        steps = [self._step(ORDERS, says, [o["total"] for o in orders if o["number"] in counted], is_total=True)]
        for name, text in SAYS.items():
            cents = [o["parts"][name] for o in orders if name in o["parts"]]
            our_value = sum(name in o["parts"] and self._is_our_value(o["number"]) for o in orders) if name in _CAN_BE_OUR_VALUE else 0
            if our_value:
                text = f"{text}. {_OUR_VALUE.format(our_value)}"
            unknown = self._unknown(name, orders)
            if cents or unknown:
                steps.append(self._step(name, text, cents, unknown))
        lists = {kind: self._list_total(kind) for kind in RETURN_KINDS}
        self._check(month, orders, steps, lists, last_steps)
        days = sorted(order.day for order in self._exported.values())
        return {
            "month": str(month), "platform": self._platform, "starts_from": source,
            "order_export": {"read": not self._no_export, "why": self._no_export, "cents": None if self._no_export else sum(o.total for o in self._exported.values()),
                             "orders": None if self._no_export else len(days), "first_day": days[0] if days else None, "last_day": days[-1] if days else None},
            "return_list": lists, "steps": [*steps, *({**step, "unknown": ""} for step in last_steps)],
            "orders": [[o[name] for name in ORDER_COLUMNS] for o in orders]}

    def _is_our_value(self, number):
        return self._report[number].why in (ON_LIST, HALF_SHOWN)

    def _unknown(self, name, orders):
        """Why a step can have more than the files show, empty when it cannot."""
        if name == TAKEN_IN_PART:
            waits = sum(o["part_to_come"] for o in orders)
            return _NOT_TAKEN_YET.format(f"{waits} order{'' if waits == 1 else 's'}") if waits else ""
        if self._no_export:
            return _ONLY_EXPORT_KNOWS.get(name, "") if self._platform == LAZADA else ""
        return _NONE_CANCELLED if name == CANCELLED and not any(_ENDED.get(o.status.casefold()) == CANCELLED for o in self._exported.values()) else ""

    @staticmethod
    def _step(name, says, cents, unknown="", is_total=False):
        """`unknown`: why there can be more. Then nothing found is not 0."""
        nothing = unknown and not cents
        return {"step": name, "says": says, "cents": None if nothing else sum(cents), "orders": None if nothing else len(cents), "total": is_total, "unknown": unknown}

    def _check(self, month, orders, steps, lists, last_steps):
        """Against the two files and the month's figure, each added up on its own."""
        wanted = next(step["cents"] for step in last_steps if step["step"] == NET_SALE)
        totals = [o.total for o in self._exported.values()] if not self._no_export else [self._report_total(row) for row in self._report.values()]
        back = sum(o["parts"].get(RETURNS, 0) for o in orders)
        if sum(step["cents"] or 0 for step in steps) != wanted or steps[0]["cents"] != sum(totals) or -back != lists[GIVEN_BACK]["each_once"]:
            raise ReportError(f"the steps from finance's two exports do not add up in {month} {self._platform}")

    def _counts(self, number):
        """A return that was not given back brings no order here that the other files do not have."""
        return number in self._report or number in self._exported or any(r.kind == GIVEN_BACK for r in self._listed[number])

    def _list_total(self, kind):
        """The returns of one kind: each once, and the column as anybody would add it up, which repeats a refund on every item."""
        returns = [r for listed in self._listed.values() for r in listed if r.kind == kind]
        amounts = [cents for r in returns for cents in r.amounts]
        clear = None not in amounts and all(r.refund is not None and r.day for r in returns)  # without its day it can be of another month
        return {"returns": len(returns), "rows": len(amounts), "each_once": sum(r.refund for r in returns) if clear else None, "column": sum(amounts) if clear else None}

    def _given_back(self, number):
        """What the buyer got back. A return that was given back in part does not say it."""
        refunds = [r.refund for r in self._listed.get(number, ()) if r.kind == GIVEN_BACK]
        if None in refunds:
            raise ReportError("the return list does not say clearly how much a return was: its rows have different refunds, or none")
        return sum(refunds)

    # --- one order

    def _order(self, number):
        row, exported, back = self._report.get(number), self._exported.get(number), self._given_back(number)
        total = exported.total if exported else self._report_total(row) if row and self._no_export else 0
        net, parts = row.net_sale if row else 0, _Parts(total)
        if row and not exported and not self._no_export:
            parts.add(NOT_IN_EXPORT, self._report_total(row))
        parts.add(RETURNS, -back)
        ended = next((_ENDED[o.status.casefold()] for o in (row, exported) if o and o.status.casefold() in _ENDED), None)
        day = row.day if row else exported.day if exported else self._listed[number][0].day
        if not day:
            raise ReportError("the return list has a return without the day of its order, and no other file has that order")
        if not row and not exported:
            parts.add(ONLY_ON_LIST, back)
        elif ended and not net and parts.left >= 0:
            parts.add(ended, -parts.left)  # nothing of it counts, whatever the files show of its amounts
        elif not row:
            parts.add(NOT_IN_REPORT, back - total)
        else:
            self._from_the_report(row, exported, back, parts)
        parts.add(NOT_EXPLAINED, net - parts.left)
        return {"number": number, "day": day, "status": row.status if row else exported.status if exported else "", "total": total, "net_sale": net, "parts": parts.found,
                "part_to_come": parts.part_to_come}

    def _from_the_report(self, row, exported, back, parts):
        """The reasons of an order that the payment report has. `goods` is what the order came to without shipping, before any return."""
        shipping = self._shipping(row)
        goods, sums = self._report_total(row) - shipping, self._sums(row)
        if exported:
            gap = exported.total - goods - shipping
            if 0 < gap <= exported.cancelled_items:
                parts.add(CANCELLED_ITEMS, -gap)
        parts.add(BUYERS_SHIPPING, -shipping)
        if row.why == FROM_AUTOCOUNT:
            parts.add(NEVER_LOADED, row.net_sale - goods)
        elif not row.sale and not sums[REFUNDED]:
            parts.add(NO_AMOUNTS, row.net_sale - parts.left)
        else:
            self._returned(row, back, self._shopee(row, back, goods, sums, parts) if self._platform == SHOPEE else self._lazada(row, sums, parts), -sums[REFUNDED], parts)

    @staticmethod
    def _shopee(row, back, goods, sums, parts):
        """What the report took back. It can show a refund before the seller's voucher, so its amount alone does not say it.

        A voucher that the order total leaves out hides a part of it. That shows when less than the buyer got would be left.
        """
        parts.add(REBATE, sums[REBATES])
        refund = -sums[REFUNDED]
        left_out = row.sale - sums[REBATES] + refund - goods
        if 0 < left_out <= row.amounts.get(SHOPEE_VOUCHER, 0) and (not refund or refund - left_out < back):
            parts.add(PLATFORM_VOUCHER, left_out)
            return refund
        return refund and refund - left_out

    @staticmethod
    def _lazada(row, sums, parts):
        rebate, co_fund = row.amounts.get(LAZADA_REBATE, 0), sum(row.amounts.get(column, 0) for column in LAZADA_CO_FUND)
        parts.add(REBATE, rebate)
        parts.add(CO_FUND, co_fund)
        return -sums[REFUNDED] - (sums[REBATES] - rebate)

    def _returned(self, row, back, taken, shown, parts):
        """`back`: what the buyer got. `taken`: what the payment report took from us for it, and `shown` the refund as it has it."""
        later = row.sale - row.net_sale  # what we take off that the report does not show
        taken += later
        in_part = any(r.kind == IN_PART for r in self._listed.get(row.number, ()))
        parts.part_to_come = in_part and taken <= back
        if taken < back:
            parts.add(LESS_TAKEN, max(0, back - max(taken, shown + later)))  # a refund that the report shows is not still to come
            return
        more = max(0, taken - back)
        by_shopee = min(more, later) if row.why == IN_SHOPEES_FILES else 0
        parts.add(SHOPEE_TOOK, -by_shopee)
        if not back and not in_part:
            parts.add(REPORT_REFUND, by_shopee - more)
            return
        # The platform's voucher or coins can make up the price of what came back, never more. The rest stays not explained.
        # A rebate goes back too, and AutoCount's invoice can be without it.
        rest, most = more - by_shopee, max(0, self._goods_back.get(row.number, 0) + max(0, parts.found.get(REBATE, 0)) - back)
        parts.add(TAKEN_IN_PART if in_part else MORE_TAKEN, -(rest if rest <= most + ROUNDING else most))

    def _shipping(self, row):
        return row.amounts.get(BUYER_SHIPPING if self._platform == SHOPEE else ms.CUSTOMER_SHIPPING, 0)

    def _report_total(self, row):
        """The order total from the payment report: Shopee's has a column for it, Lazada's has the parts."""
        if self._platform == SHOPEE:
            return row.amounts.get(SHOPEE_ORDER_TOTAL, 0)
        return self._sums(row)[SALE] - sum(row.amounts.get(column, 0) for column in LAZADA_CO_FUND) + self._shipping(row)

    def _sums(self, row):
        sums = Counter()
        for column, cents in row.amounts.items():
            sums[counts_as(self._platform, column)[0]] += cents
        return sums


class _Parts:
    """The reasons found for one order, and what is left of its total after them."""

    def __init__(self, total):
        self.left, self.found = total, {}
        self.part_to_come = False  # a return was given back in part, and nothing was taken back for it yet

    def add(self, name, cents):
        if cents:
            self.found[name] = self.found.get(name, 0) + cents
            self.left += cents
