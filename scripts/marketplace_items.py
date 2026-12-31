"""Margin per item on Shopee and Lazada: one order's money in SiteGiant, split over its items to the cent.

SiteGiant has one line per order, so its totals are always the ones that count. AutoCount says which items the order had,
at which price, and what they cost. This module is the rule only: it reads no file (marketplace_match.py does) and knows
nothing about months being Confirmed (marketplace_sales.py does). See "Margin per item" in docs/marketplace_returns.md.

- Discounts go by the item's price. A Shopee bundle goes to the items it covered, when one way of 0, 5, 10 or 15 percent
  per item gives its amount; else it goes by price and the order is marked `open`.
- A refund goes to the item on the return list. When nobody knows the item it goes by price, marked `item unknown`.
- Commission, payment and programme fees go by the item's net sale, because that is what the platforms charge on.
  Affiliate commission and the rest do too, shipping goes by piece: that is our own split.
- A refund that SiteGiant's payout does not show takes its part of the percentage fees with it. When SiteGiant has it as an
  adjustment, it comes out of the other charges, so that it counts once.
- A returned item's cost comes out only once the goods are seen back in stock: AutoCount has a credit note for it, or a
  Stock Receive of the same item came in at the right time. Each received unit is used once. While SiteGiant still has the
  sale, the cost stays too.

Money is whole cents with GST, as in SiteGiant; a fee is a plus amount. Cost is cents without GST, as in AutoCount.
"""

import itertools
from collections import Counter, defaultdict
from dataclasses import astuple, dataclass, field, fields
from datetime import date, timedelta
from fractions import Fraction

from marketplace_sitegiant import LAZADA, SHOPEE
from marketplace_statements import StatementError

PERCENT_FEES = ("commission", "payment", "programme")
FEES = (*PERCENT_FEES, "shipping", "other", "affiliate")
ORDER_COLUMNS = ("number", "day", "payout", "net_sale", "not_in_payout", "note", "split", "items")
LIST_FACTS = ("stock_receives_read_on", "stock_receives_warning")  # of the key; the weekly job tells them too
ITEM_COLUMNS = ("code", "units", "back", "back_in_stock", "price", "discounts", "returns", *FEES, "cost")
ONE, EXACT, OPEN, ITEM_UNKNOWN = "one", "exact", "open", "item unknown"
NOT_INVOICED = "NOT IN AUTOCOUNT YET"  # stands in for the items of a sale that has no invoice, so that the month still adds up

BUNDLE_STEPS = (Fraction(0), Fraction(1, 20), Fraction(1, 10), Fraction(3, 20))  # what a Shopee bundle takes off an item
MOST_MIXED = 8  # items; beyond that a mix is never the only one
NOTHING = 3  # cents: AutoCount rounds every line, so this little is no refund and no sale
SAME_PRICE = 5  # cents, over all lines of an order
MONTH_CENTS = 5  # how far a month may be from its net sales figure; orders are rounded one by one, the figure once
RECEIVED_BEFORE, RECEIVED_AFTER = timedelta(days=7), timedelta(days=60)  # of the day of the return
LIST_IS_OLD = timedelta(days=7)  # a list of goods received back from longer before AutoCount's files

SAID_CANCELLED = "An item was cancelled before delivery and is left out"
SAID_NOT_SHOWN = "SiteGiant's payout does not show this refund"
SAID_OTHER_AMOUNT = "SiteGiant has this refund as an adjustment, at another amount"
SAID_STILL_SOLD = "A return is not all in SiteGiant's report yet: the rest is still in the sale, so its cost stays"
SAID_OTHER_SALE = "The net sale is not the one in SiteGiant's payout"
SAID_NOT_LOADED = "SiteGiant never got the amounts of this order: AutoCount's sale and fees are used"
SAID_UNKNOWN = "The returned item is not known: the refund is shared by price and the cost stays"
SAID_NO_GOODS = "There is no item for this: it is what the platform paid or charged for a parcel that was not sold"
SAID_CAME_BACK = "AutoCount never had this order, so what was sold and came back is on no item"
SAID_NO_INVOICE = "AutoCount has no invoice yet, so the items and their cost are not known"
SAID_OTHER_PRICE = "The price on AutoCount's invoice is not the one in SiteGiant"


class ItemsError(StatementError):
    """The items do not add up, so nothing may be written."""


def shares(total, weights):
    """Whole cents of `total` by weight. The cents that rounding leaves go to the largest parts left over, the first one first."""
    whole = sum(weights)
    exact = [Fraction(total) * Fraction(weight) / whole for weight in weights]
    cents = [part.__floor__() for part in exact]
    for i in sorted(range(len(cents)), key=lambda i: (cents[i] - exact[i], i))[:total - sum(cents)]:
        cents[i] += 1
    return cents


def _by(total, *choices):
    """Shares by the first weights that are not all nought, else in equal parts."""
    return shares(total, next((weights for weights in choices if sum(weights) > 0), [1] * len(choices[0])))


def _nearest(amount):
    return (Fraction(amount) + Fraction(1, 2)).__floor__()


def item_key(code):
    """The same item can be typed in small letters somewhere."""
    return code.strip().upper()


# ---------------------------------------------------------------------------------------------
# What is known of one order


@dataclass(frozen=True)
class OrderMoney:
    """SiteGiant's side of one order, cents with GST. Kept in reported.json, for the runs that do not read its month again."""

    platform: str
    number: str
    day: str
    loaded: bool  # False: the report never got its amounts, so `net` is AutoCount's sale
    reported: int  # the net sale in the payment report, after the refund it shows
    refund: int  # which that refund took off
    net: int  # the net sale that counts, after every return
    commission: int
    payment: int
    programme: int
    affiliate: int
    shipping: int
    return_shipping: int  # goes to the returned item
    other: int
    refund_in_other: bool  # `other` has a refund that `reported` does not have
    list_price: int  # the price of what was sold, before any discount; 0 on Shopee when it is not known
    returned: tuple  # (item, units, day of the return) of everything given back
    still_sold: tuple  # the same for what came back while SiteGiant still has its sale; not in `returned`
    back_on: str  # the day of a return that is not on the list
    why: str  # where a refund was found that the payout does not show
    said = ""  # not kept, and SiteGiant's months have none: what else a person must know of the refund (marketplace_own_files.py)

    @property
    def sale(self):
        """Before any refund."""
        return self.reported + self.refund if self.loaded else self.net

    @property
    def payout(self):
        return self.reported - self.charges

    @property
    def charges(self):
        return sum(getattr(self, name) for name in _CHARGES)

    @property
    def nothing(self):
        """A cancelled order: no sale and no charge."""
        return self.loaded and not any((self.reported, self.refund, self.net, *(getattr(self, name) for name in _CHARGES)))

    def dump(self):
        return [[list(line) for line in value] if isinstance(value, tuple) else value for value in astuple(self)[1:]]

    @classmethod
    def load(cls, platform, row):
        """Raise ValueError or TypeError when `row` is not what dump() wrote."""
        known = fields(cls)[1:]
        if len(row) != len(known) or any(type(value) is not (list if f.type is tuple else f.type) for f, value in zip(known, row)):
            raise ValueError
        money = cls(platform, *(tuple(map(tuple, value)) if isinstance(value, list) else value for value in row))
        for item, units, day in (*money.returned, *money.still_sold):
            if type(item) is not str or type(units) is not int:
                raise ValueError
            date.fromisoformat(day)
        date.fromisoformat(money.day)
        date.fromisoformat(money.back_on)
        return money


_CHARGES = (*PERCENT_FEES, "affiliate", "shipping", "return_shipping", "other")
KEPT_COLUMNS = tuple(f.name for f in fields(OrderMoney))[1:]


def dump_months(months):
    """{(month, platform): [OrderMoney]} as reported.json keeps it."""
    kept = defaultdict(dict)
    for (month, platform), orders in months.items():
        kept[str(month)][platform] = [money.dump() for money in orders]
    return {"columns": list(KEPT_COLUMNS), "months": kept}


def load_months(raw, month_of):
    """The opposite. `month_of` reads the name of a month. Raise an error of the usual kinds when `raw` is something else."""
    if set(raw) != {"columns", "months"} or raw["columns"] != list(KEPT_COLUMNS):
        raise ValueError
    months = {month_of(month): platforms for month, platforms in raw["months"].items()}
    return {(month, platform): [OrderMoney.load(platform, row) for row in rows] for month, platforms in months.items() for platform, rows in platforms.items()}


@dataclass
class Sold:
    """One item on the invoices of an order."""

    code: str
    units: int = 0
    price: Fraction = Fraction(0)  # cents without GST, of all units
    cost: int = 0  # the same; None when a line has none

    def part(self, units):
        """The same item with fewer units."""
        return Sold(self.code, units, self.price * units / self.units, None if self.cost is None else Fraction(self.cost * units, self.units))


class Goods:
    """AutoCount's side of one order: what it had, and what a credit note took back. Cents without GST."""

    def __init__(self):
        self.sold = {}  # item -> Sold, in the order of the invoice
        self.credited = Counter()  # item -> units
        self.bundle = 0  # what Shopee's bundle took off
        self.fees = 0

    @classmethod
    def of(cls, key, booked, costs, bundle_code):
        """`booked`: the order's lines in the sales files. `costs`: the same order in the margin feed, {(document, item): [units, cents, cost]}."""
        lines, goods = {}, cls()
        for line in booked.lines:
            if line.kind == "product":
                units = abs(line.qty) if line.doc_type == "IV" else -abs(line.qty)
                same = lines.setdefault((line.doc_no, line.code), [0, 0])
                same[0] += units
                same[1] += line.cents
            elif line.kind == "fee":
                goods.fees -= line.cents
            elif line.code == bundle_code and line.doc_type == "IV":
                goods.bundle -= line.cents
        if lines != {document: [units, cents] for document, (units, cents, _) in costs.items()}:
            raise ItemsError(f"AutoCount's margin feed and its sales files do not have the same items for {key[0]} order ..{key[1][-4:]}; "
                             "take both from the same night")
        invoices = {line.doc_no for line in booked.of("IV")}
        for (document, code), (units, cents, cost) in costs.items():
            if document in invoices:
                goods.sell(code, units, cents, cost)
            else:
                goods.credit(code, -units)
        return goods

    def sell(self, code, units, cents, cost):
        """One line without a cost (None) leaves the whole item without one."""
        if units:
            item = self.sold.setdefault(item_key(code), Sold(code))
            item.units += units
            item.price += cents
            item.cost = None if cost is None or item.cost is None else item.cost + cost

    def credit(self, code, units):
        self.credited[item_key(code)] += units

    def price(self, gst_percent):
        return _with_gst(sum(item.price for item in self.sold.values()), gst_percent)


def _with_gst(cents, gst_percent):
    return _nearest(Fraction(cents) * (100 + Fraction(gst_percent)) / 100)


# ---------------------------------------------------------------------------------------------
# The rule


@dataclass
class Line:
    """One item of one order."""

    code: str
    units: int
    back: int  # units that came back
    credited: int  # units with a credit note, of `back` first and then of `still_sold`: they are in stock again
    back_on: date
    price: int
    discounts: int
    returns: int
    fees: dict
    full_cost: object  # of all units; None when AutoCount has none
    still_sold: int = 0  # units that came back too, but SiteGiant still has their sale: they are not in `back`
    received: int = 0  # units that a Stock Receive shows to be back

    @property
    def net(self):
        return self.price + self.discounts + self.returns

    @property
    def in_stock(self):
        return min(self.back, self.credited) + self.received

    @property
    def cost(self):
        """The cost that counts: goods that are back in stock are out of it."""
        return None if self.full_cost is None else _nearest(Fraction(self.full_cost) * (self.units - self.in_stock) / self.units)

    def fee(self, name):
        return self.fees[name]

    def row(self):
        return [self.code, self.units, self.back, self.in_stock, self.price, self.discounts, self.returns, *(self.fees[name] for name in FEES), self.cost]


@dataclass
class SplitOrder:
    money: OrderMoney
    lines: list = field(default_factory=list)
    how: str = ""
    not_in_payout: int = 0  # what the items add up to beyond SiteGiant's payout
    notes: list = field(default_factory=list)

    @property
    def came_back_unbooked(self):
        """A sale that came back whole and that AutoCount never had. No line has it, so the Hub is told beside them. Money paid for it is a claim: that parcel was lost."""
        return not self.lines and self.money.refund > 0 >= self.money.payout

    def without_item(self):
        """(number, units or None when the platform does not say them, cents that were sold and came back)"""
        return [self.money.number, sum(units for _, units, _ in self.money.returned) or None, self.money.refund]

    def row(self):
        money = self.money
        return [money.number, money.day, money.payout, money.net, self.not_in_payout, "; ".join(self.notes), self.how, [line.row() for line in self.lines]]


class ItemRule:
    """Splits one order. Holds the GST rate only."""

    def __init__(self, gst_percent):
        self._gst = gst_percent

    def split(self, money, goods):
        """The order with its items. What came back by Stock Receive is not in it yet: that is looked at over all orders."""
        order = SplitOrder(money)
        if money.nothing:
            return order
        if not goods.sold:
            if not money.net:
                order.notes.append(SAID_CAME_BACK if order.came_back_unbooked else SAID_NO_GOODS)
                return order
            goods = Goods()
            goods.sell(NOT_INVOICED, 1, 0, None)
            order.notes.append(SAID_NO_INVOICE)
        sold = self._delivered(money, goods, order)
        units, sale = [item.units for item in sold], money.sale
        prices = [_with_gst(item.price, self._gst) for item in sold]
        if not any(prices):
            prices = _by(sale, units)
        bundle, clear = self._bundle(prices, _with_gst(goods.bundle, self._gst)) if money.platform == SHOPEE else ([0] * len(sold), True)
        sales = _by(sale, [max(0, price - off) for price, off in zip(prices, bundle)], prices, units)
        back, still_sold, known = self._came_back(money, goods, sold)
        returns = self._refunds(sale - money.net, money.net, sales, back, units)
        nets = [one - refund for one, refund in zip(sales, returns)]
        fees = self._fees(money, goods, nets, sales, units, back)
        days = self._days(money)
        order.lines = [
            Line(item.code, item.units, back[i], min(back[i] + still_sold[i], goods.credited[item_key(item.code)]), days.get(item_key(item.code), date.fromisoformat(money.back_on)),
                 prices[i], sales[i] - prices[i], -returns[i], {name: fees[name][i] for name in FEES}, item.cost, still_sold[i])
            for i, item in enumerate(sold)]
        order.not_in_payout = money.net - sum(map(sum, fees.values())) - money.payout
        self._name_later(money, order)
        order.how = ONE if len(sold) == 1 else ITEM_UNKNOWN if not known else EXACT if clear else OPEN
        if order.how == ITEM_UNKNOWN:
            order.notes.append(SAID_UNKNOWN)
        if money.still_sold:
            order.notes.append(SAID_STILL_SOLD)
        return order

    @staticmethod
    def _name_later(money, order):
        """Say why the items are not SiteGiant's payout. A refund that it has as an adjustment is no difference."""
        later = money.reported - money.net
        if not money.loaded:
            order.notes.append(SAID_NOT_LOADED)
        elif later > NOTHING and not money.refund_in_other:
            order.notes.append(f"{SAID_NOT_SHOWN}: {money.why}" if money.why else SAID_NOT_SHOWN)
        elif later > NOTHING:
            order.notes += [money.said] if money.said else [SAID_OTHER_AMOUNT] if order.not_in_payout else []
        elif later:
            order.notes.append(SAID_OTHER_SALE)

    def _delivered(self, money, goods, order):
        """The items without what was cancelled before delivery.

        AutoCount invoiced and credited that, it is on no return list, and the price in SiteGiant does not have it.
        """
        sold = list(goods.sold.values())
        if money.platform == SHOPEE and not money.list_price or not money.sale or not money.loaded or item_key(NOT_INVOICED) in goods.sold:
            return sold
        more = goods.price(self._gst) - money.list_price
        listed = self._listed(money.returned) + self._listed(money.still_sold)
        maybe = {code: units for code, item in goods.sold.items() if (units := min(item.units, goods.credited[code] - listed[code])) > 0}
        gone = {}
        if more > SAME_PRICE:
            for n in range(1, len(maybe) + 1):
                for codes in itertools.combinations(maybe, n):
                    if not gone and sum(maybe[code] for code in codes) < sum(item.units for item in sold) and abs(sum(_with_gst(goods.sold[code].part(maybe[code]).price, self._gst) for code in codes) - more) <= SAME_PRICE:
                        gone = {code: maybe[code] for code in codes}
        if gone:
            goods.credited -= Counter(gone)
            order.notes.append(SAID_CANCELLED)
            return [item.part(item.units - gone.get(code, 0)) for code, item in goods.sold.items() if item.units > gone.get(code, 0)]
        if abs(more) > SAME_PRICE:
            order.notes.append(SAID_OTHER_PRICE)
        return sold

    @staticmethod
    def _bundle(prices, off):
        """(what Shopee's bundle took off each item, whether that is certain)."""
        priced = [price for price in prices if price]
        n, steps = len(priced), []
        if off < NOTHING or not n:
            return [0] * len(prices), True
        near = Fraction(6, 10) * (n + 1)  # every line is rounded, and so is the bundle
        if any(abs(sum(priced) * step - off) <= near for step in BUNDLE_STEPS[1:]):
            return shares(off, prices), True
        if n <= MOST_MIXED:
            near = Fraction(55, 100) * n + Fraction(1, 2)
            steps = [mix for mix in itertools.product(BUNDLE_STEPS, repeat=n) if abs(sum(map(Fraction.__mul__, mix, map(Fraction, priced))) - off) <= near]
        if len(steps) != 1:
            return shares(off, prices), False
        mix = iter(steps[0])
        return shares(off, [price * next(mix) if price else 0 for price in prices]), True

    @staticmethod
    def _listed(lines):
        listed = Counter()
        for item, units, _ in lines:
            listed[item_key(item)] += units
        return listed

    @staticmethod
    def _days(money):
        """{item: the first day it came back}"""
        days = {}
        for item, _, day in sorted((*money.returned, *money.still_sold), key=lambda line: line[2], reverse=True):
            days[item_key(item)] = date.fromisoformat(day)
        return days

    def _came_back(self, money, goods, sold):
        """(units of each item that came back, units that did while their sale is still in, whether the first is known).

        None of the first when no money went back.
        """
        units = [item.units for item in sold]
        if money.net <= NOTHING:
            return units, [0] * len(sold), True
        listed, still_sold, credited = self._listed(money.returned), self._listed(money.still_sold), goods.credited
        if len(sold) == 1:  # it can only be this item, whatever the list calls it
            listed, still_sold = (Counter({item_key(sold[0].code): units.total()}) for units in (listed, still_sold))
        keys = [item_key(item.code) for item in sold]
        back = [min(n, max(listed[key], credited[key] - still_sold[key])) for n, key in zip(units, keys)]
        if money.sale - money.net <= NOTHING:
            back = [0] * len(sold)
        still = [min(n - one, still_sold[key]) for n, one, key in zip(units, back, keys)]
        return back, still, len(sold) == 1 or money.sale - money.net <= NOTHING or any(back)

    @staticmethod
    def _refunds(refund, net, sales, back, units):
        """What went back of each item's sale. A refund can be larger than the item's part of the sale: then the others carry the rest."""
        caps = [_nearest(Fraction(sale * n, all_units)) for sale, n, all_units in zip(sales, back, units)]
        if net <= NOTHING or not any(caps):
            return _by(refund, sales, units)
        first = shares(min(refund, sum(caps)), caps)
        rest = _by(refund - sum(first), [sale - one for sale, one in zip(sales, first)], units)
        return [one + more for one, more in zip(first, rest)]

    def _fees(self, money, goods, nets, sales, units, back):
        """{fee: cents of each item}"""
        totals = {name: getattr(money, name) for name in FEES}
        later = money.reported - money.net
        if not money.loaded:
            totals["other"] = _with_gst(goods.fees, self._gst)
        elif later > NOTHING:
            for name in (*PERCENT_FEES, *(["other"] if money.platform == LAZADA else [])):
                totals[name] -= max(0, _nearest(Fraction(totals[name] * later, money.reported)))
            if money.refund_in_other:  # the platform took back the refund less those fees
                fees_back = sum(getattr(money, name) - totals[name] for name in PERCENT_FEES)
                totals["other"] -= min(totals["other"], later - fees_back)
        fees = {name: _by(cents, units) if name == "shipping" else _by(cents, nets, sales, units) for name, cents in totals.items()}
        fees["shipping"] = [ours + theirs for ours, theirs in zip(fees["shipping"], _by(money.return_shipping, back, units))]
        return fees


class ReceivedGoods:
    """What came in at the shop by Stock Receive for a return. No document names an order, so the item and the days must do."""

    def __init__(self, read_on, received):
        """`received`: (item, day, units) of every line. `read_on`: the day the list was made."""
        self.read_on = read_on
        self._left = defaultdict(list)  # item -> [day, units that no order has used yet], the oldest first
        for item, day, units in sorted(received, key=lambda line: line[1]):
            self._left[item_key(item)].append([day, units])

    def warning(self, cost_read_on, orders):
        """One sentence when the list is too old to know everything that is back, else nothing."""
        old = cost_read_on - self.read_on > LIST_IS_OLD
        newer = sum(line.back - line.in_stock for order in orders for line in order.lines if line.back_on > self.read_on)
        if not old and not newer:
            return ""
        said = f"The list of goods received back is of {self.read_on}" + (f", more than {LIST_IS_OLD.days} days before AutoCount's files. " if old else ". ")
        if newer:
            pieces, its = ("pieces", "their") if newer > 1 else ("piece", "its")
            said += f"{newer} returned {pieces} came back after that day, so {its} cost still counts. "
        return said + "Read a new one from AutoCount"

    def match(self, wanted):
        """{(order, item): units seen back} of `wanted`: (order, item, units, day of the return). The oldest return comes first.

        A second call gets what the first one left.
        """
        found = {}
        for order, item, units, returned in sorted(wanted, key=lambda want: (want[3], want[0], want[1])):
            for receive in self._left[item_key(item)]:
                if units and receive[1] and returned - RECEIVED_BEFORE <= receive[0] <= returned + RECEIVED_AFTER:
                    taken = min(units, receive[1])
                    receive[1] -= taken
                    units -= taken
                    found[(order, item)] = found.get((order, item), 0) + taken
        return found


# ---------------------------------------------------------------------------------------------
# The key `sitegiant` of marketplace_net_sales.json


def item_margins(months, goods_of, received, rule):
    """{(month, platform): [SplitOrder]} of every month at once, because a received unit counts for one order only.

    `months`: {(month, platform): [OrderMoney]}. `goods_of`: gives the Goods of (platform, number). `received` can be None: once it
    was used here it has only what is left, so a second call with other months never changes the first.
    """
    split = {key: [rule.split(money, goods_of((money.platform, money.number))) for money in orders] for key, orders in months.items()}
    if received:
        lines = {((order.money.platform, order.money.number), line.code): line for orders in split.values() for order in orders for line in order.lines}
        # What is still in the sale uses up its unit too, or another order would take it.
        waits = {key: line.back + line.still_sold - line.credited for key, line in lines.items()}
        for key, units in received.match([(*key, units, lines[key].back_on) for key, units in waits.items() if units > 0]).items():
            lines[key].received = min(units, lines[key].back - lines[key].in_stock)
    return split


def block(split, net_sales, gst_percent, reports_read_on, cost_read_on, received):
    """The key as the Hub reads it. Nothing is written unless every order and month adds up.

    `net_sales`: {(month, platform): the month's figure in cents without GST}, which the same file shows above.
    """
    months = []
    for (month, platform), orders in sorted(split.items(), key=lambda pair: (str(pair[0][0]), pair[0][1] != SHOPEE)):
        for order in orders:
            _check(order)
        totals = {
            "payout": sum(order.money.payout for order in orders), "net_sale": sum(order.money.net for order in orders),
            "not_in_payout": sum(order.not_in_payout for order in orders), "no_goods": sum(order.money.payout for order in orders if not order.lines)}
        off = Fraction(totals["net_sale"] * 100) / (100 + Fraction(gst_percent)) - net_sales[(month, platform)]
        if abs(off) > MONTH_CENTS:
            raise ItemsError(f"the items of {month} {platform} are {float(off) / 100:.2f} away from the month's net sales")
        months.append({"month": str(month), "platform": platform, "totals": totals, "orders": [order.row() for order in orders]})
        if unbooked := [order.without_item() for order in orders if order.came_back_unbooked]:
            months[-1]["without_item"] = unbooked
    return {
        "version": 1, "reports_read_on": str(reports_read_on), "cost_read_on": str(cost_read_on),
        "stock_receives_read_on": received and str(received.read_on),
        "stock_receives_warning": received.warning(cost_read_on, itertools.chain(*split.values())) if received else "", "gst_percent": gst_percent,
        "order_columns": list(ORDER_COLUMNS), "item_columns": list(ITEM_COLUMNS), "months": months}


def _check(order):
    money, lines = order.money, order.lines
    fees = sum(sum(line.fees.values()) for line in lines)
    if lines:
        good = sum(line.net for line in lines) == money.net and money.net - fees == money.payout + order.not_in_payout
        good = good and bool(order.notes) >= bool(order.not_in_payout)  # a difference is always named
        good = good and all(0 <= line.in_stock <= line.back <= line.units for line in lines)
    else:
        good = not money.net and not order.not_in_payout
    if not good:
        raise ItemsError(f"the items of {money.platform} order ..{money.number[-4:]} do not add up to the order")
