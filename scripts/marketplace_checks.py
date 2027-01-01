"""The checks on Shopee's and Lazada's files: a new fee, a changed rate, a changed file, money that does not fit (#520).

They read the monthly files that a person downloaded (marketplace_month_files.py), SiteGiant's payment reports
(marketplace_sitegiant.py) and a private list of the fee names and rates that a person has looked at. They cover the
month that is asked for and the two before it. Each finding says what is wrong, in which month, on which platform and
how much money it is about, in a file that a page or an email can read.

    python scripts/marketplace_checks.py --month 2026-12 --folder MARKETPLACE_FOLDER --known FILE --sitegiant FILE [...]
                                         [--records PRIVATE_FOLDER] [--out PRIVATE_FILE]

Nothing is repaired: no figure, no list and no downloaded file is changed. A check says OK only when it looked at everything
it promises, and it always says how much that was. What it could not look at is NOT CHECKED with the reason. The file of
--out has order numbers, so it is private; the screen has none.

Exit codes: 0 everything OK, 1 something to look at, 2 not everything was checked, or stopped.
Standard library only, no network. Docs: docs/marketplace_checks.md.
"""

import argparse
import functools
import hashlib
import json
import re
import statistics
import sys
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from fractions import Fraction
from pathlib import Path

import marketplace_month_files as month_files
import marketplace_sitegiant as sg
import marketplace_statements as ms
from marketplace_month_files import LAZADA, NOT_CHECKED, OK, PLATFORMS, SHOPEE, _money, _some, _stretches, _text
from marketplace_sales import EARLIER_MONTHS, ENDED, Month
from marketplace_weekly import _write_json

SCHEMA, KNOWN_SCHEMA = "xb.marketplace_checks.v1", "xb.marketplace_known_fees.v1"
LOOK = "LOOK AT THIS"
SITEGIANT = "SiteGiant"
NEW_FEE, RATE, FILE, ADDS_UP, OPENING, SOURCES, SHARE = (
    "New or renamed fee", "Fee rates", "Changed file", "Adds up", "Balance at the start", "Two sources", "Share of a fee")

# The limits of the accepted plan. They were tried on September to December 2026.
SAME_TIME = timedelta(days=14)  # between the last day of one fee name and the first of another, when it may be the same fee
RATE_SMALLEST = 2000  # cents of the price: below it a rounded cent moves the rate too much
RATE_CENTS, RATE_PART = 10, Fraction(25, 10000)  # a fee is at a rate when it is as near as either: cents, or part of the price
RATE_ORDERS = 5
SETTLED = timedelta(days=40)  # after so many days most fees and returns of an order are booked
SITEGIANT_BEHIND = timedelta(days=2)  # the newest entry in a report of SiteGiant can be so old
# So many days after a day SiteGiant's report has every order of it: Shopee's from the first day, Lazada's only once Lazada booked the price
SITEGIANT_HAS = {SHOPEE: timedelta(days=1), LAZADA: timedelta(days=5)}
SOURCES_ORDERS, SOURCES_CENTS = 5, 2000
WEEKS_BEFORE, WEEK_ORDERS = 6, 20
SHARES = {"affiliate": ("Affiliate commission", Fraction(3, 100), 30000), "shipping": ("Shipping", Fraction(15, 1000), 20000)}  # points, cents

FEES = {"commission": "commission", "payment": "payment fee", "programme": "programme fee"}
# What a fee is a part of: the price less our own vouchers, with Shopee's rebate, without Lazada's share. [Fits every order tried]
SHOPEE_BASE = (ms.SHOPEE_PRICE, "Rebate Provided by Shopee", "Voucher Sponsored by Seller", "Cofund Voucher Sponsored by Seller")
LAZADA_BASE = tuple(column for column in sg.LAZADA_SALE if column not in sg.LAZADA_CO_FUND)
# What a platform books when it pays an order: any column of Shopee's Income sheet, and the price or one of the FEES of Lazada.
SETTLES = {SHOPEE: tuple(ms.SHOPEE_COLUMNS), LAZADA: (ms.ITEM_SOLD, *(charged for charged, _ in sg.LAZADA_NAMED_FEES.values()))}
_DAY = timedelta(days=1)


# ---------------------------------------------------------------------------------------------
# What a check says


@dataclass(frozen=True)
class Finding:
    """One thing to look at. The same `case` in a later run is not new: a new fee has one in each month, with that month's money."""

    case: str
    check: str
    month: str
    platform: str
    title: str
    saw: tuple  # sentences without an order number
    cents: int  # how much money it is about, always plus. None when that is not known
    first: str = None  # days
    last: str = None
    orders: tuple = ()  # their numbers: private


@dataclass(frozen=True)
class Look:
    """What a check saw on one platform in one month."""

    text: str
    findings: list = field(default_factory=list)
    gaps: list = field(default_factory=list)  # what could not be checked


@dataclass(frozen=True)
class Result:
    check: str
    month: str
    platform: str
    status: str
    text: str


# ---------------------------------------------------------------------------------------------
# What the checks read


class KnownFees:
    """The private list of the fee names and the rates that a person has looked at. A name that a reader knows is on it only once it had money."""

    PLACES = BALANCE, PROGRAMMES, COLUMNS, LAZADA_NAMES = "Shopee balance list", "Shopee programme fee", "Shopee income file", "Lazada income report"

    def __init__(self, names, rates):
        self._names = {where: {_name(text) for text in texts} for where, texts in names.items()}
        self._rates = rates  # platform -> fee -> [(from day, (rate, ...))], the newest first

    @classmethod
    def load(cls, path):
        name = Path(path).name
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if raw["schema"] != KNOWN_SCHEMA or set(raw) - {"notes"} != {"schema", "names", "rates"}:
                raise ValueError
            if set(raw["names"]) != set(cls.PLACES) or not all(isinstance(text, str) for texts in raw["names"].values() for text in texts):
                raise ValueError
            if set(raw["rates"]) != set(PLATFORMS) or any(set(fees) != set(FEES) for fees in raw["rates"].values()):
                raise ValueError
            rates = {platform: {fee: sorted(map(cls._rate, steps), reverse=True) for fee, steps in fees.items()} for platform, fees in raw["rates"].items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ms.StatementError(f"{name}: not a list of known fees; compare it with config/marketplace_known_fees.example.json") from None
        return cls(raw["names"], rates)

    @staticmethod
    def _rate(step):
        rates = tuple(Fraction(text) / 100 for text in step["percent"])
        if set(step) != {"from", "percent"} or not rates or not all(isinstance(text, str) for text in step["percent"]) or not all(0 <= rate < 1 for rate in rates):
            raise ValueError
        return date.min if step["from"] is None else date.fromisoformat(step["from"]), rates

    def has(self, where, name):
        return name in self._names[where]

    def rates(self, platform, fee, day):
        """The rates that an order of this day can have. Empty when none is known."""
        return next((rates for start, rates in self._rates[platform][fee] if start <= day), ())


class PlatformFiles:
    """The monthly files of the run: each month by itself, and what all of them say together."""

    def __init__(self, folder, months):
        self._folder, self.months, self._read = folder, months, {}

    def _month(self, month):
        if month not in self._read:
            files = month_files.MonthFolder(self._folder, month)
            self._read[month] = files, files.read()
        return self._read[month]

    def data(self, month):
        return self._month(month)[1]

    def _paths(self, kind, good):
        """Every file of this kind that could be read, each once."""
        return list(dict.fromkeys(path for month in self.months if good(self.data(month)) for path in self._month(month)[0].paths(kind)))

    @functools.cached_property
    def shopee(self):
        """The income files of every month as one ms.Statement, or None."""
        paths = self._paths(month_files.SHOPEE_INCOME, lambda data: isinstance(data.shopee_income, ms.Statement))
        return ms.read_shopee(paths, []) if paths else None

    @functools.cached_property
    def lazada(self):
        """The income reports of every month as one ms.Statement, or None. A fee name that no reader knows stops nothing here."""
        paths = self._paths(month_files.LAZADA_INCOME, lambda data: isinstance(data.lazada_income, ms.Statement))
        return ms.read_lazada(paths, []) if paths else None

    def income(self, platform):
        return self.shopee if platform == SHOPEE else self.lazada

    def income_of(self, platform, month):
        """The income file of one month, or the StatementError that says why it is not there."""
        data = self.data(month)
        return data.shopee_income if platform == SHOPEE else data.lazada_income

    def gaps(self, platform, month):
        """Why the income of this month and of its orders is not here in full or not known, in words."""
        income = self.income_of(platform, month)
        if isinstance(income, ms.StatementError):
            return [str(income)]
        days, gaps = income.missing_days(month.first, month.last), self.unknown(platform, month, of_orders=True)
        return [f"the income {'file' if platform == SHOPEE else 'report'} does not cover {_stretches(days)}", *gaps] if days else gaps

    def unknown(self, platform, month, of_orders=False):
        """What nobody knows on the sheet Adjustment, in words: the lines of this month and, with `of_orders`, those of its orders.

        Lazada's are not here: each is a fee name, so the check of new fees finds it.
        """
        if platform != SHOPEE or not self.shopee:
            return []
        ours = lambda line: of_orders and line.number and self.month_of(SHOPEE, self.shopee.orders[line.number]) == month  # noqa: E731
        lines = [line for line in self.shopee.unknown if Month.of(line.day) == month or ours(line)]
        names = sorted({_words(line.name) or "without a name" for line in lines})
        return [f"the sheet Adjustment has {len(lines)} line{'' if len(lines) == 1 else 's'} that nobody knows: {', '.join(month_files._first(names))}"] if lines else []

    def month_of(self, platform, order):
        """The month in which an order counts: the one it was made in. For an order from before the run that is the last month of the run
        in which the platform paid it, else no run sees an order that is paid late. None when that was before the run too."""
        if order.created >= self.months[0].first:
            return Month.of(order.created)
        return max((month for line in order.lines if line.name in SETTLES[platform] and (month := Month.of(line.day)) in self.months), key=lambda month: month.first, default=None)

    def balances(self, platform, month):
        """The balance lists that have a day of this month, or the StatementError that says why there is none."""
        data = self.data(month)
        return data.shopee_balances if platform == SHOPEE else data.lazada_balances

    def ledger(self, platform, month):
        return month_files.MonthCheck.ledger(self.balances(platform, month))

    @functools.cached_property
    def shopee_lines(self):
        """Every line of Shopee's balance lists."""
        lists = [data.shopee_balances for data in map(self.data, self.months) if isinstance(data.shopee_balances, list)]
        return month_files.Ledger([balance for balances in lists for balance in balances]).lines


class SiteGiant:
    """SiteGiant's payment reports of the last months, as one export visit gives them."""

    def __init__(self, paths):
        self.problem, self._orders = None, {platform: [] for platform in PLATFORMS}
        try:
            if not paths:
                raise ms.StatementError("SiteGiant's payment reports were not given")
            for order in sg.SiteGiantFiles(paths, ()).read().orders.values():
                self._orders[order.platform].append(order)
        except ms.StatementError as error:
            self.problem = error.with_traceback(None)  # else the open workbook stays open with it

    def orders(self, platform, month=None):
        return [order for order in self._orders[platform] if month is None or Month.of(order.day) == month]

    def need(self, platform, month=None):
        """Stop when the orders are not there."""
        if self.problem:
            raise ms.StatementError(f"SiteGiant: {self.problem}")
        if not self.orders(platform, month):
            raise ms.StatementError("SiteGiant's payment report of this month was not given")

    def gaps(self, platform, month):
        """Why the orders of this month are not here in full, in words."""
        try:
            self.need(platform, month)
        except ms.StatementError as error:
            return [str(error)]
        read_on = self.read_on(platform, month)
        if self.has_day(platform, month.last, read_on):
            return []
        made = f"SiteGiant's report was made on {_text(read_on)}"
        if read_on <= month.last:
            return [f"{made}, before the month was over"]
        return [f"{made}. It can lack orders of this month until it is made on {_text(month.last + SITEGIANT_HAS[platform])} or later"]

    @staticmethod
    def has_day(platform, day, read_on):
        """Whether a report that was made on `read_on` has every order of this day."""
        return read_on >= day + SITEGIANT_HAS[platform]

    def read_on(self, platform, month):
        """The day of the newest report that has orders of this month. None when there is none."""
        return max((order.exported for order in self.orders(platform, month)), default=None)

    @staticmethod
    def waits(order):
        """Whether its payout and fees are still to come. The report has the order's total from the first day, so that says nothing.
        A cancelled or lost order never gets any."""
        return not (order.payout or order.fees or order.refund) and order.status.casefold() not in ENDED


@dataclass(frozen=True)
class Sources:
    files: PlatformFiles
    sitegiant: SiteGiant
    known: KnownFees
    records: Path  # what earlier readings of marketplace_month_files.py kept, or None


# ---------------------------------------------------------------------------------------------
# The checks


class Check(ABC):
    name = ""

    def __init__(self, sources):
        self._files, self._sitegiant, self._known, self._records = sources.files, sources.sitegiant, sources.known, sources.records

    @abstractmethod
    def look(self, platform, month):
        """A Look. A StatementError says why nothing could be checked."""

    def _finding(self, platform, month, what, title, saw, cents, days=(), orders=()):
        return Finding(f"{self.name}|{platform}|{what}", self.name, str(month), platform, title, tuple(saw), cents,
                       str(min(days)) if days else None, str(max(days)) if days else None, tuple(sorted(set(orders))))


class NewFee(Check):
    """A charge with a name that is not on the private list. Month names, dates and numbers in the name do not count.

    Also a name that the readers know: one that gets money for the first time is a new charge like any other.
    """

    name = NEW_FEE

    def look(self, platform, month):
        findings, gaps, seen = [], [], 0
        places = ((KnownFees.BALANCE, self._balance), (KnownFees.COLUMNS, self._columns), (KnownFees.PROGRAMMES, self._programmes)) if platform == SHOPEE else ((KnownFees.LAZADA_NAMES, self._lazada),)
        for where, read in places:
            try:
                lines, here, problems = read(month)
            except ms.StatementError as error:
                gaps.append(str(error))
                continue
            gaps += problems
            by_name = {}
            for line in here:
                if line.cents:
                    by_name.setdefault(_name(line.name), []).append(line)
            seen += len(by_name)
            findings += [self._new(platform, month, where, name, charged, lines) for name, charged in sorted(by_name.items()) if not self._known.has(where, name)]
        if not seen and not gaps:
            gaps.append("the files have no charge in this month")
        count = f"{seen} name{'' if seen == 1 else 's'} with money"
        return Look(f"{count}, {len(findings)} of them not on the list" if findings else f"{count}, all known", findings, list(dict.fromkeys(gaps)))

    @staticmethod
    def _booked(lines, month):
        return [line for line in lines if Month.of(line.day) == month]

    def _balance(self, month):
        """(lines of the run, those of this month, what could not be read) of the money beside the order income."""
        ledger = self._files.ledger(SHOPEE, month)
        month_files.MonthCheck.need(ledger)
        lines = [ms.FeeLine(line.day, self._without_reason(line.text), line.cents, line.number) for line in self._files.shopee_lines if line.what != ms.INCOME]
        days = ms.missing_days(ledger.periods, month.first, month.last)
        return lines, self._booked(lines, month), [*([f"the balance list does not cover {_stretches(days)}"] if days else []), *([str(ledger.problem)] if ledger.problem else [])]

    @staticmethod
    def _without_reason(text):
        """What Shopee books after a payout has the reason behind its name. The name is the part that the reader knows."""
        words = _name(text)
        return next((_words(start) for start in ms.BALANCE_ADJUSTMENTS if words[:len(_name(start))] == _name(start)), text)

    def _columns(self, month):
        """The same for the columns of the income file."""
        gaps = self._files.gaps(SHOPEE, month)
        month_files.MonthCheck.need(self._files.income_of(SHOPEE, month))
        lines = [ms.FeeLine(line.day, line.name, line.cents, order.number) for order in self._files.shopee.orders.values() for line in order.lines if line.name in ms.SHOPEE_COLUMNS]
        return lines, self._booked(lines, month), gaps

    def _programmes(self, month):
        """The same for the parts of the service fee. They have the day of their order."""
        gaps = self._files.gaps(SHOPEE, month)
        month_files.MonthCheck.need(self._files.income_of(SHOPEE, month))
        lines, orders, parts = self._files.shopee.programmes, self._files.shopee.orders, Counter()
        for line in lines:
            parts[line.number] += line.cents
        unnamed = [order for order in orders.values() if any(Month.of(line.day) == month for line in order.lines) and sum(line.cents for line in order.named(ms.SHOPEE_FEES["programme"])) != parts[order.number]]
        if unnamed:
            gaps.append(f"the sheet {ms.SHOPEE_PROGRAMMES} does not name the whole programme fee of {_orders(len(unnamed))}")
        return lines, [line for line in lines if self._files.month_of(SHOPEE, orders[line.number]) == month], gaps

    def _lazada(self, month):
        gaps = self._files.gaps(LAZADA, month)
        month_files.MonthCheck.need(self._files.income_of(LAZADA, month))
        report = self._files.lazada
        lines = [*report.shop_lines, *(ms.FeeLine(line.day, line.name, line.cents, order.number) for order in report.orders.values() for line in order.lines)]
        return lines, self._booked(lines, month), gaps

    def _new(self, platform, month, where, name, here, lines):
        charged = [line for line in lines if line.cents and _name(line.name) == name]
        first, cents, orders = min(line.day for line in charged), sum(line.cents for line in here), {line.number for line in here if line.number}
        shown = _words(charged[0].name)
        on = f" on {_orders(len(orders))}" if orders else ""
        saw = [f'{platform} booked "{shown}" in these files since {_text(first)}. In {_month(month)}: {_money(cents)}{on}']
        if old := self._stopped(name, first, lines):
            saw.append(f'"{old[1]}" was there for the last time on {_text(old[0])}, so this is probably its new name')
        elif first == min(line.day for line in lines):
            saw.append("The files begin on that day, so the name can be older")
        else:
            saw.append("No other name stopped at the same time, so it is probably new and not renamed")
        return self._finding(platform, month, f"{where}|{shown.casefold()}", f"New fee on {platform}: {shown}", saw, abs(cents), [line.day for line in here], orders)

    @staticmethod
    def _stopped(name, first, lines):
        """(the last day of another name, that name) when that one ended within two weeks of `first` and has been silent for longer than ever before."""
        days, end = {}, max(line.day for line in lines)
        for line in lines:
            if line.cents and _name(line.name) != name:
                days.setdefault(_words(line.name), set()).add(line.day)
        ended = []
        for other, seen in days.items():
            seen = sorted(seen)
            longest = max((later - earlier for earlier, later in zip(seen, seen[1:])), default=None)
            if longest and abs(seen[-1] - first) <= SAME_TIME and end - seen[-1] > longest:
                ended.append((-len({*name} & {*_name(other)}), abs(seen[-1] - first), seen[-1], other))  # the most alike, then the nearest
        return min(ended)[2:] if ended else None


@dataclass(frozen=True)
class Charged:
    """What one order, or one item of it, was charged. Fees are plus amounts."""

    number: str
    day: date
    base: int
    fees: dict


REFUND, SMALL, GONE, WAITS, NO_PRICE = "refund", "small", "cancelled or lost", "no fees yet", "no price"


@dataclass(frozen=True)
class Seen:
    """What the check of the rates does with one order: every order has one."""

    number: str
    day: date
    source: str  # the platform or SITEGIANT
    parts: tuple = ()  # each Charged that is compared
    why: str = None  # why nothing of it is compared, one of the words above
    small: int = 0  # items that are too small, in an order that is compared
    price: int = 0  # how much of its price the source has, before any discount


@dataclass(frozen=True)
class Miss:
    """A fee that is at none of the known rates."""

    number: str
    day: date
    percent: Fraction
    nearest: Fraction
    cents: int  # more than the nearest known rate gives; minus when it is less


class Rates(Check):
    """Each fee divided by the price. SiteGiant has the fees too, so most orders are compared before the platform's files are there."""

    name = RATE

    def look(self, platform, month):
        orders = [one for one in self._every_order(platform) if self._month(platform, one) == month]
        compared, why = [one for one in orders if one.parts], Counter(one.why for one in orders)
        parts = [f"{count} from {says}" for source, says in ((platform, f"{platform}'s file"), (SITEGIANT, SITEGIANT)) if (count := sum(one.source == source for one in compared))]
        text = f"{_orders(len(compared))} compared{': ' if parts else ''}{', '.join(parts)}"
        small = sum(one.small for one in compared)
        for count, says in ((small, f"item{'' if small == 1 else 's'} under {_money(RATE_SMALLEST)} not compared"), (why[SMALL], f"under {_money(RATE_SMALLEST)} not compared"),
                            (why[REFUND], "with a refund not compared"), (why[GONE], GONE)):
            text += f"; {count} {says}" if count else ""
        findings, gaps = [], [*self._files.gaps(platform, month), *self._sitegiant.gaps(platform, month)]
        if why[WAITS]:
            gaps.append(f"{_orders(why[WAITS])} {'has' if why[WAITS] == 1 else 'have'} no fees yet")
        if why[NO_PRICE]:
            gaps.append(f"no file has the price of {_orders(why[NO_PRICE])}")
        if not compared and not gaps:
            gaps.append("no order of this month can be compared")
        for fee, says in FEES.items():
            missed, unknown = self._missed(platform, fee)
            if none := {one.number for one in unknown if self._month(platform, one) == month}:
                gaps.append(f"no rate is known for the {says} of {_orders(len(none))}")
            here = [miss for miss in missed if self._month(platform, miss) == month]
            if not here:
                continue
            if len({miss.number for miss in missed}) < RATE_ORDERS:
                text += f"; the {says} of {_orders(len({miss.number for miss in here}))} is at no known rate, fewer than the limit of {RATE_ORDERS}"
                continue
            findings += [self._new_rate(platform, month, fee, misses) for higher in (True, False) if (misses := [miss for miss in here if (miss.cents > 0) == higher])]
        return Look(text, findings, gaps)

    def _new_rate(self, platform, month, fee, misses):
        seen = Counter(_percent(miss.percent) for miss in misses).most_common(1)[0][0]
        nearest = Counter(_percent(miss.nearest, 2) for miss in misses).most_common(1)[0][0]
        orders, days, cents = {miss.number for miss in misses}, [miss.day for miss in misses], sum(miss.cents for miss in misses)
        more = cents > 0
        saw = [f"{_orders(len(orders))} from {_text(min(days))} to {_text(max(days))} were charged {seen}. The nearest rate we know is {nearest}",
               f"That is {_money(abs(cents))} too much, or a new rate" if more else f"That is {_money(abs(cents))} less than expected: a new rate, or the most that one item can be charged"]
        return self._finding(platform, month, f"{fee}|{'more' if more else 'less'}|{seen}", f"{platform} charges a {FEES[fee]} we do not know: {seen}", saw, abs(cents), days, orders)

    def _month(self, platform, one):
        """The month in which a Seen, a Charged or a Miss counts. An order from before the run is only of interest when the platform's own files have it."""
        statement = self._files.income(platform)
        own = statement.orders.get(one.number) if statement and one.day < self._files.months[0].first else None
        return self._files.month_of(platform, own) if own else Month.of(one.day)

    @functools.cache
    def _missed(self, platform, fee):
        """(every Miss of the run, what was charged on days for which no rate is known)."""
        missed, unknown = [], []
        for one in (part for order in self._every_order(platform) for part in order.parts):
            rates, charged = self._known.rates(platform, fee, one.day), one.fees[fee]
            if not rates:
                unknown.append(one)
                continue
            nearest = min(rates, key=lambda rate: abs(charged - rate * one.base))
            if abs(charged - nearest * one.base) > max(RATE_CENTS, RATE_PART * one.base):
                missed.append(Miss(one.number, one.day, Fraction(charged, one.base), nearest, round(charged - nearest * one.base)))
        return missed, unknown

    @functools.cache
    def _every_order(self, platform):
        """[Seen] of every order that the platform's file or SiteGiant has.

        The platform's own amounts count. When its files have less of the price than SiteGiant, such as an order with only a late
        fee in them, the rest is in a file that is not here, and SiteGiant's order counts.
        """
        statement, found = self._files.income(platform), []
        own, theirs = statement.orders if statement else {}, {order.number: order for order in self._sitegiant.orders(platform)}
        for number in sorted(own.keys() | theirs.keys()):
            seen = (self._of_shopee if platform == SHOPEE else self._of_lazada)(own[number]) if number in own else None
            if number in theirs and (seen is None or seen.why == NO_PRICE or seen.price < theirs[number].list_price):
                other = self._of_sitegiant(theirs[number])
                seen = other if other.parts or seen is None or seen.why == NO_PRICE else seen
            found.append(seen)
        return found

    @staticmethod
    def _seen(order, day, source, charged, price=0):
        """The Seen of an order with a price: [(base, fees)] of the whole of it, or of each item."""
        parts = tuple(Charged(order.number, day, base, fees) for base, fees in charged if base >= RATE_SMALLEST)
        return Seen(order.number, day, source, parts, None if parts else SMALL, len(charged) - len(parts) if parts else 0, price)

    def _of_sitegiant(self, order):
        """SiteGiant's net sale of a Shopee order is the price that its fees are taken from."""
        if order.refund or not order.fees:
            return Seen(order.number, order.day, SITEGIANT, why=REFUND if order.refund else GONE if order.status.casefold() in ENDED else WAITS)
        base = order.net_sale if order.platform == SHOPEE else sum(cents for column, cents in order.lines if column in LAZADA_BASE)
        return self._seen(order, order.day, SITEGIANT, [(base, {fee: getattr(order, fee) for fee in FEES})])

    def _of_shopee(self, order):
        total = lambda *names: sum(line.cents for line in order.named(*names))  # noqa: E731
        if order.named(ms.SHOPEE_REFUND) or not total(ms.SHOPEE_PRICE):  # after a refund Shopee works its fees out again
            return Seen(order.number, order.created, SHOPEE, why=REFUND if order.named(ms.SHOPEE_REFUND) else NO_PRICE)
        return self._seen(order, order.created, SHOPEE, [(total(*SHOPEE_BASE), {fee: -total(name) for fee, name in ms.SHOPEE_FEES.items()})])

    def _of_lazada(self, order):
        """Item by item. An item that came back is left out, the others are not."""
        items, total = {}, lambda lines, names: sum(line.cents for line in lines if line.name in names)
        for line in order.lines:
            items.setdefault(line.line_id, []).append(line)
        sold = [lines for lines in items.values() if total(lines, (ms.ITEM_SOLD,))]
        kept = [(total(lines, LAZADA_BASE), {fee: -total(lines, names) for fee, names in sg.LAZADA_NAMED_FEES.items()}) for lines in sold if not any(line.kind == ms.RETURN for line in lines)]
        price = sum(total(lines, (ms.ITEM_SOLD,)) for lines in sold)
        if not kept:
            return Seen(order.number, order.created, LAZADA, why=REFUND if sold else NO_PRICE, price=price)
        return self._seen(order, order.created, LAZADA, kept, price)


class ChangedFile(Check):
    """A sheet or a column that is new or gone, and a day that says something else than in an earlier reading."""

    name = FILE

    def look(self, platform, month):
        if platform == SITEGIANT:
            return self._sitegiant_files(month)
        data, changes, gaps, read = self._files.data(month), [], [], 0
        for part in (data.shopee_statement, data.shopee_income, data.shopee_balances) if platform == SHOPEE else (data.lazada_income, data.lazada_balances):
            if isinstance(part, ms.ChangedFile):
                changes.append(str(part))
            elif isinstance(part, ms.StatementError):
                gaps.append(str(part))
            else:
                read += 1
                changes += getattr(part, "changed", ())
        same, days = 0, {}
        if self._records is None:
            gaps.append("the folder with the earlier readings was not given, so the days are not compared")
        elif not (kept := month_files.kept_records(self._records, month)):
            gaps.append("no earlier reading of this month to compare with")
        else:
            days, same, problems = self._other_days(platform, month, kept)
            changes += [f"{what}, {_text(day)}: {_money(before)} in an earlier reading, {_money(now)} now" for (what, day), (before, now) in sorted(days.items())]
            gaps += problems
        text = f"{read} file{'' if read == 1 else 's'} {'read' if changes else 'as always'}" if read else "no file could be read"
        text += f", {_days(same)} as in an earlier reading" if same else ""
        if not changes:
            return Look(text, gaps=gaps)
        cents = sum(abs(before - now) for before, now in days.values()) if days else None
        return Look(f"{text}, {len(changes)} change{'' if len(changes) == 1 else 's'}", [self._changed(platform, month, changes, cents, [day for _, day in days])], gaps)

    def _sitegiant_files(self, month):
        """The reports of every month of the run: they are read together."""
        problem = self._sitegiant.problem
        if isinstance(problem, ms.ChangedFile):
            return Look("1 change", [self._changed(SITEGIANT, month, [str(problem)], None, [])])
        if problem:
            raise problem
        gaps = [f"no payment report of {platform} for {_month(one)}" for platform in PLATFORMS for one in self._files.months if not self._sitegiant.orders(platform, one)]
        return Look(f"{_orders(sum(len(self._sitegiant.orders(platform)) for platform in PLATFORMS))} in the payment reports, columns as always", gaps=gaps)

    def _changed(self, platform, month, changes, cents, days):
        what = hashlib.sha256("\n".join(changes).encode("utf-8")).hexdigest()[:12]
        return self._finding(platform, month, f"{month}|{what}", f"{platform} changed a file", month_files._first(changes), cents, days)

    def _other_days(self, platform, month, kept):
        """({(what, day): (cents in the newest earlier reading that differs, cents now)}, on how many days nothing differs, what could not be compared).

        An earlier reading counts for the days that it had in full. A day that no reading had is not compared, and is said.
        """
        now, found, compared, gaps = self._by_day(month_files.Record.of(month_files.MonthCheck(month, self._files.data(month))), platform), {}, set(), []
        listed = self._files.ledger(platform, month) if platform == SHOPEE else self._files.income_of(platform, month)
        if isinstance(listed, ms.StatementError):  # no file is not a file without money
            now[self._list_name(platform)] = None, ()
        for _, record in sorted(kept.items()):
            lists = record.read_lists()
            for what, (before, whole) in self._by_day(record, platform).items():
                if now[what][0] is None or what not in lists:  # what is left of a list that was refused is no day in full
                    continue
                compared |= {(what, day) for day in whole}
                found.update({(what, day): (before[day], now[what][0][day]) for day in whole if before[day] != now[what][0][day]})
        for what, (days, _) in now.items():
            if days is None:
                gaps.append(f"{what} cannot be read now")
            elif new := sorted(day for day in days if (what, day) not in compared):
                gaps.append(f"no earlier reading has {_days(len(new))} of {what}, {_text(new[0])}{f' to {_text(new[-1])}' if len(new) > 1 else ''}")
        return found, len({day for _, day in compared} - {day for _, day in found}), gaps

    @staticmethod
    def _list_name(platform):
        return month_files.SHOPEE_DAYS if platform == SHOPEE else month_files.SETTLED_DAYS

    @classmethod
    def _by_day(cls, record, platform):
        """{what: (its cents by day or None when it could not be read, the days that are there in full)}.

        A file can be saved before its last day is over. So that day counts only when the total of the month was proven.
        """
        proven = any((where, name, status) == (platform, month_files.PROOF[platform], OK) for where, name, status, _ in record.checks)
        listed, taken = Counter(), Counter()
        name = cls._list_name(platform)
        for day, cents in record.days.get(name, {}).items():
            listed[date.fromisoformat(day)] += cents
        for row, times in record.withdrawals().items():
            if row.platform == platform:
                taken[date.fromisoformat(row.day)] += row.cents * times
        whole = lambda days: set(days) if proven else set(days) - {max(days, default=None)}  # noqa: E731
        both = platform == SHOPEE  # one list has the order income and the withdrawals, so a day of either is there for both
        return {name: (listed, whole(listed.keys() | taken.keys() if both else listed.keys())),
                f"{platform} withdrawals": (taken if platform in record.platforms() else None, whole(listed.keys() | taken.keys() if both else taken.keys()))}


class AddsUp(Check):
    """The checks of the month's total, from marketplace_month_files.py."""

    name = ADDS_UP

    def look(self, platform, month):
        checks = [check for check in month_files.MonthCheck(month, self._files.data(month)).checks if check.platform == platform]
        wrong = [check for check in checks if check.status == month_files.DIFFERENT]
        gaps = [f"{check.name}: {check.text}" for check in checks if check.status == NOT_CHECKED]
        gaps += self._files.unknown(platform, month)
        text = f"{sum(check.status == OK for check in checks)} of {len(checks)} checks of the month are OK"
        if not wrong:
            return Look(text, gaps=gaps)
        saw = [f"{check.name}: {check.text}" for check in wrong]
        return Look(text, [self._finding(platform, month, str(month), f"{platform}, {_month(month)}: the files do not add up", saw, next((c.cents for c in wrong if c.cents is not None), None))], gaps)


class Opening(Check):
    """A month starts with the balance that the month before ended with, also when the two are in two files."""

    name = OPENING

    def look(self, platform, month):
        month_files.MonthCheck.need(*(self._files.ledger(platform, one) for one in (month.before, month)))
        ended = self._balance(platform, month.before, month.before.first, month.before.last, month.first, min)
        starts = self._balance(platform, month, month.first, month.first, month.first, max)
        if ended == starts:
            return Look(f"{_money(starts)}, as {_month(month.before)} ended")
        saw = [f"{_text(month.before.last)} ended with {_money(ended)} in the balance list of {_month(month.before)}. {_text(month.first)} starts with {_money(starts)} in the one of {_month(month)}",
               "A line is missing in one of the two lists, or one was saved before the day was over"]
        return Look("not the balance that the month before ended with",
                    [self._finding(platform, month, str(month), f"{platform}, {_month(month)}: the balance does not start where {_month(month.before)} ended", saw, abs(ended - starts), [month.first])])

    def _balance(self, platform, month, first, last, at, which):
        """The balance as the day `at` begins, in one list of this month. A list often starts some days before its month, so two of them
        can have that day: `which` takes the one that began first (min) or last (max). Both in one row would hide the difference."""
        lists = [one for one in self._files.balances(platform, month) if any(line.after is not None for line in one.entries)]
        if not lists:
            raise ms.StatementError("the balance list does not show the balance after each line")
        if gaps := ms.missing_days([one.period for one in lists], first, last):
            raise ms.StatementError(f"the balance list does not cover {_stretches(gaps)}")
        ledger = month_files.Ledger([which((one for one in lists if one.period[0] <= last <= one.period[1]), key=lambda one: one.period)])
        balance = ledger.balance_before(at) if which is min else ledger.balance_from(at)
        if balance is None:
            raise ms.StatementError("the balance list does not show the balance after each line")
        return balance


class TwoSources(Check):
    """What an order paid out, in the platform's own files and in SiteGiant's report."""

    name = SOURCES

    def look(self, platform, month):
        statement, gaps = self._files.income(platform), [*self._files.gaps(platform, month), *self._sitegiant.gaps(platform, month)]
        if statement is None or not self._sitegiant.orders(platform, month):
            raise ms.StatementError("; ".join(gaps))
        listed = {order.number: order for order in self._sitegiant.orders(platform)}
        months = {**{number: order.created for number, order in statement.orders.items()}, **{number: order.day for number, order in listed.items()}}
        missing = self._missing(statement, min(months.values()), max(order.exported for order in listed.values()))
        same, why, differ, names = 0, Counter(), {}, Counter()
        for number in sorted(number for number, day in months.items() if Month.of(day) == month):
            own, theirs, day = statement.orders.get(number), listed.get(number), months[number]
            if own is None and not theirs.payout:
                why["waits" if self._sitegiant.waits(theirs) else "nothing"] += 1
                continue
            read_on = theirs.exported if theirs else self._sitegiant.read_on(platform, month)  # each order has the day of its own report
            if read_on - day < SETTLED:
                why["young"] += 1
                continue
            # Without the platform's part nobody knows when it is paid. It can be any day until the report.
            until = theirs.last_entry if theirs and theirs.last_entry else own.last if own else read_on
            if any(start <= until and end >= day for start, end in missing) or own and own.last > read_on - SITEGIANT_BEHIND:
                why["open"] += 1
                continue
            cents, fees = self._difference(platform, own, theirs)
            if cents:
                differ[number] = cents
                names.update(fees)
            else:
                same += 1
        if why["waits"]:
            gaps.append(f"{_orders(why['waits'])} {'has' if why['waits'] == 1 else 'have'} no payout yet")
        if why["young"]:
            gaps.append(f"{_orders(why['young'])} {'was' if why['young'] == 1 else 'were'} less than {SETTLED.days} days old in SiteGiant's report")
        if why["open"]:
            gaps.append(f"for {_orders(why['open'])} the files do not cover the days")
        if not same and not differ:
            gaps.insert(0, "no order of this month can be compared yet")
        text, cents = f"{_orders(same)} the same in both", sum(map(abs, differ.values()))
        nothing = f"; {why['nothing']} cancelled or returned without a payout" if why["nothing"] else ""
        if not differ:
            return Look(text + nothing, gaps=gaps)
        text += f", {_orders(len(differ))} not, {_money(cents)}"
        if len(differ) < SOURCES_ORDERS and cents < SOURCES_CENTS:
            return Look(f"{text}, less than the limit of {SOURCES_ORDERS} orders or {_money(SOURCES_CENTS)}{nothing}", gaps=gaps)
        total = sum(differ.values())
        saw = [f"{_orders(len(differ))}: {platform} paid out {_money(abs(total))} {'less' if total < 0 else 'more'} than SiteGiant shows"]
        if names:
            saw.append(f"The difference by name: {_some([f'{name} {_money(amount)}' for name, amount in sorted(names.items(), key=lambda one: one[1]) if amount])}")
        return Look(text + nothing, [self._finding(platform, month, str(month), f"{platform}, {_month(month)}: SiteGiant and {platform} disagree", saw, cents, [months[number] for number in differ], differ)], gaps)

    @staticmethod
    def _missing(statement, first, last):
        """The stretches of days that no file covers. Lazada may have some quiet days in a row, but not before its first file or after its last:
        so they are looked for over the whole time and a little more, never over the few days of one order."""
        more = statement.quiet_days * _DAY
        return statement.missing_days(first - more, last + more)

    @staticmethod
    def _difference(platform, own, theirs):
        """(what the platform paid out more than SiteGiant shows, by fee name where both use the same names)."""
        shown = theirs.payout if theirs else 0
        if platform == LAZADA:
            names = Counter()
            for line in own.lines if own else ():
                names[line.name] += line.cents
            names.subtract(dict(theirs.lines) if theirs else {})
            return (own.total() if own else 0) - shown, names
        released = sum(line.cents for line in own.lines if line.name in ms.SHOPEE_COLUMNS) if own else 0
        # SiteGiant shows some of what Shopee books after the payout, such as the handling fee, and not the rest. Each is a known reason.
        can_be = {released}
        for line in own.lines if own else ():
            if line.name not in ms.SHOPEE_COLUMNS:
                can_be |= {cents + line.cents for cents in can_be}
        return 0 if shown in can_be else released - shown, {}


class Share(Check):
    """How much of the sales of a whole week a fee took, against the six weeks before. Only a rise counts."""

    name = SHARE

    def look(self, platform, month):
        self._sitegiant.need(platform, month)
        weeks, findings, count, waiting = self._weeks(platform), [], Counter(), 0
        for monday in self._mondays(month):
            sunday = monday + 6 * _DAY
            if monday not in weeks:
                count["cut"] += 1
                continue
            orders = weeks[monday]
            waits = sum(map(self._sitegiant.waits, orders)) if len(orders) >= WEEK_ORDERS else 0
            waiting += waits
            before = [one for one in weeks if one < monday and self._enough(weeks[one])][-WEEKS_BEFORE:]
            if not self._enough(orders):
                count["few"] += not waits
            elif len(before) < WEEKS_BEFORE or any(before[0] + n * 7 * _DAY not in weeks for n in range((monday - before[0]).days // 7)):
                count["early"] += 1
            else:
                count["judged"] += 1
                findings += self._jumps(platform, month, monday, sunday, orders, [weeks[one] for one in before])
        gaps = [f"{_weeks(count[why])} {says}" for why, says in (("early", f"without {WEEKS_BEFORE} weeks before"), ("cut", "that SiteGiant's reports do not have in full")) if count[why]]
        gaps += self._sitegiant.gaps(platform, month)
        if waiting:
            gaps.append(f"{_orders(waiting)} of these weeks {'has' if waiting == 1 else 'have'} no payout yet")
        if not count["judged"] and not gaps:
            gaps.append(f"no whole week with {WEEK_ORDERS} orders")
        text = f"{count['judged']} whole week{'' if count['judged'] == 1 else 's'} compared"
        return Look(text + (f"; {count['few']} with too few orders not compared" if count["few"] else ""), findings, gaps)

    def _jumps(self, platform, month, monday, sunday, orders, before):
        findings = []
        for cost, (says, points, least) in SHARES.items():
            usual, share = statistics.median(self._share(week, cost) for week in before), self._share(orders, cost)
            more = round((share - usual) * sum(order.net_sale for order in orders))
            if share - usual >= points and more >= least:
                saw = [f"{says} was {_percent(share)} of sales from {_text(monday)} to {_text(sunday)}, usually {_percent(usual)}", f"That is {_money(more)} more in one week"]
                findings.append(self._finding(platform, month, f"{cost}|{monday}", f"{platform}: {says.lower()} jumped", saw, more, [monday, sunday]))
        return findings

    @staticmethod
    def _mondays(month):
        """The Monday of every week that ends in this month."""
        days = (month.first + n * _DAY for n in range((month.last - month.first).days + 1))
        return [day - 6 * _DAY for day in days if day.weekday() == 6]

    def _weeks(self, platform):
        """{Monday: its orders} of every week that SiteGiant's reports have in full, the oldest first: each day is in a report that was made late enough."""
        orders, weeks, reports = self._sitegiant.orders(platform), {}, {}
        for order in orders:
            weeks.setdefault(order.day - order.day.weekday() * _DAY, []).append(order)
            reports[Month.of(order.day)] = max(order.exported, reports.get(Month.of(order.day), order.exported))
        first, last = min(weeks), max(reports.values())
        mondays = (first + n * 7 * _DAY for n in range((last - first).days // 7 + 1))
        whole = lambda day: self._sitegiant.has_day(platform, day, reports.get(Month.of(day), day))  # noqa: E731
        return {monday: weeks.get(monday, []) for monday in mondays if all(whole(monday + n * _DAY) for n in range(7))}

    @staticmethod
    def _enough(orders):
        return len(orders) >= WEEK_ORDERS and sum(order.net_sale for order in orders) > 0

    @staticmethod
    def _share(orders, cost):
        return Fraction(sum(getattr(order, cost) for order in orders), sum(order.net_sale for order in orders))


CHECKS = (NewFee, Rates, ChangedFile, AddsUp, Opening, TwoSources, Share)


class Run:
    """Every check for every month and platform."""

    def __init__(self, sources):
        self.results, self.findings = [], []
        checks = [check(sources) for check in CHECKS]
        months = sources.files.months
        for month in months:
            for platform in PLATFORMS:
                for check in checks:
                    self._run(check, platform, month)
        self._run(next(check for check in checks if check.name == FILE), SITEGIANT, months[-1])

    def _run(self, check, platform, month):
        try:
            look = check.look(platform, month)
        except ms.StatementError as error:
            look = Look("", gaps=[str(error)])
        status = LOOK if look.findings else NOT_CHECKED if look.gaps else OK
        text = "; ".join(filter(None, (look.text, look.gaps and f"not checked: {'; '.join(look.gaps)}")))
        self.results.append(Result(check.name, str(month), platform, status, text))
        self.findings += look.findings

    @property
    def exit_code(self):
        found = {result.status for result in self.results}
        return 1 if LOOK in found else 2 if NOT_CHECKED in found else 0

    def dump(self, months, made_at):
        return {"schema": SCHEMA, "made_at": f"{made_at:%Y-%m-%dT%H:%M:%S}", "months": list(map(str, months)),
                "results": [vars(result) for result in self.results], "findings": [vars(finding) for finding in self.findings]}

    def screen(self):
        place = None
        for result in self.results:
            if place != (result.month, result.platform):
                place = result.month, result.platform
                yield f"{_month(Month.parse(result.month))}, {result.platform}"
            yield f"  {result.status:<12} {result.check}: {result.text}"
            for finding in self.findings:
                if (finding.check, finding.month, finding.platform) == (result.check, result.month, result.platform):
                    yield f"    {finding.title} ({'amount not known' if finding.cents is None else _money(finding.cents)})"
                    yield from (f"      {text}" for text in finding.saw)


# ---------------------------------------------------------------------------------------------
# Words

_MONTH_WORDS = {f"{date(2000, n, 1):{style}}".casefold() for n in range(1, 13) for style in ("%b", "%B")} | {"sept"}


def _words(text):
    """A fee's name without month names, dates and numbers. A rate (5%) and a cap ($30) are part of the name."""
    words = (word.strip("'\"()[]{};:,.#-/&+") for word in text.split())
    return " ".join(word for word in words if word and word.casefold() not in _MONTH_WORDS and (not re.search(r"\d", word) or re.search(r"[%$]", word)))


def _name(text):
    """What makes two names the same: their words, whatever the capitals are."""
    return tuple(_words(text).casefold().split())


def _orders(count):
    return f"{count} order{'' if count == 1 else 's'}"


def _days(count):
    return f"{count} day{'' if count == 1 else 's'}"


def _weeks(count):
    return f"{count} week{'' if count == 1 else 's'}"


def _month(month):
    return f"{month.first:%B %Y}"


def _percent(part, digits=1):
    return f"{float(part * 100):.{digits}f}%"


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(description="Check the files of Shopee and Lazada for new fees, changed rates and money that does not fit.")
    parser.add_argument("--month", required=True, help="YYYY-MM; the two months before it are checked too")
    parser.add_argument("--folder", required=True, help="the marketplace folder, with Shopee and Lazada in it; it is only read")
    parser.add_argument("--known", required=True, metavar="FILE", help="private list of the known fee names and rates, as in config/marketplace_known_fees.example.json")
    parser.add_argument("--sitegiant", nargs="+", default=[], metavar="FILE", help="SiteGiant's payment reports of Shopee and Lazada for these months")
    parser.add_argument("--records", metavar="FOLDER", help="the private folder where marketplace_month_files.py keeps what it read; it is only read")
    parser.add_argument("--out", metavar="FILE", help="private file for the result; it is written over. Without it nothing is written")
    args = parser.parse_args(argv)
    try:
        months = [Month.parse(args.month)]
        for _ in range(EARLIER_MONTHS):
            months.insert(0, months[0].before)
        if args.records and not Path(args.records).is_dir():
            raise ms.StatementError(f"the folder {args.records} is not there")
        run = Run(Sources(PlatformFiles(args.folder, months), SiteGiant(args.sitegiant), KnownFees.load(args.known), args.records and Path(args.records)))
        print("\n".join(run.screen()))
        if args.out:
            _write_json(Path(args.out), run.dump(months, now or datetime.now()))
        print(f"Written: {Path(args.out).name}" if args.out else "Nothing was written: this was only a look")
    except (ms.StatementError, OSError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 2
    return run.exit_code


if __name__ == "__main__":
    sys.exit(main())
