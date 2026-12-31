"""What the platforms' own files say of the orders: a month that SiteGiant does not have, and which items came back (#520 rows 235, 236, 241).

Both are explained in docs/marketplace_returns.md, and each has its own private setting of marketplace_match.py.

**A month of its own** (OwnMonth): SiteGiant's figures start in September 2026. August comes from Shopee's income file and
Lazada's income report. The setting `own_files` names the month and its files, and that is the one place that decides it: the
month goes into marketplace_net_sales.json beside SiteGiant's months with the name of its file as `source`, and every reader
takes both from there.

- This module only turns the files into orders. What an order's sale is, how a later refund counts and when a figure is
  Confirmed is the rule of SiteGiant's months (Comparer and ConfirmRule in marketplace_sales.py).
- The month is worked out again in every run and never goes into reported.json, so taking the setting away undoes it.
- An order counts once, in the month it was placed, whenever it was paid out. One that SiteGiant's months have stays there.
- Files that do not hold the whole month, or an amount nobody has seen there, stop the run. Nothing is counted as 0 instead.

**Which item came back in SiteGiant's months** (ReturnedItems): SiteGiant's return list does not always say it. The setting
`returned_items_folder` is the shared folder with the platforms' files.

- Every amount stays SiteGiant's. Only the item that carries a refund, and with it the cost, can become another one.
- An order counts only when the file has the same sale and the same refund to the cent. Else, or without a file, it stays as it is.
- These files are an extra: one that cannot be read stops nothing, and the screen names it.

Shopee's file names no item code. Which item came back is told by the prices of its product rows, and by the style number in
their names (WhichCameBack), and only when one answer fits.
"""

import itertools
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, fields, replace
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

import marketplace_sales as msa
import marketplace_shopee_files as sf
import marketplace_statements as ms
from marketplace_items import BUNDLE_STEPS, MOST_MIXED, NOTHING, SAME_PRICE, OrderMoney, item_key
from marketplace_sitegiant import (
    AFFILIATE, FEES, LAZADA, LAZADA_CO_FUND, REBATES, REFUNDED, SALE, SHIPPING, SHOPEE, SiteGiantOrder, lazada_order)

# Steps of the search for the item that came back (WhichCameBack). An order that needs more is not known: many items at one price
# can be put together in more ways than a run can wait for.
MOST_STEPS = 10_000
SOURCES = {SHOPEE: "Shopee's income file", LAZADA: "Lazada's income report"}
CO_FUND = "Lazada's part of a discount is not in AutoCount"
_RETURN_SHIPPING = "return shipping"
# What each column of Shopee's Income sheet is. One that is not here never held money in such a month.
_SHOPEE_STEPS = {
    ms.SHOPEE_PRICE: SALE, "Voucher Sponsored by Seller": SALE, "Cofund Voucher Sponsored by Seller": SALE, "Rebate Provided by Shopee": REBATES,
    ms.SHOPEE_REFUND: REFUNDED, **{column: FEES for column in ms.SHOPEE_FEES.values()}, "AMS Commission Fee": AFFILIATE,
    "Shipping Fee Paid by Buyer": SHIPPING, "Shipping Fee Charged by Logistic Provider": SHIPPING, "Shipping Rebate From Shopee": SHIPPING,
    "Reverse Shipping Fee": _RETURN_SHIPPING, "Return to Seller Fee": _RETURN_SHIPPING}
_DAY = timedelta(days=1)
SAID_LATER = "Shopee took this refund back after the payout"
SAID_ESTIMATE = "the amount is an estimate, because what Shopee took back fits no goods for certain"


@dataclass(frozen=True)
class OwnMoney(OrderMoney):
    """An order of the month. It is never in reported.json, so it can say more than SiteGiant's."""

    said: str = ""


@dataclass(frozen=True)
class OwnFiles:
    """The setting: one month, and the files of each platform."""

    month: msa.Month
    paths: dict  # platform -> its files

    @classmethod
    def load(cls, raw):
        """Raise ValueError, KeyError or TypeError when `raw` is not a month with files of both platforms."""
        if set(raw) != {"month", *SOURCES}:
            raise ValueError
        for paths in (raw[platform] for platform in SOURCES):
            if not isinstance(paths, list) or not paths or not all(isinstance(path, str) and path.strip() for path in paths):
                raise ValueError
        date.fromisoformat(f"{raw['month']}-01")
        return cls(msa.Month.parse(raw["month"]), {platform: raw[platform] for platform in SOURCES})

    def read(self):
        """{platform: _File}, each with the whole month."""
        return {SHOPEE: _ShopeeFile(ms.read_shopee(self.paths[SHOPEE])).only(self.month), LAZADA: _LazadaFile(ms.read_lazada(self.paths[LAZADA])).only(self.month)}


class _File:
    """One platform's files as orders, and how far the files go."""

    def __init__(self, statement, last):
        self.last = last  # the last full day in the files
        self.orders = {}  # of the month that only() asked for
        self._statement = statement

    def order(self, number):
        """One order, of any month. None when the files do not have it, or have a line of it that nobody has classified."""
        order = self._statement.orders.get(number)
        if order is None or any(line.kind == ms.UNKNOWN for line in order.lines):
            return None
        return self._order(order)

    def only(self, month):
        """The same with the orders of the month, which must be there as a whole."""
        statement = self._statement
        self.orders = {number: self._order(order) for number, order in statement.orders.items() if msa.Month.of(order.created) == month}
        days = tuple((order.day, order.day) for order in self.orders.values())
        self._whole("line", statement.covered, month.first, month.last, statement.quiet_days, f"it does not hold the whole of {month}")
        self._whole("order", days, month.first, month.last, msa.QUIET_DAYS, f"it does not hold the whole of {month}")
        self._whole("line", statement.covered, month.first, self.last, statement.quiet_days, f"a refund of {month} can be missing")
        return self

    def _whole(self, what, days, first, last, quiet_days, so):
        gaps = ms.missing_days(days, first, last, quiet_days)
        if gaps:
            raise ms.StatementError(f"{SOURCES[self.platform]} has no {what} for {', '.join(f'{a} to {b}' for a, b in gaps)}, so {so}")


class _ShopeeFile(_File):
    platform = SHOPEE

    def __init__(self, statement):
        # A file that was downloaded on its last day lacks what came later that day.
        super().__init__(statement, max(end for _, end in statement.covered) - _DAY)

    def came_back(self, c, with_gst):
        """Counter of the units of each item that came back in the order. Empty when that is not known."""
        if c.estimated:
            return Counter()
        invoice = c.booked.of("IV")
        return WhichCameBack(c.order, self._statement.orders[c.number].products, msa.goods_of(invoice), with_gst, _styles(invoice)).units()

    def _order(self, order):
        steps, named, later = Counter(), Counter(), []
        for line in order.lines:
            if line.name in _SHOPEE_STEPS:
                steps[_SHOPEE_STEPS[line.name]] += line.cents
                named[line.name] += line.cents
            elif line.name not in ms.SHOPEE_COLUMNS:
                later.append(line)
            elif line.cents:
                raise ms.StatementError(f"{SOURCES[SHOPEE]}: {line.name} holds money, which was never seen in such a month; find out what it means first")
        # Everything after the payout, a refund too, is money of its own beside the sale. The rule takes a refund out of it again.
        after = sf.lines_after_payout(later)
        back = [line.day for line in order.lines if line.name == ms.SHOPEE_REFUND or sf.what_it_is(line) in sf.OF_THE_SALE]
        affiliate = steps[AFFILIATE] + sum(cents for what, cents in after if what == sf.COMMISSION)
        other = sum(cents for what, cents in after if what != sf.COMMISSION)
        return SiteGiantOrder(
            SHOPEE, order.number, order.created, msa.COMPLETED, steps[SALE] + steps[REBATES] + steps[REFUNDED], -steps[REFUNDED], steps[REBATES],
            -steps[FEES], -affiliate, -steps[SHIPPING] - steps[_RETURN_SHIPPING], -other,
            **{name: -named[column] for name, column in ms.SHOPEE_FEES.items()}, return_shipping=-steps[_RETURN_SHIPPING],
            refund_in_other=any(what in sf.OF_THE_SALE for what, _ in after), after_payout=after, last_entry=order.last, exported=self.last,
            return_day=min(back, default=None))  # of the refund or of the payout that holds it: a fee can be booked weeks later


class _TooManyWays(Exception):
    """The search for the item that came back does not end within MOST_STEPS."""


class WhichCameBack:
    """The item that a refund of Shopee is for, told by price and by style number.

    Shopee's file has a row for each product with its price, and AutoCount's invoice has the items with theirs. A row's price is
    the invoice's less one of the steps of a Shopee bundle. A row whose name has the style number of items on the invoice is one of
    those. Every way to put the rows on the items is looked at, and an item is named only when all of them give the same one: two
    sizes or colours of one style at one price stay not known. So does an order with more ways than MOST_STEPS.
    """

    def __init__(self, order, products, invoice, with_gst, styles):
        """`invoice`: {item: (units, price of all of them in cents without GST)}. `with_gst`: 1.09 for 9% GST. `styles`: {item: its style number}."""
        self._order, self._rows = order, [row for row in products if row.price]
        self._items = {item: (units, cents * with_gst) for item, (units, cents) in invoice.items() if cents > 0}
        self._items_of = {row.name: self._named(row.name, styles) for row in self._rows}
        self._steps = 0

    def units(self):
        """Counter of the units of each item that came back. Empty when that is not known."""
        later = [(what, cents) for what, cents in self._order.after_payout if what in sf.OF_THE_SALE]
        in_payout = any(row.refund for row in self._rows)
        if in_payout == bool(later) or len(later) > 1 or max(len(self._rows), len(self._items)) > MOST_MIXED:
            return Counter()  # no refund, or more than one that would have to be told apart
        try:
            return self._only_answer(later)
        except _TooManyWays:
            return Counter()

    def _only_answer(self, later):
        answers = []
        for way in self._ways(self._rows, list(self._items)):
            for units in self._that_fit(way, *later[0]) if later else [self._refunded(way)]:
                if units not in answers:
                    answers.append(units)
                if len(answers) > 1:
                    return Counter()
        return answers[0] if answers else Counter()

    def _step(self):
        self._steps += 1
        if self._steps > MOST_STEPS:
            raise _TooManyWays

    def _named(self, name, styles):
        """The items that a row of this name can be: the ones whose style number is in it, or all of them when it has none of the invoice."""
        words = set(re.findall(r"[A-Z0-9]+", name.upper()))
        return {item for item in self._items if styles.get(item) in words} or set(self._items)

    def _ways(self, rows, items):
        """Every {item: its rows}. Rows that are the same in all that counts can change places, so only one of those ways is given."""
        if not items:
            if not rows:
                yield {}
            return
        item, *others = items
        _, price = self._items[item]
        tried = set()
        for n in range(1, len(rows) - len(others) + 1):
            for chosen in itertools.combinations(range(len(rows)), n):
                self._step()
                same = tuple(sorted((rows[i].price, rows[i].refund, rows[i].vouchers, *sorted(self._items_of[rows[i].name])) for i in chosen))
                if same in tried:
                    continue
                tried.add(same)
                paid = sum(rows[i].price for i in chosen)
                if all(item in self._items_of[rows[i].name] for i in chosen) and any(abs(price * (1 - step) - paid) <= SAME_PRICE for step in BUNDLE_STEPS):
                    for way in self._ways([row for i, row in enumerate(rows) if i not in chosen], others):
                        yield {item: [rows[i] for i in chosen], **way}

    def _refunded(self, way):
        """The units that the refund in the payout is for. Empty when it is not the price of whole units."""
        found = Counter()
        for item, rows in way.items():
            refund, one = -sum(row.refund for row in rows), Fraction(sum(row.price for row in rows), self._items[item][0])
            if refund:
                found[item] = round(refund / one)
                if not found[item] or abs(found[item] * one - refund) > SAME_PRICE:
                    return Counter()
        return found

    def _that_fit(self, way, what, cents):
        """Every choice of units whose sale is what Shopee took back after the payout, by the measures of Comparer."""
        order, one = self._order, {item: Fraction(sum(row.price + row.vouchers for row in rows), self._items[item][0]) for item, rows in way.items()}
        part = what == sf.PART_REFUND
        paid, most = (order.payout + order.other, 1) if part else (order.net_sale - order.fees, msa.KEPT_AT_MOST)
        for chosen in itertools.product(*(range(self._items[item][0] + 1) for item in one)):
            self._step()
            sale = sum(n * price for n, price in zip(chosen, one.values()))
            if sale and -1 <= -cents - sale * paid / order.net_sale <= most:
                yield Counter({item: n for item, n in zip(one, chosen) if n})


def _styles(lines):
    """{item: the style number in AutoCount's name of it}, as in BRAND_STYLE_NAME_GENDER_SIZE_COLOUR. An item without one is not there."""
    parts = {line.code: line.text.upper().split("_") for line in lines if line.kind == "product"}
    return {item: words[1].strip() for item, words in parts.items() if len(words) > 2 and re.fullmatch(r"(?=.*\d)[A-Z0-9]{4,}", words[1].strip())}


class _LazadaFile(_File):
    platform = LAZADA

    def __init__(self, statement):
        super().__init__(statement, max(end for _, end in statement.covered))

    @staticmethod
    def came_back(c, with_gst):
        """The report names the item on every line."""
        return +c.order.returned

    def _order(self, order):
        """Lazada has one line for each unit, so its report says itself which item came back and when."""
        amounts, back = Counter(), []
        for line in order.lines:
            amounts[line.name] += line.cents
            if line.name == ms.ITEM_RETURNED:
                back.append((line.sku, 1, line.day))
        units = {"given_back": (Counter(sku for sku, *_ in back),) if back else (), "back_lines": tuple(back), "returns": int(bool(back)),
                 "return_day": min((day for *_, day in back), default=None), "listed": bool(back)}
        return lazada_order(order.number, order.created, msa.COMPLETED, amounts, order.last, units, exported=self.last)


class OwnMonth:
    """The month as SiteGiant's months are, order by order beside AutoCount."""

    def __init__(self, settings, comparer, booked, nothing_booked, read_on, return_days, elsewhere):
        """`elsewhere`: the keys of the orders that SiteGiant's months have. They stay there."""
        self.month, self._ex, files = settings.month, comparer.ex_gst, settings.read()
        rule = msa.ConfirmRule(
            return_days, {platform: file.last for platform, file in files.items()}, read_on, newest_entry=files[LAZADA].last,
            shopee_files=sf.ShopeeFiles(first=self.month.first, last=files[SHOPEE].last, reasons=()))
        self._compared = {platform: [] for platform in SOURCES}
        for platform, file in files.items():
            for number, order in sorted(file.orders.items()):
                if (platform, number) not in elsewhere:
                    self._add(platform, self._with_co_fund(comparer.compare(order, booked.get((platform, number), nothing_booked), rule)), rule)
        for key, lines in sorted(booked.items()):  # what only AutoCount has: the Hub counts it from there, and the month stays open
            platform, number = key
            if key not in elsewhere and number not in files[platform].orders and msa.Month.of(lines.first_day) == self.month:
                self._add(platform, comparer.only_in_autocount(key, lines), rule)
        self._money = {platform: [comparer.money(c) for c in rows if c.order] for platform, rows in self._compared.items()}
        self._money[SHOPEE] = [
            self._with_return(money, c, files[SHOPEE]) for money, c in zip(self._money[SHOPEE], (c for c in self._compared[SHOPEE] if c.order))]

    def _add(self, platform, c, rule):
        c.still_open = rule.open_points(c).replace(msa.NOT_IN_REPORT, f"not in {SOURCES[platform]}")
        c.confirmed = None if c.still_open else msa.whole(c.net)
        self._compared[platform].append(c)

    def _with_co_fund(self, c):
        """AutoCount's invoices of August 2026 lack what Lazada paid towards a voucher. That is the reason when it leaves nothing unexplained."""
        if c.platform != LAZADA or c.reason != msa.NO_REASON:
            return c
        amounts = dict(c.order.lines)
        paid = sum(amounts.get(name, 0) for name in LAZADA_CO_FUND)
        known = (self._ex(paid - refund + rebate) for refund in {0, c.order.refund} for rebate in {0, c.order.rebate})
        return replace(c, reason=CO_FUND, note="") if paid and any(abs(c.difference - cents) <= msa.ROUNDING for cents in known) else c

    def _with_return(self, money, c, file):
        """Shopee's order with the item that came back, when that is known, and with what a person must know of a later refund."""
        returned, said = Counter(), ""
        if money.net < money.sale:
            returned = file.came_back(c, 1 / self._ex(Fraction(1)))
        if money.net < money.reported:
            said = f"{SAID_LATER}; {SAID_ESTIMATE}" if c.estimated else SAID_LATER
        money = replace(money, returned=tuple((item, n, money.back_on) for item, n in returned.items()))
        return OwnMoney(*(getattr(money, f.name) for f in fields(OrderMoney)), said=said)

    # --- what the run puts into its files
    def order_money(self):
        """{(month, platform): [OrderMoney]}"""
        return {(self.month, platform): rows for platform, rows in self._money.items()}

    def figures(self):
        """{(month, platform): cents without GST}"""
        return {(self.month, platform): msa.whole(sum(c.net for c in rows)) for platform, rows in self._compared.items()}

    def months_json(self):
        """The month for `months` of the net sales file, each platform with the name of its file as `source`."""
        return [{**msa.month_json(self.month, platform, self._entry(platform)), "source": SOURCES[platform]} for platform in SOURCES]

    def _entry(self, platform):
        by_day, rows = defaultdict(list), self._compared[platform]
        for c in rows:
            by_day[str(c.day)].append(c)
        now, confirmed = self._mark(rows)
        return {"net_sales": now, "confirmed": confirmed, "count": len(rows), "open": sum(bool(c.still_open) for c in rows),
                "no_reason": sum(c.reason in msa.FAILING for c in rows), "days": {day: self._mark(of_day) for day, of_day in by_day.items()},
                "orders": {c.number: {"day": str(c.day), "net": msa.whole(c.net), "confirmed": c.confirmed, "why": c.still_open} for c in rows}}

    @staticmethod
    def _mark(rows):
        """(cents now, cents as Confirmed or None): Confirmed once no order in it can change."""
        now = msa.whole(sum(c.net for c in rows))
        return now, None if any(c.still_open for c in rows) else now

    def named_missing(self, part):
        """A part of the net sales file that is made of SiteGiant's reports, with this month named as not in it, and why."""
        gone = [{"month": str(self.month), "platform": platform, "why": f"SiteGiant does not have this month: its figures come from {source}", "source": source}
                for platform, source in SOURCES.items()]
        return {**part, "months_missing": [*gone, *part["months_missing"]]}

    def says(self):
        """For the screen: counts and words only."""
        for platform, source in SOURCES.items():
            entry = self._entry(platform)
            yield f"{self.month} {platform}: from {source}, {len(entry['orders'])} orders, {msa.PROVISIONAL if entry['confirmed'] is None else msa.CONFIRMED}"
            for (why, reason), orders in sorted(Counter((c.still_open, c.reason) for c in self._compared[platform]).items()):
                yield f"  {orders:5d}  {reason}{f' (still open: {why})' if why else ''}"


# Every income file by its name as downloaded, and Lazada's also with something before it, as finance names the ones it joins.
INCOME_NAMES = {SHOPEE: ("Income.released*.xlsx",), LAZADA: ("*Income*.csv", "*Income*.xlsx")}


def read_income_files(folder, platform):
    """(the platform's files as one _File or None, [(name, error)] of what could not be used).

    One that cannot be read is left out. The name is "" when it is about all of them, and the error None when there is no file.
    """
    def read(paths):
        return _ShopeeFile(ms.read_shopee(paths, [])) if platform == SHOPEE else _LazadaFile(ms.read_lazada(paths, []))
    try:
        paths = sorted({path for name in INCOME_NAMES[platform] for path in (Path(folder) / platform).glob(name) if not path.name.startswith("~$")})
    except Exception as error:  # the shared drive went away
        return None, [("", error)]
    if not paths:
        return None, [("", None)]
    try:
        return read(paths), []
    except Exception:  # which one is it?
        good, problems = [], []
    for path in paths:
        try:
            read([path])
            good.append(path)
        except Exception as error:
            problems.append((path.name, error))
    try:
        return read(good) if good else None, problems
    except Exception as error:  # each can be read, but they contradict each other
        return None, [*problems, ("", error)]


class ReturnedItems:
    """The items that came back in the orders of SiteGiant's months, as the platforms' own files name them.

    Only for an order of more than one item of which a part came back. Else there is nothing to tell.
    """

    def __init__(self, folder, comparer, booked, nothing_booked, rule, months):
        """`months`: {(month, platform): [OrderMoney]} of SiteGiant. It is left as it is; the attribute `months` has the same with the items."""
        self._comparer, self._rule, self._booked, self._nothing_booked = comparer, rule, booked, nothing_booked
        self.not_read = []  # (name, why) of each file or folder that could not be used
        self._files = {platform: self._read(folder, platform) for platform in SOURCES}
        self._counts = {}  # (month, platform) -> Counter of "part", "named" and "other"
        self.months = {key: self._of_month(key, orders) for key, orders in months.items()}

    def _read(self, folder, platform):
        """The platform's files, or None when there is none. One that cannot be read is left out."""
        file, problems = read_income_files(folder, platform)
        for name, error in problems:
            self._not_used(name or f"the income files of {platform}", "there is none, or the folder cannot be opened" if error is None else error)
        return file

    def _not_used(self, name, why):
        """Keep it for the CHECK line. Whatever is wrong, a damaged file and a fault in this tool alike, no run waits for these files."""
        known = isinstance(why, (str, ms.StatementError))
        self.not_read.append((name, str(why) if known else f"it cannot be read: {type(why).__name__}"))

    def _of_month(self, key, orders):
        count = self._counts[key] = Counter()
        found = []
        for money in orders:
            booked = self._booked.get((money.platform, money.number), self._nothing_booked)
            invoiced = Counter({item_key(item): units for item, (units, _) in msa.goods_of(booked.of("IV")).items()})
            if money.sale - money.net > NOTHING and money.net > NOTHING and len(invoiced) > 1:
                count["part"] += 1
                units, day = self._came_back(money, booked)
                if units and units <= invoiced:
                    listed = Counter()
                    for item, n, _ in money.returned:
                        listed[item_key(item)] += n
                    count["named"] += 1
                    count["other"] += units != listed
                    money = _with_items(money, units, day)
            found.append(money)
        return found

    def _came_back(self, money, booked):
        """(units of each item, the day of the refund) by the platform's file. No units when it does not say, or has another sale or refund than SiteGiant."""
        try:
            return self._by_file(self._files[money.platform], money, booked)
        except ms.StatementError:  # money in a column that never had any
            return Counter(), ""
        except Exception as error:  # amounts that make no sense
            self._not_used(f"{money.platform} order ..{money.number[-4:]}", error)
            return Counter(), ""

    def _by_file(self, file, money, booked):
        order = file and file.order(money.number)
        if not order:
            return Counter(), ""
        c = self._comparer.compare(order, booked, self._rule)
        theirs = self._comparer.money(c)
        if theirs is None or (theirs.sale, theirs.net) != (money.sale, money.net):
            return Counter(), ""
        units = Counter()
        for item, n in file.came_back(c, 1 / self._comparer.ex_gst(Fraction(1))).items():
            units[item_key(item)] += n
        return units, theirs.back_on

    def says(self):
        """For the screen: counts and words only."""
        yield "Items that came back, by the platforms' own files (orders of more than one item that came back in part):"
        for (month, platform), count in sorted(self._counts.items(), key=lambda pair: (str(pair[0][0]), pair[0][1] != SHOPEE)):
            part, named, other = (count[what] for what in ("part", "named", "other"))
            changed = f", {other} of them not as on SiteGiant's return list" if other else ""
            yield f"  {month} {platform}: {part} order{'' if part == 1 else 's'}, {named} named by {SOURCES[platform]}{changed}, {part - named} not known, so as SiteGiant has it"
        for name, why in self.not_read:
            yield f"  CHECK: not used: {name} ({why})"


def _with_items(money, units, day):
    """SiteGiant's order with the units that its refund was for. The list keeps its days, and what else it has is not refunded yet."""
    left, returned = Counter(units), []

    def without_refund(lines):
        for item, n, back in lines:
            refunded = min(n, left[item_key(item)])
            left[item_key(item)] -= refunded
            if refunded:
                returned.append((item, refunded, back))
            if n > refunded:
                yield item, n - refunded, back
    not_named, still_sold = list(without_refund(money.returned)), list(without_refund(money.still_sold))
    if left := +left:  # then the list has another item for this refund, or none
        returned += [(item, n, day) for item, n in left.items()]
        not_named = []
    return replace(money, returned=tuple(returned), still_sold=(*not_named, *still_sold))
